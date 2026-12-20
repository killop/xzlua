/*
** ZLuaVM Native JIT Backend - x86-64 (Win64 ABI + System V AMD64 ABI).
** Supports Windows x86-64, macOS Intel/Universal x86-64, and Linux x86-64.
** Zero external dependencies: clean self-contained x86-64 machine-code emitter.
*/
#define LUA_CORE

#include "../lprefix.h"
#include "zlua_jit.h"
#include "zlua_jit_ir.h"

#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT && (ZLUA_JIT_ARCH_X64 || defined(ZLUA_JIT_X64_TEST_HOST))

#if !defined(ZLUA_JIT_X64_WIN64)
#if defined(_WIN32)
#define ZLUA_JIT_X64_WIN64 1
#else
#define ZLUA_JIT_X64_WIN64 0
#endif
#endif

#include <limits.h>
#include <new>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "../lfunc.h"
#include "../lobject.h"
#include "../lstate.h"
#include "../zlua_ic.h"

namespace zlua_jit {
namespace x64 {

/* GPR encodings */
enum Reg : uint8_t {
  RAX = 0, RCX = 1, RDX = 2, RBX = 3,
  RSP = 4, RBP = 5, RSI = 6, RDI = 7,
  R8  = 8, R9  = 9, R10 = 10, R11 = 11,
  R12 = 12, R13 = 13, R14 = 14, R15 = 15
};

/* Condition codes for 0F 8x rel32 */
enum CC : uint8_t {
  CC_B  = 0x82, CC_AE = 0x83,
  CC_E  = 0x84, CC_NE = 0x85,
  CC_BE = 0x86, CC_A  = 0x87,
  CC_S  = 0x88, CC_NS = 0x89,
  CC_P  = 0x8A, CC_NP = 0x8B,
  CC_L  = 0x8C, CC_GE = 0x8D,
  CC_LE = 0x8E, CC_G  = 0x8F,
};

struct Label {
  int32_t boundPos = -1;
  JitVec<size_t> fixups; /* byte offset of rel32 field to patch */
};

class Asm {
public:
  JitVec<uint8_t> buf;

  Asm () { buf.reserve(2048); }

  void b1 (uint8_t v) { buf.push_back(v); }
  void b2 (uint8_t a, uint8_t b) { buf.push_back(a); buf.push_back(b); }
  void b3 (uint8_t a, uint8_t b, uint8_t c) { buf.push_back(a); buf.push_back(b); buf.push_back(c); }
  void i32 (int32_t v) {
    uint32_t u = (uint32_t)v;
    buf.push_back((uint8_t)(u & 0xFF));
    buf.push_back((uint8_t)((u >> 8) & 0xFF));
    buf.push_back((uint8_t)((u >> 16) & 0xFF));
    buf.push_back((uint8_t)((u >> 24) & 0xFF));
  }
  void u64 (uint64_t v) {
    i32((int32_t)(v & 0xFFFFFFFFu));
    i32((int32_t)(v >> 32));
  }

  void rex (bool w, uint8_t r, uint8_t x, uint8_t b) {
    uint8_t v = 0x40u | (w ? 8u : 0u) | (((r >> 3) & 1u) << 2) | (((x >> 3) & 1u) << 1) | ((b >> 3) & 1u);
    if (v != 0x40u) b1(v);
  }
  void rexW (uint8_t r, uint8_t x, uint8_t b) {
    b1(0x48u | (((r >> 3) & 1u) << 2) | (((x >> 3) & 1u) << 1) | ((b >> 3) & 1u));
  }

  void modrmRR (uint8_t reg, uint8_t rm) {
    b1(0xC0u | ((reg & 7u) << 3) | (rm & 7u));
  }

  void modrmDisp (uint8_t reg, uint8_t base, int32_t disp) {
    const uint8_t b7 = base & 7u;
    const uint8_t r7 = reg & 7u;
    if (disp == 0 && b7 != 5u) {
      b1((r7 << 3) | b7);
      if (b7 == 4u) b1(0x24u);
    }
    else if (disp >= -128 && disp <= 127) {
      b1(0x40u | (r7 << 3) | b7);
      if (b7 == 4u) b1(0x24u);
      b1((uint8_t)(disp & 0xFF));
    }
    else {
      b1(0x80u | (r7 << 3) | b7);
      if (b7 == 4u) b1(0x24u);
      i32(disp);
    }
  }

  /* [base + idx * (1<<scale) + disp], idx != RSP */
  void modrmIdx (uint8_t reg, uint8_t base, uint8_t idx, uint8_t scaleBits, int32_t disp) {
    const uint8_t b7 = base & 7u;
    const uint8_t r7 = reg & 7u;
    const uint8_t sib = (uint8_t)((scaleBits << 6) | ((idx & 7u) << 3) | b7);
    if (disp == 0 && b7 != 5u) {
      b1((r7 << 3) | 4u);
      b1(sib);
    }
    else if (disp >= -128 && disp <= 127) {
      b1(0x40u | (r7 << 3) | 4u);
      b1(sib);
      b1((uint8_t)(disp & 0xFF));
    }
    else {
      b1(0x80u | (r7 << 3) | 4u);
      b1(sib);
      i32(disp);
    }
  }

  /* Labels & Jumps */
  void bind (Label &lbl) {
    if (lbl.fixups.oom_) { buf.oom_ = true; return; }
    lbl.boundPos = (int32_t)buf.size();
    for (size_t i = 0; i < lbl.fixups.size(); ++i) {
      size_t off = lbl.fixups[i];
      if (off + 4 <= buf.size()) {
        int32_t rel = lbl.boundPos - (int32_t)(off + 4);
        memcpy(&buf[off], &rel, 4);
      }
    }
    lbl.fixups.clear();
  }
  void jmp (Label &lbl) {
    b1(0xE9);
    if (lbl.boundPos >= 0) {
      i32(lbl.boundPos - (int32_t)(buf.size() + 4));
    }
    else {
      if (!lbl.fixups.push_back(buf.size())) buf.oom_ = true;
      i32(0);
    }
  }
  void jcc (CC cc, Label &lbl) {
    b2(0x0F, (uint8_t)cc);
    if (lbl.boundPos >= 0) {
      i32(lbl.boundPos - (int32_t)(buf.size() + 4));
    }
    else {
      if (!lbl.fixups.push_back(buf.size())) buf.oom_ = true;
      i32(0);
    }
  }

  /* Stack & Control */
  void push (Reg r) { if (r >= 8) b1(0x41); b1(0x50 + (r & 7)); }
  void pop  (Reg r) { if (r >= 8) b1(0x41); b1(0x58 + (r & 7)); }
  void ret  ()      { b1(0xC3); }
  void callReg (Reg r) { rex(false, 0, 0, r); b1(0xFF); modrmRR(2, r); }

  /* 64-bit GPR ops */
  void movRR (Reg dst, Reg src) { if (dst == src) return; rexW(src, 0, dst); b1(0x89); modrmRR(src, dst); }
  void movImm64 (Reg dst, uint64_t v) {
    if (v == 0) { rex(false, dst, 0, dst); b1(0x31); modrmRR(dst, dst); return; }
    if (v <= 0x7FFFFFFFull) { rex(false, 0, 0, dst); b1(0xB8 + (dst & 7)); i32((int32_t)v); return; }
    rexW(0, 0, dst); b1(0xB8 + (dst & 7)); u64(v);
  }
  void movImm32 (Reg dst, int32_t v) {
    if (v == 0) { rex(false, dst, 0, dst); b1(0x31); modrmRR(dst, dst); return; }
    rex(false, 0, 0, dst); b1(0xB8 + (dst & 7)); i32(v);
  }
  void movMem64 (Reg dst, Reg base, int32_t disp) { rexW(dst, 0, base); b1(0x8B); modrmDisp(dst, base, disp); }
  void storeMem64 (Reg base, int32_t disp, Reg src) { rexW(src, 0, base); b1(0x89); modrmDisp(src, base, disp); }
  void movMem32 (Reg dst, Reg base, int32_t disp) { rex(false, dst, 0, base); b1(0x8B); modrmDisp(dst, base, disp); }
  void movsxdMem32 (Reg dst, Reg base, int32_t disp) { rexW(dst, 0, base); b1(0x63); modrmDisp(dst, base, disp); }
  void movsxdRR (Reg dst, Reg src) { rexW(dst, 0, src); b1(0x63); modrmRR(dst, src); }
  void storeMem32 (Reg base, int32_t disp, Reg src) { rex(false, src, 0, base); b1(0x89); modrmDisp(src, base, disp); }
  void storeMem32Imm (Reg base, int32_t disp, int32_t imm) { rex(false, 0, 0, base); b1(0xC7); modrmDisp(0, base, disp); i32(imm); }
  void movsxdIdx4 (Reg dst, Reg base, Reg idx, int32_t disp) { rexW(dst, idx, base); b1(0x63); modrmIdx(dst, base, idx, 2, disp); }
  void storeIdx4 (Reg base, Reg idx, int32_t disp, Reg src) { rex(false, src, idx, base); b1(0x89); modrmIdx(src, base, idx, 2, disp); }
  void leaDisp (Reg dst, Reg base, int32_t disp) { rexW(dst, 0, base); b1(0x8D); modrmDisp(dst, base, disp); }
  void leaScale (Reg dst, Reg base, Reg idx, uint8_t scaleBits, int32_t disp) {
    rexW(dst, idx, base); b1(0x8D); modrmIdx(dst, base, idx, scaleBits, disp);
  }
  void incMem32 (Reg base, int32_t disp) { rex(false, 0, 0, base); b1(0xFF); modrmDisp(0, base, disp); }

  void addRR (Reg dst, Reg src) { rexW(src, 0, dst); b1(0x01); modrmRR(src, dst); }
  void subRR (Reg dst, Reg src) { rexW(src, 0, dst); b1(0x29); modrmRR(src, dst); }
  void imulRR (Reg dst, Reg src) { rexW(dst, 0, src); b2(0x0F, 0xAF); modrmRR(dst, src); }
  void andRR (Reg dst, Reg src) { rexW(src, 0, dst); b1(0x21); modrmRR(src, dst); }
  void orRR  (Reg dst, Reg src) { rexW(src, 0, dst); b1(0x09); modrmRR(src, dst); }
  void xorRR (Reg dst, Reg src) { rexW(src, 0, dst); b1(0x31); modrmRR(src, dst); }
  void notR  (Reg dst)          { rexW(0, 0, dst);   b1(0xF7); modrmRR(2, dst); }
  void shlImm8 (Reg dst, uint8_t shift) { rexW(0, 0, dst); b1(0xC1); modrmRR(4, dst); b1(shift & 63u); }
  void shrImm8 (Reg dst, uint8_t shift) { rexW(0, 0, dst); b1(0xC1); modrmRR(5, dst); b1(shift & 63u); }
  void sarImm8 (Reg dst, uint8_t shift) { rexW(0, 0, dst); b1(0xC1); modrmRR(7, dst); b1(shift & 63u); }
  void shlCl (Reg dst) { rexW(0, 0, dst); b1(0xD3); modrmRR(4, dst); }
  void shrCl (Reg dst) { rexW(0, 0, dst); b1(0xD3); modrmRR(5, dst); }
  void movzxByteMem (Reg dst, Reg base, int32_t disp) { rex(false, dst, 0, base); b2(0x0F, 0xB6); modrmDisp(dst, base, disp); }
  void andImm32 (Reg dst, int32_t imm) { rexW(0, 0, dst); b1(0x81); modrmRR(4, dst); i32(imm); }
  void cqo () { b2(0x48, 0x99); }
  void idivR (Reg divisor) { rexW(0, 0, divisor); b1(0xF7); modrmRR(7, divisor); }
  void cmpImm32 (Reg a, int32_t imm) {
    rexW(0, 0, a);
    if (imm >= -128 && imm <= 127) { b1(0x83); modrmRR(7, a); b1((uint8_t)(imm & 0xFF)); }
    else { b1(0x81); modrmRR(7, a); i32(imm); }
  }
  void negR (Reg dst) { rexW(0, 0, dst); b1(0xF7); modrmRR(3, dst); }
  void addImm32 (Reg dst, int32_t imm) {
    rexW(0, 0, dst);
    if (imm >= -128 && imm <= 127) { b1(0x83); modrmRR(0, dst); b1((uint8_t)(imm & 0xFF)); }
    else { b1(0x81); modrmRR(0, dst); i32(imm); }
  }
  void subImm32 (Reg dst, int32_t imm) {
    rexW(0, 0, dst);
    if (imm >= -128 && imm <= 127) { b1(0x83); modrmRR(5, dst); b1((uint8_t)(imm & 0xFF)); }
    else { b1(0x81); modrmRR(5, dst); i32(imm); }
  }
  void cmpRR (Reg a, Reg b) { rexW(b, 0, a); b1(0x39); modrmRR(b, a); }
  void cmpR32Imm (Reg a, int32_t imm) { rex(false, 0, 0, a); b1(0x81); modrmRR(7, a); i32(imm); }
  void cmpMem32Imm (Reg base, int32_t disp, int32_t imm) { rex(false, 0, 0, base); b1(0x81); modrmDisp(7, base, disp); i32(imm); }
  void cmpMem64Imm (Reg base, int32_t disp, int32_t imm) {
    rexW(0, 0, base);
    if (imm >= -128 && imm <= 127) { b1(0x83); modrmDisp(7, base, disp); b1((uint8_t)(imm & 0xFF)); }
    else { b1(0x81); modrmDisp(7, base, disp); i32(imm); }
  }
  void cmpMem64R (Reg base, int32_t disp, Reg r) { rexW(r, 0, base); b1(0x39); modrmDisp(r, base, disp); }
  void testRR (Reg a, Reg b) { rexW(b, 0, a); b1(0x85); modrmRR(b, a); }
  void testR32 (Reg a) { rex(false, a, 0, a); b1(0x85); modrmRR(a, a); }

  /* SSE / XMM ops */
  void movapsLoad (uint8_t xmm, Reg base, int32_t disp) { rex(false, xmm, 0, base); b2(0x0F, 0x28); modrmDisp(xmm, base, disp); }
  void movapsStore (Reg base, int32_t disp, uint8_t xmm) { rex(false, xmm, 0, base); b2(0x0F, 0x29); modrmDisp(xmm, base, disp); }
  void movapsRR (uint8_t dst, uint8_t src) { if (dst == src) return; rex(false, dst, 0, src); b2(0x0F, 0x28); modrmRR(dst, src); }

  void movsdLoad (uint8_t xmm, Reg base, int32_t disp) { b1(0xF2); rex(false, xmm, 0, base); b2(0x0F, 0x10); modrmDisp(xmm, base, disp); }
  void movsdStore (Reg base, int32_t disp, uint8_t xmm) { b1(0xF2); rex(false, xmm, 0, base); b2(0x0F, 0x11); modrmDisp(xmm, base, disp); }
  void movsdRR (uint8_t dst, uint8_t src) { if (dst == src) return; b1(0xF2); rex(false, dst, 0, src); b2(0x0F, 0x10); modrmRR(dst, src); }

  void movssLoad (uint8_t xmm, Reg base, int32_t disp) { b1(0xF3); rex(false, xmm, 0, base); b2(0x0F, 0x10); modrmDisp(xmm, base, disp); }
  void movssStore (Reg base, int32_t disp, uint8_t xmm) { b1(0xF3); rex(false, xmm, 0, base); b2(0x0F, 0x11); modrmDisp(xmm, base, disp); }

  void cvtsi2sd (uint8_t xmm, Reg gpr) { b1(0xF2); rexW(xmm, 0, gpr); b2(0x0F, 0x2A); modrmRR(xmm, gpr); }
  void cvtss2sd (uint8_t dst, uint8_t src) { b1(0xF3); rex(false, dst, 0, src); b2(0x0F, 0x5A); modrmRR(dst, src); }
  void cvtsd2ss (uint8_t dst, uint8_t src) { b1(0xF2); rex(false, dst, 0, src); b2(0x0F, 0x5A); modrmRR(dst, src); }
  void movqGprToXmm (uint8_t xmm, Reg gpr) { b1(0x66); rexW(xmm, 0, gpr); b2(0x0F, 0x6E); modrmRR(xmm, gpr); }
  void movdGprToXmm (uint8_t xmm, Reg gpr) { b1(0x66); rex(false, xmm, 0, gpr); b2(0x0F, 0x6E); modrmRR(xmm, gpr); }

  void addsd (uint8_t dst, uint8_t src) { b1(0xF2); rex(false, dst, 0, src); b2(0x0F, 0x58); modrmRR(dst, src); }
  void subsd (uint8_t dst, uint8_t src) { b1(0xF2); rex(false, dst, 0, src); b2(0x0F, 0x5C); modrmRR(dst, src); }
  void mulsd (uint8_t dst, uint8_t src) { b1(0xF2); rex(false, dst, 0, src); b2(0x0F, 0x59); modrmRR(dst, src); }
  void divsd (uint8_t dst, uint8_t src) { b1(0xF2); rex(false, dst, 0, src); b2(0x0F, 0x5E); modrmRR(dst, src); }
  void sqrtsd (uint8_t dst, uint8_t src){ b1(0xF2); rex(false, dst, 0, src); b2(0x0F, 0x51); modrmRR(dst, src); }
  void minsd (uint8_t dst, uint8_t src) { b1(0xF2); rex(false, dst, 0, src); b2(0x0F, 0x5D); modrmRR(dst, src); }
  void maxsd (uint8_t dst, uint8_t src) { b1(0xF2); rex(false, dst, 0, src); b2(0x0F, 0x5F); modrmRR(dst, src); }
  void andpd (uint8_t dst, uint8_t src) { b1(0x66); rex(false, dst, 0, src); b2(0x0F, 0x54); modrmRR(dst, src); }
  void cvttsd2si (Reg dst, uint8_t xmm) { b1(0xF2); rexW(dst, 0, xmm); b2(0x0F, 0x2C); modrmRR(dst, xmm); }
  void cmovlRR (Reg dst, Reg src)       { rexW(dst, 0, src); b2(0x0F, 0x4C); modrmRR(dst, src); }
  void cmovgRR (Reg dst, Reg src)       { rexW(dst, 0, src); b2(0x0F, 0x4F); modrmRR(dst, src); }
  void ucomisd (uint8_t a, uint8_t b)   { b1(0x66); rex(false, a, 0, b);   b2(0x0F, 0x2E); modrmRR(a, b); }

  void addps (uint8_t dst, uint8_t src) { rex(false, dst, 0, src); b2(0x0F, 0x58); modrmRR(dst, src); }
  void subps (uint8_t dst, uint8_t src) { rex(false, dst, 0, src); b2(0x0F, 0x5C); modrmRR(dst, src); }
  void xorps (uint8_t dst, uint8_t src) { rex(false, dst, 0, src); b2(0x0F, 0x57); modrmRR(dst, src); }
  void movlhps (uint8_t dst, uint8_t src) { rex(false, dst, 0, src); b2(0x0F, 0x16); modrmRR(dst, src); }
  void movhlps (uint8_t dst, uint8_t src) { rex(false, dst, 0, src); b2(0x0F, 0x12); modrmRR(dst, src); }
  void shufps (uint8_t dst, uint8_t src, uint8_t imm) { rex(false, dst, 0, src); b2(0x0F, 0xC6); modrmRR(dst, src); b1(imm); }
};

/* =========================================================================
** Fixed x86-64 Stack Frame Layout for EmitLoopX64 (16-byte aligned on both ABIs)
**   Win64: Prologue pushes 8 GPRs (64B) + return addr (8B) = 72B.
**          sub rsp, 0x318 (792B) => 72 + 792 = 864 (16-byte aligned).
**          [RSP+0x00..0x1F] = 32B home space; [RSP+0x20..0x37] = stack args 5..7.
**   SysV:  Prologue pushes 6 GPRs (48B) + return addr (8B) = 56B.
**          sub rsp, 0x318 (792B) => 56 + 792 = 848 (16-byte aligned).
**          [RSP+0x00..0x07] = stack arg 7 (no home space; args 1..6 in RDI..R9).
** ========================================================================= */
static constexpr int32_t kFrameSize       = 0x318;
static constexpr int32_t kOffXmmSave      = 0x40;   /* XMM6..XMM13 (8 * 16 = 128B) */
static constexpr int32_t kOffVSlots       = 0xC0;   /* VSlot[0..31] (32 * 16 = 512B, covers kMaxVRegs=31) */
static constexpr int32_t kOffOutRet       = 0x2C0;  /* int32_t outRet */
static constexpr int32_t kOffOutExc       = 0x2C8;  /* void *outExc */
static constexpr int32_t kOffInVec3       = 0x2D0;  /* float in3[4] (16B aligned) */
static constexpr int32_t kOffOutVec3      = 0x2E0;  /* float out3[4] (16B aligned) */
static constexpr int32_t kOffLoopF64Idx   = 0x2F0;  /* double float-loop idx (SysV call-safe fallback) */
static constexpr int32_t kOffLoopF64Lim   = 0x2F8;  /* double float-loop limit */
static constexpr int32_t kOffLoopF64Step  = 0x300;  /* double float-loop step */

static constexpr int32_t kOffCtxL          = (int32_t)offsetof(ZLuaJitExecCtx, L);
static constexpr int32_t kOffCtxCi         = (int32_t)offsetof(ZLuaJitExecCtx, ci);
static constexpr int32_t kOffCtxCl         = (int32_t)offsetof(ZLuaJitExecCtx, cl);
static constexpr int32_t kOffCtxBase       = (int32_t)offsetof(ZLuaJitExecCtx, base);
static constexpr int32_t kOffCtxEpochPtr   = (int32_t)offsetof(ZLuaJitExecCtx, epochPtr);
static constexpr int32_t kOffCtxPendingExc = (int32_t)offsetof(ZLuaJitExecCtx, pendingExc);
static constexpr int32_t kOffCtxDeoptPc    = (int32_t)offsetof(ZLuaJitExecCtx, deoptPc);
static constexpr int32_t kOffCtxStatus     = (int32_t)offsetof(ZLuaJitExecCtx, status);
static constexpr int32_t kOffCtxPairsIdx   = (int32_t)offsetof(ZLuaJitExecCtx, pairsStartIdx);
static constexpr int32_t kOffCtxPairsNode  = (int32_t)offsetof(ZLuaJitExecCtx, pairsNodePtr);
static_assert(sizeof(Node) == 32, "LOOP_PAIRS assumes 32-byte Node");

static constexpr int32_t kOffTvVal  = (int32_t)offsetof(TValue, value_);
static constexpr int32_t kOffTvTt   = (int32_t)offsetof(TValue, tt_);
#if ZLUA_VM_INLINE_VEC
static constexpr int32_t kOffTvZ    = (int32_t)offsetof(TValue, z_);
#endif
static constexpr int32_t kSizeTv    = (int32_t)sizeof(TValue);
static_assert(kSizeTv == 16, "JIT array indexing shifts by 4 for 16-byte TValue");
static constexpr int32_t kOffUdMt   = (int32_t)offsetof(Udata, metatable);
static constexpr int32_t kOffUdLen  = (int32_t)offsetof(Udata, len);
static constexpr int32_t kOffUdMem  = (int32_t)sizeof(UUdata);
static constexpr int32_t kOffTblLsizenode = (int32_t)offsetof(Table, lsizenode);
static constexpr int32_t kOffTblMtKind    = (int32_t)offsetof(Table, zlua_mt_kind);
static constexpr int32_t kOffTblIcCached  = (int32_t)offsetof(Table, zlua_ic_cached);
static constexpr int32_t kOffTblVer       = (int32_t)offsetof(Table, zlua_shape_ver);
static constexpr int32_t kOffTblSizearray = (int32_t)offsetof(Table, sizearray);
static constexpr int32_t kOffTblArray     = (int32_t)offsetof(Table, array);
static constexpr int32_t kOffTblNode      = (int32_t)offsetof(Table, node);
static constexpr int32_t kOffTblLastfree  = (int32_t)offsetof(Table, lastfree);
static constexpr int32_t kOffTblMetatable = (int32_t)offsetof(Table, metatable);
static constexpr int32_t kOffNodeVal      = (int32_t)offsetof(Node, i_val);
static constexpr int32_t kOffNodeKeyVal   = (int32_t)(offsetof(Node, i_key) + offsetof(TKey, nk.value_));
static constexpr int32_t kOffNodeKeyTt    = (int32_t)(offsetof(Node, i_key) + offsetof(TKey, nk.tt_));
static constexpr int32_t kOffClUpv  = (int32_t)offsetof(LClosure, upvals);
static constexpr int32_t kOffUpvV   = (int32_t)offsetof(UpVal, v);
static constexpr int32_t kOffCiBase = (int32_t)offsetof(CallInfo, u.l.base);

struct RegAlloc {
  int8_t gprOf[kMaxVRegs]; /* pinned Reg, or -1 if spilled to stack */
  int8_t xmmOf[kMaxVRegs]; /* pinned XMM (6..13), or -1 if spilled to stack */
  bool   floatLoopInXmm;   /* true when LOOP_FLOAT_FOR keeps step/idx/limit in XMM11/12/13 */
};

static void AssignRegs (const LoopIR &ir, RegAlloc &ra) {
  const bool isFloatFor = (ir.loopKind == LOOP_FLOAT_FOR);
#if ZLUA_JIT_X64_WIN64
  /* Win64: R15, RSI, RDI, RBP and XMM6..XMM13 are all callee-saved across C# calls. */
  static const Reg kPinnedGprs[4] = { R15, RSI, RDI, RBP };
  const int maxGpr = 4;
  ra.floatLoopInXmm = isFloatFor;
  const int maxXmm = isFloatFor ? 5 : 8; /* reserve XMM11=step, XMM12=idx, XMM13=limit */
#else
  /* System V AMD64: RSI, RDI and ALL XMM0..15 are caller-saved. */
  static const Reg kPinnedGprs[4] = { R15, RBP, RSI, RDI };
  const int maxGpr = ir.hasExternalCalls ? 2 : 4;
  ra.floatLoopInXmm = isFloatFor && !ir.hasExternalCalls;
  const int maxXmm = ir.hasExternalCalls ? 0 : (isFloatFor ? 5 : 8);
#endif
  static const uint8_t kPinnedXmms[8] = { 6, 7, 8, 9, 10, 11, 12, 13 };
  int nextG = 0, nextX = 0;
  for (int i = 0; i < kMaxVRegs; ++i) { ra.gprOf[i] = -1; ra.xmmOf[i] = -1; }

  /* Pass 1: outer modified accumulators (< forBaseReg) get top priority. */
  for (int v = 0; v < ir.forBaseReg && v < ir.numVRegs; ++v) {
    if (!ir.vregModified[v]) continue;
    if (IsGprValType(ir.vregType[v]) && nextG < maxGpr)
      ra.gprOf[v] = (int8_t)kPinnedGprs[nextG++];
    else if ((ir.vregType[v] == JV_F64 || ir.vregType[v] == JV_ZVEC3) && nextX < maxXmm)
      ra.xmmOf[v] = (int8_t)kPinnedXmms[nextX++];
  }
  /* Pass 2: hoisted upvalue slots (>= maxLuaReg) & ipairs value var get next priority. */
  if ((ir.loopKind == LOOP_IPAIRS || ir.loopKind == LOOP_PAIRS) && ir.ipairsNvars == 2) {
    int vv = ir.forBaseReg + 4;
    if (vv < ir.numVRegs) {
      if (IsGprValType(ir.vregType[vv]) && nextG < maxGpr)
        ra.gprOf[vv] = (int8_t)kPinnedGprs[nextG++];
      else if ((ir.vregType[vv] == JV_F64 || ir.vregType[vv] == JV_ZVEC3) && nextX < maxXmm)
        ra.xmmOf[vv] = (int8_t)kPinnedXmms[nextX++];
    }
  }
  for (int v = ir.maxLuaReg; v < ir.numVRegs; ++v) {
    if (IsGprValType(ir.vregType[v]) && nextG < maxGpr)
      ra.gprOf[v] = (int8_t)kPinnedGprs[nextG++];
    else if ((ir.vregType[v] == JV_F64 || ir.vregType[v] == JV_ZVEC3) && nextX < maxXmm)
      ra.xmmOf[v] = (int8_t)kPinnedXmms[nextX++];
  }
  /* Pass 3: remaining virtual slots. */
  for (int v = 0; v < ir.numVRegs; ++v) {
    if (ra.gprOf[v] >= 0 || ra.xmmOf[v] >= 0) continue;
    if (IsGprValType(ir.vregType[v]) && nextG < maxGpr)
      ra.gprOf[v] = (int8_t)kPinnedGprs[nextG++];
    else if ((ir.vregType[v] == JV_F64 || ir.vregType[v] == JV_ZVEC3) && nextX < maxXmm)
      ra.xmmOf[v] = (int8_t)kPinnedXmms[nextX++];
  }
}

struct LoopEmitter {
  Asm &a;
  const LoopIR &ir;
  const RegAlloc &ra;

  struct DeoptSite {
    Label lbl;
    ResumePoint exit;
  };
  JitVec<DeoptSite *> deopts;
  Label oomFallbackLbl;
  bool oom = false;

  LoopEmitter (Asm &aIn, const LoopIR &irIn, const RegAlloc &raIn) : a(aIn), ir(irIn), ra(raIn) {}

  ~LoopEmitter () {
    for (size_t i = 0; i < deopts.size(); ++i) delete deopts[i];
  }

  Label &MakeDeopt (ResumePoint point) {
    DeoptSite *d = new (std::nothrow) DeoptSite();
    if (d == NULL) {
      oom = true;
      a.buf.oom_ = true;
      return oomFallbackLbl;
    }
    d->exit = point;
    if (!deopts.push_back(d)) {
      delete d;
      oom = true;
      a.buf.oom_ = true;
      return oomFallbackLbl;
    }
    return d->lbl;
  }

  void LoadGpr (Reg dst, uint8_t vreg) {
    if (vreg == kVRegLoopIdx) { a.movRR(dst, R12); return; }
    if (ra.gprOf[vreg] >= 0) { a.movRR(dst, (Reg)ra.gprOf[vreg]); return; }
    a.movMem64(dst, RSP, kOffVSlots + (int32_t)vreg * 16);
  }
  void StoreGpr (uint8_t vreg, Reg src) {
    if (vreg == 0xFF) return;
    if (ra.gprOf[vreg] >= 0) { a.movRR((Reg)ra.gprOf[vreg], src); return; }
    a.storeMem64(RSP, kOffVSlots + (int32_t)vreg * 16, src);
  }
  void LoadF64 (uint8_t dstXmm, uint8_t vreg) {
    if (vreg == kVRegLoopIdx) {
      if (ra.floatLoopInXmm) a.movsdRR(dstXmm, 12);
      else a.movsdLoad(dstXmm, RSP, kOffLoopF64Idx);
      return;
    }
    if (ra.xmmOf[vreg] >= 0) { a.movsdRR(dstXmm, (uint8_t)ra.xmmOf[vreg]); return; }
    a.movsdLoad(dstXmm, RSP, kOffVSlots + (int32_t)vreg * 16);
  }
  void StoreF64 (uint8_t vreg, uint8_t srcXmm) {
    if (vreg == 0xFF) return;
    if (ra.xmmOf[vreg] >= 0) { a.movsdRR((uint8_t)ra.xmmOf[vreg], srcXmm); return; }
    a.movsdStore(RSP, kOffVSlots + (int32_t)vreg * 16, srcXmm);
  }
  void LoadVec3 (uint8_t dstXmm, uint8_t vreg) {
    if (ra.xmmOf[vreg] >= 0) { a.movapsRR(dstXmm, (uint8_t)ra.xmmOf[vreg]); return; }
    a.movapsLoad(dstXmm, RSP, kOffVSlots + (int32_t)vreg * 16);
  }
  void StoreVec3 (uint8_t vreg, uint8_t srcXmm) {
    if (vreg == 0xFF) return;
    if (ra.xmmOf[vreg] >= 0) { a.movapsRR((uint8_t)ra.xmmOf[vreg], srcXmm); return; }
    a.movapsStore(RSP, kOffVSlots + (int32_t)vreg * 16, srcXmm);
  }

  /* Unbox a verified TValue at [tvBase + tvDisp] with known Lua tag `tt` into `dstVReg`. */
  void UnboxVerifiedTv (Reg tvBase, int32_t tvDisp, int32_t tt, uint8_t dstVReg) {
    if (tt == LUA_TNUMFLT) {
      a.movsdLoad(0, tvBase, tvDisp + kOffTvVal);
      StoreF64(dstVReg, 0);
    }
    else if (tt == LUA_TBOOLEAN) {
      a.movMem32(RAX, tvBase, tvDisp + kOffTvVal);
      a.testR32(RAX);
      Label isZ;
      a.movImm32(RCX, 0);
      a.jcc(CC_E, isZ);
      a.movImm32(RCX, 1);
      a.bind(isZ);
      StoreGpr(dstVReg, RCX);
    }
    else {
      /* LUA_TNUMINT or ctb(LUA_TTABLE) */
      a.movMem64(RAX, tvBase, tvDisp + kOffTvVal);
      StoreGpr(dstVReg, RAX);
    }
  }

  /* Emit code to spill `mask` Lua registers + loop counter into base = ctx->ci->u.l.base. */
  void EmitSpill (uint32_t mask, bool isNormalExit, bool spillLoop = true) {
    if (!spillLoop && mask == 0) return;
    /* Always reload fresh base = ctx->ci->u.l.base in R11 (safe across C# calls / stack realloc). */
    a.movMem64(R10, RBX, kOffCtxCi);
    a.movMem64(R11, R10, kOffCiBase);

    if (spillLoop) {
      const int32_t fbOff = ir.forBaseReg * kSizeTv;
      const int32_t fiOff = (ir.forBaseReg + 3) * kSizeTv;
      if (ir.loopKind == LOOP_INT_FOR) {
        /* On normal exit R12 holds post-increment value, so subtract step (R14) to match Lua 5.3. */
        a.movRR(RAX, R12);
        if (isNormalExit) a.subRR(RAX, R14);
        a.storeMem64(R11, fbOff + kOffTvVal, RAX);
        a.storeMem32Imm(R11, fbOff + kOffTvTt, LUA_TNUMINT);
        a.storeMem64(R11, fiOff + kOffTvVal, RAX);
        a.storeMem32Imm(R11, fiOff + kOffTvTt, LUA_TNUMINT);
      }
      else if (ir.loopKind == LOOP_FLOAT_FOR) {
        /* Float backedge only updates idx when continuing, so idx is always exact last-iteration float! */
        LoadF64(0, kVRegLoopIdx);
        a.movsdStore(R11, fbOff + kOffTvVal, 0);
        a.storeMem32Imm(R11, fbOff + kOffTvTt, LUA_TNUMFLT);
        a.movsdStore(R11, fiOff + kOffTvVal, 0);
        a.storeMem32Imm(R11, fiOff + kOffTvTt, LUA_TNUMFLT);
      }
      else if (ir.loopKind == LOOP_IPAIRS) {
        /* LOOP_IPAIRS: R12 = current idx; forBase+2 = ctrl, forBase+3 = i, forBase+4 = v (if nvars==2). */
        const int32_t ctrlOff = (ir.forBaseReg + 2) * kSizeTv;
        a.storeMem64(R11, ctrlOff + kOffTvVal, R12);
        a.storeMem32Imm(R11, ctrlOff + kOffTvTt, LUA_TNUMINT);
        if (isNormalExit) {
          a.storeMem32Imm(R11, fiOff + kOffTvTt, LUA_TNIL);
          if (ir.ipairsNvars == 2) {
            const int32_t valOff = (ir.forBaseReg + 4) * kSizeTv;
            a.storeMem32Imm(R11, valOff + kOffTvTt, LUA_TNIL);
          }
        }
        else {
          a.storeMem64(R11, fiOff + kOffTvVal, R12);
          a.storeMem32Imm(R11, fiOff + kOffTvTt, LUA_TNUMINT);
        }
      }
      else {
        /* LOOP_PAIRS: R12 = last valid node index, R13 = Table*. */
        if (isNormalExit) {
          a.storeMem32Imm(R11, fiOff + kOffTvTt, LUA_TNIL);
          if (ir.ipairsNvars == 2) {
            const int32_t valOff = (ir.forBaseReg + 4) * kSizeTv;
            a.storeMem32Imm(R11, valOff + kOffTvTt, LUA_TNIL);
          }
        }
        else {
          const int32_t ctrlOff = (ir.forBaseReg + 2) * kSizeTv;
          a.movMem64(R9, R13, kOffTblNode);
          a.movRR(RCX, R12);
          a.shlImm8(RCX, 5);
          a.addRR(R9, RCX); /* R9 = &h->node[R12] */
          a.movMem64(RAX, R9, kOffNodeKeyVal);
          a.movMem32(RDX, R9, kOffNodeKeyTt);
          a.storeMem64(R11, ctrlOff + kOffTvVal, RAX);
          a.storeMem32(R11, ctrlOff + kOffTvTt, RDX);
          a.storeMem64(R11, fiOff + kOffTvVal, RAX);
          a.storeMem32(R11, fiOff + kOffTvTt, RDX);
        }
      }
    }

    for (int r = 0; r < ir.maxLuaReg && r < 32; ++r) {
      if ((mask & (1u << r)) == 0) continue;
      if (ir.loopKind == LOOP_IPAIRS || ir.loopKind == LOOP_PAIRS) {
        if (r >= ir.forBaseReg && r <= ir.forBaseReg + 3) continue;
        if (isNormalExit && ir.ipairsNvars == 2 && r == ir.forBaseReg + 4) continue;
      }
      else {
        if (r == ir.forBaseReg || r == ir.forBaseReg + 3) continue;
      }
      const int32_t off = r * kSizeTv;
      if (ir.vregType[r] == JV_I64) {
        LoadGpr(RAX, (uint8_t)r);
        a.storeMem64(R11, off + kOffTvVal, RAX);
        a.storeMem32Imm(R11, off + kOffTvTt, LUA_TNUMINT);
      }
      else if (ir.vregType[r] == JV_F64) {
        LoadF64(0, (uint8_t)r);
        a.movsdStore(R11, off + kOffTvVal, 0);
        a.storeMem32Imm(R11, off + kOffTvTt, LUA_TNUMFLT);
      }
      else if (ir.vregType[r] == JV_BOOL) {
        LoadGpr(RAX, (uint8_t)r);
        a.storeMem32(R11, off + kOffTvVal, RAX);
        a.storeMem32Imm(R11, off + kOffTvTt, LUA_TBOOLEAN);
      }
      else if (ir.vregType[r] == JV_TABLE) {
        LoadGpr(RAX, (uint8_t)r);
        a.storeMem64(R11, off + kOffTvVal, RAX);
        a.storeMem32Imm(R11, off + kOffTvTt, ctb(LUA_TTABLE));
      }
      else if (ir.vregType[r] == JV_OPT_TABLE) {
        LoadGpr(RAX, (uint8_t)r);
        a.testRR(RAX, RAX);
        Label isNil, doneOpt;
        a.jcc(CC_E, isNil);
        a.storeMem64(R11, off + kOffTvVal, RAX);
        a.storeMem32Imm(R11, off + kOffTvTt, ctb(LUA_TTABLE));
        a.jmp(doneOpt);
        a.bind(isNil);
        a.storeMem32Imm(R11, off + kOffTvTt, LUA_TNIL);
        a.bind(doneOpt);
      }
#if ZLUA_VM_INLINE_VEC
      else if (ir.vregType[r] == JV_ZVEC3) {
        /* XMM holds [x, y, z, 0] -> write (x,y) to value_, fullTt to tt_, z to z_. */
        LoadVec3(0, (uint8_t)r);
        a.movsdStore(R11, off + kOffTvVal, 0);
        a.storeMem32Imm(R11, off + kOffTvTt, ir.vregFullTt[r]);
        a.movhlps(1, 0); /* XMM1[0] = z */
        a.movssStore(R11, off + kOffTvZ, 1);
      }
#endif
    }
  }

  /* Load TValue* (from base[reg] or cl->upvals[uv]->v) into R10. */
  void LoadUpvalPtr (Reg dst, uint8_t uvIdx) {
    a.movMem64(dst, RBX, kOffCtxCl);
    a.movMem64(dst, dst, kOffClUpv + (int32_t)uvIdx * 8);
    a.movMem64(dst, dst, kOffUpvV);
  }

  /* Verify tvReg points to full userdata with expectedMt, sufficient len, non-null obj,
  ** and (when expectedKlass != NULL) exact Il2CppClass* match; store obj into dstVReg. */
  void GuardAndLoadObjFromTv (Reg tvReg, const void *expectedMt, const void *expectedKlass, uint8_t dstVReg, Label &fail) {
    a.cmpMem32Imm(tvReg, kOffTvTt, ctb(LUA_TUSERDATA));
    a.jcc(CC_NE, fail);
    a.movMem64(RAX, tvReg, kOffTvVal); /* Udata* */
    a.movImm64(RCX, (uint64_t)(uintptr_t)expectedMt);
    a.cmpMem64R(RAX, kOffUdMt, RCX);
    a.jcc(CC_NE, fail);
    a.movImm64(RCX, (uint64_t)zlua_ic_object_size());
    a.cmpMem64R(RAX, kOffUdLen, RCX);
    a.jcc(CC_B, fail);
    a.movMem32(RCX, RAX, kOffUdMem);
    a.b2(0x81, 0xE1); a.i32(0x00FFFFFF); /* and ecx, 0x00FFFFFF */
    a.cmpR32Imm(RCX, ZLUA_UD_OBJ_MAGIC);        /* UserDataHeader: {ByObj=1, 'Z', 'L'} */
    a.jcc(CC_NE, fail);
    a.movMem64(RAX, RAX, kOffUdMem + (int32_t)g_zlua_rt_layout.objPtrOffsetInUd);
    a.testRR(RAX, RAX);
    a.jcc(CC_E, fail);
    if (expectedKlass != NULL) {
      a.movImm64(RCX, (uint64_t)(uintptr_t)expectedKlass);
      a.cmpMem64R(RAX, 0, RCX); /* Il2CppObject::klass is at offset 0 */
      a.jcc(CC_NE, fail);
    }
    StoreGpr(dstVReg, RAX);
  }

  /* Helper: guard int64 in `r` fits in int32 -> deopt on overflow. */
  void GuardInt32 (Reg r, Label &fail) {
    a.movsxdRR(R10, r);
    a.cmpRR(R10, r);
    a.jcc(CC_NE, fail);
  }

  void EmitDivision (const IROp &op) {
    const DivisionPlan plan = op.PlanDivision();
    if (plan.kind == DivisionPlan::Zero) {
      a.jmp(MakeDeopt(op.GuardExit()));
      return;
    }
    if (plan.kind == DivisionPlan::PowerOfTwo) {
      const Reg dst = ra.gprOf[op.dst] >= 0 ? (Reg)ra.gprOf[op.dst] : RAX;
      LoadGpr(dst, op.srcA);
      if (plan.modulo) {
        if (plan.mask <= INT32_MAX) a.andImm32(dst, (int32_t)plan.mask);
        else { a.movImm64(RCX, plan.mask); a.andRR(dst, RCX); }
      }
      else if (plan.shift) a.sarImm8(dst, plan.shift);
      StoreGpr(op.dst, dst);
      return;
    }

    LoadGpr(RAX, op.srcA);
    const Reg result = plan.modulo ? RDX : RAX;
    Label done;
    if (plan.kind == DivisionPlan::Dynamic) {
      LoadGpr(RCX, op.srcB);
      a.testRR(RCX, RCX);
      a.jcc(CC_E, MakeDeopt(op.GuardExit()));
    }
    if (plan.kind == DivisionPlan::Dynamic || plan.kind == DivisionPlan::Negate) {
      /* IDIV would trap on INT64_MIN / -1. NEG wraps as required. */
      Label normal;
      if (plan.kind == DivisionPlan::Dynamic) {
        a.cmpImm32(RCX, -1);
        a.jcc(CC_NE, normal);
      }
      if (plan.modulo) a.movImm32(RDX, 0);
      else a.negR(RAX);
      if (plan.kind == DivisionPlan::Negate) {
        StoreGpr(op.dst, result);
        return;
      }
      a.jmp(done);
      a.bind(normal);
    }
    else a.movImm64(RCX, (uint64_t)op.immI64);

    a.cqo();
    a.idivR(RCX);
    a.testRR(RDX, RDX);
    a.jcc(CC_E, done);
    a.movRR(R8, RDX);
    a.xorRR(R8, RCX);
    a.jcc(CC_NS, done);
    if (plan.modulo) a.addRR(RDX, RCX);
    else a.subImm32(RAX, 1);
    a.bind(done);
    StoreGpr(op.dst, result);
  }

  CallLabels<Label> EmitCallBoundary (const IROp &op) {
    const CallPlan plan = ir.PlanCall(op);
    EmitSpill(plan.visibleMask, false);
    a.movMem64(R10, RBX, kOffCtxCi);
    a.movImm64(RAX, (uint64_t)(uintptr_t)plan.savedpc);
    a.storeMem64(R10, (int32_t)offsetof(CallInfo, u.l.savedpc), RAX);
    return { MakeDeopt(plan.before), MakeDeopt(plan.exception), MakeDeopt(plan.after) };
  }

  void EmitCallReturnCheck (const CallLabels<Label> &exits) {
    a.testR32(RAX);
    a.jcc(CC_L, exits.before);
    a.jcc(CC_G, exits.exception);
  }

  /* lua_sethook can enable tracing without changing the global IC epoch. */
  void EmitPostCallCheck (Label &after) {
    a.movMem64(R10, RBX, kOffCtxEpochPtr);
    a.cmpMem32Imm(R10, 0, (int32_t)ir.compiledEpoch);
    a.jcc(CC_NE, after);
    a.movMem64(R10, RBX, kOffCtxL);
    a.cmpMem32Imm(R10, (int32_t)offsetof(lua_State, hookmask), 0);
    a.jcc(CC_NE, after);
  }

  void EmitAll () {
    Label lblEntryFail, lblLoopBody, lblBackedge, lblExitOk, lblBreakExit, lblEpilogue;
    Label pcLabels[kMaxLoopBytecodes + 2];
    auto PcLbl = [&](int32_t targetPc) -> Label& {
      int32_t idx = targetPc - ir.loopStartPc;
      if (idx < 0 || idx >= kMaxLoopBytecodes + 2) {
        oom = true;
        a.buf.oom_ = true;
        return oomFallbackLbl;
      }
      return pcLabels[idx];
    };

    /* ---- Prologue ---- */
#if ZLUA_JIT_X64_WIN64
    a.push(RBX); a.push(RBP); a.push(RSI); a.push(RDI);
    a.push(R12); a.push(R13); a.push(R14); a.push(R15);
    a.subImm32(RSP, kFrameSize);
    for (int i = 0; i < 8; ++i)
      a.movapsStore(RSP, kOffXmmSave + i * 16, (uint8_t)(6 + i));
    a.movRR(RBX, RCX); /* RBX = ZLuaJitExecCtx *ctx */
#else
    a.push(RBX); a.push(RBP);
    a.push(R12); a.push(R13); a.push(R14); a.push(R15);
    a.subImm32(RSP, kFrameSize);
    a.movRR(RBX, RDI); /* RBX = ZLuaJitExecCtx *ctx (SysV arg1) */
#endif

    /* ---- Entry Guards (Hoisted ONCE before loop!) ---- */
    /* 1. Global IC epoch check */
    a.movMem64(RAX, RBX, kOffCtxEpochPtr);
    a.cmpMem32Imm(RAX, 0, (int32_t)ir.compiledEpoch);
    a.jcc(CC_NE, lblEntryFail);

    /* 2. Loop control variables */
    a.movMem64(R11, RBX, kOffCtxBase); /* R11 = base */
    const int32_t fbOff = ir.forBaseReg * kSizeTv;
    if (ir.loopKind == LOOP_INT_FOR) {
      a.cmpMem32Imm(R11, fbOff + kOffTvTt, LUA_TNUMINT);
      a.jcc(CC_NE, lblEntryFail);
      a.cmpMem32Imm(R11, fbOff + kSizeTv + kOffTvTt, LUA_TNUMINT);
      a.jcc(CC_NE, lblEntryFail);
      a.cmpMem32Imm(R11, fbOff + 2 * kSizeTv + kOffTvTt, LUA_TNUMINT);
      a.jcc(CC_NE, lblEntryFail);
      a.movMem64(R12, R11, fbOff + kOffTvVal);               /* idx */
      a.movMem64(R13, R11, fbOff + kSizeTv + kOffTvVal);     /* limit */
      a.movMem64(R14, R11, fbOff + 2 * kSizeTv + kOffTvVal); /* step */
      if (ir.stepSign > 0) {
        a.testRR(R14, R14);
        a.jcc(CC_LE, lblEntryFail);
        /* Guard signed overflow: limit <= INT64_MAX - step */
        a.movImm64(RAX, (uint64_t)INT64_MAX);
        a.subRR(RAX, R14);
        a.cmpRR(R13, RAX);
        a.jcc(CC_G, lblEntryFail);
      }
      else {
        a.testRR(R14, R14);
        a.jcc(CC_GE, lblEntryFail);
        /* Guard signed overflow: limit >= INT64_MIN - step */
        a.movImm64(RAX, (uint64_t)INT64_MIN);
        a.subRR(RAX, R14);
        a.cmpRR(R13, RAX);
        a.jcc(CC_L, lblEntryFail);
      }
    }
    else if (ir.loopKind == LOOP_FLOAT_FOR) {
      a.cmpMem32Imm(R11, fbOff + kOffTvTt, LUA_TNUMFLT);
      a.jcc(CC_NE, lblEntryFail);
      a.cmpMem32Imm(R11, fbOff + kSizeTv + kOffTvTt, LUA_TNUMFLT);
      a.jcc(CC_NE, lblEntryFail);
      a.cmpMem32Imm(R11, fbOff + 2 * kSizeTv + kOffTvTt, LUA_TNUMFLT);
      a.jcc(CC_NE, lblEntryFail);
      const uint8_t xIdx  = ra.floatLoopInXmm ? 12 : 1;
      const uint8_t xLim  = ra.floatLoopInXmm ? 13 : 2;
      const uint8_t xStep = ra.floatLoopInXmm ? 11 : 3;
      a.movsdLoad(xIdx,  R11, fbOff + kOffTvVal);
      a.movsdLoad(xLim,  R11, fbOff + kSizeTv + kOffTvVal);
      a.movsdLoad(xStep, R11, fbOff + 2 * kSizeTv + kOffTvVal);
      a.xorps(0, 0);
      if (ir.stepSign > 0) {
        /* Guard step > 0.0 (ordered, non-NaN) and idx <= limit (ordered, non-NaN). */
        a.ucomisd(xStep, 0);
        a.jcc(CC_BE, lblEntryFail); /* CF=1 (step<0 or NaN) or ZF=1 (step==0) */
        a.ucomisd(xLim, xIdx);
        a.jcc(CC_B, lblEntryFail);  /* CF=1 (limit < idx or NaN) */
      }
      else {
        /* Guard step < 0.0 (ordered, non-NaN) and limit <= idx (ordered, non-NaN). */
        a.ucomisd(0, xStep);
        a.jcc(CC_BE, lblEntryFail); /* CF=1 (0<step or NaN) or ZF=1 (step==0) */
        a.ucomisd(xIdx, xLim);
        a.jcc(CC_B, lblEntryFail);  /* CF=1 (idx < limit or NaN) */
      }
      if (!ra.floatLoopInXmm) {
        a.movsdStore(RSP, kOffLoopF64Idx,  xIdx);
        a.movsdStore(RSP, kOffLoopF64Lim,  xLim);
        a.movsdStore(RSP, kOffLoopF64Step, xStep);
      }
    }
    else if (ir.loopKind == LOOP_IPAIRS) {
      /* LOOP_IPAIRS:
       *   base[forBase]   == LUA_TLCF (ipairsaux)
       *   base[forBase+1] == plain Lua Table* (metatable == NULL) -> R13
       *   base[forBase+2] == LUA_TNUMINT >= 1 -> R12
       *   base[forBase+3] == LUA_TNUMINT == R12
       *   base[forBase+4] == ipairsValTt -> unboxed into vreg(forBase+4) when ipairsNvars == 2 */
      a.cmpMem32Imm(R11, fbOff + kOffTvTt, LUA_TLCF);
      a.jcc(CC_NE, lblEntryFail);
      a.movImm64(RAX, (uint64_t)(uintptr_t)ir.ipairsAuxPtr);
      a.cmpMem64R(R11, fbOff + kOffTvVal, RAX);
      a.jcc(CC_NE, lblEntryFail);

      a.cmpMem32Imm(R11, fbOff + kSizeTv + kOffTvTt, ctb(LUA_TTABLE));
      a.jcc(CC_NE, lblEntryFail);
      a.movMem64(R13, R11, fbOff + kSizeTv + kOffTvVal);
      a.cmpMem64Imm(R13, kOffTblMetatable, 0);
      a.jcc(CC_NE, lblEntryFail);

      a.cmpMem32Imm(R11, fbOff + 2 * kSizeTv + kOffTvTt, LUA_TNUMINT);
      a.jcc(CC_NE, lblEntryFail);
      a.cmpMem32Imm(R11, fbOff + 3 * kSizeTv + kOffTvTt, LUA_TNUMINT);
      a.jcc(CC_NE, lblEntryFail);
      a.movMem64(R12, R11, fbOff + 2 * kSizeTv + kOffTvVal);
      a.cmpImm32(R12, 1);
      a.jcc(CC_L, lblEntryFail);
      a.cmpMem64R(R11, fbOff + 3 * kSizeTv + kOffTvVal, R12);
      a.jcc(CC_NE, lblEntryFail);

      if (ir.ipairsNvars == 2) {
        const uint8_t valReg = (uint8_t)(ir.forBaseReg + 4);
        const int32_t valOff = (int32_t)valReg * kSizeTv;
        a.cmpMem32Imm(R11, valOff + kOffTvTt, ir.ipairsValTt);
        a.jcc(CC_NE, lblEntryFail);
        UnboxVerifiedTv(R11, valOff, ir.ipairsValTt, valReg);
      }
    }
    else {
      /* LOOP_PAIRS:
       *   base[forBase]   == LUA_TLCF (luaB_next)
       *   base[forBase+1] == plain hash Table* (metatable == NULL, sizearray == 0, node == ctx->pairsNodePtr) -> R13
       *   R12             = ctx->pairsStartIdx (0-based node index of current key)
       *   base[forBase+4] == ipairsValTt -> unboxed into vreg(forBase+4) when ipairsNvars == 2 */
      a.cmpMem32Imm(R11, fbOff + kOffTvTt, LUA_TLCF);
      a.jcc(CC_NE, lblEntryFail);
      a.movImm64(RAX, (uint64_t)(uintptr_t)ir.ipairsAuxPtr);
      a.cmpMem64R(R11, fbOff + kOffTvVal, RAX);
      a.jcc(CC_NE, lblEntryFail);

      a.cmpMem32Imm(R11, fbOff + kSizeTv + kOffTvTt, ctb(LUA_TTABLE));
      a.jcc(CC_NE, lblEntryFail);
      a.movMem64(R13, R11, fbOff + kSizeTv + kOffTvVal);
      a.cmpMem64Imm(R13, kOffTblMetatable, 0);
      a.jcc(CC_NE, lblEntryFail);
      a.cmpMem32Imm(R13, kOffTblSizearray, 0);
      a.jcc(CC_NE, lblEntryFail);
      a.movMem64(RAX, RBX, kOffCtxPairsNode);
      a.cmpMem64R(R13, kOffTblNode, RAX);
      a.jcc(CC_NE, lblEntryFail);

      a.movMem32(R12, RBX, kOffCtxPairsIdx); /* zero-extends >= 0 int32_t */
      if (ir.ipairsNvars == 2) {
        const uint8_t valReg = (uint8_t)(ir.forBaseReg + 4);
        const int32_t valOff = (int32_t)valReg * kSizeTv;
        a.cmpMem32Imm(R11, valOff + kOffTvTt, ir.ipairsValTt);
        a.jcc(CC_NE, lblEntryFail);
        UnboxVerifiedTv(R11, valOff, ir.ipairsValTt, valReg);
      }
    }

    /* 3. IR Entry Guards */
    for (int gi = 0; gi < ir.numGuards; ++gi) {
      const EntryGuard &g = ir.guards[gi];
      switch (g.kind) {
        case JG_REG_I64: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.cmpMem32Imm(R11, off + kOffTvTt, LUA_TNUMINT);
          a.jcc(CC_NE, lblEntryFail);
          a.movMem64(RAX, R11, off + kOffTvVal);
          StoreGpr(g.vreg, RAX);
          break;
        }
        case JG_REG_F64: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.cmpMem32Imm(R11, off + kOffTvTt, LUA_TNUMFLT);
          a.jcc(CC_NE, lblEntryFail);
          a.movsdLoad(0, R11, off + kOffTvVal);
          StoreF64(g.vreg, 0);
          break;
        }
        case JG_REG_BOOL: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.cmpMem32Imm(R11, off + kOffTvTt, LUA_TBOOLEAN);
          a.jcc(CC_NE, lblEntryFail);
          a.movMem32(RAX, R11, off + kOffTvVal);
          StoreGpr(g.vreg, RAX);
          break;
        }
        case JG_REG_TABLE: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.cmpMem32Imm(R11, off + kOffTvTt, ctb(LUA_TTABLE));
          a.jcc(CC_NE, lblEntryFail);
          a.movMem64(RAX, R11, off + kOffTvVal);
          if (g.ptrA) {
            a.movImm64(RCX, (uint64_t)(uintptr_t)g.ptrA);
            a.cmpRR(RAX, RCX);
            a.jcc(CC_NE, lblEntryFail);
          }
          StoreGpr(g.vreg, RAX);
          break;
        }
        case JG_REG_OPT_TABLE: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          Label lblIsTbl, lblOptDone;
          a.cmpMem32Imm(R11, off + kOffTvTt, ctb(LUA_TTABLE));
          a.jcc(CC_E, lblIsTbl);
          a.cmpMem32Imm(R11, off + kOffTvTt, LUA_TNIL);
          a.jcc(CC_NE, lblEntryFail);
          a.movImm32(RAX, 0);
          a.jmp(lblOptDone);
          a.bind(lblIsTbl);
          a.movMem64(RAX, R11, off + kOffTvVal);
          a.bind(lblOptDone);
          StoreGpr(g.vreg, RAX);
          break;
        }
        case JG_UPVAL_TABLE: {
          LoadUpvalPtr(R10, g.luaRegOrUv);
          a.cmpMem32Imm(R10, kOffTvTt, ctb(LUA_TTABLE));
          a.jcc(CC_NE, lblEntryFail);
          a.movMem64(RAX, R10, kOffTvVal);
          if (g.ptrA) {
            a.movImm64(RCX, (uint64_t)(uintptr_t)g.ptrA);
            a.cmpRR(RAX, RCX);
            a.jcc(CC_NE, lblEntryFail);
          }
          StoreGpr(g.vreg, RAX);
          break;
        }
        case JG_UPVAL_I64: {
          LoadUpvalPtr(R10, g.luaRegOrUv);
          a.cmpMem32Imm(R10, kOffTvTt, LUA_TNUMINT);
          a.jcc(CC_NE, lblEntryFail);
          a.movMem64(RAX, R10, kOffTvVal);
          StoreGpr(g.vreg, RAX);
          break;
        }
        case JG_UPVAL_F64: {
          LoadUpvalPtr(R10, g.luaRegOrUv);
          a.cmpMem32Imm(R10, kOffTvTt, LUA_TNUMFLT);
          a.jcc(CC_NE, lblEntryFail);
          a.movsdLoad(0, R10, kOffTvVal);
          StoreF64(g.vreg, 0);
          break;
        }
        case JG_UPVAL_BOOL: {
          LoadUpvalPtr(R10, g.luaRegOrUv);
          a.cmpMem32Imm(R10, kOffTvTt, LUA_TBOOLEAN);
          a.jcc(CC_NE, lblEntryFail);
          a.movMem32(RAX, R10, kOffTvVal);
          StoreGpr(g.vreg, RAX);
          break;
        }
#if ZLUA_VM_INLINE_VEC
        case JG_REG_ZVEC3: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.cmpMem32Imm(R11, off + kOffTvTt, (int32_t)g.u32A);
          a.jcc(CC_NE, lblEntryFail);
          a.movsdLoad(0, R11, off + kOffTvVal);
          a.movssLoad(1, R11, off + kOffTvZ);
          a.movlhps(0, 1); /* XMM0 = [x, y, z, 0] */
          StoreVec3(g.vreg, 0);
          break;
        }
        case JG_UPVAL_ZVEC3: {
          LoadUpvalPtr(R10, g.luaRegOrUv);
          a.cmpMem32Imm(R10, kOffTvTt, (int32_t)g.u32A);
          a.jcc(CC_NE, lblEntryFail);
          a.movsdLoad(0, R10, kOffTvVal);
          a.movssLoad(1, R10, kOffTvZ);
          a.movlhps(0, 1);
          StoreVec3(g.vreg, 0);
          break;
        }
#endif
        case JG_UPVAL_OBJ: {
          LoadUpvalPtr(R10, g.luaRegOrUv);
          GuardAndLoadObjFromTv(R10, g.ptrA, g.ptrB, g.vreg, lblEntryFail);
          break;
        }
        case JG_REG_OBJ: {
          a.leaDisp(R10, R11, (int32_t)g.luaRegOrUv * kSizeTv);
          GuardAndLoadObjFromTv(R10, g.ptrA, g.ptrB, g.vreg, lblEntryFail);
          break;
        }
        case JG_UPVAL_TABLE_PTR: {
          LoadUpvalPtr(R10, g.luaRegOrUv);
          a.cmpMem32Imm(R10, kOffTvTt, ctb(LUA_TTABLE));
          a.jcc(CC_NE, lblEntryFail);
          a.movImm64(RAX, (uint64_t)(uintptr_t)g.ptrA);
          a.cmpMem64R(R10, kOffTvVal, RAX);
          a.jcc(CC_NE, lblEntryFail);
          break;
        }
        case JG_UPVAL_TABLE_CHAIN: {
          LoadUpvalPtr(R10, g.luaRegOrUv);
          a.cmpMem32Imm(R10, kOffTvTt, ctb(LUA_TTABLE));
          a.jcc(CC_NE, lblEntryFail);
          a.movImm64(RAX, (uint64_t)(uintptr_t)g.ptrA);
          a.cmpMem64R(R10, kOffTvVal, RAX);
          a.jcc(CC_NE, lblEntryFail);
          a.cmpMem32Imm(RAX, kOffTblVer, (int32_t)g.u32A);
          a.jcc(CC_NE, lblEntryFail);
          a.movImm64(R10, (uint64_t)(uintptr_t)g.ptrB); /* slot TValue* */
          a.cmpMem32Imm(R10, kOffTvTt, ctb(LUA_TTABLE));
          a.jcc(CC_NE, lblEntryFail);
          a.movImm64(RAX, (uint64_t)(uintptr_t)g.ptrC);
          a.cmpMem64R(R10, kOffTvVal, RAX);
          a.jcc(CC_NE, lblEntryFail);
          break;
        }
        case JG_TABLE_SLOT_TABLE: {
          a.movImm64(RAX, (uint64_t)(uintptr_t)g.ptrA);
          a.cmpMem32Imm(RAX, kOffTblVer, (int32_t)g.u32A);
          a.jcc(CC_NE, lblEntryFail);
          a.movImm64(R10, (uint64_t)(uintptr_t)g.ptrB);
          a.cmpMem32Imm(R10, kOffTvTt, ctb(LUA_TTABLE));
          a.jcc(CC_NE, lblEntryFail);
          a.movImm64(RAX, (uint64_t)(uintptr_t)g.ptrC);
          a.cmpMem64R(R10, kOffTvVal, RAX);
          a.jcc(CC_NE, lblEntryFail);
          break;
        }
        case JG_REG_FUNC: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          if (g.ptrA) {
            a.cmpMem32Imm(R11, off + kOffTvTt, ctb(LUA_TCCL));
            a.jcc(CC_NE, lblEntryFail);
            a.movImm64(RAX, (uint64_t)(uintptr_t)g.ptrA);
            a.cmpMem64R(R11, off + kOffTvVal, RAX);
            a.jcc(CC_NE, lblEntryFail);
            break;
          }
          a.movMem32(RAX, R11, off + kOffTvTt);
          /* Check (tt & 0x0F) == LUA_TFUNCTION (6). */
          a.b2(0x83, 0xE0); a.b1(0x0F); /* and eax, 0x0F */
          a.cmpR32Imm(RAX, LUA_TFUNCTION);
          a.jcc(CC_NE, lblEntryFail);
          break;
        }
        case JG_TABLE_SHAPE: {
          a.movImm64(RAX, (uint64_t)(uintptr_t)g.ptrA);
          a.cmpMem32Imm(RAX, kOffTblVer, (int32_t)g.u32A);
          a.jcc(CC_NE, lblEntryFail);
          break;
        }
        case JG_REG_LCF: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.cmpMem32Imm(R11, off + kOffTvTt, LUA_TLCF);
          a.jcc(CC_NE, lblEntryFail);
          a.movImm64(RAX, (uint64_t)(uintptr_t)g.ptrA);
          a.cmpMem64R(R11, off + kOffTvVal, RAX);
          a.jcc(CC_NE, lblEntryFail);
          break;
        }
      }
    }

    /* ---- Hot Native Loop Body ---- */
    a.bind(lblLoopBody);

    for (int oi = 0; oi < ir.numOps; ++oi) {
      const IROp &op = ir.ops[oi];
      switch (op.op) {
        case JOP_LOAD_IMM_I64:
          a.movImm64(RAX, (uint64_t)op.immI64);
          StoreGpr(op.dst, RAX);
          break;
        case JOP_LOAD_IMM_F64: {
          uint64_t bits = 0;
          memcpy(&bits, &op.immF64, 8);
          a.movImm64(RAX, bits);
          a.movqGprToXmm(0, RAX);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_MOVE_I64:
          LoadGpr(RAX, op.srcA);
          StoreGpr(op.dst, RAX);
          break;
        case JOP_MOVE_F64:
          LoadF64(0, op.srcA);
          StoreF64(op.dst, 0);
          break;
        case JOP_MOVE_ZVEC3:
          LoadVec3(0, op.srcA);
          StoreVec3(op.dst, 0);
          break;
        case JOP_I64_TO_F64:
          LoadGpr(RAX, op.srcA);
          a.cvtsi2sd(0, RAX);
          StoreF64(op.dst, 0);
          break;

        case JOP_ADD_I64:
        case JOP_SUB_I64:
        case JOP_MUL_I64: {
          /* Direct in-place optimization when dst == srcA and pinned! */
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0 && op.srcA == op.dst) {
            Reg dr = (Reg)ra.gprOf[op.dst];
            if (op.srcB == kVRegImm) {
              if (op.op == JOP_ADD_I64 && op.immI64 >= INT32_MIN && op.immI64 <= INT32_MAX) {
                a.addImm32(dr, (int32_t)op.immI64);
              }
              else if (op.op == JOP_SUB_I64 && op.immI64 >= INT32_MIN && op.immI64 <= INT32_MAX) {
                a.subImm32(dr, (int32_t)op.immI64);
              }
              else {
                a.movImm64(RCX, (uint64_t)op.immI64);
                if (op.op == JOP_ADD_I64) a.addRR(dr, RCX);
                else if (op.op == JOP_SUB_I64) a.subRR(dr, RCX);
                else a.imulRR(dr, RCX);
              }
            }
            else if (op.srcB == kVRegLoopIdx) {
              if (op.op == JOP_ADD_I64) a.addRR(dr, R12);
              else if (op.op == JOP_SUB_I64) a.subRR(dr, R12);
              else a.imulRR(dr, R12);
            }
            else if (ra.gprOf[op.srcB] >= 0) {
              Reg sr = (Reg)ra.gprOf[op.srcB];
              if (op.op == JOP_ADD_I64) a.addRR(dr, sr);
              else if (op.op == JOP_SUB_I64) a.subRR(dr, sr);
              else a.imulRR(dr, sr);
            }
            else {
              LoadGpr(RCX, op.srcB);
              if (op.op == JOP_ADD_I64) a.addRR(dr, RCX);
              else if (op.op == JOP_SUB_I64) a.subRR(dr, RCX);
              else a.imulRR(dr, RCX);
            }
          }
          else {
            LoadGpr(RAX, op.srcA);
            if (op.srcB == kVRegImm) a.movImm64(RCX, (uint64_t)op.immI64);
            else LoadGpr(RCX, op.srcB);
            if (op.op == JOP_ADD_I64) a.addRR(RAX, RCX);
            else if (op.op == JOP_SUB_I64) a.subRR(RAX, RCX);
            else a.imulRR(RAX, RCX);
            StoreGpr(op.dst, RAX);
          }
          break;
        }

        case JOP_NEG_I64:
          LoadGpr(RAX, op.srcA);
          a.negR(RAX);
          StoreGpr(op.dst, RAX);
          break;
        case JOP_NEG_F64:
          LoadF64(0, op.srcA);
          a.movImm64(RAX, UINT64_C(1) << 63);
          a.movqGprToXmm(1, RAX);
          a.xorps(0, 1);
          StoreF64(op.dst, 0);
          break;
        case JOP_IDIV_I64:
        case JOP_MOD_I64:
          EmitDivision(op);
          break;

        case JOP_LOAD_IMM_BOOL:
          a.movImm32(RAX, op.immI64 ? 1u : 0u);
          StoreGpr(op.dst, RAX);
          break;
        case JOP_MOVE_BOOL:
        case JOP_MOVE_TABLE:
          LoadGpr(RAX, op.srcA);
          StoreGpr(op.dst, RAX);
          break;
        case JOP_NOT_VAL: {
          Label lblNonZero;
          LoadGpr(RCX, op.srcA);
          a.movImm32(RAX, 0);
          a.testRR(RCX, RCX);
          a.jcc(CC_NE, lblNonZero);
          a.movImm32(RAX, 1);
          a.bind(lblNonZero);
          StoreGpr(op.dst, RAX);
          break;
        }

        case JOP_BAND_I64:
        case JOP_BOR_I64:
        case JOP_BXOR_I64: {
          LoadGpr(RAX, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(RCX, (uint64_t)op.immI64);
          else LoadGpr(RCX, op.srcB);
          if (op.op == JOP_BAND_I64) a.andRR(RAX, RCX);
          else if (op.op == JOP_BOR_I64) a.orRR(RAX, RCX);
          else a.xorRR(RAX, RCX);
          StoreGpr(op.dst, RAX);
          break;
        }
        case JOP_BNOT_I64:
          LoadGpr(RAX, op.srcA);
          a.notR(RAX);
          StoreGpr(op.dst, RAX);
          break;
        case JOP_SHL_I64:
        case JOP_SHR_I64: {
          if (op.srcB == kVRegImm) {
            if (op.immI64 <= -64 || op.immI64 >= 64) {
              a.movImm32(RAX, 0);
            }
            else {
              int sh = (op.op == JOP_SHR_I64) ? -(int)op.immI64 : (int)op.immI64;
              LoadGpr(RAX, op.srcA);
              if (sh > 0) a.shlImm8(RAX, (uint8_t)sh);
              else if (sh < 0) a.shrImm8(RAX, (uint8_t)(-sh));
            }
            StoreGpr(op.dst, RAX);
          }
          else {
            Label lblRight, lblZero, lblDone;
            LoadGpr(RAX, op.srcA);
            LoadGpr(RCX, op.srcB);
            if (op.op == JOP_SHR_I64)
              a.negR(RCX);
            a.testRR(RCX, RCX);
            a.jcc(CC_L, lblRight);
            a.cmpImm32(RCX, 64);
            a.jcc(CC_AE, lblZero);
            a.shlCl(RAX);
            a.jmp(lblDone);
            a.bind(lblRight);
            a.negR(RCX);
            a.cmpImm32(RCX, 64);
            a.jcc(CC_AE, lblZero);
            a.shrCl(RAX);
            a.jmp(lblDone);
            a.bind(lblZero);
            a.movImm32(RAX, 0);
            a.bind(lblDone);
            StoreGpr(op.dst, RAX);
          }
          break;
        }

        case JOP_ADD_F64:
        case JOP_SUB_F64:
        case JOP_MUL_F64:
        case JOP_DIV_F64: {
          int sx = -1;
          if (op.srcB == kVRegLoopIdx) sx = ra.floatLoopInXmm ? 12 : -1;
          else if (op.srcB < kMaxVRegs) sx = ra.xmmOf[op.srcB];
          if (op.dst < kMaxVRegs && ra.xmmOf[op.dst] >= 0 && op.srcA == op.dst && sx >= 0) {
            uint8_t dx = (uint8_t)ra.xmmOf[op.dst];
            if (op.op == JOP_ADD_F64) a.addsd(dx, (uint8_t)sx);
            else if (op.op == JOP_SUB_F64) a.subsd(dx, (uint8_t)sx);
            else if (op.op == JOP_MUL_F64) a.mulsd(dx, (uint8_t)sx);
            else a.divsd(dx, (uint8_t)sx);
          }
          else {
            LoadF64(0, op.srcA);
            if (op.srcB == kVRegImm) {
              uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
              a.movImm64(RAX, bits); a.movqGprToXmm(1, RAX);
            }
            else {
              LoadF64(1, op.srcB);
            }
            if (op.op == JOP_ADD_F64) a.addsd(0, 1);
            else if (op.op == JOP_SUB_F64) a.subsd(0, 1);
            else if (op.op == JOP_MUL_F64) a.mulsd(0, 1);
            else a.divsd(0, 1);
            StoreF64(op.dst, 0);
          }
          break;
        }

        case JOP_ADD_ZVEC3:
        case JOP_SUB_ZVEC3: {
          if (op.dst < kMaxVRegs && ra.xmmOf[op.dst] >= 0 &&
              ra.xmmOf[op.srcA] >= 0 && ra.xmmOf[op.srcB] >= 0) {
            uint8_t dx = (uint8_t)ra.xmmOf[op.dst];
            uint8_t ax = (uint8_t)ra.xmmOf[op.srcA];
            uint8_t bx = (uint8_t)ra.xmmOf[op.srcB];
            if (dx == ax) {
              if (op.op == JOP_ADD_ZVEC3) a.addps(dx, bx);
              else a.subps(dx, bx);
            }
            else if (dx == bx && op.op == JOP_ADD_ZVEC3) {
              a.addps(dx, ax);
            }
            else if (dx != bx) {
              a.movapsRR(dx, ax);
              if (op.op == JOP_ADD_ZVEC3) a.addps(dx, bx);
              else a.subps(dx, bx);
            }
            else {
              a.movapsRR(0, ax);
              a.subps(0, bx);
              a.movapsRR(dx, 0);
            }
          }
          else {
            LoadVec3(0, op.srcA);
            LoadVec3(1, op.srcB);
            if (op.op == JOP_ADD_ZVEC3) a.addps(0, 1);
            else a.subps(0, 1);
            StoreVec3(op.dst, 0);
          }
          break;
        }

        case JOP_NEG_ZVEC3: {
          /* Negate 3 floats via XOR with sign-bit mask 0x80000000 in lanes 0..2. */
          LoadVec3(0, op.srcA);
          a.movImm64(RAX, 0x8000000080000000ull);
          a.movqGprToXmm(1, RAX);
          a.movImm32(RAX, (int32_t)0x80000000u);
          a.movdGprToXmm(2, RAX);
          a.movlhps(1, 2);
          a.xorps(0, 1);
          StoreVec3(op.dst, 0);
          break;
        }

        case JOP_MAKE_ZVEC3_IMM: {
          uint32_t fx = 0, fy = 0, fz = 0;
          memcpy(&fx, &op.immF3[0], 4);
          memcpy(&fy, &op.immF3[1], 4);
          memcpy(&fz, &op.immF3[2], 4);
          uint64_t xy = ((uint64_t)fy << 32) | (uint64_t)fx;
          a.movImm64(RAX, xy);
          a.movqGprToXmm(0, RAX);
          a.movImm32(RAX, (int32_t)fz);
          a.movdGprToXmm(1, RAX);
          a.movlhps(0, 1);
          StoreVec3(op.dst, 0);
          break;
        }

        case JOP_ZVEC3_GET_COMP: {
          uint8_t sx = (ra.xmmOf[op.srcA] >= 0) ? (uint8_t)ra.xmmOf[op.srcA] : 0;
          if (ra.xmmOf[op.srcA] < 0) LoadVec3(0, op.srcA);
          uint8_t dx = (op.dst < kMaxVRegs && ra.xmmOf[op.dst] >= 0) ? (uint8_t)ra.xmmOf[op.dst] : 0;
          if (op.u32A == 0) {
            a.cvtss2sd(dx, sx);
          }
          else if (op.u32A == 1) {
            a.movapsRR(1, sx);
            a.shufps(1, 1, 0x55); /* lane 1 -> lane 0 */
            a.cvtss2sd(dx, 1);
          }
          else {
            a.movhlps(1, sx); /* lane 2 -> lane 0 */
            a.cvtss2sd(dx, 1);
          }
          if (op.dst < kMaxVRegs && ra.xmmOf[op.dst] < 0) StoreF64(op.dst, dx);
          break;
        }

        /* ---- Direct C# Field / Static Loads & Stores ---- */
        case JOP_OBJ_GET_I32: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : RAX;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(RAX, op.srcA);
          Reg dstR = (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0) ? (Reg)ra.gprOf[op.dst] : RAX;
          a.movsxdMem32(dstR, objR, (int32_t)op.u32A);
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dstR);
          break;
        }
        case JOP_OBJ_GET_I64: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : RAX;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(RAX, op.srcA);
          Reg dstR = (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0) ? (Reg)ra.gprOf[op.dst] : RAX;
          a.movMem64(dstR, objR, (int32_t)op.u32A);
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dstR);
          break;
        }
        case JOP_OBJ_GET_F32: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : RAX;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(RAX, op.srcA);
          a.movssLoad(0, objR, (int32_t)op.u32A);
          a.cvtss2sd(0, 0);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_OBJ_GET_F64: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : RAX;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(RAX, op.srcA);
          a.movsdLoad(0, objR, (int32_t)op.u32A);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_OBJ_GET_ZVEC3: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : RAX;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(RAX, op.srcA);
          uint8_t dx = (op.dst < kMaxVRegs && ra.xmmOf[op.dst] >= 0) ? (uint8_t)ra.xmmOf[op.dst] : 0;
          a.movsdLoad(dx, objR, (int32_t)op.u32A);
          a.movssLoad(1, objR, (int32_t)op.u32A + 8);
          a.movlhps(dx, 1);
          if (op.dst < kMaxVRegs && ra.xmmOf[op.dst] < 0) StoreVec3(op.dst, dx);
          break;
        }

        case JOP_OBJ_SET_I32: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : R8;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(R8, op.srcA);
          if (op.srcB == kVRegImm) {
            if (op.immI64 < INT32_MIN || op.immI64 > INT32_MAX) {
              Label &fail = MakeDeopt(op.GuardExit());
              a.jmp(fail);
            }
            else {
              a.storeMem32Imm(objR, (int32_t)op.u32A, (int32_t)op.immI64);
            }
          }
          else {
            Label &fail = MakeDeopt(op.GuardExit());
            LoadGpr(RAX, op.srcB);
            GuardInt32(RAX, fail);
            a.storeMem32(objR, (int32_t)op.u32A, RAX);
          }
          break;
        }
        case JOP_OBJ_SET_I64: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : R8;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(R8, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(RAX, (uint64_t)op.immI64);
          else LoadGpr(RAX, op.srcB);
          a.storeMem64(objR, (int32_t)op.u32A, RAX);
          break;
        }
        case JOP_OBJ_SET_F32: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : R8;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(R8, op.srcA);
          LoadF64(0, op.srcB);
          a.cvtsd2ss(0, 0);
          a.movssStore(objR, (int32_t)op.u32A, 0);
          break;
        }
        case JOP_OBJ_SET_F64: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : R8;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(R8, op.srcA);
          LoadF64(0, op.srcB);
          a.movsdStore(objR, (int32_t)op.u32A, 0);
          break;
        }

        case JOP_STATIC_GET_I32: {
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);
          Reg dstR = (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0) ? (Reg)ra.gprOf[op.dst] : RAX;
          a.movsxdMem32(dstR, RCX, 0);
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dstR);
          break;
        }
        case JOP_STATIC_GET_I64: {
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);
          Reg dstR = (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0) ? (Reg)ra.gprOf[op.dst] : RAX;
          a.movMem64(dstR, RCX, 0);
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dstR);
          break;
        }
        case JOP_STATIC_GET_F32: {
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);
          a.movssLoad(0, RCX, 0);
          a.cvtss2sd(0, 0);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_STATIC_GET_F64: {
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);
          a.movsdLoad(0, RCX, 0);
          StoreF64(op.dst, 0);
          break;
        }

        /* ---- SZARRAY & List<T> Bounds-Checked Accesses ---- */
        case JOP_INDEX_GET: case JOP_INDEX_SET: {
          Label &fail = MakeDeopt(op.GuardExit());
          const bool write = op.op == JOP_INDEX_SET;
          Reg obj = ra.gprOf[op.srcA] >= 0 ? (Reg)ra.gprOf[op.srcA] : R8;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(R8, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(RAX, (uint64_t)op.immI64);
          else LoadGpr(RAX, op.srcB);
          Reg array = obj;
          if (op.indexIsList) {
            a.movMem32(RCX, obj, (int32_t)op.u32B);
            a.testR32(RCX);
            a.jcc(CC_LE, fail);
            a.cmpRR(RAX, RCX);
            a.jcc(CC_AE, fail);
            array = RDX;
            a.movMem64(array, obj, (int32_t)op.u32A);
            a.testRR(array, array);
            a.jcc(CC_E, fail);
          }
          a.movMem64(RCX, array, (int32_t)g_zlua_rt_layout.arrayLenOffset);
          a.cmpRR(RAX, RCX);
          a.jcc(CC_AE, fail);

          const int32_t data = (int32_t)g_zlua_rt_layout.arrayDataOffset;
          if (op.indexIsVec3) {
            a.leaScale(RCX, RAX, RAX, 1, 0);
            a.leaScale(RCX, array, RCX, 2, data);
            if (write) {
              uint8_t sx = ra.xmmOf[op.srcC] >= 0 ? (uint8_t)ra.xmmOf[op.srcC] : 0;
              if (ra.xmmOf[op.srcC] < 0) LoadVec3(0, op.srcC);
              a.movsdStore(RCX, 0, sx);
              a.movhlps(1, sx);
              a.movssStore(RCX, 8, 1);
            }
            else {
              uint8_t dx = ra.xmmOf[op.dst] >= 0 ? (uint8_t)ra.xmmOf[op.dst] : 0;
              a.movsdLoad(dx, RCX, 0);
              a.movssLoad(1, RCX, 8);
              a.movlhps(dx, 1);
              if (ra.xmmOf[op.dst] < 0) StoreVec3(op.dst, dx);
            }
          }
          else if (write) {
            if (op.srcC == kVRegImm) a.movImm64(R9, (uint64_t)op.immI64B);
            else LoadGpr(R9, op.srcC);
            GuardInt32(R9, fail);
            a.storeIdx4(array, RAX, data, R9);
          }
          else {
            Reg dst = ra.gprOf[op.dst] >= 0 ? (Reg)ra.gprOf[op.dst] : RAX;
            a.movsxdIdx4(dst, array, RAX, data);
            if (ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dst);
          }
          if (write && op.indexIsList) a.incMem32(obj, (int32_t)op.u32C);
          break;
        }

        /* ---- Exception-Safe C# Trampoline Calls ---- */
        case JOP_CALL_INST_I4_I4_R4: {
          const auto exits = EmitCallBoundary(op);
          /* Check int32 range on a0 and a1 before calling C#. */
#if ZLUA_JIT_X64_WIN64
          if (op.srcB == kVRegImm) a.movImm64(R9, (uint64_t)op.immI64);
          else LoadGpr(R9, op.srcB);
          GuardInt32(R9, exits.before);
          if (op.srcC == kVRegImm) a.movImm64(RAX, (uint64_t)op.immI64B);
          else LoadGpr(RAX, op.srcC);
          GuardInt32(RAX, exits.before);
          a.storeMem32(RSP, 0x20, RAX);                      /* arg5: int32 a1 */
          a.leaDisp(RAX, RSP, kOffOutRet);
          a.storeMem64(RSP, 0x28, RAX);                      /* arg6: &outRet */
          a.leaDisp(RAX, RSP, kOffOutExc);
          a.storeMem64(RSP, 0x30, RAX);                      /* arg7: &outExc */
          LoadGpr(R8, op.srcA);                              /* arg3: self */
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);     /* arg1: fnPtr */
          a.movImm64(RDX, (uint64_t)(uintptr_t)op.ptrB);     /* arg2: methodInfo */
#else
          if (op.srcB == kVRegImm) a.movImm64(RCX, (uint64_t)op.immI64);
          else LoadGpr(RCX, op.srcB);                        /* arg4: int32 a0 */
          GuardInt32(RCX, exits.before);
          if (op.srcC == kVRegImm) a.movImm64(R8, (uint64_t)op.immI64B);
          else LoadGpr(R8, op.srcC);                         /* arg5: int32 a1 */
          GuardInt32(R8, exits.before);
          a.leaDisp(R9, RSP, kOffOutRet);                    /* arg6: &outRet */
          a.leaDisp(RAX, RSP, kOffOutExc);
          a.storeMem64(RSP, 0x00, RAX);                      /* arg7: &outExc */
          LoadGpr(RDX, op.srcA);                             /* arg3: self */
          a.movImm64(RDI, (uint64_t)(uintptr_t)op.ptrA);     /* arg1: fnPtr */
          a.movImm64(RSI, (uint64_t)(uintptr_t)op.ptrB);     /* arg2: methodInfo */
#endif
          a.movImm64(R10, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_i4_i4_r4);
          a.callReg(R10);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) {
            a.movsxdMem32(RCX, RSP, kOffOutRet);
            StoreGpr(op.dst, RCX);
          }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_INST_OBJ_R4: {
          const auto exits = EmitCallBoundary(op);
#if ZLUA_JIT_X64_WIN64
          a.leaDisp(RAX, RSP, kOffOutRet);
          a.storeMem64(RSP, 0x20, RAX);
          a.leaDisp(RAX, RSP, kOffOutExc);
          a.storeMem64(RSP, 0x28, RAX);
          LoadGpr(R8, op.srcA);
          LoadGpr(R9, op.srcB);
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(RDX, (uint64_t)(uintptr_t)op.ptrB);
#else
          LoadGpr(RDX, op.srcA);                             /* arg3: self */
          LoadGpr(RCX, op.srcB);                             /* arg4: arg0 */
          a.leaDisp(R8, RSP, kOffOutRet);                    /* arg5: &outRet */
          a.leaDisp(R9, RSP, kOffOutExc);                    /* arg6: &outExc */
          a.movImm64(RDI, (uint64_t)(uintptr_t)op.ptrA);     /* arg1: fnPtr */
          a.movImm64(RSI, (uint64_t)(uintptr_t)op.ptrB);     /* arg2: methodInfo */
#endif
          a.movImm64(R10, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_obj_r4);
          a.callReg(R10);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) {
            a.movsxdMem32(RCX, RSP, kOffOutRet);
            StoreGpr(op.dst, RCX);
          }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_INST_I4_R4: {
          const auto exits = EmitCallBoundary(op);
#if ZLUA_JIT_X64_WIN64
          if (op.srcB == kVRegImm) a.movImm64(R9, (uint64_t)op.immI64);
          else LoadGpr(R9, op.srcB);
          GuardInt32(R9, exits.before);
          a.leaDisp(RAX, RSP, kOffOutRet);
          a.storeMem64(RSP, 0x20, RAX);
          a.leaDisp(RAX, RSP, kOffOutExc);
          a.storeMem64(RSP, 0x28, RAX);
          LoadGpr(R8, op.srcA);
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(RDX, (uint64_t)(uintptr_t)op.ptrB);
#else
          if (op.srcB == kVRegImm) a.movImm64(RCX, (uint64_t)op.immI64);
          else LoadGpr(RCX, op.srcB);                        /* arg4: int32 a0 */
          GuardInt32(RCX, exits.before);
          LoadGpr(RDX, op.srcA);                             /* arg3: self */
          a.leaDisp(R8, RSP, kOffOutRet);                    /* arg5: &outRet */
          a.leaDisp(R9, RSP, kOffOutExc);                    /* arg6: &outExc */
          a.movImm64(RDI, (uint64_t)(uintptr_t)op.ptrA);     /* arg1: fnPtr */
          a.movImm64(RSI, (uint64_t)(uintptr_t)op.ptrB);     /* arg2: methodInfo */
#endif
          a.movImm64(R10, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_i4_r4);
          a.callReg(R10);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) {
            a.movsxdMem32(RCX, RSP, kOffOutRet);
            StoreGpr(op.dst, RCX);
          }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_STATIC_I4_I4_R4: {
          const auto exits = EmitCallBoundary(op);
#if ZLUA_JIT_X64_WIN64
          if (op.srcA == kVRegImm) a.movImm64(R8, (uint64_t)op.immI64);
          else LoadGpr(R8, op.srcA);
          GuardInt32(R8, exits.before);
          if (op.srcB == kVRegImm) a.movImm64(R9, (uint64_t)op.immI64B);
          else LoadGpr(R9, op.srcB);
          GuardInt32(R9, exits.before);
          a.leaDisp(RAX, RSP, kOffOutRet);
          a.storeMem64(RSP, 0x20, RAX);
          a.leaDisp(RAX, RSP, kOffOutExc);
          a.storeMem64(RSP, 0x28, RAX);
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(RDX, (uint64_t)(uintptr_t)op.ptrB);
#else
          if (op.srcA == kVRegImm) a.movImm64(RDX, (uint64_t)op.immI64);
          else LoadGpr(RDX, op.srcA);                        /* arg3: int32 a0 */
          GuardInt32(RDX, exits.before);
          if (op.srcB == kVRegImm) a.movImm64(RCX, (uint64_t)op.immI64B);
          else LoadGpr(RCX, op.srcB);                        /* arg4: int32 a1 */
          GuardInt32(RCX, exits.before);
          a.leaDisp(R8, RSP, kOffOutRet);                    /* arg5: &outRet */
          a.leaDisp(R9, RSP, kOffOutExc);                    /* arg6: &outExc */
          a.movImm64(RDI, (uint64_t)(uintptr_t)op.ptrA);     /* arg1: fnPtr */
          a.movImm64(RSI, (uint64_t)(uintptr_t)op.ptrB);     /* arg2: methodInfo */
#endif
          a.movImm64(R10, (uint64_t)(uintptr_t)&zlua_jit_tramp_static_i4_i4_r4);
          a.callReg(R10);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) {
            a.movsxdMem32(RCX, RSP, kOffOutRet);
            StoreGpr(op.dst, RCX);
          }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_INST_V3_RV3: {
          const auto exits = EmitCallBoundary(op);
          LoadVec3(0, op.srcB);
          a.movapsStore(RSP, kOffInVec3, 0);
#if ZLUA_JIT_X64_WIN64
          a.leaDisp(RAX, RSP, kOffOutVec3);
          a.storeMem64(RSP, 0x20, RAX);
          a.leaDisp(RAX, RSP, kOffOutExc);
          a.storeMem64(RSP, 0x28, RAX);
          LoadGpr(R8, op.srcA);
          a.leaDisp(R9, RSP, kOffInVec3);
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(RDX, (uint64_t)(uintptr_t)op.ptrB);
#else
          LoadGpr(RDX, op.srcA);                             /* arg3: self */
          a.leaDisp(RCX, RSP, kOffInVec3);                   /* arg4: &inVec3 */
          a.leaDisp(R8, RSP, kOffOutVec3);                   /* arg5: &outVec3 */
          a.leaDisp(R9, RSP, kOffOutExc);                    /* arg6: &outExc */
          a.movImm64(RDI, (uint64_t)(uintptr_t)op.ptrA);     /* arg1: fnPtr */
          a.movImm64(RSI, (uint64_t)(uintptr_t)op.ptrB);     /* arg2: methodInfo */
#endif
          a.movImm64(R10, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_v3_rv3);
          a.callReg(R10);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) {
            a.movsdLoad(0, RSP, kOffOutVec3);
            a.movssLoad(1, RSP, kOffOutVec3 + 8);
            a.movlhps(0, 1);
            StoreVec3(op.dst, 0);
          }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_INST_STR_R4: {
          const auto exits = EmitCallBoundary(op);
#if ZLUA_JIT_X64_WIN64
          a.leaDisp(RAX, RSP, kOffOutRet);
          a.storeMem64(RSP, 0x20, RAX);
          a.leaDisp(RAX, RSP, kOffOutExc);
          a.storeMem64(RSP, 0x28, RAX);
          LoadGpr(R8, op.srcA);
          a.movImm64(R9, (uint64_t)(uintptr_t)op.ptrC); /* TString* */
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(RDX, (uint64_t)(uintptr_t)op.ptrB);
#else
          LoadGpr(RDX, op.srcA);                             /* arg3: self */
          a.movImm64(RCX, (uint64_t)(uintptr_t)op.ptrC);     /* arg4: TString* */
          a.leaDisp(R8, RSP, kOffOutRet);                    /* arg5: &outRet */
          a.leaDisp(R9, RSP, kOffOutExc);                    /* arg6: &outExc */
          a.movImm64(RDI, (uint64_t)(uintptr_t)op.ptrA);     /* arg1: fnPtr */
          a.movImm64(RSI, (uint64_t)(uintptr_t)op.ptrB);     /* arg2: methodInfo */
#endif
          a.movImm64(R10, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_str_r4);
          a.callReg(R10);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) {
            a.movsxdMem32(RCX, RSP, kOffOutRet);
            StoreGpr(op.dst, RCX);
          }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_EVENT: {
          const auto exits = EmitCallBoundary(op);
          /* Reload fresh base = ctx->ci->u.l.base to compute &base[cbLuaReg]. */
          a.movMem64(R10, RBX, kOffCtxCi);
          a.movMem64(R11, R10, kOffCiBase);
#if ZLUA_JIT_X64_WIN64
          a.leaDisp(RAX, R11, (int32_t)op.u32A * kSizeTv);
          a.storeMem64(RSP, 0x20, RAX);                     /* arg5: cbTv */
          a.movImm64(RAX, (uint64_t)(uintptr_t)op.ptrC);
          a.storeMem64(RSP, 0x28, RAX);                     /* arg6: eventContext */
          a.leaDisp(RAX, RSP, kOffOutExc);
          a.storeMem64(RSP, 0x30, RAX);                     /* arg7: &outExc */
          a.movMem64(RCX, RBX, kOffCtxL);                   /* arg1: L */
          a.movImm64(RDX, (uint64_t)(uintptr_t)op.ptrA);    /* arg2: accessorFn */
          a.movImm64(R8,  (uint64_t)(uintptr_t)op.ptrB);    /* arg3: accessorMethod */
          LoadGpr(R9, op.srcA);                             /* arg4: self */
#else
          a.leaDisp(R8, R11, (int32_t)op.u32A * kSizeTv);   /* arg5: cbTv */
          a.movImm64(R9, (uint64_t)(uintptr_t)op.ptrC);     /* arg6: eventContext */
          a.leaDisp(RAX, RSP, kOffOutExc);
          a.storeMem64(RSP, 0x00, RAX);                     /* arg7: &outExc */
          a.movMem64(RDI, RBX, kOffCtxL);                   /* arg1: L */
          a.movImm64(RSI, (uint64_t)(uintptr_t)op.ptrA);    /* arg2: accessorFn */
          a.movImm64(RDX, (uint64_t)(uintptr_t)op.ptrB);    /* arg3: accessorMethod */
          LoadGpr(RCX, op.srcA);                            /* arg4: self */
#endif
          a.movImm64(R10, (uint64_t)(uintptr_t)&zlua_jit_tramp_event);
          a.callReg(R10);
          EmitCallReturnCheck(exits);
          EmitPostCallCheck(exits.after);
          break;
        }

        /* ---- Phase 3A/3B: Pure Lua Array / Table Field Ops ---- */
        case JOP_LUA_ARR_GET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          Reg tblR = R8;
          if (op.srcA == kVRegImm) {
            a.movImm64(tblR, (uint64_t)(uintptr_t)op.ptrA);
          }
          else {
            tblR = (op.srcA < kMaxVRegs && ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : R8;
            if (op.srcA >= kMaxVRegs || ra.gprOf[op.srcA] < 0) LoadGpr(R8, op.srcA);
            if (op.u32B & 2u) {
              a.testRR(tblR, tblR);
              a.jcc(CC_E, deoptLbl);
            }
          }
          if (op.srcB == kVRegImm) a.movImm64(RCX, (uint64_t)op.immI64);
          else LoadGpr(RCX, op.srcB);
          a.subImm32(RCX, 1); /* 0-based unsigned index */
          a.movMem32(RDX, tblR, kOffTblSizearray); /* zero-extends uint32_t sizearray */
          a.cmpRR(RCX, RDX);
          a.jcc(CC_AE, deoptLbl);

          a.movMem64(R9, tblR, kOffTblArray);
          a.shlImm8(RCX, 4); /* * sizeof(TValue) (16) */
          a.addRR(R9, RCX);  /* R9 = &h->array[idx - 1] */
          if (op.u32B & 1u) {
            /* JV_OPT_TABLE: allow LUA_TTABLE (u32A) OR (LUA_TNIL when h->metatable == NULL). */
            Label lblGotTbl, lblDone;
            a.cmpMem32Imm(R9, kOffTvTt, (int32_t)op.u32A);
            a.jcc(CC_E, lblGotTbl);
            a.cmpMem32Imm(R9, kOffTvTt, LUA_TNIL);
            a.jcc(CC_NE, deoptLbl);
            a.cmpMem64Imm(tblR, kOffTblMetatable, 0);
            a.jcc(CC_NE, deoptLbl);
            a.movImm32(RAX, 0);
            StoreGpr(op.dst, RAX);
            a.jmp(lblDone);
            a.bind(lblGotTbl);
            UnboxVerifiedTv(R9, 0, (int32_t)op.u32A, op.dst);
            a.bind(lblDone);
          }
          else {
            a.cmpMem32Imm(R9, kOffTvTt, (int32_t)op.u32A);
            a.jcc(CC_NE, deoptLbl);
            UnboxVerifiedTv(R9, 0, (int32_t)op.u32A, op.dst);
          }
          break;
        }

        case JOP_LUA_ARR_SET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          Reg tblR = R8;
          if (op.srcA == kVRegImm) {
            a.movImm64(tblR, (uint64_t)(uintptr_t)op.ptrA);
          }
          else {
            tblR = (op.srcA < kMaxVRegs && ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : R8;
            if (op.srcA >= kMaxVRegs || ra.gprOf[op.srcA] < 0) LoadGpr(R8, op.srcA);
            if (op.u32B & 2u) {
              a.testRR(tblR, tblR);
              a.jcc(CC_E, deoptLbl);
            }
          }
          /* Guard plain mutable Lua table: zlua_mt_kind == 0 and no frozen/mutation/compact flags. */
          a.movzxByteMem(RAX, tblR, kOffTblMtKind);
          a.testR32(RAX);
          a.jcc(CC_NE, deoptLbl);
          a.movzxByteMem(RAX, tblR, kOffTblIcCached);
          a.b2(0xA8, (uint8_t)(ZLUA_WATCH_FROZEN | ZLUA_WATCH_MUTATION | ZLUA_WATCH_COMPACT_HASH)); /* test al, imm8 */
          a.jcc(CC_NE, deoptLbl);

          if (op.srcB == kVRegImm) a.movImm64(RCX, (uint64_t)op.immI64);
          else LoadGpr(RCX, op.srcB);
          a.subImm32(RCX, 1);
          a.movMem32(RDX, tblR, kOffTblSizearray);
          a.cmpRR(RCX, RDX);
          a.jcc(CC_AE, deoptLbl);

          a.movMem64(R9, tblR, kOffTblArray);
          a.shlImm8(RCX, 4);
          a.addRR(R9, RCX); /* R9 = &h->array[idx - 1] */

          /* If h->metatable != NULL, existing slot must be non-nil so __newindex is never bypassed. */
          Label lblSlotWritable;
          a.cmpMem64Imm(tblR, kOffTblMetatable, 0);
          a.jcc(CC_E, lblSlotWritable);
          a.cmpMem32Imm(R9, kOffTvTt, LUA_TNIL);
          a.jcc(CC_E, deoptLbl);
          a.bind(lblSlotWritable);

          if (op.u32A == LUA_TNUMFLT) {
            if (op.srcC == kVRegImm) {
              uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
              a.movImm64(RAX, bits);
              a.storeMem64(R9, kOffTvVal, RAX);
            }
            else {
              LoadF64(0, op.srcC);
              a.movsdStore(R9, kOffTvVal, 0);
            }
            a.storeMem32Imm(R9, kOffTvTt, LUA_TNUMFLT);
          }
          else if (op.u32A == LUA_TBOOLEAN) {
            if (op.srcC == kVRegImm) a.storeMem32Imm(R9, kOffTvVal, op.immI64B ? 1 : 0);
            else { LoadGpr(RAX, op.srcC); a.storeMem32(R9, kOffTvVal, RAX); }
            a.storeMem32Imm(R9, kOffTvTt, LUA_TBOOLEAN);
          }
          else {
            if (op.srcC == kVRegImm) {
              a.movImm64(RAX, (uint64_t)op.immI64B);
              a.storeMem64(R9, kOffTvVal, RAX);
            }
            else {
              LoadGpr(RAX, op.srcC);
              a.storeMem64(R9, kOffTvVal, RAX);
            }
            a.storeMem32Imm(R9, kOffTvTt, LUA_TNUMINT);
          }
          break;
        }

        case JOP_LUA_SLOT_GET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          if (op.u32B != 0) {
            a.movImm64(R8, (uint64_t)(uintptr_t)op.ptrB);
            a.cmpMem32Imm(R8, kOffTblVer, (int32_t)op.u32C);
            a.jcc(CC_NE, deoptLbl);
          }
          a.movImm64(R9, (uint64_t)(uintptr_t)op.ptrA);
          a.cmpMem32Imm(R9, kOffTvTt, (int32_t)op.u32A);
          a.jcc(CC_NE, deoptLbl);
          UnboxVerifiedTv(R9, 0, (int32_t)op.u32A, op.dst);
          break;
        }

        case JOP_LUA_HINT_GET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          Reg tblR = (op.srcA < kMaxVRegs && ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : R8;
          if (op.srcA >= kMaxVRegs || ra.gprOf[op.srcA] < 0) LoadGpr(R8, op.srcA);
          if (op.indexIsList) {
            a.testRR(tblR, tblR);
            a.jcc(CC_E, deoptLbl);
          }
          a.cmpMem64Imm(tblR, kOffTblLastfree, 0);
          a.jcc(CC_E, deoptLbl);

          a.movMem64(R9, tblR, kOffTblNode);
          Label lblCompact, lblCapOk;
          a.movzxByteMem(RAX, tblR, kOffTblIcCached);
          a.b2(0xA8, (uint8_t)ZLUA_WATCH_COMPACT_HASH); /* test al, ZLUA_WATCH_COMPACT_HASH */
          a.jcc(CC_NE, lblCompact);
          if (op.u32B > 0) {
            a.movzxByteMem(RDX, tblR, kOffTblLsizenode);
            a.cmpR32Imm(RDX, (int32_t)op.u32B);
            a.jcc(CC_B, deoptLbl);
          }
          a.jmp(lblCapOk);
          a.bind(lblCompact);
          a.movMem64(RDX, tblR, kOffTblLastfree);
          a.subRR(RDX, R9);
          a.cmpImm32(RDX, (int32_t)op.u32A);
          a.jcc(CC_BE, deoptLbl);
          a.bind(lblCapOk);

          if (op.u32A != 0)
            a.addImm32(R9, (int32_t)op.u32A); /* R9 = (uint8_t*)h->node + byteOffset */
          a.cmpMem32Imm(R9, kOffNodeKeyTt, ctb(LUA_TSHRSTR));
          a.jcc(CC_NE, deoptLbl);
          a.movImm64(RAX, (uint64_t)(uintptr_t)op.ptrA);
          a.cmpMem64R(R9, kOffNodeKeyVal, RAX);
          a.jcc(CC_NE, deoptLbl);
          a.cmpMem32Imm(R9, kOffNodeVal + kOffTvTt, (int32_t)op.u32C);
          a.jcc(CC_NE, deoptLbl);
          UnboxVerifiedTv(R9, kOffNodeVal, (int32_t)op.u32C, op.dst);
          break;
        }

        case JOP_LUA_HINT_SET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          Reg tblR = (op.srcA < kMaxVRegs && ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : R8;
          if (op.srcA >= kMaxVRegs || ra.gprOf[op.srcA] < 0) LoadGpr(R8, op.srcA);
          if (op.indexIsList) {
            a.testRR(tblR, tblR);
            a.jcc(CC_E, deoptLbl);
          }
          a.movzxByteMem(RAX, tblR, kOffTblMtKind);
          a.testR32(RAX);
          a.jcc(CC_NE, deoptLbl);
          a.movzxByteMem(RAX, tblR, kOffTblIcCached);
          a.b2(0xA8, (uint8_t)(ZLUA_WATCH_FROZEN | ZLUA_WATCH_MUTATION | ZLUA_WATCH_COMPACT_HASH));
          a.jcc(CC_NE, deoptLbl);
          a.cmpMem64Imm(tblR, kOffTblLastfree, 0);
          a.jcc(CC_E, deoptLbl);
          if (op.u32B > 0) {
            a.movzxByteMem(RDX, tblR, kOffTblLsizenode);
            a.cmpR32Imm(RDX, (int32_t)op.u32B);
            a.jcc(CC_B, deoptLbl);
          }
          a.movMem64(R9, tblR, kOffTblNode);
          if (op.u32A != 0)
            a.addImm32(R9, (int32_t)op.u32A);
          a.cmpMem32Imm(R9, kOffNodeKeyTt, ctb(LUA_TSHRSTR));
          a.jcc(CC_NE, deoptLbl);
          a.movImm64(RAX, (uint64_t)(uintptr_t)op.ptrA);
          a.cmpMem64R(R9, kOffNodeKeyVal, RAX);
          a.jcc(CC_NE, deoptLbl);
          a.cmpMem32Imm(R9, kOffNodeVal + kOffTvTt, LUA_TNIL);
          a.jcc(CC_E, deoptLbl);

          if (op.u32C == LUA_TNUMFLT) {
            if (op.srcB == kVRegImm) {
              uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
              a.movImm64(RAX, bits);
              a.storeMem64(R9, kOffNodeVal + kOffTvVal, RAX);
            }
            else {
              LoadF64(0, op.srcB);
              a.movsdStore(R9, kOffNodeVal + kOffTvVal, 0);
            }
            a.storeMem32Imm(R9, kOffNodeVal + kOffTvTt, LUA_TNUMFLT);
          }
          else if (op.u32C == LUA_TBOOLEAN) {
            if (op.srcB == kVRegImm) a.storeMem32Imm(R9, kOffNodeVal + kOffTvVal, op.immI64 ? 1 : 0);
            else { LoadGpr(RAX, op.srcB); a.storeMem32(R9, kOffNodeVal + kOffTvVal, RAX); }
            a.storeMem32Imm(R9, kOffNodeVal + kOffTvTt, LUA_TBOOLEAN);
          }
          else {
            if (op.srcB == kVRegImm) {
              a.movImm64(RAX, (uint64_t)op.immI64);
              a.storeMem64(R9, kOffNodeVal + kOffTvVal, RAX);
            }
            else {
              LoadGpr(RAX, op.srcB);
              a.storeMem64(R9, kOffNodeVal + kOffTvVal, RAX);
            }
            a.storeMem32Imm(R9, kOffNodeVal + kOffTvTt, LUA_TNUMINT);
          }
          break;
        }

        /* ---- Phase 3B: Intra-loop Forward Control Flow ---- */
        case JOP_PC_LABEL:
          a.bind(PcLbl((int32_t)op.u32A));
          break;
        case JOP_JMP:
          a.jmp(PcLbl((int32_t)op.u32A));
          break;
        case JOP_TEST_NZ_JMP: {
          LoadGpr(RAX, op.srcA);
          a.testRR(RAX, RAX);
          a.jcc(op.u32B ? CC_NE : CC_E, PcLbl((int32_t)op.u32A));
          break;
        }
        case JOP_MATH_SQRT_F64: {
          uint8_t sx = (ra.xmmOf[op.srcA] >= 0) ? (uint8_t)ra.xmmOf[op.srcA] : 0;
          if (ra.xmmOf[op.srcA] < 0) LoadF64(0, op.srcA);
          uint8_t dx = (op.dst < kMaxVRegs && ra.xmmOf[op.dst] >= 0) ? (uint8_t)ra.xmmOf[op.dst] : 0;
          a.sqrtsd(dx, sx);
          if (op.dst < kMaxVRegs && ra.xmmOf[op.dst] < 0) StoreF64(op.dst, dx);
          break;
        }
        case JOP_MATH_ABS_I64: {
          LoadGpr(RAX, op.srcA);
          a.cqo();
          a.xorRR(RAX, RDX);
          a.subRR(RAX, RDX);
          StoreGpr(op.dst, RAX);
          break;
        }
        case JOP_MATH_ABS_F64: {
          LoadF64(0, op.srcA);
          a.movImm64(RAX, 0x7FFFFFFFFFFFFFFFull);
          a.movqGprToXmm(1, RAX);
          a.andpd(0, 1);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_MATH_FLOOR_F64_I64: {
          Label &fail = MakeDeopt(op.GuardExit());
          LoadF64(0, op.srcA);
          a.cvttsd2si(RAX, 0);
          a.movImm64(RCX, (uint64_t)INT64_MIN);
          a.cmpRR(RAX, RCX);
          a.jcc(CC_E, fail); /* NaN or out of int64 range */
          a.cvtsi2sd(1, RAX);
          a.ucomisd(0, 1);
          Label lblDone;
          a.jcc(CC_AE, lblDone);
          a.subImm32(RAX, 1);
          a.bind(lblDone);
          StoreGpr(op.dst, RAX);
          break;
        }
        case JOP_MATH_MIN_I64:
        case JOP_MATH_MAX_I64: {
          LoadGpr(RAX, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(RCX, (uint64_t)op.immI64);
          else LoadGpr(RCX, op.srcB);
          a.cmpRR(RCX, RAX);
          if (op.op == JOP_MATH_MIN_I64) a.cmovlRR(RAX, RCX);
          else a.cmovgRR(RAX, RCX);
          StoreGpr(op.dst, RAX);
          break;
        }
        case JOP_MATH_MIN_F64:
        case JOP_MATH_MAX_F64: {
          LoadF64(0, op.srcA);
          if (op.srcB == kVRegImm) {
            uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
            a.movImm64(RAX, bits); a.movqGprToXmm(1, RAX);
          }
          else LoadF64(1, op.srcB);
          if (op.op == JOP_MATH_MIN_F64) a.minsd(0, 1);
          else a.maxsd(0, 1);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_CMP_I64_JMP: {
          LoadGpr(RAX, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(RCX, (uint64_t)op.immI64);
          else LoadGpr(RCX, op.srcB);
          a.cmpRR(RAX, RCX);
          CC cc = CC_E;
          switch (op.u32B) {
            case 0: cc = CC_E;  break;
            case 1: cc = CC_NE; break;
            case 2: cc = CC_L;  break;
            case 3: cc = CC_GE; break;
            case 4: cc = CC_LE; break;
            default: cc = CC_G; break;
          }
          a.jcc(cc, PcLbl((int32_t)op.u32A));
          break;
        }
        case JOP_CMP_F64_JMP: {
          LoadF64(0, op.srcA);
          if (op.srcB == kVRegImm) {
            uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
            a.movImm64(RAX, bits); a.movqGprToXmm(1, RAX);
          }
          else {
            LoadF64(1, op.srcB);
          }
          Label &tgt = PcLbl((int32_t)op.u32A);
          switch (op.u32B) {
            case 0: { /* a == b (false on NaN) */
              Label lblNan;
              a.ucomisd(0, 1);
              a.jcc(CC_P, lblNan);
              a.jcc(CC_E, tgt);
              a.bind(lblNan);
              break;
            }
            case 1: /* !(a == b) (true on NaN) */
              a.ucomisd(0, 1);
              a.jcc(CC_NE, tgt);
              a.jcc(CC_P, tgt);
              break;
            case 2: /* a < b  <=>  b > a (CF=0 && ZF=0, false on NaN) */
              a.ucomisd(1, 0);
              a.jcc(CC_A, tgt);
              break;
            case 3: /* !(a < b)  <=>  !(b > a) (CF=1 || ZF=1, true on NaN) */
              a.ucomisd(1, 0);
              a.jcc(CC_BE, tgt);
              break;
            case 4: /* a <= b  <=>  b >= a (CF=0, false on NaN) */
              a.ucomisd(1, 0);
              a.jcc(CC_AE, tgt);
              break;
            default: /* !(a <= b)  <=>  !(b >= a) (CF=1, true on NaN) */
              a.ucomisd(1, 0);
              a.jcc(CC_B, tgt);
              break;
          }
          break;
        }
        default:
          break;
      }
    }

    /* ---- Loop Backedge ---- */
    a.bind(lblBackedge);
    a.bind(PcLbl(ir.loopEndPc));
    if (ir.loopKind == LOOP_INT_FOR) {
      a.addRR(R12, R14);
      a.cmpRR(R12, R13);
      a.jcc(ir.stepSign > 0 ? CC_LE : CC_GE, lblLoopBody);
    }
    else if (ir.loopKind == LOOP_FLOAT_FOR) {
      if (ra.floatLoopInXmm) {
        a.movsdRR(0, 12);
        a.addsd(0, 11);
        if (ir.stepSign > 0) {
          /* Continue iff nextIdx <= limit <=> limit >= nextIdx (CF=0, false on NaN). */
          a.ucomisd(13, 0);
          a.jcc(CC_B, lblExitOk);
        }
        else {
          /* Continue iff limit <= nextIdx <=> nextIdx >= limit (CF=0, false on NaN). */
          a.ucomisd(0, 13);
          a.jcc(CC_B, lblExitOk);
        }
        a.movsdRR(12, 0);
        a.jmp(lblLoopBody);
      }
      else {
        a.movsdLoad(0, RSP, kOffLoopF64Idx);
        a.movsdLoad(1, RSP, kOffLoopF64Step);
        a.movsdLoad(2, RSP, kOffLoopF64Lim);
        a.addsd(0, 1);
        if (ir.stepSign > 0) {
          a.ucomisd(2, 0);
          a.jcc(CC_B, lblExitOk);
        }
        else {
          a.ucomisd(0, 2);
          a.jcc(CC_B, lblExitOk);
        }
        a.movsdStore(RSP, kOffLoopF64Idx, 0);
        a.jmp(lblLoopBody);
      }
    }
    else if (ir.loopKind == LOOP_IPAIRS) {
      /* LOOP_IPAIRS backedge:
       * Quietly hand off to OP_TFORCALL at ir.loopEndPc if idx == INT64_MAX, metatable appeared,
       * array[idx] has unexpected non-nil tag, or idx >= sizearray while table has hash part. */
      const uint32_t quietMask =
          ir.exitSpillMask | (ir.ipairsNvars == 2 ? (1u << (ir.forBaseReg + 4)) : 0u);
      Label &quietLbl = MakeDeopt({ quietMask, ir.loopEndPc, ResumeQuiet, true });
      a.movImm64(RAX, (uint64_t)INT64_MAX);
      a.cmpRR(R12, RAX);
      a.jcc(CC_AE, quietLbl);
      a.cmpMem64Imm(R13, kOffTblMetatable, 0);
      a.jcc(CC_NE, quietLbl);

      /* Current 0-based index for next element (idx + 1) - 1 == idx (R12)! */
      a.movMem32(RDX, R13, kOffTblSizearray);
      Label lblOutArr;
      a.cmpRR(R12, RDX);
      a.jcc(CC_AE, lblOutArr);

      a.movMem64(R9, R13, kOffTblArray);
      a.movRR(RCX, R12);
      a.shlImm8(RCX, 4);
      a.addRR(R9, RCX); /* R9 = &h->array[idx] (Lua 1-based idx + 1) */
      a.cmpMem32Imm(R9, kOffTvTt, LUA_TNIL);
      a.jcc(CC_E, lblExitOk);
      if (ir.ipairsNvars == 2) {
        a.cmpMem32Imm(R9, kOffTvTt, ir.ipairsValTt);
        a.jcc(CC_NE, quietLbl);
        UnboxVerifiedTv(R9, 0, ir.ipairsValTt, (uint8_t)(ir.forBaseReg + 4));
      }
      a.addImm32(R12, 1);
      a.jmp(lblLoopBody);

      a.bind(lblOutArr);
      /* Out of array bounds: if !isdummy(h) (lastfree != NULL), integer key (idx + 1) may live in hash part! */
      a.cmpMem64Imm(R13, kOffTblLastfree, 0);
      a.jcc(CC_NE, quietLbl);
      /* Pure array table exhausted cleanly -> normal termination! */
    }
    else {
      /* LOOP_PAIRS backedge: inline linear scan of h->node[R12+1 .. sizenode-1].
       * R12 holds last valid node index (preserved until next value tag is verified so
       * quietLbl restores the exact previous key into base[forBase+2] for OP_TFORCALL). */
      const uint32_t quietMask =
          ir.exitSpillMask | (ir.ipairsNvars == 2 ? (1u << (ir.forBaseReg + 4)) : 0u);
      Label &quietLbl = MakeDeopt({ quietMask, ir.loopEndPc, ResumeQuiet, true });
      a.cmpMem64Imm(R13, kOffTblMetatable, 0);
      a.jcc(CC_NE, quietLbl);
      a.movMem64(R8, RBX, kOffCtxPairsNode);
      a.cmpMem64R(R13, kOffTblNode, R8);
      a.jcc(CC_NE, quietLbl);

      /* RDX = sizenode = 1u << h->lsizenode; R8 = h->node; RAX = scanIdx (starts at R12). */
      a.movzxByteMem(RCX, R13, kOffTblLsizenode);
      a.movImm32(RDX, 1);
      a.shlCl(RDX);
      a.movRR(RAX, R12);

      Label lblPairsScan;
      a.bind(lblPairsScan);
      a.addImm32(RAX, 1);
      a.cmpRR(RAX, RDX);
      a.jcc(CC_AE, lblExitOk);
      a.movRR(RCX, RAX);
      a.shlImm8(RCX, 5); /* sizeof(Node) == 32 */
      a.movRR(R9, R8);
      a.addRR(R9, RCX);  /* R9 = &h->node[scanIdx] */
      a.cmpMem32Imm(R9, kOffNodeVal + kOffTvTt, LUA_TNIL);
      a.jcc(CC_E, lblPairsScan);

      if (ir.ipairsNvars == 2) {
        a.cmpMem32Imm(R9, kOffNodeVal + kOffTvTt, ir.ipairsValTt);
        a.jcc(CC_NE, quietLbl);
        a.movRR(R12, RAX); /* commit scanIdx BEFORE UnboxVerifiedTv (which clobbers RAX!) */
        UnboxVerifiedTv(R9, kOffNodeVal, ir.ipairsValTt, (uint8_t)(ir.forBaseReg + 4));
      }
      else {
        a.movRR(R12, RAX);
      }
      a.jmp(lblLoopBody);
    }

    /* ---- Normal Loop Exit ---- */
    a.bind(lblExitOk);
    EmitSpill(ir.exitSpillMask, /*isNormalExit*/ true);
    a.movImm32(RAX, 0);
    a.jmp(lblEpilogue);

    /* ---- Early Break Exit (OP_JMP -> loopEndPc + 1; loop vars retain in-body state) ---- */
    a.bind(lblBreakExit);
    a.bind(PcLbl(ir.loopEndPc + 1));
    {
      const uint32_t brkMask =
          ir.exitSpillMask | (((ir.loopKind == LOOP_IPAIRS || ir.loopKind == LOOP_PAIRS) && ir.ipairsNvars == 2) ? (1u << (ir.forBaseReg + 4)) : 0u);
      EmitSpill(brkMask, /*isNormalExit*/ false);
    }
    a.movImm32(RAX, 0);
    a.jmp(lblEpilogue);

    /* ---- Entry Guard Failure (nothing modified yet; resume at loopStartPc) ---- */
    a.bind(lblEntryFail);
    a.storeMem32Imm(RBX, kOffCtxDeoptPc, ir.loopStartPc);
    a.movImm32(RAX, 1);
    a.jmp(lblEpilogue);

    /* ---- Per-Site Cold Deopt & Exception Stubs ---- */
    for (size_t di = 0; di < deopts.size(); ++di) {
      DeoptSite *d = deopts[di];
      a.bind(d->lbl);
      if (d->exit.status == RaiseException) {
        a.movMem64(RAX, RSP, kOffOutExc);
        a.storeMem64(RBX, kOffCtxPendingExc, RAX);
      }
      EmitSpill(d->exit.spillMask, false, d->exit.spillLoop);
      ir.SpillLiterals(d->exit, [&](int reg, uint64_t bits, int tag) {
        a.movImm64(RAX, bits);
        a.storeMem64(R11, reg * kSizeTv + kOffTvVal, RAX);
        a.storeMem32Imm(R11, reg * kSizeTv + kOffTvTt, tag);
      });
      a.storeMem32Imm(RBX, kOffCtxDeoptPc, d->exit.pc);
      a.movImm32(RAX, d->exit.status);
      a.jmp(lblEpilogue);
    }

    /* ---- Epilogue ---- */
    a.bind(lblEpilogue);
#if ZLUA_JIT_X64_WIN64
    for (int i = 0; i < 8; ++i)
      a.movapsLoad((uint8_t)(6 + i), RSP, kOffXmmSave + i * 16);
    a.addImm32(RSP, kFrameSize);
    a.pop(R15); a.pop(R14); a.pop(R13); a.pop(R12);
    a.pop(RDI); a.pop(RSI); a.pop(RBP); a.pop(RBX);
#else
    a.addImm32(RSP, kFrameSize);
    a.pop(R15); a.pop(R14); a.pop(R13); a.pop(R12);
    a.pop(RBP); a.pop(RBX);
#endif
    a.ret();
  }
};

static bool EmitLoopX64Bytes (const LoopIR &ir, JitVec<uint8_t> &outBytes) {
  RegAlloc ra;
  AssignRegs(ir, ra);
  Asm a;
  LoopEmitter emitter(a, ir, ra);
  emitter.EmitAll();
  if (a.buf.oom_ || emitter.oom || !outBytes.reserve(a.buf.size()))
    return false;
  for (size_t i = 0; i < a.buf.size(); ++i) {
    if (!outBytes.push_back(a.buf[i]))
      return false;
  }
  return !outBytes.oom_ && outBytes.size() > 0;
}

static bool EmitDirectCX64Bytes (const DirectCIR &ir, JitVec<uint8_t> &outBytes) {
  Asm a;
  if (ir.sig == ZLUA_JIT_CSIG_V3_RV3) {
    /* void entry(const float *in3, float *out3): copy 12 bytes (x,y,z). */
#if ZLUA_JIT_X64_WIN64
    const Reg rIn = RCX, rOut = RDX;
#else
    const Reg rIn = RDI, rOut = RSI;
#endif
    a.movMem64(RAX, rIn, 0);
    a.storeMem64(rOut, 0, RAX);
    a.movMem32(RAX, rIn, 8);
    a.storeMem32(rOut, 8, RAX);
    a.ret();
    if (a.buf.oom_ || !outBytes.reserve(a.buf.size()))
      return false;
    for (size_t k = 0; k < a.buf.size(); ++k) {
      if (!outBytes.push_back(a.buf[k]))
        return false;
    }
    return !outBytes.oom_ && outBytes.size() > 0;
  }

  if (ir.sig == ZLUA_JIT_CSIG_I64_I64_RI64 || ir.sig == ZLUA_JIT_CSIG_I64_RI64) {
#if ZLUA_JIT_X64_WIN64
    /* Win64 scratch GPRs: R0=RCX, R1=RDX, R2=RAX, R3=R8, R4=R9 (R10/R11 strictly reserved as temps). */
    static constexpr int kMaxDirectRegs = 5;
    static const Reg kMap[kMaxDirectRegs] = { RCX, RDX, RAX, R8, R9 };
#else
    /* SysV scratch GPRs: R0=RDI, R1=RSI, R2=RAX, R3=RDX, R4=RCX, R5=R8, R6=R9 (R10/R11 strictly reserved as temps). */
    static constexpr int kMaxDirectRegs = 7;
    static const Reg kMap[kMaxDirectRegs] = { RDI, RSI, RAX, RDX, RCX, R8, R9 };
#endif
    if (ir.numRegs > kMaxDirectRegs)
      return false;
    for (int i = 0; i < ir.numOps; ++i) {
      const DirectCOp &op = ir.ops[i];
      switch (op.op) {
        case DC_MOV:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          a.movRR(kMap[op.dst], kMap[op.a]);
          break;
        case DC_LOAD_IMM_I64:
          if (op.dst >= kMaxDirectRegs) return false;
          a.movImm64(kMap[op.dst], (uint64_t)op.immI64);
          break;
        case DC_ADD_I64:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          if (op.b == 0xFF) {
            a.movRR(kMap[op.dst], kMap[op.a]);
            if (op.immI64 >= INT32_MIN && op.immI64 <= INT32_MAX) a.addImm32(kMap[op.dst], (int32_t)op.immI64);
            else { a.movImm64(R11, (uint64_t)op.immI64); a.addRR(kMap[op.dst], R11); }
          }
          else {
            if (op.b >= kMaxDirectRegs) return false;
            if (op.dst == op.a) a.addRR(kMap[op.dst], kMap[op.b]);
            else if (op.dst == op.b) a.addRR(kMap[op.dst], kMap[op.a]);
            else { a.movRR(kMap[op.dst], kMap[op.a]); a.addRR(kMap[op.dst], kMap[op.b]); }
          }
          break;
        case DC_SUB_I64:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          if (op.b == 0xFF) {
            a.movRR(kMap[op.dst], kMap[op.a]);
            if (op.immI64 >= INT32_MIN && op.immI64 <= INT32_MAX) a.subImm32(kMap[op.dst], (int32_t)op.immI64);
            else { a.movImm64(R11, (uint64_t)op.immI64); a.subRR(kMap[op.dst], R11); }
          }
          else {
            if (op.b >= kMaxDirectRegs) return false;
            if (op.dst == op.a) a.subRR(kMap[op.dst], kMap[op.b]);
            else if (op.dst != op.b) { a.movRR(kMap[op.dst], kMap[op.a]); a.subRR(kMap[op.dst], kMap[op.b]); }
            else { a.movRR(R11, kMap[op.a]); a.subRR(R11, kMap[op.b]); a.movRR(kMap[op.dst], R11); }
          }
          break;
        case DC_MUL_I64:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          if (op.b == 0xFF) {
            a.movRR(kMap[op.dst], kMap[op.a]);
            a.movImm64(R11, (uint64_t)op.immI64);
            a.imulRR(kMap[op.dst], R11);
          }
          else {
            if (op.b >= kMaxDirectRegs) return false;
            if (op.dst == op.a) a.imulRR(kMap[op.dst], kMap[op.b]);
            else if (op.dst == op.b) a.imulRR(kMap[op.dst], kMap[op.a]);
            else { a.movRR(kMap[op.dst], kMap[op.a]); a.imulRR(kMap[op.dst], kMap[op.b]); }
          }
          break;
        case DC_NEG_I64:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          a.movRR(kMap[op.dst], kMap[op.a]);
          a.negR(kMap[op.dst]);
          break;
        case DC_RET:
          if (op.a >= kMaxDirectRegs) return false;
          a.movRR(RAX, kMap[op.a]);
          a.ret();
          if (a.buf.oom_ || !outBytes.reserve(a.buf.size()))
            return false;
          for (size_t k = 0; k < a.buf.size(); ++k) {
            if (!outBytes.push_back(a.buf[k]))
              return false;
          }
          return !outBytes.oom_ && outBytes.size() > 0;
        default:
          return false;
      }
    }
  }
  return false;
}

} /* namespace x64 */

#if ZLUA_JIT_ARCH_X64
ZLuaJitLoopEntry EmitLoopX64 (CodePool *pool, const LoopIR &ir) {
  JitVec<uint8_t> bytes;
  if (!x64::EmitLoopX64Bytes(ir, bytes))
    return NULL;
  void *mem = CommitCode(pool, bytes.data(), bytes.size());
  return (ZLuaJitLoopEntry)mem;
}

void *EmitDirectCX64 (CodePool *pool, const DirectCIR &ir) {
  JitVec<uint8_t> bytes;
  if (!x64::EmitDirectCX64Bytes(ir, bytes))
    return NULL;
  return CommitCode(pool, bytes.data(), bytes.size());
}
#endif

#if defined(ZLUA_JIT_X64_TEST_HOST)
bool TestEmitLoopX64 (const LoopIR &ir, JitVec<uint8_t> &outBytes) {
  return x64::EmitLoopX64Bytes(ir, outBytes);
}
bool TestEmitDirectCX64 (const DirectCIR &ir, JitVec<uint8_t> &outBytes) {
  return x64::EmitDirectCX64Bytes(ir, outBytes);
}
#endif

} /* namespace zlua_jit */

#endif /* ZLUA_VM && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT && (ZLUA_JIT_ARCH_X64 || ZLUA_JIT_X64_TEST_HOST) */

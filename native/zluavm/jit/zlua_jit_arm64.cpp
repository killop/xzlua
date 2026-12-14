/*
** ZLuaVM Native JIT Backend - Android / POSIX / Windows ARM64 (AArch64 / AAPCS64).
** Zero external dependencies: self-contained ARMv8-A 32-bit instruction encoder
** with NEON 4S Vec3 SIMD, strict W^X support (via zlua_jit.cpp CommitCode),
** and exact Deoptimization stubs.
**
** Also supports host-side compilation & bit-level encoding verification when
** ZLUA_JIT_ARM64_TEST_HOST is defined (without executing ARM64 code on x64).
*/
#define LUA_CORE

#include "../lprefix.h"
#include "zlua_jit.h"
#include "zlua_jit_ir.h"

#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT && (ZLUA_JIT_ARCH_ARM64 || defined(ZLUA_JIT_ARM64_TEST_HOST))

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
namespace arm64 {

/* AArch64 GPR encodings (X0..X30, XZR/SP = 31). */
enum Reg : uint8_t {
  X0  = 0,  X1  = 1,  X2  = 2,  X3  = 3,
  X4  = 4,  X5  = 5,  X6  = 6,  X7  = 7,
  X8  = 8,  X9  = 9,  X10 = 10, X11 = 11,
  X12 = 12, X13 = 13, X14 = 14, X15 = 15,
  X16 = 16, X17 = 17, X18 = 18,
  X19 = 19, X20 = 20, X21 = 21, X22 = 22,
  X23 = 23, X24 = 24, X25 = 25, X26 = 26,
  X27 = 27, X28 = 28, X29 = 29, X30 = 30,
  SP  = 31, XZR = 31
};

/* AArch64 B.cond condition codes */
enum Cond : uint8_t {
  COND_EQ = 0x0, COND_NE = 0x1,
  COND_HS = 0x2, COND_LO = 0x3, /* unsigned >= / < */
  COND_MI = 0x4, COND_PL = 0x5,
  COND_GE = 0xA, COND_LT = 0xB, /* signed >= / < */
  COND_GT = 0xC, COND_LE = 0xD, /* signed > / <= */
};

struct Fixup {
  uint32_t instIdx;
  uint8_t  kind; /* 0 = B (imm26), 1 = B.cond / CBZ / CBNZ (imm19) */
};

struct Label {
  int32_t boundIdx = -1;
  JitVec<Fixup> fixups;
};

class Asm {
public:
  JitVec<uint32_t> code;

  Asm () { code.reserve(512); }

  void emit (uint32_t inst) { code.push_back(inst); }

  /* Labels & Branches */
  void bind (Label &lbl) {
    if (lbl.fixups.oom_) { code.oom_ = true; return; }
    lbl.boundIdx = (int32_t)code.size();
    for (size_t i = 0; i < lbl.fixups.size(); ++i) {
      const Fixup &f = lbl.fixups[i];
      if (f.instIdx >= code.size()) continue;
      int32_t delta = lbl.boundIdx - (int32_t)f.instIdx;
      if (f.kind == 0) {
        code[f.instIdx] = (code[f.instIdx] & 0xFC000000u) | ((uint32_t)delta & 0x03FFFFFFu);
      }
      else {
        code[f.instIdx] = (code[f.instIdx] & 0xFF00001Fu) | (((uint32_t)delta & 0x7FFFFu) << 5);
      }
    }
    lbl.fixups.clear();
  }

  void b (Label &lbl) {
    uint32_t idx = (uint32_t)code.size();
    if (lbl.boundIdx >= 0) {
      int32_t delta = lbl.boundIdx - (int32_t)idx;
      emit(0x14000000u | ((uint32_t)delta & 0x03FFFFFFu));
    }
    else {
      Fixup f{ idx, 0 };
      if (!lbl.fixups.push_back(f)) code.oom_ = true;
      emit(0x14000000u);
    }
  }

  void bcond (Cond c, Label &lbl) {
    uint32_t idx = (uint32_t)code.size();
    if (lbl.boundIdx >= 0) {
      int32_t delta = lbl.boundIdx - (int32_t)idx;
      emit(0x54000000u | (((uint32_t)delta & 0x7FFFFu) << 5) | (uint32_t)c);
    }
    else {
      Fixup f{ idx, 1 };
      if (!lbl.fixups.push_back(f)) code.oom_ = true;
      emit(0x54000000u | (uint32_t)c);
    }
  }

  void cbz (Reg rt, Label &lbl) {
    uint32_t idx = (uint32_t)code.size();
    if (lbl.boundIdx >= 0) {
      int32_t delta = lbl.boundIdx - (int32_t)idx;
      emit(0xB4000000u | (((uint32_t)delta & 0x7FFFFu) << 5) | rt);
    }
    else {
      Fixup f{ idx, 1 };
      if (!lbl.fixups.push_back(f)) code.oom_ = true;
      emit(0xB4000000u | rt);
    }
  }

  void cbnzW (Reg rt, Label &lbl) {
    uint32_t idx = (uint32_t)code.size();
    if (lbl.boundIdx >= 0) {
      int32_t delta = lbl.boundIdx - (int32_t)idx;
      emit(0x35000000u | (((uint32_t)delta & 0x7FFFFu) << 5) | rt);
    }
    else {
      Fixup f{ idx, 1 };
      if (!lbl.fixups.push_back(f)) code.oom_ = true;
      emit(0x35000000u | rt);
    }
  }

  void blr (Reg rn) { emit(0xD63F0000u | ((uint32_t)rn << 5)); }
  void ret ()       { emit(0xD65F03C0u); }

  /* GPR Moves & Immediates (note: mov handles X0..X30 and XZR; use movFromSp/movToSp for SP!). */
  void mov (Reg rd, Reg rm) {
    if (rd == rm) return;
    /* ORR Xd, XZR, Xm */
    emit(0xAA0003E0u | ((uint32_t)rm << 16) | rd);
  }
  void movFromSp (Reg rd) {
    /* ADD Xd, SP, #0 */
    emit(0x910003E0u | rd);
  }
  void movToSp (Reg rn) {
    /* ADD SP, Xn, #0 */
    emit(0x9100001Fu | ((uint32_t)rn << 5));
  }
  void movz (Reg rd, uint16_t imm16, uint8_t shift16) {
    emit(0xD2800000u | ((uint32_t)(shift16 & 3u) << 21) | ((uint32_t)imm16 << 5) | rd);
  }
  void movk (Reg rd, uint16_t imm16, uint8_t shift16) {
    emit(0xF2800000u | ((uint32_t)(shift16 & 3u) << 21) | ((uint32_t)imm16 << 5) | rd);
  }
  void movImm64 (Reg rd, uint64_t val) {
    uint16_t h0 = (uint16_t)(val & 0xFFFFu);
    uint16_t h1 = (uint16_t)((val >> 16) & 0xFFFFu);
    uint16_t h2 = (uint16_t)((val >> 32) & 0xFFFFu);
    uint16_t h3 = (uint16_t)((val >> 48) & 0xFFFFu);
    movz(rd, h0, 0);
    if (h1 != 0) movk(rd, h1, 1);
    if (h2 != 0) movk(rd, h2, 2);
    if (h3 != 0) movk(rd, h3, 3);
  }
  void movImm32 (Reg rd, int32_t val) {
    uint32_t u = (uint32_t)val;
    /* MOVZ Wd, lo; optional MOVK Wd, hi, LSL #16 */
    emit(0x52800000u | ((u & 0xFFFFu) << 5) | rd);
    if ((u >> 16) != 0)
      emit(0x72A00000u | (((u >> 16) & 0xFFFFu) << 5) | rd);
  }

  /* 64-bit Arithmetic & Compare */
  void add (Reg rd, Reg rn, Reg rm) { emit(0x8B000000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void addLsl (Reg rd, Reg rn, Reg rm, uint8_t shift) {
    emit(0x8B000000u | ((uint32_t)rm << 16) | (((uint32_t)(shift & 63u)) << 10) | ((uint32_t)rn << 5) | rd);
  }
  void sub (Reg rd, Reg rn, Reg rm) { emit(0xCB000000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  /* Extended-register ADD/SUB (UXTX #0) where Rd/Rn=31 refers to SP, NOT XZR. */
  void addExtUxtx (Reg rd, Reg rn, Reg rm) { emit(0x8B206000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void subExtUxtx (Reg rd, Reg rn, Reg rm) { emit(0xCB206000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void mul (Reg rd, Reg rn, Reg rm) { emit(0x9B007C00u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void sdiv (Reg rd, Reg rn, Reg rm) { emit(0x9AC00C00u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void msub (Reg rd, Reg rn, Reg rm, Reg ra) {
    emit(0x9B008000u | ((uint32_t)rm << 16) | ((uint32_t)ra << 10) | ((uint32_t)rn << 5) | rd);
  }
  void andReg (Reg rd, Reg rn, Reg rm) { emit(0x8A000000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void eorReg (Reg rd, Reg rn, Reg rm) { emit(0xCA000000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void asrImm (Reg rd, Reg rn, uint8_t shift) {
    emit(0x9340FC00u | (((uint32_t)(shift & 63u)) << 16) | ((uint32_t)rn << 5) | rd);
  }
  void neg (Reg rd, Reg rm)         { sub(rd, XZR, rm); }
  void addImm (Reg rd, Reg rn, uint32_t imm12) {
    if (imm12 <= 0xFFFu) {
      emit(0x91000000u | (imm12 << 10) | ((uint32_t)rn << 5) | rd);
    }
    else {
      movImm64(X17, imm12);
      if (rd == SP || rn == SP) addExtUxtx(rd, rn, X17);
      else add(rd, rn, X17);
    }
  }
  void subImm (Reg rd, Reg rn, uint32_t imm12) {
    if (imm12 <= 0xFFFu) {
      emit(0xD1000000u | (imm12 << 10) | ((uint32_t)rn << 5) | rd);
    }
    else {
      movImm64(X17, imm12);
      if (rd == SP || rn == SP) subExtUxtx(rd, rn, X17);
      else sub(rd, rn, X17);
    }
  }
  void addWImm (Reg rd, Reg rn, uint32_t imm12) {
    emit(0x11000000u | ((imm12 & 0xFFFu) << 10) | ((uint32_t)rn << 5) | rd);
  }
  void sxtw (Reg rd, Reg rn) {
    /* SBFM Xd, Xn, #0, #31 */
    emit(0x93407C00u | ((uint32_t)rn << 5) | rd);
  }
  void andLow4W (Reg rd, Reg rn) {
    /* AND Wd, Wn, #0xF (immr=0, imms=3) */
    emit(0x12000C00u | ((uint32_t)rn << 5) | rd);
  }
  void cmp (Reg rn, Reg rm) { emit(0xEB00001Fu | ((uint32_t)rm << 16) | ((uint32_t)rn << 5)); }
  void cmpW (Reg rn, Reg rm) { emit(0x6B00001Fu | ((uint32_t)rm << 16) | ((uint32_t)rn << 5)); }
  void cmpImm (Reg rn, uint32_t imm12) { emit(0xF100001Fu | ((imm12 & 0xFFFu) << 10) | ((uint32_t)rn << 5)); }
  void cmpWImm (Reg rn, uint32_t imm12) { emit(0x7100001Fu | ((imm12 & 0xFFFu) << 10) | ((uint32_t)rn << 5)); }

  /* Pair Save/Restore (Prologue/Epilogue) */
  void stpX (Reg r1, Reg r2, Reg base, int32_t imm7x8) {
    uint32_t imm7 = ((uint32_t)(imm7x8 / 8)) & 0x7Fu;
    emit(0xA9000000u | (imm7 << 15) | ((uint32_t)r2 << 10) | ((uint32_t)base << 5) | r1);
  }
  void ldpX (Reg r1, Reg r2, Reg base, int32_t imm7x8) {
    uint32_t imm7 = ((uint32_t)(imm7x8 / 8)) & 0x7Fu;
    emit(0xA9400000u | (imm7 << 15) | ((uint32_t)r2 << 10) | ((uint32_t)base << 5) | r1);
  }
  void stpD (uint8_t d1, uint8_t d2, Reg base, int32_t imm7x8) {
    uint32_t imm7 = ((uint32_t)(imm7x8 / 8)) & 0x7Fu;
    emit(0x6D000000u | (imm7 << 15) | ((uint32_t)d2 << 10) | ((uint32_t)base << 5) | d1);
  }
  void ldpD (uint8_t d1, uint8_t d2, Reg base, int32_t imm7x8) {
    uint32_t imm7 = ((uint32_t)(imm7x8 / 8)) & 0x7Fu;
    emit(0x6D400000u | (imm7 << 15) | ((uint32_t)d2 << 10) | ((uint32_t)base << 5) | d1);
  }

  /* Address helper: resolves base + off into (outBase, outOff) using X17 if unaligned or out of range. */
  void resolveAddr (Reg base, int32_t off, int32_t scale, Reg &outBase, uint32_t &outScaled) {
    if (off >= 0 && (off % scale) == 0 && (off / scale) <= 0xFFF) {
      outBase = base;
      outScaled = (uint32_t)(off / scale);
      return;
    }
    if (off >= 0 && off <= 0xFFF) {
      addImm(X17, base, (uint32_t)off);
    }
    else {
      movImm64(X17, (uint64_t)(int64_t)off);
      if (base == SP) addExtUxtx(X17, base, X17);
      else add(X17, base, X17);
    }
    outBase = X17;
    outScaled = 0;
  }

  /* Scalar Loads & Stores */
  void ldrX (Reg rt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 8, b, s);
    emit(0xF9400000u | (s << 10) | ((uint32_t)b << 5) | rt);
  }
  void strX (Reg rt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 8, b, s);
    emit(0xF9000000u | (s << 10) | ((uint32_t)b << 5) | rt);
  }
  void ldrW (Reg rt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 4, b, s);
    emit(0xB9400000u | (s << 10) | ((uint32_t)b << 5) | rt);
  }
  void ldrSW (Reg rt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 4, b, s);
    emit(0xB9800000u | (s << 10) | ((uint32_t)b << 5) | rt);
  }
  void strW (Reg rt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 4, b, s);
    emit(0xB9000000u | (s << 10) | ((uint32_t)b << 5) | rt);
  }
  void ldrSWIdx4 (Reg rt, Reg base, Reg idx) {
    /* LDRSW Xt, [Xn, Xm, LSL #2] */
    emit(0xB8A07800u | ((uint32_t)idx << 16) | ((uint32_t)base << 5) | rt);
  }
  void strWIdx4 (Reg rt, Reg base, Reg idx) {
    /* STR Wt, [Xn, Xm, LSL #2] */
    emit(0xB8207800u | ((uint32_t)idx << 16) | ((uint32_t)base << 5) | rt);
  }

  /* FP & NEON SIMD Loads / Stores / Ops */
  void ldrD (uint8_t dt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 8, b, s);
    emit(0xFD400000u | (s << 10) | ((uint32_t)b << 5) | dt);
  }
  void strD (uint8_t dt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 8, b, s);
    emit(0xFD000000u | (s << 10) | ((uint32_t)b << 5) | dt);
  }
  void ldrS (uint8_t st, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 4, b, s);
    emit(0xBD400000u | (s << 10) | ((uint32_t)b << 5) | st);
  }
  void strS (uint8_t st, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 4, b, s);
    emit(0xBD000000u | (s << 10) | ((uint32_t)b << 5) | st);
  }
  void ldrQ (uint8_t qt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 16, b, s);
    emit(0x3DC00000u | (s << 10) | ((uint32_t)b << 5) | qt);
  }
  void strQ (uint8_t qt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 16, b, s);
    emit(0x3D800000u | (s << 10) | ((uint32_t)b << 5) | qt);
  }

  void fmovD (uint8_t dd, uint8_t dn) { if (dd == dn) return; emit(0x1E604000u | ((uint32_t)dn << 5) | dd); }
  void fmovXToD (uint8_t dd, Reg xn)  { emit(0x9E670000u | ((uint32_t)xn << 5) | dd); }
  void scvtfXToD (uint8_t dd, Reg xn) { emit(0x9E620000u | ((uint32_t)xn << 5) | dd); }
  void fcvtSToD (uint8_t dd, uint8_t sn) { emit(0x1E22C000u | ((uint32_t)sn << 5) | dd); }
  void fcvtDToS (uint8_t sd, uint8_t dn) { emit(0x1E624000u | ((uint32_t)dn << 5) | sd); }
  void fnegD (uint8_t dd, uint8_t dn) { emit(0x1E614000u | ((uint32_t)dn << 5) | dd); }
  void faddD (uint8_t dd, uint8_t dn, uint8_t dm) { emit(0x1E602800u | ((uint32_t)dm << 16) | ((uint32_t)dn << 5) | dd); }
  void fsubD (uint8_t dd, uint8_t dn, uint8_t dm) { emit(0x1E603800u | ((uint32_t)dm << 16) | ((uint32_t)dn << 5) | dd); }
  void fmulD (uint8_t dd, uint8_t dn, uint8_t dm) { emit(0x1E600800u | ((uint32_t)dm << 16) | ((uint32_t)dn << 5) | dd); }

  /* NEON 4S SIMD Vec3 ops */
  void movV16B (uint8_t vd, uint8_t vn) {
    if (vd == vn) return;
    /* ORR Vd.16B, Vn.16B, Vn.16B */
    emit(0x4EA01C00u | ((uint32_t)vn << 16) | ((uint32_t)vn << 5) | vd);
  }
  void fadd4S (uint8_t vd, uint8_t vn, uint8_t vm) {
    emit(0x4E20D400u | ((uint32_t)vm << 16) | ((uint32_t)vn << 5) | vd);
  }
  void fsub4S (uint8_t vd, uint8_t vn, uint8_t vm) {
    emit(0x4EA0D400u | ((uint32_t)vm << 16) | ((uint32_t)vn << 5) | vd);
  }
  void fneg4S (uint8_t vd, uint8_t vn) {
    emit(0x6EA0F800u | ((uint32_t)vn << 5) | vd);
  }
  void insLaneS (uint8_t vd, uint8_t lane, Reg wn) {
    /* INS Vd.S[lane], Wn : imm5 = (lane << 3) | 4 */
    uint32_t imm5 = (((uint32_t)(lane & 3u)) << 3) | 4u;
    emit(0x4E001C00u | (imm5 << 16) | ((uint32_t)wn << 5) | vd);
  }
  void dupScalarS (uint8_t sd, uint8_t vn, uint8_t lane) {
    /* DUP Sd, Vn.S[lane] : imm5 = (lane << 3) | 4 */
    uint32_t imm5 = (((uint32_t)(lane & 3u)) << 3) | 4u;
    emit(0x5E000400u | (imm5 << 16) | ((uint32_t)vn << 5) | sd);
  }
};

/* =========================================================================
** Fixed AAPCS64 Stack Frame Layout (16-byte aligned)
**   [SP + 0x000 .. 0x05F]: Saved X29,X30, X19..X28 (12 * 8 = 96B)
**   [SP + 0x060 .. 0x09F]: Saved D8..D15 (8 * 8 = 64B)
**   [SP + 0x0A0 .. 0x21F]: VSlot[0..23] (24 * 16 = 384B, 16B aligned)
**   [SP + 0x220 .. 0x25F]: Call scratch (outRet +0x220, outExc +0x228, inVec3 +0x230, outVec3 +0x240)
**   Total frame = 0x260 = 608 bytes (multiple of 16!).
** ========================================================================= */
static constexpr int32_t kFrameSize  = 0x260;
static constexpr int32_t kOffSaveGpr = 0x000;
static constexpr int32_t kOffSaveFp  = 0x060;
static constexpr int32_t kOffVSlots  = 0x0A0;
static constexpr int32_t kOffOutRet  = 0x220;
static constexpr int32_t kOffOutExc  = 0x228;
static constexpr int32_t kOffInVec3  = 0x230;
static constexpr int32_t kOffOutVec3 = 0x240;

static constexpr int32_t kOffCtxL          = (int32_t)offsetof(ZLuaJitExecCtx, L);
static constexpr int32_t kOffCtxCi         = (int32_t)offsetof(ZLuaJitExecCtx, ci);
static constexpr int32_t kOffCtxCl         = (int32_t)offsetof(ZLuaJitExecCtx, cl);
static constexpr int32_t kOffCtxBase       = (int32_t)offsetof(ZLuaJitExecCtx, base);
static constexpr int32_t kOffCtxEpochPtr   = (int32_t)offsetof(ZLuaJitExecCtx, epochPtr);
static constexpr int32_t kOffCtxPendingExc = (int32_t)offsetof(ZLuaJitExecCtx, pendingExc);
static constexpr int32_t kOffCtxDeoptPc    = (int32_t)offsetof(ZLuaJitExecCtx, deoptPc);

static constexpr int32_t kOffTvVal  = (int32_t)offsetof(TValue, value_);
static constexpr int32_t kOffTvTt   = (int32_t)offsetof(TValue, tt_);
#if ZLUA_VM_INLINE_VEC
static constexpr int32_t kOffTvZ    = (int32_t)offsetof(TValue, z_);
#endif
static constexpr int32_t kSizeTv    = (int32_t)sizeof(TValue);
static constexpr int32_t kOffUdMt   = (int32_t)offsetof(Udata, metatable);
static constexpr int32_t kOffUdLen  = (int32_t)offsetof(Udata, len);
static constexpr int32_t kOffUdMem  = (int32_t)sizeof(UUdata);
static constexpr int32_t kOffTblVer = (int32_t)offsetof(Table, zlua_shape_ver);
static constexpr int32_t kOffClUpv  = (int32_t)offsetof(LClosure, upvals);
static constexpr int32_t kOffUpvV   = (int32_t)offsetof(UpVal, v);
static constexpr int32_t kOffCiBase = (int32_t)offsetof(CallInfo, u.l.base);

/* Fixed loop registers:
**   X19 = ZLuaJitExecCtx *ctx
**   X20 = loop idx
**   X21 = loop limit
**   X22 = loop step
**   X23..X28 = up to 6 pinned hot GPR vregs!
**   D8..D15  = up to 8 pinned hot F64 vregs (or V8..V15 128-bit Vec3 ONLY when !hasExternalCalls!).
*/
struct RegAlloc {
  int8_t gprOf[kMaxVRegs];
  int8_t fpOf[kMaxVRegs];
};

static void AssignRegs (const LoopIR &ir, RegAlloc &ra) {
  static const Reg kPinnedGprs[6] = { X23, X24, X25, X26, X27, X28 };
  static const uint8_t kPinnedFps[8] = { 8, 9, 10, 11, 12, 13, 14, 15 };
  int nextG = 0, nextF = 0;
  for (int i = 0; i < kMaxVRegs; ++i) { ra.gprOf[i] = -1; ra.fpOf[i] = -1; }

  /* AAPCS64 safety: upper 64 bits of V8..V15 are caller-saved, so only pin 128-bit Vec3 in V8..V15 in leaf loops! */
  const bool canPinVec3 = !ir.hasExternalCalls;

  for (int v = 0; v < ir.forBaseReg && v < ir.numVRegs; ++v) {
    if (!ir.vregModified[v]) continue;
    if ((ir.vregType[v] == JV_I64 || ir.vregType[v] == JV_PTR) && nextG < 6)
      ra.gprOf[v] = (int8_t)kPinnedGprs[nextG++];
    else if ((ir.vregType[v] == JV_F64 || (canPinVec3 && ir.vregType[v] == JV_ZVEC3)) && nextF < 8)
      ra.fpOf[v] = (int8_t)kPinnedFps[nextF++];
  }
  for (int v = ir.maxLuaReg; v < ir.numVRegs; ++v) {
    if ((ir.vregType[v] == JV_I64 || ir.vregType[v] == JV_PTR) && nextG < 6)
      ra.gprOf[v] = (int8_t)kPinnedGprs[nextG++];
    else if ((ir.vregType[v] == JV_F64 || (canPinVec3 && ir.vregType[v] == JV_ZVEC3)) && nextF < 8)
      ra.fpOf[v] = (int8_t)kPinnedFps[nextF++];
  }
  for (int v = 0; v < ir.numVRegs; ++v) {
    if (ra.gprOf[v] >= 0 || ra.fpOf[v] >= 0) continue;
    if ((ir.vregType[v] == JV_I64 || ir.vregType[v] == JV_PTR) && nextG < 6)
      ra.gprOf[v] = (int8_t)kPinnedGprs[nextG++];
    else if ((ir.vregType[v] == JV_F64 || (canPinVec3 && ir.vregType[v] == JV_ZVEC3)) && nextF < 8)
      ra.fpOf[v] = (int8_t)kPinnedFps[nextF++];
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
  ~LoopEmitter () { for (size_t i = 0; i < deopts.size(); ++i) delete deopts[i]; }

  Label &MakeDeopt (ResumePoint point) {
    DeoptSite *d = new (std::nothrow) DeoptSite();
    if (d == NULL) {
      oom = true;
      a.code.oom_ = true;
      return oomFallbackLbl;
    }
    d->exit = point;
    if (!deopts.push_back(d)) {
      delete d;
      oom = true;
      a.code.oom_ = true;
      return oomFallbackLbl;
    }
    return d->lbl;
  }

  void LoadGpr (Reg dst, uint8_t vreg) {
    if (vreg == kVRegLoopIdx) { a.mov(dst, X20); return; }
    if (ra.gprOf[vreg] >= 0) { a.mov(dst, (Reg)ra.gprOf[vreg]); return; }
    a.ldrX(dst, SP, kOffVSlots + (int32_t)vreg * 16);
  }
  void StoreGpr (uint8_t vreg, Reg src) {
    if (vreg == 0xFF) return;
    if (ra.gprOf[vreg] >= 0) { a.mov((Reg)ra.gprOf[vreg], src); return; }
    a.strX(src, SP, kOffVSlots + (int32_t)vreg * 16);
  }
  void LoadF64 (uint8_t dstD, uint8_t vreg) {
    if (ra.fpOf[vreg] >= 0) { a.fmovD(dstD, (uint8_t)ra.fpOf[vreg]); return; }
    a.ldrD(dstD, SP, kOffVSlots + (int32_t)vreg * 16);
  }
  void StoreF64 (uint8_t vreg, uint8_t srcD) {
    if (vreg == 0xFF) return;
    if (ra.fpOf[vreg] >= 0) { a.fmovD((uint8_t)ra.fpOf[vreg], srcD); return; }
    a.strD(srcD, SP, kOffVSlots + (int32_t)vreg * 16);
  }
  void LoadVec3 (uint8_t dstV, uint8_t vreg) {
    if (!ir.hasExternalCalls && ra.fpOf[vreg] >= 0) { a.movV16B(dstV, (uint8_t)ra.fpOf[vreg]); return; }
    a.ldrQ(dstV, SP, kOffVSlots + (int32_t)vreg * 16);
  }
  void StoreVec3 (uint8_t vreg, uint8_t srcV) {
    if (vreg == 0xFF) return;
    if (!ir.hasExternalCalls && ra.fpOf[vreg] >= 0) { a.movV16B((uint8_t)ra.fpOf[vreg], srcV); return; }
    a.strQ(srcV, SP, kOffVSlots + (int32_t)vreg * 16);
  }

  void GuardInt32 (Reg r, Label &fail) {
    a.sxtw(X16, r);
    a.cmp(X16, r);
    a.bcond(COND_NE, fail);
  }

  void LoadUpvalPtr (Reg dst, uint8_t uvIdx) {
    a.ldrX(dst, X19, kOffCtxCl);
    a.ldrX(dst, dst, kOffClUpv + (int32_t)uvIdx * 8);
    a.ldrX(dst, dst, kOffUpvV);
  }

  void GuardAndLoadObjFromTv (Reg tvReg, const void *expectedMt, const void *expectedKlass, uint8_t dstVReg, Label &fail) {
    a.ldrW(X9, tvReg, kOffTvTt);
    a.movImm32(X10, ctb(LUA_TUSERDATA));
    a.cmpW(X9, X10);
    a.bcond(COND_NE, fail);
    a.ldrX(X9, tvReg, kOffTvVal); /* Udata* */
    a.ldrX(X10, X9, kOffUdMt);
    a.movImm64(X11, (uint64_t)(uintptr_t)expectedMt);
    a.cmp(X10, X11);
    a.bcond(COND_NE, fail);
    a.ldrX(X10, X9, kOffUdLen);
    a.movImm64(X11, (uint64_t)zlua_ic_object_size());
    a.cmp(X10, X11);
    a.bcond(COND_LO, fail);
    a.ldrW(X10, X9, kOffUdMem);
    /* UBFM W10, W10, #0, #23 -> W10 = W10 & 0x00FFFFFF; verify UserDataHeader {ByObj=1, 'Z', 'L'}. */
    a.emit(0x53005D4Au);
    a.movImm32(X11, ZLUA_UD_OBJ_MAGIC);
    a.cmpW(X10, X11);
    a.bcond(COND_NE, fail);
    a.ldrX(X9, X9, kOffUdMem + (int32_t)g_zlua_rt_layout.objPtrOffsetInUd);
    a.cbz(X9, fail);
    if (expectedKlass != NULL) {
      a.ldrX(X10, X9, 0); /* Il2CppObject::klass is at offset 0 */
      a.movImm64(X11, (uint64_t)(uintptr_t)expectedKlass);
      a.cmp(X10, X11);
      a.bcond(COND_NE, fail);
    }
    StoreGpr(dstVReg, X9);
  }

  void EmitSpill (uint32_t mask, bool isNormalExit, bool spillLoop = true) {
    if (!spillLoop && mask == 0) return;
    /* Reload fresh base = ctx->ci->u.l.base into X11. */
    a.ldrX(X10, X19, kOffCtxCi);
    a.ldrX(X11, X10, kOffCiBase);

    if (spillLoop) {
      a.mov(X9, X20);
      if (isNormalExit) a.sub(X9, X9, X22);
      const int32_t fbOff = ir.forBaseReg * kSizeTv;
      const int32_t fiOff = (ir.forBaseReg + 3) * kSizeTv;
      a.movImm32(X12, LUA_TNUMINT);
      a.strX(X9, X11, fbOff + kOffTvVal);
      a.strW(X12, X11, fbOff + kOffTvTt);
      a.strX(X9, X11, fiOff + kOffTvVal);
      a.strW(X12, X11, fiOff + kOffTvTt);
    }

    for (int r = 0; r < ir.maxLuaReg && r < 32; ++r) {
      if ((mask & (1u << r)) == 0) continue;
      if (r == ir.forBaseReg || r == ir.forBaseReg + 3) continue;
      const int32_t off = r * kSizeTv;
      if (ir.vregType[r] == JV_I64) {
        LoadGpr(X9, (uint8_t)r);
        a.movImm32(X12, LUA_TNUMINT);
        a.strX(X9, X11, off + kOffTvVal);
        a.strW(X12, X11, off + kOffTvTt);
      }
      else if (ir.vregType[r] == JV_F64) {
        LoadF64(0, (uint8_t)r);
        a.movImm32(X12, LUA_TNUMFLT);
        a.strD(0, X11, off + kOffTvVal);
        a.strW(X12, X11, off + kOffTvTt);
      }
#if ZLUA_VM_INLINE_VEC
      else if (ir.vregType[r] == JV_ZVEC3) {
        LoadVec3(0, (uint8_t)r);
        a.strD(0, X11, off + kOffTvVal);
        a.movImm32(X12, ir.vregFullTt[r]);
        a.strW(X12, X11, off + kOffTvTt);
        a.dupScalarS(1, 0, 2);
        a.strS(1, X11, off + kOffTvZ);
      }
#endif
    }
  }

  void EmitDivision (const IROp &op) {
    const DivisionPlan plan = op.PlanDivision();
    if (plan.kind == DivisionPlan::Zero) {
      a.b(MakeDeopt(op.GuardExit()));
      return;
    }
    if (plan.kind == DivisionPlan::PowerOfTwo) {
      const Reg dst = ra.gprOf[op.dst] >= 0 ? (Reg)ra.gprOf[op.dst] : X9;
      LoadGpr(dst, op.srcA);
      if (plan.modulo) {
        a.movImm64(X10, plan.mask);
        a.andReg(dst, dst, X10);
      }
      else if (plan.shift) a.asrImm(dst, dst, plan.shift);
      StoreGpr(op.dst, dst);
      return;
    }
    LoadGpr(X12, op.srcA);
    if (plan.kind == DivisionPlan::Negate) {
      if (plan.modulo) a.movImm32(X9, 0);
      else a.neg(X9, X12);
      StoreGpr(op.dst, X9);
      return;
    }
    if (plan.kind == DivisionPlan::Dynamic) {
      LoadGpr(X13, op.srcB);
      a.cbz(X13, MakeDeopt(op.GuardExit()));
    }
    else a.movImm64(X13, (uint64_t)op.immI64);

    /* SDIV already wraps INT64_MIN / -1. MSUB gives zero in that case. */
    a.sdiv(X9, X12, X13);
    a.msub(X10, X9, X13, X12);
    Label done;
    a.cbz(X10, done);
    a.eorReg(X11, X10, X13);
    a.cmp(X11, XZR);
    a.bcond(COND_GE, done);
    if (plan.modulo) a.add(X10, X10, X13);
    else a.subImm(X9, X9, 1);
    a.bind(done);
    StoreGpr(op.dst, plan.modulo ? X10 : X9);
  }

  CallLabels<Label> EmitCallBoundary (const IROp &op) {
    const CallPlan plan = ir.PlanCall(op);
    EmitSpill(plan.visibleMask, false);
    a.ldrX(X10, X19, kOffCtxCi);
    a.movImm64(X9, (uint64_t)(uintptr_t)plan.savedpc);
    a.strX(X9, X10, (int32_t)offsetof(CallInfo, u.l.savedpc));
    return { MakeDeopt(plan.before), MakeDeopt(plan.exception), MakeDeopt(plan.after) };
  }

  void EmitCallReturnCheck (const CallLabels<Label> &exits) {
    a.cmpWImm(X0, 0);
    a.bcond(COND_LT, exits.before);
    a.bcond(COND_GT, exits.exception);
  }

  /* lua_sethook can enable tracing without changing the global IC epoch. */
  void EmitPostCallCheck (Label &after) {
    a.ldrX(X9, X19, kOffCtxEpochPtr);
    a.ldrW(X10, X9, 0);
    a.movImm32(X11, (int32_t)ir.compiledEpoch);
    a.cmpW(X10, X11);
    a.bcond(COND_NE, after);
    a.ldrX(X9, X19, kOffCtxL);
    a.ldrW(X10, X9, (int32_t)offsetof(lua_State, hookmask));
    a.cbnzW(X10, after);
  }

  void EmitAll () {
    Label lblEntryFail, lblLoopBody, lblExitOk, lblEpilogue;

    /* ---- Prologue (AAPCS64) ---- */
    a.subImm(SP, SP, kFrameSize);
    a.stpX(X29, X30, SP, kOffSaveGpr + 0);
    a.stpX(X19, X20, SP, kOffSaveGpr + 16);
    a.stpX(X21, X22, SP, kOffSaveGpr + 32);
    a.stpX(X23, X24, SP, kOffSaveGpr + 48);
    a.stpX(X25, X26, SP, kOffSaveGpr + 64);
    a.stpX(X27, X28, SP, kOffSaveGpr + 80);
    a.stpD(8,  9,  SP, kOffSaveFp + 0);
    a.stpD(10, 11, SP, kOffSaveFp + 16);
    a.stpD(12, 13, SP, kOffSaveFp + 32);
    a.stpD(14, 15, SP, kOffSaveFp + 48);
    a.movFromSp(X29);
    a.mov(X19, X0); /* X19 = ZLuaJitExecCtx *ctx */

    /* ---- Entry Guards ---- */
    a.ldrX(X9, X19, kOffCtxEpochPtr);
    a.ldrW(X10, X9, 0);
    a.movImm32(X11, (int32_t)ir.compiledEpoch);
    a.cmpW(X10, X11);
    a.bcond(COND_NE, lblEntryFail);

    a.ldrX(X15, X19, kOffCtxBase); /* X15 = base */
    const int32_t fbOff = ir.forBaseReg * kSizeTv;
    a.movImm32(X11, LUA_TNUMINT);
    a.ldrW(X9, X15, fbOff + kOffTvTt);              a.cmpW(X9, X11); a.bcond(COND_NE, lblEntryFail);
    a.ldrW(X9, X15, fbOff + kSizeTv + kOffTvTt);    a.cmpW(X9, X11); a.bcond(COND_NE, lblEntryFail);
    a.ldrW(X9, X15, fbOff + 2 * kSizeTv + kOffTvTt);a.cmpW(X9, X11); a.bcond(COND_NE, lblEntryFail);
    a.ldrX(X20, X15, fbOff + kOffTvVal);             /* idx */
    a.ldrX(X21, X15, fbOff + kSizeTv + kOffTvVal);   /* limit */
    a.ldrX(X22, X15, fbOff + 2 * kSizeTv + kOffTvVal); /* step */
    if (ir.stepSign > 0) {
      a.cmpImm(X22, 0);
      a.bcond(COND_LE, lblEntryFail);
      a.movImm64(X9, (uint64_t)INT64_MAX);
      a.sub(X9, X9, X22);
      a.cmp(X21, X9);
      a.bcond(COND_GT, lblEntryFail);
    }
    else {
      a.cmpImm(X22, 0);
      a.bcond(COND_GE, lblEntryFail);
      a.movImm64(X9, (uint64_t)INT64_MIN);
      a.sub(X9, X9, X22);
      a.cmp(X21, X9);
      a.bcond(COND_LT, lblEntryFail);
    }

    for (int gi = 0; gi < ir.numGuards; ++gi) {
      const EntryGuard &g = ir.guards[gi];
      switch (g.kind) {
        case JG_REG_I64: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.ldrW(X9, X15, off + kOffTvTt);
          a.movImm32(X10, LUA_TNUMINT);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrX(X9, X15, off + kOffTvVal);
          StoreGpr(g.vreg, X9);
          break;
        }
        case JG_REG_F64: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.ldrW(X9, X15, off + kOffTvTt);
          a.movImm32(X10, LUA_TNUMFLT);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrD(0, X15, off + kOffTvVal);
          StoreF64(g.vreg, 0);
          break;
        }
#if ZLUA_VM_INLINE_VEC
        case JG_REG_ZVEC3: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.ldrW(X9, X15, off + kOffTvTt);
          a.movImm32(X10, (int32_t)g.u32A);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrD(0, X15, off + kOffTvVal); /* loads (x,y) into lanes 0..1, zeroes lanes 2..3 */
          a.ldrW(X9, X15, off + kOffTvZ);
          a.insLaneS(0, 2, X9);
          StoreVec3(g.vreg, 0);
          break;
        }
        case JG_UPVAL_ZVEC3: {
          LoadUpvalPtr(X14, g.luaRegOrUv);
          a.ldrW(X9, X14, kOffTvTt);
          a.movImm32(X10, (int32_t)g.u32A);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrD(0, X14, kOffTvVal);
          a.ldrW(X9, X14, kOffTvZ);
          a.insLaneS(0, 2, X9);
          StoreVec3(g.vreg, 0);
          break;
        }
#endif
        case JG_UPVAL_OBJ: {
          LoadUpvalPtr(X14, g.luaRegOrUv);
          GuardAndLoadObjFromTv(X14, g.ptrA, g.ptrB, g.vreg, lblEntryFail);
          break;
        }
        case JG_REG_OBJ: {
          a.addImm(X14, X15, (uint32_t)((int32_t)g.luaRegOrUv * kSizeTv));
          GuardAndLoadObjFromTv(X14, g.ptrA, g.ptrB, g.vreg, lblEntryFail);
          break;
        }
        case JG_UPVAL_TABLE_PTR: {
          LoadUpvalPtr(X14, g.luaRegOrUv);
          a.ldrW(X9, X14, kOffTvTt);
          a.movImm32(X10, ctb(LUA_TTABLE));
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrX(X9, X14, kOffTvVal);
          a.movImm64(X10, (uint64_t)(uintptr_t)g.ptrA);
          a.cmp(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          break;
        }
        case JG_UPVAL_TABLE_CHAIN: {
          LoadUpvalPtr(X14, g.luaRegOrUv);
          a.ldrW(X9, X14, kOffTvTt);
          a.movImm32(X10, ctb(LUA_TTABLE));
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrX(X9, X14, kOffTvVal);
          a.movImm64(X11, (uint64_t)(uintptr_t)g.ptrA);
          a.cmp(X9, X11);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrW(X9, X11, kOffTblVer);
          a.movImm32(X12, (int32_t)g.u32A);
          a.cmpW(X9, X12);
          a.bcond(COND_NE, lblEntryFail);
          a.movImm64(X14, (uint64_t)(uintptr_t)g.ptrB);
          a.ldrW(X9, X14, kOffTvTt);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrX(X9, X14, kOffTvVal);
          a.movImm64(X11, (uint64_t)(uintptr_t)g.ptrC);
          a.cmp(X9, X11);
          a.bcond(COND_NE, lblEntryFail);
          break;
        }
        case JG_TABLE_SLOT_TABLE: {
          a.movImm64(X11, (uint64_t)(uintptr_t)g.ptrA);
          a.ldrW(X9, X11, kOffTblVer);
          a.movImm32(X12, (int32_t)g.u32A);
          a.cmpW(X9, X12);
          a.bcond(COND_NE, lblEntryFail);
          a.movImm64(X14, (uint64_t)(uintptr_t)g.ptrB);
          a.ldrW(X9, X14, kOffTvTt);
          a.movImm32(X10, ctb(LUA_TTABLE));
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrX(X9, X14, kOffTvVal);
          a.movImm64(X11, (uint64_t)(uintptr_t)g.ptrC);
          a.cmp(X9, X11);
          a.bcond(COND_NE, lblEntryFail);
          break;
        }
        case JG_TABLE_SHAPE: {
          a.movImm64(X11, (uint64_t)(uintptr_t)g.ptrA);
          a.ldrW(X9, X11, kOffTblVer);
          a.movImm32(X12, (int32_t)g.u32A);
          a.cmpW(X9, X12);
          a.bcond(COND_NE, lblEntryFail);
          break;
        }
        case JG_REG_FUNC: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          if (g.ptrA) {
            a.ldrW(X9, X15, off + kOffTvTt);
            a.movImm32(X10, ctb(LUA_TCCL));
            a.cmpW(X9, X10);
            a.bcond(COND_NE, lblEntryFail);
            a.ldrX(X9, X15, off + kOffTvVal);
            a.movImm64(X10, (uint64_t)(uintptr_t)g.ptrA);
            a.cmp(X9, X10);
            a.bcond(COND_NE, lblEntryFail);
            break;
          }
          a.ldrW(X9, X15, off + kOffTvTt);
          a.andLow4W(X9, X9);
          a.cmpWImm(X9, LUA_TFUNCTION);
          a.bcond(COND_NE, lblEntryFail);
          break;
        }
      }
    }

    /* ---- Hot Native ARM64 Loop Body ---- */
    a.bind(lblLoopBody);

    for (int oi = 0; oi < ir.numOps; ++oi) {
      const IROp &op = ir.ops[oi];
      switch (op.op) {
        case JOP_LOAD_IMM_I64:
          a.movImm64(X9, (uint64_t)op.immI64);
          StoreGpr(op.dst, X9);
          break;
        case JOP_LOAD_IMM_F64: {
          uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
          a.movImm64(X9, bits);
          a.fmovXToD(0, X9);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_MOVE_I64:
          LoadGpr(X9, op.srcA);
          StoreGpr(op.dst, X9);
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
          LoadGpr(X9, op.srcA);
          a.scvtfXToD(0, X9);
          StoreF64(op.dst, 0);
          break;

        case JOP_ADD_I64:
        case JOP_SUB_I64:
        case JOP_MUL_I64: {
          Reg raR = (op.srcA == kVRegLoopIdx) ? X20 : ((ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X9);
          if (op.srcA != kVRegLoopIdx && ra.gprOf[op.srcA] < 0) LoadGpr(X9, op.srcA);
          Reg rbR = X10;
          if (op.srcB == kVRegImm) a.movImm64(X10, (uint64_t)op.immI64);
          else if (op.srcB == kVRegLoopIdx) rbR = X20;
          else if (ra.gprOf[op.srcB] >= 0) rbR = (Reg)ra.gprOf[op.srcB];
          else LoadGpr(X10, op.srcB);
          Reg dstR = (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0) ? (Reg)ra.gprOf[op.dst] : X9;
          if (op.op == JOP_ADD_I64) a.add(dstR, raR, rbR);
          else if (op.op == JOP_SUB_I64) a.sub(dstR, raR, rbR);
          else a.mul(dstR, raR, rbR);
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dstR);
          break;
        }

        case JOP_NEG_I64:
          LoadGpr(X9, op.srcA);
          a.neg(X9, X9);
          StoreGpr(op.dst, X9);
          break;
        case JOP_NEG_F64:
          LoadF64(0, op.srcA);
          a.fnegD(0, 0);
          StoreF64(op.dst, 0);
          break;
        case JOP_IDIV_I64:
        case JOP_MOD_I64:
          EmitDivision(op);
          break;

        case JOP_ADD_F64:
        case JOP_SUB_F64:
        case JOP_MUL_F64: {
          uint8_t da = (ra.fpOf[op.srcA] >= 0) ? (uint8_t)ra.fpOf[op.srcA] : 0;
          if (ra.fpOf[op.srcA] < 0) LoadF64(0, op.srcA);
          uint8_t db = 1;
          if (op.srcB == kVRegImm) {
            uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
            a.movImm64(X9, bits); a.fmovXToD(1, X9);
          }
          else if (ra.fpOf[op.srcB] >= 0) db = (uint8_t)ra.fpOf[op.srcB];
          else LoadF64(1, op.srcB);
          uint8_t dd = (op.dst < kMaxVRegs && ra.fpOf[op.dst] >= 0) ? (uint8_t)ra.fpOf[op.dst] : 0;
          if (op.op == JOP_ADD_F64) a.faddD(dd, da, db);
          else if (op.op == JOP_SUB_F64) a.fsubD(dd, da, db);
          else a.fmulD(dd, da, db);
          if (op.dst < kMaxVRegs && ra.fpOf[op.dst] < 0) StoreF64(op.dst, dd);
          break;
        }

        case JOP_ADD_ZVEC3:
        case JOP_SUB_ZVEC3: {
          uint8_t va = (ra.fpOf[op.srcA] >= 0) ? (uint8_t)ra.fpOf[op.srcA] : 0;
          if (ra.fpOf[op.srcA] < 0) LoadVec3(0, op.srcA);
          uint8_t vb = (ra.fpOf[op.srcB] >= 0) ? (uint8_t)ra.fpOf[op.srcB] : 1;
          if (ra.fpOf[op.srcB] < 0) LoadVec3(1, op.srcB);
          uint8_t vd = (op.dst < kMaxVRegs && ra.fpOf[op.dst] >= 0) ? (uint8_t)ra.fpOf[op.dst] : 0;
          if (op.op == JOP_ADD_ZVEC3) a.fadd4S(vd, va, vb);
          else a.fsub4S(vd, va, vb);
          if (op.dst < kMaxVRegs && ra.fpOf[op.dst] < 0) StoreVec3(op.dst, vd);
          break;
        }

        case JOP_NEG_ZVEC3: {
          uint8_t va = (ra.fpOf[op.srcA] >= 0) ? (uint8_t)ra.fpOf[op.srcA] : 0;
          if (ra.fpOf[op.srcA] < 0) LoadVec3(0, op.srcA);
          uint8_t vd = (op.dst < kMaxVRegs && ra.fpOf[op.dst] >= 0) ? (uint8_t)ra.fpOf[op.dst] : 0;
          a.fneg4S(vd, va);
          if (op.dst < kMaxVRegs && ra.fpOf[op.dst] < 0) StoreVec3(op.dst, vd);
          break;
        }

        case JOP_MAKE_ZVEC3_IMM: {
          uint32_t fx = 0, fy = 0, fz = 0;
          memcpy(&fx, &op.immF3[0], 4);
          memcpy(&fy, &op.immF3[1], 4);
          memcpy(&fz, &op.immF3[2], 4);
          uint64_t xy = ((uint64_t)fy << 32) | (uint64_t)fx;
          uint8_t vd = (op.dst < kMaxVRegs && ra.fpOf[op.dst] >= 0) ? (uint8_t)ra.fpOf[op.dst] : 0;
          a.movImm64(X9, xy);
          a.fmovXToD(vd, X9);
          a.movImm32(X10, (int32_t)fz);
          a.insLaneS(vd, 2, X10);
          if (op.dst < kMaxVRegs && ra.fpOf[op.dst] < 0) StoreVec3(op.dst, vd);
          break;
        }

        case JOP_ZVEC3_GET_COMP: {
          uint8_t va = (ra.fpOf[op.srcA] >= 0) ? (uint8_t)ra.fpOf[op.srcA] : 0;
          if (ra.fpOf[op.srcA] < 0) LoadVec3(0, op.srcA);
          uint8_t dd = (op.dst < kMaxVRegs && ra.fpOf[op.dst] >= 0) ? (uint8_t)ra.fpOf[op.dst] : 0;
          a.dupScalarS(1, va, (uint8_t)op.u32A);
          a.fcvtSToD(dd, 1);
          if (op.dst < kMaxVRegs && ra.fpOf[op.dst] < 0) StoreF64(op.dst, dd);
          break;
        }

        /* ---- Direct C# Field / Static Loads & Stores ---- */
        case JOP_OBJ_GET_I32: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X9;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X9, op.srcA);
          Reg dstR = (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0) ? (Reg)ra.gprOf[op.dst] : X9;
          a.ldrSW(dstR, objR, (int32_t)op.u32A);
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dstR);
          break;
        }
        case JOP_OBJ_GET_I64: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X9;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X9, op.srcA);
          Reg dstR = (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0) ? (Reg)ra.gprOf[op.dst] : X9;
          a.ldrX(dstR, objR, (int32_t)op.u32A);
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dstR);
          break;
        }
        case JOP_OBJ_GET_F32: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X9;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X9, op.srcA);
          a.ldrS(0, objR, (int32_t)op.u32A);
          a.fcvtSToD(0, 0);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_OBJ_GET_F64: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X9;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X9, op.srcA);
          a.ldrD(0, objR, (int32_t)op.u32A);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_OBJ_GET_ZVEC3: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X9;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X9, op.srcA);
          uint8_t vd = (op.dst < kMaxVRegs && ra.fpOf[op.dst] >= 0) ? (uint8_t)ra.fpOf[op.dst] : 0;
          a.ldrD(vd, objR, (int32_t)op.u32A);
          a.ldrW(X10, objR, (int32_t)op.u32A + 8);
          a.insLaneS(vd, 2, X10);
          if (op.dst < kMaxVRegs && ra.fpOf[op.dst] < 0) StoreVec3(op.dst, vd);
          break;
        }

        case JOP_OBJ_SET_I32: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X10;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X10, op.srcA);
          Label &fail = MakeDeopt(op.GuardExit());
          if (op.srcB == kVRegImm) a.movImm64(X9, (uint64_t)op.immI64);
          else LoadGpr(X9, op.srcB);
          GuardInt32(X9, fail);
          a.strW(X9, objR, (int32_t)op.u32A);
          break;
        }
        case JOP_OBJ_SET_I64: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X10;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X10, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(X9, (uint64_t)op.immI64);
          else LoadGpr(X9, op.srcB);
          a.strX(X9, objR, (int32_t)op.u32A);
          break;
        }
        case JOP_OBJ_SET_F32: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X10;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X10, op.srcA);
          LoadF64(0, op.srcB);
          a.fcvtDToS(0, 0);
          a.strS(0, objR, (int32_t)op.u32A);
          break;
        }
        case JOP_OBJ_SET_F64: {
          Reg objR = (ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X10;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X10, op.srcA);
          LoadF64(0, op.srcB);
          a.strD(0, objR, (int32_t)op.u32A);
          break;
        }

        case JOP_STATIC_GET_I32: {
          a.movImm64(X10, (uint64_t)(uintptr_t)op.ptrA);
          Reg dstR = (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0) ? (Reg)ra.gprOf[op.dst] : X9;
          a.ldrSW(dstR, X10, 0);
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dstR);
          break;
        }
        case JOP_STATIC_GET_I64: {
          a.movImm64(X10, (uint64_t)(uintptr_t)op.ptrA);
          Reg dstR = (op.dst < kMaxVRegs && ra.gprOf[op.dst] >= 0) ? (Reg)ra.gprOf[op.dst] : X9;
          a.ldrX(dstR, X10, 0);
          if (op.dst < kMaxVRegs && ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dstR);
          break;
        }
        case JOP_STATIC_GET_F32: {
          a.movImm64(X10, (uint64_t)(uintptr_t)op.ptrA);
          a.ldrS(0, X10, 0);
          a.fcvtSToD(0, 0);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_STATIC_GET_F64: {
          a.movImm64(X10, (uint64_t)(uintptr_t)op.ptrA);
          a.ldrD(0, X10, 0);
          StoreF64(op.dst, 0);
          break;
        }

        /* ---- SZARRAY & List<T> Bounds-Checked Accesses ---- */
        case JOP_INDEX_GET: case JOP_INDEX_SET: {
          Label &fail = MakeDeopt(op.GuardExit());
          const bool write = op.op == JOP_INDEX_SET;
          Reg obj = ra.gprOf[op.srcA] >= 0 ? (Reg)ra.gprOf[op.srcA] : X11;
          if (ra.gprOf[op.srcA] < 0) LoadGpr(X11, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(X9, (uint64_t)op.immI64);
          else LoadGpr(X9, op.srcB);
          Reg array = obj;
          if (op.indexIsList) {
            a.ldrW(X10, obj, (int32_t)op.u32B);
            a.cmpWImm(X10, 0);
            a.bcond(COND_LE, fail);
            a.cmp(X9, X10);
            a.bcond(COND_HS, fail);
            array = X12;
            a.ldrX(array, obj, (int32_t)op.u32A);
            a.cbz(array, fail);
          }
          a.ldrX(X10, array, (int32_t)g_zlua_rt_layout.arrayLenOffset);
          a.cmp(X9, X10);
          a.bcond(COND_HS, fail);
          a.addImm(X12, array, g_zlua_rt_layout.arrayDataOffset);
          if (op.indexIsVec3) {
            a.addLsl(X13, X9, X9, 1);
            a.addLsl(X12, X12, X13, 2);
            if (write) {
              uint8_t vs = ra.fpOf[op.srcC] >= 0 ? (uint8_t)ra.fpOf[op.srcC] : 0;
              if (ra.fpOf[op.srcC] < 0) LoadVec3(0, op.srcC);
              a.strD(vs, X12, 0);
              a.dupScalarS(1, vs, 2);
              a.strS(1, X12, 8);
            }
            else {
              uint8_t vd = ra.fpOf[op.dst] >= 0 ? (uint8_t)ra.fpOf[op.dst] : 0;
              a.ldrD(vd, X12, 0);
              a.ldrW(X10, X12, 8);
              a.insLaneS(vd, 2, X10);
              if (ra.fpOf[op.dst] < 0) StoreVec3(op.dst, vd);
            }
          }
          else if (write) {
            if (op.srcC == kVRegImm) a.movImm64(X13, (uint64_t)op.immI64B);
            else LoadGpr(X13, op.srcC);
            GuardInt32(X13, fail);
            a.strWIdx4(X13, X12, X9);
          }
          else {
            Reg dst = ra.gprOf[op.dst] >= 0 ? (Reg)ra.gprOf[op.dst] : X9;
            a.ldrSWIdx4(dst, X12, X9);
            if (ra.gprOf[op.dst] < 0) StoreGpr(op.dst, dst);
          }
          if (write && op.indexIsList) {
            a.ldrW(X10, obj, (int32_t)op.u32C);
            a.addWImm(X10, X10, 1);
            a.strW(X10, obj, (int32_t)op.u32C);
          }
          break;
        }

        /* ---- Exception-Safe C# Trampoline Calls (all <= 7 args fit in X0..X6!) ---- */
        case JOP_CALL_INST_I4_I4_R4: {
          const auto exits = EmitCallBoundary(op);
          if (op.srcB == kVRegImm) a.movImm64(X3, (uint64_t)op.immI64);
          else LoadGpr(X3, op.srcB);
          GuardInt32(X3, exits.before);
          if (op.srcC == kVRegImm) a.movImm64(X4, (uint64_t)op.immI64B);
          else LoadGpr(X4, op.srcC);
          GuardInt32(X4, exits.before);
          a.movImm64(X0, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(X1, (uint64_t)(uintptr_t)op.ptrB);
          LoadGpr(X2, op.srcA);
          a.addImm(X5, SP, kOffOutRet);
          a.addImm(X6, SP, kOffOutExc);
          a.movImm64(X16, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_i4_i4_r4);
          a.blr(X16);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) { a.ldrSW(X9, SP, kOffOutRet); StoreGpr(op.dst, X9); }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_INST_OBJ_R4: {
          const auto exits = EmitCallBoundary(op);
          a.movImm64(X0, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(X1, (uint64_t)(uintptr_t)op.ptrB);
          LoadGpr(X2, op.srcA);
          LoadGpr(X3, op.srcB);
          a.addImm(X4, SP, kOffOutRet);
          a.addImm(X5, SP, kOffOutExc);
          a.movImm64(X16, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_obj_r4);
          a.blr(X16);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) { a.ldrSW(X9, SP, kOffOutRet); StoreGpr(op.dst, X9); }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_INST_I4_R4: {
          const auto exits = EmitCallBoundary(op);
          if (op.srcB == kVRegImm) a.movImm64(X3, (uint64_t)op.immI64);
          else LoadGpr(X3, op.srcB);
          GuardInt32(X3, exits.before);
          a.movImm64(X0, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(X1, (uint64_t)(uintptr_t)op.ptrB);
          LoadGpr(X2, op.srcA);
          a.addImm(X4, SP, kOffOutRet);
          a.addImm(X5, SP, kOffOutExc);
          a.movImm64(X16, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_i4_r4);
          a.blr(X16);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) { a.ldrSW(X9, SP, kOffOutRet); StoreGpr(op.dst, X9); }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_STATIC_I4_I4_R4: {
          const auto exits = EmitCallBoundary(op);
          if (op.srcA == kVRegImm) a.movImm64(X2, (uint64_t)op.immI64);
          else LoadGpr(X2, op.srcA);
          GuardInt32(X2, exits.before);
          if (op.srcB == kVRegImm) a.movImm64(X3, (uint64_t)op.immI64B);
          else LoadGpr(X3, op.srcB);
          GuardInt32(X3, exits.before);
          a.movImm64(X0, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(X1, (uint64_t)(uintptr_t)op.ptrB);
          a.addImm(X4, SP, kOffOutRet);
          a.addImm(X5, SP, kOffOutExc);
          a.movImm64(X16, (uint64_t)(uintptr_t)&zlua_jit_tramp_static_i4_i4_r4);
          a.blr(X16);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) { a.ldrSW(X9, SP, kOffOutRet); StoreGpr(op.dst, X9); }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_INST_V3_RV3: {
          const auto exits = EmitCallBoundary(op);
          LoadVec3(0, op.srcB);
          a.strQ(0, SP, kOffInVec3);
          a.movImm64(X0, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(X1, (uint64_t)(uintptr_t)op.ptrB);
          LoadGpr(X2, op.srcA);
          a.addImm(X3, SP, kOffInVec3);
          a.addImm(X4, SP, kOffOutVec3);
          a.addImm(X5, SP, kOffOutExc);
          a.movImm64(X16, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_v3_rv3);
          a.blr(X16);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) {
            a.ldrD(0, SP, kOffOutVec3);
            a.ldrW(X9, SP, kOffOutVec3 + 8);
            a.insLaneS(0, 2, X9);
            StoreVec3(op.dst, 0);
          }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_INST_STR_R4: {
          const auto exits = EmitCallBoundary(op);
          a.movImm64(X0, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(X1, (uint64_t)(uintptr_t)op.ptrB);
          LoadGpr(X2, op.srcA);
          a.movImm64(X3, (uint64_t)(uintptr_t)op.ptrC);
          a.addImm(X4, SP, kOffOutRet);
          a.addImm(X5, SP, kOffOutExc);
          a.movImm64(X16, (uint64_t)(uintptr_t)&zlua_jit_tramp_inst_str_r4);
          a.blr(X16);
          EmitCallReturnCheck(exits);
          if (op.dst != 0xFF) { a.ldrSW(X9, SP, kOffOutRet); StoreGpr(op.dst, X9); }
          EmitPostCallCheck(exits.after);
          break;
        }
        case JOP_CALL_EVENT: {
          const auto exits = EmitCallBoundary(op);
          a.ldrX(X9, X19, kOffCtxCi);
          a.ldrX(X10, X9, kOffCiBase);
          a.ldrX(X0, X19, kOffCtxL);
          a.movImm64(X1, (uint64_t)(uintptr_t)op.ptrA);
          a.movImm64(X2, (uint64_t)(uintptr_t)op.ptrB);
          LoadGpr(X3, op.srcA);
          a.addImm(X4, X10, (uint32_t)((int32_t)op.u32A * kSizeTv));
          a.movImm64(X5, (uint64_t)(uintptr_t)op.ptrC);
          a.addImm(X6, SP, kOffOutExc);
          a.movImm64(X16, (uint64_t)(uintptr_t)&zlua_jit_tramp_event);
          a.blr(X16);
          EmitCallReturnCheck(exits);
          EmitPostCallCheck(exits.after);
          break;
        }
        default:
          break;
      }
    }

    /* ---- Loop Backedge: X20 += X22; CMP X20, X21; B.LE/GE .loop_body ---- */
    a.add(X20, X20, X22);
    a.cmp(X20, X21);
    a.bcond(ir.stepSign > 0 ? COND_LE : COND_GE, lblLoopBody);

    /* ---- Normal Loop Exit ---- */
    a.bind(lblExitOk);
    EmitSpill(ir.exitSpillMask, /*isNormalExit*/ true);
    a.movImm32(X0, 0);
    a.b(lblEpilogue);

    /* ---- Entry Guard Failure ---- */
    a.bind(lblEntryFail);
    a.movImm32(X9, ir.loopStartPc);
    a.strW(X9, X19, kOffCtxDeoptPc);
    a.movImm32(X0, 1);
    a.b(lblEpilogue);

    /* ---- Per-Site Cold Deopt & Exception Stubs ---- */
    for (size_t di = 0; di < deopts.size(); ++di) {
      DeoptSite *d = deopts[di];
      a.bind(d->lbl);
      if (d->exit.status == RaiseException) {
        a.ldrX(X9, SP, kOffOutExc);
        a.strX(X9, X19, kOffCtxPendingExc);
      }
      EmitSpill(d->exit.spillMask, false, d->exit.spillLoop);
      ir.SpillLiterals(d->exit, [&](int reg, uint64_t bits, int tag) {
        a.movImm64(X9, bits);
        a.movImm32(X12, tag);
        a.strX(X9, X11, reg * kSizeTv + kOffTvVal);
        a.strW(X12, X11, reg * kSizeTv + kOffTvTt);
      });
      a.movImm32(X9, d->exit.pc);
      a.strW(X9, X19, kOffCtxDeoptPc);
      a.movImm32(X0, d->exit.status);
      a.b(lblEpilogue);
    }

    /* ---- Epilogue ---- */
    a.bind(lblEpilogue);
    a.ldpD(8,  9,  SP, kOffSaveFp + 0);
    a.ldpD(10, 11, SP, kOffSaveFp + 16);
    a.ldpD(12, 13, SP, kOffSaveFp + 32);
    a.ldpD(14, 15, SP, kOffSaveFp + 48);
    a.ldpX(X27, X28, SP, kOffSaveGpr + 80);
    a.ldpX(X25, X26, SP, kOffSaveGpr + 64);
    a.ldpX(X23, X24, SP, kOffSaveGpr + 48);
    a.ldpX(X21, X22, SP, kOffSaveGpr + 32);
    a.ldpX(X19, X20, SP, kOffSaveGpr + 16);
    a.ldpX(X29, X30, SP, kOffSaveGpr + 0);
    a.addImm(SP, SP, kFrameSize);
    a.ret();
  }
};

static bool EmitLoopARM64Words (const LoopIR &ir, JitVec<uint32_t> &outWords) {
  RegAlloc ra;
  AssignRegs(ir, ra);
  Asm a;
  LoopEmitter emitter(a, ir, ra);
  emitter.EmitAll();
  if (a.code.oom_ || emitter.oom || !outWords.reserve(a.code.size()))
    return false;
  for (size_t i = 0; i < a.code.size(); ++i) {
    if (!outWords.push_back(a.code[i]))
      return false;
  }
  return !outWords.oom_ && outWords.size() > 0;
}

static bool EmitDirectCARM64Words (const DirectCIR &ir, JitVec<uint32_t> &outWords) {
  Asm a;
  if (ir.sig == ZLUA_JIT_CSIG_V3_RV3) {
    /* void entry(const float *X0, float *X1): copy 12 bytes (x, y, z). */
    a.ldrX(X9, X0, 0);
    a.strX(X9, X1, 0);
    a.ldrW(X9, X0, 8);
    a.strW(X9, X1, 8);
    a.ret();
  }
  else if (ir.sig == ZLUA_JIT_CSIG_I64_I64_RI64 || ir.sig == ZLUA_JIT_CSIG_I64_RI64) {
    /* AAPCS64 scratch regs: R0=X0, R1=X1, R2=X9, R3=X10, R4=X11, R5=X12, R6=X13, R7=X14 */
    static constexpr int kMaxDirectRegs = 8;
    static const Reg kMap[kMaxDirectRegs] = { X0, X1, X9, X10, X11, X12, X13, X14 };
    if (ir.numRegs > kMaxDirectRegs)
      return false;
    for (int i = 0; i < ir.numOps; ++i) {
      const DirectCOp &op = ir.ops[i];
      switch (op.op) {
        case DC_MOV:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          a.mov(kMap[op.dst], kMap[op.a]);
          break;
        case DC_LOAD_IMM_I64:
          if (op.dst >= kMaxDirectRegs) return false;
          a.movImm64(kMap[op.dst], (uint64_t)op.immI64);
          break;
        case DC_ADD_I64:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          if (op.b == 0xFF) { a.movImm64(X15, (uint64_t)op.immI64); a.add(kMap[op.dst], kMap[op.a], X15); }
          else {
            if (op.b >= kMaxDirectRegs) return false;
            a.add(kMap[op.dst], kMap[op.a], kMap[op.b]);
          }
          break;
        case DC_SUB_I64:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          if (op.b == 0xFF) { a.movImm64(X15, (uint64_t)op.immI64); a.sub(kMap[op.dst], kMap[op.a], X15); }
          else {
            if (op.b >= kMaxDirectRegs) return false;
            a.sub(kMap[op.dst], kMap[op.a], kMap[op.b]);
          }
          break;
        case DC_MUL_I64:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          if (op.b == 0xFF) { a.movImm64(X15, (uint64_t)op.immI64); a.mul(kMap[op.dst], kMap[op.a], X15); }
          else {
            if (op.b >= kMaxDirectRegs) return false;
            a.mul(kMap[op.dst], kMap[op.a], kMap[op.b]);
          }
          break;
        case DC_NEG_I64:
          if (op.dst >= kMaxDirectRegs || op.a >= kMaxDirectRegs) return false;
          a.neg(kMap[op.dst], kMap[op.a]);
          break;
        case DC_RET:
          if (op.a >= kMaxDirectRegs) return false;
          a.mov(X0, kMap[op.a]);
          a.ret();
          if (a.code.oom_ || !outWords.reserve(a.code.size()))
            return false;
          for (size_t k = 0; k < a.code.size(); ++k) {
            if (!outWords.push_back(a.code[k]))
              return false;
          }
          return !outWords.oom_ && outWords.size() > 0;
        default:
          return false;
      }
    }
    return false;
  }
  else {
    return false;
  }
  if (a.code.oom_ || !outWords.reserve(a.code.size()))
    return false;
  for (size_t k = 0; k < a.code.size(); ++k) {
    if (!outWords.push_back(a.code[k]))
      return false;
  }
  return !outWords.oom_ && outWords.size() > 0;
}

} /* namespace arm64 */

#if ZLUA_JIT_ARCH_ARM64
ZLuaJitLoopEntry EmitLoopARM64 (CodePool *pool, const LoopIR &ir) {
  JitVec<uint32_t> words;
  if (!arm64::EmitLoopARM64Words(ir, words))
    return NULL;
  void *mem = CommitCode(pool, (const uint8_t *)words.data(), words.size() * sizeof(uint32_t));
  return (ZLuaJitLoopEntry)mem;
}

void *EmitDirectCARM64 (CodePool *pool, const DirectCIR &ir) {
  JitVec<uint32_t> words;
  if (!arm64::EmitDirectCARM64Words(ir, words))
    return NULL;
  return CommitCode(pool, (const uint8_t *)words.data(), words.size() * sizeof(uint32_t));
}
#endif

#if defined(ZLUA_JIT_ARM64_TEST_HOST)
bool TestEmitLoopARM64 (const LoopIR &ir, JitVec<uint32_t> &outWords) {
  return arm64::EmitLoopARM64Words(ir, outWords);
}
bool TestEmitDirectCARM64 (const DirectCIR &ir, JitVec<uint32_t> &outWords) {
  return arm64::EmitDirectCARM64Words(ir, outWords);
}
#endif

} /* namespace zlua_jit */

#endif /* ZLUA_VM && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT && (ARM64 || TEST_HOST) */

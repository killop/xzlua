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
  COND_VS = 0x6, COND_VC = 0x7, /* overflow / unordered FP */
  COND_HI = 0x8, COND_LS = 0x9, /* unsigned > / <= (also FP > / <=) */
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

  void cbnz (Reg rt, Label &lbl) {
    uint32_t idx = (uint32_t)code.size();
    if (lbl.boundIdx >= 0) {
      int32_t delta = lbl.boundIdx - (int32_t)idx;
      emit(0xB5000000u | (((uint32_t)delta & 0x7FFFFu) << 5) | rt);
    }
    else {
      Fixup f{ idx, 1 };
      if (!lbl.fixups.push_back(f)) code.oom_ = true;
      emit(0xB5000000u | rt);
    }
  }

  void cbzW (Reg rt, Label &lbl) {
    uint32_t idx = (uint32_t)code.size();
    if (lbl.boundIdx >= 0) {
      int32_t delta = lbl.boundIdx - (int32_t)idx;
      emit(0x34000000u | (((uint32_t)delta & 0x7FFFFu) << 5) | rt);
    }
    else {
      Fixup f{ idx, 1 };
      if (!lbl.fixups.push_back(f)) code.oom_ = true;
      emit(0x34000000u | rt);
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
  void orrReg (Reg rd, Reg rn, Reg rm) { emit(0xAA000000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void eorReg (Reg rd, Reg rn, Reg rm) { emit(0xCA000000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void mvnReg (Reg rd, Reg rm)         { emit(0xAA2003E0u | ((uint32_t)rm << 16) | rd); }
  void lslv (Reg rd, Reg rn, Reg rm)   { emit(0x9AC02000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void lsrv (Reg rd, Reg rn, Reg rm)   { emit(0x9AC02400u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | rd); }
  void lslImm (Reg rd, Reg rn, uint8_t shift) {
    uint8_t s = shift & 63u;
    if (s == 0) { mov(rd, rn); return; }
    uint32_t immr = (uint32_t)((64u - s) & 63u);
    uint32_t imms = (uint32_t)(63u - s);
    emit(0xD3400000u | (immr << 16) | (imms << 10) | ((uint32_t)rn << 5) | rd);
  }
  void lsrImm (Reg rd, Reg rn, uint8_t shift) {
    uint8_t s = shift & 63u;
    if (s == 0) { mov(rd, rn); return; }
    emit(0xD340FC00u | (((uint32_t)s) << 16) | ((uint32_t)rn << 5) | rd);
  }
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
  void ldrB (Reg rt, Reg base, int32_t off) {
    Reg b; uint32_t s; resolveAddr(base, off, 1, b, s);
    emit(0x39400000u | (s << 10) | ((uint32_t)b << 5) | rt);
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
  void fdivD (uint8_t dd, uint8_t dn, uint8_t dm) { emit(0x1E601800u | ((uint32_t)dm << 16) | ((uint32_t)dn << 5) | dd); }
  void fsqrtD (uint8_t dd, uint8_t dn) { emit(0x1E61C000u | ((uint32_t)dn << 5) | dd); }
  void fabsD (uint8_t dd, uint8_t dn) { emit(0x1E60C000u | ((uint32_t)dn << 5) | dd); }
  void fcvtmsX (Reg rd, uint8_t dn) { emit(0x9E700000u | ((uint32_t)dn << 5) | rd); }
  void fminnmD (uint8_t dd, uint8_t dn, uint8_t dm) { emit(0x1E607800u | ((uint32_t)dm << 16) | ((uint32_t)dn << 5) | dd); }
  void fmaxnmD (uint8_t dd, uint8_t dn, uint8_t dm) { emit(0x1E606800u | ((uint32_t)dm << 16) | ((uint32_t)dn << 5) | dd); }
  void csel (Reg rd, Reg rn, Reg rm, Cond c) { emit(0x9A800000u | ((uint32_t)rm << 16) | ((uint32_t)c << 12) | ((uint32_t)rn << 5) | rd); }
  void fcmpD (uint8_t dn, uint8_t dm)             { emit(0x1E602000u | ((uint32_t)dm << 16) | ((uint32_t)dn << 5)); }
  void fcmpZeroD (uint8_t dn)                     { emit(0x1E602008u | ((uint32_t)dn << 5)); }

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
**   [SP + 0x0A0 .. 0x29F]: VSlot[0..31] (32 * 16 = 512B, 16B aligned)
**   [SP + 0x2A0 .. 0x2DF]: Call scratch (outRet +0x2A0, outExc +0x2A8, inVec3 +0x2B0, outVec3 +0x2C0)
**   Total frame = 0x2E0 = 736 bytes (multiple of 16!).
** ========================================================================= */
static constexpr int32_t kFrameSize  = 0x2E0;
static constexpr int32_t kOffSaveGpr = 0x000;
static constexpr int32_t kOffSaveFp  = 0x060;
static constexpr int32_t kOffVSlots  = 0x0A0;
static constexpr int32_t kOffOutRet  = 0x2A0;
static constexpr int32_t kOffOutExc  = 0x2A8;
static constexpr int32_t kOffInVec3  = 0x2B0;
static constexpr int32_t kOffOutVec3 = 0x2C0;

static constexpr int32_t kOffCtxL          = (int32_t)offsetof(ZLuaJitExecCtx, L);
static constexpr int32_t kOffCtxCi         = (int32_t)offsetof(ZLuaJitExecCtx, ci);
static constexpr int32_t kOffCtxCl         = (int32_t)offsetof(ZLuaJitExecCtx, cl);
static constexpr int32_t kOffCtxBase       = (int32_t)offsetof(ZLuaJitExecCtx, base);
static constexpr int32_t kOffCtxEpochPtr   = (int32_t)offsetof(ZLuaJitExecCtx, epochPtr);
static constexpr int32_t kOffCtxPendingExc = (int32_t)offsetof(ZLuaJitExecCtx, pendingExc);
static constexpr int32_t kOffCtxDeoptPc    = (int32_t)offsetof(ZLuaJitExecCtx, deoptPc);
static constexpr int32_t kOffCtxPairsIdx   = (int32_t)offsetof(ZLuaJitExecCtx, pairsStartIdx);
static constexpr int32_t kOffCtxPairsNode  = (int32_t)offsetof(ZLuaJitExecCtx, pairsNodePtr);
static_assert(sizeof(Node) == 32, "LOOP_PAIRS assumes 32-byte Node");

static constexpr int32_t kOffTvVal  = (int32_t)offsetof(TValue, value_);
static constexpr int32_t kOffTvTt   = (int32_t)offsetof(TValue, tt_);
#if ZLUA_VM_INLINE_VEC
static constexpr int32_t kOffTvZ    = (int32_t)offsetof(TValue, z_);
#endif
static constexpr int32_t kSizeTv    = (int32_t)sizeof(TValue);
static constexpr int32_t kOffUdMt   = (int32_t)offsetof(Udata, metatable);
static constexpr int32_t kOffUdLen  = (int32_t)offsetof(Udata, len);
static constexpr int32_t kOffUdMem  = (int32_t)sizeof(UUdata);
static constexpr int32_t kOffTblVer       = (int32_t)offsetof(Table, zlua_shape_ver);
static constexpr int32_t kOffTblIcCached  = (int32_t)offsetof(Table, zlua_ic_cached);
static constexpr int32_t kOffTblMtKind    = (int32_t)offsetof(Table, zlua_mt_kind);
static constexpr int32_t kOffTblLsizenode = (int32_t)offsetof(Table, lsizenode);
static constexpr int32_t kOffTblSizearray = (int32_t)offsetof(Table, sizearray);
static constexpr int32_t kOffTblArray     = (int32_t)offsetof(Table, array);
static constexpr int32_t kOffTblNode      = (int32_t)offsetof(Table, node);
static constexpr int32_t kOffTblLastfree  = (int32_t)offsetof(Table, lastfree);
static constexpr int32_t kOffTblMetatable = (int32_t)offsetof(Table, metatable);
static constexpr int32_t kOffNodeVal      = (int32_t)offsetof(Node, i_val);
static constexpr int32_t kOffNodeKeyVal   = (int32_t)offsetof(Node, i_key.nk.value_);
static constexpr int32_t kOffNodeKeyTt    = (int32_t)offsetof(Node, i_key.nk.tt_);
static constexpr int32_t kOffClUpv  = (int32_t)offsetof(LClosure, upvals);
static constexpr int32_t kOffUpvV   = (int32_t)offsetof(UpVal, v);
static constexpr int32_t kOffCiBase = (int32_t)offsetof(CallInfo, u.l.base);

/* Fixed loop registers:
**   X19 = ZLuaJitExecCtx *ctx
**   LOOP_INT_FOR:   X20 = idx, X21 = limit, X22 = step
**   LOOP_IPAIRS:    X20 = idx (1-based), X21 = Table*
**   LOOP_FLOAT_FOR: D13 = idx, D14 = limit, D15 = step (all callee-saved in AAPCS64!)
**   X23..X28 = up to 6 pinned hot GPR vregs!
**   D8..D15 (or D8..D12 for LOOP_FLOAT_FOR) = pinned hot F64 vregs (or V8..V15 Vec3 when !hasExternalCalls).
*/
struct RegAlloc {
  int8_t gprOf[kMaxVRegs];
  int8_t fpOf[kMaxVRegs];
};

static void AssignRegs (const LoopIR &ir, RegAlloc &ra) {
  static const Reg kPinnedGprs[6] = { X23, X24, X25, X26, X27, X28 };
  static const uint8_t kPinnedFps[8] = { 8, 9, 10, 11, 12, 13, 14, 15 };
  const int maxF = (ir.loopKind == LOOP_FLOAT_FOR) ? 5 : 8;
  int nextG = 0, nextF = 0;
  for (int i = 0; i < kMaxVRegs; ++i) { ra.gprOf[i] = -1; ra.fpOf[i] = -1; }

  /* AAPCS64 safety: upper 64 bits of V8..V15 are caller-saved, so only pin 128-bit Vec3 in V8..V15 in leaf loops! */
  const bool canPinVec3 = !ir.hasExternalCalls;

  for (int v = 0; v < ir.forBaseReg && v < ir.numVRegs; ++v) {
    if (!ir.vregModified[v]) continue;
    if (IsGprValType(ir.vregType[v]) && nextG < 6)
      ra.gprOf[v] = (int8_t)kPinnedGprs[nextG++];
    else if ((ir.vregType[v] == JV_F64 || (canPinVec3 && ir.vregType[v] == JV_ZVEC3)) && nextF < maxF)
      ra.fpOf[v] = (int8_t)kPinnedFps[nextF++];
  }
  if ((ir.loopKind == LOOP_IPAIRS || ir.loopKind == LOOP_PAIRS) && ir.ipairsNvars == 2) {
    const int vv = ir.forBaseReg + 4;
    if (vv < ir.numVRegs) {
      if (IsGprValType(ir.vregType[vv]) && nextG < 6)
        ra.gprOf[vv] = (int8_t)kPinnedGprs[nextG++];
      else if ((ir.vregType[vv] == JV_F64 || (canPinVec3 && ir.vregType[vv] == JV_ZVEC3)) && nextF < maxF)
        ra.fpOf[vv] = (int8_t)kPinnedFps[nextF++];
    }
  }
  for (int v = ir.maxLuaReg; v < ir.numVRegs; ++v) {
    if (ra.gprOf[v] >= 0 || ra.fpOf[v] >= 0) continue;
    if (IsGprValType(ir.vregType[v]) && nextG < 6)
      ra.gprOf[v] = (int8_t)kPinnedGprs[nextG++];
    else if ((ir.vregType[v] == JV_F64 || (canPinVec3 && ir.vregType[v] == JV_ZVEC3)) && nextF < maxF)
      ra.fpOf[v] = (int8_t)kPinnedFps[nextF++];
  }
  for (int v = 0; v < ir.numVRegs; ++v) {
    if (ra.gprOf[v] >= 0 || ra.fpOf[v] >= 0) continue;
    if (IsGprValType(ir.vregType[v]) && nextG < 6)
      ra.gprOf[v] = (int8_t)kPinnedGprs[nextG++];
    else if ((ir.vregType[v] == JV_F64 || (canPinVec3 && ir.vregType[v] == JV_ZVEC3)) && nextF < maxF)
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
    if (vreg == kVRegLoopIdx) { a.fmovD(dstD, 13); return; }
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

  void UnboxVerifiedTv (Reg tvBase, int32_t tvDisp, int32_t expectedTt, uint8_t dstVReg) {
    if (expectedTt == LUA_TNUMFLT) {
      a.ldrD(0, tvBase, tvDisp + kOffTvVal);
      StoreF64(dstVReg, 0);
    }
    else if (expectedTt == LUA_TBOOLEAN) {
      Label isZ;
      a.ldrW(X9, tvBase, tvDisp + kOffTvVal);
      a.movImm32(X10, 0);
      a.cbzW(X9, isZ);
      a.movImm32(X10, 1);
      a.bind(isZ);
      StoreGpr(dstVReg, X10);
    }
    else {
      a.ldrX(X9, tvBase, tvDisp + kOffTvVal);
      StoreGpr(dstVReg, X9);
    }
  }

  void EmitSpill (uint32_t mask, bool isNormalExit, bool spillLoop = true) {
    if (!spillLoop && mask == 0) return;
    /* Reload fresh base = ctx->ci->u.l.base into X11. */
    a.ldrX(X10, X19, kOffCtxCi);
    a.ldrX(X11, X10, kOffCiBase);

    if (spillLoop) {
      const int32_t fbOff = ir.forBaseReg * kSizeTv;
      const int32_t fiOff = (ir.forBaseReg + 3) * kSizeTv;
      if (ir.loopKind == LOOP_INT_FOR) {
        a.mov(X9, X20);
        if (isNormalExit) a.sub(X9, X9, X22);
        a.movImm32(X12, LUA_TNUMINT);
        a.strX(X9, X11, fbOff + kOffTvVal);
        a.strW(X12, X11, fbOff + kOffTvTt);
        a.strX(X9, X11, fiOff + kOffTvVal);
        a.strW(X12, X11, fiOff + kOffTvTt);
      }
      else if (ir.loopKind == LOOP_FLOAT_FOR) {
        a.movImm32(X12, LUA_TNUMFLT);
        a.strD(13, X11, fbOff + kOffTvVal);
        a.strW(X12, X11, fbOff + kOffTvTt);
        a.strD(13, X11, fiOff + kOffTvVal);
        a.strW(X12, X11, fiOff + kOffTvTt);
      }
      else if (ir.loopKind == LOOP_IPAIRS) {
        const int32_t ctrlOff = (ir.forBaseReg + 2) * kSizeTv;
        a.movImm32(X12, LUA_TNUMINT);
        a.strX(X20, X11, ctrlOff + kOffTvVal);
        a.strW(X12, X11, ctrlOff + kOffTvTt);
        if (isNormalExit) {
          a.strW(XZR, X11, fiOff + kOffTvTt);
          if (ir.ipairsNvars == 2)
            a.strW(XZR, X11, (ir.forBaseReg + 4) * kSizeTv + kOffTvTt);
        }
        else {
          a.strX(X20, X11, fiOff + kOffTvVal);
          a.strW(X12, X11, fiOff + kOffTvTt);
        }
      }
      else {
        /* LOOP_PAIRS: X20 = last valid node index, X21 = Table*. */
        if (isNormalExit) {
          a.strW(XZR, X11, fiOff + kOffTvTt);
          if (ir.ipairsNvars == 2)
            a.strW(XZR, X11, (ir.forBaseReg + 4) * kSizeTv + kOffTvTt);
        }
        else {
          const int32_t ctrlOff = (ir.forBaseReg + 2) * kSizeTv;
          a.ldrX(X13, X21, kOffTblNode);
          a.addLsl(X13, X13, X20, 5); /* X13 = &h->node[X20] */
          a.ldrX(X9, X13, kOffNodeKeyVal);
          a.ldrW(X12, X13, kOffNodeKeyTt);
          a.strX(X9, X11, ctrlOff + kOffTvVal);
          a.strW(X12, X11, ctrlOff + kOffTvTt);
          a.strX(X9, X11, fiOff + kOffTvVal);
          a.strW(X12, X11, fiOff + kOffTvTt);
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
      const uint8_t vr = (uint8_t)r;
      if (vr >= ir.numVRegs) continue;
      const int32_t off = r * kSizeTv;
      const ValType vt = ir.vregType[vr];
      if (vt == JV_I64) {
        LoadGpr(X9, vr);
        a.movImm32(X12, LUA_TNUMINT);
        a.strX(X9, X11, off + kOffTvVal);
        a.strW(X12, X11, off + kOffTvTt);
      }
      else if (vt == JV_F64) {
        LoadF64(0, vr);
        a.movImm32(X12, LUA_TNUMFLT);
        a.strD(0, X11, off + kOffTvVal);
        a.strW(X12, X11, off + kOffTvTt);
      }
      else if (vt == JV_BOOL) {
        LoadGpr(X9, vr);
        a.movImm32(X12, LUA_TBOOLEAN);
        a.strW(X9, X11, off + kOffTvVal);
        a.strW(X12, X11, off + kOffTvTt);
      }
      else if (vt == JV_TABLE) {
        LoadGpr(X9, vr);
        a.movImm32(X12, ctb(LUA_TTABLE));
        a.strX(X9, X11, off + kOffTvVal);
        a.strW(X12, X11, off + kOffTvTt);
      }
      else if (vt == JV_OPT_TABLE) {
        Label lblNil, lblDone;
        LoadGpr(X9, vr);
        a.cbz(X9, lblNil);
        a.movImm32(X12, ctb(LUA_TTABLE));
        a.strX(X9, X11, off + kOffTvVal);
        a.strW(X12, X11, off + kOffTvTt);
        a.b(lblDone);
        a.bind(lblNil);
        a.strW(XZR, X11, off + kOffTvTt);
        a.bind(lblDone);
      }
#if ZLUA_VM_INLINE_VEC
      else if (vt == JV_ZVEC3) {
        LoadVec3(0, vr);
        a.strD(0, X11, off + kOffTvVal);
        a.movImm32(X12, ir.vregFullTt[vr]);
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
    Label pcLabels[kMaxLoopBytecodes + 2];
    auto PcLbl = [&](int32_t targetPc) -> Label& {
      int32_t idx = targetPc - ir.loopStartPc;
      if (idx < 0 || idx >= kMaxLoopBytecodes + 2) {
        oom = true;
        a.code.oom_ = true;
        return oomFallbackLbl;
      }
      return pcLabels[idx];
    };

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
    if (ir.loopKind == LOOP_INT_FOR) {
      a.movImm32(X11, LUA_TNUMINT);
      a.ldrW(X9, X15, fbOff + kOffTvTt);               a.cmpW(X9, X11); a.bcond(COND_NE, lblEntryFail);
      a.ldrW(X9, X15, fbOff + kSizeTv + kOffTvTt);     a.cmpW(X9, X11); a.bcond(COND_NE, lblEntryFail);
      a.ldrW(X9, X15, fbOff + 2 * kSizeTv + kOffTvTt); a.cmpW(X9, X11); a.bcond(COND_NE, lblEntryFail);
      a.ldrX(X20, X15, fbOff + kOffTvVal);               /* idx */
      a.ldrX(X21, X15, fbOff + kSizeTv + kOffTvVal);     /* limit */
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
    }
    else if (ir.loopKind == LOOP_FLOAT_FOR) {
      a.movImm32(X11, LUA_TNUMFLT);
      a.ldrW(X9, X15, fbOff + kOffTvTt);               a.cmpW(X9, X11); a.bcond(COND_NE, lblEntryFail);
      a.ldrW(X9, X15, fbOff + kSizeTv + kOffTvTt);     a.cmpW(X9, X11); a.bcond(COND_NE, lblEntryFail);
      a.ldrW(X9, X15, fbOff + 2 * kSizeTv + kOffTvTt); a.cmpW(X9, X11); a.bcond(COND_NE, lblEntryFail);
      a.ldrD(13, X15, fbOff + kOffTvVal);               /* D13 = idx */
      a.ldrD(14, X15, fbOff + kSizeTv + kOffTvVal);     /* D14 = limit */
      a.ldrD(15, X15, fbOff + 2 * kSizeTv + kOffTvVal); /* D15 = step */
      if (ir.stepSign > 0) {
        /* Fail if step <= 0.0 or NaN (COND_LE: Z==1 || N!=V, true on NaN!) */
        a.fcmpZeroD(15);
        a.bcond(COND_LE, lblEntryFail);
        /* Fail if idx > limit or NaN (COND_HI: C==1 && Z==0, true on NaN!) */
        a.fcmpD(13, 14);
        a.bcond(COND_HI, lblEntryFail);
      }
      else {
        /* Fail if step >= 0.0 or NaN (COND_PL: N==0, true on >=0 and NaN!) */
        a.fcmpZeroD(15);
        a.bcond(COND_PL, lblEntryFail);
        /* Fail if limit > idx or NaN (COND_HI: C==1 && Z==0, true on NaN!) */
        a.fcmpD(14, 13);
        a.bcond(COND_HI, lblEntryFail);
      }
    }
    else if (ir.loopKind == LOOP_IPAIRS) {
      /* LOOP_IPAIRS: X20 = idx, X21 = Table* */
      a.ldrW(X9, X15, fbOff + kOffTvTt);
      a.movImm32(X10, LUA_TLCF);
      a.cmpW(X9, X10);
      a.bcond(COND_NE, lblEntryFail);
      a.ldrX(X9, X15, fbOff + kOffTvVal);
      a.movImm64(X10, (uint64_t)(uintptr_t)ir.ipairsAuxPtr);
      a.cmp(X9, X10);
      a.bcond(COND_NE, lblEntryFail);

      a.ldrW(X9, X15, fbOff + kSizeTv + kOffTvTt);
      a.movImm32(X10, ctb(LUA_TTABLE));
      a.cmpW(X9, X10);
      a.bcond(COND_NE, lblEntryFail);
      a.ldrX(X21, X15, fbOff + kSizeTv + kOffTvVal);
      a.ldrX(X9, X21, kOffTblMetatable);
      a.cbnz(X9, lblEntryFail);

      a.movImm32(X10, LUA_TNUMINT);
      a.ldrW(X9, X15, fbOff + 2 * kSizeTv + kOffTvTt); a.cmpW(X9, X10); a.bcond(COND_NE, lblEntryFail);
      a.ldrW(X9, X15, fbOff + 3 * kSizeTv + kOffTvTt); a.cmpW(X9, X10); a.bcond(COND_NE, lblEntryFail);
      a.ldrX(X20, X15, fbOff + 2 * kSizeTv + kOffTvVal);
      a.cmpImm(X20, 1);
      a.bcond(COND_LT, lblEntryFail);
      a.ldrX(X9, X15, fbOff + 3 * kSizeTv + kOffTvVal);
      a.cmp(X9, X20);
      a.bcond(COND_NE, lblEntryFail);

      if (ir.ipairsNvars == 2) {
        const uint8_t valReg = (uint8_t)(ir.forBaseReg + 4);
        const int32_t valOff = (int32_t)valReg * kSizeTv;
        a.ldrW(X9, X15, valOff + kOffTvTt);
        a.movImm32(X10, ir.ipairsValTt);
        a.cmpW(X9, X10);
        a.bcond(COND_NE, lblEntryFail);
        UnboxVerifiedTv(X15, valOff, ir.ipairsValTt, valReg);
      }
    }
    else {
      /* LOOP_PAIRS: X20 = node index, X21 = Table* */
      a.ldrW(X9, X15, fbOff + kOffTvTt);
      a.movImm32(X10, LUA_TLCF);
      a.cmpW(X9, X10);
      a.bcond(COND_NE, lblEntryFail);
      a.ldrX(X9, X15, fbOff + kOffTvVal);
      a.movImm64(X10, (uint64_t)(uintptr_t)ir.ipairsAuxPtr);
      a.cmp(X9, X10);
      a.bcond(COND_NE, lblEntryFail);

      a.ldrW(X9, X15, fbOff + kSizeTv + kOffTvTt);
      a.movImm32(X10, ctb(LUA_TTABLE));
      a.cmpW(X9, X10);
      a.bcond(COND_NE, lblEntryFail);
      a.ldrX(X21, X15, fbOff + kSizeTv + kOffTvVal);
      a.ldrX(X9, X21, kOffTblMetatable);
      a.cbnz(X9, lblEntryFail);
      a.ldrW(X9, X21, kOffTblSizearray);
      a.cbnzW(X9, lblEntryFail);
      a.ldrX(X9, X21, kOffTblNode);
      a.ldrX(X10, X19, kOffCtxPairsNode);
      a.cmp(X9, X10);
      a.bcond(COND_NE, lblEntryFail);

      a.ldrW(X20, X19, kOffCtxPairsIdx); /* zero-extends >= 0 int32_t */
      if (ir.ipairsNvars == 2) {
        const uint8_t valReg = (uint8_t)(ir.forBaseReg + 4);
        const int32_t valOff = (int32_t)valReg * kSizeTv;
        a.ldrW(X9, X15, valOff + kOffTvTt);
        a.movImm32(X10, ir.ipairsValTt);
        a.cmpW(X9, X10);
        a.bcond(COND_NE, lblEntryFail);
        UnboxVerifiedTv(X15, valOff, ir.ipairsValTt, valReg);
      }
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
        case JG_REG_BOOL: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.ldrW(X9, X15, off + kOffTvTt);
          a.movImm32(X10, LUA_TBOOLEAN);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrW(X9, X15, off + kOffTvVal);
          StoreGpr(g.vreg, X9);
          break;
        }
        case JG_REG_TABLE: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.ldrW(X9, X15, off + kOffTvTt);
          a.movImm32(X10, ctb(LUA_TTABLE));
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrX(X9, X15, off + kOffTvVal);
          if (g.ptrA) {
            a.movImm64(X10, (uint64_t)(uintptr_t)g.ptrA);
            a.cmp(X9, X10);
            a.bcond(COND_NE, lblEntryFail);
          }
          StoreGpr(g.vreg, X9);
          break;
        }
        case JG_REG_OPT_TABLE: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          Label lblIsTbl, lblOptDone;
          a.ldrW(X9, X15, off + kOffTvTt);
          a.movImm32(X10, ctb(LUA_TTABLE));
          a.cmpW(X9, X10);
          a.bcond(COND_EQ, lblIsTbl);
          a.cbnzW(X9, lblEntryFail); /* LUA_TNIL == 0 */
          a.movImm32(X9, 0);
          a.b(lblOptDone);
          a.bind(lblIsTbl);
          a.ldrX(X9, X15, off + kOffTvVal);
          a.bind(lblOptDone);
          StoreGpr(g.vreg, X9);
          break;
        }
        case JG_UPVAL_TABLE: {
          LoadUpvalPtr(X14, g.luaRegOrUv);
          a.ldrW(X9, X14, kOffTvTt);
          a.movImm32(X10, ctb(LUA_TTABLE));
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrX(X9, X14, kOffTvVal);
          if (g.ptrA) {
            a.movImm64(X10, (uint64_t)(uintptr_t)g.ptrA);
            a.cmp(X9, X10);
            a.bcond(COND_NE, lblEntryFail);
          }
          StoreGpr(g.vreg, X9);
          break;
        }
        case JG_UPVAL_I64: {
          LoadUpvalPtr(X14, g.luaRegOrUv);
          a.ldrW(X9, X14, kOffTvTt);
          a.movImm32(X10, LUA_TNUMINT);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrX(X9, X14, kOffTvVal);
          StoreGpr(g.vreg, X9);
          break;
        }
        case JG_UPVAL_F64: {
          LoadUpvalPtr(X14, g.luaRegOrUv);
          a.ldrW(X9, X14, kOffTvTt);
          a.movImm32(X10, LUA_TNUMFLT);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrD(0, X14, kOffTvVal);
          StoreF64(g.vreg, 0);
          break;
        }
        case JG_UPVAL_BOOL: {
          LoadUpvalPtr(X14, g.luaRegOrUv);
          a.ldrW(X9, X14, kOffTvTt);
          a.movImm32(X10, LUA_TBOOLEAN);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrW(X9, X14, kOffTvVal);
          StoreGpr(g.vreg, X9);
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
        case JG_REG_LCF: {
          int32_t off = (int32_t)g.luaRegOrUv * kSizeTv;
          a.ldrW(X9, X15, off + kOffTvTt);
          a.movImm32(X10, LUA_TLCF);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, lblEntryFail);
          a.ldrX(X9, X15, off + kOffTvVal);
          a.movImm64(X10, (uint64_t)(uintptr_t)g.ptrA);
          a.cmp(X9, X10);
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

        case JOP_LOAD_IMM_BOOL:
          a.movImm32(X9, op.immI64 ? 1 : 0);
          StoreGpr(op.dst, X9);
          break;
        case JOP_MOVE_BOOL:
        case JOP_MOVE_TABLE:
          LoadGpr(X9, op.srcA);
          StoreGpr(op.dst, X9);
          break;
        case JOP_NOT_VAL: {
          Label lblNonZero;
          LoadGpr(X10, op.srcA);
          a.movImm32(X9, 0);
          a.cbnz(X10, lblNonZero);
          a.movImm32(X9, 1);
          a.bind(lblNonZero);
          StoreGpr(op.dst, X9);
          break;
        }

        case JOP_BAND_I64:
        case JOP_BOR_I64:
        case JOP_BXOR_I64: {
          LoadGpr(X9, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(X10, (uint64_t)op.immI64);
          else LoadGpr(X10, op.srcB);
          if (op.op == JOP_BAND_I64) a.andReg(X9, X9, X10);
          else if (op.op == JOP_BOR_I64) a.orrReg(X9, X9, X10);
          else a.eorReg(X9, X9, X10);
          StoreGpr(op.dst, X9);
          break;
        }
        case JOP_BNOT_I64:
          LoadGpr(X9, op.srcA);
          a.mvnReg(X9, X9);
          StoreGpr(op.dst, X9);
          break;
        case JOP_SHL_I64:
        case JOP_SHR_I64: {
          if (op.srcB == kVRegImm) {
            if (op.immI64 <= -64 || op.immI64 >= 64) {
              a.movImm32(X9, 0);
            }
            else {
              int sh = (op.op == JOP_SHR_I64) ? -(int)op.immI64 : (int)op.immI64;
              LoadGpr(X9, op.srcA);
              if (sh > 0) a.lslImm(X9, X9, (uint8_t)sh);
              else if (sh < 0) a.lsrImm(X9, X9, (uint8_t)(-sh));
            }
            StoreGpr(op.dst, X9);
          }
          else {
            Label lblRight, lblZero, lblDone;
            LoadGpr(X9, op.srcA);
            LoadGpr(X10, op.srcB);
            if (op.op == JOP_SHR_I64)
              a.neg(X10, X10);
            a.cmp(X10, XZR);
            a.bcond(COND_LT, lblRight);
            a.cmpImm(X10, 64);
            a.bcond(COND_HS, lblZero);
            a.lslv(X9, X9, X10);
            a.b(lblDone);
            a.bind(lblRight);
            a.neg(X10, X10);
            a.cmpImm(X10, 64);
            a.bcond(COND_HS, lblZero);
            a.lsrv(X9, X9, X10);
            a.b(lblDone);
            a.bind(lblZero);
            a.movImm32(X9, 0);
            a.bind(lblDone);
            StoreGpr(op.dst, X9);
          }
          break;
        }

        case JOP_ADD_F64:
        case JOP_SUB_F64:
        case JOP_MUL_F64:
        case JOP_DIV_F64: {
          uint8_t da = (op.srcA == kVRegLoopIdx) ? 13 : ((op.srcA < kMaxVRegs && ra.fpOf[op.srcA] >= 0) ? (uint8_t)ra.fpOf[op.srcA] : 0);
          if (op.srcA != kVRegLoopIdx && (op.srcA >= kMaxVRegs || ra.fpOf[op.srcA] < 0)) LoadF64(0, op.srcA);
          uint8_t db = 1;
          if (op.srcB == kVRegImm) {
            uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
            a.movImm64(X9, bits); a.fmovXToD(1, X9);
          }
          else if (op.srcB == kVRegLoopIdx) db = 13;
          else if (op.srcB < kMaxVRegs && ra.fpOf[op.srcB] >= 0) db = (uint8_t)ra.fpOf[op.srcB];
          else LoadF64(1, op.srcB);
          uint8_t dd = (op.dst < kMaxVRegs && ra.fpOf[op.dst] >= 0) ? (uint8_t)ra.fpOf[op.dst] : 0;
          if (op.op == JOP_ADD_F64) a.faddD(dd, da, db);
          else if (op.op == JOP_SUB_F64) a.fsubD(dd, da, db);
          else if (op.op == JOP_MUL_F64) a.fmulD(dd, da, db);
          else a.fdivD(dd, da, db);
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

        /* ---- Phase 3A/3B: Pure Lua Array / Table Field Ops ---- */
        case JOP_LUA_ARR_GET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          Reg tblR = X11;
          if (op.srcA == kVRegImm) {
            a.movImm64(tblR, (uint64_t)(uintptr_t)op.ptrA);
          }
          else {
            tblR = (op.srcA < kMaxVRegs && ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X11;
            if (op.srcA >= kMaxVRegs || ra.gprOf[op.srcA] < 0) LoadGpr(X11, op.srcA);
            if (op.u32B & 2u) a.cbz(tblR, deoptLbl);
          }
          if (op.srcB == kVRegImm) a.movImm64(X10, (uint64_t)op.immI64 - 1u);
          else { LoadGpr(X10, op.srcB); a.subImm(X10, X10, 1); }
          a.ldrW(X12, tblR, kOffTblSizearray);
          a.cmp(X10, X12);
          a.bcond(COND_HS, deoptLbl);

          a.ldrX(X13, tblR, kOffTblArray);
          a.addLsl(X13, X13, X10, 4); /* X13 = &h->array[idx - 1] */
          a.ldrW(X9, X13, kOffTvTt);
          a.movImm32(X10, (int32_t)op.u32A);
          if (op.u32B & 1u) {
            Label lblGotTbl, lblDone;
            a.cmpW(X9, X10);
            a.bcond(COND_EQ, lblGotTbl);
            a.cbnzW(X9, deoptLbl); /* must be LUA_TNIL (0) */
            a.ldrX(X9, tblR, kOffTblMetatable);
            a.cbnz(X9, deoptLbl);
            a.movImm32(X9, 0);
            StoreGpr(op.dst, X9);
            a.b(lblDone);
            a.bind(lblGotTbl);
            UnboxVerifiedTv(X13, 0, (int32_t)op.u32A, op.dst);
            a.bind(lblDone);
          }
          else {
            a.cmpW(X9, X10);
            a.bcond(COND_NE, deoptLbl);
            UnboxVerifiedTv(X13, 0, (int32_t)op.u32A, op.dst);
          }
          break;
        }

        case JOP_LUA_ARR_SET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          Reg tblR = X11;
          if (op.srcA == kVRegImm) {
            a.movImm64(tblR, (uint64_t)(uintptr_t)op.ptrA);
          }
          else {
            tblR = (op.srcA < kMaxVRegs && ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X11;
            if (op.srcA >= kMaxVRegs || ra.gprOf[op.srcA] < 0) LoadGpr(X11, op.srcA);
            if (op.u32B & 2u) a.cbz(tblR, deoptLbl);
          }
          a.ldrB(X9, tblR, kOffTblMtKind);
          a.cbnzW(X9, deoptLbl);
          a.ldrB(X9, tblR, kOffTblIcCached);
          a.movImm32(X10, ZLUA_WATCH_FROZEN | ZLUA_WATCH_MUTATION | ZLUA_WATCH_COMPACT_HASH);
          a.andReg(X9, X9, X10);
          a.cbnzW(X9, deoptLbl);

          if (op.srcB == kVRegImm) a.movImm64(X10, (uint64_t)op.immI64 - 1u);
          else { LoadGpr(X10, op.srcB); a.subImm(X10, X10, 1); }
          a.ldrW(X12, tblR, kOffTblSizearray);
          a.cmp(X10, X12);
          a.bcond(COND_HS, deoptLbl);

          a.ldrX(X13, tblR, kOffTblArray);
          a.addLsl(X13, X13, X10, 4); /* X13 = &h->array[idx - 1] */

          Label lblSlotWritable;
          a.ldrX(X9, tblR, kOffTblMetatable);
          a.cbz(X9, lblSlotWritable);
          a.ldrW(X9, X13, kOffTvTt);
          a.cbzW(X9, deoptLbl); /* LUA_TNIL == 0 */
          a.bind(lblSlotWritable);

          if (op.u32A == LUA_TNUMFLT) {
            if (op.srcC == kVRegImm) {
              uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
              a.movImm64(X9, bits);
              a.strX(X9, X13, kOffTvVal);
            }
            else {
              LoadF64(0, op.srcC);
              a.strD(0, X13, kOffTvVal);
            }
            a.movImm32(X10, LUA_TNUMFLT);
            a.strW(X10, X13, kOffTvTt);
          }
          else if (op.u32A == LUA_TBOOLEAN) {
            if (op.srcC == kVRegImm) a.movImm32(X9, op.immI64B ? 1 : 0);
            else LoadGpr(X9, op.srcC);
            a.movImm32(X10, LUA_TBOOLEAN);
            a.strW(X9, X13, kOffTvVal);
            a.strW(X10, X13, kOffTvTt);
          }
          else {
            if (op.srcC == kVRegImm) a.movImm64(X9, (uint64_t)op.immI64B);
            else LoadGpr(X9, op.srcC);
            a.movImm32(X10, LUA_TNUMINT);
            a.strX(X9, X13, kOffTvVal);
            a.strW(X10, X13, kOffTvTt);
          }
          break;
        }

        case JOP_LUA_SLOT_GET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          if (op.u32B != 0) {
            a.movImm64(X11, (uint64_t)(uintptr_t)op.ptrB);
            a.ldrW(X9, X11, kOffTblVer);
            a.movImm32(X10, (int32_t)op.u32C);
            a.cmpW(X9, X10);
            a.bcond(COND_NE, deoptLbl);
          }
          a.movImm64(X13, (uint64_t)(uintptr_t)op.ptrA);
          a.ldrW(X9, X13, kOffTvTt);
          a.movImm32(X10, (int32_t)op.u32A);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, deoptLbl);
          UnboxVerifiedTv(X13, 0, (int32_t)op.u32A, op.dst);
          break;
        }

        case JOP_LUA_HINT_GET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          Reg tblR = (op.srcA < kMaxVRegs && ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X11;
          if (op.srcA >= kMaxVRegs || ra.gprOf[op.srcA] < 0) LoadGpr(X11, op.srcA);
          if (op.indexIsList) a.cbz(tblR, deoptLbl);
          a.ldrX(X12, tblR, kOffTblLastfree);
          a.cbz(X12, deoptLbl);

          a.ldrX(X13, tblR, kOffTblNode);
          Label lblCompact, lblCapOk;
          a.ldrB(X9, tblR, kOffTblIcCached);
          a.movImm32(X10, ZLUA_WATCH_COMPACT_HASH);
          a.andReg(X9, X9, X10);
          a.cbnzW(X9, lblCompact);
          if (op.u32B > 0) {
            a.ldrB(X9, tblR, kOffTblLsizenode);
            a.cmpWImm(X9, op.u32B);
            a.bcond(COND_LO, deoptLbl);
          }
          a.b(lblCapOk);
          a.bind(lblCompact);
          a.sub(X12, X12, X13);
          a.movImm64(X10, (uint64_t)op.u32A);
          a.cmp(X12, X10);
          a.bcond(COND_LS, deoptLbl);
          a.bind(lblCapOk);

          if (op.u32A != 0)
            a.addImm(X13, X13, op.u32A);
          a.ldrW(X9, X13, kOffNodeKeyTt);
          a.movImm32(X10, ctb(LUA_TSHRSTR));
          a.cmpW(X9, X10);
          a.bcond(COND_NE, deoptLbl);
          a.ldrX(X9, X13, kOffNodeKeyVal);
          a.movImm64(X10, (uint64_t)(uintptr_t)op.ptrA);
          a.cmp(X9, X10);
          a.bcond(COND_NE, deoptLbl);
          a.ldrW(X9, X13, kOffNodeVal + kOffTvTt);
          a.movImm32(X10, (int32_t)op.u32C);
          a.cmpW(X9, X10);
          a.bcond(COND_NE, deoptLbl);
          UnboxVerifiedTv(X13, kOffNodeVal, (int32_t)op.u32C, op.dst);
          break;
        }

        case JOP_LUA_HINT_SET: {
          Label &deoptLbl = MakeDeopt(op.GuardExit());
          Reg tblR = (op.srcA < kMaxVRegs && ra.gprOf[op.srcA] >= 0) ? (Reg)ra.gprOf[op.srcA] : X11;
          if (op.srcA >= kMaxVRegs || ra.gprOf[op.srcA] < 0) LoadGpr(X11, op.srcA);
          if (op.indexIsList) a.cbz(tblR, deoptLbl);
          a.ldrB(X9, tblR, kOffTblMtKind);
          a.cbnzW(X9, deoptLbl);
          a.ldrB(X9, tblR, kOffTblIcCached);
          a.movImm32(X10, ZLUA_WATCH_FROZEN | ZLUA_WATCH_MUTATION | ZLUA_WATCH_COMPACT_HASH);
          a.andReg(X9, X9, X10);
          a.cbnzW(X9, deoptLbl);
          a.ldrX(X12, tblR, kOffTblLastfree);
          a.cbz(X12, deoptLbl);
          if (op.u32B > 0) {
            a.ldrB(X9, tblR, kOffTblLsizenode);
            a.cmpWImm(X9, op.u32B);
            a.bcond(COND_LO, deoptLbl);
          }
          a.ldrX(X13, tblR, kOffTblNode);
          if (op.u32A != 0)
            a.addImm(X13, X13, op.u32A);
          a.ldrW(X9, X13, kOffNodeKeyTt);
          a.movImm32(X10, ctb(LUA_TSHRSTR));
          a.cmpW(X9, X10);
          a.bcond(COND_NE, deoptLbl);
          a.ldrX(X9, X13, kOffNodeKeyVal);
          a.movImm64(X10, (uint64_t)(uintptr_t)op.ptrA);
          a.cmp(X9, X10);
          a.bcond(COND_NE, deoptLbl);
          a.ldrW(X9, X13, kOffNodeVal + kOffTvTt);
          a.cbzW(X9, deoptLbl); /* LUA_TNIL == 0 */

          if (op.u32C == LUA_TNUMFLT) {
            if (op.srcB == kVRegImm) {
              uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
              a.movImm64(X9, bits);
              a.strX(X9, X13, kOffNodeVal + kOffTvVal);
            }
            else {
              LoadF64(0, op.srcB);
              a.strD(0, X13, kOffNodeVal + kOffTvVal);
            }
            a.movImm32(X10, LUA_TNUMFLT);
            a.strW(X10, X13, kOffNodeVal + kOffTvTt);
          }
          else if (op.u32C == LUA_TBOOLEAN) {
            if (op.srcB == kVRegImm) a.movImm32(X9, op.immI64 ? 1 : 0);
            else LoadGpr(X9, op.srcB);
            a.movImm32(X10, LUA_TBOOLEAN);
            a.strW(X9, X13, kOffNodeVal + kOffTvVal);
            a.strW(X10, X13, kOffNodeVal + kOffTvTt);
          }
          else {
            if (op.srcB == kVRegImm) a.movImm64(X9, (uint64_t)op.immI64);
            else LoadGpr(X9, op.srcB);
            a.movImm32(X10, LUA_TNUMINT);
            a.strX(X9, X13, kOffNodeVal + kOffTvVal);
            a.strW(X10, X13, kOffNodeVal + kOffTvTt);
          }
          break;
        }

        /* ---- Phase 3B: Intra-loop Forward Control Flow ---- */
        case JOP_PC_LABEL:
          a.bind(PcLbl((int32_t)op.u32A));
          break;
        case JOP_JMP:
          a.b(PcLbl((int32_t)op.u32A));
          break;
        case JOP_TEST_NZ_JMP: {
          LoadGpr(X9, op.srcA);
          if (op.u32B) a.cbnz(X9, PcLbl((int32_t)op.u32A));
          else a.cbz(X9, PcLbl((int32_t)op.u32A));
          break;
        }
        case JOP_MATH_SQRT_F64: {
          LoadF64(0, op.srcA);
          a.fsqrtD(0, 0);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_MATH_ABS_I64: {
          LoadGpr(X9, op.srcA);
          a.neg(X10, X9);
          a.cmp(X9, XZR);
          a.csel(X9, X10, X9, COND_LT);
          StoreGpr(op.dst, X9);
          break;
        }
        case JOP_MATH_ABS_F64: {
          LoadF64(0, op.srcA);
          a.fabsD(0, 0);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_MATH_FLOOR_F64_I64: {
          Label &fail = MakeDeopt(op.GuardExit());
          LoadF64(0, op.srcA);
          a.fcmpD(0, 0);
          a.bcond(COND_NE, fail); /* NaN */
          a.fcvtmsX(X9, 0);
          a.movImm64(X10, (uint64_t)INT64_MIN);
          a.cmp(X9, X10);
          a.bcond(COND_EQ, fail);
          a.movImm64(X10, (uint64_t)INT64_MAX);
          a.cmp(X9, X10);
          a.bcond(COND_EQ, fail);
          StoreGpr(op.dst, X9);
          break;
        }
        case JOP_MATH_MIN_I64:
        case JOP_MATH_MAX_I64: {
          LoadGpr(X9, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(X10, (uint64_t)op.immI64);
          else LoadGpr(X10, op.srcB);
          a.cmp(X10, X9);
          a.csel(X9, X10, X9, (op.op == JOP_MATH_MIN_I64) ? COND_LT : COND_GT);
          StoreGpr(op.dst, X9);
          break;
        }
        case JOP_MATH_MIN_F64:
        case JOP_MATH_MAX_F64: {
          LoadF64(0, op.srcA);
          if (op.srcB == kVRegImm) {
            uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
            a.movImm64(X9, bits); a.fmovXToD(1, X9);
          }
          else LoadF64(1, op.srcB);
          if (op.op == JOP_MATH_MIN_F64) a.fminnmD(0, 0, 1);
          else a.fmaxnmD(0, 0, 1);
          StoreF64(op.dst, 0);
          break;
        }
        case JOP_CMP_I64_JMP: {
          LoadGpr(X9, op.srcA);
          if (op.srcB == kVRegImm) a.movImm64(X10, (uint64_t)op.immI64);
          else LoadGpr(X10, op.srcB);
          a.cmp(X9, X10);
          Cond c = COND_EQ;
          switch (op.u32B) {
            case 0: c = COND_EQ; break;
            case 1: c = COND_NE; break;
            case 2: c = COND_LT; break;
            case 3: c = COND_GE; break;
            case 4: c = COND_LE; break;
            default: c = COND_GT; break;
          }
          a.bcond(c, PcLbl((int32_t)op.u32A));
          break;
        }
        case JOP_CMP_F64_JMP: {
          LoadF64(0, op.srcA);
          if (op.srcB == kVRegImm) {
            uint64_t bits = 0; memcpy(&bits, &op.immF64, 8);
            a.movImm64(X9, bits); a.fmovXToD(1, X9);
          }
          else {
            LoadF64(1, op.srcB);
          }
          a.fcmpD(0, 1);
          /* FCMP sets NZCV = 0011 on NaN:
           *   0 (==): EQ (Z==1, false on NaN)
           *   1 (~=): NE (Z==0, true on NaN)
           *   2 (<):  MI (N==1, false on NaN)
           *   3 (>=? no, !(a<b)): PL (N==0, true on NaN)
           *   4 (<=): LS (C==0 || Z==1, false on NaN)
           *   5 (!(a<=b)): HI (C==1 && Z==0, true on NaN) */
          Cond c = COND_EQ;
          switch (op.u32B) {
            case 0: c = COND_EQ; break;
            case 1: c = COND_NE; break;
            case 2: c = COND_MI; break;
            case 3: c = COND_PL; break;
            case 4: c = COND_LS; break;
            default: c = COND_HI; break;
          }
          a.bcond(c, PcLbl((int32_t)op.u32A));
          break;
        }
        default:
          break;
      }
    }

    /* ---- Loop Backedge ---- */
    a.bind(PcLbl(ir.loopEndPc));
    if (ir.loopKind == LOOP_INT_FOR) {
      a.add(X20, X20, X22);
      a.cmp(X20, X21);
      a.bcond(ir.stepSign > 0 ? COND_LE : COND_GE, lblLoopBody);
    }
    else if (ir.loopKind == LOOP_FLOAT_FOR) {
      a.faddD(0, 13, 15);
      if (ir.stepSign > 0) {
        a.fcmpD(0, 14);
        a.bcond(COND_HI, lblExitOk);
      }
      else {
        a.fcmpD(14, 0);
        a.bcond(COND_HI, lblExitOk);
      }
      a.fmovD(13, 0);
      a.b(lblLoopBody);
    }
    else if (ir.loopKind == LOOP_IPAIRS) {
      const uint32_t quietMask =
          ir.exitSpillMask | (ir.ipairsNvars == 2 ? (1u << (ir.forBaseReg + 4)) : 0u);
      Label &quietLbl = MakeDeopt({ quietMask, ir.loopEndPc, ResumeQuiet, true });
      a.movImm64(X9, (uint64_t)INT64_MAX);
      a.cmp(X20, X9);
      a.bcond(COND_HS, quietLbl);
      a.ldrX(X9, X21, kOffTblMetatable);
      a.cbnz(X9, quietLbl);

      a.ldrW(X10, X21, kOffTblSizearray);
      Label lblOutArr;
      a.cmp(X20, X10);
      a.bcond(COND_HS, lblOutArr);

      a.ldrX(X13, X21, kOffTblArray);
      a.addLsl(X13, X13, X20, 4); /* X13 = &h->array[idx] (1-based idx + 1) */
      a.ldrW(X9, X13, kOffTvTt);
      a.cbzW(X9, lblExitOk); /* LUA_TNIL == 0 */
      if (ir.ipairsNvars == 2) {
        a.movImm32(X10, ir.ipairsValTt);
        a.cmpW(X9, X10);
        a.bcond(COND_NE, quietLbl);
        UnboxVerifiedTv(X13, 0, ir.ipairsValTt, (uint8_t)(ir.forBaseReg + 4));
      }
      a.addImm(X20, X20, 1);
      a.b(lblLoopBody);

      a.bind(lblOutArr);
      a.ldrX(X9, X21, kOffTblLastfree);
      a.cbnz(X9, quietLbl);
    }
    else {
      /* LOOP_PAIRS backedge: inline linear scan of h->node[X20+1 .. sizenode-1]. */
      const uint32_t quietMask =
          ir.exitSpillMask | (ir.ipairsNvars == 2 ? (1u << (ir.forBaseReg + 4)) : 0u);
      Label &quietLbl = MakeDeopt({ quietMask, ir.loopEndPc, ResumeQuiet, true });
      a.ldrX(X9, X21, kOffTblMetatable);
      a.cbnz(X9, quietLbl);
      a.ldrX(X14, X19, kOffCtxPairsNode);
      a.ldrX(X9, X21, kOffTblNode);
      a.cmp(X9, X14);
      a.bcond(COND_NE, quietLbl);

      /* X11 = sizenode = 1u << h->lsizenode; X14 = h->node; X12 = scanIdx. */
      a.ldrB(X9, X21, kOffTblLsizenode);
      a.movImm32(X11, 1);
      a.lslv(X11, X11, X9);
      a.mov(X12, X20);

      Label lblPairsScan;
      a.bind(lblPairsScan);
      a.addImm(X12, X12, 1);
      a.cmp(X12, X11);
      a.bcond(COND_HS, lblExitOk);
      a.addLsl(X13, X14, X12, 5); /* X13 = &h->node[scanIdx] (sizeof(Node) == 32) */
      a.ldrW(X9, X13, kOffNodeVal + kOffTvTt);
      a.cbzW(X9, lblPairsScan);    /* LUA_TNIL == 0 */

      if (ir.ipairsNvars == 2) {
        a.movImm32(X10, ir.ipairsValTt);
        a.cmpW(X9, X10);
        a.bcond(COND_NE, quietLbl);
        a.mov(X20, X12); /* commit scanIdx before UnboxVerifiedTv */
        UnboxVerifiedTv(X13, kOffNodeVal, ir.ipairsValTt, (uint8_t)(ir.forBaseReg + 4));
      }
      else {
        a.mov(X20, X12);
      }
      a.b(lblLoopBody);
    }

    /* ---- Normal Loop Exit ---- */
    a.bind(lblExitOk);
    EmitSpill(ir.exitSpillMask, /*isNormalExit*/ true);
    a.movImm32(X0, 0);
    a.b(lblEpilogue);

    /* ---- Early Break Exit ---- */
    a.bind(PcLbl(ir.loopEndPc + 1));
    {
      const uint32_t brkMask =
          ir.exitSpillMask | (((ir.loopKind == LOOP_IPAIRS || ir.loopKind == LOOP_PAIRS) && ir.ipairsNvars == 2) ? (1u << (ir.forBaseReg + 4)) : 0u);
      EmitSpill(brkMask, /*isNormalExit*/ false);
    }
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

/*
** ZLuaVM Native JIT Target-Independent Intermediate Representation (IR).
** Shared by the x86-64 backend (zlua_jit_x64.cpp: Win64 + System V AMD64) and
** the ARM64 backend (zlua_jit_arm64.cpp: macOS Apple Silicon + Android/Linux AAPCS64).
*/
#ifndef zlua_jit_ir_h
#define zlua_jit_ir_h

#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "zlua_jit.h"

#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT

namespace zlua_jit {

/* Tiny STL-free POD vector (100% immune to Lua macro collisions under IL2CPP lump builds). */
template <typename T>
struct JitVec {
  T *data_ = NULL;
  size_t size_ = 0;
  size_t cap_ = 0;
  bool oom_ = false;
  JitVec () = default;
  ~JitVec () { if (data_ != NULL) free(data_); }
  JitVec (const JitVec &) = delete;
  JitVec &operator= (const JitVec &) = delete;
  bool reserve (size_t n) {
    if (oom_) return false;
    if (n <= cap_) return true;
    size_t nc = (cap_ && cap_ <= ((size_t)-1) / 2) ? (cap_ * 2) : 16;
    if (nc < n) nc = n;
    if (nc > ((size_t)-1) / sizeof(T)) { oom_ = true; return false; }
    T *p = (T *)realloc(data_, nc * sizeof(T));
    if (p == NULL) { oom_ = true; return false; }
    data_ = p;
    cap_ = nc;
    return true;
  }
  bool push_back (const T &v) {
    if (oom_) return false;
    if (size_ >= cap_ && !reserve(size_ + 1)) return false;
    data_[size_++] = v;
    return true;
  }
  size_t size () const { return size_; }
  T *data () { return data_; }
  const T *data () const { return data_; }
  T &back () { return data_[size_ - 1]; }
  void pop_back () { if (size_ > 0) --size_; }
  T &operator[] (size_t i) { return data_[i]; }
  const T &operator[] (size_t i) const { return data_[i]; }
  void clear () { size_ = 0; }
};

static constexpr int kMaxVRegs         = 31;
static constexpr int kMaxGuards        = 48;
static constexpr int kMaxOps           = 192;
static constexpr int kMaxLoopBytecodes = 256;

enum LoopKind : uint8_t {
  LOOP_INT_FOR   = 0, /* integer OP_FORLOOP */
  LOOP_FLOAT_FOR = 1, /* floating-point OP_FORLOOP */
  LOOP_IPAIRS    = 2, /* ipairs OP_TFORCALL + OP_TFORLOOP */
  LOOP_PAIRS     = 3, /* pairs OP_TFORCALL + OP_TFORLOOP (pure hash table) */
};

enum ValType : uint8_t {
  JV_NONE      = 0,
  JV_I64       = 1, /* unboxed lua_Integer (GPR) */
  JV_F64       = 2, /* unboxed double (XMM / D) */
  JV_ZVEC3     = 3, /* unboxed 3-float inline Vec3 (x,y,z,0) with known fullTt */
  JV_PTR       = 4, /* hoisted C# object / array / list pointer (unboxed void*) */
  JV_TVAL      = 5, /* address of a live TValue* (e.g. callback closure in base[reg]) */
  JV_CONST     = 6, /* compile-time known Table* / CClosure* (not stored in a runtime slot) */
  JV_BOOL      = 7, /* unboxed 0/1 boolean (GPR, spilled as LUA_TBOOLEAN) */
  JV_TABLE     = 8, /* unboxed non-null Lua Table* (GPR, spilled as ctb(LUA_TTABLE)) */
  JV_OPT_TABLE = 9, /* unboxed Lua Table* or NULL=nil (GPR, spilled as Table or LUA_TNIL) */
};

static inline bool IsGprValType (ValType vt) {
  return vt == JV_I64 || vt == JV_PTR || vt == JV_BOOL || vt == JV_TABLE || vt == JV_OPT_TABLE;
}

enum CmpKind : uint8_t {
  JCMP_EQ = 0,
  JCMP_NE = 1,
  JCMP_LT = 2,
  JCMP_GE = 3,
  JCMP_LE = 4,
  JCMP_GT = 5,
};

enum GuardKind : uint8_t {
  JG_REG_I64 = 1,          /* base[luaReg] is LUA_TNUMINT -> load into vreg */
  JG_REG_F64 = 2,          /* base[luaReg] is strictly LUA_TNUMFLT */
  JG_REG_ZVEC3 = 3,        /* base[luaReg].tt_ == fullTt -> load (x,y,z) into vreg */
  JG_UPVAL_OBJ = 4,        /* cl->upvals[uvIdx]->v is udata(mt == ptrA) && obj != NULL -> load obj into vreg */
  JG_REG_OBJ = 5,          /* base[luaReg] is udata(mt == ptrA) && obj != NULL -> load obj into vreg */
  JG_UPVAL_ZVEC3 = 6,      /* cl->upvals[uvIdx]->v->tt_ == fullTt -> load (x,y,z) into vreg */
  JG_UPVAL_TABLE_PTR = 7,  /* cl->upvals[uvIdx]->v is Table* == ptrA */
  JG_UPVAL_TABLE_CHAIN = 8,/* cl->upvals[uvIdx]->v is Table* == ptrA && shape_ver == u32A && *slot == ptrB (Table*) */
  JG_TABLE_SLOT_TABLE = 9, /* Table* ptrA has shape_ver == u32A && *slot == ptrB (Table*) */
  JG_REG_FUNC = 10,        /* base[luaReg] is LUA_TFUNCTION (LClosure or CClosure) */
  JG_TABLE_SHAPE = 11,     /* Table* ptrA has zlua_shape_ver == u32A */
  JG_REG_BOOL = 12,        /* base[luaReg] is LUA_TBOOLEAN -> load 0/1 into vreg */
  JG_REG_TABLE = 13,       /* base[luaReg] is ctb(LUA_TTABLE) -> load Table* into vreg (if ptrA!=NULL also check ==ptrA) */
  JG_REG_OPT_TABLE = 14,   /* base[luaReg] is ctb(LUA_TTABLE) or LUA_TNIL -> load Table* or 0 into vreg */
  JG_UPVAL_TABLE = 15,     /* cl->upvals[uvIdx]->v is ctb(LUA_TTABLE) -> load Table* into vreg */
  JG_UPVAL_I64 = 16,       /* cl->upvals[uvIdx]->v is LUA_TNUMINT -> load into vreg */
  JG_UPVAL_F64 = 17,       /* cl->upvals[uvIdx]->v is LUA_TNUMFLT -> load into vreg */
  JG_UPVAL_BOOL = 18,      /* cl->upvals[uvIdx]->v is LUA_TBOOLEAN -> load into vreg */
  JG_REG_LCF = 19,         /* base[luaReg] is LUA_TLCF && fvalue == ptrA */
};

struct EntryGuard {
  GuardKind kind;
  uint8_t   vreg;          /* destination virtual slot (0..kMaxVRegs-1), or 0xFF if none */
  uint8_t   luaRegOrUv;    /* Lua register index or upvalue index */
  uint32_t  u32A;          /* fullTt or expected shape_ver */
  const void *ptrA;        /* expected Table* metatable or Table* */
  const void *ptrB;        /* slot TValue* (for TABLE_CHAIN / TABLE_SLOT_TABLE) or expected Il2CppClass* (for OBJ) */
  const void *ptrC;        /* expected Table* value at slot */
};

enum IROpKind : uint8_t {
  JOP_NOP = 0,
  JOP_LOAD_IMM_I64,        /* dst = immI64 */
  JOP_LOAD_IMM_F64,        /* dst = immF64 */
  JOP_MOVE_I64,            /* dst = srcA */
  JOP_MOVE_F64,            /* dst = srcA */
  JOP_MOVE_ZVEC3,          /* dst = srcA */
  JOP_I64_TO_F64,          /* dst = (double)srcA */
  /* Integer add/sub/mul/neg retain the low 64 bits, as in intop. */
  JOP_NEG_I64,
  JOP_NEG_F64,             /* toggle sign bit, including for zero */
  JOP_ADD_I64,             /* dst = srcA + srcB (or immI64 if srcB == 0xFF) */
  JOP_SUB_I64,             /* dst = srcA - srcB */
  JOP_MUL_I64,             /* dst = srcA * srcB */
  JOP_IDIV_I64,            /* dst = floor(srcA / srcB), Lua 5.3 integer floor division */
  JOP_MOD_I64,             /* dst = srcA - floor(srcA / srcB) * srcB, Lua 5.3 floor modulo */
  JOP_ADD_F64,             /* dst = srcA + srcB */
  JOP_SUB_F64,             /* dst = srcA - srcB */
  JOP_MUL_F64,             /* dst = srcA * srcB */
  JOP_ADD_ZVEC3,           /* dst = srcA + srcB (float3 SIMD) */
  JOP_SUB_ZVEC3,           /* dst = srcA - srcB (float3 SIMD) */
  JOP_NEG_ZVEC3,           /* dst = -srcA (float3 SIMD) */
  JOP_MAKE_ZVEC3_IMM,      /* dst = (immF[0], immF[1], immF[2]) */
  JOP_MAKE_ZVEC3_REGS,     /* dst = ((float)srcA, (float)srcB, (float)srcC) (scalar f64/i64 regs) */
  JOP_ZVEC3_GET_COMP,      /* dst(f64) = (double)srcA[u32A] (0=x,1=y,2=z) */

  /* Direct C# memory accesses (NEVER hoisted out of loop - real load/store every iteration!). */
  JOP_OBJ_GET_I32,         /* dst(i64) = *(int32*)(srcA + u32A) */
  JOP_OBJ_GET_I64,         /* dst(i64) = *(int64*)(srcA + u32A) */
  JOP_OBJ_GET_F32,         /* dst(f64) = (double)*(float*)(srcA + u32A) */
  JOP_OBJ_GET_F64,         /* dst(f64) = *(double*)(srcA + u32A) */
  JOP_OBJ_GET_ZVEC3,       /* dst(v3)  = *(float3*)(srcA + u32A) */

  JOP_OBJ_SET_I32,         /* guard int32(srcB); *(int32*)(srcA + u32A) = (int32)srcB */
  JOP_OBJ_SET_I64,         /* *(int64*)(srcA + u32A) = srcB */
  JOP_OBJ_SET_F32,         /* *(float*)(srcA + u32A) = (float)srcB */
  JOP_OBJ_SET_F64,         /* *(double*)(srcA + u32A) = srcB */

  JOP_STATIC_GET_I32,      /* dst(i64) = *(int32*)ptrA */
  JOP_STATIC_GET_I64,      /* dst(i64) = *(int64*)ptrA */
  JOP_STATIC_GET_F32,      /* dst(f64) = (double)*(float*)ptrA */
  JOP_STATIC_GET_F64,      /* dst(f64) = *(double*)ptrA */

  /* srcA is the array/list, srcB the index. Lists carry the offsets of
  ** _items, _size and (for writes) _version in u32A, u32B and u32C. */
  JOP_INDEX_GET,           /* bounds-check before loading dst */
  JOP_INDEX_SET,           /* check bounds and srcC before writing and bumping _version */

  /* Direct C# calls via exception-safe C++ trampolines. */
  JOP_CALL_INST_I4_I4_R4,  /* dst(i64) = tramp(ptrA=fn, ptrB=mi, self=srcA, a0=srcB/imm, a1=srcC/imm) */
  JOP_CALL_INST_OBJ_R4,    /* dst(i64) = tramp(ptrA=fn, ptrB=mi, self=srcA, arg0=srcB) */
  JOP_CALL_INST_I4_R4,     /* dst(i64) = tramp(ptrA=fn, ptrB=mi, self=srcA, a0=srcB/imm) */
  JOP_CALL_STATIC_I4_I4_R4,/* dst(i64) = tramp(ptrA=fn, ptrB=mi, a0=srcA/imm, a1=srcB/imm) */
  JOP_CALL_INST_V3_RV3,    /* dst(v3)  = tramp(ptrA=fn, ptrB=mi, self=srcA, argV3=srcB) */
  JOP_CALL_INST_STR_R4,    /* dst(i64) = tramp(ptrA=fn, ptrB=mi, self=srcA, keyTs=ptrC) */
  JOP_CALL_EVENT,          /* tramp(L, ptrA=fn, ptrB=mi, self=srcA, cbTv=&base[u32A], eventContext=ptrC) */

  /* Phase 3A: Float division & 64-bit integer bitwise operations. */
  JOP_DIV_F64,             /* dst(f64) = srcA / srcB (or immF64) */
  JOP_BAND_I64,            /* dst(i64) = srcA & srcB (or immI64) */
  JOP_BOR_I64,             /* dst(i64) = srcA | srcB (or immI64) */
  JOP_BXOR_I64,            /* dst(i64) = srcA ^ srcB (or immI64) */
  JOP_BNOT_I64,            /* dst(i64) = ~srcA */
  JOP_SHL_I64,             /* dst(i64) = luaV_shiftl(srcA, srcB/immI64) */
  JOP_SHR_I64,             /* dst(i64) = luaV_shiftl(srcA, -srcB/-immI64) */

  /* Phase 3A/3B: Bool & Table scalar ops. */
  JOP_LOAD_IMM_BOOL,       /* dst(bool) = immI64 ? 1 : 0 */
  JOP_MOVE_BOOL,           /* dst(bool) = srcA */
  JOP_MOVE_TABLE,          /* dst(tbl/opt_tbl) = srcA */
  JOP_NOT_VAL,             /* dst(bool) = (srcA == 0) ? 1 : 0 (for JV_BOOL or JV_OPT_TABLE) */

  /* Phase 3A/3B: Pure Lua dense array a[i] R/W (1-based idx, bounds+type guarded).
  ** u32A = expected TValue::tt_; u32B = flags (bit0: allowNil -> JV_OPT_TABLE, bit1: nilSlotNeedsNoMt). */
  JOP_LUA_ARR_GET,         /* dst = tbl(srcA)->array[idx(srcB/imm) - 1] */
  JOP_LUA_ARR_SET,         /* tbl(srcA)->array[idx(srcB/imm) - 1] = val(srcC/imm) (scalar only) */

  /* Phase 3A/3B: Pure Lua table short-string field t.k R/W. */
  /* Singleton fast slot: ptrA = TValue* slot, u32A = expectedTt, ptrB = Table* (if u32B != 0 recheck shape u32C). */
  JOP_LUA_SLOT_GET,        /* dst = *(TValue*)ptrA */
  /* Multi-instance homogeneous slot hint: srcA = Table* or OptTable*, ptrA = expectedKeyTs (p->k rooted),
  ** u32A = nodeIdx * sizeof(Node), u32B = minLsizenode, u32C = expectedTt, indexIsList = allowNil/optTable. */
  JOP_LUA_HINT_GET,        /* dst = tbl(srcA)->node[nodeIdx].i_val */
  JOP_LUA_HINT_SET,        /* tbl(srcA)->node[nodeIdx].i_val = srcB/imm (scalar only, non-frozen/unwatched) */

  /* Phase 3B: Structured forward control flow within [loopStartPc .. loopEndPc+1]. */
  JOP_PC_LABEL,            /* binds branch label for luaPc (0 machine bytes) */
  JOP_JMP,                 /* unconditional jump to targetPc (u32A) */
  JOP_CMP_I64_JMP,         /* compare srcA vs srcB/immI64 (CmpKind in u32B) -> jump to u32A */
  JOP_CMP_F64_JMP,         /* IEEE-754 NaN-exact compare srcA vs srcB/immF64 (CmpKind in u32B) -> jump to u32A */
  JOP_TEST_NZ_JMP,         /* test GPR srcA (bool/opt_table): jump to u32A if (u32B ? !=0 : ==0) */

  /* Phase 3C: Builtin math hardware intrinsics (0 CallInfo, pure leaf). */
  JOP_MATH_SQRT_F64,       /* dst(f64) = sqrt(srcA) */
  JOP_MATH_ABS_I64,        /* dst(i64) = abs(srcA) */
  JOP_MATH_ABS_F64,        /* dst(f64) = fabs(srcA) */
  JOP_MATH_FLOOR_F64_I64,  /* dst(i64) = (int64)floor(srcA), deopt if out of int53/NaN */
  JOP_MATH_MIN_I64,        /* dst(i64) = min(srcA, srcB/immI64) */
  JOP_MATH_MAX_I64,        /* dst(i64) = max(srcA, srcB/immI64) */
  JOP_MATH_MIN_F64,        /* dst(f64) = min(srcA, srcB/immF64) */
  JOP_MATH_MAX_F64,        /* dst(f64) = max(srcA, srcB/immF64) */
};

enum ExitStatus { ResumeLua = 1, RaiseException = 2, ResumeAfterCall = 3, ResumeQuiet = 4 };

struct ResumePoint {
  uint32_t spillMask;
  int32_t pc;
  ExitStatus status;
  bool spillLoop;
};

struct CallPlan {
  const Instruction *savedpc;
  uint32_t visibleMask;
  ResumePoint before, exception, after;
};

template<typename Label>
struct CallLabels {
  Label &before, &exception, &after;
};

struct DivisionPlan {
  enum Kind { Dynamic, Zero, Negate, PowerOfTwo, General } kind;
  bool modulo;
  uint8_t shift;
  uint64_t mask;

  bool CanFail () const { return kind == Dynamic || kind == Zero; }
};

struct IROp {
  IROpKind op;
  uint8_t  dst;            /* virtual reg (0..kMaxVRegs-1), or 0xFF if void */
  uint8_t  srcA;           /* virtual reg, or 0xFE = loop idx (R12), or 0xFF = imm */
  uint8_t  srcB;           /* virtual reg, or 0xFE = loop idx (R12), or 0xFF = imm */
  uint8_t  srcC;           /* virtual reg, or 0xFE = loop idx (R12), or 0xFF = imm */
  bool     indexIsList;
  bool     indexIsVec3;
  uint8_t  callBase;       /* OP_CALL A, also for discarded results */
  uint32_t luaPc;          /* exact bytecode PC for Deopt / stack trace (supports >65535-inst functions) */
  uint32_t deoptRestartPc; /* PC to restart at if pre-call guard fails (e.g. OP_SELF start) */
  uint32_t liveMask;       /* bitmask of Lua regs [0..maxLuaReg-1] valid in vregs BEFORE this op */
  uint32_t u32A;           /* fieldOffset / itemsOff / compIdx / cbLuaReg */
  uint32_t u32B;           /* sizeOff / fullTt */
  uint32_t u32C;           /* versionOff */
  int64_t  immI64;         /* integer immediate (for idx or arg0/arg1) */
  int64_t  immI64B;        /* second integer immediate (for 2-imm calls) */
  double   immF64;         /* float64 immediate */
  float    immF3[3];       /* float3 immediate (for JOP_MAKE_ZVEC3_IMM) */
  const void *ptrA;        /* fnPtr / staticAddr */
  const void *ptrB;        /* MethodInfo* */
  const void *ptrC;        /* TString* / eventContext */

  DivisionPlan PlanDivision () const;

  ResumePoint GuardExit () const {
    return { liveMask, (int32_t)luaPc, ResumeLua, true };
  }
};

static constexpr uint8_t kVRegLoopIdx = 0xFE;
static constexpr uint8_t kVRegImm     = 0xFF;

static_assert(kMaxVRegs < 32, "Lua register masks must fit in uint32_t");
static_assert(sizeof(((lua_State *)0)->hookmask) == 4, "JIT reads hookmask as a word");

struct LoopIR {
  const Instruction *code; /* owned by the compiled Proto */
  LoopKind loopKind;
  uint8_t  ipairsNvars;    /* 1 or 2 for LOOP_IPAIRS */
  int32_t  ipairsValTt;    /* expected TValue::tt_ of loop value v for LOOP_IPAIRS (nvars==2) */
  const void *ipairsAuxPtr;/* zlua_ipairsaux_fn() for LOOP_IPAIRS entry guard */
  int loopStartPc;
  int loopEndPc;           /* forLoopPc (FORLOOP) or tforLoopPc-1 (IPAIRS) */
  int forLoopPc;           /* actual OP_FORLOOP / OP_TFORLOOP PC */
  int forBaseReg;          /* Lua register R(forBase) */
  int loopTempBase;        /* first temp reg: forBaseReg+4 (FORLOOP) or forBaseReg+3+nvars (IPAIRS) */
  int stepSign;            /* +1 if step > 0, -1 if step < 0 */
  int maxLuaReg;           /* cl->p->maxstacksize (clamped <= kMaxVRegs) */
  int numVRegs;
  uint32_t compiledEpoch;
  bool hasExternalCalls;   /* true if loop invokes any C# trampoline */
  bool hasBranch;          /* true if loop contains any forward branch / break */

  ValType  vregType[kMaxVRegs];
  int32_t  vregFullTt[kMaxVRegs]; /* for JV_ZVEC3 */
  bool     vregModified[kMaxVRegs]; /* must be spilled to base[reg] on exit/deopt */
  bool     vregIsLuaReg[kMaxVRegs]; /* true for 0..maxLuaReg-1 */
  uint32_t exitSpillMask;           /* bitmask of Lua regs to spill on normal loop exit */

  int numGuards;
  EntryGuard guards[kMaxGuards];

  int numOps;
  IROp ops[kMaxOps];

  /* LOADK and copies folded into the IR may reuse an old vreg's Lua
  ** stack slot. Recreate their values only on the affected guard exits.
  ** The constant pool is owned by the Proto and read at compile time. */
  struct LiteralSpill {
    uint32_t pc;
    int reg;
    const TValue *value;
  };
  int numLiterals;
  LiteralSpill literals[kMaxOps];

  template<typename Store>
  void SpillLiterals (const ResumePoint &exit, Store store) const {
    if (!exit.spillLoop) return;  /* Call exits already published the caller. */
    for (int i = 0; i < numLiterals; ++i) {
      const LiteralSpill &s = literals[i];
      if (s.pc != (uint32_t)exit.pc) continue;
      uint64_t bits;
      memcpy(&bits, &s.value->value_, sizeof(bits));
      store(s.reg, bits, rttype(s.value));
    }
  }

  /* Publish the caller before crossing into managed code. Only a refusal
  ** before invocation can replay setup. After re-entry Lua owns those slots,
  ** including both loop indices, and only the new result is still pending. */
  CallPlan PlanCall (const IROp &op) const {
    const int32_t next = (int32_t)op.luaPc + 1;
    const uint32_t visible = op.liveMask & ((1u << op.callBase) - 1u);
    const uint32_t result = op.dst < maxLuaReg ? (1u << op.dst) : 0u;
    return { code + next, visible,
             { 0, (int32_t)op.deoptRestartPc, ResumeLua, false },
             { 0, next, RaiseException, false },
             { result, next, ResumeAfterCall, false } };
  }
};

/* Direct C#->Lua pure function IR (for Proto::zlua_jit_native_c). */
enum DirectCOpKind : uint8_t {
  DC_MOV = 1,
  DC_LOAD_IMM_I64,
  DC_LOAD_IMM_F64,
  DC_ADD_I64,
  DC_SUB_I64,
  DC_MUL_I64,
  DC_NEG_I64,
  DC_ADD_F64,
  DC_SUB_F64,
  DC_MUL_F64,
  DC_NEG_F64,
  DC_ADD_V3,
  DC_SUB_V3,
  DC_NEG_V3,
  DC_RET,
};

struct DirectCOp {
  DirectCOpKind op;
  uint8_t dst;
  uint8_t a;
  uint8_t b;
  int64_t immI64;
  double  immF64;
};

struct DirectCIR {
  uint8_t sig;      /* ZLUA_JIT_CSIG_* */
  uint8_t numRegs;
  uint8_t retReg;
  uint8_t numOps;
  DirectCOp ops[32];
};

/* Executable W^X code buffer allocator (owned by global_State). */
struct CodePool;
#if defined(ZLUA_JIT_TEST_HOST)
enum TestFailure { TestNone, TestReserve, TestPublish };
struct PoolStats {
  size_t entries, pending, used, holes;
  bool disabled;
};
PoolStats TestPool (lua_State *L);
void TestFailNext (lua_State *L, TestFailure failure);
#endif
void *CommitCode (CodePool *pool, const uint8_t *code, size_t size);

/* Target backends (implemented in zlua_jit_x64.cpp / zlua_jit_arm64.cpp). */
#if ZLUA_JIT_ARCH_X64
ZLuaJitLoopEntry EmitLoopX64 (CodePool *pool, const LoopIR &ir);
void *EmitDirectCX64 (CodePool *pool, const DirectCIR &ir);
#endif

#if ZLUA_JIT_ARCH_ARM64
ZLuaJitLoopEntry EmitLoopARM64 (CodePool *pool, const LoopIR &ir);
void *EmitDirectCARM64 (CodePool *pool, const DirectCIR &ir);
#endif

} /* namespace zlua_jit */

#endif /* ZLUA_VM && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT */

#endif /* zlua_jit_ir_h */

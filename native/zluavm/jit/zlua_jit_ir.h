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

static constexpr int kMaxVRegs   = 24;
static constexpr int kMaxGuards  = 24;
static constexpr int kMaxOps     = 64;

enum ValType : uint8_t {
  JV_NONE   = 0,
  JV_I64    = 1, /* unboxed lua_Integer */
  JV_F64    = 2, /* unboxed double */
  JV_ZVEC3  = 3, /* unboxed 3-float inline Vec3 (x,y,z,0) with known fullTt */
  JV_PTR    = 4, /* hoisted C# object / array / list pointer (unboxed void*) */
  JV_TVAL   = 5, /* address of a live TValue* (e.g. callback closure in base[reg]) */
  JV_CONST  = 6, /* compile-time known Table* / CClosure* (not stored in a runtime slot) */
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
};

enum ExitStatus { ResumeLua = 1, RaiseException = 2, ResumeAfterCall = 3 };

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
  int loopStartPc;
  int forLoopPc;
  int forBaseReg;          /* Lua register R(forBase); R(forBase+3) is external i */
  int stepSign;            /* +1 if step > 0, -1 if step < 0 */
  int maxLuaReg;           /* cl->p->maxstacksize (clamped <= kMaxVRegs) */
  int numVRegs;
  uint32_t compiledEpoch;
  bool hasExternalCalls;   /* true if loop invokes any C# trampoline */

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

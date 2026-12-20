void xzlua_record_entry();
/*
** ZLuaVM Embedded Native JIT Core:
**   - Strict W^X executable code slab allocator:
**       * Windows: VirtualAlloc/VirtualProtect + FlushInstructionCache
**       * macOS Apple Silicon (ARM64): MAP_JIT + pthread_jit_write_protect_np + sys_icache_invalidate
**       * macOS Intel (x86-64): MAP_JIT + mprotect(RW/RX) + sys_icache_invalidate
**       * Android / Linux: mmap + mprotect(RW/RX) + __builtin___clear_cache
**   - Bytecode + ZLuaICSlot analyzer -> LoopIR & DirectCIR
**   - Runtime compilation trigger, dispatch, Deopt resume, and lifecycle teardown
*/
#define LUA_CORE

#include "../lprefix.h"
#include "zlua_jit.h"
#include "zlua_jit_ir.h"

#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT

#include <limits.h>
#include <new>
#include <stdlib.h>
#include <string.h>

#include "../ldo.h"
#include "../lfunc.h"
#include "../lobject.h"
#include "../lopcodes.h"
#include "../lstate.h"
#include "../lstring.h"
#include "../ltable.h"
#include "../lvm.h"
#include "../zlua_fastmt.h"
#include "../zlua_ic.h"

#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#define ZLUA_JIT_MACOS_ARM64_WX 0
#else
#include <sys/mman.h>
#include <unistd.h>
#if defined(__APPLE__)
#include <TargetConditionals.h>
#include <libkern/OSCacheControl.h>
#if !TARGET_OS_IPHONE && (defined(__aarch64__) || defined(__arm64__))
#include <pthread.h>
#define ZLUA_JIT_MACOS_ARM64_WX 1
#else
#define ZLUA_JIT_MACOS_ARM64_WX 0
#endif
#else
#define ZLUA_JIT_MACOS_ARM64_WX 0
#endif
#endif

extern "C" {
typedef struct ZLuaBaseFns {
  lua_CFunction fn_type;
  lua_CFunction fn_rawget;
  lua_CFunction fn_pairs;
  lua_CFunction fn_ipairs;
  lua_CFunction fn_getmetatable;
  lua_CFunction fn_next;
  lua_CFunction fn_ipairsaux;
} ZLuaBaseFns;
const ZLuaBaseFns *zlua_base_fns (void);

typedef struct ZLuaMathFns {
  lua_CFunction fn_floor;
  lua_CFunction fn_ceil;
  lua_CFunction fn_abs;
  lua_CFunction fn_sqrt;
  lua_CFunction fn_min;
  lua_CFunction fn_max;
} ZLuaMathFns;
const ZLuaMathFns *zlua_math_fns (void);
}

namespace zlua_jit {

/* =========================================================================
** 1. W^X Executable Code Slab Allocator
**    Never maps RWX except macOS Apple Silicon's hardware per-thread W^X
**    MAP_JIT single-region reservation (toggled via pthread_jit_write_protect_np).
** ========================================================================= */

static constexpr size_t kMaxCodePoolBytes = 4u * 1024u * 1024u;

struct CompiledLoopMeta {
  int forLoopPc;
  uint32_t compiledEpoch;
  uint32_t consecDeopts;
  bool hasExternalCalls;
  LoopKind loopKind;
  uint8_t forBaseReg;
  ZLuaJitLoopEntry entry;
  CompiledLoopMeta *next;
};

struct CodeSlab {
  uint8_t *mem;
  size_t cap, used, live;
  bool executable;
};

struct CodeBlock {
  size_t slab, offset, size;
};

struct CodeAllocRec {
  void *entry;
  CodeBlock block;
  bool retired;
  CompiledLoopMeta *retiredLoop;
};

struct CodeArena {
  JitVec<CodeSlab> slabs;
  JitVec<CodeBlock> holes;
  size_t totalCap = 0;
  size_t live = 0;
};

#if ZLUA_JIT_MACOS_ARM64_WX
/* Apple Silicon uses one process-wide MAP_JIT region. Allocation records
** still belong to the Lua state that published the code. */
static CodeArena g_macosArena;
static pthread_mutex_t g_macosJitMutex = PTHREAD_MUTEX_INITIALIZER;
struct ArenaLock {
  ArenaLock () { pthread_mutex_lock(&g_macosJitMutex); }
  ~ArenaLock () { pthread_mutex_unlock(&g_macosJitMutex); }
  ArenaLock (const ArenaLock &) = delete;
  ArenaLock &operator= (const ArenaLock &) = delete;
};
#else
struct ArenaLock {};
#endif

struct CodePool {
  global_State *owner;
#if ZLUA_JIT_MACOS_ARM64_WX
  CodeArena &arena = g_macosArena;
#else
  CodeArena arena;
#endif
  JitVec<CodeAllocRec> allocs;
  size_t pending = 0;
  uint64_t compiledLoops = 0;
  uint64_t failedLoops = 0;
  uint64_t activeLoops = 0;
  uint64_t entries = 0;
  uint64_t deopts = 0;
  uint64_t retires = 0;
  uint64_t directCCompiled = 0;
  uint64_t directCFailed = 0;
  uint32_t bailoutByOp[64] = {};
#if defined(ZLUA_JIT_TEST_HOST)
  TestFailure failNext = TestNone;
#endif

  explicit CodePool (global_State *g) : owner(g) {}
  bool CanPublish () const { return !owner->zlua_jit_disabled && owner->zlua_in_jit_loop == 0; }
};

static CodePool *StatePool (global_State *g) {
  return (CodePool *)g->zlua_jit_pool;
}

#if defined(ZLUA_JIT_TEST_HOST)
PoolStats TestPool (lua_State *L) {
  CodePool *pool = StatePool(G(L));
  if (!pool) return {};
  ArenaLock lock;
  (void)lock;
  size_t used = 0;
  for (size_t i = 0; i < pool->arena.slabs.size(); ++i) used += pool->arena.slabs[i].used;
  return {pool->allocs.size(), pool->pending, used, pool->arena.holes.size(), pool->owner->zlua_jit_disabled != 0};
}

void TestFailNext (lua_State *L, TestFailure failure) {
  StatePool(G(L))->failNext = failure;
}
#endif

static CodePool *EnsureCodePool (global_State *g) {
  if (!g->zlua_jit_pool)
    g->zlua_jit_pool = new (std::nothrow) CodePool(g);
  return StatePool(g);
}

/* JitVec normally remembers a failed emission. Pool reservations happen
** before any writes and are retryable without losing existing records. */
template<typename T>
static bool ReservePoolEntries (JitVec<T> &entries, size_t count) {
  if (entries.reserve(count)) return true;
  entries.oom_ = false;
  return false;
}

static size_t GetPageSize () {
#if defined(_WIN32)
  SYSTEM_INFO si;
  GetSystemInfo(&si);
  return si.dwPageSize ? (size_t)si.dwPageSize : 4096u;
#else
  long ps = sysconf(_SC_PAGESIZE);
  return ps > 0 ? (size_t)ps : 4096u;
#endif
}

static bool AddSlab (CodeArena &arena, size_t size) {
  const size_t page = GetPageSize();
#if ZLUA_JIT_MACOS_ARM64_WX
  if (arena.slabs.size() != 0) return false;
  size = kMaxCodePoolBytes;
#else
  if (size < 65536u) size = 65536u;
#endif
  if (size > (size_t)-1 - page) return false;
  const size_t cap = (size + page - 1) & ~(page - 1);
  if (cap > kMaxCodePoolBytes - arena.totalCap ||
      !ReservePoolEntries(arena.slabs, arena.slabs.size() + 1)) return false;
#if defined(_WIN32)
  void *mem = VirtualAlloc(NULL, cap, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
  if (!mem) return false;
#elif ZLUA_JIT_MACOS_ARM64_WX
  void *mem = mmap(NULL, cap, PROT_READ | PROT_WRITE | PROT_EXEC,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_JIT, -1, 0);
  if (mem == MAP_FAILED) return false;
#else
  int flags = MAP_PRIVATE | MAP_ANONYMOUS;
#if defined(__APPLE__) && defined(MAP_JIT)
  flags |= MAP_JIT;
#endif
  void *mem = mmap(NULL, cap, PROT_READ | PROT_WRITE, flags, -1, 0);
#if defined(__APPLE__) && defined(MAP_JIT)
  if (mem == MAP_FAILED)
    mem = mmap(NULL, cap, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
#endif
  if (mem == MAP_FAILED) return false;
#endif
  arena.slabs.push_back({ (uint8_t *)mem, cap, 0, 0, false });
  arena.totalCap += cap;
  return true;
}

/* A failed RX transition can affect older entries in the same slab.
** Stop dispatching through this pool before control returns to Lua. */
static bool WriteCode (CodePool *pool, CodeSlab &slab, uint8_t *dst,
                       const uint8_t *code, size_t size) {
#if ZLUA_JIT_MACOS_ARM64_WX
  pthread_jit_write_protect_np(0);
  memcpy(dst, code, size);
  pthread_jit_write_protect_np(1);
  sys_icache_invalidate(dst, size);
#else
#if defined(_WIN32)
  DWORD oldProt = 0;
  if (slab.executable && !VirtualProtect(slab.mem, slab.cap, PAGE_READWRITE, &oldProt))
    return false;
#else
  if (slab.executable && mprotect(slab.mem, slab.cap, PROT_READ | PROT_WRITE) != 0)
    return false;
#endif
  slab.executable = false;
  memcpy(dst, code, size);
#if defined(_WIN32)
  bool ok = VirtualProtect(slab.mem, slab.cap, PAGE_EXECUTE_READ, &oldProt) != 0 &&
            FlushInstructionCache(GetCurrentProcess(), dst, size) != 0;
#else
  bool ok = mprotect(slab.mem, slab.cap, PROT_READ | PROT_EXEC) == 0;
#if defined(__APPLE__)
  if (ok) sys_icache_invalidate(dst, size);
#elif defined(__GNUC__) || defined(__clang__)
  if (ok) __builtin___clear_cache((char *)dst, (char *)dst + size);
#endif
#endif
#if defined(ZLUA_JIT_TEST_HOST)
  if (pool->failNext == TestPublish) { pool->failNext = TestNone; ok = false; }
#endif
  if (!ok) {
    pool->owner->zlua_jit_disabled = true;
    return false;
  }
#endif
  slab.executable = true;
  return true;
}

void *CommitCode (CodePool *pool, const uint8_t *code, size_t size) {
  if (!pool || !pool->CanPublish() || !code || !size || size > kMaxCodePoolBytes)
    return NULL;
  ArenaLock lock;
  (void)lock;
  CodeArena &arena = pool->arena;
  const size_t aligned = (size + 15u) & ~(size_t)15u;
#if defined(ZLUA_JIT_TEST_HOST)
  if (pool->failNext == TestReserve) { pool->failNext = TestNone; return NULL; }
#endif
  /* Each live allocation can create at most one hole. Reserve both records
  ** before touching code so neither GC nor a nested exit needs to allocate. */
  if (!ReservePoolEntries(pool->allocs, pool->allocs.size() + 1) ||
      !ReservePoolEntries(arena.holes, arena.holes.size() + arena.live + 1))
    return NULL;
  size_t best = arena.holes.size();
  for (size_t i = 0; i < arena.holes.size(); ++i) {
    const CodeBlock &hole = arena.holes[i];
    if (hole.size >= aligned && (best == arena.holes.size() || hole.size < arena.holes[best].size))
      best = i;
  }
  CodeBlock block{};
  if (best < arena.holes.size()) {
    block = arena.holes[best];
    if (block.size - aligned >= 64u) block.size = aligned;
  }
  else {
    size_t i = 0;
    while (i < arena.slabs.size() && arena.slabs[i].cap - arena.slabs[i].used < aligned) ++i;
    if (i == arena.slabs.size() && !AddSlab(arena, aligned)) return NULL;
    block = { i, arena.slabs[i].used, aligned };
  }
  CodeSlab &slab = arena.slabs[block.slab];
  uint8_t *entry = slab.mem + block.offset;
  if (!WriteCode(pool, slab, entry, code, size)) return NULL;
  if (best == arena.holes.size()) slab.used += block.size;
  else {
    CodeBlock &hole = arena.holes[best];
    hole.offset += block.size;
    hole.size -= block.size;
    if (hole.size == 0) {
      hole = arena.holes.back();
      arena.holes.pop_back();
    }
  }
  ++slab.live;
  ++arena.live;
  pool->allocs.push_back({ entry, block, false, NULL });
  return entry;
}

/* Return adjacent space as one block, including the free tail. All changes
** to the shared arena take place under the same lock as publication. */
static void ReturnBlock (CodeArena &arena, CodeBlock block) {
  CodeSlab &slab = arena.slabs[block.slab];
  lua_assert(arena.live > 0 && slab.live > 0);
  --arena.live;
  --slab.live;
  for (size_t i = 0; i < arena.holes.size();) {
    const CodeBlock hole = arena.holes[i];
    if (hole.slab == block.slab &&
        (hole.offset + hole.size == block.offset || block.offset + block.size == hole.offset)) {
      if (hole.offset < block.offset) block.offset = hole.offset;
      block.size += hole.size;
      arena.holes[i] = arena.holes.back();
      arena.holes.pop_back();
    }
    else ++i;
  }
  if (block.offset + block.size == slab.used) slab.used = block.offset;
  else arena.holes.push_back(block);
  lua_assert(slab.live != 0 || slab.used == 0);
}

static void ReclaimAt (CodePool *pool, size_t i) {
  CodeAllocRec rec = pool->allocs[i];
  pool->allocs[i] = pool->allocs.back();
  pool->allocs.pop_back();
  if (rec.retired) --pool->pending;
  ReturnBlock(pool->arena, rec.block);
  delete rec.retiredLoop;
}

static void ReleaseCode (CodePool *pool, void *entry, CompiledLoopMeta *loop = NULL) {
  if (pool && entry) {
    for (size_t i = pool->allocs.size(); i > 0; --i) {
      CodeAllocRec &rec = pool->allocs[i - 1];
      if (rec.entry != entry) continue;
      lua_assert(!rec.retired);
      rec.retiredLoop = loop;
      if (pool->owner->zlua_in_jit_loop) {
        rec.retired = true;
        ++pool->pending;
      }
      else {
        ArenaLock lock;
        (void)lock;
        ReclaimAt(pool, i - 1);
      }
      return;
    }
    lua_assert(0);  /* Only a published entry owned by this pool may be released. */
  }
  delete loop;
}

static void DrainRetired (CodePool *pool) {
  if (!pool || !pool->pending || pool->owner->zlua_in_jit_loop) return;
  ArenaLock lock;
  (void)lock;
  for (size_t i = pool->allocs.size(); i > 0 && pool->pending; --i)
    if (pool->allocs[i - 1].retired) ReclaimAt(pool, i - 1);
}

static void DestroyCodePool (CodePool *pool) {
  if (!pool) return;
  lua_assert(!pool->owner->zlua_in_jit_loop);
  ArenaLock lock;
  (void)lock;
  while (pool->allocs.size()) ReclaimAt(pool, pool->allocs.size() - 1);
#if !ZLUA_JIT_MACOS_ARM64_WX
  for (size_t i = 0; i < pool->arena.slabs.size(); ++i) {
    CodeSlab &slab = pool->arena.slabs[i];
#if defined(_WIN32)
    VirtualFree(slab.mem, 0, MEM_RELEASE);
#else
    munmap(slab.mem, slab.cap);
#endif
  }
#endif
  delete pool;
}

/* =========================================================================
** 2. Bytecode + IC Loop Analyzer -> LoopIR
** ========================================================================= */

enum RegAbsKind : uint8_t {
  RS_UNKNOWN = 0,
  RS_VREG,          /* value in ir.vreg[vreg] (or kVRegLoopIdx) */
  RS_IMM_I64,       /* compile-time constant integer */
  RS_IMM_F64,       /* compile-time constant double */
  RS_IMM_STR,       /* compile-time constant TString* */
  RS_CONST_TABLE,   /* compile-time verified Table* (for static/namespace chains) */
  RS_CONST_CCLOSURE,/* compile-time verified CClosure* (from OP_SELF / OP_GETTABUP) */
  RS_REG_FUNC_REF,  /* Lua register holding a function closure (for Event cb) */
  RS_IMM_BOOL,      /* compile-time constant bool (immI64 = 0 or 1) */
  RS_IMM_NIL,       /* compile-time constant nil */
};

static inline ValType ValTypeFromLuaTt (int32_t tt, bool allowNil) {
  if (tt == LUA_TNUMINT) return JV_I64;
  if (tt == LUA_TNUMFLT) return JV_F64;
  if (tt == LUA_TBOOLEAN) return JV_BOOL;
  if (tt == ctb(LUA_TTABLE)) return allowNil ? JV_OPT_TABLE : JV_TABLE;
  return JV_NONE;
}

static inline uint32_t MinLsizenodeFor (uint32_t nodeIdx) {
  uint32_t k = 0;
  while ((1u << k) <= nodeIdx) ++k;
  return k;
}

static inline bool ExactIntInDouble (int64_t v) {
  return v >= -(INT64_C(1) << 53) && v <= (INT64_C(1) << 53);
}

static inline bool ExactDoubleInInt (double d, int64_t &out) {
  if (!(d >= -9007199254740992.0 && d <= 9007199254740992.0)) return false;
  int64_t iv = (int64_t)d;
  if ((double)iv != d) return false;
  out = iv;
  return true;
}

struct RegAbs {
  RegAbsKind  kind;
  ValType     valType;
  uint8_t     vreg;
  uint8_t     luaRegRef;
  uint32_t    originPc;
  int32_t     fullTt;
  int64_t     immI64;
  double      immF64;
  const void *ptr;      /* Table*, CClosure*, TString*, or expected mt */
  const TValue *literal; /* original LOADK value, also through MOVE */
};

/* The two emitters and the bytecode analyzer must agree on which
** divisions can exit. Only a zero divisor needs a Lua error. */
DivisionPlan IROp::PlanDivision () const {
  DivisionPlan plan{DivisionPlan::Dynamic, op == JOP_MOD_I64, 0, 0};
  if (srcB != kVRegImm) return plan;
  switch (luaV_divisorkind(immI64)) {
    case LUA_DIV_ZERO: plan.kind = DivisionPlan::Zero; break;
    case LUA_DIV_NEGONE: plan.kind = DivisionPlan::Negate; break;
    default: {
      plan.kind = DivisionPlan::General;
      uint64_t n = (uint64_t)immI64;
      if (immI64 > 0 && (n & (n - 1)) == 0) {
        plan.kind = DivisionPlan::PowerOfTwo;
        plan.mask = n - 1;
        while (n > 1) { n >>= 1; ++plan.shift; }
      }
    }
  }
  return plan;
}

struct LoopBuilder {
  lua_State         *L;
  const LClosure    *cl;
  const Proto       *p;
  const TValue      *base;
  const TValue      *k;
  const ZLuaICSlot  *icTab;
  LoopIR            *ir;

  RegAbs   regs[kMaxVRegs];
  int      upvalObjSlot[64];     /* upval idx -> hoisted vreg, or -1 */
  const void *upvalObjMt[64];    /* expected metatable for hoisted upvalObjSlot */
  int      upvalVecSlot[64];     /* upval idx -> hoisted vreg, or -1 */
  const void *upvalTblPtr[64];   /* expected Table* for guarded upval table, or NULL */
  int      upvalScalarSlot[64];  /* upval idx -> hoisted scalar/table vreg, or -1 */
  uint32_t curLiveMask;
  uint32_t entryLoadedMask;      /* bitmask of outer/ipairs regs hoisted at loop entry */
  uint32_t writtenMask;
  uint32_t funcRefMask;          /* bitmask of Lua regs bound as RS_REG_FUNC_REF */
  int      lastSideEffectPc;     /* last pc that wrote an outer reg or executed a side effect */
  int      lastDeoptPc;          /* last pc that can deopt mid-loop */
  int      failOp;               /* Lua OpCode (0..NUM_OPCODES-1) or 63=structural */
  bool     permanentFail;        /* true if loop contains an opcode JIT can never compile */
  bool     hasAnyCall;
  bool     hasTableWrites;
  uint32_t pcMinUnmatDep[kMaxLoopBytecodes]; /* min originPc of any unmaterialized loop temp read at pc */
  uint32_t pcPreLiveMask[kMaxLoopBytecodes]; /* curLiveMask BEFORE pc executed */
  uint32_t pcWriteMask[kMaxLoopBytecodes];   /* Lua regs written into vregs at pc */
  bool     isBranchTarget[kMaxLoopBytecodes + 2];
  bool     isPairedJmp[kMaxLoopBytecodes];
  bool     pcHasEdge[kMaxLoopBytecodes + 2];
  uint32_t pcInLive[kMaxLoopBytecodes + 2];

  bool Fail (int opCode = 63) {
    if (failOp == 63 && opCode >= 0 && opCode < 64) failOp = opCode;
    return false;
  }

  void PropagateEdge (int targetPc, uint32_t mask) {
    int off = targetPc - ir->loopStartPc;
    if (off < 0 || off >= kMaxLoopBytecodes + 2) return;
    if (!pcHasEdge[off]) {
      pcHasEdge[off] = true;
      pcInLive[off] = mask;
    }
    else {
      pcInLive[off] &= mask;
    }
  }

  bool AddGuard (const EntryGuard &g) {
    if (ir->numGuards >= kMaxGuards)
      return false;
    ir->guards[ir->numGuards++] = g;
    return true;
  }

  bool RequireTableIdentity (uint8_t tblVReg, const void *expectedTbl) {
    if (expectedTbl == NULL) return false;
    for (int gi = 0; gi < ir->numGuards; ++gi) {
      EntryGuard &g = ir->guards[gi];
      if ((g.kind == JG_REG_TABLE || g.kind == JG_UPVAL_TABLE) && g.vreg == tblVReg) {
        if (g.ptrA == NULL) {
          g.ptrA = expectedTbl;
          return true;
        }
        return g.ptrA == expectedTbl;
      }
    }
    return false;
  }

  bool GuardTableShape (const Table *tbl, uint32_t expectedVer) {
    if (tbl == NULL || tbl->zlua_shape_ver != expectedVer)
      return false;
    for (int gi = 0; gi < ir->numGuards; ++gi) {
      const EntryGuard &eg = ir->guards[gi];
      if (eg.kind == JG_TABLE_SHAPE && eg.ptrA == tbl)
        return eg.u32A == expectedVer;
    }
    EntryGuard g{};
    g.kind = JG_TABLE_SHAPE;
    g.vreg = 0xFF;
    g.u32A = expectedVer;
    g.ptrA = tbl;
    return AddGuard(g);
  }

  static bool IsValidatedByObjUdata (const Udata *u) {
    return u && zlua_ic_valid_ud(getudatamem(u), u->len, ZLUA_UD_BYOBJ);
  }

  bool RequireObjKlass (uint8_t objVReg, const void *expectedKlass) {
    if (expectedKlass == NULL)
      return true;
    for (int gi = 0; gi < ir->numGuards; ++gi) {
      EntryGuard &g = ir->guards[gi];
      if ((g.kind == JG_REG_OBJ || g.kind == JG_UPVAL_OBJ) && g.vreg == objVReg) {
        if (g.ptrB == NULL) {
          g.ptrB = expectedKlass;
          return true;
        }
        return g.ptrB == expectedKlass;
      }
    }
    return false;
  }

  bool CheckNotFuncRef (int r) const {
    return r < 0 || r >= 32 || (funcRefMask & (1u << r)) == 0;
  }

  bool CheckAndSetVRegType (int v, ValType vt, int32_t fullTt = 0) {
    if (v < 0 || v >= kMaxVRegs) return false;
    if (!CheckNotFuncRef(v)) return false;
    if (ir->vregType[v] != JV_NONE) {
      if (ir->vregType[v] != vt) return false;
      if (vt == JV_ZVEC3 && ir->vregFullTt[v] != fullTt) return false;
    }
    ir->vregType[v] = vt;
    if (vt == JV_ZVEC3) ir->vregFullTt[v] = fullTt;
    return true;
  }

  enum Effect { MayDeopt = 1, WritesExternal = 2, CallsHost = 4 };

  static unsigned Effects (const IROp &op) {
    switch (op.op) {
      case JOP_IDIV_I64:
      case JOP_MOD_I64:
        return op.PlanDivision().CanFail() ? MayDeopt : 0;
      case JOP_INDEX_GET:
      case JOP_LUA_ARR_GET:
      case JOP_LUA_SLOT_GET:
      case JOP_LUA_HINT_GET:
      case JOP_MATH_FLOOR_F64_I64:
        return MayDeopt;
      case JOP_OBJ_SET_I64:
      case JOP_OBJ_SET_F32:
      case JOP_OBJ_SET_F64:
        return WritesExternal;
      case JOP_OBJ_SET_I32:
      case JOP_INDEX_SET:
      case JOP_LUA_ARR_SET:
      case JOP_LUA_HINT_SET:
        return WritesExternal | MayDeopt;
      case JOP_CALL_INST_I4_I4_R4:
      case JOP_CALL_INST_OBJ_R4:
      case JOP_CALL_INST_I4_R4:
      case JOP_CALL_STATIC_I4_I4_R4:
      case JOP_CALL_INST_V3_RV3:
      case JOP_CALL_INST_STR_R4:
      case JOP_CALL_EVENT:
        return CallsHost | WritesExternal | MayDeopt;
      default:
        return 0;
    }
  }

  bool AddOp (const IROp &opIn) {
    if (ir->numOps >= kMaxOps)
      return false;
    IROp op = opIn;
    op.liveMask = curLiveMask;
    const unsigned effects = Effects(op);
    if ((effects & (MayDeopt | CallsHost)) == MayDeopt) {
      for (int r = ir->loopTempBase; r < ir->maxLuaReg; ++r) {
        if (regs[r].literal) {
          if (ir->numLiterals == kMaxOps) return false;
          ir->literals[ir->numLiterals++] = { op.luaPc, r, regs[r].literal };
          op.liveMask &= ~(1u << r);
        }
        else if (!IsRegMaterializedForDeopt(r) && luaF_getlocalname(p, r + 1, (int)op.luaPc)) {
          /* A debug error handler can inspect even unused locals. */
          return false;
        }
      }
    }
    ir->ops[ir->numOps++] = op;
    if (op.dst < ir->maxLuaReg) {
      curLiveMask |= (1u << op.dst);
      writtenMask |= (1u << op.dst);
      ir->vregModified[op.dst] = true;
      int pcOff = (int)op.luaPc - ir->loopStartPc;
      if (pcOff >= 0 && pcOff < kMaxLoopBytecodes)
        pcWriteMask[pcOff] |= (1u << op.dst);
      if (op.dst < ir->forBaseReg && (int)op.luaPc > lastSideEffectPc)
        lastSideEffectPc = (int)op.luaPc;
    }
    if (effects & CallsHost)
      ir->hasExternalCalls = true;
    if ((effects & WritesExternal) && (int)op.luaPc > lastSideEffectPc)
      lastSideEffectPc = (int)op.luaPc;
    if ((effects & MayDeopt) && (int)op.luaPc > lastDeoptPc)
      lastDeoptPc = (int)op.luaPc;
    return true;
  }

  /* True iff RK operand is valid on the Lua stack (or in p->k) if the instruction deopts and resumes. */
  bool IsRegMaterializedForDeopt (int rk) const {
    if (ISK(rk))
      return true;
    if (rk < ir->loopTempBase)
      return true;
    if (rk >= ir->maxLuaReg)
      return false;
    const RegAbs &ra = regs[rk];
    if ((int)ra.originPc < ir->loopStartPc)
      return true;
    return ra.kind == RS_VREG && ra.valType != JV_PTR && ra.vreg == (uint8_t)rk && (curLiveMask & (1u << rk)) != 0;
  }

  /* Record unmaterialized loop-temp dependencies read at `pc` for pre-call replay validation. */
  void NoteRegReadAtPc (int pc, int rk) {
    if (ISK(rk) || IsRegMaterializedForDeopt(rk))
      return;
    int pcOff = pc - ir->loopStartPc;
    if (pcOff >= 0 && pcOff < kMaxLoopBytecodes) {
      uint32_t orig = regs[rk].originPc;
      if (orig < pcMinUnmatDep[pcOff])
        pcMinUnmatDep[pcOff] = orig;
    }
  }

  /* Verify reading a loop temp (r >= forBaseReg+4) does not cross an earlier deopt while unmaterialized. */
  bool CheckRegSafeAfterDeopt (int r) const {
    return r >= 0 && r < ir->maxLuaReg &&
           (IsRegMaterializedForDeopt(r) || (int)regs[r].originPc >= lastDeoptPc);
  }

  int AllocTempVReg (ValType vt, int32_t fullTt = 0) {
    if (ir->numVRegs >= kMaxVRegs)
      return -1;
    int v = ir->numVRegs++;
    ir->vregType[v] = vt;
    ir->vregFullTt[v] = fullTt;
    ir->vregModified[v] = false;
    ir->vregIsLuaReg[v] = false;
    return v;
  }

  /* Allocate destination vreg for a Lua register write. Reuses luaReg when its
  ** static type matches; for branch-free loop temporaries that change type
  ** (e.g. math.floor(i64) -> + f64 reusing the same temp slot), allocates a
  ** fresh temp vreg so both values stay strictly typed without conflict. */
  int AllocDstVReg (int luaReg, ValType vt, int32_t fullTt = 0) {
    if (luaReg < 0 || luaReg >= ir->maxLuaReg || !CheckNotFuncRef(luaReg))
      return -1;
    if (ir->vregType[luaReg] == JV_NONE ||
        (ir->vregType[luaReg] == vt && (vt != JV_ZVEC3 || ir->vregFullTt[luaReg] == fullTt))) {
      ir->vregType[luaReg] = vt;
      if (vt == JV_ZVEC3) ir->vregFullTt[luaReg] = fullTt;
      return luaReg;
    }
    if (luaReg >= ir->loopTempBase) {
      int tv = AllocTempVReg(vt, fullTt);
      if (tv >= 0) {
        curLiveMask &= ~(1u << luaReg);
        return tv;
      }
    }
    return -1;
  }

  bool EnsureLuaRegLoaded (int r) {
    if (r < 0 || r >= ir->maxLuaReg)
      return false;
    if (r == ir->forBaseReg + 3) {
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = (ir->loopKind == LOOP_FLOAT_FOR) ? JV_F64 : JV_I64;
      regs[r].vreg = kVRegLoopIdx;
      return true;
    }
    if (ir->loopKind == LOOP_PAIRS && r == ir->forBaseReg + 3) return false;
    if ((ir->loopKind == LOOP_IPAIRS || ir->loopKind == LOOP_PAIRS) && ir->ipairsNvars == 2 && r == ir->forBaseReg + 4) {
      return regs[r].kind == RS_VREG;
    }
    if (regs[r].kind != RS_UNKNOWN)
      return CheckRegSafeAfterDeopt(r);
    /* Loop temporaries (>= loopTempBase) must be defined inside the loop on all reaching paths. */
    if (r >= ir->loopTempBase)
      return false;

    const TValue *tv = base + r;
    if (ttisinteger(tv)) {
      if (!CheckAndSetVRegType(r, JV_I64)) return false;
      EntryGuard g{};
      g.kind = JG_REG_I64;
      g.vreg = (uint8_t)r;
      g.luaRegOrUv = (uint8_t)r;
      if (!AddGuard(g)) return false;
      curLiveMask |= (1u << r);
      entryLoadedMask |= (1u << r);
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = JV_I64;
      regs[r].vreg = (uint8_t)r;
      return true;
    }
    if (ttisfloat(tv)) {
      if (!CheckAndSetVRegType(r, JV_F64)) return false;
      EntryGuard g{};
      g.kind = JG_REG_F64;
      g.vreg = (uint8_t)r;
      g.luaRegOrUv = (uint8_t)r;
      if (!AddGuard(g)) return false;
      curLiveMask |= (1u << r);
      entryLoadedMask |= (1u << r);
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = JV_F64;
      regs[r].vreg = (uint8_t)r;
      return true;
    }
    if (ttisboolean(tv)) {
      if (!CheckAndSetVRegType(r, JV_BOOL)) return false;
      EntryGuard g{};
      g.kind = JG_REG_BOOL;
      g.vreg = (uint8_t)r;
      g.luaRegOrUv = (uint8_t)r;
      if (!AddGuard(g)) return false;
      curLiveMask |= (1u << r);
      entryLoadedMask |= (1u << r);
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = JV_BOOL;
      regs[r].vreg = (uint8_t)r;
      return true;
    }
    if (ttistable(tv)) {
      if (!CheckAndSetVRegType(r, JV_TABLE)) return false;
      EntryGuard g{};
      g.kind = JG_REG_TABLE;
      g.vreg = (uint8_t)r;
      g.luaRegOrUv = (uint8_t)r;
      g.ptrA = NULL; /* polymorphic table by default; tightened if singleton slot needed */
      if (!AddGuard(g)) return false;
      curLiveMask |= (1u << r);
      entryLoadedMask |= (1u << r);
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = JV_TABLE;
      regs[r].vreg = (uint8_t)r;
      regs[r].ptr = hvalue(tv);
      return true;
    }
    if (ttisnil(tv)) {
      if (!CheckAndSetVRegType(r, JV_OPT_TABLE)) return false;
      EntryGuard g{};
      g.kind = JG_REG_OPT_TABLE;
      g.vreg = (uint8_t)r;
      g.luaRegOrUv = (uint8_t)r;
      if (!AddGuard(g)) return false;
      curLiveMask |= (1u << r);
      entryLoadedMask |= (1u << r);
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = JV_OPT_TABLE;
      regs[r].vreg = (uint8_t)r;
      return true;
    }
#if ZLUA_VM_INLINE_VEC
    if (ttis_zvec3(tv)) {
      if (!CheckAndSetVRegType(r, JV_ZVEC3, rttype(tv))) return false;
      EntryGuard g{};
      g.kind = JG_REG_ZVEC3;
      g.vreg = (uint8_t)r;
      g.luaRegOrUv = (uint8_t)r;
      g.u32A = (uint32_t)rttype(tv);
      if (!AddGuard(g)) return false;
      curLiveMask |= (1u << r);
      entryLoadedMask |= (1u << r);
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = JV_ZVEC3;
      regs[r].vreg = (uint8_t)r;
      regs[r].fullTt = rttype(tv);
      return true;
    }
#endif
    if (ttisfulluserdata(tv) && uvalue(tv)->metatable != NULL &&
        zlua_ic_dispatchable(uvalue(tv)->metatable) &&
        IsValidatedByObjUdata(uvalue(tv))) {
      const uint8_t *ud = (const uint8_t *)getudatamem(uvalue(tv));
      const void *obj = *(const void * const *)(ud + g_zlua_rt_layout.objPtrOffsetInUd);
      if (obj == NULL) return false;
      if (!CheckAndSetVRegType(r, JV_PTR)) return false;
      EntryGuard g{};
      g.kind = JG_REG_OBJ;
      g.vreg = (uint8_t)r;
      g.luaRegOrUv = (uint8_t)r;
      g.ptrA = uvalue(tv)->metatable;
      g.ptrB = NULL;
      if (!AddGuard(g)) return false;
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = JV_PTR;
      regs[r].vreg = (uint8_t)r;
      regs[r].ptr = uvalue(tv)->metatable;
      return true;
    }
    if (ttisfunction(tv)) {
      if (ttislcf(tv)) {
        const ZLuaMathFns *mf = zlua_math_fns();
        const ZLuaBaseFns *bf = zlua_base_fns();
        lua_CFunction cf = fvalue(tv);
        if (cf == mf->fn_floor || cf == mf->fn_abs || cf == mf->fn_sqrt ||
            cf == mf->fn_min || cf == mf->fn_max ||
            cf == bf->fn_type || cf == bf->fn_rawget) {
          EntryGuard g{};
          g.kind = JG_REG_LCF;
          g.vreg = 0xFF;
          g.luaRegOrUv = (uint8_t)r;
          g.ptrA = (const void *)(uintptr_t)cf;
          if (!AddGuard(g)) return false;
          if (r < 32) funcRefMask |= (1u << r);
          regs[r] = {};
          regs[r].kind = RS_CONST_CCLOSURE;
          regs[r].ptr = g.ptrA;
          regs[r].fullTt = 1; /* tag: builtin LUA_TLCF */
          regs[r].luaRegRef = (uint8_t)r;
          return true;
        }
      }
      EntryGuard g{};
      g.kind = JG_REG_FUNC;
      // Only a registered xLua closure may be hoisted as a direct target.
      if (ttisCclosure(tv) && (clCvalue(tv)->xzInvoke || clCvalue(tv)->xzMethod))
        g.ptrA = clCvalue(tv);
      g.vreg = 0xFF;
      g.luaRegOrUv = (uint8_t)r;
      if (!AddGuard(g)) return false;
      if (r < 32) funcRefMask |= (1u << r);
      regs[r] = {};
      regs[r].kind = g.ptrA ? RS_CONST_CCLOSURE : RS_REG_FUNC_REF;
      regs[r].ptr = g.ptrA;
      regs[r].luaRegRef = (uint8_t)r;
      return true;
    }
    return false;
  }

  int HoistUpvalObj (int uvIdx, const void *expectedMt, const void *expectedKlass = NULL) {
    if (uvIdx < 0 || uvIdx >= 64 || uvIdx >= cl->p->sizeupvalues)
      return -1;
    if (upvalObjSlot[uvIdx] >= 0) {
      if (upvalObjMt[uvIdx] != expectedMt)
        return -1;
      if (expectedKlass != NULL && !RequireObjKlass((uint8_t)upvalObjSlot[uvIdx], expectedKlass))
        return -1;
      return upvalObjSlot[uvIdx];
    }
    const TValue *uv = cl->upvals[uvIdx]->v;
    if (!ttisfulluserdata(uv) || uvalue(uv)->metatable != (const Table *)expectedMt ||
        uvalue(uv)->metatable == NULL || !zlua_ic_dispatchable(uvalue(uv)->metatable) ||
        !IsValidatedByObjUdata(uvalue(uv)))
      return -1;
    const uint8_t *ud = (const uint8_t *)getudatamem(uvalue(uv));
    const void *obj = *(const void * const *)(ud + g_zlua_rt_layout.objPtrOffsetInUd);
    if (obj == NULL)
      return -1;
    if (expectedKlass != NULL && *(const void * const *)obj != expectedKlass)
      return -1;
    int v = AllocTempVReg(JV_PTR);
    if (v < 0) return -1;
    EntryGuard g{};
    g.kind = JG_UPVAL_OBJ;
    g.vreg = (uint8_t)v;
    g.luaRegOrUv = (uint8_t)uvIdx;
    g.ptrA = expectedMt;
    g.ptrB = expectedKlass;
    if (!AddGuard(g)) return -1;
    upvalObjSlot[uvIdx] = v;
    upvalObjMt[uvIdx] = expectedMt;
    return v;
  }

#if ZLUA_VM_INLINE_VEC
  int HoistUpvalVec3 (int uvIdx) {
    if (uvIdx < 0 || uvIdx >= 64 || uvIdx >= cl->p->sizeupvalues)
      return -1;
    if (upvalVecSlot[uvIdx] >= 0)
      return upvalVecSlot[uvIdx];
    const TValue *uv = cl->upvals[uvIdx]->v;
    if (!ttis_zvec3(uv))
      return -1;
    int v = AllocTempVReg(JV_ZVEC3, rttype(uv));
    if (v < 0) return -1;
    EntryGuard g{};
    g.kind = JG_UPVAL_ZVEC3;
    g.vreg = (uint8_t)v;
    g.luaRegOrUv = (uint8_t)uvIdx;
    g.u32A = (uint32_t)rttype(uv);
    if (!AddGuard(g)) return -1;
    upvalVecSlot[uvIdx] = v;
    return v;
  }
#endif

  int HoistUpvalScalarOrTable (int uvIdx) {
    if (uvIdx < 0 || uvIdx >= 64 || uvIdx >= cl->p->sizeupvalues || hasAnyCall)
      return -1;
    if (upvalScalarSlot[uvIdx] >= 0)
      return upvalScalarSlot[uvIdx];
    const TValue *uv = cl->upvals[uvIdx]->v;
    ValType vt = JV_NONE;
    GuardKind gk = JG_REG_I64;
    if (ttisinteger(uv)) { vt = JV_I64; gk = JG_UPVAL_I64; }
    else if (ttisfloat(uv)) { vt = JV_F64; gk = JG_UPVAL_F64; }
    else if (ttisboolean(uv)) { vt = JV_BOOL; gk = JG_UPVAL_BOOL; }
    else if (ttistable(uv)) { vt = JV_TABLE; gk = JG_UPVAL_TABLE; }
    else return -1;
    int v = AllocTempVReg(vt);
    if (v < 0) return -1;
    EntryGuard g{};
    g.kind = gk;
    g.vreg = (uint8_t)v;
    g.luaRegOrUv = (uint8_t)uvIdx;
    g.ptrA = NULL;
    if (!AddGuard(g)) return -1;
    upvalScalarSlot[uvIdx] = v;
    return v;
  }

  static bool DecodeConstant (const TValue *kv, RegAbs &out) {
    out = {};
    if (ttisinteger(kv)) {
      out.kind = RS_IMM_I64;
      out.valType = JV_I64;
      out.immI64 = ivalue(kv);
    }
    else if (ttisfloat(kv)) {
      out.kind = RS_IMM_F64;
      out.valType = JV_F64;
      out.immF64 = fltvalue(kv);
    }
    else if (ttisboolean(kv)) {
      out.kind = RS_IMM_BOOL;
      out.valType = JV_BOOL;
      out.immI64 = bvalue(kv) ? 1 : 0;
    }
    else if (ttisnil(kv)) {
      out.kind = RS_IMM_NIL;
      out.valType = JV_NONE;
    }
    else if (ttisshrstring(kv)) {
      out.kind = RS_IMM_STR;
      out.ptr = tsvalue(kv);
    }
    else return false;
    return true;
  }

  bool ResolveRK (int rk, RegAbs &out) {
    if (ISK(rk)) {
      int index = INDEXK(rk);
      return index < p->sizek && DecodeConstant(k + index, out);
    }
    if (!EnsureLuaRegLoaded(rk))
      return false;
    out = regs[rk];
    return true;
  }

  bool EmitFieldGetFromObj (int dst, int objVReg, const ZLuaICSlot *ic, int pc) {
    if (ic->ptrF == NULL || !RequireObjKlass((uint8_t)objVReg, ic->ptrF))
      return false;
    IROp op{};
    op.dst = (uint8_t)dst;
    op.srcA = (uint8_t)objVReg;
    op.u32A = ic->u32A;
    op.luaPc = (uint32_t)pc;
    op.deoptRestartPc = (uint32_t)pc;
    switch (ic->kind) {
      case ZLUA_IC_OBJ_FIELD_I32: op.op = JOP_OBJ_GET_I32; if (!CheckAndSetVRegType(dst, JV_I64)) return false; break;
      case ZLUA_IC_OBJ_FIELD_I64: op.op = JOP_OBJ_GET_I64; if (!CheckAndSetVRegType(dst, JV_I64)) return false; break;
      case ZLUA_IC_OBJ_FIELD_F32: op.op = JOP_OBJ_GET_F32; if (!CheckAndSetVRegType(dst, JV_F64)) return false; break;
      case ZLUA_IC_OBJ_FIELD_F64: op.op = JOP_OBJ_GET_F64; if (!CheckAndSetVRegType(dst, JV_F64)) return false; break;
#if ZLUA_VM_INLINE_VEC
      case ZLUA_IC_OBJ_FIELD_ZVEC3:
        op.op = JOP_OBJ_GET_ZVEC3;
        op.u32B = ic->u32B;
        if (!CheckAndSetVRegType(dst, JV_ZVEC3, (int32_t)ic->u32B)) return false;
        break;
#endif
      default: return false;
    }
    if (!AddOp(op)) return false;
    regs[dst] = {};
    regs[dst].kind = RS_VREG;
    regs[dst].valType = ir->vregType[dst];
    regs[dst].vreg = (uint8_t)dst;
    regs[dst].fullTt = ir->vregFullTt[dst];
    regs[dst].originPc = (uint32_t)pc;
    return true;
  }

  bool EmitFieldSetOnObj (int objVReg, const ZLuaICSlot *ic, const RegAbs &val, int pc) {
    if ((ic->flags & 2) || ic->ptrF == NULL || !RequireObjKlass((uint8_t)objVReg, ic->ptrF))
      return false;
    IROp op{};
    op.dst = 0xFF;
    op.srcA = (uint8_t)objVReg;
    op.u32A = ic->u32A;
    op.luaPc = (uint32_t)pc;
    op.deoptRestartPc = (uint32_t)pc;
    if (ic->kind == ZLUA_IC_OBJ_FIELD_I32) {
      if (val.kind == RS_VREG && val.valType == JV_I64) { op.op = JOP_OBJ_SET_I32; op.srcB = val.vreg; }
      else if (val.kind == RS_IMM_I64) { op.op = JOP_OBJ_SET_I32; op.srcB = kVRegImm; op.immI64 = val.immI64; }
      else return false;
    }
    else if (ic->kind == ZLUA_IC_OBJ_FIELD_I64) {
      if (val.kind == RS_VREG && val.valType == JV_I64) { op.op = JOP_OBJ_SET_I64; op.srcB = val.vreg; }
      else if (val.kind == RS_IMM_I64) { op.op = JOP_OBJ_SET_I64; op.srcB = kVRegImm; op.immI64 = val.immI64; }
      else return false;
    }
    else if (ic->kind == ZLUA_IC_OBJ_FIELD_F32 || ic->kind == ZLUA_IC_OBJ_FIELD_F64) {
      if (val.kind == RS_VREG && val.valType == JV_F64) {
        op.op = (ic->kind == ZLUA_IC_OBJ_FIELD_F32) ? JOP_OBJ_SET_F32 : JOP_OBJ_SET_F64;
        op.srcB = val.vreg;
      }
      else return false;
    }
    else {
      return false;
    }
    return AddOp(op);
  }

  bool EmitStaticFieldGet (int dst, const ZLuaICSlot *ic, int pc) {
    IROp op{};
    op.dst = (uint8_t)dst;
    op.ptrA = ic->ptrB; /* staticAddress */
    op.luaPc = (uint32_t)pc;
    op.deoptRestartPc = (uint32_t)pc;
    switch (ic->kind) {
      case ZLUA_IC_STATIC_FIELD_I32: op.op = JOP_STATIC_GET_I32; if (!CheckAndSetVRegType(dst, JV_I64)) return false; break;
      case ZLUA_IC_STATIC_FIELD_I64: op.op = JOP_STATIC_GET_I64; if (!CheckAndSetVRegType(dst, JV_I64)) return false; break;
      case ZLUA_IC_STATIC_FIELD_F32: op.op = JOP_STATIC_GET_F32; if (!CheckAndSetVRegType(dst, JV_F64)) return false; break;
      case ZLUA_IC_STATIC_FIELD_F64: op.op = JOP_STATIC_GET_F64; if (!CheckAndSetVRegType(dst, JV_F64)) return false; break;
      default: return false;
    }
    if (!AddOp(op)) return false;
    regs[dst] = {};
    regs[dst].kind = RS_VREG;
    regs[dst].valType = ir->vregType[dst];
    regs[dst].vreg = (uint8_t)dst;
    regs[dst].originPc = (uint32_t)pc;
    return true;
  }

  /* The VM and both emitters use the same receiver, element and version
  ** contract. Unsupported element types stay on the interpreter path. */
  bool EmitIndex (int dst, int objVReg, const ZLuaICSlot *ic, const ZLuaIndexLayout &layout,
                  const RegAbs &idx, const RegAbs *val, int pc) {
    if (!RequireObjKlass((uint8_t)objVReg, ic->ptrF)) return false;
    IROp op{};
    op.op = val ? JOP_INDEX_SET : JOP_INDEX_GET;
    op.indexIsList = layout.isList != 0;
    op.indexIsVec3 = layout.element == ZLUA_ELEM_VEC3;
    op.dst = val ? 0xFF : (uint8_t)dst;
    op.srcA = (uint8_t)objVReg;
    op.luaPc = op.deoptRestartPc = (uint32_t)pc;
    if (idx.kind == RS_VREG && idx.valType == JV_I64) op.srcB = idx.vreg;
    else if (idx.kind == RS_IMM_I64) { op.srcB = kVRegImm; op.immI64 = idx.immI64; }
    else return false;
    if (layout.isList) {
      op.u32A = ic->u32A;
      op.u32B = ic->u32B;
      if (val) op.u32C = ic->aux16;
    }

    ValType type;
    if (layout.element == ZLUA_ELEM_I32) {
      type = JV_I64;
      if (val) {
        if (val->kind == RS_VREG && val->valType == JV_I64) op.srcC = val->vreg;
        else if (val->kind == RS_IMM_I64) { op.srcC = kVRegImm; op.immI64B = val->immI64; }
        else return false;
      }
    }
#if ZLUA_VM_INLINE_VEC
    else if (layout.element == ZLUA_ELEM_VEC3) {
      type = JV_ZVEC3;
      if (val) {
        if (val->kind != RS_VREG || val->valType != type || val->fullTt != (int32_t)layout.fullTt)
          return false;
        op.srcC = val->vreg;
      }
    }
#endif
    else return false;
    if (val) return AddOp(op);
    if (!CheckAndSetVRegType(dst, type, (int32_t)layout.fullTt) || !AddOp(op)) return false;
    regs[dst] = {};
    regs[dst].kind = RS_VREG;
    regs[dst].valType = type;
    regs[dst].vreg = (uint8_t)dst;
    regs[dst].fullTt = (int32_t)layout.fullTt;
    regs[dst].originPc = (uint32_t)pc;
    return true;
  }

  bool GuardUpvalTable (int uvIdx, const void *expectedTbl) {
    if (uvIdx < 0 || uvIdx >= 64 || uvIdx >= cl->p->sizeupvalues || expectedTbl == NULL)
      return false;
    if (upvalTblPtr[uvIdx] != NULL)
      return upvalTblPtr[uvIdx] == expectedTbl;
    EntryGuard g{};
    g.kind = JG_UPVAL_TABLE_PTR;
    g.vreg = 0xFF;
    g.luaRegOrUv = (uint8_t)uvIdx;
    g.ptrA = expectedTbl;
    if (!AddGuard(g)) return false;
    upvalTblPtr[uvIdx] = expectedTbl;
    return true;
  }

  /* Keep integer operands exact until a mixed arithmetic operation
  ** explicitly requests conversion. Entry guards never change subtypes. */
  bool NumberReg (const RegAbs &arg, ValType type, uint32_t pc, uint8_t &reg) {
    if (arg.kind == RS_VREG && arg.valType == type) {
      reg = arg.vreg;
      return true;
    }
    IROp load{};
    load.luaPc = load.deoptRestartPc = pc;
    if (type == JV_F64 && arg.kind == RS_VREG && arg.valType == JV_I64) {
      load.op = JOP_I64_TO_F64;
      load.srcA = arg.vreg;
    }
    else if (type == JV_I64 && arg.kind == RS_IMM_I64) {
      load.op = JOP_LOAD_IMM_I64;
      load.immI64 = arg.immI64;
    }
    else if (type == JV_F64 && (arg.kind == RS_IMM_I64 || arg.kind == RS_IMM_F64)) {
      load.op = JOP_LOAD_IMM_F64;
      load.immF64 = arg.kind == RS_IMM_I64 ? (double)arg.immI64 : arg.immF64;
    }
    else return false;
    int v = AllocTempVReg(type);
    if (v < 0) return false;
    load.dst = reg = (uint8_t)v;
    return AddOp(load);
  }

  bool EmitArithmetic (Instruction inst, int pc) {
    const OpCode op = GET_OPCODE(inst);
    const int dst = GETARG_A(inst), b = GETARG_B(inst), c = GETARG_C(inst);
    const bool unary = (op == OP_UNM || op == OP_BNOT);
    const bool division = (op == OP_IDIV || op == OP_MOD);
    const bool bitwise = (op == OP_BAND || op == OP_BOR || op == OP_BXOR ||
                          op == OP_SHL || op == OP_SHR || op == OP_BNOT);
    RegAbs lhs, rhs{};
    if (!ResolveRK(b, lhs) || (!unary && !ResolveRK(c, rhs))) return false;
    NoteRegReadAtPc(pc, b);
    if (!unary) NoteRegReadAtPc(pc, c);

    IROp out{};
    out.dst = (uint8_t)dst;
    out.luaPc = out.deoptRestartPc = (uint32_t)pc;
    ValType type = lhs.valType;
    int32_t tag = 0;
#if ZLUA_VM_INLINE_VEC
    if (type == JV_ZVEC3) {
      if (lhs.kind != RS_VREG || (!unary && (rhs.kind != RS_VREG ||
          rhs.valType != JV_ZVEC3 || lhs.fullTt != rhs.fullTt))) return false;
      if (op != OP_ADD && op != OP_SUB && op != OP_UNM) return false;
      tag = lhs.fullTt;
      unsigned int flag = (op == OP_UNM) ? ZLUA_VTYPE_COMP_NEG :
                          (op == OP_ADD ? ZLUA_VTYPE_COMP_ADD : ZLUA_VTYPE_COMP_SUB);
      if ((zlua_vtype_get_flags(L, tag) & flag) == 0) return false;
      out.op = (op == OP_UNM) ? JOP_NEG_ZVEC3 : (op == OP_ADD ? JOP_ADD_ZVEC3 : JOP_SUB_ZVEC3);
      out.srcA = lhs.vreg;
      out.srcB = rhs.vreg;
    }
    else
#endif
    {
      if (bitwise) {
        if (lhs.valType != JV_I64 || (!unary && rhs.valType != JV_I64)) return false;
        type = JV_I64;
        if ((op == OP_BAND || op == OP_BOR || op == OP_BXOR) &&
            lhs.kind == RS_IMM_I64 && rhs.kind == RS_VREG) {
          RegAbs tmp = lhs; lhs = rhs; rhs = tmp;
        }
        if (!NumberReg(lhs, JV_I64, out.luaPc, out.srcA)) return false;
        if (!unary) {
          if (rhs.kind == RS_IMM_I64) { out.srcB = kVRegImm; out.immI64 = rhs.immI64; }
          else if (!NumberReg(rhs, JV_I64, out.luaPc, out.srcB)) return false;
        }
        switch (op) {
          case OP_BAND: out.op = JOP_BAND_I64; break;
          case OP_BOR:  out.op = JOP_BOR_I64;  break;
          case OP_BXOR: out.op = JOP_BXOR_I64; break;
          case OP_BNOT: out.op = JOP_BNOT_I64; break;
          case OP_SHL:  out.op = JOP_SHL_I64;  break;
          case OP_SHR:  out.op = JOP_SHR_I64;  break;
          default: return false;
        }
      }
      else {
        if (type != JV_I64 && type != JV_F64) return false;
        if (!unary) {
          if (rhs.valType != JV_I64 && rhs.valType != JV_F64) return false;
          if (rhs.valType == JV_F64) type = JV_F64;
        }
        if (op == OP_DIV) type = JV_F64; /* Lua 5.3 float division always yields double. */
        if (division && type != JV_I64) return false;  /* Float // and % stay in Lua. */
        if (type == JV_I64 && (op == OP_ADD || op == OP_MUL) &&
            lhs.kind == RS_IMM_I64 && rhs.kind == RS_VREG) {
          RegAbs tmp = lhs;
          lhs = rhs;
          rhs = tmp;
        }
        if (!NumberReg(lhs, type, out.luaPc, out.srcA)) return false;
        if (!unary) {
          if (rhs.kind == RS_IMM_I64 || rhs.kind == RS_IMM_F64) {
            out.srcB = kVRegImm;
            if (type == JV_I64) out.immI64 = rhs.immI64;
            else out.immF64 = rhs.kind == RS_IMM_I64 ? (double)rhs.immI64 : rhs.immF64;
          }
          else if (!NumberReg(rhs, type, out.luaPc, out.srcB)) return false;
        }
        switch (op) {
          case OP_UNM: out.op = type == JV_I64 ? JOP_NEG_I64 : JOP_NEG_F64; break;
          case OP_ADD: out.op = type == JV_I64 ? JOP_ADD_I64 : JOP_ADD_F64; break;
          case OP_SUB: out.op = type == JV_I64 ? JOP_SUB_I64 : JOP_SUB_F64; break;
          case OP_MUL: out.op = type == JV_I64 ? JOP_MUL_I64 : JOP_MUL_F64; break;
          case OP_DIV: out.op = JOP_DIV_F64; break;
          case OP_IDIV: out.op = JOP_IDIV_I64; break;
          case OP_MOD: out.op = JOP_MOD_I64; break;
          default: return false;
        }
        if (division && out.PlanDivision().CanFail() &&
            (!IsRegMaterializedForDeopt(b) || !IsRegMaterializedForDeopt(c)))
          return false;
      }
    }

    int dstV = AllocDstVReg(dst, type, tag);
    if (dstV < 0) return false;
    out.dst = (uint8_t)dstV;
    if (!AddOp(out)) return false;
    regs[dst] = {};
    regs[dst].kind = RS_VREG;
    regs[dst].valType = type;
    regs[dst].vreg = (uint8_t)dstV;
    regs[dst].fullTt = tag;
    regs[dst].originPc = out.luaPc;
    return true;
  }

  static CmpKind InvertCmp (CmpKind c) {
    switch (c) {
      case JCMP_EQ: return JCMP_NE;
      case JCMP_NE: return JCMP_EQ;
      case JCMP_LT: return JCMP_GE;
      case JCMP_GE: return JCMP_LT;
      case JCMP_LE: return JCMP_GT;
      case JCMP_GT: return JCMP_LE;
      default: return JCMP_EQ;
    }
  }

  static CmpKind SwapCmp (CmpKind c) {
    switch (c) {
      case JCMP_EQ: return JCMP_EQ;
      case JCMP_NE: return JCMP_NE;
      case JCMP_LT: return JCMP_GT;
      case JCMP_GE: return JCMP_LE;
      case JCMP_LE: return JCMP_GE;
      case JCMP_GT: return JCMP_LT;
      default: return JCMP_EQ;
    }
  }

  /* Lower OP_EQ / OP_LT / OP_LE paired with OP_JMP at pc+1 jumping to targetPc.
  ** Semantics (lvm.cpp): jump to targetPc iff (cmp(RKB, RKC) == (A != 0)). */
  bool EmitCompareJump (Instruction inst, int pc, int targetPc) {
    const OpCode op = GET_OPCODE(inst);
    const bool expectTrue = (GETARG_A(inst) != 0);
    const int b = GETARG_B(inst), c = GETARG_C(inst);
    RegAbs lhs, rhs;
    if (!ResolveRK(b, lhs) || !ResolveRK(c, rhs)) return false;
    NoteRegReadAtPc(pc, b);
    NoteRegReadAtPc(pc, c);

    /* OP_EQ against nil: never invokes __eq metamethod in Lua 5.3! */
    if (op == OP_EQ && (lhs.kind == RS_IMM_NIL || rhs.kind == RS_IMM_NIL)) {
      const RegAbs &other = (lhs.kind == RS_IMM_NIL) ? rhs : lhs;
      if (other.kind == RS_IMM_NIL) {
        if (expectTrue) {
          IROp j{}; j.op = JOP_JMP; j.dst = 0xFF; j.luaPc = j.deoptRestartPc = (uint32_t)pc; j.u32A = (uint32_t)targetPc;
          if (!AddOp(j)) return false;
          PropagateEdge(targetPc, curLiveMask);
        }
        return true;
      }
      if (other.kind == RS_VREG && other.valType == JV_OPT_TABLE) {
        IROp j{};
        j.op = JOP_TEST_NZ_JMP;
        j.dst = 0xFF;
        j.srcA = other.vreg;
        j.luaPc = j.deoptRestartPc = (uint32_t)pc;
        j.u32A = (uint32_t)targetPc;
        /* equal to nil <=> ptr == 0; jump if (ptr==0) == expectTrue <=> (ptr!=0) == !expectTrue */
        j.u32B = expectTrue ? 0u : 1u;
        if (!AddOp(j)) return false;
        PropagateEdge(targetPc, curLiveMask);
        return true;
      }
      if (other.valType == JV_I64 || other.valType == JV_F64 || other.valType == JV_BOOL ||
          other.valType == JV_TABLE || other.valType == JV_PTR || other.valType == JV_ZVEC3) {
        /* Guaranteed non-nil! */
        if (!expectTrue) {
          IROp j{}; j.op = JOP_JMP; j.dst = 0xFF; j.luaPc = j.deoptRestartPc = (uint32_t)pc; j.u32A = (uint32_t)targetPc;
          if (!AddOp(j)) return false;
          PropagateEdge(targetPc, curLiveMask);
        }
        return true;
      }
      return false;
    }

    /* OP_EQ on compile-time known short strings (e.g. type(t) == 'table') */
    if (op == OP_EQ && lhs.kind == RS_IMM_STR && rhs.kind == RS_IMM_STR) {
      bool eq = (lhs.ptr == rhs.ptr);
      if (eq == expectTrue) {
        IROp j{}; j.op = JOP_JMP; j.dst = 0xFF; j.luaPc = j.deoptRestartPc = (uint32_t)pc; j.u32A = (uint32_t)targetPc;
        if (!AddOp(j)) return false;
        PropagateEdge(targetPc, curLiveMask);
      }
      return true;
    }

    /* OP_EQ on booleans */
    if (op == OP_EQ && lhs.valType == JV_BOOL && rhs.valType == JV_BOOL) {
      if (lhs.kind == RS_IMM_BOOL && rhs.kind == RS_VREG) {
        RegAbs tmp = lhs; lhs = rhs; rhs = tmp;
      }
      if (lhs.kind == RS_IMM_BOOL && rhs.kind == RS_IMM_BOOL) {
        bool eq = ((lhs.immI64 != 0) == (rhs.immI64 != 0));
        if (eq == expectTrue) {
          IROp j{}; j.op = JOP_JMP; j.dst = 0xFF; j.luaPc = j.deoptRestartPc = (uint32_t)pc; j.u32A = (uint32_t)targetPc;
          if (!AddOp(j)) return false;
          PropagateEdge(targetPc, curLiveMask);
        }
        return true;
      }
      IROp j{};
      j.op = JOP_CMP_I64_JMP;
      j.dst = 0xFF;
      j.srcA = lhs.vreg;
      if (rhs.kind == RS_IMM_BOOL) { j.srcB = kVRegImm; j.immI64 = rhs.immI64 ? 1 : 0; }
      else { j.srcB = rhs.vreg; }
      j.luaPc = j.deoptRestartPc = (uint32_t)pc;
      j.u32A = (uint32_t)targetPc;
      j.u32B = (uint32_t)(expectTrue ? JCMP_EQ : JCMP_NE);
      if (!AddOp(j)) return false;
      PropagateEdge(targetPc, curLiveMask);
      return true;
    }

    /* Numeric comparisons (I64 / F64, including exact int<->float constant cases) */
    if ((lhs.valType != JV_I64 && lhs.valType != JV_F64) ||
        (rhs.valType != JV_I64 && rhs.valType != JV_F64))
      return false;

    ValType cmpType = JV_I64;
    if (lhs.valType == JV_F64 || rhs.valType == JV_F64) {
      if (lhs.valType == JV_I64 && rhs.valType == JV_F64) {
        int64_t exactI = 0;
        if (rhs.kind == RS_IMM_F64 && ExactDoubleInInt(rhs.immF64, exactI)) {
          rhs.kind = RS_IMM_I64; rhs.valType = JV_I64; rhs.immI64 = exactI;
          cmpType = JV_I64;
        }
        else if (lhs.kind == RS_IMM_I64 && ExactIntInDouble(lhs.immI64)) {
          lhs.kind = RS_IMM_F64; lhs.valType = JV_F64; lhs.immF64 = (double)lhs.immI64;
          cmpType = JV_F64;
        }
        else return false; /* Preserve exact Lua 5.3 LTintfloat/LEintfloat precision! */
      }
      else if (lhs.valType == JV_F64 && rhs.valType == JV_I64) {
        int64_t exactI = 0;
        if (lhs.kind == RS_IMM_F64 && ExactDoubleInInt(lhs.immF64, exactI)) {
          lhs.kind = RS_IMM_I64; lhs.valType = JV_I64; lhs.immI64 = exactI;
          cmpType = JV_I64;
        }
        else if (rhs.kind == RS_IMM_I64 && ExactIntInDouble(rhs.immI64)) {
          rhs.kind = RS_IMM_F64; rhs.valType = JV_F64; rhs.immF64 = (double)rhs.immI64;
          cmpType = JV_F64;
        }
        else return false;
      }
      else {
        cmpType = JV_F64;
      }
    }

    if (cmpType == JV_I64) {
      CmpKind ck = (op == OP_EQ) ? JCMP_EQ : (op == OP_LT ? JCMP_LT : JCMP_LE);
      if (!expectTrue) ck = InvertCmp(ck);
      if (lhs.kind == RS_IMM_I64 && rhs.kind == RS_VREG) {
        RegAbs tmp = lhs; lhs = rhs; rhs = tmp;
        ck = SwapCmp(ck);
      }
      IROp j{};
      j.op = JOP_CMP_I64_JMP;
      j.dst = 0xFF;
      j.luaPc = j.deoptRestartPc = (uint32_t)pc;
      if (!NumberReg(lhs, JV_I64, j.luaPc, j.srcA)) return false;
      if (rhs.kind == RS_IMM_I64) { j.srcB = kVRegImm; j.immI64 = rhs.immI64; }
      else if (!NumberReg(rhs, JV_I64, j.luaPc, j.srcB)) return false;
      j.u32A = (uint32_t)targetPc;
      j.u32B = (uint32_t)ck;
      if (!AddOp(j)) return false;
      PropagateEdge(targetPc, curLiveMask);
      return true;
    }

    /* IEEE-754 NaN-exact F64 comparison:
    ** Encode exact Lua op + expectTrue in u32B:
    **   0: EQ==true, 1: EQ==false, 2: LT==true, 3: LT==false, 4: LE==true, 5: LE==false.
    ** Do NOT swap LT/LE when !expectTrue because !(a < b) != (a >= b) on NaN! */
    uint32_t fMode = 0;
    if (op == OP_EQ) fMode = expectTrue ? 0u : 1u;
    else if (op == OP_LT) fMode = expectTrue ? 2u : 3u;
    else fMode = expectTrue ? 4u : 5u;

    IROp j{};
    j.op = JOP_CMP_F64_JMP;
    j.dst = 0xFF;
    j.luaPc = j.deoptRestartPc = (uint32_t)pc;
    if (!NumberReg(lhs, JV_F64, j.luaPc, j.srcA)) return false;
    if (rhs.kind == RS_IMM_F64) { j.srcB = kVRegImm; j.immF64 = rhs.immF64; }
    else if (!NumberReg(rhs, JV_F64, j.luaPc, j.srcB)) return false;
    j.u32A = (uint32_t)targetPc;
    j.u32B = fMode;
    if (!AddOp(j)) return false;
    PropagateEdge(targetPc, curLiveMask);
    return true;
  }

  bool EmitLuaArrGet (int dst, int rb, const RegAbs &tbl, int rkc, const RegAbs &key, const ZLuaICSlot *ic, int pc) {
    if (tbl.kind != RS_VREG || (tbl.valType != JV_TABLE && tbl.valType != JV_OPT_TABLE))
      return false;
    if (key.valType != JV_I64) return false;
    if (!IsRegMaterializedForDeopt(rb) || !IsRegMaterializedForDeopt(rkc))
      return false;
    int32_t expectedTt = LUA_TNIL;
    bool allowNil = false;
    const uint32_t curEpoch = ir->compiledEpoch;
    if (ic->epoch == curEpoch && ic->kind == ZLUA_IC_LUA_ARR_FEEDBACK && (ic->flags & 2u) == 0 && ic->u32B != LUA_TNIL) {
      expectedTt = (int32_t)ic->u32B;
      allowNil = ((ic->flags & 1u) != 0) && (expectedTt == ctb(LUA_TTABLE));
    }
    else if (tbl.ptr != NULL) {
      const Table *h = (const Table *)tbl.ptr;
      if (h->sizearray > 0 && h->array != NULL) {
        lua_Integer sampleIdx = 1;
        if (key.kind == RS_IMM_I64) sampleIdx = key.immI64;
        else if (key.kind == RS_VREG && key.vreg == kVRegLoopIdx && ir->loopKind == LOOP_INT_FOR)
          sampleIdx = ivalue(base + ir->forBaseReg);
        if ((lua_Unsigned)sampleIdx - 1u < (lua_Unsigned)h->sizearray && !ttisnil(&h->array[sampleIdx - 1]))
          expectedTt = rttype(&h->array[sampleIdx - 1]);
        else if (!ttisnil(&h->array[0]))
          expectedTt = rttype(&h->array[0]);
      }
    }
    ValType vt = ValTypeFromLuaTt(expectedTt, allowNil);
    if (vt == JV_NONE) return false;
    if (!CheckAndSetVRegType(dst, vt)) return false;
    IROp iop{};
    iop.op = JOP_LUA_ARR_GET;
    iop.dst = (uint8_t)dst;
    iop.srcA = tbl.vreg;
    if (key.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64 = key.immI64; }
    else iop.srcB = key.vreg;
    iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
    iop.u32A = (uint32_t)expectedTt;
    iop.u32B = (allowNil ? 1u : 0u) | (tbl.valType == JV_OPT_TABLE ? 2u : 0u);
    if (!AddOp(iop)) return false;
    regs[dst] = {};
    regs[dst].kind = RS_VREG;
    regs[dst].valType = vt;
    regs[dst].vreg = (uint8_t)dst;
    regs[dst].originPc = (uint32_t)pc;
    return true;
  }

  bool EmitLuaArrSet (int ra, const RegAbs &tbl, int rkb, const RegAbs &key, int rkc, const RegAbs &val, int pc) {
    if (tbl.kind != RS_VREG || (tbl.valType != JV_TABLE && tbl.valType != JV_OPT_TABLE))
      return false;
    if (key.valType != JV_I64) return false;
    if (val.valType != JV_I64 && val.valType != JV_F64 && val.valType != JV_BOOL)
      return false;
    if (!IsRegMaterializedForDeopt(ra) || !IsRegMaterializedForDeopt(rkb) || !IsRegMaterializedForDeopt(rkc))
      return false;
    IROp iop{};
    iop.op = JOP_LUA_ARR_SET;
    iop.dst = 0xFF;
    iop.srcA = tbl.vreg;
    if (key.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64 = key.immI64; }
    else iop.srcB = key.vreg;
    if (val.valType == JV_I64) {
      iop.u32A = LUA_TNUMINT;
      if (val.kind == RS_IMM_I64) { iop.srcC = kVRegImm; iop.immI64B = val.immI64; }
      else iop.srcC = val.vreg;
    }
    else if (val.valType == JV_F64) {
      iop.u32A = LUA_TNUMFLT;
      if (val.kind == RS_IMM_F64) { iop.srcC = kVRegImm; iop.immF64 = val.immF64; }
      else iop.srcC = val.vreg;
    }
    else {
      iop.u32A = LUA_TBOOLEAN;
      if (val.kind == RS_IMM_BOOL) { iop.srcC = kVRegImm; iop.immI64B = val.immI64 ? 1 : 0; }
      else iop.srcC = val.vreg;
    }
    iop.u32B = (tbl.valType == JV_OPT_TABLE ? 2u : 0u);
    iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
    return AddOp(iop);
  }

  bool EmitLuaTableHintGet (int dst, int rb, const RegAbs &tbl, const RegAbs &key,
                            uint32_t nodeIdx, int32_t expectedTt, int pc) {
    if (nodeIdx >= (1u << 26)) return false;
    if (tbl.kind != RS_VREG || (tbl.valType != JV_TABLE && tbl.valType != JV_OPT_TABLE))
      return false;
    if (key.kind != RS_IMM_STR || key.ptr == NULL) return false;
    if (!IsRegMaterializedForDeopt(rb)) return false;
    ValType vt = ValTypeFromLuaTt(expectedTt, false);
    if (vt == JV_NONE) return false;
    if (!CheckAndSetVRegType(dst, vt)) return false;
    IROp iop{};
    iop.op = JOP_LUA_HINT_GET;
    iop.dst = (uint8_t)dst;
    iop.srcA = tbl.vreg;
    iop.ptrA = key.ptr; /* p->k rooted TString* */
    iop.u32A = nodeIdx * (uint32_t)sizeof(Node);
    iop.u32B = MinLsizenodeFor(nodeIdx);
    iop.u32C = (uint32_t)expectedTt;
    iop.indexIsList = (tbl.valType == JV_OPT_TABLE);
    iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
    if (!AddOp(iop)) return false;
    regs[dst] = {};
    regs[dst].kind = RS_VREG;
    regs[dst].valType = vt;
    regs[dst].vreg = (uint8_t)dst;
    regs[dst].originPc = (uint32_t)pc;
    return true;
  }

  bool EmitLuaTableHintSet (int ra, const RegAbs &tbl, const RegAbs &key, int rkc, const RegAbs &val,
                            uint32_t nodeIdx, int pc) {
    if (nodeIdx >= (1u << 26)) return false;
    if (tbl.kind != RS_VREG || (tbl.valType != JV_TABLE && tbl.valType != JV_OPT_TABLE))
      return false;
    if (key.kind != RS_IMM_STR || key.ptr == NULL) return false;
    if (val.valType != JV_I64 && val.valType != JV_F64 && val.valType != JV_BOOL)
      return false;
    if (!IsRegMaterializedForDeopt(ra) || !IsRegMaterializedForDeopt(rkc))
      return false;
    IROp iop{};
    iop.op = JOP_LUA_HINT_SET;
    iop.dst = 0xFF;
    iop.srcA = tbl.vreg;
    iop.ptrA = key.ptr;
    iop.u32A = nodeIdx * (uint32_t)sizeof(Node);
    iop.u32B = MinLsizenodeFor(nodeIdx);
    iop.indexIsList = (tbl.valType == JV_OPT_TABLE);
    if (val.valType == JV_I64) {
      iop.u32C = LUA_TNUMINT;
      if (val.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64 = val.immI64; }
      else iop.srcB = val.vreg;
    }
    else if (val.valType == JV_F64) {
      iop.u32C = LUA_TNUMFLT;
      if (val.kind == RS_IMM_F64) { iop.srcB = kVRegImm; iop.immF64 = val.immF64; }
      else iop.srcB = val.vreg;
    }
    else {
      iop.u32C = LUA_TBOOLEAN;
      if (val.kind == RS_IMM_BOOL) { iop.srcB = kVRegImm; iop.immI64 = val.immI64 ? 1 : 0; }
      else iop.srcB = val.vreg;
    }
    iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
    return AddOp(iop);
  }

  bool Build (int loopStartPc, int forLoopPc, int forBaseReg, LoopKind kind = LOOP_INT_FOR) {
    failOp = 63;
    const int loopEndPc = (kind == LOOP_IPAIRS || kind == LOOP_PAIRS) ? (forLoopPc - 1) : forLoopPc;
    /* Bounds-check PCs and maxstacksize BEFORE touching any fixed-size arrays! */
    if (p == NULL || loopStartPc < 0 || loopStartPc >= loopEndPc || forLoopPc >= p->sizecode)
      return Fail(63);
    if (loopEndPc - loopStartPc > kMaxLoopBytecodes)
      return Fail(63);
    int tempBase = forBaseReg + 4;
    uint8_t ipairsNvars = 0;
    int32_t ipairsValTt = LUA_TNIL;
    if (kind == LOOP_IPAIRS || kind == LOOP_PAIRS) {
      if (forLoopPc <= 0) return Fail(63);
      Instruction callInst = p->code[loopEndPc];
      if (GET_OPCODE(callInst) != OP_TFORCALL) return Fail(63);
      forBaseReg = GETARG_A(callInst);
      if (GETARG_A(p->code[forLoopPc]) != forBaseReg + 2) return Fail(63);
      int nv = GETARG_C(callInst);
      if (nv < 1 || nv > 2) return Fail(OP_TFORLOOP);
      ipairsNvars = (uint8_t)nv;
      tempBase = forBaseReg + 3 + nv;
    }
    if (forBaseReg < 0 || p->maxstacksize < tempBase || p->maxstacksize > kMaxVRegs - 5)
      return Fail(63);

    const uint32_t curEpoch = G(L)->zlua_ic_epoch;
    memset(ir, 0, sizeof(*ir));
    ir->code = p->code;
    ir->loopKind = kind;
    ir->ipairsNvars = ipairsNvars;
    ir->loopStartPc = loopStartPc;
    ir->loopEndPc = loopEndPc;
    ir->forLoopPc = forLoopPc;
    ir->forBaseReg = forBaseReg;
    ir->loopTempBase = tempBase;
    ir->maxLuaReg = p->maxstacksize;
    ir->numVRegs = ir->maxLuaReg;
    ir->compiledEpoch = curEpoch;
    for (int r = 0; r < ir->maxLuaReg; ++r)
      ir->vregIsLuaReg[r] = true;
    for (int i = 0; i < kMaxVRegs; ++i)
      regs[i] = {};
    for (int i = 0; i < 64; ++i) {
      upvalObjSlot[i] = -1;
      upvalObjMt[i] = NULL;
      upvalVecSlot[i] = -1;
      upvalTblPtr[i] = NULL;
      upvalScalarSlot[i] = -1;
    }
    curLiveMask = 0;
    entryLoadedMask = 0;
    writtenMask = 0;
    funcRefMask = 0;
    lastSideEffectPc = -1;
    lastDeoptPc = -1;
    hasAnyCall = false;
    hasTableWrites = false;
    for (int i = 0; i < kMaxLoopBytecodes; ++i) {
      pcMinUnmatDep[i] = 0xFFFFFFFFu;
      pcPreLiveMask[i] = 0;
      pcWriteMask[i] = 0;
      isPairedJmp[i] = false;
    }
    for (int i = 0; i < kMaxLoopBytecodes + 2; ++i) {
      isBranchTarget[i] = false;
      pcHasEdge[i] = false;
      pcInLive[i] = 0;
    }

    if (kind == LOOP_INT_FOR) {
      if (ttisinteger(base + forBaseReg) && ttisinteger(base + forBaseReg + 1) && ttisinteger(base + forBaseReg + 2)) {
        lua_Integer step = ivalue(base + forBaseReg + 2);
        if (step == 0) return Fail(OP_FORLOOP);
        ir->stepSign = (step > 0) ? 1 : -1;
      }
      else if (ttisfloat(base + forBaseReg) && ttisfloat(base + forBaseReg + 1) && ttisfloat(base + forBaseReg + 2)) {
        lua_Number step = fltvalue(base + forBaseReg + 2);
        if (!(step > 0.0 || step < 0.0)) return Fail(OP_FORLOOP); /* rejects 0.0 and NaN */
        ir->loopKind = LOOP_FLOAT_FOR;
        ir->stepSign = (step > 0.0) ? 1 : -1;
      }
      else {
        return Fail(OP_FORLOOP);
      }
    }
    else if (kind == LOOP_IPAIRS) {
      const TValue *fn = base + forBaseReg;
      const TValue *st = base + forBaseReg + 1;
      const TValue *ctrl = base + forBaseReg + 2;
      const TValue *iv = base + forBaseReg + 3;
      lua_CFunction aux = zlua_ipairsaux_fn();
      if (!ttislcf(fn) || fvalue(fn) != aux) return Fail(OP_TFORLOOP);
      if (!ttistable(st) || hvalue(st)->metatable != NULL) return Fail(OP_TFORLOOP);
      if (!ttisinteger(ctrl) || !ttisinteger(iv) || ivalue(ctrl) < 1 || ivalue(ctrl) != ivalue(iv))
        return Fail(OP_TFORLOOP);
      ir->ipairsAuxPtr = (const void *)(uintptr_t)aux;
      ir->stepSign = 1;
      if (ipairsNvars == 2) {
        const TValue *vv = base + forBaseReg + 4;
        ipairsValTt = rttype(vv);
        ValType vvt = ValTypeFromLuaTt(ipairsValTt, false);
        if (vvt == JV_NONE) return Fail(OP_TFORLOOP);
        ir->ipairsValTt = ipairsValTt;
        if (!CheckAndSetVRegType(forBaseReg + 4, vvt)) return Fail(OP_TFORLOOP);
        curLiveMask |= (1u << (forBaseReg + 4));
        entryLoadedMask |= (1u << (forBaseReg + 4));
        regs[forBaseReg + 4] = {};
        regs[forBaseReg + 4].kind = RS_VREG;
        regs[forBaseReg + 4].valType = vvt;
        regs[forBaseReg + 4].vreg = (uint8_t)(forBaseReg + 4);
      }
    }
    else if (kind == LOOP_PAIRS) {
      const TValue *fn = base + forBaseReg;
      const TValue *st = base + forBaseReg + 1;
      const TValue *ctrl = base + forBaseReg + 2;
      const ZLuaBaseFns *bf = zlua_base_fns();
      if (!ttislcf(fn) || fvalue(fn) != bf->fn_next) return Fail(OP_TFORLOOP);
      if (!ttistable(st)) return Fail(OP_TFORLOOP);
      const Table *h = hvalue(st);
      if (h->metatable != NULL || h->sizearray != 0 || isdummy(h) ||
          (h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH))
        return Fail(OP_TFORLOOP);
      if (ttisnil(ctrl)) return Fail(OP_TFORLOOP);
      ir->ipairsAuxPtr = (const void *)(uintptr_t)bf->fn_next;
      ir->stepSign = 1;
      if (ipairsNvars == 2) {
        const TValue *vv = base + forBaseReg + 4;
        ipairsValTt = rttype(vv);
        ValType vvt = ValTypeFromLuaTt(ipairsValTt, false);
        if (vvt == JV_NONE) return Fail(OP_TFORLOOP);
        ir->ipairsValTt = ipairsValTt;
        if (!CheckAndSetVRegType(forBaseReg + 4, vvt)) return Fail(OP_TFORLOOP);
        curLiveMask |= (1u << (forBaseReg + 4));
        entryLoadedMask |= (1u << (forBaseReg + 4));
        regs[forBaseReg + 4] = {};
        regs[forBaseReg + 4].kind = RS_VREG;
        regs[forBaseReg + 4].valType = vvt;
        regs[forBaseReg + 4].vreg = (uint8_t)(forBaseReg + 4);
      }
    }

    /* Pre-scan: validate supported opcodes, forward-only branches, and inner-closure upvalue safety. */
    uint32_t preWriteMask = 0;
    bool hasBranch = false;
    for (int pc = loopStartPc; pc < loopEndPc; ++pc) {
      if (isPairedJmp[pc - loopStartPc]) continue;
      Instruction inst = p->code[pc];
      OpCode op = GET_OPCODE(inst);
      int a = GETARG_A(inst);
      switch (op) {
        case OP_MOVE: case OP_LOADK: case OP_GETUPVAL:
        case OP_GETTABUP: case OP_GETTABLE:
        case OP_ADD: case OP_SUB: case OP_MUL: case OP_DIV: case OP_IDIV: case OP_MOD: case OP_UNM:
        case OP_BAND: case OP_BOR: case OP_BXOR: case OP_SHL: case OP_SHR: case OP_BNOT:
        case OP_NOT:
          if (a < 32) preWriteMask |= (1u << a);
          break;
        case OP_LOADBOOL:
          if (a < 32) preWriteMask |= (1u << a);
          if (GETARG_C(inst) != 0) {
            int tgt = pc + 2;
            if (tgt > loopEndPc) return Fail(OP_LOADBOOL);
            isBranchTarget[tgt - loopStartPc] = true;
            hasBranch = true;
          }
          break;
        case OP_LOADNIL: {
          int b = GETARG_B(inst);
          if (a + b >= ir->maxLuaReg) return Fail(OP_LOADNIL);
          for (int r = a; r <= a + b; ++r)
            if (r < 32) preWriteMask |= (1u << r);
          break;
        }
        case OP_SELF:
          if (a < 32) preWriteMask |= (1u << a);
          if (a + 1 < 32) preWriteMask |= (1u << (a + 1));
          break;
        case OP_SETTABUP: case OP_SETTABLE:
          hasTableWrites = true;
          break;
        case OP_CALL:
          hasAnyCall = true;
          if (GETARG_B(inst) == 0) return Fail(OP_CALL);
          if (GETARG_C(inst) < 1 || GETARG_C(inst) > 2) return Fail(OP_CALL);
          if (GETARG_C(inst) == 2 && a < 32) preWriteMask |= (1u << a);
          break;
        case OP_JMP: {
          if (GETARG_A(inst) != 0) return Fail(OP_JMP); /* rejects open-upval close */
          int raw = (pc + 1) + GETARG_sBx(inst);
          int tgt = raw;
          if (ir->loopKind == LOOP_IPAIRS || ir->loopKind == LOOP_PAIRS) {
            if (raw == forLoopPc + 1) tgt = loopEndPc + 1; /* normalize ipairs break -> lblBreakExit */
            else if (raw == loopEndPc + 1) return Fail(OP_JMP); /* cannot jump straight onto OP_TFORLOOP */
          }
          if (tgt <= pc || tgt > loopEndPc + 1) return Fail(OP_JMP);
          isBranchTarget[tgt - loopStartPc] = true;
          hasBranch = true;
          break;
        }
        case OP_EQ: case OP_LT: case OP_LE: case OP_TEST: case OP_TESTSET: {
          if (op == OP_TESTSET && a < 32) preWriteMask |= (1u << a);
          if (pc + 1 >= loopEndPc) return Fail(op);
          Instruction jInst = p->code[pc + 1];
          if (GET_OPCODE(jInst) != OP_JMP || GETARG_A(jInst) != 0) return Fail(op);
          int raw = (pc + 2) + GETARG_sBx(jInst);
          int tgt = raw;
          if (ir->loopKind == LOOP_IPAIRS || ir->loopKind == LOOP_PAIRS) {
            if (raw == forLoopPc + 1) tgt = loopEndPc + 1;
            else if (raw == loopEndPc + 1) return Fail(op);
          }
          if (tgt <= pc + 1 || tgt > loopEndPc + 1) return Fail(op);
          isPairedJmp[pc + 1 - loopStartPc] = true;
          isBranchTarget[tgt - loopStartPc] = true;
          if (op == OP_TESTSET) {
            if (pc + 2 > loopEndPc) return Fail(op);
            isBranchTarget[(pc + 2) - loopStartPc] = true;
          }
          hasBranch = true;
          break;
        }
        default:
          permanentFail = true;
          return Fail(op);
      }
    }
    /* Reject if any branch target lands inside a paired OP_JMP slot. */
    for (int i = 0; i < loopEndPc - loopStartPc; ++i) {
      if (isBranchTarget[i] && isPairedJmp[i]) return Fail(OP_JMP);
    }
    ir->hasBranch = hasBranch;
    /* Reject if any inner proto captures a register written inside this loop
    ** (or ANY outer local if the loop invokes C# calls that could invoke closures). */
    for (int pi = 0; pi < p->sizep; ++pi) {
      const Proto *sub = p->p[pi];
      for (int ui = 0; ui < sub->sizeupvalues; ++ui) {
        if (sub->upvalues[ui].instack && sub->upvalues[ui].idx < 32) {
          uint32_t bit = 1u << sub->upvalues[ui].idx;
          if ((preWriteMask & bit) != 0)
            return Fail(63);
          if (hasAnyCall && sub->upvalues[ui].idx < forBaseReg)
            return Fail(63);
        }
      }
    }
    /* Reject if loop overwrites its own control variables OR loop index/value slots. */
    const uint32_t ctrlMask = ((1u << (tempBase - forBaseReg)) - 1u) << forBaseReg;
    if ((preWriteMask & ctrlMask) != 0)
      return Fail(63);

    /* Pre-load any outer local (r < forBaseReg) that is written in the loop so even iteration-1 deopt is 100% sound. */
    for (int r = 0; r < forBaseReg; ++r) {
      if ((preWriteMask & (1u << r)) != 0) {
        if (!EnsureLuaRegLoaded(r))
          return Fail(63);
        if (regs[r].kind != RS_VREG || regs[r].valType == JV_PTR)
          return Fail(63);
      }
    }

    /* Main single-pass IR lowering over [loopStartPc .. loopEndPc - 1]. */
    bool fallthrough = true;
    for (int pc = loopStartPc; pc < loopEndPc; ++pc) {
      const int pcOff = pc - loopStartPc;
      if (isPairedJmp[pcOff]) continue;

      if (pc == loopStartPc) {
        pcHasEdge[0] = true;
        pcInLive[0] = curLiveMask;
      }
      else if (fallthrough) {
        PropagateEdge(pc, curLiveMask);
      }
      if (!pcHasEdge[pcOff]) {
        /* Skip dead instructions after an unconditional / constant-folded jump until the next reachable target. */
        fallthrough = false;
        continue;
      }
      fallthrough = true;

      if (isBranchTarget[pcOff]) {
        curLiveMask = pcInLive[pcOff] | entryLoadedMask;
        /* Refresh register abstract state at join point: only registers live on ALL paths remain RS_VREG. */
        for (int r = 0; r < ir->maxLuaReg; ++r) {
          if (r == forBaseReg + 3) {
            regs[r] = {};
            regs[r].kind = RS_VREG;
            regs[r].valType = (ir->loopKind == LOOP_FLOAT_FOR) ? JV_F64 : JV_I64;
            regs[r].vreg = kVRegLoopIdx;
          }
          else if ((curLiveMask & (1u << r)) != 0) {
            const void *savedPtr = ((preWriteMask & (1u << r)) == 0) ? regs[r].ptr : NULL;
            const int32_t savedTt = ir->vregFullTt[r];
            regs[r] = {};
            regs[r].kind = RS_VREG;
            regs[r].valType = ir->vregType[r];
            regs[r].vreg = (uint8_t)r;
            regs[r].fullTt = savedTt;
            regs[r].ptr = savedPtr;
            regs[r].originPc = (r < forBaseReg) ? 0u : (uint32_t)pc;
          }
          else if (r >= ir->forBaseReg || (preWriteMask & (1u << r)) != 0 || regs[r].literal != NULL) {
            regs[r] = {};
          }
        }
        IROp lblOp{};
        lblOp.op = JOP_PC_LABEL;
        lblOp.dst = 0xFF;
        lblOp.u32A = (uint32_t)pc;
        lblOp.luaPc = lblOp.deoptRestartPc = (uint32_t)pc;
        if (!AddOp(lblOp)) return Fail(63);
      }

      pcPreLiveMask[pcOff] = curLiveMask;
      Instruction inst = p->code[pc];
      OpCode op = GET_OPCODE(inst);
      int a = GETARG_A(inst);
      const ZLuaICSlot *ic = icTab + pc;
      const bool hasDstReg = (op != OP_JMP && op != OP_EQ && op != OP_LT && op != OP_LE &&
                              op != OP_SETTABUP && op != OP_SETTABLE && op != OP_TEST);
      if (hasDstReg && (a < 0 || a >= ir->maxLuaReg || !CheckNotFuncRef(a)))
        return Fail(op);

      if (op == OP_MOVE) {
        int b = GETARG_B(inst);
        if (!EnsureLuaRegLoaded(b)) return Fail(op);
        NoteRegReadAtPc(pc, b);
        const RegAbs src = regs[b];
        if (src.kind == RS_IMM_I64 || src.kind == RS_IMM_F64 || src.kind == RS_IMM_BOOL) {
          if (a < forBaseReg || hasBranch) {
            IROp iop{};
            iop.dst = (uint8_t)a;
            iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
            if (src.kind == RS_IMM_I64) {
              if (!CheckAndSetVRegType(a, JV_I64)) return Fail(op);
              iop.op = JOP_LOAD_IMM_I64; iop.immI64 = src.immI64;
            }
            else if (src.kind == RS_IMM_F64) {
              if (!CheckAndSetVRegType(a, JV_F64)) return Fail(op);
              iop.op = JOP_LOAD_IMM_F64; iop.immF64 = src.immF64;
            }
            else {
              if (!CheckAndSetVRegType(a, JV_BOOL)) return Fail(op);
              iop.op = JOP_LOAD_IMM_BOOL; iop.immI64 = src.immI64 ? 1 : 0;
            }
            if (!AddOp(iop)) return Fail(op);
            regs[a] = {};
            regs[a].kind = RS_VREG;
            regs[a].valType = ir->vregType[a];
            regs[a].vreg = (uint8_t)a;
            regs[a].originPc = (uint32_t)pc;
          }
          else {
            regs[a] = src;
            if (IsRegMaterializedForDeopt(b))
              regs[a].originPc = (uint32_t)pc;
          }
          continue;
        }
        if (src.kind == RS_IMM_NIL && (a < forBaseReg || hasBranch || ir->vregType[a] == JV_OPT_TABLE)) {
          if (!CheckAndSetVRegType(a, JV_OPT_TABLE)) return Fail(op);
          IROp iop{};
          iop.op = JOP_LOAD_IMM_I64;
          iop.dst = (uint8_t)a;
          iop.immI64 = 0;
          iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
          if (!AddOp(iop)) return Fail(op);
          regs[a] = {};
          regs[a].kind = RS_VREG;
          regs[a].valType = JV_OPT_TABLE;
          regs[a].vreg = (uint8_t)a;
          regs[a].originPc = (uint32_t)pc;
          continue;
        }
        if (src.kind == RS_REG_FUNC_REF || src.kind == RS_CONST_TABLE || src.kind == RS_CONST_CCLOSURE ||
            src.kind == RS_IMM_STR || src.kind == RS_IMM_NIL) {
          if (a < forBaseReg)
            return Fail(op);
          regs[a] = src;
          if (IsRegMaterializedForDeopt(b))
            regs[a].originPc = (uint32_t)pc;
          continue;
        }
        if (src.kind == RS_VREG) {
          if (src.valType == JV_PTR) {
            if (a < forBaseReg)
              return Fail(op);
            if (src.vreg < ir->maxLuaReg && (preWriteMask & (1u << src.vreg)) != 0)
              return Fail(op);
            regs[a] = src;
            if (IsRegMaterializedForDeopt(b))
              regs[a].originPc = (uint32_t)pc;
            continue;
          }
          IROp iop{};
          iop.dst = (uint8_t)a;
          iop.srcA = src.vreg;
          iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
          if (src.valType == JV_I64) {
            if (!CheckAndSetVRegType(a, JV_I64)) return Fail(op);
            iop.op = JOP_MOVE_I64;
          }
          else if (src.valType == JV_F64) {
            if (!CheckAndSetVRegType(a, JV_F64)) return Fail(op);
            iop.op = JOP_MOVE_F64;
          }
          else if (src.valType == JV_BOOL) {
            if (!CheckAndSetVRegType(a, JV_BOOL)) return Fail(op);
            iop.op = JOP_MOVE_BOOL;
          }
          else if (src.valType == JV_TABLE || src.valType == JV_OPT_TABLE) {
            ValType dstVt = (ir->vregType[a] == JV_OPT_TABLE) ? JV_OPT_TABLE : src.valType;
            if (!CheckAndSetVRegType(a, dstVt)) return Fail(op);
            iop.op = JOP_MOVE_TABLE;
          }
          else if (src.valType == JV_ZVEC3) {
            if (!CheckAndSetVRegType(a, JV_ZVEC3, src.fullTt)) return Fail(op);
            iop.op = JOP_MOVE_ZVEC3;
          }
          else return Fail(op);
          if (!AddOp(iop)) return Fail(op);
          regs[a] = {};
          regs[a].kind = RS_VREG;
          regs[a].valType = ir->vregType[a];
          regs[a].vreg = (uint8_t)a;
          regs[a].fullTt = ir->vregFullTt[a];
          regs[a].ptr = src.ptr;
          regs[a].originPc = (uint32_t)pc;
          continue;
        }
        return Fail(op);
      }

      if (op == OP_LOADK) {
        int bx = GETARG_Bx(inst);
        if (bx < 0 || bx >= p->sizek) return Fail(op);
        const TValue *kv = k + bx;
        if (!DecodeConstant(kv, regs[a])) return Fail(op);
        regs[a].originPc = (uint32_t)pc;
        const bool nilAsOptTable = (regs[a].kind == RS_IMM_NIL) &&
            (a < forBaseReg || (hasBranch && (preWriteMask & (1u << a)) != 0) || ir->vregType[a] == JV_OPT_TABLE);
        const bool mustMaterialize = (a < forBaseReg) || nilAsOptTable ||
            (hasBranch && (regs[a].kind == RS_IMM_I64 || regs[a].kind == RS_IMM_F64 || regs[a].kind == RS_IMM_BOOL));
        if (!mustMaterialize && a >= forBaseReg) regs[a].literal = kv;
        if (mustMaterialize) {
          IROp iop{};
          iop.dst = (uint8_t)a;
          iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
          if (regs[a].kind == RS_IMM_I64) {
            if (!CheckAndSetVRegType(a, JV_I64)) return Fail(op);
            iop.op = JOP_LOAD_IMM_I64; iop.immI64 = regs[a].immI64;
          }
          else if (regs[a].kind == RS_IMM_F64) {
            if (!CheckAndSetVRegType(a, JV_F64)) return Fail(op);
            iop.op = JOP_LOAD_IMM_F64; iop.immF64 = regs[a].immF64;
          }
          else if (regs[a].kind == RS_IMM_BOOL) {
            if (!CheckAndSetVRegType(a, JV_BOOL)) return Fail(op);
            iop.op = JOP_LOAD_IMM_BOOL; iop.immI64 = regs[a].immI64 ? 1 : 0;
          }
          else if (nilAsOptTable) {
            if (!CheckAndSetVRegType(a, JV_OPT_TABLE)) return Fail(op);
            iop.op = JOP_LOAD_IMM_I64; iop.immI64 = 0;
            regs[a].valType = JV_OPT_TABLE;
          }
          else return Fail(op);
          if (!AddOp(iop)) return Fail(op);
          regs[a].kind = RS_VREG;
          regs[a].vreg = (uint8_t)a;
          regs[a].literal = NULL;
        }
        continue;
      }

      if (op == OP_LOADBOOL) {
        int bVal = GETARG_B(inst) ? 1 : 0;
        int skip = GETARG_C(inst);
        if (!CheckAndSetVRegType(a, JV_BOOL)) return Fail(op);
        IROp iop{};
        iop.op = JOP_LOAD_IMM_BOOL;
        iop.dst = (uint8_t)a;
        iop.immI64 = bVal;
        iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
        if (!AddOp(iop)) return Fail(op);
        regs[a] = {};
        regs[a].kind = RS_VREG;
        regs[a].valType = JV_BOOL;
        regs[a].vreg = (uint8_t)a;
        regs[a].originPc = (uint32_t)pc;
        if (skip != 0) {
          IROp j{};
          j.op = JOP_JMP;
          j.dst = 0xFF;
          j.u32A = (uint32_t)(pc + 2);
          j.luaPc = j.deoptRestartPc = (uint32_t)pc;
          if (!AddOp(j)) return Fail(op);
          PropagateEdge(pc + 2, curLiveMask);
          fallthrough = false;
        }
        continue;
      }

      if (op == OP_LOADNIL) {
        int b = GETARG_B(inst);
        for (int r = a; r <= a + b; ++r) {
          if (!CheckNotFuncRef(r)) return Fail(op);
          if (!CheckAndSetVRegType(r, JV_OPT_TABLE)) return Fail(op);
          IROp iop{};
          iop.op = JOP_LOAD_IMM_I64; /* 0 == NULL == nil in JV_OPT_TABLE */
          iop.dst = (uint8_t)r;
          iop.immI64 = 0;
          iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
          if (!AddOp(iop)) return Fail(op);
          regs[r] = {};
          regs[r].kind = RS_VREG;
          regs[r].valType = JV_OPT_TABLE;
          regs[r].vreg = (uint8_t)r;
          regs[r].originPc = (uint32_t)pc;
        }
        continue;
      }

      if (op == OP_NOT) {
        int b = GETARG_B(inst);
        if (!EnsureLuaRegLoaded(b)) return Fail(op);
        NoteRegReadAtPc(pc, b);
        const RegAbs src = regs[b];
        if (!CheckAndSetVRegType(a, JV_BOOL)) return Fail(op);
        IROp iop{};
        iop.dst = (uint8_t)a;
        iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
        if (src.kind == RS_VREG && (src.valType == JV_BOOL || src.valType == JV_OPT_TABLE)) {
          iop.op = JOP_NOT_VAL;
          iop.srcA = src.vreg;
        }
        else if (src.kind == RS_IMM_BOOL) {
          iop.op = JOP_LOAD_IMM_BOOL;
          iop.immI64 = src.immI64 ? 0 : 1;
        }
        else if (src.kind == RS_IMM_NIL) {
          iop.op = JOP_LOAD_IMM_BOOL;
          iop.immI64 = 1;
        }
        else if (src.valType == JV_I64 || src.valType == JV_F64 || src.valType == JV_TABLE ||
                 src.valType == JV_PTR || src.valType == JV_ZVEC3) {
          iop.op = JOP_LOAD_IMM_BOOL;
          iop.immI64 = 0;
        }
        else return Fail(op);
        if (!AddOp(iop)) return Fail(op);
        regs[a] = {};
        regs[a].kind = RS_VREG;
        regs[a].valType = JV_BOOL;
        regs[a].vreg = (uint8_t)a;
        regs[a].originPc = (uint32_t)pc;
        continue;
      }

      if (op == OP_JMP) {
        int tgt = (pc + 1) + GETARG_sBx(inst);
        if ((ir->loopKind == LOOP_IPAIRS || ir->loopKind == LOOP_PAIRS) && tgt == forLoopPc + 1) tgt = loopEndPc + 1;
        IROp j{};
        j.op = JOP_JMP;
        j.dst = 0xFF;
        j.u32A = (uint32_t)tgt;
        j.luaPc = j.deoptRestartPc = (uint32_t)pc;
        if (!AddOp(j)) return Fail(op);
        PropagateEdge(tgt, curLiveMask);
        fallthrough = false;
        continue;
      }

      if (op == OP_EQ || op == OP_LT || op == OP_LE) {
        Instruction jInst = p->code[pc + 1];
        int tgt = (pc + 2) + GETARG_sBx(jInst);
        if ((ir->loopKind == LOOP_IPAIRS || ir->loopKind == LOOP_PAIRS) && tgt == forLoopPc + 1) tgt = loopEndPc + 1;
        if (!EmitCompareJump(inst, pc, tgt)) return Fail(op);
        if (ir->numOps > 0 && ir->ops[ir->numOps - 1].op == JOP_JMP && ir->ops[ir->numOps - 1].luaPc == (uint32_t)pc)
          fallthrough = false;
        continue;
      }

      if (op == OP_TEST || op == OP_TESTSET) {
        Instruction jInst = p->code[pc + 1];
        int tgt = (pc + 2) + GETARG_sBx(jInst);
        if ((ir->loopKind == LOOP_IPAIRS || ir->loopKind == LOOP_PAIRS) && tgt == forLoopPc + 1) tgt = loopEndPc + 1;
        const int testReg = (op == OP_TESTSET) ? GETARG_B(inst) : a;
        const int cFlag = GETARG_C(inst); /* lvm.cpp: if (C ? isfalse : !isfalse) skip; else jump! */
        if (!EnsureLuaRegLoaded(testReg)) return Fail(op);
        NoteRegReadAtPc(pc, testReg);
        const RegAbs val = regs[testReg];
        const bool jumpIfTruthy = (cFlag != 0);

        if (op == OP_TEST) {
          if (val.kind == RS_VREG && (val.valType == JV_BOOL || val.valType == JV_OPT_TABLE)) {
            IROp j{};
            j.op = JOP_TEST_NZ_JMP;
            j.dst = 0xFF;
            j.srcA = val.vreg;
            j.u32A = (uint32_t)tgt;
            j.u32B = jumpIfTruthy ? 1u : 0u;
            j.luaPc = j.deoptRestartPc = (uint32_t)pc;
            if (!AddOp(j)) return Fail(op);
            PropagateEdge(tgt, curLiveMask);
          }
          else if (val.kind == RS_IMM_BOOL || val.kind == RS_IMM_NIL ||
                   val.valType == JV_I64 || val.valType == JV_F64 || val.valType == JV_TABLE ||
                   val.valType == JV_PTR || val.valType == JV_ZVEC3) {
            bool isTruthy = (val.kind == RS_IMM_NIL) ? false :
                            (val.kind == RS_IMM_BOOL ? (val.immI64 != 0) : true);
            if (isTruthy == jumpIfTruthy) {
              IROp j{};
              j.op = JOP_JMP;
              j.dst = 0xFF;
              j.u32A = (uint32_t)tgt;
              j.luaPc = j.deoptRestartPc = (uint32_t)pc;
              if (!AddOp(j)) return Fail(op);
              PropagateEdge(tgt, curLiveMask);
              fallthrough = false;
            }
          }
          else return Fail(op);
          continue;
        }

        /* OP_TESTSET: if (val truthiness != jumpIfTruthy) goto pc+2; else { R(a) = R(b); goto tgt; } */
        if (val.kind != RS_VREG || (val.valType != JV_BOOL && val.valType != JV_OPT_TABLE))
          return Fail(op);
        IROp skipJ{};
        skipJ.op = JOP_TEST_NZ_JMP;
        skipJ.dst = 0xFF;
        skipJ.srcA = val.vreg;
        skipJ.u32A = (uint32_t)(pc + 2);
        skipJ.u32B = jumpIfTruthy ? 0u : 1u; /* invert: jump to pc+2 when NOT taking OP_JMP */
        skipJ.luaPc = skipJ.deoptRestartPc = (uint32_t)pc;
        if (!AddOp(skipJ)) return Fail(op);
        PropagateEdge(pc + 2, curLiveMask);

        ValType mvType = (val.valType == JV_BOOL) ? JV_BOOL : JV_OPT_TABLE;
        if (!CheckAndSetVRegType(a, mvType)) return Fail(op);
        IROp mv{};
        mv.op = (mvType == JV_BOOL) ? JOP_MOVE_BOOL : JOP_MOVE_TABLE;
        mv.dst = (uint8_t)a;
        mv.srcA = val.vreg;
        mv.luaPc = mv.deoptRestartPc = (uint32_t)pc;
        if (!AddOp(mv)) return Fail(op);

        IROp takeJ{};
        takeJ.op = JOP_JMP;
        takeJ.dst = 0xFF;
        takeJ.u32A = (uint32_t)tgt;
        takeJ.luaPc = takeJ.deoptRestartPc = (uint32_t)pc;
        if (!AddOp(takeJ)) return Fail(op);
        PropagateEdge(tgt, curLiveMask);
        fallthrough = false;
        continue;
      }

      if (op == OP_GETUPVAL) {
        int uvIdx = GETARG_B(inst);
        if (uvIdx < 0 || uvIdx >= cl->p->sizeupvalues || uvIdx >= 64) return Fail(op);
        const TValue *uv = cl->upvals[uvIdx]->v;
        regs[a] = {};
        regs[a].originPc = (uint32_t)pc;
        if (ttisfulluserdata(uv) && uvalue(uv)->metatable != NULL) {
          if (a < forBaseReg) return Fail(op);
          int v = HoistUpvalObj(uvIdx, uvalue(uv)->metatable);
          if (v < 0) return Fail(op);
          regs[a].kind = RS_VREG;
          regs[a].valType = JV_PTR;
          regs[a].vreg = (uint8_t)v;
          regs[a].ptr = uvalue(uv)->metatable;
          continue;
        }
#if ZLUA_VM_INLINE_VEC
        if (ttis_zvec3(uv)) {
          int v = HoistUpvalVec3(uvIdx);
          if (v < 0) return Fail(op);
          if (a < forBaseReg || hasBranch) {
            if (!CheckAndSetVRegType(a, JV_ZVEC3, rttype(uv))) return Fail(op);
            IROp iop{};
            iop.op = JOP_MOVE_ZVEC3;
            iop.dst = (uint8_t)a;
            iop.srcA = (uint8_t)v;
            iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
            if (!AddOp(iop)) return Fail(op);
            regs[a].kind = RS_VREG;
            regs[a].valType = JV_ZVEC3;
            regs[a].vreg = (uint8_t)a;
            regs[a].fullTt = rttype(uv);
          }
          else {
            regs[a].kind = RS_VREG;
            regs[a].valType = JV_ZVEC3;
            regs[a].vreg = (uint8_t)v;
            regs[a].fullTt = rttype(uv);
          }
          continue;
        }
#endif
        if (ttistable(uv)) {
          if (!hasAnyCall && hvalue(uv)->zlua_mt_kind == 0 &&
              (hvalue(uv)->metatable == NULL || !zlua_ic_dispatchable(hvalue(uv)->metatable))) {
            int v = HoistUpvalScalarOrTable(uvIdx);
            if (v >= 0) {
              if (!CheckAndSetVRegType(a, JV_TABLE)) return Fail(op);
              IROp iop{};
              iop.op = JOP_MOVE_TABLE;
              iop.dst = (uint8_t)a;
              iop.srcA = (uint8_t)v;
              iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
              if (!AddOp(iop)) return Fail(op);
              regs[a].kind = RS_VREG;
              regs[a].valType = JV_TABLE;
              regs[a].vreg = (uint8_t)a;
              regs[a].ptr = hvalue(uv);
              continue;
            }
          }
          if (a < forBaseReg) return Fail(op);
          if (!GuardUpvalTable(uvIdx, hvalue(uv))) return Fail(op);
          regs[a].kind = RS_CONST_TABLE;
          regs[a].ptr = hvalue(uv);
          continue;
        }
        if (!hasAnyCall && (ttisinteger(uv) || ttisfloat(uv) || ttisboolean(uv))) {
          int v = HoistUpvalScalarOrTable(uvIdx);
          if (v < 0) return Fail(op);
          ValType vt = ir->vregType[v];
          if (!CheckAndSetVRegType(a, vt)) return Fail(op);
          IROp iop{};
          iop.op = (vt == JV_I64) ? JOP_MOVE_I64 : (vt == JV_F64 ? JOP_MOVE_F64 : JOP_MOVE_BOOL);
          iop.dst = (uint8_t)a;
          iop.srcA = (uint8_t)v;
          iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
          if (!AddOp(iop)) return Fail(op);
          regs[a].kind = RS_VREG;
          regs[a].valType = vt;
          regs[a].vreg = (uint8_t)a;
          continue;
        }
        return Fail(op);
      }

      if (op == OP_GETTABUP) {
        int uvIdx = GETARG_B(inst);
        if (uvIdx < 0 || uvIdx >= 64 || uvIdx >= cl->p->sizeupvalues)
          return Fail(op);
        RegAbs key;
        if (!ResolveRK(GETARG_C(inst), key)) return Fail(op);
        NoteRegReadAtPc(pc, GETARG_C(inst));

        /* Pure Lua upvalue dense array u[i] read (OP_GETTABUP leaves ic empty on integer keys). */
        const TValue *uv0 = cl->upvals[uvIdx]->v;
        if (ttistable(uv0) && hvalue(uv0)->zlua_mt_kind == 0 &&
            (hvalue(uv0)->metatable == NULL || !zlua_ic_dispatchable(hvalue(uv0)->metatable)) &&
            key.valType == JV_I64 && !hasAnyCall) {
          int tv = HoistUpvalScalarOrTable(uvIdx);
          if (tv >= 0) {
            RegAbs utbl{};
            utbl.kind = RS_VREG;
            utbl.valType = JV_TABLE;
            utbl.vreg = (uint8_t)tv;
            utbl.ptr = hvalue(uv0);
            if (!EmitLuaArrGet(a, ir->forBaseReg, utbl, GETARG_C(inst), key, ic, pc))
              return Fail(op);
            continue;
          }
        }

        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return Fail(op);

        if (ic->kind == ZLUA_IC_LUA_TABLE_SLOT) {
          /* Verify table identity AND shape_ver BEFORE dereferencing ic->ptrB (prevents UAF after rehash!). */
          const TValue *uv = cl->upvals[uvIdx]->v;
          if (!ttistable(uv) || hvalue(uv) != (const Table *)ic->ptrA)
            return Fail(op);
          if (hvalue(uv)->zlua_shape_ver != ic->u32A)
            return Fail(op);
          const TValue *sv = (const TValue *)ic->ptrB;
          if (ttisCclosure(sv) && (clCvalue(sv)->xzMethod || clCvalue(sv)->xzInvoke)) {
            if (a < forBaseReg) return Fail(op);
            if (!GuardUpvalTable(uvIdx, ic->ptrA) || !GuardTableShape(hvalue(uv), ic->u32A))
              return Fail(op);
            hvalue(uv)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;
            regs[a] = {};
            regs[a].kind = RS_CONST_CCLOSURE;
            regs[a].ptr = clCvalue(sv);
            regs[a].originPc = (uint32_t)pc;
            continue;
          }
          if (ttislcf(sv)) {
            const ZLuaMathFns *mf = zlua_math_fns();
            const ZLuaBaseFns *bf = zlua_base_fns();
            lua_CFunction cf = fvalue(sv);
            if (cf == mf->fn_floor || cf == mf->fn_abs || cf == mf->fn_sqrt ||
                cf == mf->fn_min || cf == mf->fn_max ||
                cf == bf->fn_type || cf == bf->fn_rawget) {
              if (a < forBaseReg) return Fail(op);
              if (!GuardUpvalTable(uvIdx, ic->ptrA) || !GuardTableShape(hvalue(uv), ic->u32A))
                return Fail(op);
              hvalue(uv)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;
              regs[a] = {};
              regs[a].kind = RS_CONST_CCLOSURE;
              regs[a].ptr = (const void *)(uintptr_t)cf;
              regs[a].fullTt = 1;
              regs[a].originPc = (uint32_t)pc;
              continue;
            }
          }
          if (ttistable(sv)) {
            if (a < forBaseReg) return Fail(op);
            EntryGuard g{};
            g.kind = JG_UPVAL_TABLE_CHAIN;
            g.vreg = 0xFF;
            g.luaRegOrUv = (uint8_t)uvIdx;
            g.u32A = ic->u32A; /* expected shape_ver */
            g.ptrA = ic->ptrA; /* expected Table* */
            g.ptrB = ic->ptrB; /* slot TValue* */
            g.ptrC = hvalue(sv);
            if (!AddGuard(g)) return Fail(op);
            hvalue(uv)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;
            hvalue(sv)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
            regs[a] = {};
            regs[a].kind = RS_CONST_TABLE;
            regs[a].ptr = hvalue(sv);
            regs[a].originPc = (uint32_t)pc;
            continue;
          }
          ValType svt = ValTypeFromLuaTt(rttype(sv), false);
          if (svt != JV_NONE) {
            if (!GuardUpvalTable(uvIdx, ic->ptrA) || !GuardTableShape(hvalue(uv), ic->u32A))
              return Fail(op);
            hvalue(uv)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
            if (!CheckAndSetVRegType(a, svt)) return Fail(op);
            IROp iop{};
            iop.op = JOP_LUA_SLOT_GET;
            iop.dst = (uint8_t)a;
            iop.ptrA = sv;
            iop.ptrB = ic->ptrA;
            iop.u32A = (uint32_t)rttype(sv);
            iop.u32B = (hasTableWrites || hasAnyCall) ? 1u : 0u;
            iop.u32C = ic->u32A;
            iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
            if (!AddOp(iop)) return Fail(op);
            regs[a] = {};
            regs[a].kind = RS_VREG;
            regs[a].valType = svt;
            regs[a].vreg = (uint8_t)a;
            regs[a].originPc = (uint32_t)pc;
            continue;
          }
          return Fail(op);
        }
        if (ic->kind >= ZLUA_IC_STATIC_FIELD_I32 && ic->kind <= ZLUA_IC_STATIC_FIELD_F64) {
          const Table *ht = (const Table *)ic->ptrA;
          if (!GuardUpvalTable(uvIdx, ic->ptrA)) return Fail(op);
          if (!GuardTableShape(ht, ic->u32A)) return Fail(op);
          if (!EmitStaticFieldGet(a, ic, pc)) return Fail(op);
          continue;
        }
        if (ic->kind == ZLUA_IC_STATIC_METHOD) {
          if (a < forBaseReg) return Fail(op);
          const Table *ht = (const Table *)ic->ptrA;
          if (ht == NULL || ht->metatable == NULL || ht->metatable->zlua_mt_kind == 0)
            return Fail(op);
          if (!GuardUpvalTable(uvIdx, ic->ptrA)) return Fail(op);
          if (!GuardTableShape(ht, ic->u32A)) return Fail(op);
          const TValue *mtIdx = zlua_mt_index(G(L), ht->metatable);
          if (!ttistable(mtIdx) || !GuardTableShape(hvalue(mtIdx), ic->u32B)) return Fail(op);
          const TValue *sv = (const TValue *)ic->ptrB;
          if (!ttisCclosure(sv)) return Fail(op);
          regs[a] = {};
          regs[a].kind = RS_CONST_CCLOSURE;
          regs[a].ptr = clCvalue(sv);
          regs[a].originPc = (uint32_t)pc;
          continue;
        }
        if ((ic->kind >= ZLUA_IC_OBJ_FIELD_I32 && ic->kind <= ZLUA_IC_OBJ_FIELD_F64) ||
            ic->kind == ZLUA_IC_OBJ_FIELD_ZVEC3) {
          int objVReg = HoistUpvalObj(uvIdx, ic->ptrA, ic->ptrF);
          if (objVReg < 0) return Fail(op);
          if (!EmitFieldGetFromObj(a, objVReg, ic, pc)) return Fail(op);
          continue;
        }
        ZLuaIndexLayout layout;
        if (zlua_ic_index_layout(ic, 0, &layout)) {
          if (!IsRegMaterializedForDeopt(GETARG_C(inst)))
            return Fail(op);
          int objVReg = HoistUpvalObj(uvIdx, ic->ptrA, ic->ptrF);
          if (objVReg < 0) return Fail(op);
          if (!EmitIndex(a, objVReg, ic, layout, key, NULL, pc)) return Fail(op);
          continue;
        }
        return Fail(op);
      }

      if (op == OP_GETTABLE) {
        int rb = GETARG_B(inst);
        if (!EnsureLuaRegLoaded(rb)) return Fail(op);
        const RegAbs tbl = regs[rb];
        RegAbs key;
        if (!ResolveRK(GETARG_C(inst), key)) return Fail(op);
        NoteRegReadAtPc(pc, rb);
        NoteRegReadAtPc(pc, GETARG_C(inst));

        /* Pure Lua dense array a[i] read (does not require C# IC!). */
        if (tbl.kind == RS_VREG && (tbl.valType == JV_TABLE || tbl.valType == JV_OPT_TABLE) &&
            key.valType == JV_I64) {
          if (!EmitLuaArrGet(a, rb, tbl, GETARG_C(inst), key, ic, pc)) return Fail(op);
          continue;
        }

        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return Fail(op);

        if (ic->kind == ZLUA_IC_LUA_TABLE_SLOT) {
          /* Verify table shape_ver BEFORE dereferencing ic->ptrB (prevents UAF after rehash!). */
          const Table *ht = (const Table *)ic->ptrA;
          if (ht == NULL || ht->zlua_shape_ver != ic->u32A) return Fail(op);
          const TValue *sv = (const TValue *)ic->ptrB;
          if (tbl.kind == RS_CONST_TABLE && tbl.ptr == ic->ptrA) {
            if (ttistable(sv)) {
              if (a < forBaseReg) return Fail(op);
              EntryGuard g{};
              g.kind = JG_TABLE_SLOT_TABLE;
              g.vreg = 0xFF;
              g.u32A = ic->u32A;
              g.ptrA = ic->ptrA;
              g.ptrB = ic->ptrB;
              g.ptrC = hvalue(sv);
              if (!AddGuard(g)) return Fail(op);
              ((Table *)ht)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;
              hvalue(sv)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
              regs[a] = {};
              regs[a].kind = RS_CONST_TABLE;
              regs[a].ptr = hvalue(sv);
              regs[a].originPc = (uint32_t)pc;
              continue;
            }
            ValType svt = ValTypeFromLuaTt(rttype(sv), false);
            if (svt != JV_NONE) {
              if (!GuardTableShape(ht, ic->u32A)) return Fail(op);
              ((Table *)ht)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
              if (!CheckAndSetVRegType(a, svt)) return Fail(op);
              IROp iop{};
              iop.op = JOP_LUA_SLOT_GET;
              iop.dst = (uint8_t)a;
              iop.ptrA = sv;
              iop.ptrB = ht;
              iop.u32A = (uint32_t)rttype(sv);
              iop.u32B = (hasTableWrites || hasAnyCall) ? 1u : 0u;
              iop.u32C = ic->u32A;
              iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
              if (!AddOp(iop)) return Fail(op);
              regs[a] = {};
              regs[a].kind = RS_VREG;
              regs[a].valType = svt;
              regs[a].vreg = (uint8_t)a;
              regs[a].originPc = (uint32_t)pc;
              continue;
            }
            return Fail(op);
          }
          if (tbl.kind == RS_VREG && (tbl.valType == JV_TABLE || tbl.valType == JV_OPT_TABLE)) {
            if (ttistable(sv) && a >= forBaseReg && !hasBranch && tbl.valType == JV_TABLE &&
                tbl.ptr == ic->ptrA && !hasTableWrites && !hasAnyCall &&
                RequireTableIdentity(tbl.vreg, ic->ptrA)) {
              EntryGuard g{};
              g.kind = JG_TABLE_SLOT_TABLE;
              g.vreg = 0xFF;
              g.u32A = ic->u32A;
              g.ptrA = ic->ptrA;
              g.ptrB = ic->ptrB;
              g.ptrC = hvalue(sv);
              if (!AddGuard(g)) return Fail(op);
              ((Table *)ht)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;
              hvalue(sv)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
              regs[a] = {};
              regs[a].kind = RS_CONST_TABLE;
              regs[a].ptr = hvalue(sv);
              regs[a].originPc = (uint32_t)pc;
              continue;
            }
            /* Singleton table in a Lua local/upval -> ultra-fast JOP_LUA_SLOT_GET if identity matches & no writes;
            ** otherwise polymorphic JOP_LUA_HINT_GET! */
            ValType svt = ValTypeFromLuaTt(rttype(sv), false);
            if (svt != JV_NONE && tbl.valType == JV_TABLE && tbl.ptr == ic->ptrA && !hasTableWrites && !hasAnyCall &&
                RequireTableIdentity(tbl.vreg, ic->ptrA) && GuardTableShape(ht, ic->u32A)) {
              ((Table *)ht)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
              if (!CheckAndSetVRegType(a, svt)) return Fail(op);
              IROp iop{};
              iop.op = JOP_LUA_SLOT_GET;
              iop.dst = (uint8_t)a;
              iop.ptrA = sv;
              iop.ptrB = ht;
              iop.u32A = (uint32_t)rttype(sv);
              iop.u32B = 0u;
              iop.u32C = ic->u32A;
              iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
              if (!AddOp(iop)) return Fail(op);
              regs[a] = {};
              regs[a].kind = RS_VREG;
              regs[a].valType = svt;
              regs[a].vreg = (uint8_t)a;
              regs[a].originPc = (uint32_t)pc;
              continue;
            }
            if (!isdummy(ht) && key.kind == RS_IMM_STR && ic->ptrE == key.ptr) {
              const ptrdiff_t bo = (const char *)sv - (const char *)ht->node;
              const uint32_t cap = (ht->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH)
                  ? (uint32_t)(ht->lastfree - ht->node) : (uint32_t)sizenode(ht);
              if (bo >= 0 && (size_t)bo < (size_t)cap * sizeof(Node) &&
                  ((size_t)bo % sizeof(Node)) == offsetof(Node, i_val)) {
                if (!EmitLuaTableHintGet(a, rb, tbl, key, (uint32_t)((size_t)bo / sizeof(Node)), rttype(sv), pc))
                  return Fail(op);
                continue;
              }
            }
          }
          return Fail(op);
        }
        if (ic->kind == ZLUA_IC_LUA_TABLE_HINT) {
          if (key.kind != RS_IMM_STR || ic->ptrE != key.ptr) return Fail(op);
          if (!EmitLuaTableHintGet(a, rb, tbl, key, ic->u32A, (int32_t)ic->u32B, pc))
            return Fail(op);
          continue;
        }
        if (ic->kind >= ZLUA_IC_STATIC_FIELD_I32 && ic->kind <= ZLUA_IC_STATIC_FIELD_F64) {
          if ((tbl.kind != RS_CONST_TABLE && !(tbl.kind == RS_VREG && tbl.valType == JV_TABLE)) || tbl.ptr != ic->ptrA)
            return Fail(op);
          if (tbl.kind == RS_VREG && !RequireTableIdentity(tbl.vreg, ic->ptrA)) return Fail(op);
          if (!GuardTableShape((const Table *)ic->ptrA, ic->u32A)) return Fail(op);
          if (!EmitStaticFieldGet(a, ic, pc)) return Fail(op);
          continue;
        }
#if ZLUA_VM_INLINE_VEC
        if (ic->kind == ZLUA_IC_ZVEC_FIELD) {
          if (tbl.kind != RS_VREG || tbl.valType != JV_ZVEC3 || tbl.fullTt != (int32_t)ic->u32B)
            return Fail(op);
          if (!CheckAndSetVRegType(a, JV_F64)) return Fail(op);
          IROp iop{};
          iop.op = JOP_ZVEC3_GET_COMP;
          iop.dst = (uint8_t)a;
          iop.srcA = tbl.vreg;
          iop.u32A = ic->u32A; /* 0=x, 1=y, 2=z */
          iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
          if (!AddOp(iop)) return Fail(op);
          regs[a] = {};
          regs[a].kind = RS_VREG;
          regs[a].valType = JV_F64;
          regs[a].vreg = (uint8_t)a;
          regs[a].originPc = (uint32_t)pc;
          continue;
        }
#endif
        if ((ic->kind >= ZLUA_IC_OBJ_FIELD_I32 && ic->kind <= ZLUA_IC_OBJ_FIELD_F64) ||
            ic->kind == ZLUA_IC_OBJ_FIELD_ZVEC3) {
          if (tbl.kind != RS_VREG || tbl.valType != JV_PTR || tbl.ptr != ic->ptrA) return Fail(op);
          if (!EmitFieldGetFromObj(a, tbl.vreg, ic, pc)) return Fail(op);
          continue;
        }
        ZLuaIndexLayout layout;
        if (zlua_ic_index_layout(ic, 0, &layout)) {
          if (tbl.kind != RS_VREG || tbl.valType != JV_PTR || tbl.ptr != ic->ptrA) return Fail(op);
          if (!IsRegMaterializedForDeopt(rb) || !IsRegMaterializedForDeopt(GETARG_C(inst)))
            return Fail(op);
          if (!EmitIndex(a, tbl.vreg, ic, layout, key, NULL, pc)) return Fail(op);
          continue;
        }
        return Fail(op);
      }

      if (op == OP_SETTABUP) {
        int uvIdx = a;
        RegAbs key, val;
        if (!ResolveRK(GETARG_B(inst), key) || !ResolveRK(GETARG_C(inst), val))
          return Fail(op);
        NoteRegReadAtPc(pc, GETARG_B(inst));
        NoteRegReadAtPc(pc, GETARG_C(inst));
        /* Pure Lua upvalue array write a[i] = v */
        if (uvIdx >= 0 && uvIdx < cl->p->sizeupvalues && ttistable(cl->upvals[uvIdx]->v) &&
            key.valType == JV_I64 && !hasAnyCall) {
          int tv = HoistUpvalScalarOrTable(uvIdx);
          if (tv >= 0) {
            RegAbs utbl{};
            utbl.kind = RS_VREG;
            utbl.valType = JV_TABLE;
            utbl.vreg = (uint8_t)tv;
            if (!IsRegMaterializedForDeopt(GETARG_B(inst)) || !IsRegMaterializedForDeopt(GETARG_C(inst)))
              return Fail(op);
            /* Use synthetic dummy ra=-1 (upval is always live on cl->upvals). */
            if (!EmitLuaArrSet(ir->forBaseReg, utbl, GETARG_B(inst), key, GETARG_C(inst), val, pc))
              return Fail(op);
            continue;
          }
        }
        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return Fail(op);
        int objVReg = HoistUpvalObj(uvIdx, ic->ptrA, ic->ptrF);
        if (objVReg < 0) return Fail(op);
        if (ic->kind >= ZLUA_IC_OBJ_FIELD_I32 && ic->kind <= ZLUA_IC_OBJ_FIELD_F64) {
          if (ic->kind == ZLUA_IC_OBJ_FIELD_I32 && !IsRegMaterializedForDeopt(GETARG_C(inst)))
            return Fail(op);
          if (!EmitFieldSetOnObj(objVReg, ic, val, pc)) return Fail(op);
          continue;
        }
        ZLuaIndexLayout layout;
        if (zlua_ic_index_layout(ic, 1, &layout)) {
          if (!IsRegMaterializedForDeopt(GETARG_B(inst)) || !IsRegMaterializedForDeopt(GETARG_C(inst)))
            return Fail(op);
          if (!EmitIndex(-1, objVReg, ic, layout, key, &val, pc)) return Fail(op);
          continue;
        }
        return Fail(op);
      }

      if (op == OP_SETTABLE) {
        if (!EnsureLuaRegLoaded(a)) return Fail(op);
        const RegAbs tbl = regs[a];
        RegAbs key, val;
        if (!ResolveRK(GETARG_B(inst), key) || !ResolveRK(GETARG_C(inst), val))
          return Fail(op);
        NoteRegReadAtPc(pc, a);
        NoteRegReadAtPc(pc, GETARG_B(inst));
        NoteRegReadAtPc(pc, GETARG_C(inst));

        /* Pure Lua table dense array a[i] = v or homogeneous field t.k = v */
        if (tbl.kind == RS_VREG && (tbl.valType == JV_TABLE || tbl.valType == JV_OPT_TABLE)) {
          if (key.valType == JV_I64) {
            if (!EmitLuaArrSet(a, tbl, GETARG_B(inst), key, GETARG_C(inst), val, pc))
              return Fail(op);
            continue;
          }
          if (key.kind == RS_IMM_STR && ic->epoch == curEpoch &&
              ic->kind == ZLUA_IC_LUA_TABLE_HINT && ic->ptrE == key.ptr) {
            if (!EmitLuaTableHintSet(a, tbl, key, GETARG_C(inst), val, ic->u32A, pc))
              return Fail(op);
            continue;
          }
          return Fail(op);
        }

        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return Fail(op);
        if (tbl.kind != RS_VREG || tbl.valType != JV_PTR || tbl.ptr != ic->ptrA)
          return Fail(op);
        if (ic->kind >= ZLUA_IC_OBJ_FIELD_I32 && ic->kind <= ZLUA_IC_OBJ_FIELD_F64) {
          if (ic->kind == ZLUA_IC_OBJ_FIELD_I32 &&
              (!IsRegMaterializedForDeopt(a) || !IsRegMaterializedForDeopt(GETARG_C(inst))))
            return Fail(op);
          if (!EmitFieldSetOnObj(tbl.vreg, ic, val, pc)) return Fail(op);
          continue;
        }
        ZLuaIndexLayout layout;
        if (zlua_ic_index_layout(ic, 1, &layout)) {
          if (!IsRegMaterializedForDeopt(a) || !IsRegMaterializedForDeopt(GETARG_B(inst)) ||
              !IsRegMaterializedForDeopt(GETARG_C(inst)))
            return Fail(op);
          if (!EmitIndex(-1, tbl.vreg, ic, layout, key, &val, pc)) return Fail(op);
          continue;
        }
        return Fail(op);
      }

      if (op == OP_SELF) {
        if (ic->epoch != curEpoch || ic->kind != ZLUA_IC_OBJ_METHOD)
          return Fail(op);
        if (a < forBaseReg || a + 1 >= ir->maxLuaReg || !CheckNotFuncRef(a + 1))
          return Fail(op);
        int rb = GETARG_B(inst);
        if (!EnsureLuaRegLoaded(rb)) return Fail(op);
        NoteRegReadAtPc(pc, rb);
        const RegAbs recv = regs[rb];
        if (recv.kind != RS_VREG || recv.valType != JV_PTR || recv.ptr != ic->ptrA)
          return Fail(op);
        const Table *mt = (const Table *)ic->ptrA;
        if (mt == NULL || !zlua_ic_dispatchable(mt))
          return Fail(op);
        const TValue *mtIdx = zlua_mt_index(G(L), mt);
        if (!ttistable(mtIdx) || !GuardTableShape(hvalue(mtIdx), ic->u32A))
          return Fail(op);
        const TValue *mv = (const TValue *)ic->ptrB;
        if (!ttisCclosure(mv)) return Fail(op);
        regs[a + 1] = recv;
        if (IsRegMaterializedForDeopt(rb))
          regs[a + 1].originPc = (uint32_t)pc;
        regs[a] = {};
        regs[a].kind = RS_CONST_CCLOSURE;
        regs[a].ptr = clCvalue(mv);
        regs[a].originPc = ((int)recv.originPc >= loopStartPc && (int)recv.originPc < pc) ? recv.originPc : (uint32_t)pc;
        continue;
      }

      if (op == OP_ADD || op == OP_SUB || op == OP_MUL || op == OP_DIV || op == OP_UNM ||
          op == OP_IDIV || op == OP_MOD || op == OP_BAND || op == OP_BOR || op == OP_BXOR ||
          op == OP_SHL || op == OP_SHR || op == OP_BNOT) {
        if (!EmitArithmetic(inst, pc)) return Fail(op);
        continue;
      }

      if (op == OP_CALL) {
        int b = GETARG_B(inst);
        int nres = GETARG_C(inst) - 1;
        if (a + b > ir->maxLuaReg)
          return Fail(op);
        for (int ai = a; ai < a + b; ++ai) {
          if (!CheckRegSafeAfterDeopt(ai))
            return Fail(op);
        }
        const RegAbs callee = regs[a];
        /* Phase 3C: Builtin math / type / rawget LUA_TLCF intrinsics (0 CallInfo, pure leaf). */
        if (callee.kind == RS_CONST_CCLOSURE && callee.fullTt == 1 && nres == 1) {
          const ZLuaMathFns *mf = zlua_math_fns();
          const ZLuaBaseFns *bf = zlua_base_fns();
          lua_CFunction cf = (lua_CFunction)(uintptr_t)callee.ptr;
          if (cf == bf->fn_type && b == 2) {
            const RegAbs &arg = regs[a + 1];
            const char *tname = NULL;
            if (arg.valType == JV_TABLE) tname = "table";
            else if (arg.valType == JV_I64 || arg.valType == JV_F64) tname = "number";
            else if (arg.valType == JV_BOOL) tname = "boolean";
            else if (arg.kind == RS_IMM_STR) tname = "string";
            else if (arg.kind == RS_IMM_NIL) tname = "nil";
            if (tname != NULL && a >= ir->loopTempBase) {
              regs[a] = {};
              regs[a].kind = RS_IMM_STR;
              regs[a].ptr = luaS_new(L, tname);
              regs[a].originPc = (uint32_t)pc;
              continue;
            }
            return Fail(op);
          }
          if (cf == bf->fn_rawget && b == 3) {
            const RegAbs &tbl = regs[a + 1], &key = regs[a + 2];
            if (tbl.kind == RS_VREG && tbl.valType == JV_TABLE && tbl.ptr != NULL &&
                key.kind == RS_IMM_STR && key.ptr != NULL && !hasTableWrites && !ir->hasExternalCalls) {
              Table *ht = (Table *)tbl.ptr;
              const TValue *sv = luaH_getshortstr(ht, (TString *)key.ptr);
              ValType svt = (!ttisnil(sv)) ? ValTypeFromLuaTt(rttype(sv), false) : JV_NONE;
              if (svt != JV_NONE && RequireTableIdentity(tbl.vreg, ht) && GuardTableShape(ht, ht->zlua_shape_ver)) {
                ht->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
                int dstV = AllocDstVReg(a, svt);
                if (dstV < 0) return Fail(op);
                IROp iop{};
                iop.op = JOP_LUA_SLOT_GET;
                iop.dst = (uint8_t)dstV;
                iop.ptrA = sv;
                iop.ptrB = ht;
                iop.u32A = (uint32_t)rttype(sv);
                iop.u32B = 0u;
                iop.u32C = ht->zlua_shape_ver;
                iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
                if (!AddOp(iop)) return Fail(op);
                regs[a] = {};
                regs[a].kind = RS_VREG;
                regs[a].valType = svt;
                regs[a].vreg = (uint8_t)dstV;
                regs[a].originPc = (uint32_t)pc;
                continue;
              }
            }
            return Fail(op);
          }
          IROp iop{};
          iop.luaPc = iop.deoptRestartPc = (uint32_t)pc;
          ValType outType = JV_NONE;
          if (cf == mf->fn_sqrt && b == 2) {
            const RegAbs &arg = regs[a + 1];
            if (!NumberReg(arg, JV_F64, iop.luaPc, iop.srcA)) return Fail(op);
            iop.op = JOP_MATH_SQRT_F64;
            outType = JV_F64;
          }
          else if (cf == mf->fn_abs && b == 2) {
            const RegAbs &arg = regs[a + 1];
            if (arg.valType == JV_I64) {
              if (!NumberReg(arg, JV_I64, iop.luaPc, iop.srcA)) return Fail(op);
              iop.op = JOP_MATH_ABS_I64;
              outType = JV_I64;
            }
            else if (arg.valType == JV_F64) {
              if (!NumberReg(arg, JV_F64, iop.luaPc, iop.srcA)) return Fail(op);
              iop.op = JOP_MATH_ABS_F64;
              outType = JV_F64;
            }
            else return Fail(op);
          }
          else if (cf == mf->fn_floor && b == 2) {
            const RegAbs &arg = regs[a + 1];
            if (arg.valType == JV_I64) {
              if (!NumberReg(arg, JV_I64, iop.luaPc, iop.srcA)) return Fail(op);
              iop.op = JOP_MOVE_I64;
              outType = JV_I64;
            }
            else if (arg.valType == JV_F64) {
              if (!IsRegMaterializedForDeopt(a + 1)) return Fail(op);
              if (!NumberReg(arg, JV_F64, iop.luaPc, iop.srcA)) return Fail(op);
              iop.op = JOP_MATH_FLOOR_F64_I64;
              outType = JV_I64;
            }
            else return Fail(op);
          }
          else if ((cf == mf->fn_min || cf == mf->fn_max) && b == 3) {
            const RegAbs &a0 = regs[a + 1], &a1 = regs[a + 2];
            if (a0.valType == JV_I64 && a1.valType == JV_I64) {
              if (!NumberReg(a0, JV_I64, iop.luaPc, iop.srcA)) return Fail(op);
              if (a1.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64 = a1.immI64; }
              else if (!NumberReg(a1, JV_I64, iop.luaPc, iop.srcB)) return Fail(op);
              iop.op = (cf == mf->fn_min) ? JOP_MATH_MIN_I64 : JOP_MATH_MAX_I64;
              outType = JV_I64;
            }
            else if (a0.valType == JV_F64 && a1.valType == JV_F64) {
              if (!NumberReg(a0, JV_F64, iop.luaPc, iop.srcA)) return Fail(op);
              if (a1.kind == RS_IMM_F64) { iop.srcB = kVRegImm; iop.immF64 = a1.immF64; }
              else if (!NumberReg(a1, JV_F64, iop.luaPc, iop.srcB)) return Fail(op);
              iop.op = (cf == mf->fn_min) ? JOP_MATH_MIN_F64 : JOP_MATH_MAX_F64;
              outType = JV_F64;
            }
            else return Fail(op);
          }
          else return Fail(op);
          int dstV = AllocDstVReg(a, outType);
          if (dstV < 0) return Fail(op);
          iop.dst = (uint8_t)dstV;
          if (!AddOp(iop)) return Fail(op);
          regs[a] = {};
          regs[a].kind = RS_VREG;
          regs[a].valType = outType;
          regs[a].vreg = (uint8_t)dstV;
          regs[a].originPc = (uint32_t)pc;
          continue;
        }
        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return Fail(op);
        uint32_t restartPc = ((int)callee.originPc >= loopStartPc && (int)callee.originPc <= pc) ? callee.originPc : (uint32_t)pc;
        if (hasBranch) {
          for (int p2 = (int)restartPc + 1; p2 <= pc; ++p2) {
            if (isBranchTarget[p2 - loopStartPc]) return Fail(op);
          }
        }

#if ZLUA_VM_INLINE_VEC
        if (ic->kind == ZLUA_IC_CALL_CTOR_F3) {
          if (callee.kind != RS_CONST_TABLE || callee.ptr != ic->ptrA || b != 4 || (ic->flags & 4) == 0)
            return Fail(op);
          if ((ic->aux16 & ZLUA_VTYPE_TRIVIAL_CTOR) == 0)
            return Fail(op);
          const RegAbs &x = regs[a + 1], &y = regs[a + 2], &z = regs[a + 3];
          auto isImmNum = [](const RegAbs &ra) { return ra.kind == RS_IMM_I64 || ra.kind == RS_IMM_F64; };
          auto immFloat = [](const RegAbs &ra) { return ra.kind == RS_IMM_F64 ? (float)ra.immF64 : (float)ra.immI64; };
          IROp iop{};
          iop.dst = (nres > 0) ? (uint8_t)a : 0xFF;
          iop.luaPc = (uint32_t)pc;
          iop.deoptRestartPc = restartPc;
          iop.u32B = ic->u32B;
          if (isImmNum(x) && isImmNum(y) && isImmNum(z)) {
            iop.op = JOP_MAKE_ZVEC3_IMM;
            iop.immF3[0] = immFloat(x);
            iop.immF3[1] = immFloat(y);
            iop.immF3[2] = immFloat(z);
          }
          else {
            return Fail(op);
          }
          if (nres > 0 && !CheckAndSetVRegType(a, JV_ZVEC3, (int32_t)ic->u32B))
            return Fail(op);
          if (!AddOp(iop)) return Fail(op);
          if (nres > 0) {
            regs[a] = {};
            regs[a].kind = RS_VREG;
            regs[a].valType = JV_ZVEC3;
            regs[a].vreg = (uint8_t)a;
            regs[a].fullTt = (int32_t)ic->u32B;
            regs[a].originPc = (uint32_t)pc;
          }
          continue;
        }
#endif
        if (callee.kind != RS_CONST_CCLOSURE || callee.ptr != ic->ptrA)
          return Fail(op);

        /* A callback can inspect caller locals even without invalidating the IC. */
        for (int r = ir->loopTempBase; r < a; ++r) {
          if (!IsRegMaterializedForDeopt(r))
            return Fail(op);
        }

        /* Pre-call deopt must safely restart from the call setup without replaying side effects,
        ** reading unmaterialized temps defined before restartPc, or clobbering pre-restart live regs. */
        if ((int)restartPc <= lastSideEffectPc || (int)restartPc <= lastDeoptPc)
          return Fail(op);
        if (restartPc == (uint32_t)pc && a >= forBaseReg)
          return Fail(op);
        for (int ai = a; ai < a + b; ++ai) {
          if ((int)regs[ai].originPc >= loopStartPc && (int)regs[ai].originPc < (int)restartPc)
            return Fail(op);
        }
        const uint32_t liveBeforeRestart = pcPreLiveMask[(int)restartPc - loopStartPc];
        for (int p2 = (int)restartPc; p2 < pc; ++p2) {
          const int p2Off = p2 - loopStartPc;
          if (pcMinUnmatDep[p2Off] < restartPc)
            return Fail(op);
          if ((pcWriteMask[p2Off] & liveBeforeRestart) != 0)
            return Fail(op);
        }

        IROp iop{};
        iop.dst = (nres > 0) ? (uint8_t)a : 0xFF;
        iop.luaPc = (uint32_t)pc;
        iop.deoptRestartPc = restartPc;
        iop.ptrA = ic->ptrB; /* fnPtr */
        iop.ptrB = ic->ptrC; /* MethodInfo* */
        iop.callBase = (uint8_t)a;

        if (ic->kind == ZLUA_IC_CALL_INST_I4_I4_R4 && b == 4) {
          const RegAbs &self = regs[a + 1], &a0 = regs[a + 2], &a1 = regs[a + 3];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return Fail(op);
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return Fail(op);
          iop.op = JOP_CALL_INST_I4_I4_R4;
          iop.srcA = self.vreg;
          if (a0.kind == RS_VREG && a0.valType == JV_I64) iop.srcB = a0.vreg;
          else if (a0.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64 = a0.immI64; }
          else return Fail(op);
          if (a1.kind == RS_VREG && a1.valType == JV_I64) iop.srcC = a1.vreg;
          else if (a1.kind == RS_IMM_I64) { iop.srcC = kVRegImm; iop.immI64B = a1.immI64; }
          else return Fail(op);
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return Fail(op);
        }
        else if (ic->kind == ZLUA_IC_CALL_INST_OBJ_R4 && b == 3) {
          const RegAbs &self = regs[a + 1], &a0 = regs[a + 2];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return Fail(op);
          if (a0.kind != RS_VREG || a0.valType != JV_PTR || a0.ptr != ic->ptrE) return Fail(op);
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return Fail(op);
          if (!RequireObjKlass(a0.vreg, ic->ptrG)) return Fail(op);
          iop.op = JOP_CALL_INST_OBJ_R4;
          iop.srcA = self.vreg;
          iop.srcB = a0.vreg;
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return Fail(op);
        }
        else if (ic->kind == ZLUA_IC_CALL_INST_I4_R4 && b == 3) {
          const RegAbs &self = regs[a + 1], &a0 = regs[a + 2];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return Fail(op);
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return Fail(op);
          iop.op = JOP_CALL_INST_I4_R4;
          iop.srcA = self.vreg;
          if (a0.kind == RS_VREG && a0.valType == JV_I64) iop.srcB = a0.vreg;
          else if (a0.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64 = a0.immI64; }
          else return Fail(op);
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return Fail(op);
        }
        else if (ic->kind == ZLUA_IC_CALL_STATIC_I4_I4_R4 && b == 3) {
          const RegAbs &a0 = regs[a + 1], &a1 = regs[a + 2];
          iop.op = JOP_CALL_STATIC_I4_I4_R4;
          if (a0.kind == RS_VREG && a0.valType == JV_I64) iop.srcA = a0.vreg;
          else if (a0.kind == RS_IMM_I64) { iop.srcA = kVRegImm; iop.immI64 = a0.immI64; }
          else return Fail(op);
          if (a1.kind == RS_VREG && a1.valType == JV_I64) iop.srcB = a1.vreg;
          else if (a1.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64B = a1.immI64; }
          else return Fail(op);
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return Fail(op);
        }
#if ZLUA_VM_INLINE_VEC
        else if (ic->kind == ZLUA_IC_CALL_INST_V3_RV3 && b == 3) {
          const RegAbs &self = regs[a + 1], &a0 = regs[a + 2];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return Fail(op);
          if (a0.kind != RS_VREG || a0.valType != JV_ZVEC3 || a0.fullTt != (int32_t)ic->u32A) return Fail(op);
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return Fail(op);
          iop.op = JOP_CALL_INST_V3_RV3;
          iop.srcA = self.vreg;
          iop.srcB = a0.vreg;
          iop.u32B = ic->u32B;
          if (nres > 0 && !CheckAndSetVRegType(a, JV_ZVEC3, (int32_t)ic->u32B)) return Fail(op);
        }
#endif
        else if (ic->kind == ZLUA_IC_CALL_INST_STR_R4 && b == 3) {
          const RegAbs &self = regs[a + 1], &a0 = regs[a + 2];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return Fail(op);
          // Only embed a checked string owned by this prototype. Never
          // retain the first observed argument of a polymorphic call site.
          if (a0.kind != RS_IMM_STR || !xzlua_valid_text((const TString *)a0.ptr)) return Fail(op);
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return Fail(op);
          iop.op = JOP_CALL_INST_STR_R4;
          iop.srcA = self.vreg;
          iop.ptrC = a0.ptr; /* TString* */
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return Fail(op);
        }
        else if (ic->kind == ZLUA_IC_CALL_EVENT && b == 4 && nres <= 0) {
          const RegAbs &self = regs[a + 1], &opStr = regs[a + 2], &cb = regs[a + 3];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return Fail(op);
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return Fail(op);
          if (opStr.kind != RS_IMM_STR || opStr.ptr == NULL) return Fail(op);
          const TString *ts = (const TString *)opStr.ptr;
          if (ts->shrlen != 1 || (uint8_t)getstr(ts)[0] != (uint8_t)ic->aux16) return Fail(op);
          if (cb.kind != RS_REG_FUNC_REF) return Fail(op);
          iop.op = JOP_CALL_EVENT;
          iop.dst = 0xFF;
          iop.srcA = self.vreg;
          iop.u32A = cb.luaRegRef;
          iop.ptrC = ic->ptrE; /* eventContext */
        }
        else {
          return Fail(op);
        }

        if (!AddOp(iop)) return Fail(op);
        if (nres > 0) {
          regs[a] = {};
          regs[a].kind = RS_VREG;
          regs[a].valType = ir->vregType[a];
          regs[a].vreg = (uint8_t)a;
          regs[a].fullTt = ir->vregFullTt[a];
          regs[a].originPc = (uint32_t)pc;
        }
        continue;
      }

      return Fail(op);
    }

    /* Spill all modified outer locals (< forBaseReg) on normal loop exit. */
    ir->exitSpillMask = writtenMask & ((1u << forBaseReg) - 1u);
    return ir->numOps > 0;
  }
};

/* =========================================================================
** 3. Direct C#->Lua Pure Function Analyzer -> DirectCIR
** ========================================================================= */

static bool AnalyzeDirectC (const Proto *p, DirectCIR &ir) {
  memset(&ir, 0, sizeof(ir));
  if (p == NULL || p->is_vararg || p->sizecode <= 0 || p->sizecode > 24 || p->maxstacksize > 16)
    return false;
  if (p->numparams < 1 || p->numparams > 2)
    return false;

  /* Pass 1: check pure Vec3 identity / move: return param0 (works for Func<Vec3,Vec3>!) */
  if (p->numparams == 1) {
    int cur = 0;
    bool pureId = true;
    for (int pc = 0; pc < p->sizecode; ++pc) {
      Instruction inst = p->code[pc];
      OpCode op = GET_OPCODE(inst);
      if (op == OP_MOVE) {
        if (GETARG_B(inst) == cur) cur = GETARG_A(inst);
        else { pureId = false; break; }
      }
      else if (op == OP_RETURN) {
        if (GETARG_B(inst) == 2 && GETARG_A(inst) == cur) {
          ir.sig = ZLUA_JIT_CSIG_V3_RV3;
          ir.numRegs = (uint8_t)p->maxstacksize;
          ir.retReg = 0;
          DirectCOp dop{};
          dop.op = DC_RET;
          dop.a = 0;
          ir.ops[0] = dop;
          ir.numOps = 1;
          return true;
        }
        pureId = false;
        break;
      }
      else {
        pureId = false;
        break;
      }
    }
    (void)pureId;
  }

  /* Pass 2: straight-line int64 arithmetic for 1 or 2 integer params (e.g. return a + b). */
  bool regIsInt[16];
  for (int i = 0; i < 16; ++i) regIsInt[i] = (i < p->numparams);
  int numOps = 0;
  for (int pc = 0; pc < p->sizecode; ++pc) {
    if (numOps >= 30) return false;
    Instruction inst = p->code[pc];
    OpCode op = GET_OPCODE(inst);
    int a = GETARG_A(inst);
    if (a < 0 || a >= p->maxstacksize || a >= 16) return false;
    if (op == OP_MOVE) {
      int b = GETARG_B(inst);
      if (b < 0 || b >= p->maxstacksize || b >= 16 || !regIsInt[b]) return false;
      DirectCOp dop{};
      dop.op = DC_MOV; dop.dst = (uint8_t)a; dop.a = (uint8_t)b;
      ir.ops[numOps++] = dop;
      regIsInt[a] = true;
    }
    else if (op == OP_LOADK) {
      int bx = GETARG_Bx(inst);
      if (bx < 0 || bx >= p->sizek) return false;
      const TValue *kv = p->k + bx;
      if (!ttisinteger(kv)) return false;
      DirectCOp dop{};
      dop.op = DC_LOAD_IMM_I64; dop.dst = (uint8_t)a; dop.immI64 = ivalue(kv);
      ir.ops[numOps++] = dop;
      regIsInt[a] = true;
    }
    else if (op == OP_ADD || op == OP_SUB || op == OP_MUL) {
      int b = GETARG_B(inst), c = GETARG_C(inst);
      DirectCOp dop{};
      dop.op = (op == OP_ADD) ? DC_ADD_I64 : ((op == OP_SUB) ? DC_SUB_I64 : DC_MUL_I64);
      dop.dst = (uint8_t)a;
      if (!ISK(b) && !ISK(c)) {
        if (b < 0 || b >= p->maxstacksize || b >= 16 || c < 0 || c >= p->maxstacksize || c >= 16 || !regIsInt[b] || !regIsInt[c]) return false;
        dop.a = (uint8_t)b; dop.b = (uint8_t)c;
      }
      else if (!ISK(b) && ISK(c)) {
        int kc = INDEXK(c);
        if (kc < 0 || kc >= p->sizek) return false;
        const TValue *kv = p->k + kc;
        if (b < 0 || b >= p->maxstacksize || b >= 16 || !regIsInt[b] || !ttisinteger(kv)) return false;
        dop.a = (uint8_t)b; dop.b = 0xFF; dop.immI64 = ivalue(kv);
      }
      else if (ISK(b) && !ISK(c) && op != OP_SUB) {
        int kb = INDEXK(b);
        if (kb < 0 || kb >= p->sizek) return false;
        const TValue *kv = p->k + kb;
        if (c < 0 || c >= p->maxstacksize || c >= 16 || !regIsInt[c] || !ttisinteger(kv)) return false;
        dop.a = (uint8_t)c; dop.b = 0xFF; dop.immI64 = ivalue(kv);
      }
      else return false;
      ir.ops[numOps++] = dop;
      regIsInt[a] = true;
    }
    else if (op == OP_UNM) {
      int b = GETARG_B(inst);
      if (b < 0 || b >= p->maxstacksize || b >= 16 || !regIsInt[b]) return false;
      DirectCOp dop{};
      dop.op = DC_NEG_I64; dop.dst = (uint8_t)a; dop.a = (uint8_t)b;
      ir.ops[numOps++] = dop;
      regIsInt[a] = true;
    }
    else if (op == OP_RETURN) {
      if (GETARG_B(inst) != 2 || !regIsInt[a]) return false;
      DirectCOp dop{};
      dop.op = DC_RET; dop.a = (uint8_t)a;
      ir.ops[numOps++] = dop;
      ir.sig = (p->numparams == 2) ? ZLUA_JIT_CSIG_I64_I64_RI64 : ZLUA_JIT_CSIG_I64_RI64;
      ir.numRegs = (uint8_t)p->maxstacksize;
      ir.retReg = (uint8_t)a;
      ir.numOps = (uint8_t)numOps;
      return true;
    }
    else {
      return false;
    }
  }
  return false;
}

static int CountProtoLoops (const Proto *p) {
  int n = 0;
  for (int i = 0; i < p->sizecode; ++i) {
    OpCode op = GET_OPCODE(p->code[i]);
    if (op == OP_FORLOOP || op == OP_TFORLOOP) ++n;
  }
  return n;
}

/* A Proto owns a list of published loops. Each FORLOOP/TFORLOOP slot borrows one
** entry. Always unlink the slot before returning its allocation to the pool. */
static void SyncLoops (Proto *p, bool failed = false, uint32_t failedEpoch = 0) {
  auto *head = (CompiledLoopMeta *)p->zlua_jit_code;
  if (head != NULL) {
    p->zlua_jit_loop_pc = head->forLoopPc;
    p->zlua_jit_state = (lu_byte)((p->zlua_jit_state & 0xC0u) | ZLUA_JIT_STATE_COMPILED);
  }
  else if (failed && failedEpoch != 0 && CountProtoLoops(p) == 1) {
    p->zlua_jit_loop_pc = -(int32_t)(failedEpoch & 0x7FFFFFFFu);
    p->zlua_jit_state = (lu_byte)((p->zlua_jit_state & 0xC0u) | ZLUA_JIT_STATE_FAILED | ZLUA_JIT_PROTO_SINGLE_FAILED);
  }
  else {
    p->zlua_jit_loop_pc = -1;
    p->zlua_jit_state = (lu_byte)((p->zlua_jit_state & 0xC0u) |
                         (failed ? ZLUA_JIT_STATE_FAILED : ZLUA_JIT_STATE_NONE));
  }
}

static void RetireLoop (CodePool *pool, Proto *p, CompiledLoopMeta *meta) {
  auto *head = (CompiledLoopMeta *)p->zlua_jit_code;
  if (head == meta) p->zlua_jit_code = meta->next;
  else {
    while (head && head->next != meta) head = head->next;
    if (!head) return;
    head->next = meta->next;
  }
  if (p->zlua_ic) {
    ZLuaICSlot &slot = p->zlua_ic[meta->forLoopPc];
    if (slot.ptrA == meta) slot = {};
  }
  meta->next = NULL;
  if (pool) {
    if (pool->activeLoops > 0) --pool->activeLoops;
    ++pool->retires;
  }
  SyncLoops(p);
  ReleaseCode(pool, (void *)meta->entry, meta);
}

static CompiledLoopMeta *CompileLoop (lua_State *L, CallInfo *ci, LClosure *cl, int pc, LoopKind kind) {
  global_State *g = G(L);
  Proto *p = cl->p;
  ZLuaICSlot &slot = p->zlua_ic[pc];
  slot = {};
  if (g->zlua_in_jit_loop) return NULL;
  const Instruction inst = p->code[pc];
  const int start = pc + 1 + GETARG_sBx(inst);
  const int base = GETARG_A(inst);
  LoopIR ir;
  LoopBuilder builder{};
  builder.L = L;
  builder.cl = cl;
  builder.p = p;
  builder.base = ci->u.l.base;
  builder.k = p->k;
  builder.icTab = p->zlua_ic;
  builder.ir = &ir;
  if (!builder.Build(start, pc, base, kind)) {
    /* Reconsider unsupported type feedback only after invalidation.
    ** Structural/unsupported-opcode failures are permanent for this Proto. */
    slot.kind = ZLUA_IC_FORLOOP_FAILED;
    slot.flags = builder.permanentFail ? 1u : 0u;
    slot.epoch = g->zlua_ic_epoch;
    SyncLoops(p, true, g->zlua_ic_epoch);
    CodePool *pool = EnsureCodePool(g);
    if (pool) {
      ++pool->failedLoops;
      int bo = (builder.failOp >= 0 && builder.failOp < 64) ? builder.failOp : 63;
      ++pool->bailoutByOp[bo];
    }
    return NULL;
  }

  /* Resource failures leave a cold slot. Nothing is published until both
  ** the descriptor and the allocation record are available. */
  CodePool *pool = EnsureCodePool(g);
  if (!pool || !pool->CanPublish()) return NULL;
  auto *meta = new (std::nothrow) CompiledLoopMeta{};
  if (!meta) return NULL;
#if ZLUA_JIT_ARCH_X64
  meta->entry = EmitLoopX64(pool, ir);
#elif ZLUA_JIT_ARCH_ARM64
  meta->entry = EmitLoopARM64(pool, ir);
#endif
  if (!meta->entry) {
    delete meta;
    return NULL;
  }
  meta->forLoopPc = pc;
  meta->compiledEpoch = ir.compiledEpoch;
  meta->hasExternalCalls = ir.hasExternalCalls;
  meta->loopKind = ir.loopKind;
  meta->forBaseReg = (uint8_t)ir.forBaseReg;
  meta->next = (CompiledLoopMeta *)p->zlua_jit_code;
  p->zlua_jit_code = meta;
  slot.ptrA = meta;
  slot.epoch = meta->compiledEpoch;
  slot.kind = ZLUA_IC_FORLOOP_COMPILED;
  ++pool->compiledLoops;
  ++pool->activeLoops;
  SyncLoops(p);
  return meta;
}

/* Nested Lua callbacks can invalidate this loop, a different Proto, or
** both. Keep all retired records until the last native frame has returned.
** Process the result before any return hook or Lua error can unwind. */
struct LoopExecution {
  CodePool *pool;
  explicit LoopExecution (CodePool *p) : pool(p) { ++pool->owner->zlua_in_jit_loop; }
  ~LoopExecution () {
    if (--pool->owner->zlua_in_jit_loop == 0) DrainRetired(pool);
  }
  LoopExecution (const LoopExecution &) = delete;
  LoopExecution &operator= (const LoopExecution &) = delete;

  void Finish (Proto *p, CompiledLoopMeta *meta, int status) {
    if (status == ResumeLua) ++pool->deopts;
    const ZLuaICSlot &slot = p->zlua_ic[meta->forLoopPc];
    if (slot.kind != ZLUA_IC_FORLOOP_COMPILED || slot.ptrA != meta) return;
    if (meta->compiledEpoch != pool->owner->zlua_ic_epoch ||
        (status == ResumeLua && ++meta->consecDeopts >= 16u))
      RetireLoop(pool, p, meta);
    else if (status == 0 || status == ResumeQuiet)
      meta->consecDeopts = 0;
  }
};

/* Keep the native lifetime in a separate frame. Lua error delivery and
** return hooks may throw after the frame and its cleanup have completed. */
static int ZLUA_JIT_NOINLINE RunNativeLoop (CodePool *pool, Proto *p, CompiledLoopMeta *meta,
                                            ZLuaJitExecCtx &ctx) {
  LoopExecution execution(pool);
  ++pool->entries;
  ::xzlua_record_entry();
  int status = meta->entry(&ctx);
  execution.Finish(p, meta, status);
  return status;
}

static int ExecOrCompileLoopImpl (lua_State *L, CallInfo *ci, LClosure *cl, int loopPc, LoopKind kind) {
  global_State *g = G(L);
  Proto *p = cl->p;
  if (L->hookmask != 0 || !p->zlua_ic || loopPc < 0 || loopPc >= p->sizecode) return 0;
  auto *pool = StatePool(g);
  ZLuaICSlot &slot = p->zlua_ic[loopPc];
  CompiledLoopMeta *meta;
  if (slot.kind == ZLUA_IC_FORLOOP_COMPILED) {
    meta = (CompiledLoopMeta *)slot.ptrA;
    if (!meta || meta->forLoopPc != loopPc || !pool) return 0;
    if (pool->owner->zlua_jit_disabled || meta->compiledEpoch != g->zlua_ic_epoch) {
      RetireLoop(pool, p, meta);
      return 0;
    }
  }
  else {
    if (slot.kind == ZLUA_IC_FORLOOP_FAILED && !(slot.flags & 1u) && slot.epoch != g->zlua_ic_epoch) {
      slot = {};
      SyncLoops(p);
    }
    if (slot.kind != ZLUA_IC_EMPTY || slot.u32A < ZLUA_JIT_HOT_THRESHOLD) return 0;
    if (pool && !pool->CanPublish()) {
      slot.u32A = 0;
      return 0;
    }
    meta = CompileLoop(L, ci, cl, loopPc, kind);
    if (!meta) return 0;
    pool = StatePool(g);
  }

  ZLuaJitExecCtx ctx;
  ctx.L = L;
  ctx.ci = ci;
  ctx.cl = cl;
  ctx.k = p->k;
  ctx.epochPtr = &G(L)->zlua_ic_epoch;
  ctx.pendingExc = NULL;
  ctx.deoptPc = -1;
  ctx.status = 0;
  ctx.pairsStartIdx = -1;
  ctx.pairsNodePtr = NULL;

  if (meta->loopKind == LOOP_PAIRS) {
    const TValue *st = ci->u.l.base + meta->forBaseReg + 1;
    const TValue *ctrl = ci->u.l.base + meta->forBaseReg + 2;
    if (!ttistable(st)) return 0;
    const Table *h = hvalue(st);
    if (h->metatable != NULL || h->sizearray != 0 || isdummy(h) ||
        (h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH))
      return 0;
    const TValue *slot = luaH_get((Table *)h, ctrl);
    if (ttisnil(slot)) return 0;
    const ptrdiff_t bo = (const char *)slot - (const char *)h->node;
    const uint32_t ncap = (uint32_t)sizenode(h);
    if (bo < 0 || (size_t)bo >= (size_t)ncap * sizeof(Node) ||
        ((size_t)bo % sizeof(Node)) != offsetof(Node, i_val))
      return 0;
    ctx.pairsStartIdx = (int32_t)((size_t)bo / sizeof(Node));
    ctx.pairsNodePtr = (const void *)h->node;
  }

  /* Keep the C frame through error reporting so debug APIs see the CALL.
  ** Leave native execution first, including on re-entry or unwinding. */
  const bool hasExt = meta->hasExternalCalls;
  ZLuaFastFrame frame;
  if (hasExt)
    zlua_fast_enter_frame(L, &frame);
  ctx.base = ci->u.l.base;
  int rc = RunNativeLoop(pool, p, meta, ctx);
  if (rc == RaiseException) {
    /* Lua unwinds the C frame with the error object still on the stack. */
    zlua_rt_raise_pending_exc(L, ctx.pendingExc);
  }
  if (rc == ResumeAfterCall)
    luaD_returnhook(L, L->ci);
  if (hasExt)
    zlua_fast_leave_frame(L, &frame);

  if (rc == 0) {
    /* Loop finished normally or via break: savedpc advances past OP_FORLOOP / OP_TFORLOOP. */
    ci->u.l.savedpc = p->code + loopPc + 1;
    return 1;
  }
  if (ctx.deoptPc >= 0 && ctx.deoptPc < p->sizecode) {
    ci->u.l.savedpc = p->code + ctx.deoptPc;
    return 2;
  }
  return 0;
}

} /* namespace zlua_jit */

/* =========================================================================
** VM integration
** ========================================================================= */

void zlua_jit_close_state (global_State *g) {
  if (!g || !g->zlua_jit_pool) return;
  zlua_jit::DestroyCodePool(zlua_jit::StatePool(g));
  g->zlua_jit_pool = NULL;
}

void zlua_jit_free_proto (lua_State *L, Proto *p) {
  if (!p) return;
  auto *pool = L ? zlua_jit::StatePool(G(L)) : NULL;
  while (p->zlua_jit_code)
    zlua_jit::RetireLoop(pool, p, (zlua_jit::CompiledLoopMeta *)p->zlua_jit_code);
  if (p->zlua_ic) {
    for (int i = 0; i < p->sizecode; ++i) {
      OpCode op = GET_OPCODE(p->code[i]);
      if (op == OP_FORLOOP || op == OP_TFORLOOP) p->zlua_ic[i] = {};
    }
  }
  zlua_jit::SyncLoops(p);
  void *direct = p->zlua_jit_native_c;
  p->zlua_jit_native_c = NULL;
  p->zlua_jit_c_sig = ZLUA_JIT_CSIG_NONE;
  p->zlua_hot_count = 0;
  if (direct) zlua_jit::ReleaseCode(pool, direct);
}

int ZLUA_JIT_NOINLINE zlua_jit_exec_or_compile_loop (lua_State *L, CallInfo *ci, LClosure *cl, int forLoopPc) {
  return zlua_jit::ExecOrCompileLoopImpl(L, ci, cl, forLoopPc, zlua_jit::LOOP_INT_FOR);
}

int ZLUA_JIT_NOINLINE zlua_jit_exec_or_compile_tforloop (lua_State *L, CallInfo *ci, LClosure *cl, int tforLoopPc) {
  Proto *p = cl->p;
  if (tforLoopPc <= 0 || tforLoopPc >= p->sizecode) return 0;
  Instruction callInst = p->code[tforLoopPc - 1];
  if (GET_OPCODE(callInst) != OP_TFORCALL) return 0;
  int forBaseReg = GETARG_A(callInst);
  const TValue *fn = ci->u.l.base + forBaseReg;
  if (ttislcf(fn)) {
    if (fvalue(fn) == zlua_ipairsaux_fn())
      return zlua_jit::ExecOrCompileLoopImpl(L, ci, cl, tforLoopPc, zlua_jit::LOOP_IPAIRS);
    if (fvalue(fn) == zlua_base_fns()->fn_next)
      return zlua_jit::ExecOrCompileLoopImpl(L, ci, cl, tforLoopPc, zlua_jit::LOOP_PAIRS);
  }
  return 0;
}

void zlua_jit_get_stats (lua_State *L, ZLuaJitStats *out) {
  if (!out) return;
  memset(out, 0, sizeof(*out));
  out->enabled = 1u;
  if (!L || !G(L)) return;
  global_State *g = G(L);
  out->disabled = g->zlua_jit_disabled ? 1u : 0u;
  auto *pool = zlua_jit::StatePool(g);
  if (!pool) return;
  zlua_jit::ArenaLock lock;
  (void)lock;
  out->compiled_loops = pool->compiledLoops;
  out->failed_loops = pool->failedLoops;
  out->active_loops = pool->activeLoops;
  out->code_cap = (uint64_t)pool->arena.totalCap;
  uint64_t liveBytes = 0;
  for (size_t i = 0; i < pool->allocs.size(); ++i) {
    if (!pool->allocs[i].retired) liveBytes += (uint64_t)pool->allocs[i].block.size;
  }
  out->code_bytes = liveBytes;
  out->entries = pool->entries;
  out->deopts = pool->deopts;
  out->retires = pool->retires;
  out->direct_c_compiled = pool->directCCompiled;
  out->direct_c_failed = pool->directCFailed;
  memcpy(out->bailout_by_op, pool->bailoutByOp, sizeof(out->bailout_by_op));
}

void ZLUA_JIT_NOINLINE zlua_jit_try_compile_direct_c (lua_State *L, Proto *p) {
  if (!p || p->zlua_jit_c_sig != ZLUA_JIT_CSIG_NONE || G(L)->zlua_in_jit_loop) return;
  p->zlua_hot_count = 0;
  zlua_jit::DirectCIR ir;
  if (!zlua_jit::AnalyzeDirectC(p, ir)) {
    p->zlua_jit_c_sig = ZLUA_JIT_CSIG_FAILED;
    if (auto *pool = zlua_jit::StatePool(G(L))) ++pool->directCFailed;
    return;
  }
  auto *pool = zlua_jit::EnsureCodePool(G(L));
  if (!pool || !pool->CanPublish()) return;
  void *fn = NULL;
#if ZLUA_JIT_ARCH_X64
  fn = zlua_jit::EmitDirectCX64(pool, ir);
#elif ZLUA_JIT_ARCH_ARM64
  fn = zlua_jit::EmitDirectCARM64(pool, ir);
#endif
  if (fn) {
    p->zlua_jit_native_c = fn;
    p->zlua_jit_c_sig = ir.sig;
    ++pool->directCCompiled;
  }
}

#endif /* ZLUA_VM && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT */

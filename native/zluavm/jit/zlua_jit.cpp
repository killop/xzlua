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
};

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
  uint32_t curLiveMask;
  uint32_t writtenMask;
  uint32_t funcRefMask;          /* bitmask of Lua regs bound as RS_REG_FUNC_REF */
  int      lastSideEffectPc;     /* last pc that wrote an outer reg or executed a side effect */
  int      lastDeoptPc;          /* last pc that can deopt mid-loop */
  static constexpr int kMaxLoopBytecodes = 256;
  uint32_t pcMinUnmatDep[kMaxLoopBytecodes]; /* min originPc of any unmaterialized loop temp read at pc */
  uint32_t pcPreLiveMask[kMaxLoopBytecodes]; /* curLiveMask BEFORE pc executed */
  uint32_t pcWriteMask[kMaxLoopBytecodes];   /* Lua regs written into vregs at pc */

  bool AddGuard (const EntryGuard &g) {
    if (ir->numGuards >= kMaxGuards)
      return false;
    ir->guards[ir->numGuards++] = g;
    return true;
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
        return MayDeopt;
      case JOP_OBJ_SET_I64:
      case JOP_OBJ_SET_F32:
      case JOP_OBJ_SET_F64:
        return WritesExternal;
      case JOP_OBJ_SET_I32:
      case JOP_INDEX_SET:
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
      for (int r = ir->forBaseReg + 4; r < ir->maxLuaReg; ++r) {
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
    if (rk < ir->forBaseReg + 4)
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

  bool EnsureLuaRegLoaded (int r) {
    if (r < 0 || r >= ir->maxLuaReg)
      return false;
    if (r == ir->forBaseReg + 3) {
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = JV_I64;
      regs[r].vreg = kVRegLoopIdx;
      return true;
    }
    if (regs[r].kind != RS_UNKNOWN)
      return CheckRegSafeAfterDeopt(r);

    const TValue *tv = base + r;
    if (ttisinteger(tv)) {
      if (!CheckAndSetVRegType(r, JV_I64)) return false;
      EntryGuard g{};
      g.kind = JG_REG_I64;
      g.vreg = (uint8_t)r;
      g.luaRegOrUv = (uint8_t)r;
      if (!AddGuard(g)) return false;
      curLiveMask |= (1u << r);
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
      regs[r] = {};
      regs[r].kind = RS_VREG;
      regs[r].valType = JV_F64;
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
    const bool unary = op == OP_UNM;
    const bool division = op == OP_IDIV || op == OP_MOD;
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
      if (op != OP_ADD && op != OP_SUB && !unary) return false;
      tag = lhs.fullTt;
      unsigned int flag = unary ? ZLUA_VTYPE_COMP_NEG :
                          (op == OP_ADD ? ZLUA_VTYPE_COMP_ADD : ZLUA_VTYPE_COMP_SUB);
      if ((zlua_vtype_get_flags(L, tag) & flag) == 0) return false;
      out.op = unary ? JOP_NEG_ZVEC3 : (op == OP_ADD ? JOP_ADD_ZVEC3 : JOP_SUB_ZVEC3);
      out.srcA = lhs.vreg;
      out.srcB = rhs.vreg;
    }
    else
#endif
    {
      if (type != JV_I64 && type != JV_F64) return false;
      if (!unary) {
        if (rhs.valType != JV_I64 && rhs.valType != JV_F64) return false;
        if (rhs.valType == JV_F64) type = JV_F64;
      }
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
        case OP_IDIV: out.op = JOP_IDIV_I64; break;
        case OP_MOD: out.op = JOP_MOD_I64; break;
        default: return false;
      }
      if (division && out.PlanDivision().CanFail() &&
          (!IsRegMaterializedForDeopt(b) || !IsRegMaterializedForDeopt(c)))
        return false;
    }

    if (!CheckAndSetVRegType(dst, type, tag) || !AddOp(out)) return false;
    regs[dst] = {};
    regs[dst].kind = RS_VREG;
    regs[dst].valType = type;
    regs[dst].vreg = out.dst;
    regs[dst].fullTt = tag;
    regs[dst].originPc = out.luaPc;
    return true;
  }

  bool Build (int loopStartPc, int forLoopPc, int forBaseReg) {
    /* Bounds-check PCs and maxstacksize BEFORE touching any fixed-size arrays! */
    if (p == NULL || loopStartPc < 0 || loopStartPc >= forLoopPc || forLoopPc >= p->sizecode)
      return false;
    if (forLoopPc - loopStartPc > kMaxLoopBytecodes)
      return false;
    if (forBaseReg < 0 || p->maxstacksize <= forBaseReg + 3 || p->maxstacksize > kMaxVRegs - 6)
      return false;

    const uint32_t curEpoch = G(L)->zlua_ic_epoch;
    memset(ir, 0, sizeof(*ir));
    ir->code = p->code;
    ir->loopStartPc = loopStartPc;
    ir->forLoopPc = forLoopPc;
    ir->forBaseReg = forBaseReg;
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
    }
    curLiveMask = 0;
    writtenMask = 0;
    funcRefMask = 0;
    lastSideEffectPc = -1;
    lastDeoptPc = -1;
    for (int i = 0; i < kMaxLoopBytecodes; ++i) {
      pcMinUnmatDep[i] = 0xFFFFFFFFu;
      pcPreLiveMask[i] = 0;
      pcWriteMask[i] = 0;
    }

    if (!ttisinteger(base + forBaseReg) || !ttisinteger(base + forBaseReg + 1) || !ttisinteger(base + forBaseReg + 2))
      return false;
    lua_Integer step = ivalue(base + forBaseReg + 2);
    if (step == 0)
      return false;
    ir->stepSign = (step > 0) ? 1 : -1;

    /* Pre-scan: ensure no branches, calls to arbitrary Lua functions, or inner-closure captures of modified regs. */
    uint32_t preWriteMask = 0;
    bool hasAnyCall = false;
    for (int pc = loopStartPc; pc < forLoopPc; ++pc) {
      Instruction inst = p->code[pc];
      OpCode op = GET_OPCODE(inst);
      int a = GETARG_A(inst);
      switch (op) {
        case OP_MOVE: case OP_LOADK: case OP_GETUPVAL:
        case OP_GETTABUP: case OP_GETTABLE:
        case OP_ADD: case OP_SUB: case OP_MUL: case OP_IDIV: case OP_MOD: case OP_UNM:
          if (a < 32) preWriteMask |= (1u << a);
          break;
        case OP_SELF:
          if (a < 32) preWriteMask |= (1u << a);
          if (a + 1 < 32) preWriteMask |= (1u << (a + 1));
          break;
        case OP_SETTABUP: case OP_SETTABLE:
          break;
        case OP_CALL:
          hasAnyCall = true;
          if (GETARG_B(inst) == 0) return false;
          if (GETARG_C(inst) < 1 || GETARG_C(inst) > 2) return false; /* 0 or 1 result only; reject MULTRET (0) */
          if (GETARG_C(inst) == 2 && a < 32) preWriteMask |= (1u << a);
          break;
        default:
          return false;
      }
    }
    /* Reject if any inner proto captures a register written inside this loop
    ** (or ANY outer local if the loop invokes C# calls that could invoke closures). */
    for (int pi = 0; pi < p->sizep; ++pi) {
      const Proto *sub = p->p[pi];
      for (int ui = 0; ui < sub->sizeupvalues; ++ui) {
        if (sub->upvalues[ui].instack && sub->upvalues[ui].idx < 32) {
          uint32_t bit = 1u << sub->upvalues[ui].idx;
          if ((preWriteMask & bit) != 0)
            return false;
          if (hasAnyCall && sub->upvalues[ui].idx < forBaseReg)
            return false;
        }
      }
    }
    /* Reject if loop overwrites its own control variables OR external loop index (forBase..forBase+3). */
    if ((preWriteMask & (0xFu << forBaseReg)) != 0)
      return false;

    /* Pre-load any outer local (r < forBaseReg) that is written in the loop so even iteration-1 deopt is 100% sound. */
    for (int r = 0; r < forBaseReg; ++r) {
      if ((preWriteMask & (1u << r)) != 0) {
        if (!EnsureLuaRegLoaded(r))
          return false;
      }
    }

    /* Main single-pass IR lowering over [loopStartPc .. forLoopPc - 1]. */
    for (int pc = loopStartPc; pc < forLoopPc; ++pc) {
      pcPreLiveMask[pc - loopStartPc] = curLiveMask;
      Instruction inst = p->code[pc];
      OpCode op = GET_OPCODE(inst);
      int a = GETARG_A(inst);
      const ZLuaICSlot *ic = icTab + pc;
      if (a < 0 || a >= ir->maxLuaReg || !CheckNotFuncRef(a))
        return false;

      if (op == OP_MOVE) {
        int b = GETARG_B(inst);
        if (!EnsureLuaRegLoaded(b)) return false;
        NoteRegReadAtPc(pc, b);
        const RegAbs src = regs[b];
        if (src.kind == RS_IMM_I64 || src.kind == RS_IMM_F64) {
          if (a < forBaseReg) {
            IROp iop{};
            iop.dst = (uint8_t)a;
            iop.luaPc = (uint32_t)pc;
            iop.deoptRestartPc = (uint32_t)pc;
            if (src.kind == RS_IMM_I64) {
              if (!CheckAndSetVRegType(a, JV_I64)) return false;
              iop.op = JOP_LOAD_IMM_I64; iop.immI64 = src.immI64;
            }
            else {
              if (!CheckAndSetVRegType(a, JV_F64)) return false;
              iop.op = JOP_LOAD_IMM_F64; iop.immF64 = src.immF64;
            }
            if (!AddOp(iop)) return false;
            regs[a] = {};
            regs[a].kind = RS_VREG;
            regs[a].valType = ir->vregType[a];
            regs[a].vreg = (uint8_t)a;
            regs[a].originPc = (uint32_t)pc;
          }
          else {
            regs[a] = src;
            /* Preserve src.originPc if source register is an unmaterialized loop temp
            ** so pre-call deopt replay cannot assume OP_MOVE alone reconstructs it. */
            if (IsRegMaterializedForDeopt(b))
              regs[a].originPc = (uint32_t)pc;
          }
          continue;
        }
        if (src.kind == RS_REG_FUNC_REF || src.kind == RS_CONST_TABLE || src.kind == RS_CONST_CCLOSURE ||
            src.kind == RS_IMM_STR) {
          if (a < forBaseReg)
            return false; /* Cannot spill non-scalar values back to outer locals. */
          regs[a] = src;
          if (IsRegMaterializedForDeopt(b))
            regs[a].originPc = (uint32_t)pc;
          continue;
        }
        if (src.kind == RS_VREG) {
          /* Always emit a true register move (never alias mutable vregs across OP_MOVE!). */
          if (src.valType == JV_PTR) {
            if (a < forBaseReg)
              return false; /* Cannot spill raw Il2CppObject* back to Lua TValue. */
            if (src.vreg < ir->maxLuaReg && (preWriteMask & (1u << src.vreg)) != 0)
              return false;
            /* Immutable hoisted object pointer (outer local or upval): safe to alias for call/field arg setup. */
            regs[a] = src;
            if (IsRegMaterializedForDeopt(b))
              regs[a].originPc = (uint32_t)pc;
            continue;
          }
          IROp iop{};
          iop.dst = (uint8_t)a;
          iop.srcA = src.vreg;
          iop.luaPc = (uint32_t)pc;
          iop.deoptRestartPc = (uint32_t)pc;
          if (src.valType == JV_I64) {
            if (!CheckAndSetVRegType(a, JV_I64)) return false;
            iop.op = JOP_MOVE_I64;
          }
          else if (src.valType == JV_F64) {
            if (!CheckAndSetVRegType(a, JV_F64)) return false;
            iop.op = JOP_MOVE_F64;
          }
          else if (src.valType == JV_ZVEC3) {
            if (!CheckAndSetVRegType(a, JV_ZVEC3, src.fullTt)) return false;
            iop.op = JOP_MOVE_ZVEC3;
          }
          else return false;
          if (!AddOp(iop)) return false;
          regs[a] = {};
          regs[a].kind = RS_VREG;
          regs[a].valType = ir->vregType[a];
          regs[a].vreg = (uint8_t)a;
          regs[a].fullTt = ir->vregFullTt[a];
          regs[a].originPc = (uint32_t)pc;
          continue;
        }
        return false;
      }

      if (op == OP_LOADK) {
        int bx = GETARG_Bx(inst);
        if (bx < 0 || bx >= p->sizek) return false;
        const TValue *kv = k + bx;
        if (!DecodeConstant(kv, regs[a])) return false;
        regs[a].originPc = (uint32_t)pc;
        if (a >= forBaseReg) regs[a].literal = kv;
        /* If writing to an outer local (< forBaseReg), materialize into its vreg. */
        if (a < forBaseReg) {
          IROp iop{};
          iop.dst = (uint8_t)a;
          iop.luaPc = (uint32_t)pc;
          iop.deoptRestartPc = (uint32_t)pc;
          if (regs[a].kind == RS_IMM_I64) {
            if (!CheckAndSetVRegType(a, JV_I64)) return false;
            iop.op = JOP_LOAD_IMM_I64; iop.immI64 = regs[a].immI64;
          }
          else if (regs[a].kind == RS_IMM_F64) {
            if (!CheckAndSetVRegType(a, JV_F64)) return false;
            iop.op = JOP_LOAD_IMM_F64; iop.immF64 = regs[a].immF64;
          }
          else return false;
          if (!AddOp(iop)) return false;
          regs[a].kind = RS_VREG;
          regs[a].vreg = (uint8_t)a;
        }
        continue;
      }

      if (op == OP_GETUPVAL) {
        int uvIdx = GETARG_B(inst);
        if (uvIdx < 0 || uvIdx >= cl->p->sizeupvalues || uvIdx >= 64) return false;
        const TValue *uv = cl->upvals[uvIdx]->v;
        regs[a] = {};
        regs[a].originPc = (uint32_t)pc;
        if (ttisfulluserdata(uv) && uvalue(uv)->metatable != NULL) {
          if (a < forBaseReg) return false; /* Cannot spill raw object ptr to outer local. */
          int v = HoistUpvalObj(uvIdx, uvalue(uv)->metatable);
          if (v < 0) return false;
          regs[a].kind = RS_VREG;
          regs[a].valType = JV_PTR;
          regs[a].vreg = (uint8_t)v;
          regs[a].ptr = uvalue(uv)->metatable;
          continue;
        }
#if ZLUA_VM_INLINE_VEC
        if (ttis_zvec3(uv)) {
          int v = HoistUpvalVec3(uvIdx);
          if (v < 0) return false;
          if (a < forBaseReg) {
            if (!CheckAndSetVRegType(a, JV_ZVEC3, rttype(uv))) return false;
            IROp iop{};
            iop.op = JOP_MOVE_ZVEC3;
            iop.dst = (uint8_t)a;
            iop.srcA = (uint8_t)v;
            iop.luaPc = (uint32_t)pc;
            iop.deoptRestartPc = (uint32_t)pc;
            if (!AddOp(iop)) return false;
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
          if (a < forBaseReg) return false;
          if (!GuardUpvalTable(uvIdx, hvalue(uv))) return false;
          regs[a].kind = RS_CONST_TABLE;
          regs[a].ptr = hvalue(uv);
          continue;
        }
        return false;
      }

      if (op == OP_GETTABUP) {
        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return false;
        int uvIdx = GETARG_B(inst);
        if (uvIdx < 0 || uvIdx >= 64 || uvIdx >= cl->p->sizeupvalues)
          return false;
        RegAbs key;
        if (!ResolveRK(GETARG_C(inst), key)) return false;
        NoteRegReadAtPc(pc, GETARG_C(inst));

        if (ic->kind == ZLUA_IC_LUA_TABLE_SLOT) {
          if (a < forBaseReg) return false;
          /* Verify table identity AND shape_ver BEFORE dereferencing ic->ptrB (prevents UAF after rehash!). */
          const TValue *uv = cl->upvals[uvIdx]->v;
          if (!ttistable(uv) || hvalue(uv) != (const Table *)ic->ptrA)
            return false;
          if (hvalue(uv)->zlua_shape_ver != ic->u32A)
            return false;
          const TValue *sv = (const TValue *)ic->ptrB;
          if (ttisCclosure(sv) && (clCvalue(sv)->xzMethod || clCvalue(sv)->xzInvoke)) {
            if (!GuardUpvalTable(uvIdx,ic->ptrA) || !GuardTableShape(hvalue(uv),ic->u32A))
              return false;
            hvalue(uv)->zlua_ic_cached |= ZLUA_WATCH_VERSION;
            regs[a] = {};
            regs[a].kind = RS_CONST_CCLOSURE;
            regs[a].ptr = clCvalue(sv);
            regs[a].originPc = (uint32_t)pc;
            continue;
          }
          if (!ttistable(sv)) return false;
          EntryGuard g{};
          g.kind = JG_UPVAL_TABLE_CHAIN;
          g.vreg = 0xFF;
          g.luaRegOrUv = (uint8_t)uvIdx;
          g.u32A = ic->u32A; /* expected shape_ver */
          g.ptrA = ic->ptrA; /* expected Table* */
          g.ptrB = ic->ptrB; /* slot TValue* */
          g.ptrC = hvalue(sv);
          if (!AddGuard(g)) return false;
          regs[a] = {};
          regs[a].kind = RS_CONST_TABLE;
          regs[a].ptr = hvalue(sv);
          regs[a].originPc = (uint32_t)pc;
          continue;
        }
        if (ic->kind >= ZLUA_IC_STATIC_FIELD_I32 && ic->kind <= ZLUA_IC_STATIC_FIELD_F64) {
          const Table *ht = (const Table *)ic->ptrA;
          if (!GuardUpvalTable(uvIdx, ic->ptrA)) return false;
          if (!GuardTableShape(ht, ic->u32A)) return false;
          if (!EmitStaticFieldGet(a, ic, pc)) return false;
          continue;
        }
        if (ic->kind == ZLUA_IC_STATIC_METHOD) {
          if (a < forBaseReg) return false;
          const Table *ht = (const Table *)ic->ptrA;
          if (ht == NULL || ht->metatable == NULL || ht->metatable->zlua_mt_kind == 0)
            return false;
          if (!GuardUpvalTable(uvIdx, ic->ptrA)) return false;
          if (!GuardTableShape(ht, ic->u32A)) return false;
          const TValue *mtIdx = zlua_mt_index(G(L), ht->metatable);
          if (!ttistable(mtIdx) || !GuardTableShape(hvalue(mtIdx), ic->u32B)) return false;
          const TValue *sv = (const TValue *)ic->ptrB;
          if (!ttisCclosure(sv)) return false;
          regs[a] = {};
          regs[a].kind = RS_CONST_CCLOSURE;
          regs[a].ptr = clCvalue(sv);
          regs[a].originPc = (uint32_t)pc;
          continue;
        }
        if ((ic->kind >= ZLUA_IC_OBJ_FIELD_I32 && ic->kind <= ZLUA_IC_OBJ_FIELD_F64) ||
            ic->kind == ZLUA_IC_OBJ_FIELD_ZVEC3) {
          int objVReg = HoistUpvalObj(uvIdx, ic->ptrA, ic->ptrF);
          if (objVReg < 0) return false;
          if (!EmitFieldGetFromObj(a, objVReg, ic, pc)) return false;
          continue;
        }
        ZLuaIndexLayout layout;
        if (zlua_ic_index_layout(ic, 0, &layout)) {
          if (!IsRegMaterializedForDeopt(GETARG_C(inst)))
            return false;
          int objVReg = HoistUpvalObj(uvIdx, ic->ptrA, ic->ptrF);
          if (objVReg < 0) return false;
          if (!EmitIndex(a, objVReg, ic, layout, key, NULL, pc)) return false;
          continue;
        }
        return false;
      }

      if (op == OP_GETTABLE) {
        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return false;
        int rb = GETARG_B(inst);
        if (!EnsureLuaRegLoaded(rb)) return false;
        const RegAbs tbl = regs[rb];
        RegAbs key;
        if (!ResolveRK(GETARG_C(inst), key)) return false;
        NoteRegReadAtPc(pc, rb);
        NoteRegReadAtPc(pc, GETARG_C(inst));

        if (ic->kind == ZLUA_IC_LUA_TABLE_SLOT) {
          if (a < forBaseReg) return false;
          if (tbl.kind != RS_CONST_TABLE || tbl.ptr != ic->ptrA) return false;
          /* Verify table shape_ver BEFORE dereferencing ic->ptrB (prevents UAF after rehash!). */
          if (((const Table *)ic->ptrA)->zlua_shape_ver != ic->u32A) return false;
          const TValue *sv = (const TValue *)ic->ptrB;
          if (!ttistable(sv)) return false;
          EntryGuard g{};
          g.kind = JG_TABLE_SLOT_TABLE;
          g.vreg = 0xFF;
          g.u32A = ic->u32A;
          g.ptrA = ic->ptrA;
          g.ptrB = ic->ptrB;
          g.ptrC = hvalue(sv);
          if (!AddGuard(g)) return false;
          regs[a] = {};
          regs[a].kind = RS_CONST_TABLE;
          regs[a].ptr = hvalue(sv);
          regs[a].originPc = (uint32_t)pc;
          continue;
        }
        if (ic->kind >= ZLUA_IC_STATIC_FIELD_I32 && ic->kind <= ZLUA_IC_STATIC_FIELD_F64) {
          if (tbl.kind != RS_CONST_TABLE || tbl.ptr != ic->ptrA) return false;
          if (!GuardTableShape((const Table *)ic->ptrA, ic->u32A)) return false;
          if (!EmitStaticFieldGet(a, ic, pc)) return false;
          continue;
        }
#if ZLUA_VM_INLINE_VEC
        if (ic->kind == ZLUA_IC_ZVEC_FIELD) {
          if (tbl.kind != RS_VREG || tbl.valType != JV_ZVEC3 || tbl.fullTt != (int32_t)ic->u32B)
            return false;
          if (!CheckAndSetVRegType(a, JV_F64)) return false;
          IROp iop{};
          iop.op = JOP_ZVEC3_GET_COMP;
          iop.dst = (uint8_t)a;
          iop.srcA = tbl.vreg;
          iop.u32A = ic->u32A; /* 0=x, 1=y, 2=z */
          iop.luaPc = (uint32_t)pc;
          iop.deoptRestartPc = (uint32_t)pc;
          if (!AddOp(iop)) return false;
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
          if (tbl.kind != RS_VREG || tbl.valType != JV_PTR || tbl.ptr != ic->ptrA) return false;
          if (!EmitFieldGetFromObj(a, tbl.vreg, ic, pc)) return false;
          continue;
        }
        ZLuaIndexLayout layout;
        if (zlua_ic_index_layout(ic, 0, &layout)) {
          if (tbl.kind != RS_VREG || tbl.valType != JV_PTR || tbl.ptr != ic->ptrA) return false;
          if (!IsRegMaterializedForDeopt(rb) || !IsRegMaterializedForDeopt(GETARG_C(inst)))
            return false; /* Unmaterialized temp tbl/key cannot resume at pc on bounds deopt. */
          if (!EmitIndex(a, tbl.vreg, ic, layout, key, NULL, pc)) return false;
          continue;
        }
        return false;
      }

      if (op == OP_SETTABUP) {
        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return false;
        int uvIdx = a;
        RegAbs key, val;
        if (!ResolveRK(GETARG_B(inst), key) || !ResolveRK(GETARG_C(inst), val))
          return false;
        NoteRegReadAtPc(pc, GETARG_B(inst));
        NoteRegReadAtPc(pc, GETARG_C(inst));
        int objVReg = HoistUpvalObj(uvIdx, ic->ptrA, ic->ptrF);
        if (objVReg < 0) return false;
        if (ic->kind >= ZLUA_IC_OBJ_FIELD_I32 && ic->kind <= ZLUA_IC_OBJ_FIELD_F64) {
          if (ic->kind == ZLUA_IC_OBJ_FIELD_I32 && !IsRegMaterializedForDeopt(GETARG_C(inst)))
            return false;
          if (!EmitFieldSetOnObj(objVReg, ic, val, pc)) return false;
          continue;
        }
        ZLuaIndexLayout layout;
        if (zlua_ic_index_layout(ic, 1, &layout)) {
          if (!IsRegMaterializedForDeopt(GETARG_B(inst)) || !IsRegMaterializedForDeopt(GETARG_C(inst)))
            return false;
          if (!EmitIndex(-1, objVReg, ic, layout, key, &val, pc)) return false;
          continue;
        }
        return false;
      }

      if (op == OP_SETTABLE) {
        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return false;
        if (!EnsureLuaRegLoaded(a)) return false;
        const RegAbs tbl = regs[a];
        RegAbs key, val;
        if (!ResolveRK(GETARG_B(inst), key) || !ResolveRK(GETARG_C(inst), val))
          return false;
        NoteRegReadAtPc(pc, a);
        NoteRegReadAtPc(pc, GETARG_B(inst));
        NoteRegReadAtPc(pc, GETARG_C(inst));
        if (tbl.kind != RS_VREG || tbl.valType != JV_PTR || tbl.ptr != ic->ptrA)
          return false;
        if (ic->kind >= ZLUA_IC_OBJ_FIELD_I32 && ic->kind <= ZLUA_IC_OBJ_FIELD_F64) {
          if (ic->kind == ZLUA_IC_OBJ_FIELD_I32 &&
              (!IsRegMaterializedForDeopt(a) || !IsRegMaterializedForDeopt(GETARG_C(inst))))
            return false;
          if (!EmitFieldSetOnObj(tbl.vreg, ic, val, pc)) return false;
          continue;
        }
        ZLuaIndexLayout layout;
        if (zlua_ic_index_layout(ic, 1, &layout)) {
          if (!IsRegMaterializedForDeopt(a) || !IsRegMaterializedForDeopt(GETARG_B(inst)) ||
              !IsRegMaterializedForDeopt(GETARG_C(inst)))
            return false;
          if (!EmitIndex(-1, tbl.vreg, ic, layout, key, &val, pc)) return false;
          continue;
        }
        return false;
      }

      if (op == OP_SELF) {
        if (ic->epoch != curEpoch || ic->kind != ZLUA_IC_OBJ_METHOD)
          return false;
        if (a < forBaseReg || a + 1 >= ir->maxLuaReg || !CheckNotFuncRef(a + 1))
          return false;
        int rb = GETARG_B(inst);
        if (!EnsureLuaRegLoaded(rb)) return false;
        NoteRegReadAtPc(pc, rb);
        const RegAbs recv = regs[rb];
        if (recv.kind != RS_VREG || recv.valType != JV_PTR || recv.ptr != ic->ptrA)
          return false;
        const Table *mt = (const Table *)ic->ptrA;
        if (mt == NULL || !zlua_ic_dispatchable(mt))
          return false;
        const TValue *mtIdx = zlua_mt_index(G(L), mt);
        if (!ttistable(mtIdx) || !GuardTableShape(hvalue(mtIdx), ic->u32A))
          return false;
        const TValue *mv = (const TValue *)ic->ptrB;
        if (!ttisCclosure(mv)) return false;
        regs[a + 1] = recv;
        if (IsRegMaterializedForDeopt(rb))
          regs[a + 1].originPc = (uint32_t)pc;
        regs[a] = {};
        regs[a].kind = RS_CONST_CCLOSURE;
        regs[a].ptr = clCvalue(mv);
        regs[a].originPc = ((int)recv.originPc >= loopStartPc && (int)recv.originPc < pc) ? recv.originPc : (uint32_t)pc;
        continue;
      }

      if (op == OP_ADD || op == OP_SUB || op == OP_MUL || op == OP_UNM ||
          op == OP_IDIV || op == OP_MOD) {
        if (!EmitArithmetic(inst, pc)) return false;
        continue;
      }

      if (op == OP_CALL) {
        if (ic->epoch != curEpoch || ic->kind == ZLUA_IC_EMPTY)
          return false;
        int b = GETARG_B(inst);
        int nres = GETARG_C(inst) - 1;
        if (a + b > ir->maxLuaReg)
          return false;
        for (int ai = a; ai < a + b; ++ai) {
          if (!CheckRegSafeAfterDeopt(ai))
            return false;
        }
        const RegAbs callee = regs[a];
        uint32_t restartPc = ((int)callee.originPc >= loopStartPc && (int)callee.originPc <= pc) ? callee.originPc : (uint32_t)pc;

#if ZLUA_VM_INLINE_VEC
        if (ic->kind == ZLUA_IC_CALL_CTOR_F3) {
          if (callee.kind != RS_CONST_TABLE || callee.ptr != ic->ptrA || b != 4 || (ic->flags & 4) == 0)
            return false;
          if ((ic->aux16 & ZLUA_VTYPE_TRIVIAL_CTOR) == 0)
            return false;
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
            return false;
          }
          if (nres > 0 && !CheckAndSetVRegType(a, JV_ZVEC3, (int32_t)ic->u32B))
            return false;
          if (!AddOp(iop)) return false;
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
          return false;

        /* A callback can inspect caller locals even without invalidating the IC. */
        for (int r = forBaseReg + 4; r < a; ++r) {
          if (!IsRegMaterializedForDeopt(r))
            return false;
        }

        /* Pre-call deopt must safely restart from the call setup without replaying side effects,
        ** reading unmaterialized temps defined before restartPc, or clobbering pre-restart live regs. */
        if ((int)restartPc <= lastSideEffectPc || (int)restartPc <= lastDeoptPc)
          return false;
        if (restartPc == (uint32_t)pc && a >= forBaseReg)
          return false;
        for (int ai = a; ai < a + b; ++ai) {
          if ((int)regs[ai].originPc >= loopStartPc && (int)regs[ai].originPc < (int)restartPc)
            return false;
        }
        const uint32_t liveBeforeRestart = pcPreLiveMask[(int)restartPc - loopStartPc];
        for (int p2 = (int)restartPc; p2 < pc; ++p2) {
          const int p2Off = p2 - loopStartPc;
          if (pcMinUnmatDep[p2Off] < restartPc)
            return false;
          if ((pcWriteMask[p2Off] & liveBeforeRestart) != 0)
            return false;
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
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return false;
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return false;
          iop.op = JOP_CALL_INST_I4_I4_R4;
          iop.srcA = self.vreg;
          if (a0.kind == RS_VREG && a0.valType == JV_I64) iop.srcB = a0.vreg;
          else if (a0.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64 = a0.immI64; }
          else return false;
          if (a1.kind == RS_VREG && a1.valType == JV_I64) iop.srcC = a1.vreg;
          else if (a1.kind == RS_IMM_I64) { iop.srcC = kVRegImm; iop.immI64B = a1.immI64; }
          else return false;
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return false;
        }
        else if (ic->kind == ZLUA_IC_CALL_INST_OBJ_R4 && b == 3) {
          const RegAbs &self = regs[a + 1], &a0 = regs[a + 2];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return false;
          if (a0.kind != RS_VREG || a0.valType != JV_PTR || a0.ptr != ic->ptrE) return false;
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return false;
          if (!RequireObjKlass(a0.vreg, ic->ptrG)) return false;
          iop.op = JOP_CALL_INST_OBJ_R4;
          iop.srcA = self.vreg;
          iop.srcB = a0.vreg;
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return false;
        }
        else if (ic->kind == ZLUA_IC_CALL_INST_I4_R4 && b == 3) {
          const RegAbs &self = regs[a + 1], &a0 = regs[a + 2];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return false;
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return false;
          iop.op = JOP_CALL_INST_I4_R4;
          iop.srcA = self.vreg;
          if (a0.kind == RS_VREG && a0.valType == JV_I64) iop.srcB = a0.vreg;
          else if (a0.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64 = a0.immI64; }
          else return false;
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return false;
        }
        else if (ic->kind == ZLUA_IC_CALL_STATIC_I4_I4_R4 && b == 3) {
          const RegAbs &a0 = regs[a + 1], &a1 = regs[a + 2];
          iop.op = JOP_CALL_STATIC_I4_I4_R4;
          if (a0.kind == RS_VREG && a0.valType == JV_I64) iop.srcA = a0.vreg;
          else if (a0.kind == RS_IMM_I64) { iop.srcA = kVRegImm; iop.immI64 = a0.immI64; }
          else return false;
          if (a1.kind == RS_VREG && a1.valType == JV_I64) iop.srcB = a1.vreg;
          else if (a1.kind == RS_IMM_I64) { iop.srcB = kVRegImm; iop.immI64B = a1.immI64; }
          else return false;
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return false;
        }
#if ZLUA_VM_INLINE_VEC
        else if (ic->kind == ZLUA_IC_CALL_INST_V3_RV3 && b == 3) {
          const RegAbs &self = regs[a + 1], &a0 = regs[a + 2];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return false;
          if (a0.kind != RS_VREG || a0.valType != JV_ZVEC3 || a0.fullTt != (int32_t)ic->u32A) return false;
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return false;
          iop.op = JOP_CALL_INST_V3_RV3;
          iop.srcA = self.vreg;
          iop.srcB = a0.vreg;
          iop.u32B = ic->u32B;
          if (nres > 0 && !CheckAndSetVRegType(a, JV_ZVEC3, (int32_t)ic->u32B)) return false;
        }
#endif
        else if (ic->kind == ZLUA_IC_CALL_INST_STR_R4 && b == 3) {
          const RegAbs &self = regs[a + 1], &a0 = regs[a + 2];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return false;
          // Only embed a checked string owned by this prototype. Never
          // retain the first observed argument of a polymorphic call site.
          if (a0.kind != RS_IMM_STR || !xzlua_valid_text((const TString *)a0.ptr)) return false;
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return false;
          iop.op = JOP_CALL_INST_STR_R4;
          iop.srcA = self.vreg;
          iop.ptrC = a0.ptr; /* TString* */
          if (nres > 0 && !CheckAndSetVRegType(a, JV_I64)) return false;
        }
        else if (ic->kind == ZLUA_IC_CALL_EVENT && b == 4 && nres <= 0) {
          const RegAbs &self = regs[a + 1], &opStr = regs[a + 2], &cb = regs[a + 3];
          if (self.kind != RS_VREG || self.valType != JV_PTR || self.ptr != ic->ptrD) return false;
          if (!RequireObjKlass(self.vreg, ic->ptrF)) return false;
          if (opStr.kind != RS_IMM_STR || opStr.ptr == NULL) return false;
          const TString *ts = (const TString *)opStr.ptr;
          if (ts->shrlen != 1 || (uint8_t)getstr(ts)[0] != (uint8_t)ic->aux16) return false;
          if (cb.kind != RS_REG_FUNC_REF) return false;
          iop.op = JOP_CALL_EVENT;
          iop.dst = 0xFF;
          iop.srcA = self.vreg;
          iop.u32A = cb.luaRegRef;
          iop.ptrC = ic->ptrE; /* eventContext */
        }
        else {
          return false;
        }

        if (!AddOp(iop)) return false;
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

      return false;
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

/* A Proto owns a list of published loops. Each FORLOOP slot borrows one
** entry. Always unlink the slot before returning its allocation to the pool. */
static void SyncLoops (Proto *p, bool failed = false) {
  auto *head = (CompiledLoopMeta *)p->zlua_jit_code;
  p->zlua_jit_loop_pc = head ? head->forLoopPc : -1;
  p->zlua_jit_state = (lu_byte)((p->zlua_jit_state & 0xC0u) |
                       (head ? ZLUA_JIT_STATE_COMPILED :
                               (failed ? ZLUA_JIT_STATE_FAILED : ZLUA_JIT_STATE_NONE)));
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
  SyncLoops(p);
  ReleaseCode(pool, (void *)meta->entry, meta);
}

static CompiledLoopMeta *CompileLoop (lua_State *L, CallInfo *ci, LClosure *cl, int pc) {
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
  if (!builder.Build(start, pc, base)) {
    /* Reconsider unsupported type feedback only after invalidation. */
    slot.kind = ZLUA_IC_FORLOOP_FAILED;
    slot.epoch = g->zlua_ic_epoch;
    SyncLoops(p, true);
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
  meta->next = (CompiledLoopMeta *)p->zlua_jit_code;
  p->zlua_jit_code = meta;
  slot.ptrA = meta;
  slot.epoch = meta->compiledEpoch;
  slot.kind = ZLUA_IC_FORLOOP_COMPILED;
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
    const ZLuaICSlot &slot = p->zlua_ic[meta->forLoopPc];
    if (slot.kind != ZLUA_IC_FORLOOP_COMPILED || slot.ptrA != meta) return;
    if (meta->compiledEpoch != pool->owner->zlua_ic_epoch ||
        (status == ResumeLua && ++meta->consecDeopts >= 16u))
      RetireLoop(pool, p, meta);
    else if (status == 0)
      meta->consecDeopts = 0;
  }
};

/* Keep the native lifetime in a separate frame. Lua error delivery and
** return hooks may throw after the frame and its cleanup have completed. */
static int ZLUA_JIT_NOINLINE RunNativeLoop (CodePool *pool, Proto *p, CompiledLoopMeta *meta,
                                            ZLuaJitExecCtx &ctx) {
  LoopExecution execution(pool);
  ::xzlua_record_entry();
  int status = meta->entry(&ctx);
  execution.Finish(p, meta, status);
  return status;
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
    for (int i = 0; i < p->sizecode; ++i)
      if (GET_OPCODE(p->code[i]) == OP_FORLOOP) p->zlua_ic[i] = {};
  }
  zlua_jit::SyncLoops(p);
  void *direct = p->zlua_jit_native_c;
  p->zlua_jit_native_c = NULL;
  p->zlua_jit_c_sig = ZLUA_JIT_CSIG_NONE;
  p->zlua_hot_count = 0;
  if (direct) zlua_jit::ReleaseCode(pool, direct);
}

int ZLUA_JIT_NOINLINE zlua_jit_exec_or_compile_loop (lua_State *L, CallInfo *ci, LClosure *cl, int forLoopPc) {
  global_State *g = G(L);
  Proto *p = cl->p;
  if (L->hookmask != 0 || !p->zlua_ic || forLoopPc < 0 || forLoopPc >= p->sizecode) return 0;
  auto *pool = zlua_jit::StatePool(g);
  ZLuaICSlot &slot = p->zlua_ic[forLoopPc];
  zlua_jit::CompiledLoopMeta *meta;
  if (slot.kind == ZLUA_IC_FORLOOP_COMPILED) {
    meta = (zlua_jit::CompiledLoopMeta *)slot.ptrA;
    if (!meta || meta->forLoopPc != forLoopPc || !pool) return 0;
    if (pool->owner->zlua_jit_disabled || meta->compiledEpoch != g->zlua_ic_epoch) {
      zlua_jit::RetireLoop(pool, p, meta);
      return 0;
    }
  }
  else {
    if (slot.kind == ZLUA_IC_FORLOOP_FAILED && slot.epoch != g->zlua_ic_epoch) {
      slot = {};
      zlua_jit::SyncLoops(p);
    }
    if (slot.kind != ZLUA_IC_EMPTY || slot.u32A < ZLUA_JIT_HOT_THRESHOLD) return 0;
    if (pool && !pool->CanPublish()) {
      slot.u32A = 0;
      return 0;
    }
    meta = zlua_jit::CompileLoop(L, ci, cl, forLoopPc);
    if (!meta) return 0;
    pool = zlua_jit::StatePool(g);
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

  /* Keep the C frame through error reporting so debug APIs see the CALL.
  ** Leave native execution first, including on re-entry or unwinding. */
  const bool hasExt = meta->hasExternalCalls;
  ZLuaFastFrame frame;
  if (hasExt)
    zlua_fast_enter_frame(L, &frame);
  ctx.base = ci->u.l.base;
  int rc = zlua_jit::RunNativeLoop(pool, p, meta, ctx);
  if (rc == zlua_jit::RaiseException) {
    /* Lua unwinds the C frame with the error object still on the stack. */
    zlua_rt_raise_pending_exc(L, ctx.pendingExc);
  }
  if (rc == zlua_jit::ResumeAfterCall)
    luaD_returnhook(L, L->ci);
  if (hasExt)
    zlua_fast_leave_frame(L, &frame);

  if (rc == 0) {
    /* Loop finished normally: savedpc advances past OP_FORLOOP. */
    ci->u.l.savedpc = p->code + forLoopPc + 1;
    return 1;
  }
  if (ctx.deoptPc >= 0 && ctx.deoptPc < p->sizecode) {
    ci->u.l.savedpc = p->code + ctx.deoptPc;
    return 2;
  }
  return 0;
}

void ZLUA_JIT_NOINLINE zlua_jit_try_compile_direct_c (lua_State *L, Proto *p) {
  if (!p || p->zlua_jit_c_sig != ZLUA_JIT_CSIG_NONE || G(L)->zlua_in_jit_loop) return;
  p->zlua_hot_count = 0;
  zlua_jit::DirectCIR ir;
  if (!zlua_jit::AnalyzeDirectC(p, ir)) {
    p->zlua_jit_c_sig = ZLUA_JIT_CSIG_FAILED;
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
  }
}

#endif /* ZLUA_VM && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT */

/*
** ZLuaVM Embedded Native JIT Compiler:
**   - x86-64: Windows (Win64 ABI), macOS Intel/Universal & Linux (System V AMD64 ABI)
**   - ARM64:  macOS Apple Silicon (MAP_JIT + pthread_jit_write_protect_np), Android & Linux (AAPCS64)
** Hard-gated off (ZLUA_VM_NATIVE_JIT == 0) on iOS, WebGL, and consoles.
*/
#ifndef zlua_jit_h
#define zlua_jit_h

#include <stddef.h>
#include <stdint.h>

#include "../luaconf.h"
#include "../lobject.h"
#include "../lstate.h"

typedef struct ZLuaJitStats {
  uint32_t enabled;
  uint32_t disabled;
  uint64_t compiled_loops;
  uint64_t failed_loops;
  uint64_t active_loops;
  uint64_t code_bytes;
  uint64_t code_cap;
  uint64_t entries;
  uint64_t deopts;
  uint64_t retires;
  uint64_t direct_c_compiled;
  uint64_t direct_c_failed;
  uint32_t bailout_by_op[64];
} ZLuaJitStats;

#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT

#if defined(_M_X64) || defined(__x86_64__)
#define ZLUA_JIT_ARCH_X64 1
#else
#define ZLUA_JIT_ARCH_X64 0
#endif

#if defined(__aarch64__) || defined(__arm64__) || defined(_M_ARM64)
#define ZLUA_JIT_ARCH_ARM64 1
#else
#define ZLUA_JIT_ARCH_ARM64 0
#endif

#define ZLUA_JIT_HOT_THRESHOLD 64

#define ZLUA_JIT_STATE_NONE     0
#define ZLUA_JIT_STATE_COMPILED 1
#define ZLUA_JIT_STATE_FAILED   2
#define ZLUA_JIT_PROTO_SINGLE_FAILED 0x20u

extern "C" lua_CFunction zlua_ipairsaux_fn (void);

/* Direct C#->Lua native entrypoint signatures stored in Proto::zlua_jit_c_sig. */
#define ZLUA_JIT_CSIG_NONE          0
#define ZLUA_JIT_CSIG_I64_I64_RI64  1
#define ZLUA_JIT_CSIG_F64_F64_RF64  2
#define ZLUA_JIT_CSIG_I64_RI64      3
#define ZLUA_JIT_CSIG_V3_RV3        4
#define ZLUA_JIT_CSIG_FAILED        0xFF

typedef int64_t (*ZLuaJitFnI64_I64_RI64)(int64_t a, int64_t b);
typedef double  (*ZLuaJitFnF64_F64_RF64)(double a, double b);
typedef int64_t (*ZLuaJitFnI64_RI64)(int64_t a);
typedef void    (*ZLuaJitFnV3_RV3)(const float *in3, float *out3);

/* Execution context passed into a JIT-compiled OP_FORLOOP native loop. */
typedef struct ZLuaJitExecCtx {
  lua_State *L;
  CallInfo *ci;
  LClosure *cl;
  TValue *base;
  const TValue *k;
  uint32_t *epochPtr;
  void *pendingExc;
  int32_t deoptPc;
  int32_t status; /* reserved; entry returns 0 on completion or a zlua_jit::ExitStatus */
  int32_t pairsStartIdx;
  const void *pairsNodePtr;
} ZLuaJitExecCtx;

typedef int (*ZLuaJitLoopEntry)(ZLuaJitExecCtx *ctx);

/* Lifecycle & VM integration hooks. */
void zlua_jit_close_state (global_State *g);
void zlua_jit_free_proto (lua_State *L, Proto *p);

/*
** Called from OP_FORLOOP in luaV_execute when the loop counter stays in bounds.
** Returns:
**   0 = did not run JIT (interpreter continues normally)
**   1 = JIT completed the loop (ci->u.l.savedpc points past OP_FORLOOP)
**   2 = JIT deoptimized (ci->u.l.savedpc points at exact failing instruction; interpreter resumes)
*/
#if defined(__GNUC__) || defined(__clang__)
#define ZLUA_JIT_NOINLINE __attribute__((noinline))
#elif defined(_MSC_VER)
#define ZLUA_JIT_NOINLINE __declspec(noinline)
#else
#define ZLUA_JIT_NOINLINE
#endif

int ZLUA_JIT_NOINLINE zlua_jit_exec_or_compile_loop (lua_State *L, CallInfo *ci, LClosure *cl, int forLoopPc);
int ZLUA_JIT_NOINLINE zlua_jit_exec_or_compile_tforloop (lua_State *L, CallInfo *ci, LClosure *cl, int tforLoopPc);
void zlua_jit_get_stats (lua_State *L, ZLuaJitStats *out);

/* Called from zlua_fast_pcall_prim when a hot Lua Proto lacks a native C entrypoint. */
void ZLUA_JIT_NOINLINE zlua_jit_try_compile_direct_c (lua_State *L, Proto *p);
static inline void *zlua_jit_direct_entry (lua_State *L, Proto *p) {
  if (p->zlua_jit_c_sig == ZLUA_JIT_CSIG_NONE) {
    if (G(L)->zlua_in_jit_loop || ++p->zlua_hot_count < ZLUA_JIT_HOT_THRESHOLD)
      return NULL;
    zlua_jit_try_compile_direct_c(L, p);
  }
  return G(L)->zlua_jit_pool && !G(L)->zlua_jit_disabled ? p->zlua_jit_native_c : NULL;
}

#else /* ZLUA_VM_NATIVE_JIT == 0 (iOS / WebGL / Consoles / Disabled) */

#define ZLUA_JIT_ARCH_X64 0
#define ZLUA_JIT_ARCH_ARM64 0

#define ZLUA_JIT_CSIG_NONE 0
#define ZLUA_JIT_CSIG_I64_I64_RI64 1
#define ZLUA_JIT_CSIG_F64_F64_RF64 2
#define ZLUA_JIT_CSIG_I64_RI64 3
#define ZLUA_JIT_CSIG_V3_RV3 4
#define ZLUA_JIT_CSIG_FAILED 0xFF

static inline void zlua_jit_close_state (global_State *g) { (void)g; }
static inline void zlua_jit_free_proto (lua_State *L, Proto *p) { (void)L; (void)p; }
static inline int zlua_jit_exec_or_compile_loop (lua_State *L, CallInfo *ci, LClosure *cl, int forLoopPc) {
  (void)L; (void)ci; (void)cl; (void)forLoopPc;
  return 0;
}
static inline int zlua_jit_exec_or_compile_tforloop (lua_State *L, CallInfo *ci, LClosure *cl, int tforLoopPc) {
  (void)L; (void)ci; (void)cl; (void)tforLoopPc;
  return 0;
}
static inline void zlua_jit_get_stats (lua_State *L, ZLuaJitStats *out) {
  (void)L;
  if (out) memset(out, 0, sizeof(*out));
}
static inline void zlua_jit_try_compile_direct_c (lua_State *L, Proto *p) { (void)L; (void)p; }

#endif /* ZLUA_VM && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT */

#endif /* zlua_jit_h */

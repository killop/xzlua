/*
** ZLua sealed-metatable and V3 extreme fast-path helpers.
** Only active when ZLUA_FAST_METATABLE != 0 (defined in luaconf.h).
*/
#ifndef zlua_fastmt_h
#define zlua_fastmt_h

#include <stddef.h>
#include <stdint.h>

#include <luaconf.h>
#include <lua.h>
#include <lobject.h>

#if ZLUA_FAST_METATABLE

#if defined(__cplusplus)
extern "C" {
#endif

#define ZLUA_FASTMT_V2 1
#define ZLUA_FASTMT_V3 1
#define ZLUA_MT_HAS_UNSEAL 1

static inline size_t zlua_cs_str_slot(const void *csStr) {
  return (((uintptr_t)csStr >> 4) ^ ((uintptr_t)csStr >> 10)) & 63u;
}
#ifndef XZ_STANDARD
/* Tagged field/property accessors; VM compares CClosure->f to these. */
LUA_API int zlua_index_getter (lua_State *L);  /* (obj) -> value */
LUA_API int zlua_index_setter (lua_State *L);  /* (obj, value) -> 0 */

/* Tagged method/ctor/event fast-call closures; luaD_precall bypasses CallInfo when eligible. */
LUA_API int zlua_fast_call_static (lua_State *L);
LUA_API int zlua_fast_call_instance (lua_State *L);
LUA_API int zlua_fast_call_overload (lua_State *L);
LUA_API int zlua_fast_call_struct_ctor (lua_State *L);
LUA_API int zlua_fast_call_event (lua_State *L);

#endif
int xzlua_valid_text(const TString *key);

typedef struct ZLuaFastVal {
  int tag; /* 0=void, 1=i64, 2=f64, 3=bool, 4=zvec3, 5=short string, 6=implicit table receiver */
  union {
    lua_Integer i;
    lua_Number n;
    int b;
    TString *key;
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
    struct {
      int fullTt;
      float x;
      float y;
      float z;
    } v3;
#endif
  } u;
} ZLuaFastVal;

#ifndef XZ_STANDARD
typedef struct ZLuaFastBlitInfo {
  uint8_t hdr[32];
  size_t hdrSize;
  const void *payload;
  size_t payloadSize;
  int mtRef;
} ZLuaFastBlitInfo;

typedef struct ZLuaFastCallResult {
  int status; /* 0=fallback to C closure, 1=handled */
  int retTag; /* 0=void, 1=i64, 2=f64, 3=bool, 5=blittable_inline, 6=zvec3, 7=zvec2 */
  union {
    lua_Integer i;
    lua_Number n;
    int b;
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
    struct {
      int fullTt;
      float x;
      float y;
      float z;
    } v3;
#endif
    struct {
      uint8_t buf[96]; /* ByValUserDataHeader + inline payload */
      size_t totalSize;
      int mtRef;
    } blit;
  } u;
} ZLuaFastCallResult;

/* Direct C++ hooks implemented in FastMetatable.cpp. */
LUA_API int zlua_fast_direct_get (lua_State *L, const void *ctx, void *udata,
                                  lua_Integer *outInt, lua_Number *outNum, int *outBool,
                                  ZLuaFastBlitInfo *outBlit);
LUA_API int zlua_fast_direct_set (lua_State *L, const void *ctx, void *udata,
                                  int valTag, lua_Integer intVal, lua_Number numVal, int boolVal);
LUA_API int zlua_fast_array_get (lua_State *L, void *udata, lua_Integer index,
                                 lua_Integer *outInt, lua_Number *outNum, int *outBool);
LUA_API int zlua_fast_array_set (lua_State *L, void *udata, lua_Integer index,
                                 int valTag, lua_Integer intVal, lua_Number numVal, int boolVal);
LUA_API void zlua_fast_invoke_method (lua_State *L, int callKind, const void *ctxOrGroups,
                                      int nargs, const TValue *argv, ZLuaFastCallResult *outRes);
LUA_API void zlua_fast_invoke_indexer_get (lua_State *L, const void *ctx,
                                           const TValue *obj, const TValue *key, ZLuaFastCallResult *outRes);
LUA_API int zlua_fast_invoke_indexer_set (lua_State *L, const void *ctx,
                                          const TValue *obj, const TValue *key, const TValue *val);

typedef struct ZLuaFastFrame {
  void *prevCi;
  ptrdiff_t origTopOff;
} ZLuaFastFrame;

/* Lightweight C CallInfo frame guard for V3 fast-path calls into C# (guarantees LUA_MINSTACK & re-entry safety). */
LUA_API void zlua_fast_enter_frame (lua_State *L, ZLuaFastFrame *frame);
LUA_API void zlua_fast_leave_frame (lua_State *L, const ZLuaFastFrame *frame);

/* After __index/__newindex tables are set on mt, cache them and mark sealed. */
LUA_API void zlua_mt_seal (lua_State *L, int mtIndex);
LUA_API void zlua_mt_seal_kind (lua_State *L, int mtIndex, int kind);
LUA_API void zlua_mt_unseal (lua_State *L, int mtIndex);
#if defined(ZLUA_VM)
LUA_API void zlua_on_table_mutated (lua_State *L, Table *h);
LUA_API uint32_t zlua_table_get_mutation_version (lua_State *L, int tableRef);
LUA_API int zlua_fast_try_push_cs_str (lua_State *L, const void *csStr);
LUA_API void zlua_fast_store_cs_str_top (lua_State *L, const void *csStr);
LUA_API int xzlua_trim_ic (lua_State *L);
LUA_API int xzlua_freeze (lua_State *L);
LUA_API int xzlua_is_frozen (lua_State *L);
LUA_API int xzlua_freeze_batch (lua_State *L);
LUA_API int xzlua_freeze_protos (lua_State *L);
LUA_API int xzlua_memory_stats (lua_State *L);
LUA_API int xzlua_jit_stats (lua_State *L);
#endif

/* Single-lookup strict primitive pops (avoids double index2addr on hot bridges). */
LUA_API int zlua_fast_pop_i32 (lua_State *L, int idx, int32_t *out);
LUA_API int zlua_fast_pop_i64 (lua_State *L, int idx, int64_t *out);
LUA_API int zlua_fast_pop_f64 (lua_State *L, int idx, double *out);

/* Zero-API blittable userdata push + direct registry metatable attach (initializes payload before GC). */
LUA_API void zlua_fast_push_blittable (lua_State *L, int mtRef,
                                       const void *hdr, size_t hdrSize,
                                       const void *payload, size_t payloadSize);

/* Zero-stack LuaTable primitive Get/Set by ASCII key. */
LUA_API int zlua_fast_tbl_get_i32 (lua_State *L, int tableRef, const char *key, size_t len, int32_t *out);
LUA_API int zlua_fast_tbl_get_i64 (lua_State *L, int tableRef, const char *key, size_t len, int64_t *out);
LUA_API int zlua_fast_tbl_get_f64 (lua_State *L, int tableRef, const char *key, size_t len, double *out);
LUA_API int zlua_fast_tbl_get_bool (lua_State *L, int tableRef, const char *key, size_t len, int *out);
LUA_API int zlua_fast_tbl_set_i32 (lua_State *L, int tableRef, const char *key, size_t len, int32_t val);
LUA_API int zlua_fast_tbl_set_i64 (lua_State *L, int tableRef, const char *key, size_t len, int64_t val);
LUA_API int zlua_fast_tbl_set_f64 (lua_State *L, int tableRef, const char *key, size_t len, double val);
LUA_API int zlua_fast_tbl_set_bool (lua_State *L, int tableRef, const char *key, size_t len, int val);

/* ZLuaVM pre-interned TString* table accessors (zero string copy, zero hash, zero GC check). */
LUA_API void *zlua_fast_intern_shortstr (lua_State *L, const char *key, size_t len, int rootTblRef, int slotIdx);
LUA_API int zlua_fast_tbl_get_i32_ts (lua_State *L, int tableRef, const void *ts, int32_t *out);
LUA_API int zlua_fast_tbl_get_i64_ts (lua_State *L, int tableRef, const void *ts, int64_t *out);
LUA_API int zlua_fast_tbl_get_f64_ts (lua_State *L, int tableRef, const void *ts, double *out);
LUA_API int zlua_fast_tbl_get_bool_ts (lua_State *L, int tableRef, const void *ts, int *out);
LUA_API int zlua_fast_tbl_set_i32_ts (lua_State *L, int tableRef, const void *ts, int32_t val);
LUA_API int zlua_fast_tbl_set_i64_ts (lua_State *L, int tableRef, const void *ts, int64_t val);
LUA_API int zlua_fast_tbl_set_f64_ts (lua_State *L, int tableRef, const void *ts, double val);
LUA_API int zlua_fast_tbl_set_bool_ts (lua_State *L, int tableRef, const void *ts, int val);

/* Zero-overhead C#->Lua delegate protected call helpers. */
LUA_API int zlua_fast_pcall_prim (lua_State *L, int errRef, int funcRef,
                                  int nargs, const ZLuaFastVal *args,
                                  int expectedRetTag, ZLuaFastVal *outRet);
LUA_API int zlua_fast_prepare_call (lua_State *L, int errRef, int funcRef, int nargs);
/* After prepare_call and argument marshalling, use the same return convention
** as fast_pcall_prim: OK consumes both slots, -1 keeps the result for conversion,
** positive status keeps the protected error. The caller must not invoke again. */
LUA_API int zlua_fast_pcall_prepared (lua_State *L, int errIdx, int expectedRetTag, ZLuaFastVal *outRet);

/* Zero-stack DelegateCache lookup: reg[cacheRef][func][delegateClass] -> udata. */
LUA_API void *zlua_fast_delegate_cache_get (lua_State *L, int cacheRef, int funcIdx, void *delegateClass);
LUA_API void *zlua_fast_delegate_cache_get_tv (lua_State *L, int cacheRef, const TValue *funcv, void *delegateClass);
LUA_API const TValue *zlua_tbl_getshortstr (const Table *t, const TString *key);

#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
#define ZLUA_VTYPE_COMP_ADD     1u
#define ZLUA_VTYPE_COMP_SUB     2u
#define ZLUA_VTYPE_COMP_NEG     4u
#define ZLUA_VTYPE_TRIVIAL_CTOR 8u

LUA_API int zlua_vtype_register (lua_State *L, void *klass, int mtRef, int dims,
                                 unsigned int flags, char c0, char c1, char c2);
LUA_API unsigned int zlua_vtype_get_flags (lua_State *L, int fullTt);
LUA_API void zlua_vtype_clear_flags_for_mt (lua_State *L, int mtIndex, unsigned int clearMask);
LUA_API void zlua_push_zvec3 (lua_State *L, int fullTt, float x, float y, float z);
LUA_API void zlua_push_zvec2 (lua_State *L, int fullTt, float x, float y);
LUA_API int zlua_try_read_zvec (lua_State *L, int idx, const void *expectedKlass, float *outFloats, int *outDims);
LUA_API int zlua_try_read_zvec_any (lua_State *L, int idx, void **outKlass, float *outFloats, int *outDims);
LUA_API void *zlua_get_zvec_klass (lua_State *L, int idx);
LUA_API void *zlua_box_zvec_to_udata (lua_State *L, int idx, const void *hdrTemplate, size_t hdrSize);
#endif

/* VM helpers: call tagged closures without going through __index / CallInfo. */
LUA_API void zlua_vm_call_getter (lua_State *L, const TValue *f,
                                  const TValue *obj, StkId res);
LUA_API void zlua_vm_call_setter (lua_State *L, const TValue *f,
                                  const TValue *obj, StkId val);
LUA_API void zlua_vm_call_indexer_get (lua_State *L, const TValue *f,
                                       const TValue *obj, const TValue *key, StkId res);
LUA_API void zlua_vm_call_indexer_set (lua_State *L, const TValue *f,
                                       const TValue *obj, const TValue *key, StkId val);
LUA_API void zlua_vm_array_get (lua_State *L, Table *mt, const TValue *obj,
                                const TValue *key, StkId res);
LUA_API void zlua_vm_array_set (lua_State *L, Table *mt, const TValue *obj,
                                const TValue *key, StkId val);
LUA_API int zlua_vm_try_fast_call (lua_State *L, const CClosure *cl, StkId func, int nresults);

#define zlua_is_getter(o) \
  (ttisCclosure(o) && clCvalue(o)->f == zlua_index_getter)

#define zlua_is_setter(o) \
  (ttisCclosure(o) && clCvalue(o)->f == zlua_index_setter)

#define zlua_is_fast_call(f) \
  ((f) == zlua_fast_call_static || (f) == zlua_fast_call_instance || \
   (f) == zlua_fast_call_overload || (f) == zlua_fast_call_struct_ctor || \
   (f) == zlua_fast_call_event)

#endif
#if defined(__cplusplus)
}
#endif

#endif /* ZLUA_FAST_METATABLE */

#endif

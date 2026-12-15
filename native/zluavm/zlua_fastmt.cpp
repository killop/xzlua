/*
** ZLua sealed-metatable and V3 extreme fast-path support for PUC-Rio Lua 5.3 VM.
*/
#define LUA_CORE

#include "lprefix.h"

#include <limits.h>
#include <stdint.h>
#include <string.h>

#include "lua.h"
#include "lauxlib.h"

#include "lapi.h"
#include "ldebug.h"
#include "ldo.h"
#include "lfunc.h"
#include "lgc.h"
#include "lobject.h"
#include "lstate.h"
#include "lstring.h"
#include "ltable.h"
#include "ltm.h"
#include "lvm.h"
#include "zlua_fastmt.h"
#include "zlua_ic.h"
#include "../frame.h"
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
#include "jit/zlua_jit.h"
#endif

#if ZLUA_FAST_METATABLE

/* Defined in lapi.c - thin wrapper around static index2addr. */
TValue *zlua_index2value (lua_State *L, int idx);

#if defined(ZLUA_VM)
ZLuaRuntimeLayout g_zlua_rt_layout = { 0, 0, 0, 0, 0, 0 };

LUA_API void zlua_ic_set_runtime_layout (uint32_t objPtrOffsetInUd,
                                         uint32_t byValPooledOffset,
                                         uint32_t byValPayloadOffset,
                                         uint32_t arrayLenOffset,
                                         uint32_t arrayDataOffset) {
  g_zlua_rt_layout.objPtrOffsetInUd = objPtrOffsetInUd;
  g_zlua_rt_layout.byValPooledOffset = byValPooledOffset;
  g_zlua_rt_layout.byValPayloadOffset = byValPayloadOffset;
  g_zlua_rt_layout.arrayLenOffset = arrayLenOffset;
  g_zlua_rt_layout.arrayDataOffset = arrayDataOffset;
  g_zlua_rt_layout.initialized = 1;
}

LUA_API void zlua_ic_invalidate_all (lua_State *L) {
  if (L != NULL && G(L) != NULL)
    zlua_ic_bump_epoch(L);
}

LUA_API void zlua_ic_invalidate_if_in_jit (lua_State *L) {
  if (L != NULL && G(L) != NULL)
    zlua_jit_invalidate_active(L);
}

#if ZLUA_VM_INLINE_VEC
LUA_API int zlua_vtype_register (lua_State *L, void *klass, int mtRef, int dims,
                                 unsigned int flags, char c0, char c1, char c2) {
  global_State *g = G(L);
  Table *reg = hvalue(&g->l_registry);
  const TValue *mtv = luaH_getint(reg, mtRef);
  uint16_t id;
  if (!ttistable(mtv) || (dims != 2 && dims != 3))
    return 0;
  /* Reuse existing registration if same klass already registered in this state. */
  for (id = 1; id < g->zlua_vtype_count; ++id) {
    if (g->zlua_vtypes[id].klass == klass) {
      int tag = (g->zlua_vtypes[id].dims == 3) ? LUA_TZVEC3_TAG : LUA_TZVEC2_TAG;
      return zvec_make_tt(tag, id);
    }
  }
  if (g->zlua_vtype_count >= 128)
    return 0;
  id = g->zlua_vtype_count++;
  g->zlua_vtypes[id].klass = klass;
  g->zlua_vtypes[id].mt = hvalue(mtv);
  g->zlua_vtypes[id].mtRef = mtRef;
  g->zlua_vtypes[id].dims = (uint8_t)dims;
  g->zlua_vtypes[id].flags = (uint8_t)flags;
  g->zlua_vtypes[id].fieldChar[0] = (uint8_t)c0;
  g->zlua_vtypes[id].fieldChar[1] = (uint8_t)c1;
  g->zlua_vtypes[id].fieldChar[2] = (uint8_t)c2;
  return zvec_make_tt((dims == 3) ? LUA_TZVEC3_TAG : LUA_TZVEC2_TAG, id);
}

LUA_API unsigned int zlua_vtype_get_flags (lua_State *L, int fullTt) {
  uint16_t id = (uint16_t)(((unsigned int)fullTt) >> 8);
  if (id == 0 || id >= G(L)->zlua_vtype_count)
    return 0;
  return G(L)->zlua_vtypes[id].flags;
}

LUA_API void zlua_vtype_clear_flags_for_mt (lua_State *L, int mtIndex, unsigned int clearMask) {
  TValue *o = zlua_index2value(L, mtIndex);
  if (!ttistable(o))
    return;
  Table *targetMt = hvalue(o);
  global_State *g = G(L);
  uint16_t i;
  for (i = 1; i < g->zlua_vtype_count; ++i) {
    if (g->zlua_vtypes[i].mt == targetMt) {
      g->zlua_vtypes[i].flags &= (uint8_t)(~clearMask);
    }
  }
  zlua_ic_invalidate_all(L);
}

LUA_API void zlua_push_zvec3 (lua_State *L, int fullTt, float x, float y, float z) {
  lua_lock(L);
  luaD_checkstack(L, 1);
  setzvec3value(L->top, fullTt, x, y, z);
  L->top++;
  lua_unlock(L);
}

LUA_API void zlua_push_zvec2 (lua_State *L, int fullTt, float x, float y) {
  lua_lock(L);
  luaD_checkstack(L, 1);
  setzvec2value(L->top, fullTt, x, y);
  L->top++;
  lua_unlock(L);
}

LUA_API int zlua_try_read_zvec (lua_State *L, int idx, const void *expectedKlass, float *outFloats, int *outDims) {
  const TValue *o = zlua_index2value(L, idx);
  if (!ttis_zvec(o))
    return 0;
  uint16_t id = zvec_id(o);
  if (id == 0 || id >= G(L)->zlua_vtype_count)
    return 0;
  if (G(L)->zlua_vtypes[id].klass != expectedKlass)
    return -1;
  outFloats[0] = o->value_.v2.x;
  outFloats[1] = o->value_.v2.y;
  if (G(L)->zlua_vtypes[id].dims == 3)
    outFloats[2] = o->z_;
  if (outDims != NULL)
    *outDims = G(L)->zlua_vtypes[id].dims;
  return 1;
}

LUA_API int zlua_try_read_zvec_any (lua_State *L, int idx, void **outKlass, float *outFloats, int *outDims) {
  const TValue *o = zlua_index2value(L, idx);
  if (!ttis_zvec(o))
    return 0;
  uint16_t id = zvec_id(o);
  if (id == 0 || id >= G(L)->zlua_vtype_count)
    return 0;
  if (outKlass != NULL)
    *outKlass = G(L)->zlua_vtypes[id].klass;
  if (outFloats != NULL) {
    outFloats[0] = o->value_.v2.x;
    outFloats[1] = o->value_.v2.y;
    if (G(L)->zlua_vtypes[id].dims == 3)
      outFloats[2] = o->z_;
  }
  if (outDims != NULL)
    *outDims = G(L)->zlua_vtypes[id].dims;
  return 1;
}

LUA_API void *zlua_get_zvec_klass (lua_State *L, int idx) {
  const TValue *o = zlua_index2value(L, idx);
  if (!ttis_zvec(o))
    return NULL;
  uint16_t id = zvec_id(o);
  if (id == 0 || id >= G(L)->zlua_vtype_count)
    return NULL;
  return G(L)->zlua_vtypes[id].klass;
}

LUA_API void *zlua_box_zvec_to_udata (lua_State *L, int idx, const void *hdrTemplate, size_t hdrSize) {
  TValue *o = zlua_index2value(L, idx);
  if (!ttis_zvec(o))
    return NULL;
  uint16_t id = zvec_id(o);
  if (id == 0 || id >= G(L)->zlua_vtype_count)
    return NULL;
  int dims = G(L)->zlua_vtypes[id].dims;
  Table *mt = G(L)->zlua_vtypes[id].mt;
  float vals[3];
  vals[0] = o->value_.v2.x;
  vals[1] = o->value_.v2.y;
  vals[2] = o->z_;
  int onStack = (o >= L->stack && o < L->stack_last);
  ptrdiff_t slotOff = onStack ? savestack(L, o) : 0;
  size_t payloadSize = (size_t)dims * sizeof(float);
  Udata *u = luaS_newudata(L, hdrSize + payloadSize);
  char *dst = (char *)getudatamem(u);
  memcpy(dst, hdrTemplate, hdrSize);
  memcpy(dst + hdrSize, vals, payloadSize);
  if (mt != NULL) {
    u->metatable = mt;
    luaC_objbarrier(L, u, mt);
    if (gfasttm(G(L), mt, TM_GC) != NULL)
      luaC_checkfinalizer(L, obj2gco(u), mt);
  }
  if (onStack) {
    o = restorestack(L, slotOff);
    setuvalue(L, o, u);
  }
  else {
    setuvalue(L, o, u);
    if (L->ci != NULL && L->ci->func != NULL && ttisCclosure(L->ci->func))
      luaC_objbarrier(L, clCvalue(L->ci->func), u);
  }
  luaC_checkGC(L);
  return getudatamem(u);
}
#endif
#endif

LUA_API void zlua_mt_seal_kind (lua_State *L, int mtIndex, int kind) {
  Table *mt;
  const TValue *idx;
  const TValue *nidx;
  TValue *o;
  lua_lock(L);
  o = zlua_index2value(L, mtIndex);
  api_check(L, ttistable(o), "table expected");
  mt = hvalue(o);
  idx = luaH_getshortstr(mt, G(L)->tmname[TM_INDEX]);
  nidx = luaH_getshortstr(mt, G(L)->tmname[TM_NEWINDEX]);
  if (ttisnil(idx) || !ttistable(idx)) {
    lua_unlock(L);
    luaL_error(L, "zlua_mt_seal: __index must be a table");
  }
  if (ttisnil(nidx) || !ttistable(nidx)) {
    lua_unlock(L);
    luaL_error(L, "zlua_mt_seal: __newindex must be a table");
  }
  setobj(L, &mt->zlua_index, idx);
  setobj(L, &mt->zlua_newindex, nidx);
  luaC_barrierback(L, mt, idx);
  luaC_barrierback(L, mt, nidx);
  mt->zlua_mt_kind = (lu_byte)kind;
#if defined(ZLUA_VM)
  /* Dispatch depends on both tables, including entries cleared by GC. */
  hvalue(idx)->zlua_ic_cached |= ZLUA_WATCH_MUTATION;
  hvalue(nidx)->zlua_ic_cached |= ZLUA_WATCH_MUTATION;
#endif
  lua_unlock(L);
}

LUA_API void zlua_mt_seal (lua_State *L, int mtIndex) {
  zlua_mt_seal_kind(L, mtIndex, 1);
}

#if defined(ZLUA_VM)
/* Also used by atomic GC. Do not allocate, call Lua or touch the stack.
** A sealed metatable can itself supply another type's member table. */
static void zlua_invalidate_table (lua_State *L, Table *h, int unseal) {
  if (h->zlua_ic_cached & ZLUA_WATCH_SOURCE) {
    // Private binding tables are not metatables. Their otherwise unused
    // newindex slot keeps the owning metatable alive until revocation.
    h->zlua_ic_cached &= ~ZLUA_WATCH_SOURCE;
    if (ttistable(&h->zlua_newindex)) {
      Table *owner = hvalue(&h->zlua_newindex);
      setnilvalue(&h->zlua_newindex);
      if (owner->zlua_ic_cached & ZLUA_WATCH_XLUA)
        zlua_invalidate_table(L, owner, 1);
      else
        owner->zlua_ic_cached |= ZLUA_WATCH_REVOKED;
    }
  }
  if (h->zlua_ic_cached & ZLUA_WATCH_XLUA) {
    h->zlua_ic_cached = (h->zlua_ic_cached & ~ZLUA_WATCH_XLUA) | ZLUA_WATCH_REVOKED;
    unseal = 1;
  }
  if (unseal) {
    h->zlua_mt_kind = 0;
    setnilvalue(&h->zlua_index);
    setnilvalue(&h->zlua_newindex);
  }
  if (unseal || (h->zlua_ic_cached & ZLUA_WATCH_VERSION))
    zlua_table_advance_version(L, h);
  if (!unseal && !(h->zlua_ic_cached & ZLUA_WATCH_BINDING))
    return;

#if ZLUA_VM_INLINE_VEC
  global_State *g = G(L);
  for (int i = 1; i < g->zlua_vtype_count; ++i) {
    Table *mt = g->zlua_vtypes[i].mt;
    if (mt == h && unseal)
      g->zlua_vtypes[i].flags = 0;
    else if (!mt || !mt->zlua_mt_kind ||
             (hvalue(&mt->zlua_index) != h && hvalue(&mt->zlua_newindex) != h))
      continue;
    /* Force all affected vector accesses through the updated bindings. */
    memset(g->zlua_vtypes[i].fieldChar, 0, sizeof(g->zlua_vtypes[i].fieldChar));
  }
#endif
  zlua_ic_invalidate_all(L);
}

LUA_API void zlua_on_table_mutated (lua_State *L, Table *h) {
  zlua_invalidate_table(L, h, h->zlua_mt_kind != 0);
}

LUA_API uint32_t zlua_table_get_mutation_version (lua_State *L, int tableRef) {
  if (L == NULL || tableRef <= 0)
    return 0;
  const TValue *tv = luaH_getint(hvalue(&G(L)->l_registry), tableRef);
  if (!ttistable(tv))
    return 0;
  Table *h = hvalue(tv);
  if (h->metatable != NULL)
    return 0;
  h->zlua_ic_cached |= ZLUA_WATCH_VERSION;
  if (h->zlua_shape_ver == 0)
    h->zlua_shape_ver = 1;
  return h->zlua_shape_ver;
}

LUA_API int zlua_fast_try_push_cs_str (lua_State *L, const void *csStr) {
  if (L == NULL || csStr == NULL)
    return 0;
  size_t slot = zlua_cs_str_slot(csStr);
  global_State *g = G(L);
  if (g->zlua_cs_str_key[slot] == csStr && g->zlua_cs_str_val[slot] != NULL) {
    lua_lock(L);
    luaD_checkstack(L, 1);
    /* Re-read after luaD_checkstack: stack growth can trigger emergency GC -> luaS_clearcache. */
    TString *ts = g->zlua_cs_str_val[slot];
    if (g->zlua_cs_str_key[slot] != csStr || ts == NULL) {
      lua_unlock(L);
      return 0;
    }
    if (!isLua(L->ci) && L->ci->top < L->top + 1)
      L->ci->top = L->top + 1;
    setsvalue2n(L, L->top, ts);
    L->top++;
    lua_unlock(L);
    return 1;
  }
  return 0;
}

LUA_API void zlua_fast_store_cs_str_top (lua_State *L, const void *csStr) {
  if (L == NULL || csStr == NULL || L->top <= L->ci->func + 1)
    return;
  const TValue *tv = L->top - 1;
  if (!ttisstring(tv))
    return;
  size_t slot = zlua_cs_str_slot(csStr);
  global_State *g = G(L);
  g->zlua_cs_str_key[slot] = csStr;
  g->zlua_cs_str_val[slot] = tsvalue(tv);
}
#endif

LUA_API void zlua_mt_unseal (lua_State *L, int mtIndex) {
  TValue *o;
  lua_lock(L);
  o = zlua_index2value(L, mtIndex);
  if (ttistable(o)) {
    Table *mt = hvalue(o);
#if defined(ZLUA_VM)
    zlua_invalidate_table(L, mt, 1);
#else
    mt->zlua_mt_kind = 0;
    setnilvalue(&mt->zlua_index);
    setnilvalue(&mt->zlua_newindex);
#endif
  }
  lua_unlock(L);
}

static int zlua_fast_frame_sentinel (lua_State *L) {
  (void)L;
  return 0;
}

LUA_API void zlua_fast_enter_frame (lua_State *L, ZLuaFastFrame *frame) {
  StkId frameFunc;
  frame->prevCi = L->ci;
  frame->origTopOff = savestack(L, L->top);
  luaD_checkstack(L, LUA_MINSTACK + 2);
  frameFunc = L->top;
  setfvalue(frameFunc, zlua_fast_frame_sentinel);
  L->top = frameFunc + 1;
  luaD_enterCframe(L, frameFunc, 0);
}

LUA_API void zlua_fast_leave_frame (lua_State *L, const ZLuaFastFrame *frame) {
  L->ci = cast(CallInfo *, frame->prevCi);
  L->top = restorestack(L, frame->origTopOff);
}

LUA_API int zlua_fast_pop_i32 (lua_State *L, int idx, int32_t *out) {
  const TValue *o = zlua_index2value(L, idx);
  if (ttisinteger(o)) {
    lua_Integer v = ivalue(o);
    if (v >= INT32_MIN && v <= INT32_MAX) {
      *out = (int32_t)v;
      return 1;
    }
  }
  return 0;
}

LUA_API int zlua_fast_pop_i64 (lua_State *L, int idx, int64_t *out) {
  const TValue *o = zlua_index2value(L, idx);
  if (ttisinteger(o)) {
    *out = (int64_t)ivalue(o);
    return 1;
  }
  return 0;
}

LUA_API int zlua_fast_pop_f64 (lua_State *L, int idx, double *out) {
  const TValue *o = zlua_index2value(L, idx);
  if (ttisfloat(o)) {
    *out = (double)fltvalue(o);
    return 1;
  }
  if (ttisinteger(o)) {
    *out = (double)ivalue(o);
    return 1;
  }
  return 0;
}

static void zlua_attach_ud_metatable (lua_State *L, Udata *u, int mtRef) {
  const TValue *mtv = luaH_getint(hvalue(&G(L)->l_registry), mtRef);
  if (ttistable(mtv)) {
    Table *mt = hvalue(mtv);
    u->metatable = mt;
    luaC_objbarrier(L, u, mt);
    if (gfasttm(G(L), mt, TM_GC) != NULL)
      luaC_checkfinalizer(L, obj2gco(u), mt);
  }
}

static char *push_blittable(lua_State *L, int mtRef,
                            const void *hdr, size_t hdrSize,
                            const void *payload, size_t payloadSize) {
  lua_lock(L);
  luaD_checkstack(L, 1);
  Udata *u = luaS_newudata(L, hdrSize + payloadSize);
  char *dst = (char *)getudatamem(u);
  memcpy(dst, hdr, hdrSize);
  if (payloadSize > 0 && payload)
    memcpy(dst + hdrSize, payload, payloadSize);
  zlua_attach_ud_metatable(L, u, mtRef);
  setuvalue(L, L->top, u);
  L->top++;
  luaC_checkGC(L);
  lua_unlock(L);
  return dst;
}

LUA_API void zlua_fast_push_blittable (lua_State *L, int mtRef,
                                       const void *hdr, size_t hdrSize,
                                       const void *payload, size_t payloadSize) {
  push_blittable(L,mtRef,hdr,hdrSize,payload,payloadSize);
}

extern "C" void *xzlua_new_packed(lua_State *L, unsigned int size, int ref) {
  uint32_t header[] = {UINT32_MAX,size};
  return push_blittable(L,ref,header,sizeof(header),nullptr,size);
}

#if defined(_MSC_VER)
#define ZLUA_FAST_INLINE static __forceinline
#elif defined(__GNUC__) || defined(__clang__)
#define ZLUA_FAST_INLINE static __inline__ __attribute__((always_inline))
#else
#define ZLUA_FAST_INLINE static
#endif

/* A rooted short key needs no allocation. An ASCII lookup can allocate,
** so check GC after the last use of the slot, even on a miss. Both paths
** use the same conversion, fallback and mutation rules. */
struct ZLuaScalarField {
  Table *table;
  const TValue *slot;

  ZLuaScalarField(lua_State *L, int ref, const void *ts, const char *key, size_t len)
    : table(NULL), slot(NULL) {
    const TValue *tv = luaH_getint(hvalue(&G(L)->l_registry), ref);
    if (!ttistable(tv) || len > LUAI_MAXSHORTLEN || (!ts && !key))
      return;
    table = hvalue(tv);
    TString *str = ts ? cast(TString *, cast(void *, ts)) : luaS_newlstr(L, key, len);
    slot = luaH_getshortstr(table, str);
  }

  template<class Read>
  int get(Read read) const {
    if (!table) return -1;
    if (ttisnil(slot)) return table->metatable ? -1 : 0;
    return read(slot) ? 1 : -1;
  }

  template<class Write>
  int set(lua_State *L, Write write) const {
    if (!table || ttisnil(slot)) return 0;
    invalidateTMcache(table);
    write(cast(TValue *, slot));
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
    zlua_check_table_mutated(L, table);
    zlua_jit_invalidate_active(L);
#endif
    return 1;
  }
};

ZLUA_FAST_INLINE int zlua_field_get_i32 (const ZLuaScalarField& field, int32_t *out) {
  return field.get([out](const TValue *v) {
    if (!ttisinteger(v)) return false;
    lua_Integer n = ivalue(v);
    if (n < INT32_MIN || n > INT32_MAX) return false;
    *out = (int32_t)n;
    return true;
  });
}

LUA_API int zlua_fast_tbl_get_i32 (lua_State *L, int tableRef, const char *key, size_t len, int32_t *out) {
  ZLuaScalarField field(L, tableRef, NULL, key, len);
  int rc = zlua_field_get_i32(field, out);
  if (field.table) luaC_checkGC(L);
  return rc;
}

LUA_API int zlua_fast_tbl_get_i32_ts (lua_State *L, int tableRef, const void *ts, int32_t *out) {
  ZLuaScalarField field(L, tableRef, ts, NULL, 0);
  return zlua_field_get_i32(field, out);
}

ZLUA_FAST_INLINE int zlua_field_set_i32 (lua_State *L, const ZLuaScalarField& field, int32_t val) {
  return field.set(L, [val](TValue *v) { setivalue(v, (lua_Integer)val); });
}

LUA_API int zlua_fast_tbl_set_i32 (lua_State *L, int tableRef, const char *key, size_t len, int32_t val) {
  ZLuaScalarField field(L, tableRef, NULL, key, len);
  int rc = zlua_field_set_i32(L, field, val);
  if (field.table) luaC_checkGC(L);
  return rc;
}

LUA_API int zlua_fast_tbl_set_i32_ts (lua_State *L, int tableRef, const void *ts, int32_t val) {
  ZLuaScalarField field(L, tableRef, ts, NULL, 0);
  return zlua_field_set_i32(L, field, val);
}

ZLUA_FAST_INLINE int zlua_field_get_i64 (const ZLuaScalarField& field, int64_t *out) {
  return field.get([out](const TValue *v) {
    if (!ttisinteger(v)) return false;
    *out = (int64_t)ivalue(v);
    return true;
  });
}

LUA_API int zlua_fast_tbl_get_i64 (lua_State *L, int tableRef, const char *key, size_t len, int64_t *out) {
  ZLuaScalarField field(L, tableRef, NULL, key, len);
  int rc = zlua_field_get_i64(field, out);
  if (field.table) luaC_checkGC(L);
  return rc;
}

LUA_API int zlua_fast_tbl_get_i64_ts (lua_State *L, int tableRef, const void *ts, int64_t *out) {
  ZLuaScalarField field(L, tableRef, ts, NULL, 0);
  return zlua_field_get_i64(field, out);
}

ZLUA_FAST_INLINE int zlua_field_set_i64 (lua_State *L, const ZLuaScalarField& field, int64_t val) {
  return field.set(L, [val](TValue *v) { setivalue(v, (lua_Integer)val); });
}

LUA_API int zlua_fast_tbl_set_i64 (lua_State *L, int tableRef, const char *key, size_t len, int64_t val) {
  ZLuaScalarField field(L, tableRef, NULL, key, len);
  int rc = zlua_field_set_i64(L, field, val);
  if (field.table) luaC_checkGC(L);
  return rc;
}

LUA_API int zlua_fast_tbl_set_i64_ts (lua_State *L, int tableRef, const void *ts, int64_t val) {
  ZLuaScalarField field(L, tableRef, ts, NULL, 0);
  return zlua_field_set_i64(L, field, val);
}

ZLUA_FAST_INLINE int zlua_field_get_f64 (const ZLuaScalarField& field, double *out) {
  return field.get([out](const TValue *v) {
    if (ttisfloat(v)) *out = (double)fltvalue(v);
    else if (ttisinteger(v)) *out = (double)ivalue(v);
    else return false;
    return true;
  });
}

LUA_API int zlua_fast_tbl_get_f64 (lua_State *L, int tableRef, const char *key, size_t len, double *out) {
  ZLuaScalarField field(L, tableRef, NULL, key, len);
  int rc = zlua_field_get_f64(field, out);
  if (field.table) luaC_checkGC(L);
  return rc;
}

LUA_API int zlua_fast_tbl_get_f64_ts (lua_State *L, int tableRef, const void *ts, double *out) {
  ZLuaScalarField field(L, tableRef, ts, NULL, 0);
  return zlua_field_get_f64(field, out);
}

ZLUA_FAST_INLINE int zlua_field_set_f64 (lua_State *L, const ZLuaScalarField& field, double val) {
  return field.set(L, [val](TValue *v) { setfltvalue(v, (lua_Number)val); });
}

LUA_API int zlua_fast_tbl_set_f64 (lua_State *L, int tableRef, const char *key, size_t len, double val) {
  ZLuaScalarField field(L, tableRef, NULL, key, len);
  int rc = zlua_field_set_f64(L, field, val);
  if (field.table) luaC_checkGC(L);
  return rc;
}

LUA_API int zlua_fast_tbl_set_f64_ts (lua_State *L, int tableRef, const void *ts, double val) {
  ZLuaScalarField field(L, tableRef, ts, NULL, 0);
  return zlua_field_set_f64(L, field, val);
}

ZLUA_FAST_INLINE int zlua_field_get_bool (const ZLuaScalarField& field, int *out) {
  return field.get([out](const TValue *v) {
    if (!ttisboolean(v)) return false;
    *out = bvalue(v) ? 1 : 0;
    return true;
  });
}

LUA_API int zlua_fast_tbl_get_bool (lua_State *L, int tableRef, const char *key, size_t len, int *out) {
  ZLuaScalarField field(L, tableRef, NULL, key, len);
  int rc = zlua_field_get_bool(field, out);
  if (field.table) luaC_checkGC(L);
  return rc;
}

LUA_API int zlua_fast_tbl_get_bool_ts (lua_State *L, int tableRef, const void *ts, int *out) {
  ZLuaScalarField field(L, tableRef, ts, NULL, 0);
  return zlua_field_get_bool(field, out);
}

ZLUA_FAST_INLINE int zlua_field_set_bool (lua_State *L, const ZLuaScalarField& field, int val) {
  return field.set(L, [val](TValue *v) { setbvalue(v, val != 0); });
}

LUA_API int zlua_fast_tbl_set_bool (lua_State *L, int tableRef, const char *key, size_t len, int val) {
  ZLuaScalarField field(L, tableRef, NULL, key, len);
  int rc = zlua_field_set_bool(L, field, val);
  if (field.table) luaC_checkGC(L);
  return rc;
}

LUA_API int zlua_fast_tbl_set_bool_ts (lua_State *L, int tableRef, const void *ts, int val) {
  ZLuaScalarField field(L, tableRef, ts, NULL, 0);
  return zlua_field_set_bool(L, field, val);
}

typedef struct ZLuaInternShortStrCtx {
  const char *key;
  size_t len;
  Table *rootTbl;
  int slotIdx;
  TString *outTs;
} ZLuaInternShortStrCtx;

static void zlua_f_intern_shortstr (lua_State *L, void *ud) {
  ZLuaInternShortStrCtx *ctx = cast(ZLuaInternShortStrCtx *, ud);
  /* Anchor ts on Lua stack across luaH_setint so emergency GC cannot sweep it,
  ** and do NOT run luaC_checkGC here (re-entrant __gc could evict rootTbl[slotIdx]
  ** before caller commits s_tblKeyLuaStrs[slot]). */
  luaD_checkstack(L, 1);
  TString *ts = luaS_newlstr(L, ctx->key, ctx->len);
  if (!ctx->rootTbl) {
    G(L)->xzKey = ctx->outTs = ts;
    return;
  }
  StkId anchor = L->top;
  setsvalue2s(L, anchor, ts);
  L->top = anchor + 1;
  luaH_setint(L, ctx->rootTbl, ctx->slotIdx, anchor);
  luaC_barrierback(L, ctx->rootTbl, anchor);
  L->top--;
  ctx->outTs = ts;
}

LUA_API void *zlua_fast_intern_shortstr (lua_State *L, const char *key, size_t len, int rootTblRef, int slotIdx) {
  if (len > LUAI_MAXSHORTLEN)
    return NULL;
  Table *reg = hvalue(&G(L)->l_registry);
  const TValue *rtv = rootTblRef ? luaH_getint(reg, rootTblRef) : NULL;
  if (rtv && !ttistable(rtv))
    return NULL;
  ZLuaInternShortStrCtx ctx;
  ctx.key = key;
  ctx.len = len;
  ctx.rootTbl = rtv ? hvalue(rtv) : NULL;
  ctx.slotIdx = slotIdx;
  ctx.outTs = NULL;
  ptrdiff_t origTopOff = savestack(L, L->top);
  int status = luaD_rawrunprotected(L, zlua_f_intern_shortstr, &ctx);
  if (status != LUA_OK) {
    L->top = restorestack(L, origTopOff);
    return NULL;
  }
  return ctx.outTs;
}

typedef struct ZLuaCallS {
  StkId func;
  int nresults;
} ZLuaCallS;

static void zlua_f_call (lua_State *L, void *ud) {
  ZLuaCallS *c = cast(ZLuaCallS *, ud);
  luaD_callnoyield(L, c->func, c->nresults);
}

static inline int zlua_finish_call (lua_State *L, StkId base, int expectedRetTag, ZLuaFastVal *outRet) {
  ptrdiff_t baseOff = savestack(L, base);
  ZLuaCallS c;
  int status;
  c.func = base + 1;
  c.nresults = (expectedRetTag != 0) ? 1 : 0;
  status = luaD_pcall(L, zlua_f_call, &c, savestack(L, c.func), baseOff);
  base = restorestack(L, baseOff);
  if (status != LUA_OK)
    return status;
  if (expectedRetTag == 0) {
    L->top = base;
    return LUA_OK;
  }
  {
    const TValue *rv = base + 1;
    if (expectedRetTag == 1) {
      if (ttisinteger(rv)) {
        lua_Integer v = ivalue(rv);
        if (v >= INT32_MIN && v <= INT32_MAX) {
          outRet->u.i = v;
          L->top = base;
          return LUA_OK;
        }
      }
    }
    else if (expectedRetTag == 2) {
      if (ttisinteger(rv)) {
        outRet->u.i = ivalue(rv);
        L->top = base;
        return LUA_OK;
      }
    }
    else if (expectedRetTag == 3) {
      if (ttisfloat(rv)) {
        outRet->u.n = fltvalue(rv);
        L->top = base;
        return LUA_OK;
      }
      if (ttisinteger(rv)) {
        outRet->u.n = (lua_Number)ivalue(rv);
        L->top = base;
        return LUA_OK;
      }
    }
    else if (expectedRetTag == 4) {
      if (ttisboolean(rv)) {
        outRet->u.b = bvalue(rv) ? 1 : 0;
        L->top = base;
        return LUA_OK;
      }
    }
    else if (expectedRetTag == 5) {
      if (ttisinteger(rv)) {
        lua_Integer v = ivalue(rv);
        if (v >= 0 && v <= (lua_Integer)UINT32_MAX) {
          outRet->u.i = v;
          L->top = base;
          return LUA_OK;
        }
      }
    }
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
    else if (expectedRetTag == 6) {
      if (rttype(rv) == outRet->u.v3.fullTt) {
        outRet->u.v3.x = rv->value_.v2.x;
        outRet->u.v3.y = rv->value_.v2.y;
        outRet->u.v3.z = rv->z_;
        L->top = base;
        return LUA_OK;
      }
    }
#endif
  }
  return -1;
}

LUA_API int zlua_fast_pcall_prepared (lua_State *L, int errIdx, int expectedRetTag, ZLuaFastVal *outRet) {
  /* Marshaling may have grown the stack since prepare_call. */
  StkId base = L->ci->func + errIdx;
  lua_assert(errIdx > 0 && base + 2 <= L->top);
  return zlua_finish_call(L, base, expectedRetTag, outRet);
}

ZLUA_FAST_INLINE int pcall_prim (lua_State *L, int errRef, int funcRef,
                                  int nargs, const ZLuaFastVal *args,
                                  int expectedRetTag, ZLuaFastVal *outRet,
                                  const XZVector *input = nullptr, XZVector *result = nullptr) {
  Table *reg = hvalue(&G(L)->l_registry);
  StkId base = L->top;
  ptrdiff_t baseOff = savestack(L, base);
  int needed = nargs + 4;
  int i;
#if defined(ZLUA_VM) && ZLUA_VM_NATIVE_JIT
  if (L->hookmask == 0) {
    const TValue *fnv = luaH_getint(reg, funcRef);
    if (ttisLclosure(fnv)) {
      Proto *p = clLvalue(fnv)->p;
      void *entry = zlua_jit_direct_entry(L, p);
      const uint8_t csig = entry ? p->zlua_jit_c_sig : ZLUA_JIT_CSIG_NONE;
      if (csig == ZLUA_JIT_CSIG_I64_I64_RI64 && nargs == 2 &&
          args[0].tag == 1 && args[1].tag == 1 &&
          (expectedRetTag == 1 || expectedRetTag == 2 || expectedRetTag == 5)) {
        int64_t r = ((ZLuaJitFnI64_I64_RI64)entry)(args[0].u.i, args[1].u.i);
        if (expectedRetTag == 2 ||
            (expectedRetTag == 1 && r >= INT32_MIN && r <= INT32_MAX) ||
            (expectedRetTag == 5 && r >= 0 && r <= (int64_t)UINT32_MAX)) {
          outRet->u.i = (lua_Integer)r;
          return LUA_OK;
        }
      }
      else if (csig == ZLUA_JIT_CSIG_I64_RI64 && nargs == 1 &&
               args[0].tag == 1 &&
               (expectedRetTag == 1 || expectedRetTag == 2 || expectedRetTag == 5)) {
        int64_t r = ((ZLuaJitFnI64_RI64)entry)(args[0].u.i);
        if (expectedRetTag == 2 ||
            (expectedRetTag == 1 && r >= INT32_MIN && r <= INT32_MAX) ||
            (expectedRetTag == 5 && r >= 0 && r <= (int64_t)UINT32_MAX)) {
          outRet->u.i = (lua_Integer)r;
          return LUA_OK;
        }
      }
#if ZLUA_VM_INLINE_VEC
      else if (csig == ZLUA_JIT_CSIG_V3_RV3 && nargs == 1 &&
               args[0].tag == 4 && expectedRetTag == 6 &&
               args[0].u.v3.fullTt == outRet->u.v3.fullTt) {
        // A typed caller already owns two contiguous buffers. Forward them
        // without copying through the generic argument and return unions.
        ((ZLuaJitFnV3_RV3)entry)(input ? &input->x : &args[0].u.v3.x,
                                  result ? &result->x : &outRet->u.v3.x);
        return LUA_OK;
      }
#endif
    }
  }
#endif
  if (L->stack_last - base <= needed) {
    if (!lua_checkstack(L, needed)) {
      /* EXTRA_STACK guarantees >= 2 slots for ThrowPCallErrorAndPop(L, 2);
      ** reuse pre-allocated memerrmsg to avoid unprotected allocation on OOM. */
      setnilvalue(L->top);
      setsvalue2s(L, L->top + 1, G(L)->memerrmsg);
      L->top += 2;
      return LUA_ERRMEM;
    }
    base = restorestack(L, baseOff);
  }
  if (!isLua(L->ci) && L->ci->top < base + needed)
    L->ci->top = base + needed;
  setobj2s(L, base, luaH_getint(reg, errRef));
  const TValue *target = luaH_getint(reg, funcRef);
  i = 0;
  if (nargs && args[0].tag == 6) {
    // Resolve the member every time, including after a table write. A miss
    // leaves top unchanged and lets xLua handle __index and its errors.
    if (!ttistable(target)) return -2;
    const TValue *method = luaH_getshortstr(hvalue(target),args[0].u.key);
    if (!ttisfunction(method)) return -2;
    setobj2s(L, base + 1, method);
    setobj2s(L, base + 2, target);
    i = 1;
  } else { setobj2s(L, base + 1, target); }
  for (; i < nargs; i++) {
    int t = args[i].tag;
    if (t == 1) { setivalue(base + 2 + i, args[i].u.i); }
    else if (t == 2) { setfltvalue(base + 2 + i, args[i].u.n); }
    else if (t == 5) { setsvalue2s(L, base + 2 + i, args[i].u.key); }
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
    else if (t == 4) {
      const auto &v = args[i].u.v3;
      if (input) { setzvec3value(base + 2 + i, v.fullTt, input->x, input->y, input->z); }
      else { setzvec3value(base + 2 + i, v.fullTt, v.x, v.y, v.z); }
    }
#endif
    else { setbvalue(base + 2 + i, args[i].u.b); }
  }
  L->top = base + 2 + nargs;
  int status = zlua_finish_call(L, base, expectedRetTag, outRet);
  if (result && status == LUA_OK) *result = {outRet->u.v3.x,outRet->u.v3.y,outRet->u.v3.z};
  return status;
}

LUA_API int zlua_fast_pcall_prim (lua_State *L, int errRef, int funcRef,
                                  int nargs, const ZLuaFastVal *args,
                                  int expectedRetTag, ZLuaFastVal *outRet) {
  return pcall_prim(L,errRef,funcRef,nargs,args,expectedRetTag,outRet);
}

// Keep typed exports next to their common protected call implementation.
// The compiler can fold constant argument counts and tags in the hot path.
extern "C" {
ZLUA_FAST_INLINE int callInt(lua_State *L, int err, int fn, ZLuaFastVal *args, int n, int *result) {
    ZLuaFastVal out{};
    // Use the full Lua integer result before applying xlua_tointeger narrowing.
    int status = pcall_prim(L,err,fn,n,args,2,&out);
    if (status == LUA_OK) *result = static_cast<int>(out.u.i);
    return status;
}

LUA_API int xzlua_notify(lua_State *L, int err, int fn, int value) {
    ZLuaFastVal arg{};
    arg.tag = 1;
    arg.u.i = value;
    return pcall_prim(L,err,fn,1,&arg,0,nullptr);
}

LUA_API int xzlua_call_text(lua_State *L, int err, int fn, TString *key, int *result) {
    ZLuaFastVal arg{};
    arg.tag = 5;
    arg.u.key = key;
    return callInt(L,err,fn,&arg,1,result);
}

ZLUA_FAST_INLINE int callPair(lua_State *L, int err, int fn, TString *key, int a, int b, int *result) {
    ZLuaFastVal args[3]{};
    args[0].tag = 6;
    args[0].u.key = key;
    args[1].tag = args[2].tag = 1;
    args[1].u.i = a;
    args[2].u.i = b;
    return callInt(L,err,fn,key ? args : args+1,key ? 3 : 2,result);
}

LUA_API int xzlua_call_pair_member(lua_State *L, int err, int fn, TString *key, int a, int b, int *result) {
    return callPair(L,err,fn,key,a,b,result);
}

LUA_API int xzlua_call_pair(lua_State *L, int err, int fn, int a, int b, int *result) {
    return callPair(L,err,fn,nullptr,a,b,result);
}

LUA_API int xzlua_call_vector(lua_State *L, int err, int fn, int tag, XZVector *input, XZVector *result) {
    ZLuaFastVal arg{}, out{};
    arg.tag = 4;
    arg.u.v3.fullTt = out.u.v3.fullTt = tag;
    return pcall_prim(L,err,fn,1,&arg,6,&out,input,result);
}
}

LUA_API int zlua_fast_prepare_call (lua_State *L, int errRef, int funcRef, int nargs) {
  Table *reg = hvalue(&G(L)->l_registry);
  StkId base;
  int needed = (nargs + 4 < LUA_MINSTACK) ? LUA_MINSTACK : (nargs + 4);
  int errIdx;
  if (!lua_checkstack(L, needed))
    return -1;
  base = L->top;
  errIdx = cast_int(base - (L->ci->func + 1)) + 1;
  setobj2s(L, base, luaH_getint(reg, errRef));
  setobj2s(L, base + 1, luaH_getint(reg, funcRef));
  L->top = base + 2;
  return errIdx;
}

LUA_API void *zlua_fast_delegate_cache_get_tv (lua_State *L, int cacheRef, const TValue *funcv, void *delegateClass) {
  Table *reg = hvalue(&G(L)->l_registry);
  const TValue *cachev = luaH_getint(reg, cacheRef);
  if (ttistable(cachev)) {
    const TValue *subv = luaH_get(hvalue(cachev), funcv);
    if (ttistable(subv)) {
      TValue keyv;
      const TValue *udv;
      setpvalue(&keyv, delegateClass);
      udv = luaH_get(hvalue(subv), &keyv);
      if (ttisfulluserdata(udv))
        return getudatamem(uvalue(udv));
    }
  }
  return NULL;
}

LUA_API void *zlua_fast_delegate_cache_get (lua_State *L, int cacheRef, int funcIdx, void *delegateClass) {
  return zlua_fast_delegate_cache_get_tv(L, cacheRef, zlua_index2value(L, funcIdx), delegateClass);
}

LUA_API const TValue *zlua_tbl_getshortstr (const Table *t, const TString *key) {
  return luaH_getshortstr(cast(Table *, cast(void *, t)), cast(TString *, cast(void *, key)));
}

LUA_API int zlua_vm_try_fast_call (lua_State *L, const CClosure *cl, StkId func, int nresults) {
  int callKind;
  const void *ctx;
  int nargs = cast_int(L->top - func) - 1;
  ZLuaFastCallResult callRes;
  ptrdiff_t funcOff;
  ptrdiff_t origTopOff;
  lua_CFunction f = cl->f;

  if (nargs < 0 || nargs > 5)
    return 0;

  if (f == zlua_fast_call_instance) {
    if (nargs > 4)
      return 0;
    callKind = 2;
    ctx = (cl->nupvalues >= 3 && ttislightuserdata(&cl->upvalue[2])) ? pvalue(&cl->upvalue[2]) : NULL;
  }
  else if (f == zlua_fast_call_static) {
    if (nargs > 4)
      return 0;
    callKind = 1;
    ctx = (cl->nupvalues >= 3 && ttislightuserdata(&cl->upvalue[2])) ? pvalue(&cl->upvalue[2]) : NULL;
  }
  else if (f == zlua_fast_call_overload) {
    if (nargs > 4)
      return 0;
    callKind = 3;
    ctx = (cl->nupvalues >= 3 && ttislightuserdata(&cl->upvalue[2])) ? pvalue(&cl->upvalue[2]) : NULL;
  }
  else if (f == zlua_fast_call_event) {
    if (nargs > 3)
      return 0;
    callKind = 5;
    ctx = (cl->nupvalues >= 1 && ttislightuserdata(&cl->upvalue[0])) ? pvalue(&cl->upvalue[0]) : NULL;
  }
  else {
    callKind = 4;
    ctx = (cl->nupvalues >= 1 && ttislightuserdata(&cl->upvalue[0])) ? pvalue(&cl->upvalue[0]) : NULL;
  }
  if (ctx == NULL)
    return 0;

  funcOff = savestack(L, func);
  origTopOff = savestack(L, L->top);
  luaD_checkstack(L, LUA_MINSTACK);
  func = restorestack(L, funcOff);
  {
    CallInfo *ci = luaD_enterCframe(L, func, nresults);
    callRes.status = 0;
    zlua_fast_invoke_method(L, callKind, ctx, nargs, func + 1, &callRes);
    if (callRes.status != 0)
      luaD_returnhook(L, ci);
    L->ci = ci->previous;
  }
  if (callRes.status == 0) {
    L->top = restorestack(L, origTopOff);
    return 0;
  }

  func = restorestack(L, funcOff);
  if (nresults != 0) {
    if (callRes.retTag == 5) {
      Udata *u = luaS_newudata(L, callRes.u.blit.totalSize);
      memcpy(getudatamem(u), callRes.u.blit.buf, callRes.u.blit.totalSize);
      zlua_attach_ud_metatable(L, u, callRes.u.blit.mtRef);
      func = restorestack(L, funcOff);
      setuvalue(L, func, u);
    }
    else if (callRes.retTag == 1) { setivalue(func, callRes.u.i); }
    else if (callRes.retTag == 2) { setfltvalue(func, callRes.u.n); }
    else if (callRes.retTag == 3) { setbvalue(func, callRes.u.b); }
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
    else if (callRes.retTag == 6) { setzvec3value(func, callRes.u.v3.fullTt, callRes.u.v3.x, callRes.u.v3.y, callRes.u.v3.z); }
    else if (callRes.retTag == 7) { setzvec2value(func, callRes.u.v3.fullTt, callRes.u.v3.x, callRes.u.v3.y); }
#endif
  }
  luaD_finishresults(L, func, callRes.retTag != 0, nresults);
  if (nresults != 0 && callRes.retTag == 5)
    luaC_checkGC(L);
  return 1;
}

static inline void *zlua_validated_udata_ptr (const TValue *o, int objectOnly = 0) {
  if (!ttisfulluserdata(o)) return NULL;
  Udata *u = uvalue(o);
  uint8_t *b = (uint8_t *)getudatamem(u);
#if defined(ZLUA_VM)
  if (zlua_ic_valid_ud(b, u->len, ZLUA_UD_BYOBJ) ||
      (!objectOnly && zlua_ic_valid_ud(b, u->len, ZLUA_UD_BYVAL)))
    return b;
#else
  if (u->len >= 3 && b[1] == 'Z' && b[2] == 'L' &&
      (b[0] == 1 || (!objectOnly && b[0] == 2)))
    return b;
#endif
  return NULL;
}

#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
static int zlua_find_zvec_target (lua_State *L, const TValue *obj, ptrdiff_t *outOff, int *outUvIdx) {
  *outOff = 0;
  *outUvIdx = -1;
  if (obj >= L->stack && obj < L->stack_last) {
    *outOff = savestack(L, cast(StkId, obj));
    return 1; /* stack slot (local or open upvalue on stack) */
  }
  if (L->ci != NULL && L->ci->func != NULL) {
    if (isLua(L->ci) && ttisLclosure(L->ci->func)) {
      LClosure *lcl = clLvalue(L->ci->func);
      for (int ui = 0; ui < lcl->nupvalues; ++ui) {
        if (lcl->upvals[ui] != NULL && lcl->upvals[ui]->v == obj) {
          *outUvIdx = ui;
          return 2; /* Lua closure upvalue (open or closed) */
        }
      }
    }
    else if (ttisCclosure(L->ci->func)) {
      CClosure *ccl = clCvalue(L->ci->func);
      for (int ui = 0; ui < ccl->nupvalues; ++ui) {
        if (&ccl->upvalue[ui] == obj) {
          *outUvIdx = ui;
          return 3; /* C closure upvalue */
        }
      }
    }
  }
  return 0;
}

static int zlua_prebox_zvec_at_slot (lua_State *L, ptrdiff_t slotOff, int origZvecTt) {
  if (!g_zlua_rt_layout.initialized || g_zlua_rt_layout.byValPayloadOffset < sizeof(void *) + 4)
    return 0;
  uint16_t vid = (uint16_t)(((unsigned int)origZvecTt) >> 8);
  if (vid == 0 || vid >= G(L)->zlua_vtype_count)
    return 0;
  StkId slot = restorestack(L, slotOff);
  if (!ttis_zvec(slot))
    return 0;
  int dims = G(L)->zlua_vtypes[vid].dims;
  Table *mt = G(L)->zlua_vtypes[vid].mt;
  void *klass = G(L)->zlua_vtypes[vid].klass;
  if (klass == NULL || (dims != 2 && dims != 3))
    return 0;
  float vals[3] = { slot->value_.v2.x, slot->value_.v2.y, slot->z_ };
  size_t hdrSize = (size_t)g_zlua_rt_layout.byValPayloadOffset;
  size_t payloadSize = (size_t)dims * sizeof(float);
  Udata *u = luaS_newudata(L, hdrSize + payloadSize);
  uint8_t *dst = (uint8_t *)getudatamem(u);
  memset(dst, 0, hdrSize);
  dst[0] = 2; /* UserDataKind::ByVal */
  dst[1] = 'Z';
  dst[2] = 'L';
  dst[g_zlua_rt_layout.byValPooledOffset] = 0;
  memcpy(dst + hdrSize - sizeof(void *), &klass, sizeof(void *));
  memcpy(dst + hdrSize, vals, payloadSize);
  if (mt != NULL) {
    u->metatable = mt;
    luaC_objbarrier(L, u, mt);
    if (gfasttm(G(L), mt, TM_GC) != NULL)
      luaC_checkfinalizer(L, obj2gco(u), mt);
  }
  slot = restorestack(L, slotOff);
  setuvalue(L, slot, u);
  return 1;
}

static void zlua_writeback_zvec_from_slot (lua_State *L, const TValue *boxedSlot,
                                           int targetMode, ptrdiff_t targetOff, int uvIdx,
                                           int origZvecTt) {
  if (targetMode == 0 || !g_zlua_rt_layout.initialized)
    return;
  uint16_t vid = (uint16_t)(((unsigned int)origZvecTt) >> 8);
  if (vid == 0 || vid >= G(L)->zlua_vtype_count || !ttisfulluserdata(boxedSlot))
    return;
  Udata *u = uvalue(boxedSlot);
  int dims = G(L)->zlua_vtypes[vid].dims;
  if (u->metatable != G(L)->zlua_vtypes[vid].mt ||
      u->len < (size_t)g_zlua_rt_layout.byValPayloadOffset + (size_t)dims * sizeof(float))
    return;
  const char *pay = (const char *)getudatamem(u) + g_zlua_rt_layout.byValPayloadOffset;
  float fv[3] = { 0.0f, 0.0f, 0.0f };
  memcpy(fv, pay, (size_t)dims * sizeof(float));
  TValue *dst = NULL;
  if (targetMode == 1) {
    StkId slot = restorestack(L, targetOff);
    if (slot < L->top)
      dst = slot;
  }
  else if (targetMode == 2 && L->ci != NULL && isLua(L->ci) && ttisLclosure(L->ci->func)) {
    LClosure *lcl = clLvalue(L->ci->func);
    if (uvIdx >= 0 && uvIdx < lcl->nupvalues && lcl->upvals[uvIdx] != NULL)
      dst = lcl->upvals[uvIdx]->v;
  }
  else if (targetMode == 3 && L->ci != NULL && !isLua(L->ci) && ttisCclosure(L->ci->func)) {
    CClosure *ccl = clCvalue(L->ci->func);
    if (uvIdx >= 0 && uvIdx < ccl->nupvalues)
      dst = &ccl->upvalue[uvIdx];
  }
  if (dst != NULL && rttype(dst) == origZvecTt) {
    if (dims == 3) { setzvec3value(dst, origZvecTt, fv[0], fv[1], fv[2]); }
    else { setzvec2value(dst, origZvecTt, fv[0], fv[1]); }
  }
}
#endif

LUA_API void zlua_vm_call_getter (lua_State *L, const TValue *f,
                                  const TValue *obj, StkId res) {
  ptrdiff_t result = savestack(L, res);
  TValue fCopy = *f;
  TValue objCopy = *obj;
  const CClosure *cl = clCvalue(&fCopy);
  const void *ctx = (cl->nupvalues >= 1 && ttislightuserdata(&cl->upvalue[0]))
                        ? pvalue(&cl->upvalue[0]) : NULL;
  if (ctx != NULL) {
    void *udata = zlua_validated_udata_ptr(&objCopy);
    lua_Integer outInt = 0;
    lua_Number outNum = 0;
    int outBool = 0;
    ZLuaFastBlitInfo outBlit;
    int wasLuaCi = isLua(L->ci);
    ptrdiff_t savedCiTop = wasLuaCi ? savestack(L, L->ci->top) : 0;
    int rc = zlua_fast_direct_get(L, ctx, udata, &outInt, &outNum, &outBool, &outBlit);
    if (rc != 0) {
      if (rc == 4) {
        res = restorestack(L, result);
        setobjs2s(L, res, --L->top);
        if (wasLuaCi) L->ci->top = restorestack(L, savedCiTop);
        return;
      }
      if (wasLuaCi) L->ci->top = restorestack(L, savedCiTop);
      if (rc == 1) { res = restorestack(L, result); setivalue(res, outInt); return; }
      if (rc == 2) { res = restorestack(L, result); setfltvalue(res, outNum); return; }
      if (rc == 3) { res = restorestack(L, result); setbvalue(res, outBool); return; }
      if (rc == 5) {
        size_t totalSize = outBlit.hdrSize + outBlit.payloadSize;
        Udata *u = luaS_newudata(L, totalSize);
        char *dst = (char *)getudatamem(u);
        memcpy(dst, outBlit.hdr, outBlit.hdrSize);
        memcpy(dst + outBlit.hdrSize, outBlit.payload, outBlit.payloadSize);
        zlua_attach_ud_metatable(L, u, outBlit.mtRef);
        res = restorestack(L, result);
        setuvalue(L, res, u);
        luaC_checkGC(L);
        return;
      }
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
      if (rc == 6) {
        const float *fp = (const float *)outBlit.payload;
        res = restorestack(L, result);
        setzvec3value(res, outBlit.mtRef, fp[0], fp[1], fp[2]);
        return;
      }
      if (rc == 7) {
        const float *fp = (const float *)outBlit.payload;
        res = restorestack(L, result);
        setzvec2value(res, outBlit.mtRef, fp[0], fp[1]);
        return;
      }
#endif
    }
    if (wasLuaCi) L->ci->top = restorestack(L, savedCiTop);
  }
  {
    luaD_checkstack(L, 2);
    StkId func = L->top;
    setobj2s(L, func, &fCopy);
    setobj2s(L, func + 1, &objCopy);
    L->top += 2;
    if (isLua(L->ci))
      luaD_call(L, func, 1);
    else
      luaD_callnoyield(L, func, 1);
    res = restorestack(L, result);
    setobjs2s(L, res, --L->top);
  }
}

struct ZLuaScalarArg {
  int tag;
  lua_Integer integer;
  lua_Number number;
  int boolean;
};

static inline ZLuaScalarArg zlua_scalar_arg (const TValue *val) {
  if (ttisinteger(val)) return {1, ivalue(val), 0, 0};
  if (ttisfloat(val)) return {2, 0, fltvalue(val), 0};
  if (ttisboolean(val)) return {3, 0, 0, bvalue(val)};
  return {};
}

LUA_API void zlua_vm_call_setter (lua_State *L, const TValue *f,
                                  const TValue *obj, StkId val) {
  TValue fCopy = *f;
  TValue objCopy = *obj;
  TValue valCopy = *val;
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
  int objIsZvec = ttis_zvec(&objCopy);
  ptrdiff_t objOff = 0;
  int objUvIdx = -1;
  int targetMode = objIsZvec ? zlua_find_zvec_target(L, obj, &objOff, &objUvIdx) : 0;
  int origZvecTt = objIsZvec ? rttype(&objCopy) : 0;
#endif
  const CClosure *cl = clCvalue(&fCopy);
  const void *ctx = (cl->nupvalues >= 1 && ttislightuserdata(&cl->upvalue[0]))
                        ? pvalue(&cl->upvalue[0]) : NULL;
  if (ctx != NULL) {
    const ZLuaScalarArg arg = zlua_scalar_arg(&valCopy);
    if (arg.tag != 0) {
      void *udata = zlua_validated_udata_ptr(&objCopy);
      if (zlua_fast_direct_set(L, ctx, udata, arg.tag, arg.integer, arg.number, arg.boolean))
        return;
    }
  }
  {
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
    if (objIsZvec && targetMode != 0 && g_zlua_rt_layout.initialized) {
      luaD_checkstack(L, 4);
      StkId baseSlot = L->top;
      ptrdiff_t baseOff = savestack(L, baseSlot);
      setobj2s(L, baseSlot + 0, &objCopy);
      setobj2s(L, baseSlot + 1, &fCopy);
      setobj2s(L, baseSlot + 2, &valCopy);
      L->top = baseSlot + 3;
      int preboxed = zlua_prebox_zvec_at_slot(L, baseOff, origZvecTt);
      baseSlot = restorestack(L, baseOff);
      /* Keep boxed Udata rooted at baseSlot+0 strictly below func (baseSlot+1). */
      setobjs2s(L, baseSlot + 3, baseSlot + 2);
      setobjs2s(L, baseSlot + 2, baseSlot + 0);
      L->top = baseSlot + 4;
      if (isLua(L->ci))
        luaD_call(L, baseSlot + 1, 0);
      else
        luaD_callnoyield(L, baseSlot + 1, 0);
      baseSlot = restorestack(L, baseOff);
      if (preboxed)
        zlua_writeback_zvec_from_slot(L, baseSlot, targetMode, objOff, objUvIdx, origZvecTt);
      L->top = baseSlot;
      return;
    }
#endif
    luaD_checkstack(L, 3);
    StkId func = L->top;
    setobj2s(L, func, &fCopy);
    setobj2s(L, func + 1, &objCopy);
    setobj2s(L, func + 2, &valCopy);
    L->top += 3;
    if (isLua(L->ci))
      luaD_call(L, func, 0);
    else
      luaD_callnoyield(L, func, 0);
  }
}

LUA_API void zlua_vm_call_indexer_get (lua_State *L, const TValue *f,
                                       const TValue *obj, const TValue *key, StkId res) {
  ptrdiff_t result = savestack(L, res);
  if (ttisCclosure(f)) {
    const CClosure *cl = clCvalue(f);
    if (cl->f == zlua_fast_call_instance && cl->nupvalues >= 3 && ttislightuserdata(&cl->upvalue[2])) {
      ZLuaFastCallResult callRes;
      ZLuaFastFrame frame;
      const void *mctx = pvalue(&cl->upvalue[2]);
      /* Root f, obj, key on Lua stack across C# execution & possible GC. */
      TValue fTmp = *f, objTmp = *obj, keyTmp = *key;
      zlua_fast_enter_frame(L, &frame);
      StkId pinned = L->top;
      ptrdiff_t pinnedOff = savestack(L, pinned);
      setobj2s(L, pinned + 0, &fTmp);
      setobj2s(L, pinned + 1, &objTmp);
      setobj2s(L, pinned + 2, &keyTmp);
      L->top = pinned + 3;
      callRes.status = 0;
      zlua_fast_invoke_indexer_get(L, mctx, pinned + 1, pinned + 2, &callRes);
      pinned = restorestack(L, pinnedOff);
      fTmp = *(pinned + 0);
      objTmp = *(pinned + 1);
      keyTmp = *(pinned + 2);
      zlua_fast_leave_frame(L, &frame);
      if (callRes.status != 0) {
        if (callRes.retTag == 1) { res = restorestack(L, result); setivalue(res, callRes.u.i); return; }
        if (callRes.retTag == 2) { res = restorestack(L, result); setfltvalue(res, callRes.u.n); return; }
        if (callRes.retTag == 3) { res = restorestack(L, result); setbvalue(res, callRes.u.b); return; }
        if (callRes.retTag == 0) { res = restorestack(L, result); setnilvalue(res); return; }
        if (callRes.retTag == 5) {
          Udata *u = luaS_newudata(L, callRes.u.blit.totalSize);
          memcpy(getudatamem(u), callRes.u.blit.buf, callRes.u.blit.totalSize);
          zlua_attach_ud_metatable(L, u, callRes.u.blit.mtRef);
          res = restorestack(L, result);
          setuvalue(L, res, u);
          luaC_checkGC(L);
          return;
        }
      }
      {
        luaD_checkstack(L, 3);
        StkId func = L->top;
        setobj2s(L, func, &fTmp);
        setobj2s(L, func + 1, &objTmp);
        setobj2s(L, func + 2, &keyTmp);
        L->top += 3;
        if (isLua(L->ci))
          luaD_call(L, func, 1);
        else
          luaD_callnoyield(L, func, 1);
        res = restorestack(L, result);
        setobjs2s(L, res, --L->top);
        return;
      }
    }
  }
  {
    TValue fCopy = *f;
    TValue objCopy = *obj;
    TValue keyCopy = *key;
    luaD_checkstack(L, 3);
    StkId func = L->top;
    setobj2s(L, func, &fCopy);
    setobj2s(L, func + 1, &objCopy);
    setobj2s(L, func + 2, &keyCopy);
    L->top += 3;
    if (isLua(L->ci))
      luaD_call(L, func, 1);
    else
      luaD_callnoyield(L, func, 1);
    res = restorestack(L, result);
    setobjs2s(L, res, --L->top);
  }
}

LUA_API void zlua_vm_call_indexer_set (lua_State *L, const TValue *f,
                                       const TValue *obj, const TValue *key, StkId val) {
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
  int objIsZvec = ttis_zvec(obj);
  ptrdiff_t objOff = 0;
  int objUvIdx = -1;
  int targetMode = objIsZvec ? zlua_find_zvec_target(L, obj, &objOff, &objUvIdx) : 0;
  int origZvecTt = objIsZvec ? rttype(obj) : 0;
#endif
  TValue fCopy = *f;
  TValue objCopy = *obj;
  TValue keyCopy = *key;
  TValue valCopy = *val;
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
  if (!objIsZvec && ttisCclosure(&fCopy)) {
#else
  if (ttisCclosure(&fCopy)) {
#endif
    const CClosure *cl = clCvalue(&fCopy);
    if (cl->f == zlua_fast_call_instance && cl->nupvalues >= 3 && ttislightuserdata(&cl->upvalue[2])) {
      ZLuaFastFrame frame;
      int handled;
      const void *mctx = pvalue(&cl->upvalue[2]);
      /* Root f, obj, key, val on Lua stack across C# execution & possible GC. */
      zlua_fast_enter_frame(L, &frame);
      StkId pinned = L->top;
      ptrdiff_t pinnedOff = savestack(L, pinned);
      setobj2s(L, pinned + 0, &fCopy);
      setobj2s(L, pinned + 1, &objCopy);
      setobj2s(L, pinned + 2, &keyCopy);
      setobj2s(L, pinned + 3, &valCopy);
      L->top = pinned + 4;
      handled = zlua_fast_invoke_indexer_set(L, mctx, pinned + 1, pinned + 2, pinned + 3);
      pinned = restorestack(L, pinnedOff);
      fCopy = *(pinned + 0);
      objCopy = *(pinned + 1);
      keyCopy = *(pinned + 2);
      valCopy = *(pinned + 3);
      zlua_fast_leave_frame(L, &frame);
      if (handled)
        return;
    }
  }
  {
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
    if (objIsZvec && targetMode != 0 && g_zlua_rt_layout.initialized) {
      luaD_checkstack(L, 5);
      StkId baseSlot = L->top;
      ptrdiff_t baseOff = savestack(L, baseSlot);
      setobj2s(L, baseSlot + 0, &objCopy);
      setobj2s(L, baseSlot + 1, &fCopy);
      setobj2s(L, baseSlot + 2, &keyCopy);
      setobj2s(L, baseSlot + 3, &valCopy);
      L->top = baseSlot + 4;
      int preboxed = ttisfulluserdata(baseSlot + 0) ? 1 : zlua_prebox_zvec_at_slot(L, baseOff, origZvecTt);
      baseSlot = restorestack(L, baseOff);
      /* Keep boxed Udata rooted at baseSlot+0 strictly below func (baseSlot+1). */
      setobjs2s(L, baseSlot + 4, baseSlot + 3); /* val -> +4 */
      setobjs2s(L, baseSlot + 3, baseSlot + 2); /* key -> +3 */
      setobjs2s(L, baseSlot + 2, baseSlot + 0); /* boxed udata -> +2 */
      L->top = baseSlot + 5;
      if (isLua(L->ci))
        luaD_call(L, baseSlot + 1, 0);
      else
        luaD_callnoyield(L, baseSlot + 1, 0);
      baseSlot = restorestack(L, baseOff);
      if (preboxed)
        zlua_writeback_zvec_from_slot(L, baseSlot, targetMode, objOff, objUvIdx, origZvecTt);
      L->top = baseSlot;
      return;
    }
#endif
    luaD_checkstack(L, 4);
    StkId func = L->top;
    setobj2s(L, func, &fCopy);
    setobj2s(L, func + 1, &objCopy);
    setobj2s(L, func + 2, &keyCopy);
    setobj2s(L, func + 3, &valCopy);
    L->top += 4;
    if (isLua(L->ci))
      luaD_call(L, func, 0);
    else
      luaD_callnoyield(L, func, 0);
  }
}

LUA_API void zlua_vm_array_get (lua_State *L, Table *mt, const TValue *obj,
                                const TValue *key, StkId res) {
  ptrdiff_t result = savestack(L, res);
  void *udata = zlua_validated_udata_ptr(obj, 1);
  if (udata != NULL) {
    lua_Integer outInt = 0;
    lua_Number outNum = 0;
    int outBool = 0;
    int rc = zlua_fast_array_get(L, udata, ivalue(key), &outInt, &outNum, &outBool);
    if (rc != 0) {
      res = restorestack(L, result);
      if (rc == 1) { setivalue(res, outInt); return; }
      if (rc == 2) { setfltvalue(res, outNum); return; }
      if (rc == 3) { setbvalue(res, outBool); return; }
      if (rc == 4) { setobjs2s(L, res, --L->top); return; }
    }
  }
  {
    const TValue *fallback = luaH_getint(mt, 1);
    if (!ttisnil(fallback)) {
      zlua_vm_call_indexer_get(L, fallback, obj, key, restorestack(L, result));
      return;
    }
    luaG_runerror(L, "zlua: array index fallback missing");
  }
}

LUA_API void zlua_vm_array_set (lua_State *L, Table *mt, const TValue *obj,
                                const TValue *key, StkId val) {
  const ZLuaScalarArg arg = zlua_scalar_arg(val);
  if (arg.tag != 0) {
    void *udata = zlua_validated_udata_ptr(obj, 1);
    if (udata != NULL && zlua_fast_array_set(L, udata, ivalue(key), arg.tag, arg.integer, arg.number, arg.boolean))
      return;
  }
  {
    const TValue *fallback = luaH_getint(mt, 2);
    if (!ttisnil(fallback)) {
      zlua_vm_call_indexer_set(L, fallback, obj, key, val);
      return;
    }
    luaG_runerror(L, "zlua: array newindex fallback missing");
  }
}

#endif /* ZLUA_FAST_METATABLE */

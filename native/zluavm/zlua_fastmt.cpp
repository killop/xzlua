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
#include "lopcodes.h"
#include "lstate.h"
#include "lstring.h"
#include "ltable.h"
#include "ltm.h"
#include "lvm.h"
#include "zlua_fastmt.h"
#include "zlua_ic.h"
#include "../frame.h"
#include "../xz_alloc.h"
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
#include "jit/zlua_jit.h"
#endif

#if ZLUA_FAST_METATABLE

/* Defined in lapi.c - thin wrapper around static index2addr. */
TValue *zlua_index2value (lua_State *L, int idx);

#if defined(ZLUA_VM)
#include "../offsets.inl"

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

ZLuaMtCache *zlua_mt_ensure_cache (lua_State *L, Table *t) {
  global_State *g = G(L);
  if (t->zlua_mt_slot != 0)
    return &g->zlua_mt_caches[t->zlua_mt_slot];
  if (g->zlua_mt_cache_free != 0) {
    uint32_t slot = g->zlua_mt_cache_free;
    ZLuaMtCache *mc = &g->zlua_mt_caches[slot];
    g->zlua_mt_cache_free = (uint32_t)ivalue(&mc->zlua_index);
    setnilvalue(&mc->zlua_index);
    setnilvalue(&mc->zlua_newindex);
    t->zlua_mt_slot = (uint16_t)slot;
    return mc;
  }
  if (g->zlua_mt_cache_len >= 65535u)
    return NULL;
  if (g->zlua_mt_caches == NULL || g->zlua_mt_cache_len >= g->zlua_mt_cache_cap) {
    uint32_t newCap = g->zlua_mt_cache_cap ? g->zlua_mt_cache_cap * 2u : 32u;
    if (newCap > 65535u) newCap = 65535u;
    size_t oldSz = (size_t)g->zlua_mt_cache_cap * sizeof(ZLuaMtCache);
    size_t newSz = (size_t)newCap * sizeof(ZLuaMtCache);
    ZLuaMtCache *nc = (ZLuaMtCache *)(*g->frealloc)(g->ud, g->zlua_mt_caches, oldSz, newSz);
    if (nc == NULL)
      return NULL;
    g->zlua_mt_caches = nc;
    g->zlua_mt_cache_cap = newCap;
    if (g->zlua_mt_cache_len == 0) {
      setnilvalue(&nc[0].zlua_index);
      setnilvalue(&nc[0].zlua_newindex);
      g->zlua_mt_cache_len = 1;
    }
  }
  uint32_t slot = g->zlua_mt_cache_len++;
  ZLuaMtCache *mc = &g->zlua_mt_caches[slot];
  setnilvalue(&mc->zlua_index);
  setnilvalue(&mc->zlua_newindex);
  t->zlua_mt_slot = (uint16_t)slot;
  return mc;
}

LUA_API void zlua_mt_seal_kind (lua_State *L, int mtIndex, int kind) {
  Table *mt;
  const TValue *idx;
  const TValue *nidx;
  TValue *o;
  ZLuaMtCache *mc;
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
  mc = zlua_mt_ensure_cache(L, mt);
  if (mc == NULL) {
    lua_unlock(L);
    luaL_error(L, "zlua_mt_seal: metatable cache exhausted");
  }
  setobj(L, &mc->zlua_index, idx);
  setobj(L, &mc->zlua_newindex, nidx);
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
  global_State *g = G(L);
  if (h->zlua_ic_cached & ZLUA_WATCH_SOURCE) {
    // Private binding tables are not metatables. Their otherwise unused
    // newindex slot keeps the owning metatable alive until revocation.
    h->zlua_ic_cached &= ~ZLUA_WATCH_SOURCE;
    ZLuaMtCache *mc = zlua_mt_cache(g, h);
    if (mc != NULL && ttistable(&mc->zlua_newindex)) {
      Table *owner = hvalue(&mc->zlua_newindex);
      setnilvalue(&mc->zlua_newindex);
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
    ZLuaMtCache *mc = zlua_mt_cache(g, h);
    if (mc != NULL) {
      setnilvalue(&mc->zlua_index);
      setnilvalue(&mc->zlua_newindex);
    }
  }
  if (h->zlua_mt_slot != 0) {
    ZLuaMtCache *mc = zlua_mt_cache(g, h);
    if (mc != NULL && ttisnil(&mc->zlua_index) && ttisnil(&mc->zlua_newindex))
      zlua_mt_release_cache(g, h);
  }
  if (unseal || (h->zlua_ic_cached & ZLUA_WATCH_VERSION))
    zlua_table_advance_version(L, h);
  if (!unseal && !(h->zlua_ic_cached & ZLUA_WATCH_BINDING))
    return;

#if ZLUA_VM_INLINE_VEC
  for (int i = 1; i < g->zlua_vtype_count; ++i) {
    Table *mt = g->zlua_vtypes[i].mt;
    if (mt == h && unseal)
      g->zlua_vtypes[i].flags = 0;
    else {
      if (!mt || !mt->zlua_mt_kind) continue;
      const TValue *mtIdx = zlua_mt_index(g, mt);
      const TValue *mtNewIdx = zlua_mt_newindex(g, mt);
      if ((!ttistable(mtIdx) || hvalue(mtIdx) != h) &&
          (!ttistable(mtNewIdx) || hvalue(mtNewIdx) != h))
        continue;
    }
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
static void zlua_mark_thread_protos (lua_State *th) {
  if (th == NULL || th->stack == NULL) return;
  for (CallInfo *c = th->ci; c != NULL; c = c->previous) {
    if (c->func != NULL && ttisLclosure(c->func)) {
      Proto *p = clLvalue(c->func)->p;
      if (p != NULL)
        p->zlua_jit_state |= 0x80u;
    }
  }
}

static void zlua_mark_threads_in_list (GCObject *o) {
  for (; o != NULL; o = o->next) {
    if (o->tt == LUA_TTHREAD)
      zlua_mark_thread_protos(gco2th(o));
  }
}

static void zlua_trim_protos_in_list (lua_State *L, GCObject *o,
                                      lua_Integer *freedProtos,
                                      lua_Integer *freedBytes) {
  for (; o != NULL; o = o->next) {
    if (o->tt == LUA_TPROTO) {
      Proto *p = gco2p(o);
      if (p->zlua_jit_state & 0x80u) {
        p->zlua_jit_state &= (lu_byte)~0x80u;
      }
      else if (p->zlua_ic != NULL || p->zlua_slot_hint != NULL) {
        size_t bytes = 0;
        if (p->zlua_ic != NULL) {
          zlua_jit_free_proto(L, p);
          bytes += sizeof(ZLuaICSlot) * (size_t)p->sizecode;
          luaM_freearray(L, p->zlua_ic, p->sizecode);
          p->zlua_ic = NULL;
        }
        if (p->zlua_slot_hint != NULL) {
          bytes += (size_t)p->sizecode;
          luaM_freearray(L, p->zlua_slot_hint, p->sizecode);
          p->zlua_slot_hint = NULL;
        }
        p->zlua_ic_calls = 0;
        p->zlua_ic_loops = 0;
        (*freedProtos)++;
        (*freedBytes) += (lua_Integer)bytes;
      }
    }
  }
}

LUA_API int xzlua_trim_ic (lua_State *L) {
  global_State *g = G(L);
  lua_Integer freedProtos = 0;
  lua_Integer freedBytes = 0;
  lua_lock(L);
  zlua_mark_thread_protos(g->mainthread);
  if (L != g->mainthread)
    zlua_mark_thread_protos(L);
  zlua_mark_threads_in_list(g->allgc);
  zlua_mark_threads_in_list(g->fixedgc);
  zlua_trim_protos_in_list(L, g->allgc, &freedProtos, &freedBytes);
  zlua_trim_protos_in_list(L, g->fixedgc, &freedProtos, &freedBytes);
  for (GCObject *o = g->allgc; o != NULL; o = o->next) {
    if (o->tt == LUA_TPROTO)
      gco2p(o)->zlua_jit_state &= (lu_byte)~0x80u;
  }
  for (GCObject *o = g->fixedgc; o != NULL; o = o->next) {
    if (o->tt == LUA_TPROTO)
      gco2p(o)->zlua_jit_state &= (lu_byte)~0x80u;
  }
  lua_unlock(L);
  lua_pushinteger(L, freedProtos);
  lua_pushinteger(L, freedBytes);
  return 2;
}

l_noret zlua_frozen_table_error (lua_State *L) {
  luaG_runerror(L, "attempt to modify frozen read-only table");
}

static const lu_byte kFreezePendingFix = 0x10u;
static const lu_byte kFreezeVisited    = 0x20u;
static const lu_byte kFreezePinned     = 0x40u;  /* resides on g->fixedgc; preserves isgray() */

static void zlua_tag_fixed_val (const TValue *v, int *hasPending) {
  if (!iscollectable(v))
    return;
  GCObject *co = gcvalue(v);
  if (iswhite(co)) {
    co->marked |= kFreezePendingFix;
    *hasPending = 1;
  }
}

static lua_Integer zlua_freeze_sweep_pending (global_State *g) {
  lua_Integer fixedCount = 0;
  GCObject **pp = &g->allgc;
  while (*pp != NULL) {
    GCObject *co = *pp;
    if (co->marked & kFreezePendingFix) {
      *pp = co->next;
      co->marked = kFreezePinned;  /* gray forever on fixedgc; pinned bit enables O(1) early exit */
      co->next = g->fixedgc;
      g->fixedgc = co;
      fixedCount++;
    }
    else {
      pp = &co->next;
    }
  }
  return fixedCount;
}

typedef struct ZLuaCandMapEntry {
  Table *key;
  uint32_t idx;
} ZLuaCandMapEntry;

static inline size_t zlua_cand_ptr_hash (const Table *p) {
  uint64_t x = (uint64_t)(uintptr_t)p;
  x ^= x >> 30;
  x *= 0xbf58476d1ce4e5b9ULL;
  x ^= x >> 27;
  return (size_t)x;
}

static uint32_t zlua_cand_map_find (const ZLuaCandMapEntry *map, size_t mask, const Table *key) {
  size_t slot = zlua_cand_ptr_hash(key) & mask;
  for (;;) {
    if (map[slot].key == key)
      return map[slot].idx;
    if (map[slot].key == NULL)
      return UINT32_MAX;
    slot = (slot + 1u) & mask;
  }
}

static int zlua_freeze_append_cand (global_State *g, Table *t,
                                    Table ***cand, size_t *cLen, size_t *cCap, int *oom) {
  if (isgray(t) || (t->marked & kFreezeVisited))
    return 1;
  if (*cLen >= (size_t)UINT32_MAX) {
    *oom = 1;
    return 0;
  }
  if (*cLen >= *cCap) {
    size_t newCap = (*cCap == 0) ? 32u : (*cCap * 2u);
    if (newCap > SIZE_MAX / sizeof(Table *)) {
      *oom = 1;
      return 0;
    }
    Table **nc = (Table **)(*g->frealloc)(g->ud, *cand,
                                          (*cCap) * sizeof(Table *),
                                          newCap * sizeof(Table *));
    if (nc == NULL) {
      *oom = 1;
      return 0;
    }
    *cand = nc;
    *cCap = newCap;
  }
  t->marked |= kFreezeVisited;
  (*cand)[(*cLen)++] = t;
  return 1;
}

typedef struct ZLuaRevEdge {
  uint32_t to;
  uint32_t next;
} ZLuaRevEdge;

static int zlua_freeze_add_rev_edge (global_State *g, uint32_t fromChild, uint32_t toParent,
                                     uint32_t *revHead, ZLuaRevEdge **revEdges,
                                     size_t *eLen, size_t *eCap) {
  if (*eLen >= (size_t)UINT32_MAX)
    return 0;
  if (*eLen >= *eCap) {
    size_t newCap = (*eCap == 0) ? 64u : (*eCap * 2u);
    if (newCap > SIZE_MAX / sizeof(ZLuaRevEdge))
      return 0;
    ZLuaRevEdge *ne = (ZLuaRevEdge *)(*g->frealloc)(g->ud, *revEdges,
                                                    (*eCap) * sizeof(ZLuaRevEdge),
                                                    newCap * sizeof(ZLuaRevEdge));
    if (ne == NULL)
      return 0;
    *revEdges = ne;
    *eCap = newCap;
  }
  uint32_t e = (uint32_t)(*eLen)++;
  (*revEdges)[e].to = toParent;
  (*revEdges)[e].next = revHead[fromChild];
  revHead[fromChild] = e;
  return 1;
}

static void zlua_freeze_mark_one (lua_State *L, Table *h, lua_Integer *frozenTables) {
  if (!(h->zlua_ic_cached & ZLUA_WATCH_FROZEN)) {
    luaH_compact_frozen(L, h);
    h->zlua_ic_cached |= ZLUA_WATCH_FROZEN;
    zlua_table_advance_version(L, h);
    if (h->zlua_ic_cached & ZLUA_WATCH_ADDRESS)
      zlua_ic_bump_epoch(L);
    if (frozenTables != NULL)
      (*frozenTables)++;
  }
}

static int zlua_freeze_is_intrinsically_open (const Table *h) {
  return h->metatable != NULL || h->zlua_mt_kind != 0 || h->zlua_mt_slot != 0 ||
         tofinalize(h) || (h->zlua_ic_cached & (ZLUA_WATCH_XLUA | ZLUA_WATCH_SOURCE));
}

static void zlua_freeze_inspect_edge (global_State *g, Table *h, uint32_t u, const TValue *v,
                                      uint8_t *openFlags, const ZLuaCandMapEntry *idxMap, size_t mapMask,
                                      uint32_t *revHead, ZLuaRevEdge **revEdges,
                                      size_t *eLen, size_t *eCap, int *oom) {
  if (openFlags[u] || !iscollectable(v))
    return;
  if (ttisstring(v))
    return;
#if ZLUA_VM_INLINE_VEC
  if (ttis_zvec3key(v))
    return;
#endif
  GCObject *co = gcvalue(v);
  if (isgray(co))
    return;
  if (ttistable(v)) {
    Table *child = hvalue(v);
    if (child == h)
      return;
    if (!(child->marked & kFreezeVisited)) {
      openFlags[u] = 1;
      return;
    }
    if (idxMap != NULL) {
      uint32_t vIdx = zlua_cand_map_find(idxMap, mapMask, child);
      if (vIdx == UINT32_MAX) {
        openFlags[u] = 1;
        return;
      }
      if (!zlua_freeze_add_rev_edge(g, vIdx, u, revHead, revEdges, eLen, eCap)) {
        *oom = 1;
        openFlags[u] = 1;
      }
    }
    return;
  }
  openFlags[u] = 1;
}

static void zlua_table_weak_mode (global_State *g, const Table *h, int *weakKey, int *weakVal) {
  *weakKey = 0;
  *weakVal = 0;
  if (h->metatable == NULL)
    return;
  const TValue *mode = gfasttm(g, h->metatable, TM_MODE);
  if (mode != NULL && ttisstring(mode)) {
    const char *s = svalue(mode);
    if (strchr(s, 'k') != NULL) *weakKey = 1;
    if (strchr(s, 'v') != NULL) *weakVal = 1;
  }
}

static int zlua_weak_key_is_strong (const TValue *k) {
  if (!iscollectable(k) || ttisstring(k))
    return 1;
#if ZLUA_VM_INLINE_VEC
  if (ttis_zvec3key(k))
    return 1;
#endif
  /* AC02: Collectable object keys (Table/Udata/Closure/Thread) in a weak-key table
   * must NEVER promote the mapped value onto fixedgc even if the key itself was
   * pinned on an earlier freeze call, because the weak table remains collectable. */
  return 0;
}

/*
** Unified O(V + E) graph closure engine for xlua.freeze and xlua.freeze_batch.
**  Pass 1:   Collect full candidate set C (explicit roots cand[0..explicitCandCount-1]
**            plus recursive descendants if recursive), compact and mark ZLUA_WATCH_FROZEN.
**            Returns 0 on collection OOM so callers report LUA_ERRMEM instead of truncating.
**  Pass 1.5: Compute strong reachability from explicit roots (ignoring weak-table k/v/kv edges
**            and ephemeron values under weak keys) so weak-cache entries are never permanently
**            pinned on g->fixedgc (AB02).
**  Pass 2:   Build reverse dependency edges (child -> parent) and mark intrinsically open /
**            weak-only nodes.
**  Pass 3:   Reverse-edge BFS propagates OPEN taint to every table transitively referencing an
**            unpinnable object (order-independent greatest fixed point; visits shared subgraphs once).
**  Pass 4:   Clear kFreezeVisited, tag every remaining closed strong-reachable table + strings/ZVec3Key
**            with kFreezePendingFix, and perform a single g->allgc sweep if any object is pending.
*/
static int zlua_freeze_graph (lua_State *L, Table *const *roots, size_t nroots, int recursive,
                              lua_Integer *frozenTables, lua_Integer *fixedCount) {
  global_State *g = G(L);
  Table **cand = NULL;
  size_t cLen = 0;
  size_t cCap = 0;
  int collectOom = 0;
  int pinOom = 0;

  /* Pass 1a: enqueue all explicit non-fixed roots first (guarantees order independence!). */
  for (size_t ri = 0; ri < nroots; ++ri) {
    Table *r = roots[ri];
    if (r == NULL || isgray(r))
      continue;
    if (!zlua_freeze_append_cand(g, r, &cand, &cLen, &cCap, &collectOom))
      break;
  }
  if (collectOom) {
    for (size_t ci = 0; ci < cLen; ++ci)
      cand[ci]->marked &= (lu_byte)~kFreezeVisited;
    if (cand != NULL)
      (*g->frealloc)(g->ud, cand, cCap * sizeof(Table *), 0);
    return 0;
  }
  size_t explicitCandCount = cLen;
  if (cLen == 0) {
    if (cand != NULL)
      (*g->frealloc)(g->ud, cand, cCap * sizeof(Table *), 0);
    return 1;
  }

  /* Pass 1b: compact & freeze every candidate; expand children if recursive. */
  for (size_t ci = 0; ci < cLen && !collectOom; ++ci) {
    Table *h = cand[ci];
    zlua_freeze_mark_one(L, h, frozenTables);
    if (!recursive)
      continue;
    for (unsigned int ai = 0; ai < h->sizearray && !collectOom; ++ai) {
      const TValue *v = &h->array[ai];
      if (ttistable(v))
        zlua_freeze_append_cand(g, hvalue(v), &cand, &cLen, &cCap, &collectOom);
    }
    if (!collectOom && !isdummy(h)) {
      Node *limit = gnode(h, cast(size_t, sizenode(h)));
      for (Node *n = gnode(h, 0); n < limit && !collectOom; ++n) {
        if (!ttisnil(gval(n))) {
          if (ttistable(gkey(n)))
            zlua_freeze_append_cand(g, hvalue(gkey(n)), &cand, &cLen, &cCap, &collectOom);
          if (!collectOom && ttistable(gval(n)))
            zlua_freeze_append_cand(g, hvalue(gval(n)), &cand, &cLen, &cCap, &collectOom);
        }
      }
    }
  }
  if (collectOom) {
    for (size_t ci = 0; ci < cLen; ++ci)
      cand[ci]->marked &= (lu_byte)~kFreezeVisited;
    if (cand != NULL)
      (*g->frealloc)(g->ud, cand, cCap * sizeof(Table *), 0);
    return 0;
  }

  /* Fast single-candidate path (0 extra scratch allocations; cand[0] is an explicit root). */
  if (cLen == 1) {
    Table *h = cand[0];
    uint8_t isOpen = (uint8_t)(zlua_freeze_is_intrinsically_open(h) ? 1 : 0);
    for (unsigned int ai = 0; ai < h->sizearray && !isOpen; ++ai) {
      if (!ttisnil(&h->array[ai]))
        zlua_freeze_inspect_edge(g, h, 0, &h->array[ai], &isOpen, NULL, 0, NULL, NULL, NULL, NULL, &pinOom);
    }
    if (!isdummy(h)) {
      Node *limit = gnode(h, cast(size_t, sizenode(h)));
      for (Node *n = gnode(h, 0); n < limit; ++n) {
        if (ttisnil(gval(n))) {
          if (iscollectable(gkey(n)))
            setdeadvalue(wgkey(n));
        }
        else if (!isOpen) {
          zlua_freeze_inspect_edge(g, h, 0, gkey(n), &isOpen, NULL, 0, NULL, NULL, NULL, NULL, &pinOom);
          if (!isOpen)
            zlua_freeze_inspect_edge(g, h, 0, gval(n), &isOpen, NULL, 0, NULL, NULL, NULL, NULL, &pinOom);
        }
      }
    }
    h->marked &= (lu_byte)~kFreezeVisited;
    if (!isOpen && !pinOom && iswhite(h)) {
      int hasPending = 1;
      h->marked |= kFreezePendingFix;
      for (unsigned int ai = 0; ai < h->sizearray; ++ai) {
        if (!ttisnil(&h->array[ai]))
          zlua_tag_fixed_val(&h->array[ai], &hasPending);
      }
      if (!isdummy(h)) {
        Node *limit = gnode(h, cast(size_t, sizenode(h)));
        for (Node *n = gnode(h, 0); n < limit; ++n) {
          if (!ttisnil(gval(n))) {
            zlua_tag_fixed_val(gkey(n), &hasPending);
            zlua_tag_fixed_val(gval(n), &hasPending);
          }
        }
      }
      *fixedCount += zlua_freeze_sweep_pending(g);
    }
    (*g->frealloc)(g->ud, cand, cCap * sizeof(Table *), 0);
    return 1;
  }

  /* General multi-candidate O(V + E) strong-reachability + reverse-edge taint propagation. */
  ZLuaCandMapEntry *idxMap = NULL;
  size_t mapCap = 0;
  uint8_t *openFlags = NULL;
  uint8_t *strongFlags = NULL;
  uint32_t *revHead = NULL;
  ZLuaRevEdge *revEdges = NULL;
  size_t eLen = 0;
  size_t eCap = 0;
  uint32_t *bfsQ = NULL;

  mapCap = 16u;
  while (mapCap < cLen * 2u) {
    if (mapCap > (SIZE_MAX >> 1) / sizeof(ZLuaCandMapEntry)) {
      pinOom = 1;
      break;
    }
    mapCap <<= 1;
  }
  if (!pinOom) {
    idxMap = (ZLuaCandMapEntry *)(*g->frealloc)(g->ud, NULL, 0, mapCap * sizeof(ZLuaCandMapEntry));
    openFlags = (uint8_t *)(*g->frealloc)(g->ud, NULL, 0, cLen * sizeof(uint8_t));
    strongFlags = (uint8_t *)(*g->frealloc)(g->ud, NULL, 0, cLen * sizeof(uint8_t));
    revHead = (uint32_t *)(*g->frealloc)(g->ud, NULL, 0, cLen * sizeof(uint32_t));
    bfsQ = (uint32_t *)(*g->frealloc)(g->ud, NULL, 0, cLen * sizeof(uint32_t));
    if (idxMap == NULL || openFlags == NULL || strongFlags == NULL || revHead == NULL || bfsQ == NULL)
      pinOom = 1;
  }

  if (!pinOom) {
    size_t mapMask = mapCap - 1u;
    memset(idxMap, 0, mapCap * sizeof(ZLuaCandMapEntry));
    memset(openFlags, 0, cLen * sizeof(uint8_t));
    memset(strongFlags, 0, cLen * sizeof(uint8_t));
    for (size_t u = 0; u < cLen; ++u) {
      revHead[u] = UINT32_MAX;
      size_t slot = zlua_cand_ptr_hash(cand[u]) & mapMask;
      while (idxMap[slot].key != NULL)
        slot = (slot + 1u) & mapMask;
      idxMap[slot].key = cand[u];
      idxMap[slot].idx = (uint32_t)u;
    }

    /* Pass 1.5 (AB02): propagate strong reachability from explicit roots only along strong edges. */
    {
      size_t sqHead = 0, sqTail = 0;
      for (size_t u = 0; u < explicitCandCount; ++u) {
        strongFlags[u] = 1;
        bfsQ[sqTail++] = (uint32_t)u;
      }
      while (sqHead < sqTail) {
        uint32_t u = bfsQ[sqHead++];
        Table *h = cand[u];
        int wk = 0, wv = 0;
        zlua_table_weak_mode(g, h, &wk, &wv);
        if (!wv) {
          for (unsigned int ai = 0; ai < h->sizearray; ++ai) {
            const TValue *v = &h->array[ai];
            if (ttistable(v)) {
              Table *child = hvalue(v);
              if (child->marked & kFreezeVisited) {
                uint32_t vIdx = zlua_cand_map_find(idxMap, mapMask, child);
                if (vIdx != UINT32_MAX && !strongFlags[vIdx]) {
                  strongFlags[vIdx] = 1;
                  bfsQ[sqTail++] = vIdx;
                }
              }
            }
          }
        }
        if (!isdummy(h)) {
          Node *limit = gnode(h, cast(size_t, sizenode(h)));
          for (Node *n = gnode(h, 0); n < limit; ++n) {
            if (ttisnil(gval(n)))
              continue;
            const TValue *k = gkey(n);
            const TValue *v = gval(n);
            if (!wk && ttistable(k)) {
              Table *child = hvalue(k);
              if (child->marked & kFreezeVisited) {
                uint32_t vIdx = zlua_cand_map_find(idxMap, mapMask, child);
                if (vIdx != UINT32_MAX && !strongFlags[vIdx]) {
                  strongFlags[vIdx] = 1;
                  bfsQ[sqTail++] = vIdx;
                }
              }
            }
            if (!wv && (!wk || zlua_weak_key_is_strong(k)) && ttistable(v)) {
              Table *child = hvalue(v);
              if (child->marked & kFreezeVisited) {
                uint32_t vIdx = zlua_cand_map_find(idxMap, mapMask, child);
                if (vIdx != UINT32_MAX && !strongFlags[vIdx]) {
                  strongFlags[vIdx] = 1;
                  bfsQ[sqTail++] = vIdx;
                }
              }
            }
          }
        }
      }
    }

    /* Pass 2: inspect each candidate's edges once and build reverse adjacency. */
    for (size_t u = 0; u < cLen && !pinOom; ++u) {
      Table *h = cand[u];
      if (!strongFlags[u] || zlua_freeze_is_intrinsically_open(h))
        openFlags[u] = 1;
      if (!openFlags[u]) {
        for (unsigned int ai = 0; ai < h->sizearray && !openFlags[u] && !pinOom; ++ai) {
          if (!ttisnil(&h->array[ai]))
            zlua_freeze_inspect_edge(g, h, (uint32_t)u, &h->array[ai], openFlags, idxMap, mapMask,
                                     revHead, &revEdges, &eLen, &eCap, &pinOom);
        }
      }
      if (!isdummy(h)) {
        Node *limit = gnode(h, cast(size_t, sizenode(h)));
        for (Node *n = gnode(h, 0); n < limit && !pinOom; ++n) {
          if (ttisnil(gval(n))) {
            if (iscollectable(gkey(n)))
              setdeadvalue(wgkey(n));
          }
          else if (!openFlags[u]) {
            zlua_freeze_inspect_edge(g, h, (uint32_t)u, gkey(n), openFlags, idxMap, mapMask,
                                     revHead, &revEdges, &eLen, &eCap, &pinOom);
            if (!openFlags[u] && !pinOom)
              zlua_freeze_inspect_edge(g, h, (uint32_t)u, gval(n), openFlags, idxMap, mapMask,
                                       revHead, &revEdges, &eLen, &eCap, &pinOom);
          }
        }
      }
    }

    /* Pass 3: BFS taint propagation along reverse edges. */
    if (!pinOom) {
      size_t qHead = 0, qTail = 0;
      for (size_t u = 0; u < cLen; ++u) {
        if (openFlags[u])
          bfsQ[qTail++] = (uint32_t)u;
      }
      while (qHead < qTail) {
        uint32_t x = bfsQ[qHead++];
        for (uint32_t e = revHead[x]; e != UINT32_MAX; e = revEdges[e].next) {
          uint32_t parent = revEdges[e].to;
          if (!openFlags[parent]) {
            openFlags[parent] = 1;
            bfsQ[qTail++] = parent;
          }
        }
      }
    }
  }

  /* Pass 4: clear kFreezeVisited, tag closed strong-reachable candidates + strings/ZVec3Key, single allgc sweep. */
  int hasPending = 0;
  for (size_t u = 0; u < cLen; ++u) {
    Table *h = cand[u];
    h->marked &= (lu_byte)~kFreezeVisited;
    if (!pinOom && !openFlags[u] && iswhite(h)) {
      h->marked |= kFreezePendingFix;
      hasPending = 1;
      for (unsigned int ai = 0; ai < h->sizearray; ++ai) {
        if (!ttisnil(&h->array[ai]))
          zlua_tag_fixed_val(&h->array[ai], &hasPending);
      }
      if (!isdummy(h)) {
        Node *limit = gnode(h, cast(size_t, sizenode(h)));
        for (Node *n = gnode(h, 0); n < limit; ++n) {
          if (!ttisnil(gval(n))) {
            zlua_tag_fixed_val(gkey(n), &hasPending);
            zlua_tag_fixed_val(gval(n), &hasPending);
          }
        }
      }
    }
  }
  if (hasPending)
    *fixedCount += zlua_freeze_sweep_pending(g);

  if (bfsQ != NULL)
    (*g->frealloc)(g->ud, bfsQ, cLen * sizeof(uint32_t), 0);
  if (revEdges != NULL)
    (*g->frealloc)(g->ud, revEdges, eCap * sizeof(ZLuaRevEdge), 0);
  if (revHead != NULL)
    (*g->frealloc)(g->ud, revHead, cLen * sizeof(uint32_t), 0);
  if (strongFlags != NULL)
    (*g->frealloc)(g->ud, strongFlags, cLen * sizeof(uint8_t), 0);
  if (openFlags != NULL)
    (*g->frealloc)(g->ud, openFlags, cLen * sizeof(uint8_t), 0);
  if (idxMap != NULL)
    (*g->frealloc)(g->ud, idxMap, mapCap * sizeof(ZLuaCandMapEntry), 0);
  if (cand != NULL)
    (*g->frealloc)(g->ud, cand, cCap * sizeof(Table *), 0);
  return 1;
}

LUA_API int xzlua_is_frozen (lua_State *L) {
  lua_lock(L);
  const TValue *o = zlua_index2value(L, 1);
  int frozen = (ttistable(o) && ((hvalue(o)->zlua_ic_cached & ZLUA_WATCH_FROZEN) != 0));
  lua_unlock(L);
  lua_pushboolean(L, frozen);
  return 1;
}

LUA_API int xzlua_freeze (lua_State *L) {
  luaL_checktype(L, 1, LUA_TTABLE);
  int recursive = lua_toboolean(L, 2);
  global_State *g = G(L);
  lua_Integer fixedCount = 0;
  lua_lock(L);
  TValue *o0 = zlua_index2value(L, 1);
  if (!ttistable(o0)) {
    lua_unlock(L);
    lua_pushvalue(L, 1);
    lua_pushinteger(L, 0);
    return 2;
  }
  Table *root0 = hvalue(o0);
  if ((root0->zlua_ic_cached & ZLUA_WATCH_FROZEN) && (root0->marked & kFreezePinned)) {
    lua_unlock(L);
    lua_pushvalue(L, 1);
    lua_pushinteger(L, 0);
    return 2;
  }
  if (g->gcstate != GCSpause)
    luaC_runtilstate(L, bitmask(GCSpause));
  TValue *o = zlua_index2value(L, 1);
  if (!ttistable(o)) {
    lua_unlock(L);
    lua_pushvalue(L, 1);
    lua_pushinteger(L, 0);
    return 2;
  }
  Table *root = hvalue(o);
  if (!zlua_freeze_graph(L, &root, 1u, recursive, NULL, &fixedCount))
    luaD_throw(L, LUA_ERRMEM);
  lua_unlock(L);
  lua_pushvalue(L, 1);
  lua_pushinteger(L, fixedCount);
  return 2;
}

static int zlua_batch_append_root (global_State *g, Table *t,
                                   Table ***roots, size_t *rlen, size_t *rcap) {
  if (*rlen >= *rcap) {
    size_t newCap = (*rcap == 0) ? 32u : (*rcap * 2u);
    if (newCap > SIZE_MAX / sizeof(Table *))
      return 0;
    Table **nr = (Table **)(*g->frealloc)(g->ud, *roots,
                                          (*rcap) * sizeof(Table *),
                                          newCap * sizeof(Table *));
    if (nr == NULL)
      return 0;
    *roots = nr;
    *rcap = newCap;
  }
  (*roots)[(*rlen)++] = t;
  return 1;
}

LUA_API int xzlua_freeze_batch (lua_State *L) {
  luaL_checktype(L, 1, LUA_TTABLE);
  int recursive = lua_toboolean(L, 2);
  global_State *g = G(L);
  lua_Integer frozenTables = 0;
  lua_Integer fixedCount = 0;
  lua_lock(L);
  TValue *o0 = zlua_index2value(L, 1);
  if (!ttistable(o0)) {
    lua_unlock(L);
    lua_pushinteger(L, 0);
    lua_pushinteger(L, 0);
    return 2;
  }
  Table *list0 = hvalue(o0);
  int needsWork = 0;
  for (unsigned int ai = 0; ai < list0->sizearray && !needsWork; ++ai) {
    const TValue *v = &list0->array[ai];
    if (ttistable(v)) {
      Table *t = hvalue(v);
      if (!((t->zlua_ic_cached & ZLUA_WATCH_FROZEN) && (t->marked & kFreezePinned)))
        needsWork = 1;
    }
  }
  if (!needsWork && !isdummy(list0)) {
    Node *limit = gnode(list0, cast(size_t, sizenode(list0)));
    for (Node *n = gnode(list0, 0); n < limit; ++n) {
      if (!ttisnil(gval(n)) && ttistable(gval(n))) {
        Table *t = hvalue(gval(n));
        if (!((t->zlua_ic_cached & ZLUA_WATCH_FROZEN) && (t->marked & kFreezePinned))) {
          needsWork = 1;
          break;
        }
      }
    }
  }
  if (!needsWork) {
    lua_unlock(L);
    lua_pushinteger(L, 0);
    lua_pushinteger(L, 0);
    return 2;
  }
  if (g->gcstate != GCSpause)
    luaC_runtilstate(L, bitmask(GCSpause));
  TValue *o = zlua_index2value(L, 1);
  if (!ttistable(o)) {
    lua_unlock(L);
    lua_pushinteger(L, 0);
    lua_pushinteger(L, 0);
    return 2;
  }
  Table *list = hvalue(o);
  Table **roots = NULL;
  size_t rlen = 0;
  size_t rcap = 0;
  int snapOk = 1;
  for (unsigned int ai = 0; ai < list->sizearray; ++ai) {
    const TValue *v = &list->array[ai];
    if (ttistable(v)) {
      if (!zlua_batch_append_root(g, hvalue(v), &roots, &rlen, &rcap)) {
        snapOk = 0;
        break;
      }
    }
  }
  if (snapOk && !isdummy(list)) {
    Node *limit = gnode(list, cast(size_t, sizenode(list)));
    for (Node *n = gnode(list, 0); n < limit; ++n) {
      if (!ttisnil(gval(n)) && ttistable(gval(n))) {
        if (!zlua_batch_append_root(g, hvalue(gval(n)), &roots, &rlen, &rcap)) {
          snapOk = 0;
          break;
        }
      }
    }
  }
  if (!snapOk) {
    if (roots != NULL)
      (*g->frealloc)(g->ud, roots, rcap * sizeof(Table *), 0);
    luaD_throw(L, LUA_ERRMEM);
  }
  int graphOk = 1;
  if (rlen > 0)
    graphOk = zlua_freeze_graph(L, roots, rlen, recursive, &frozenTables, &fixedCount);
  if (roots != NULL)
    (*g->frealloc)(g->ud, roots, rcap * sizeof(Table *), 0);
  if (!graphOk)
    luaD_throw(L, LUA_ERRMEM);
  lua_unlock(L);
  lua_pushinteger(L, frozenTables);
  lua_pushinteger(L, fixedCount);
  return 2;
}

LUA_API int xzlua_freeze_protos (lua_State *L) {
  global_State *g = G(L);
  lua_Integer fixedCount = 0;
  int hasPending = 0;
  lua_lock(L);
  if (g->gcstate != GCSpause)
    luaC_runtilstate(L, bitmask(GCSpause));
  for (GCObject *co = g->allgc; co != NULL; co = co->next) {
    if (co->tt != LUA_TPROTO)
      continue;
    Proto *p = gco2p(co);
    int closed = 1;
    for (int i = 0; i < p->sizek; ++i) {
      if (iscollectable(&p->k[i]) && !ttisstring(&p->k[i])) {
        closed = 0;
        break;
      }
    }
    if (!closed)
      continue;
    p->cache = NULL;
    p->zlua_jit_state |= 0x40u;  /* frozen proto: pushclosure will never repopulate p->cache */
    co->marked |= kFreezePendingFix;
    hasPending = 1;
    if (p->source != NULL && iswhite(p->source))
      p->source->marked |= kFreezePendingFix;
    for (int i = 0; i < p->sizek; ++i) {
      if (ttisstring(&p->k[i]) && iswhite(tsvalue(&p->k[i])))
        tsvalue(&p->k[i])->marked |= kFreezePendingFix;
    }
    for (int i = 0; i < p->sizelocvars; ++i) {
      if (p->locvars[i].varname != NULL && iswhite(p->locvars[i].varname))
        p->locvars[i].varname->marked |= kFreezePendingFix;
    }
    for (int i = 0; i < p->sizeupvalues; ++i) {
      if (p->upvalues[i].name != NULL && iswhite(p->upvalues[i].name))
        p->upvalues[i].name->marked |= kFreezePendingFix;
    }
  }
  if (hasPending)
    fixedCount = zlua_freeze_sweep_pending(g);
  lua_unlock(L);
  lua_pushinteger(L, fixedCount);
  return 1;
}

static void zlua_accum_gc_list (const GCObject *head, int isFixed,
                                lua_Integer *protoCount, lua_Integer *protoBytes,
                                lua_Integer *icProtoCount, lua_Integer *icBytes,
                                lua_Integer *frozenTableCount, lua_Integer *compactFrozenCount,
                                lua_Integer *fixedCount) {
  for (const GCObject *co = head; co != NULL; co = co->next) {
    if (isFixed)
      (*fixedCount)++;
    if (co->tt == LUA_TPROTO) {
      const Proto *p = gco2p(co);
      (*protoCount)++;
      size_t pb = sizeof(Proto)
                + (size_t)p->sizecode * sizeof(Instruction)
                + (size_t)p->sizep * sizeof(Proto *)
                + (size_t)p->sizek * sizeof(TValue)
                + (size_t)p->sizelineinfo * sizeof(ls_byte)
                + (size_t)p->sizeabslineinfo * sizeof(AbsLineInfo)
                + (size_t)p->sizelocvars * sizeof(LocVar)
                + (size_t)p->sizeupvalues * sizeof(Upvaldesc);
      *protoBytes += (lua_Integer)pb;
      if (p->zlua_ic != NULL) {
        (*icProtoCount)++;
        *icBytes += (lua_Integer)((size_t)p->sizecode * sizeof(ZLuaICSlot));
      }
    }
    else if (co->tt == LUA_TTABLE) {
      const Table *h = gco2t(co);
      if (h->zlua_ic_cached & ZLUA_WATCH_FROZEN) {
        (*frozenTableCount)++;
        if (h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH)
          (*compactFrozenCount)++;
      }
    }
  }
}

LUA_API int xzlua_memory_stats (lua_State *L) {
  global_State *g = G(L);
  lua_Integer totalBytes = 0;
  lua_Integer protoCount = 0;
  lua_Integer protoBytes = 0;
  lua_Integer icProtoCount = 0;
  lua_Integer icBytes = 0;
  lua_Integer frozenTableCount = 0;
  lua_Integer compactFrozenCount = 0;
  lua_Integer fixedCount = 0;
  size_t slabs = 0, slabBytes = 0, usedBlocks = 0;

  lua_lock(L);
  totalBytes = (lua_Integer)gettotalbytes(g);
  zlua_accum_gc_list(g->allgc, 0, &protoCount, &protoBytes, &icProtoCount, &icBytes,
                     &frozenTableCount, &compactFrozenCount, &fixedCount);
  zlua_accum_gc_list(g->finobj, 0, &protoCount, &protoBytes, &icProtoCount, &icBytes,
                     &frozenTableCount, &compactFrozenCount, &fixedCount);
  zlua_accum_gc_list(g->fixedgc, 1, &protoCount, &protoBytes, &icProtoCount, &icBytes,
                     &frozenTableCount, &compactFrozenCount, &fixedCount);
  lua_unlock(L);

  int slabActive = xzlua_alloc_stats(L, &slabs, &slabBytes, &usedBlocks);
  size_t largePages = 0, largePageBytes = 0;
  int pageHookActive = xzlua_page_stats(L, &largePages, &largePageBytes);

  lua_createtable(L, 0, 15);
  lua_pushinteger(L, totalBytes);                  lua_setfield(L, -2, "total_bytes");
  lua_pushinteger(L, protoBytes);                  lua_setfield(L, -2, "proto_bytes");
  lua_pushinteger(L, protoCount);                  lua_setfield(L, -2, "proto_count");
  lua_pushinteger(L, icBytes);                     lua_setfield(L, -2, "ic_bytes");
  lua_pushinteger(L, icProtoCount);                lua_setfield(L, -2, "ic_proto_count");
  lua_pushinteger(L, frozenTableCount);            lua_setfield(L, -2, "frozen_table_count");
  lua_pushinteger(L, compactFrozenCount);          lua_setfield(L, -2, "compact_frozen_table_count");
  lua_pushinteger(L, fixedCount);                  lua_setfield(L, -2, "fixedgc_count");
  lua_pushboolean(L, slabActive);                  lua_setfield(L, -2, "slab_active");
  lua_pushinteger(L, (lua_Integer)slabs);          lua_setfield(L, -2, "slab_count");
  lua_pushinteger(L, (lua_Integer)slabBytes);      lua_setfield(L, -2, "slab_bytes");
  lua_pushinteger(L, (lua_Integer)usedBlocks);     lua_setfield(L, -2, "slab_used_blocks");
  lua_pushboolean(L, pageHookActive);              lua_setfield(L, -2, "page_hook_active");
  lua_pushinteger(L, (lua_Integer)largePages);     lua_setfield(L, -2, "large_page_count");
  lua_pushinteger(L, (lua_Integer)largePageBytes); lua_setfield(L, -2, "large_page_bytes");
  return 1;
}

LUA_API int xzlua_jit_stats (lua_State *L) {
  ZLuaJitStats st;
  memset(&st, 0, sizeof(st));
  zlua_jit_get_stats(L, &st);
  lua_createtable(L, 0, 13);
  lua_pushboolean(L, st.enabled != 0);                   lua_setfield(L, -2, "enabled");
  lua_pushboolean(L, st.disabled != 0);                  lua_setfield(L, -2, "disabled");
  lua_pushinteger(L, (lua_Integer)st.compiled_loops);    lua_setfield(L, -2, "compiled_loops");
  lua_pushinteger(L, (lua_Integer)st.failed_loops);      lua_setfield(L, -2, "failed_loops");
  lua_pushinteger(L, (lua_Integer)st.active_loops);      lua_setfield(L, -2, "active_loops");
  lua_pushinteger(L, (lua_Integer)st.code_bytes);        lua_setfield(L, -2, "code_bytes");
  lua_pushinteger(L, (lua_Integer)st.code_cap);          lua_setfield(L, -2, "code_cap");
  lua_pushinteger(L, (lua_Integer)st.entries);           lua_setfield(L, -2, "entries");
  lua_pushinteger(L, (lua_Integer)st.deopts);            lua_setfield(L, -2, "deopts");
  lua_pushinteger(L, (lua_Integer)st.retires);           lua_setfield(L, -2, "retires");
  lua_pushinteger(L, (lua_Integer)st.direct_c_compiled); lua_setfield(L, -2, "direct_c_compiled");
  lua_pushinteger(L, (lua_Integer)st.direct_c_failed);   lua_setfield(L, -2, "direct_c_failed");
  lua_createtable(L, 0, 8);
  for (int op = 0; op < NUM_OPCODES && op < 63; ++op) {
    if (st.bailout_by_op[op] != 0) {
      const char *name = luaP_opnames[op];
      if (name != NULL) {
        lua_pushinteger(L, (lua_Integer)st.bailout_by_op[op]);
        lua_setfield(L, -2, name);
      }
    }
  }
  if (st.bailout_by_op[63] != 0) {
    lua_pushinteger(L, (lua_Integer)st.bailout_by_op[63]);
    lua_setfield(L, -2, "STRUCTURAL");
  }
  lua_setfield(L, -2, "bailout_by_op");
  return 1;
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
    zlua_mt_release_cache(G(L), mt);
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

#include "../userdata.inl"

LUA_API void zlua_fast_push_blittable (lua_State *L, int mtRef,
                                       const void *hdr, size_t hdrSize,
                                       const void *payload, size_t payloadSize) {
  push_blittable(L,mtRef,hdr,hdrSize,payload,payloadSize);
}

#include "../reverse.inl"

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

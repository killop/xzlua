/*
** $Id: lvm.c,v 2.268.1.1 2017/04/19 17:39:34 roberto Exp $
** Lua virtual machine
** See Copyright Notice in lua.h
*/

#define lvm_c
#define LUA_CORE

#include "lprefix.h"

#include <float.h>
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lua.h"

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
#include "../arithmetic.h"
#include "zlua_fastmt.h"
#include "zlua_ic.h"
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
#include "jit/zlua_jit.h"
#endif

#if defined(__GNUC__) || defined(__clang__)
#define ZLUA_VM_LIKELY(x)   (__builtin_expect(!!(x), 1))
#define ZLUA_VM_UNLIKELY(x) (__builtin_expect(!!(x), 0))
#define ZLUA_VM_NOINLINE    __attribute__((noinline))
#define ZLUA_VM_FORCEINLINE inline
#elif defined(_MSC_VER)
#define ZLUA_VM_LIKELY(x)   (x)
#define ZLUA_VM_UNLIKELY(x) (x)
#define ZLUA_VM_NOINLINE    __declspec(noinline)
#define ZLUA_VM_FORCEINLINE __forceinline
#else
#define ZLUA_VM_LIKELY(x)   (x)
#define ZLUA_VM_UNLIKELY(x) (x)
#define ZLUA_VM_NOINLINE
#define ZLUA_VM_FORCEINLINE inline
#endif

#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE

#include "../packed.h"
#include "../frame.h"
extern "C" int xzlua_packed_ic(lua_State *, Table *, const TString *, ZLuaICSlot *);

static ZLUA_VM_FORCEINLINE int zlua_ic_is_byobj (const Udata *u) {
  return zlua_ic_valid_ud(getudatamem(u), u->len, ZLUA_UD_BYOBJ);
}

static ZLUA_VM_FORCEINLINE int zlua_ic_is_byval (const Udata *u) {
  return zlua_ic_valid_ud(getudatamem(u), u->len, ZLUA_UD_BYVAL);
}

#if ZLUA_VM_INLINE_VEC
// Table calls can only publish a verified, trivial vector constructor.
// No host entry, stack relocation or reentrant callback is possible here.
static ZLUA_VM_FORCEINLINE int zlua_ic_construct (lua_State *L, const ZLuaICSlot *ic,
                                                StkId ra, int b, int nresults) {
  if (b != 4 || ic->kind != ZLUA_IC_CALL_CTOR_F3 || !(ic->flags & 4) ||
      !(ic->aux16 & ZLUA_VTYPE_TRIVIAL_CTOR) || !ttisnumber(ra+1) ||
      !ttisnumber(ra+2) || !ttisnumber(ra+3)) return 0;
  if (nresults != 0) {
    const auto scalar = [](const TValue *v) {
      return ttisfloat(v) ? (float)fltvalue(v) : (float)ivalue(v);
    };
    setzvec3value(ra,ic->u32B,scalar(ra+1),scalar(ra+2),scalar(ra+3));
  }
  if (luaD_finishresults(L,ra,1,nresults)) L->top = L->ci->top;
  return 1;
}
#endif

static inline int zlua_ic_try_call (lua_State *L, CallInfo *ci, const ZLuaICSlot *ic,
                                    StkId ra, int b, int nresults) {
  const uint8_t kind = ic->kind;
  const int isLeaf = (ic->flags & 1) != 0;
  if (ZLUA_VM_UNLIKELY(!isLeaf && (L->stack_last - L->top) < LUA_MINSTACK))
    return 0;

  int32_t r = 0;
#if ZLUA_VM_INLINE_VEC
  /* A nested call can repopulate this same IC slot. Snapshot its result tag. */
  const bool vectorResult = kind == ZLUA_IC_CALL_INST_V3_RV3;
  const int fullTt = vectorResult ? (int)ic->u32B : 0;
  alignas(16) XZVector result;
#endif
  if (kind == ZLUA_IC_CALL_INST_I4_I4_R4) {
    if (ZLUA_VM_UNLIKELY(b != 4 || !ttisfulluserdata(ra + 1) || uvalue(ra + 1)->metatable != (const Table *)ic->ptrD ||
                         !zlua_ic_is_byobj(uvalue(ra + 1)) ||
                         !ttisinteger(ra + 2) || !ttisinteger(ra + 3)))
      return 0;
    void *self = *(void **)((const uint8_t *)getudatamem(uvalue(ra + 1)) + g_zlua_rt_layout.objPtrOffsetInUd);
    lua_Integer a0 = ivalue(ra + 2);
    lua_Integer a1 = ivalue(ra + 3);
    if (ZLUA_VM_UNLIKELY(self == NULL || (ic->ptrF != NULL && *(const void * const *)self != ic->ptrF) ||
                         a0 < INT32_MIN || a0 > INT32_MAX || a1 < INT32_MIN || a1 > INT32_MAX))
      return 0;
    if (!isLeaf)
      luaD_enterCframe(L, ra, nresults);
    r = zlua_rt_call_inst_i4_i4_r4(L, ic->ptrB, ic->ptrC, self, (int32_t)a0, (int32_t)a1);
  }
  else if (kind == ZLUA_IC_CALL_INST_OBJ_R4) {
    if (ZLUA_VM_UNLIKELY(b != 3 || !ttisfulluserdata(ra + 1) || uvalue(ra + 1)->metatable != (const Table *)ic->ptrD ||
                         !zlua_ic_is_byobj(uvalue(ra + 1)) ||
                         !ttisfulluserdata(ra + 2) || uvalue(ra + 2)->metatable != (const Table *)ic->ptrE ||
                         !zlua_ic_is_byobj(uvalue(ra + 2))))
      return 0;
    void *self = *(void **)((const uint8_t *)getudatamem(uvalue(ra + 1)) + g_zlua_rt_layout.objPtrOffsetInUd);
    void *arg0 = *(void **)((const uint8_t *)getudatamem(uvalue(ra + 2)) + g_zlua_rt_layout.objPtrOffsetInUd);
    if (ZLUA_VM_UNLIKELY(self == NULL || arg0 == NULL ||
                         (ic->ptrF != NULL && *(const void * const *)self != ic->ptrF) ||
                         (ic->ptrG != NULL && *(const void * const *)arg0 != ic->ptrG)))
      return 0;
    if (!isLeaf)
      luaD_enterCframe(L, ra, nresults);
    r = zlua_rt_call_inst_obj_r4(L, ic->ptrB, ic->ptrC, self, arg0);
  }
  else if (kind == ZLUA_IC_CALL_INST_I4_R4) {
    if (ZLUA_VM_UNLIKELY(b != 3 || !ttisfulluserdata(ra + 1) || uvalue(ra + 1)->metatable != (const Table *)ic->ptrD ||
                         !zlua_ic_is_byobj(uvalue(ra + 1)) ||
                         !ttisinteger(ra + 2)))
      return 0;
    void *self = *(void **)((const uint8_t *)getudatamem(uvalue(ra + 1)) + g_zlua_rt_layout.objPtrOffsetInUd);
    lua_Integer a0 = ivalue(ra + 2);
    if (ZLUA_VM_UNLIKELY(self == NULL || (ic->ptrF != NULL && *(const void * const *)self != ic->ptrF) ||
                         a0 < INT32_MIN || a0 > INT32_MAX))
      return 0;
    if (!isLeaf)
      luaD_enterCframe(L, ra, nresults);
    r = zlua_rt_call_inst_i4_r4(L, ic->ptrB, ic->ptrC, self, (int32_t)a0);
  }
  else if (kind == ZLUA_IC_CALL_STATIC_I4_I4_R4) {
    if (ZLUA_VM_UNLIKELY(b != 3 || !ttisinteger(ra + 1) || !ttisinteger(ra + 2)))
      return 0;
    lua_Integer a0 = ivalue(ra + 1);
    lua_Integer a1 = ivalue(ra + 2);
    if (ZLUA_VM_UNLIKELY(a0 < INT32_MIN || a0 > INT32_MAX || a1 < INT32_MIN || a1 > INT32_MAX))
      return 0;
    if (!isLeaf)
      luaD_enterCframe(L, ra, nresults);
    r = zlua_rt_call_static_i4_i4_r4(L, ic->ptrB, ic->ptrC, (int32_t)a0, (int32_t)a1);
  }
  else if (kind == ZLUA_IC_CALL_INST_STR_R4) {
    if (ZLUA_VM_UNLIKELY(b != 3 || !ttisfulluserdata(ra + 1) || uvalue(ra + 1)->metatable != (const Table *)ic->ptrD ||
                         !zlua_ic_is_byobj(uvalue(ra + 1)) ||
                         !ttisstring(ra + 2)))
      return 0;
    void *self = *(void **)((const uint8_t *)getudatamem(uvalue(ra + 1)) + g_zlua_rt_layout.objPtrOffsetInUd);
    if (ZLUA_VM_UNLIKELY(self == NULL || (ic->ptrF != NULL && *(const void * const *)self != ic->ptrF)))
      return 0;
    // A cache hit is already a rooted CLR object. Reuse the object call
    // boundary without looking up or decoding the same string a second time.
    const TString *text = tsvalue(ra + 2);
    void *arg = xzlua_text_cache(ic->ptrB).lookup(text);
    if (ZLUA_VM_UNLIKELY(!arg && !xzlua_valid_text(text))) return 0;
    if (!isLeaf)
      luaD_enterCframe(L, ra, nresults);
    r = arg ? zlua_rt_call_inst_obj_r4(L, ic->ptrB, ic->ptrC, self, arg)
            : zlua_rt_call_inst_str_r4(L, ic->ptrB, ic->ptrC, self, text);
  }
#if ZLUA_VM_INLINE_VEC
  else if (kind == ZLUA_IC_CALL_INST_V3_RV3) {
    if (ZLUA_VM_UNLIKELY(b != 3 || !ttisfulluserdata(ra + 1) || uvalue(ra + 1)->metatable != (const Table *)ic->ptrD ||
                         !zlua_ic_is_byobj(uvalue(ra + 1)) ||
                         rttype(ra + 2) != (int)ic->u32A))
      return 0;
    void *self = *(void **)((const uint8_t *)getudatamem(uvalue(ra + 1)) + g_zlua_rt_layout.objPtrOffsetInUd);
    if (ZLUA_VM_UNLIKELY(self == NULL || (ic->ptrF != NULL && *(const void * const *)self != ic->ptrF)))
      return 0;
    alignas(16) const XZVector input{(ra + 2)->value_.v2.x, (ra + 2)->value_.v2.y, (ra + 2)->z_};
    if (!isLeaf)
      luaD_enterCframe(L, ra, nresults);
    zlua_rt_call_inst_v3_rv3(L, ic->ptrC, self, &input, &result);
  }
#endif
  else {
    return 0;
  }

  if (L->ci != ci) {
    luaD_returnhook(L, L->ci);
    L->ci = ci;
  }
  /* Both the call and the return hook can move the Lua stack. */
  ra = ci->u.l.base + GETARG_A(*(ci->u.l.savedpc - 1));
  if (nresults != 0) {
#if ZLUA_VM_INLINE_VEC
    if (vectorResult) { setzvec3value(ra, fullTt, result.x, result.y, result.z); }
    else
#endif
    { setivalue(ra, r); }
  }
  if (luaD_finishresults(L, ra, 1, nresults))
    L->top = ci->top;
  return 1;
}

/* All offsets in an access plan are relative to a verified receiver. */
static ZLUA_VM_FORCEINLINE uint8_t *zlua_ic_receiver (const ZLuaICSlot *ic, const TValue *tbl) {
  if (!ttisfulluserdata(tbl) || ic->ptrF == NULL) return NULL;
  const Udata *u = uvalue(tbl);
  if (u->metatable != ic->ptrA || !zlua_ic_is_byobj(u)) return NULL;
  uint8_t *obj;
  memcpy(&obj, (const uint8_t *)getudatamem(u) + g_zlua_rt_layout.objPtrOffsetInUd, sizeof(obj));
  if (!obj) return NULL;
  const void *klass;
  memcpy(&klass, obj, sizeof(klass));
  return klass == ic->ptrF ? obj : NULL;
}

extern "C" int xzlua_read_record(lua_State *, const void *, const void *);

// Use EXTRA_STACK just like luaT_callTM. Keep the actual getter or setter
// frame so a callback can reenter, grow the stack, or raise without replay.
static ZLUA_VM_NOINLINE int xzlua_accessor(lua_State *L, const ZLuaICSlot *ic,
                                           const TValue *receiver, StkId dest, const TValue *value) {
  if (L->hookmask) return 0;
  auto *self = zlua_ic_receiver(ic,receiver);
  if (!self) return 0;
  ptrdiff_t result = dest ? savestack(L,dest) : 0;
  auto *getter = (CClosure *)ic->ptrB;
  if (dest && getter->xzKind == ReadRecord) {
    if (L->top >= L->stack_last || !xzlua_read_record(L,getter->xzMethod,self)) return 0;
    setobjs2s(L,restorestack(L,result),--L->top);
    return 1;
  }
  StkId fn = L->top;
  setclCvalue(L,fn,getter);
  setobj2s(L,fn+1,receiver);
  if (value) { setobj2s(L,fn+2,value); }
  L->top += value ? 3 : 2;
  luaD_callnoyield(L,fn,dest ? 1 : 0);
  if (dest) { setobjs2s(L,restorestack(L,result),--L->top); }
  return 1;
}

#include "../elements.h"

static ZLUA_VM_FORCEINLINE int zlua_ic_index (const ZLuaICSlot *ic, const TValue *tbl,
                                             const TValue *key, StkId out, const TValue *val) {
  ZLuaIndexLayout layout;
  if (!ttisinteger(key) || !zlua_ic_index_layout(ic, val != NULL, &layout)) return 0;
  uint8_t *obj = zlua_ic_receiver(ic, tbl);
  if (!obj) return 0;
  uint8_t *p = zlua_index_address(ic, layout, obj, ivalue(key));
  if (!p) return 0;
  if (!val) return zlua_load_element(p, layout.element, layout.fullTt, out);
  if (!zlua_store_element(p, layout.element, layout.fullTt, val)) return 0;
  xzlua_written(ic, layout, obj);
  return 1;
}

static ZLUA_VM_FORCEINLINE int zlua_ic_read_struct (const ZLuaICSlot *ic, const TValue *tbl,
                                                   ZLuaElementKind element, StkId out) {
  if (!ttisfulluserdata(tbl) || !ic->ptrF) return 0;
  const Udata *u = uvalue(tbl);
  const size_t payload = g_zlua_rt_layout.byValPayloadOffset;
  if (u->metatable != ic->ptrA || payload < sizeof(void *) || !zlua_ic_is_byval(u) ||
      ic->u32A > u->len - payload || zlua_element_size(element) > u->len - payload - ic->u32A)
    return 0;
  const uint8_t *ud = (const uint8_t *)getudatamem(u);
  if (ud[g_zlua_rt_layout.byValPooledOffset]) return 0;
  /* LuaEnv statically verifies that the class pointer ends the header. */
  const void *klass;
  memcpy(&klass, ud + payload - sizeof(klass), sizeof(klass));
  return klass == ic->ptrF && zlua_load_element(ud + payload + ic->u32A, element, 0, out);
}

ZLUA_VM_FORCEINLINE int zlua_ic_try_get (lua_State *L, const ZLuaICSlot *ic,
                                         const TValue *tbl, const TValue *key, StkId out) {
  const uint8_t kind = ic->kind;
  if (kind == ZLUA_IC_LUA_TABLE_SLOT) {
    if (ttistable(tbl) && ic->ptrA == hvalue(tbl) && ic->u32A == hvalue(tbl)->zlua_shape_ver) {
      const TValue *sv = (const TValue *)ic->ptrB;
      if (!ttisnil(sv)) { setobj2s(L, out, sv); return 1; }
    }
    return 0;
  }
  if (ic->flags & ZLUA_IC_INDEXED) return zlua_ic_index(ic, tbl, key, out, NULL);
  const ZLuaElementKind element = zlua_ic_element(ic);
  if (element != ZLUA_ELEM_NONE) {
    if (kind >= ZLUA_IC_STATIC_FIELD_I32 && kind <= ZLUA_IC_STATIC_FIELD_BOOL) {
      if (!ttistable(tbl) || hvalue(tbl) != ic->ptrA || hvalue(tbl)->zlua_shape_ver != ic->u32A) return 0;
      return zlua_load_element((const uint8_t *)ic->ptrB, element, 0, out);
    }
    if (kind >= XZ_IC_PACKED_I32 && kind <= XZ_IC_PACKED_F64) {
      if (!ttisfulluserdata(tbl)) return 0;
      const Udata *u = uvalue(tbl);
      const uint8_t *data = (const uint8_t *)getudatamem(u);
      return u->metatable == ic->ptrA && u->len == 8u + ic->u32B &&
             xzlua_is_packed(data,u->len) && zlua_load_element(data + 8 + ic->u32A,element,0,out);
    }
    if (kind >= ZLUA_IC_BYVAL_FIELD_I32 && kind <= ZLUA_IC_BYVAL_FIELD_F64)
      return zlua_ic_read_struct(ic, tbl, element, out);
    const uint8_t *obj = zlua_ic_receiver(ic, tbl);
    return obj && zlua_load_element(obj + ic->u32A, element, ic->u32B, out);
  }
  if (kind == ZLUA_IC_OBJ_METHOD) {
    if (ZLUA_VM_LIKELY(ttisfulluserdata(tbl) && uvalue(tbl)->metatable == (const Table *)ic->ptrA &&
                       zlua_ic_dispatchable(uvalue(tbl)->metatable))) {
      const Table *idxTbl = zlua_mt_index_tbl(G(L), uvalue(tbl)->metatable);
      if (ZLUA_VM_LIKELY(idxTbl != NULL && idxTbl->zlua_shape_ver == ic->u32A)) {
        const TValue *sv = (const TValue *)ic->ptrB;
        if (ZLUA_VM_LIKELY(!ttisnil(sv))) {
          setobj2s(L, out, sv);
          return 1;
        }
      }
    }
    return 0;
  }
  if (kind == ZLUA_IC_STATIC_METHOD) {
    if (ZLUA_VM_LIKELY(ttistable(tbl))) {
      Table *h = hvalue(tbl);
      if (ZLUA_VM_LIKELY(h == (const Table *)ic->ptrA && h->zlua_shape_ver == ic->u32A &&
                         h->metatable != NULL && h->metatable->zlua_mt_kind != 0)) {
        const Table *idxTbl = zlua_mt_index_tbl(G(L), h->metatable);
        if (ZLUA_VM_LIKELY(idxTbl != NULL && idxTbl->zlua_shape_ver == ic->u32B)) {
          const TValue *sv = (const TValue *)ic->ptrB;
          if (ZLUA_VM_LIKELY(!ttisnil(sv))) {
            setobj2s(L, out, sv);
            return 1;
          }
        }
      }
    }
  }
#if ZLUA_VM_INLINE_VEC
  if (kind == ZLUA_IC_ZVEC_FIELD) {
    if (ZLUA_VM_LIKELY(rttype(tbl) == (int)ic->u32B)) {
      float fv = (ic->u32A == 0) ? tbl->value_.v2.x : ((ic->u32A == 1) ? tbl->value_.v2.y : tbl->z_);
      setfltvalue(out, (lua_Number)fv);
      return 1;
    }
    return 0;
  }
#endif
  if (kind == ZLUA_IC_OBJ_FIELD_STRING) {
    const uint8_t *obj = zlua_ic_receiver(ic, tbl);
    if (!obj) return 0;
    const void *csStr;
    memcpy(&csStr, obj + ic->u32A, sizeof(csStr));
    if (csStr == NULL) { setnilvalue(out); return 1; }
    size_t slot = zlua_cs_str_slot(csStr);
    global_State *g = G(L);
    if (g->zlua_cs_str_key[slot] == csStr && g->zlua_cs_str_val[slot] != NULL) {
      setsvalue(L, out, g->zlua_cs_str_val[slot]);
      return 1;
    }
  }
  return 0;
}

ZLUA_VM_FORCEINLINE int zlua_ic_try_set (lua_State *L, const ZLuaICSlot *ic, TValue *tbl,
                                         const TValue *key, const TValue *val) {
  const uint8_t kind = ic->kind;
  if (ic->flags & 2) return 0;
  if (kind == ZLUA_IC_OBJ_FIELD_STRING) {
    uint8_t *obj = zlua_ic_receiver(ic,tbl);
    return obj && xzlua_store_text(L,obj,obj+ic->u32A,val);
  }
  if (ic->flags & ZLUA_IC_INDEXED) return zlua_ic_index(ic, tbl, key, NULL, val);
  if ((kind >= ZLUA_IC_OBJ_FIELD_I32 && kind <= ZLUA_IC_OBJ_FIELD_BOOL) ||
      kind == ZLUA_IC_OBJ_FIELD_ZVEC3 || kind == ZLUA_IC_OBJ_FIELD_ZVEC2) {
    uint8_t *obj = zlua_ic_receiver(ic, tbl);
    return obj && zlua_store_element(obj + ic->u32A, zlua_ic_element(ic), ic->u32B, val);
  }
#if ZLUA_VM_INLINE_VEC
  if (kind == ZLUA_IC_ZVEC_FIELD) {
    if (rttype(tbl) != (int)ic->u32B || !ttisnumber(val)) return 0;
    float fv = ttisfloat(val) ? (float)fltvalue(val) : (float)ivalue(val);
    if (ic->u32A == 0) tbl->value_.v2.x = fv;
    else if (ic->u32A == 1) tbl->value_.v2.y = fv;
    else tbl->z_ = fv;
    return 1;
  }
#endif
  return 0;
}

/* Prepare metadata separately. A rejected lookup must not leave partial
** type feedback for a later interpreter hit or JIT compilation. */
enum ZLuaLookup { ZLUA_READ, ZLUA_WRITE, ZLUA_METHOD };

ZLUA_VM_NOINLINE static void zlua_ic_populate_access (lua_State *L, ZLuaICSlot *ic, ZLuaLookup lookup,
                                                      const TValue *tbl, const TValue *key, int isConstKey) {
  if (!g_zlua_rt_layout.initialized)
    return;
#if ZLUA_VM_INLINE_VEC
  if (ttis_zvec(tbl) && lookup != ZLUA_METHOD) {
    if (isConstKey && ttisshrstring(key) && tsvalue(key)->shrlen == 1) {
      uint16_t vid = zvec_id(tbl);
      if (vid > 0 && vid < G(L)->zlua_vtype_count &&
          G(L)->zlua_vtypes[vid].mt != NULL && zlua_ic_dispatchable(G(L)->zlua_vtypes[vid].mt)) {
        const uint8_t ch = (uint8_t)getstr(tsvalue(key))[0];
        if (ch != 0) {
          const int dims = G(L)->zlua_vtypes[vid].dims;
          for (int ci = 0; ci < dims; ++ci) {
            if (G(L)->zlua_vtypes[vid].fieldChar[ci] == ch) {
              memset(ic, 0, sizeof(*ic));
              ic->kind = ZLUA_IC_ZVEC_FIELD;
              ic->flags = 1;
              ic->u32A = (uint32_t)ci;
              ic->u32B = (uint32_t)rttype(tbl);
              ic->epoch = G(L)->zlua_ic_epoch;
              return;
            }
          }
        }
      }
    }
    return;
  }
#endif
  const bool integer = ttisinteger(key);
  if (!integer && !(isConstKey && ttisshrstring(key))) return;
  const TString *name = integer ? NULL : tsvalue(key);
  ZLuaICSlot candidate{};
  if (ttisfulluserdata(tbl)) {
    Udata *u = uvalue(tbl);
    Table *mt = u->metatable;
    if (!mt) return;
    if (!zlua_ic_is_byobj(u)) {
      if (lookup == ZLUA_READ && name && xzlua_is_packed(getudatamem(u),u->len) &&
          xzlua_packed_ic(L,mt,name,&candidate)) {
        candidate.flags = (uint8_t)(zlua_field_element(candidate.kind) << ZLUA_IC_ELEMENT_SHIFT);
        candidate.epoch = G(L)->zlua_ic_epoch;
        *ic = candidate;
        return;
      }
      if (integer || lookup == ZLUA_WRITE || !zlua_ic_is_byval(u)) return;
    }
    if (!zlua_ic_dispatchable(mt)) return;
    const void *ud = getudatamem(u);
    const bool write = lookup == ZLUA_WRITE;
    if (write) {
      if (!zlua_rt_populate_set_ic(L, mt, ud, name, 0, integer, &candidate)) return;
    }
    else if (!zlua_rt_populate_get_ic(L, mt, ud, name, 0, integer, &candidate)) return;
    if (lookup == ZLUA_METHOD && candidate.kind != ZLUA_IC_OBJ_METHOD) return;
    if (integer) {
      if (!zlua_ic_prepare_index(&candidate, write)) return;
    }
    if (candidate.kind == ZLUA_IC_OBJ_METHOD) {
      Table *idx = zlua_mt_index_tbl(G(L), mt);
      if (idx == NULL) return;
      candidate.u32A = idx->zlua_shape_ver;
      idx->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;
    }
    mt->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
  }
  else if (ttistable(tbl) && lookup == ZLUA_READ && name) {
    Table *h = hvalue(tbl);
    if (!h->metatable || !zlua_ic_dispatchable(h->metatable) ||
        !zlua_rt_populate_get_ic(L, h, NULL, name, 1, 0, &candidate)) return;
    h->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;
    candidate.u32A = h->zlua_shape_ver;
    if (candidate.kind == ZLUA_IC_STATIC_METHOD) {
      Table *idx = zlua_mt_index_tbl(G(L), h->metatable);
      if (idx == NULL) return;
      candidate.u32B = idx->zlua_shape_ver;
      idx->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;
      h->metatable->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
    }
  }
  else return;
  if (!integer)
    candidate.flags |= (uint8_t)(zlua_field_element(candidate.kind) << ZLUA_IC_ELEMENT_SHIFT);
  candidate.epoch = G(L)->zlua_ic_epoch;
  *ic = candidate;
}
#endif


/* limit for table tag-method chains (to avoid loops) */
#define MAXTAGLOOP	2000



/*
** 'l_intfitsf' checks whether a given integer can be converted to a
** float without rounding. Used in comparisons. Left undefined if
** all integers fit in a float precisely.
*/
#if !defined(l_intfitsf)

/* number of bits in the mantissa of a float */
#define NBM		(l_mathlim(MANT_DIG))

/*
** Check whether some integers may not fit in a float, that is, whether
** (maxinteger >> NBM) > 0 (that implies (1 << NBM) <= maxinteger).
** (The shifts are done in parts to avoid shifting by more than the size
** of an integer. In a worst case, NBM == 113 for long double and
** sizeof(integer) == 32.)
*/
#if ((((LUA_MAXINTEGER >> (NBM / 4)) >> (NBM / 4)) >> (NBM / 4)) \
	>> (NBM - (3 * (NBM / 4))))  >  0

#define l_intfitsf(i)  \
  (-((lua_Integer)1 << NBM) <= (i) && (i) <= ((lua_Integer)1 << NBM))

#endif

#endif



/*
** Try to convert a value to a float. The float case is already handled
** by the macro 'tonumber'.
*/
int luaV_tonumber_ (const TValue *obj, lua_Number *n) {
  TValue v;
  if (ttisinteger(obj)) {
    *n = cast_num(ivalue(obj));
    return 1;
  }
  else if (cvt2num(obj) &&  /* string convertible to number? */
            luaO_str2num(svalue(obj), &v) == vslen(obj) + 1) {
    *n = nvalue(&v);  /* convert result of 'luaO_str2num' to a float */
    return 1;
  }
  else
    return 0;  /* conversion failed */
}


/*
** try to convert a value to an integer, rounding according to 'mode':
** mode == 0: accepts only integral values
** mode == 1: takes the floor of the number
** mode == 2: takes the ceil of the number
*/
int luaV_tointeger (const TValue *obj, lua_Integer *p, int mode) {
  TValue v;
 again:
  if (ttisfloat(obj)) {
    lua_Number n = fltvalue(obj);
    lua_Number f = l_floor(n);
    if (n != f) {  /* not an integral value? */
      if (mode == 0) return 0;  /* fails if mode demands integral value */
      else if (mode > 1)  /* needs ceil? */
        f += 1;  /* convert floor to ceil (remember: n != f) */
    }
    return lua_numbertointeger(f, p);
  }
  else if (ttisinteger(obj)) {
    *p = ivalue(obj);
    return 1;
  }
  else if (cvt2num(obj) &&
            luaO_str2num(svalue(obj), &v) == vslen(obj) + 1) {
    obj = &v;
    goto again;  /* convert result from 'luaO_str2num' to an integer */
  }
  return 0;  /* conversion failed */
}


/*
** Try to convert a 'for' limit to an integer, preserving the
** semantics of the loop.
** (The following explanation assumes a non-negative step; it is valid
** for negative steps mutatis mutandis.)
** If the limit can be converted to an integer, rounding down, that is
** it.
** Otherwise, check whether the limit can be converted to a number.  If
** the number is too large, it is OK to set the limit as LUA_MAXINTEGER,
** which means no limit.  If the number is too negative, the loop
** should not run, because any initial integer value is larger than the
** limit. So, it sets the limit to LUA_MININTEGER. 'stopnow' corrects
** the extreme case when the initial value is LUA_MININTEGER, in which
** case the LUA_MININTEGER limit would still run the loop once.
*/
static int forlimit (const TValue *obj, lua_Integer *p, lua_Integer step,
                     int *stopnow) {
  *stopnow = 0;  /* usually, let loops run */
  if (!luaV_tointeger(obj, p, (step < 0 ? 2 : 1))) {  /* not fit in integer? */
    lua_Number n;  /* try to convert to float */
    if (!tonumber(obj, &n)) /* cannot convert to float? */
      return 0;  /* not a number */
    if (luai_numlt(0, n)) {  /* if true, float is larger than max integer */
      *p = LUA_MAXINTEGER;
      if (step < 0) *stopnow = 1;
    }
    else {  /* float is smaller than min integer */
      *p = LUA_MININTEGER;
      if (step >= 0) *stopnow = 1;
    }
  }
  return 1;
}


/*
** Finish the table access 'val = t[key]'.
** if 'slot' is NULL, 't' is not a table; otherwise, 'slot' points to
** t[k] entry (which must be nil).
*/
void luaV_finishget (lua_State *L, const TValue *t, TValue *key, StkId val,
                      const TValue *slot) {
  int loop;  /* counter to avoid infinite loops */
  const TValue *tm;  /* metamethod */
  for (loop = 0; loop < MAXTAGLOOP; loop++) {
#if ZLUA_FAST_METATABLE
    {
      Table *mt = NULL;
      if (ttisfulluserdata(t))
        mt = uvalue(t)->metatable;
      else if (ttistable(t))
        mt = hvalue(t)->metatable;
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
      else if (ttis_zvec(t)) {
        uint16_t vid = zvec_id(t);
        if (vid > 0 && vid < G(L)->zlua_vtype_count) {
          mt = G(L)->zlua_vtypes[vid].mt;
          if (mt != NULL && zlua_ic_dispatchable(mt) && ttisshrstring(key) && tsvalue(key)->shrlen == 1) {
            const uint8_t ch = (uint8_t)getstr(tsvalue(key))[0];
            if (ch != 0) {
              const int dims = G(L)->zlua_vtypes[vid].dims;
              if (ch == G(L)->zlua_vtypes[vid].fieldChar[0]) { setfltvalue(val, (lua_Number)t->value_.v2.x); return; }
              if (ch == G(L)->zlua_vtypes[vid].fieldChar[1]) { setfltvalue(val, (lua_Number)t->value_.v2.y); return; }
              if (dims == 3 && ch == G(L)->zlua_vtypes[vid].fieldChar[2]) { setfltvalue(val, (lua_Number)t->z_); return; }
            }
          }
        }
      }
#endif
      if (mt != NULL && mt->zlua_mt_kind != 0) {
        if (mt->zlua_mt_kind == 3 && ttisinteger(key) && ttisfulluserdata(t)) {
          zlua_vm_array_get(L, mt, t, key, val);
          return;
        }
        if (mt->zlua_mt_kind == 2 && !ttisstring(key)) {
          const TValue *indexerGet = luaH_getint(mt, 1);
          if (!ttisnil(indexerGet)) {
            zlua_vm_call_indexer_get(L, indexerGet, t, key, val);
            return;
          }
        }
        {
          Table *idx = zlua_mt_index_tbl(G(L), mt);
          if (idx != NULL) {
          const TValue *slotv = ttisshrstring(key) ? luaH_getshortstr(idx, tsvalue(key)) : luaH_get(idx, key);
          if (!ttisnil(slotv)) {
            if (zlua_is_getter(slotv))
              zlua_vm_call_getter(L, slotv, t, val);
            else
              setobj2s(L, val, slotv);
            return;
          }
          /* Static type table: extras such as _default live on SMT itself. */
          if (ttistable(t)) {
            const TValue *extra = ttisshrstring(key) ? luaH_getshortstr(mt, tsvalue(key)) : luaH_get(mt, key);
            if (!ttisnil(extra)) {
              setobj2s(L, val, extra);
              return;
            }
          }
          /* Reserved keys (__byval_instance_mt, __nameof, ...) stay nil when absent (not for indexer types like Dictionary). */
          if (mt->zlua_mt_kind != 2 && ttisstring(key)) {
            TString *ks = tsvalue(key);
            const char *s = getstr(ks);
            if (s[0] == '_' && s[1] == '_') {
              setnilvalue(val);
              return;
            }
          }
          /* memberTable.__index: lazy §3.7 full-signature resolve / static extras.
             Always root t/key on L->stack across idx_tm and through error formatting! */
          if (ttistable(t) || (ttisstring(key) && memchr(getstr(tsvalue(key)), '(', tsslen(tsvalue(key))) != NULL)) {
            const TValue *idx_tm = fasttm(L, idx->metatable, TM_INDEX);
            if (idx_tm != NULL && ttisfunction(idx_tm)) {
              ptrdiff_t valOff = savestack(L, val);
              TValue tCopy = *t;
              TValue keyCopy = *key;
              StkId savedBase;
              ptrdiff_t baseOff;
              TValue idxtv;
              luaD_checkstack(L, 8);
              savedBase = L->top;
              setobj2s(L, savedBase, &tCopy);
              setobj2s(L, savedBase + 1, &keyCopy);
              setnilvalue(savedBase + 2);
              L->top = savedBase + 3;
              baseOff = savestack(L, savedBase);
              sethvalue(L, &idxtv, idx);
              luaT_callTM(L, idx_tm, &idxtv, savedBase + 1, savedBase + 2, 1);
              savedBase = restorestack(L, baseOff);
              val = restorestack(L, valOff);
              if (!ttisnil(savedBase + 2)) {
                setobjs2s(L, val, savedBase + 2);
                L->top = savedBase;
                return;
              }
              if (mt->zlua_mt_kind == 2) {
                const TValue *indexerGet = luaH_getint(mt, 1);
                if (!ttisnil(indexerGet)) {
                  L->top = savedBase + 2;
                  zlua_vm_call_indexer_get(L, indexerGet, savedBase, savedBase + 1, val);
                  L->top = restorestack(L, baseOff);
                  return;
                }
              }
              if (mt->zlua_mt_kind == 3 && !ttisstring(savedBase + 1)) {
                const TValue *arrFallback = luaH_getint(mt, 1);
                if (!ttisnil(arrFallback)) {
                  L->top = savedBase + 2;
                  zlua_vm_call_indexer_get(L, arrFallback, savedBase, savedBase + 1, val);
                  L->top = restorestack(L, baseOff);
                  return;
                }
              }
              {
                /* Keep savedBase[0..1] rooted across luaS_newliteral + luaG_runerror GC! */
                L->top = savedBase + 2;
                const TValue *tn = luaH_getshortstr(mt, luaS_newliteral(L, "__zlua_typename"));
                savedBase = restorestack(L, baseOff);
                const char *typeName = (tn != NULL && !ttisnil(tn) && ttisstring(tn))
                                           ? getstr(tsvalue(tn)) : "?";
                const char *memberName = ttisstring(savedBase + 1) ? getstr(tsvalue(savedBase + 1)) : "?";
                luaG_runerror(L, "zlua: member not found: %s.%s", typeName, memberName);
              }
            }
          }
          if (mt->zlua_mt_kind == 2) {
            const TValue *indexerGet = luaH_getint(mt, 1);
            if (!ttisnil(indexerGet)) {
              zlua_vm_call_indexer_get(L, indexerGet, t, key, val);
              return;
            }
          }
          if (mt->zlua_mt_kind == 3 && !ttisstring(key)) {
            const TValue *arrFallback = luaH_getint(mt, 1);
            if (!ttisnil(arrFallback)) {
              zlua_vm_call_indexer_get(L, arrFallback, t, key, val);
              return;
            }
          }
          {
            TValue keyCopy = *key;
            luaD_checkstack(L, 2);
            StkId kAnchor = L->top;
            ptrdiff_t kOff = savestack(L, kAnchor);
            setobj2s(L, kAnchor, &keyCopy);
            L->top = kAnchor + 1;
            const TValue *tn = luaH_getshortstr(mt, luaS_newliteral(L, "__zlua_typename"));
            kAnchor = restorestack(L, kOff);
            const char *typeName = (tn != NULL && !ttisnil(tn) && ttisstring(tn))
                                       ? getstr(tsvalue(tn)) : "?";
            const char *memberName = ttisstring(kAnchor) ? getstr(tsvalue(kAnchor)) : "?";
            luaG_runerror(L, "zlua: member not found: %s.%s", typeName, memberName);
          }
          }
        }
      }
    }
#endif
    if (slot == NULL) {  /* 't' is not a table? */
      lua_assert(!ttistable(t));
      tm = luaT_gettmbyobj(L, t, TM_INDEX);
      if (ttisnil(tm))
        luaG_typeerror(L, t, "index");  /* no metamethod */
      /* else will try the metamethod */
    }
    else {  /* 't' is a table */
      lua_assert(ttisnil(slot));
      tm = fasttm(L, hvalue(t)->metatable, TM_INDEX);  /* table's metamethod */
      if (tm == NULL) {  /* no metamethod? */
        setnilvalue(val);  /* result is nil */
        return;
      }
      /* else will try the metamethod */
    }
    if (ttisfunction(tm)) {  /* is metamethod a function? */
      luaT_callTM(L, tm, t, key, val, 1);  /* call it */
      return;
    }
    t = tm;  /* else try to access 'tm[key]' */
    if (luaV_fastget(L,t,key,slot,luaH_get)) {  /* fast track? */
      setobj2s(L, val, slot);  /* done */
      return;
    }
    /* else repeat (tail call 'luaV_finishget') */
  }
  luaG_runerror(L, "'__index' chain too long; possible loop");
}


/*
** Finish a table assignment 't[key] = val'.
** If 'slot' is NULL, 't' is not a table.  Otherwise, 'slot' points
** to the entry 't[key]', or to 'luaO_nilobject' if there is no such
** entry.  (The value at 'slot' must be nil, otherwise 'luaV_fastset'
** would have done the job.)
*/
void luaV_finishset (lua_State *L, const TValue *t, TValue *key,
                     StkId val, const TValue *slot) {
  int loop;  /* counter to avoid infinite loops */
  for (loop = 0; loop < MAXTAGLOOP; loop++) {
#if ZLUA_FAST_METATABLE
    {
      Table *mt = NULL;
      if (ttisfulluserdata(t))
        mt = uvalue(t)->metatable;
      else if (ttistable(t))
        mt = hvalue(t)->metatable;
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
      else if (ttis_zvec(t)) {
        uint16_t vid = zvec_id(t);
        if (vid > 0 && vid < G(L)->zlua_vtype_count) {
          mt = G(L)->zlua_vtypes[vid].mt;
          if (mt != NULL && zlua_ic_dispatchable(mt) && ttisshrstring(key) && tsvalue(key)->shrlen == 1) {
            const uint8_t ch = (uint8_t)getstr(tsvalue(key))[0];
            if (ch != 0) {
              const int dims = G(L)->zlua_vtypes[vid].dims;
              int comp = -1;
              if (ch == G(L)->zlua_vtypes[vid].fieldChar[0]) comp = 0;
              else if (ch == G(L)->zlua_vtypes[vid].fieldChar[1]) comp = 1;
              else if (dims == 3 && ch == G(L)->zlua_vtypes[vid].fieldChar[2]) comp = 2;
              if (comp >= 0) {
                lua_Number nv;
                if (!tonumber(val, &nv))
                  luaG_runerror(L, "zlua: expected number for struct float field");
                TValue *mut = (TValue *)t;
                if (comp == 0) mut->value_.v2.x = (float)nv;
                else if (comp == 1) mut->value_.v2.y = (float)nv;
                else mut->z_ = (float)nv;
                return;
              }
            }
          }
        }
      }
#endif
      if (mt != NULL && mt->zlua_mt_kind != 0) {
        if (mt->zlua_mt_kind == 3 && ttisinteger(key) && ttisfulluserdata(t)) {
          zlua_vm_array_set(L, mt, t, key, val);
          return;
        }
        if (mt->zlua_mt_kind == 2 && !ttisstring(key)) {
          const TValue *indexerSet = luaH_getint(mt, 2);
          if (!ttisnil(indexerSet)) {
            zlua_vm_call_indexer_set(L, indexerSet, t, key, val);
            return;
          }
        }
        {
          Table *setters = zlua_mt_newindex_tbl(G(L), mt);
          Table *idx = zlua_mt_index_tbl(G(L), mt);
          if (setters != NULL && idx != NULL) {
          const TValue *slotv = ttisshrstring(key) ? luaH_getshortstr(setters, tsvalue(key)) : luaH_get(setters, key);
          if (!ttisnil(slotv) && zlua_is_setter(slotv)) {
            zlua_vm_call_setter(L, slotv, t, val);
            return;
          }
          {
            /* idx lookup only on failure: distinguish read-only vs missing member / string indexer. */
            const TValue *idxv = ttisshrstring(key) ? luaH_getshortstr(idx, tsvalue(key)) : luaH_get(idx, key);
            if (ttisnil(idxv)) {
              if (mt->zlua_mt_kind == 2) {
                const TValue *indexerSet = luaH_getint(mt, 2);
                if (!ttisnil(indexerSet)) {
                  zlua_vm_call_indexer_set(L, indexerSet, t, key, val);
                  return;
                }
              }
              if (mt->zlua_mt_kind == 3 && !ttisstring(key)) {
                const TValue *arrFallback = luaH_getint(mt, 2);
                if (!ttisnil(arrFallback)) {
                  zlua_vm_call_indexer_set(L, arrFallback, t, key, val);
                  return;
                }
              }
            }
            {
              const int isReadOnly = !ttisnil(idxv);
              TValue keyCopy = *key;
              luaD_checkstack(L, 2);
              StkId kAnchor = L->top;
              ptrdiff_t kOff = savestack(L, kAnchor);
              setobj2s(L, kAnchor, &keyCopy);
              L->top = kAnchor + 1;
              const TValue *tn = luaH_getshortstr(mt, luaS_newliteral(L, "__zlua_typename"));
              kAnchor = restorestack(L, kOff);
              const char *typeName = (tn != NULL && !ttisnil(tn) && ttisstring(tn))
                                         ? getstr(tsvalue(tn)) : "?";
              const char *memberName = ttisstring(kAnchor) ? getstr(tsvalue(kAnchor)) : "?";
              if (isReadOnly)
                luaG_runerror(L, "zlua: property is read-only: %s.%s", typeName, memberName);
              luaG_runerror(L, "zlua: member not writable: %s.%s", typeName, memberName);
            }
          }
          }
        }
      }
    }
#endif
    const TValue *tm;  /* '__newindex' metamethod */
    if (slot != NULL) {  /* is 't' a table? */
      Table *h = hvalue(t);  /* save 't' table */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
      zlua_check_not_frozen(L, h);
#endif
      lua_assert(ttisnil(slot));  /* old value must be nil */
      tm = fasttm(L, h->metatable, TM_NEWINDEX);  /* get metamethod */
      if (tm == NULL) {  /* no metamethod? */
        if (slot == luaO_nilobject)  /* no previous entry? */
          slot = luaH_newkey(L, h, key);  /* create one */
        /* no metamethod and (now) there is an entry with given key */
        setobj2t(L, cast(TValue *, slot), val);  /* set its new value */
        invalidateTMcache(h);
        luaC_barrierback(L, h, val);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        zlua_check_table_mutated(L, h);
#endif
        return;
      }
      /* else will try the metamethod */
    }
    else {  /* not a table; check metamethod */
      if (ttisnil(tm = luaT_gettmbyobj(L, t, TM_NEWINDEX)))
        luaG_typeerror(L, t, "index");
    }
    /* try the metamethod */
    if (ttisfunction(tm)) {
      luaT_callTM(L, tm, t, key, val, 0);
      return;
    }
    t = tm;  /* else repeat assignment over 'tm' */
    if (luaV_fastset(L, t, key, slot, luaH_get, val))
      return;  /* done */
    /* else loop */
  }
  luaG_runerror(L, "'__newindex' chain too long; possible loop");
}


/*
** Compare two strings 'ls' x 'rs', returning an integer smaller-equal-
** -larger than zero if 'ls' is smaller-equal-larger than 'rs'.
** The code is a little tricky because it allows '\0' in the strings
** and it uses 'strcoll' (to respect locales) for each segments
** of the strings.
*/
static int l_strcmp (const TString *ls, const TString *rs) {
  const char *l = getstr(ls);
  size_t ll = tsslen(ls);
  const char *r = getstr(rs);
  size_t lr = tsslen(rs);
  for (;;) {  /* for each segment */
    int temp = strcoll(l, r);
    if (temp != 0)  /* not equal? */
      return temp;  /* done */
    else {  /* strings are equal up to a '\0' */
      size_t len = strlen(l);  /* index of first '\0' in both strings */
      if (len == lr)  /* 'rs' is finished? */
        return (len == ll) ? 0 : 1;  /* check 'ls' */
      else if (len == ll)  /* 'ls' is finished? */
        return -1;  /* 'ls' is smaller than 'rs' ('rs' is not finished) */
      /* both strings longer than 'len'; go on comparing after the '\0' */
      len++;
      l += len; ll -= len; r += len; lr -= len;
    }
  }
}


/*
** Check whether integer 'i' is less than float 'f'. If 'i' has an
** exact representation as a float ('l_intfitsf'), compare numbers as
** floats. Otherwise, if 'f' is outside the range for integers, result
** is trivial. Otherwise, compare them as integers. (When 'i' has no
** float representation, either 'f' is "far away" from 'i' or 'f' has
** no precision left for a fractional part; either way, how 'f' is
** truncated is irrelevant.) When 'f' is NaN, comparisons must result
** in false.
*/
static int LTintfloat (lua_Integer i, lua_Number f) {
#if defined(l_intfitsf)
  if (!l_intfitsf(i)) {
    if (f >= -cast_num(LUA_MININTEGER))  /* -minint == maxint + 1 */
      return 1;  /* f >= maxint + 1 > i */
    else if (f > cast_num(LUA_MININTEGER))  /* minint < f <= maxint ? */
      return (i < cast(lua_Integer, f));  /* compare them as integers */
    else  /* f <= minint <= i (or 'f' is NaN)  -->  not(i < f) */
      return 0;
  }
#endif
  return luai_numlt(cast_num(i), f);  /* compare them as floats */
}


/*
** Check whether integer 'i' is less than or equal to float 'f'.
** See comments on previous function.
*/
static int LEintfloat (lua_Integer i, lua_Number f) {
#if defined(l_intfitsf)
  if (!l_intfitsf(i)) {
    if (f >= -cast_num(LUA_MININTEGER))  /* -minint == maxint + 1 */
      return 1;  /* f >= maxint + 1 > i */
    else if (f >= cast_num(LUA_MININTEGER))  /* minint <= f <= maxint ? */
      return (i <= cast(lua_Integer, f));  /* compare them as integers */
    else  /* f < minint <= i (or 'f' is NaN)  -->  not(i <= f) */
      return 0;
  }
#endif
  return luai_numle(cast_num(i), f);  /* compare them as floats */
}


/*
** Return 'l < r', for numbers.
*/
static int LTnum (const TValue *l, const TValue *r) {
  if (ttisinteger(l)) {
    lua_Integer li = ivalue(l);
    if (ttisinteger(r))
      return li < ivalue(r);  /* both are integers */
    else  /* 'l' is int and 'r' is float */
      return LTintfloat(li, fltvalue(r));  /* l < r ? */
  }
  else {
    lua_Number lf = fltvalue(l);  /* 'l' must be float */
    if (ttisfloat(r))
      return luai_numlt(lf, fltvalue(r));  /* both are float */
    else if (luai_numisnan(lf))  /* 'r' is int and 'l' is float */
      return 0;  /* NaN < i is always false */
    else  /* without NaN, (l < r)  <-->  not(r <= l) */
      return !LEintfloat(ivalue(r), lf);  /* not (r <= l) ? */
  }
}


/*
** Return 'l <= r', for numbers.
*/
static int LEnum (const TValue *l, const TValue *r) {
  if (ttisinteger(l)) {
    lua_Integer li = ivalue(l);
    if (ttisinteger(r))
      return li <= ivalue(r);  /* both are integers */
    else  /* 'l' is int and 'r' is float */
      return LEintfloat(li, fltvalue(r));  /* l <= r ? */
  }
  else {
    lua_Number lf = fltvalue(l);  /* 'l' must be float */
    if (ttisfloat(r))
      return luai_numle(lf, fltvalue(r));  /* both are float */
    else if (luai_numisnan(lf))  /* 'r' is int and 'l' is float */
      return 0;  /*  NaN <= i is always false */
    else  /* without NaN, (l <= r)  <-->  not(r < l) */
      return !LTintfloat(ivalue(r), lf);  /* not (r < l) ? */
  }
}


/*
** Main operation less than; return 'l < r'.
*/
int luaV_lessthan (lua_State *L, const TValue *l, const TValue *r) {
  int res;
  if (ttisnumber(l) && ttisnumber(r))  /* both operands are numbers? */
    return LTnum(l, r);
  else if (ttisstring(l) && ttisstring(r))  /* both are strings? */
    return l_strcmp(tsvalue(l), tsvalue(r)) < 0;
  else if ((res = luaT_callorderTM(L, l, r, TM_LT)) < 0)  /* no metamethod? */
    luaG_ordererror(L, l, r);  /* error */
  return res;
}


/*
** Main operation less than or equal to; return 'l <= r'. If it needs
** a metamethod and there is no '__le', try '__lt', based on
** l <= r iff !(r < l) (assuming a total order). If the metamethod
** yields during this substitution, the continuation has to know
** about it (to negate the result of r<l); bit CIST_LEQ in the call
** status keeps that information.
*/
int luaV_lessequal (lua_State *L, const TValue *l, const TValue *r) {
  int res;
  if (ttisnumber(l) && ttisnumber(r))  /* both operands are numbers? */
    return LEnum(l, r);
  else if (ttisstring(l) && ttisstring(r))  /* both are strings? */
    return l_strcmp(tsvalue(l), tsvalue(r)) <= 0;
  else if ((res = luaT_callorderTM(L, l, r, TM_LE)) >= 0)  /* try 'le' */
    return res;
  else {  /* try 'lt': */
    L->ci->callstatus |= CIST_LEQ;  /* mark it is doing 'lt' for 'le' */
    res = luaT_callorderTM(L, r, l, TM_LT);
    L->ci->callstatus ^= CIST_LEQ;  /* clear mark */
    if (res < 0)
      luaG_ordererror(L, l, r);
    return !res;  /* result is negated */
  }
}


/*
** Main operation for equality of Lua values; return 't1 == t2'.
** L == NULL means raw equality (no metamethods)
*/
int luaV_equalobj (lua_State *L, const TValue *t1, const TValue *t2) {
  const TValue *tm;
  if (ttype(t1) != ttype(t2)) {  /* not the same variant? */
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
    if (ttnov(t1) == LUA_TUSERDATA && ttnov(t2) == LUA_TUSERDATA) {
      if (L == NULL) {
        if (ttis_zvec3key(t1) && ttis_zvec3(t2)) {
          const ZVec3Key *vk = zv3kvalue(t1);
          return (vk->fullTt == rttype(t2)) &&
                 (vk->x == t2->value_.v2.x) &&
                 (vk->y == t2->value_.v2.y) &&
                 (vk->z == t2->z_);
        }
        if (ttis_zvec3(t1) && ttis_zvec3key(t2)) {
          const ZVec3Key *vk = zv3kvalue(t2);
          return (vk->fullTt == rttype(t1)) &&
                 (vk->x == t1->value_.v2.x) &&
                 (vk->y == t1->value_.v2.y) &&
                 (vk->z == t1->z_);
        }
        return 0;
      }
      Table *mt1 = ttis_zvec(t1) ? G(L)->zlua_vtypes[zvec_id(t1)].mt : uvalue(t1)->metatable;
      Table *mt2 = ttis_zvec(t2) ? G(L)->zlua_vtypes[zvec_id(t2)].mt : uvalue(t2)->metatable;
      tm = fasttm(L, mt1, TM_EQ);
      if (tm == NULL) tm = fasttm(L, mt2, TM_EQ);
      if (tm == NULL) return 0;
      luaT_callTM(L, tm, t1, t2, L->top, 1);
      return !l_isfalse(L->top);
    }
#endif
    if (ttnov(t1) != ttnov(t2) || ttnov(t1) != LUA_TNUMBER)
      return 0;  /* only numbers can be equal with different variants */
    else {  /* two numbers with different variants */
      lua_Integer i1, i2;  /* compare them as integers */
      return (tointeger(t1, &i1) && tointeger(t2, &i2) && i1 == i2);
    }
  }
  /* values have same type and same variant */
  switch (ttype(t1)) {
    case LUA_TNIL: return 1;
    case LUA_TNUMINT: return (ivalue(t1) == ivalue(t2));
    case LUA_TNUMFLT: return luai_numeq(fltvalue(t1), fltvalue(t2));
    case LUA_TBOOLEAN: return bvalue(t1) == bvalue(t2);  /* true must be 1 !! */
    case LUA_TLIGHTUSERDATA: return pvalue(t1) == pvalue(t2);
    case LUA_TLCF: return fvalue(t1) == fvalue(t2);
    case LUA_TSHRSTR: return eqshrstr(tsvalue(t1), tsvalue(t2));
    case LUA_TLNGSTR: return luaS_eqlngstr(tsvalue(t1), tsvalue(t2));
    case LUA_TUSERDATA: {
      if (uvalue(t1) == uvalue(t2)) return 1;
      else if (L == NULL) return 0;
      tm = fasttm(L, uvalue(t1)->metatable, TM_EQ);
      if (tm == NULL)
        tm = fasttm(L, uvalue(t2)->metatable, TM_EQ);
      break;  /* will try TM */
    }
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
    case LUA_TZVEC3KEY: {
      const ZVec3Key *v1 = zv3kvalue(t1);
      const ZVec3Key *v2 = zv3kvalue(t2);
      return (v1 == v2) ||
             (v1->fullTt == v2->fullTt && v1->x == v2->x && v1->y == v2->y && v1->z == v2->z);
    }
    case LUA_TZVEC3_TAG:
    case LUA_TZVEC2_TAG: {
      if (L == NULL) {
        return (rttype(t1) == rttype(t2)) &&
               (t1->value_.v2.x == t2->value_.v2.x) &&
               (t1->value_.v2.y == t2->value_.v2.y) &&
               (ttype(t1) == LUA_TZVEC2_TAG || t1->z_ == t2->z_);
      }
      tm = fasttm(L, G(L)->zlua_vtypes[zvec_id(t1)].mt, TM_EQ);
      if (tm == NULL && rttype(t1) != rttype(t2))
        tm = fasttm(L, G(L)->zlua_vtypes[zvec_id(t2)].mt, TM_EQ);
      if (tm != NULL)
        break;  /* will try TM */
      return (rttype(t1) == rttype(t2)) &&
             (t1->value_.v2.x == t2->value_.v2.x) &&
             (t1->value_.v2.y == t2->value_.v2.y) &&
             (ttype(t1) == LUA_TZVEC2_TAG || t1->z_ == t2->z_);
    }
#endif
    case LUA_TTABLE: {
      if (hvalue(t1) == hvalue(t2)) return 1;
      else if (L == NULL) return 0;
      tm = fasttm(L, hvalue(t1)->metatable, TM_EQ);
      if (tm == NULL)
        tm = fasttm(L, hvalue(t2)->metatable, TM_EQ);
      break;  /* will try TM */
    }
    default:
      return gcvalue(t1) == gcvalue(t2);
  }
  if (tm == NULL)  /* no TM? */
    return 0;  /* objects are different */
  luaT_callTM(L, tm, t1, t2, L->top, 1);  /* call TM */
  return !l_isfalse(L->top);
}


/* macro used by 'luaV_concat' to ensure that element at 'o' is a string */
#define tostring(L,o)  \
	(ttisstring(o) || (cvt2str(o) && (luaO_tostring(L, o), 1)))

#define isemptystr(o)	(ttisshrstring(o) && tsvalue(o)->shrlen == 0)

/* copy strings in stack from top - n up to top - 1 to buffer */
static void copy2buff (StkId top, int n, char *buff) {
  size_t tl = 0;  /* size already copied */
  do {
    size_t l = vslen(top - n);  /* length of string being copied */
    memcpy(buff + tl, svalue(top - n), l * sizeof(char));
    tl += l;
  } while (--n > 0);
}


/*
** Main operation for concatenation: concat 'total' values in the stack,
** from 'L->top - total' up to 'L->top - 1'.
*/
void luaV_concat (lua_State *L, int total) {
  lua_assert(total >= 2);
  do {
    StkId top = L->top;
    int n = 2;  /* number of elements handled in this pass (at least 2) */
    if (!(ttisstring(top-2) || cvt2str(top-2)) || !tostring(L, top-1))
      luaT_trybinTM(L, top-2, top-1, top-2, TM_CONCAT);
    else if (isemptystr(top - 1))  /* second operand is empty? */
      cast_void(tostring(L, top - 2));  /* result is first operand */
    else if (isemptystr(top - 2)) {  /* first operand is an empty string? */
      setobjs2s(L, top - 2, top - 1);  /* result is second op. */
    }
    else {
      /* at least two non-empty string values; get as many as possible */
      size_t tl = vslen(top - 1);
      TString *ts;
      /* collect total length and number of strings */
      for (n = 1; n < total && tostring(L, top - n - 1); n++) {
        size_t l = vslen(top - n - 1);
        if (l >= (MAX_SIZE/sizeof(char)) - tl)
          luaG_runerror(L, "string length overflow");
        tl += l;
      }
      if (tl <= LUAI_MAXSHORTLEN) {  /* is result a short string? */
        char buff[LUAI_MAXSHORTLEN];
        copy2buff(top, n, buff);  /* copy strings to buffer */
        ts = luaS_newlstr(L, buff, tl);
      }
      else {  /* long string; copy strings directly to final result */
        ts = luaS_createlngstrobj(L, tl);
        copy2buff(top, n, getstr(ts));
      }
      setsvalue2s(L, top - n, ts);  /* create result */
    }
    total -= n-1;  /* got 'n' strings to create 1 new */
    L->top -= n-1;  /* popped 'n' strings and pushed one */
  } while (total > 1);  /* repeat until only 1 result left */
}


/*
** Main operation 'ra' = #rb'.
*/
void luaV_objlen (lua_State *L, StkId ra, const TValue *rb) {
  const TValue *tm;
  switch (ttype(rb)) {
    case LUA_TTABLE: {
      Table *h = hvalue(rb);
      tm = fasttm(L, h->metatable, TM_LEN);
      if (tm) break;  /* metamethod? break switch to call it */
      setivalue(ra, luaH_getn(h));  /* else primitive len */
      return;
    }
    case LUA_TSHRSTR: {
      setivalue(ra, tsvalue(rb)->shrlen);
      return;
    }
    case LUA_TLNGSTR: {
      setivalue(ra, tsvalue(rb)->u.lnglen);
      return;
    }
    default: {  /* try metamethod */
      tm = luaT_gettmbyobj(L, rb, TM_LEN);
      if (ttisnil(tm))  /* no metamethod? */
        luaG_typeerror(L, rb, "get length of");
      break;
    }
  }
  luaT_callTM(L, tm, rb, rb, ra, 1);
}


/* C truncates towards zero. Lua rounds down and gives the remainder
** the divisor's sign. Never evaluate MIN / -1 or MIN % -1 in C. */
static inline lua_Integer luaV_floorop (lua_State *L, lua_Integer m, lua_Integer n, int modulo) {
  switch (luaV_divisorkind(n)) {
    case LUA_DIV_ZERO:
      luaG_runerror(L, modulo ? "attempt to perform 'n%%0'" : "attempt to divide by zero");
      return 0;
    case LUA_DIV_NEGONE:
      return modulo ? 0 : intop(-, 0, m);
    default: {
      lua_Integer r = m % n;
      int adjust = r != 0 && (r ^ n) < 0;
      if (modulo) return adjust ? r + n : r;
      return m / n - adjust;
    }
  }
}

lua_Integer luaV_div (lua_State *L, lua_Integer m, lua_Integer n) {
  return luaV_floorop(L, m, n, 0);
}

lua_Integer luaV_mod (lua_State *L, lua_Integer m, lua_Integer n) {
  return luaV_floorop(L, m, n, 1);
}


/* number of bits in an integer */
#define NBITS	cast_int(sizeof(lua_Integer) * CHAR_BIT)

/*
** Shift left operation. (Shift right just negates 'y'.)
*/
lua_Integer luaV_shiftl (lua_Integer x, lua_Integer y) {
  if (y < 0) {  /* shift right? */
    if (y <= -NBITS) return 0;
    else return intop(>>, x, -y);
  }
  else {  /* shift left */
    if (y >= NBITS) return 0;
    else return intop(<<, x, y);
  }
}


/*
** check whether cached closure in prototype 'p' may be reused, that is,
** whether there is a cached closure with the same upvalues needed by
** new closure to be created.
*/
static LClosure *getcached (Proto *p, UpVal **encup, StkId base) {
  LClosure *c = p->cache;
  if (c != NULL) {  /* is there a cached closure? */
    int nup = p->sizeupvalues;
    Upvaldesc *uv = p->upvalues;
    int i;
    for (i = 0; i < nup; i++) {  /* check whether it has right upvalues */
      TValue *v = uv[i].instack ? base + uv[i].idx : encup[uv[i].idx]->v;
      if (c->upvals[i]->v != v)
        return NULL;  /* wrong upvalue; cannot reuse closure */
    }
  }
  return c;  /* return cached closure (or NULL if no cached closure) */
}


/*
** create a new Lua closure, push it in the stack, and initialize
** its upvalues. Note that the closure is not cached if prototype is
** already black (which means that 'cache' was already cleared by the
** GC).
*/
static void pushclosure (lua_State *L, Proto *p, UpVal **encup, StkId base,
                         StkId ra) {
  int nup = p->sizeupvalues;
  Upvaldesc *uv = p->upvalues;
  int i;
  LClosure *ncl = luaF_newLclosure(L, nup);
  ncl->p = p;
  setclLvalue(L, ra, ncl);  /* anchor new closure in stack */
  for (i = 0; i < nup; i++) {  /* fill in its upvalues */
    if (uv[i].instack)  /* upvalue refers to local variable? */
      ncl->upvals[i] = luaF_findupval(L, base + uv[i].idx);
    else  /* get upvalue from enclosing function */
      ncl->upvals[i] = encup[uv[i].idx];
    ncl->upvals[i]->refcount++;
    /* new closure is white, so we do not need a barrier here */
  }
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
  if (p->zlua_jit_state & 0x40u)  /* frozen proto on fixedgc must never cache closures */
    return;
#endif
  if (!isblack(p))  /* cache will not break GC invariant? */
    p->cache = ncl;  /* save it on cache for reuse */
}


/*
** finish execution of an opcode interrupted by an yield
*/
void luaV_finishOp (lua_State *L) {
  CallInfo *ci = L->ci;
  StkId base = ci->u.l.base;
  Instruction inst = *(ci->u.l.savedpc - 1);  /* interrupted instruction */
  OpCode op = GET_OPCODE(inst);
  switch (op) {  /* finish its execution */
    case OP_ADD: case OP_SUB: case OP_MUL: case OP_DIV: case OP_IDIV:
    case OP_BAND: case OP_BOR: case OP_BXOR: case OP_SHL: case OP_SHR:
    case OP_MOD: case OP_POW:
    case OP_UNM: case OP_BNOT: case OP_LEN:
    case OP_GETTABUP: case OP_GETTABLE: case OP_SELF: {
      setobjs2s(L, base + GETARG_A(inst), --L->top);
      L->top = ci->top;  /* restore top in case OP_GETTABLE anchored rb */
      break;
    }
    case OP_LE: case OP_LT: case OP_EQ: {
      int res = !l_isfalse(L->top - 1);
      L->top--;
      if (ci->callstatus & CIST_LEQ) {  /* "<=" using "<" instead? */
        lua_assert(op == OP_LE);
        ci->callstatus ^= CIST_LEQ;  /* clear mark */
        res = !res;  /* negate result */
      }
      lua_assert(GET_OPCODE(*ci->u.l.savedpc) == OP_JMP);
      if (res != GETARG_A(inst))  /* condition failed? */
        ci->u.l.savedpc++;  /* skip jump instruction */
      break;
    }
    case OP_CONCAT: {
      StkId top = L->top - 1;  /* top when 'luaT_trybinTM' was called */
      int b = GETARG_B(inst);      /* first element to concatenate */
      int total = cast_int(top - 1 - (base + b));  /* yet to concatenate */
      setobj2s(L, top - 2, top);  /* put TM result in proper position */
      if (total > 1) {  /* are there elements to concat? */
        L->top = top - 1;  /* top is one after last element (at top-2) */
        luaV_concat(L, total);  /* concat them (may yield again) */
      }
      /* move final result to final position */
      setobj2s(L, ci->u.l.base + GETARG_A(inst), L->top - 1);
      L->top = ci->top;  /* restore top */
      break;
    }
    case OP_TFORCALL: {
      lua_assert(GET_OPCODE(*ci->u.l.savedpc) == OP_TFORLOOP);
      L->top = ci->top;  /* correct top */
      break;
    }
    case OP_CALL: {
      if (GETARG_C(inst) - 1 >= 0)  /* nresults >= 0? */
        L->top = ci->top;  /* adjust results */
      break;
    }
    case OP_TAILCALL: case OP_SETTABUP: case OP_SETTABLE:
      break;
    default: lua_assert(0);
  }
}




/*
** {==================================================================
** Function 'luaV_execute': main interpreter loop
** ===================================================================
*/


/*
** some macros for common tasks in 'luaV_execute'
*/


#define RA(i)	(base+GETARG_A(i))
#define RB(i)	check_exp(getBMode(GET_OPCODE(i)) == OpArgR, base+GETARG_B(i))
#define RC(i)	check_exp(getCMode(GET_OPCODE(i)) == OpArgR, base+GETARG_C(i))
#define RKB(i)	check_exp(getBMode(GET_OPCODE(i)) == OpArgK, \
	ISK(GETARG_B(i)) ? k+INDEXK(GETARG_B(i)) : base+GETARG_B(i))
#define RKC(i)	check_exp(getCMode(GET_OPCODE(i)) == OpArgK, \
	ISK(GETARG_C(i)) ? k+INDEXK(GETARG_C(i)) : base+GETARG_C(i))


/* execute a jump instruction */
#define dojump(ci,i,e) \
  { int a = GETARG_A(i); \
    if (a != 0) luaF_close(L, ci->u.l.base + a - 1); \
    ci->u.l.savedpc += GETARG_sBx(i) + e; }

/* for test instructions, execute the jump instruction that follows it */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
#define zlua_check_loop_ic(L, ci, cl, icTable, base) \
  do { \
    if (ZLUA_VM_UNLIKELY((icTable) == NULL && (cl)->p->sizecode > 0)) { \
      if ((cl)->p->zlua_ic_loops < ZLUA_IC_LOOP_THRESHOLD) \
        (cl)->p->zlua_ic_loops++; \
      if ((cl)->p->zlua_ic_loops >= ZLUA_IC_LOOP_THRESHOLD) { \
        (icTable) = zlua_alloc_proto_ic((L), (cl)->p); \
        (base) = (ci)->u.l.base; \
      } \
    } \
  } while (0)
#define donextjump(ci) \
  do { i = *(ci)->u.l.savedpc; dojump(ci, i, 1); \
       if (ZLUA_VM_UNLIKELY(GETARG_sBx(i) < 0)) \
         zlua_check_loop_ic(L, ci, cl, icTable, base); \
  } while (0)
#else
#define donextjump(ci)	{ i = *ci->u.l.savedpc; dojump(ci, i, 1); }
#endif


#define Protect(x)	{ {x;}; base = ci->u.l.base; }

#define checkGC(L,c)  \
	{ luaC_condGC(L, L->top = (c),  /* limit of live values */ \
                         Protect(L->top = ci->top));  /* restore top */ \
           luai_threadyield(L); }


/* fetch an instruction and prepare its execution */
#define vmfetch()	{ \
  i = *(ci->u.l.savedpc++); \
  if (L->hookmask & (LUA_MASKLINE | LUA_MASKCOUNT)) \
    Protect(luaG_traceexec(L)); \
  ra = RA(i); /* WARNING: any stack reallocation invalidates 'ra' */ \
  lua_assert(base == ci->u.l.base); \
  lua_assert(base <= L->top && L->top < L->stack + L->stacksize); \
}

#if defined(ZLUA_VM) && (defined(__GNUC__) || defined(__clang__)) && !defined(ZLUA_NO_COMPUTED_GOTO)
#define ZLUA_USE_COMPUTED_GOTO 1
#define vmdispatch(o)	goto *zlua_dispatch_table[(o)];
#define vmcase(l)	L_##l:
#define vmbreak		vmfetch(); goto *zlua_dispatch_table[GET_OPCODE(i)];
#else
#define ZLUA_USE_COMPUTED_GOTO 0
#define vmdispatch(o)	switch(o)
#define vmcase(l)	case l:
#define vmbreak		break
#endif


/*
** copy of 'luaV_gettable', but protecting the call to potential
** metamethod (which can reallocate the stack)
*/
#define gettableProtected(L,t,k,v)  { const TValue *slot; \
  if (luaV_fastget(L,t,k,slot,luaH_get)) { setobj2s(L, v, slot); } \
  else Protect(luaV_finishget(L,t,k,v,slot)); }


/* same for 'luaV_settable' */
#define settableProtected(L,t,k,v) { const TValue *slot; \
  if (!luaV_fastset(L,t,k,slot,luaH_get,v)) \
    Protect(luaV_finishset(L,t,k,v,slot)); }



#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
static ZLUA_VM_NOINLINE ZLuaICSlot *zlua_alloc_proto_ic (lua_State *L, Proto *p) {
  if (p->zlua_ic != NULL || p->sizecode <= 0)
    return p->zlua_ic;
  ZLuaICSlot *ic = luaM_newvector(L, p->sizecode, ZLuaICSlot);
  memset(ic, 0, sizeof(ZLuaICSlot) * (size_t)p->sizecode);
  p->zlua_ic = ic;
  return ic;
}
#endif

void luaV_execute (lua_State *L) {
  CallInfo *ci = L->ci;
  LClosure *cl;
  TValue *k;
  StkId base;
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
  ZLuaICSlot *icTable;
  const Instruction *codeStart;
#endif
#if ZLUA_USE_COMPUTED_GOTO
  static const void *const zlua_dispatch_table[NUM_OPCODES] = {
    &&L_OP_MOVE, &&L_OP_LOADK, &&L_OP_LOADKX, &&L_OP_LOADBOOL,
    &&L_OP_LOADNIL, &&L_OP_GETUPVAL, &&L_OP_GETTABUP, &&L_OP_GETTABLE,
    &&L_OP_SETTABUP, &&L_OP_SETUPVAL, &&L_OP_SETTABLE, &&L_OP_NEWTABLE,
    &&L_OP_SELF, &&L_OP_ADD, &&L_OP_SUB, &&L_OP_MUL,
    &&L_OP_MOD, &&L_OP_POW, &&L_OP_DIV, &&L_OP_IDIV,
    &&L_OP_BAND, &&L_OP_BOR, &&L_OP_BXOR, &&L_OP_SHL,
    &&L_OP_SHR, &&L_OP_UNM, &&L_OP_BNOT, &&L_OP_NOT,
    &&L_OP_LEN, &&L_OP_CONCAT, &&L_OP_JMP, &&L_OP_EQ,
    &&L_OP_LT, &&L_OP_LE, &&L_OP_TEST, &&L_OP_TESTSET,
    &&L_OP_CALL, &&L_OP_TAILCALL, &&L_OP_RETURN, &&L_OP_FORLOOP,
    &&L_OP_FORPREP, &&L_OP_TFORCALL, &&L_OP_TFORLOOP, &&L_OP_SETLIST,
    &&L_OP_CLOSURE, &&L_OP_VARARG, &&L_OP_EXTRAARG
  };
#endif
  ci->callstatus |= CIST_FRESH;  /* fresh invocation of 'luaV_execute" */
 newframe:  /* genuine entry point for a Lua function call (fresh/OP_CALL/OP_TAILCALL) */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
  {
    Proto *ep = clLvalue(ci->func)->p;
    if (ZLUA_VM_UNLIKELY(ep->zlua_ic == NULL && ep->sizecode > 0 && ci->u.l.savedpc == ep->code)) {
      if (ep->zlua_ic_calls < ZLUA_IC_HOT_THRESHOLD)
        ep->zlua_ic_calls++;
      if (ep->zlua_ic_calls >= ZLUA_IC_HOT_THRESHOLD)
        zlua_alloc_proto_ic(L, ep);
    }
  }
 returnframe:  /* reentry point when caller frame resumes from OP_RETURN */
#endif
  lua_assert(ci == L->ci);
  cl = clLvalue(ci->func);  /* local reference to function's closure */
  k = cl->p->k;  /* local reference to function's constant table */
  base = ci->u.l.base;  /* local copy of function's base */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
  codeStart = cl->p->code;
  icTable = cl->p->zlua_ic;
#endif
  /* main loop of interpreter */
  for (;;) {
    Instruction i;
    StkId ra;
    vmfetch();
  xz_dispatch:
#if ZLUA_USE_COMPUTED_GOTO
    vmdispatch (GET_OPCODE(i))
#else
    vmdispatch (GET_OPCODE(i)) {
#endif
      vmcase(OP_MOVE) {
        setobjs2s(L, ra, RB(i));
        vmbreak;
      }
      vmcase(OP_LOADK) {
        TValue *rb = k + GETARG_Bx(i);
        setobj2s(L, ra, rb);
        vmbreak;
      }
      vmcase(OP_LOADKX) {
        TValue *rb;
        lua_assert(GET_OPCODE(*ci->u.l.savedpc) == OP_EXTRAARG);
        rb = k + GETARG_Ax(*ci->u.l.savedpc++);
        setobj2s(L, ra, rb);
        vmbreak;
      }
      vmcase(OP_LOADBOOL) {
        setbvalue(ra, GETARG_B(i));
        if (GETARG_C(i)) ci->u.l.savedpc++;  /* skip next instruction (if C) */
        vmbreak;
      }
      vmcase(OP_LOADNIL) {
        int b = GETARG_B(i);
        do {
          setnilvalue(ra++);
        } while (b--);
        vmbreak;
      }
      vmcase(OP_GETUPVAL) {
        int b = GETARG_B(i);
        setobj2s(L, ra, cl->upvals[b]->v);
        vmbreak;
      }
      vmcase(OP_GETTABUP) {
        TValue *upval = cl->upvals[GETARG_B(i)]->v;
        TValue *rc = RKC(i);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        if (ZLUA_VM_UNLIKELY(icTable == NULL)) {
          gettableProtected(L, upval, rc, ra);
          vmbreak;
        }
        ZLuaICSlot *ic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);
        const uint32_t curEpoch = G(L)->zlua_ic_epoch;
        if (ZLUA_VM_LIKELY(ic->epoch == curEpoch && zlua_ic_try_get(L, ic, upval, rc, ra))) {
          goto xz_read;
        }
        if (ic->kind == XZ_IC_ACCESSOR && ic->epoch == G(L)->zlua_ic_epoch &&
            xzlua_accessor(L,ic,upval,ra,NULL)) {
          base = ci->u.l.base;
          vmbreak;
        }
        {
          const TValue *slot;
          if (luaV_fastget(L, upval, rc, slot, luaH_get)) {
            setobj2s(L, ra, slot);
            if ((ic->kind == ZLUA_IC_EMPTY || ic->epoch != curEpoch) &&
                ISK(GETARG_C(i)) && ttisshrstring(rc) && ttistable(upval) && hvalue(upval)->zlua_mt_kind == 0) {
              Table *h = hvalue(upval);
              memset(ic, 0, sizeof(*ic));
              ic->kind = ZLUA_IC_LUA_TABLE_SLOT;
              ic->ptrA = h;
              ic->ptrB = slot;
              ic->u32A = h->zlua_shape_ver;
              ic->epoch = curEpoch;
              h->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
            }
          }
          else {
            Protect(luaV_finishget(L, upval, rc, ra, slot));
            if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch) {
              const TValue *origUp = cl->upvals[GETARG_B(i)]->v;
              if (ttisfulluserdata(origUp) ||
#if ZLUA_VM_INLINE_VEC
                  ttis_zvec(origUp) ||
#endif
                  (ttistable(origUp) && hvalue(origUp)->metatable != NULL && zlua_ic_dispatchable(hvalue(origUp)->metatable))) {
                zlua_ic_populate_access(L, ic, ZLUA_READ, origUp, RKC(i), ISK(GETARG_C(i)));
              }
            }
          }
        }
#else
        gettableProtected(L, upval, rc, ra);
#endif
        vmbreak;
      }
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
      /* A hit can lead straight to another table read. Each key still goes
         through vmfetch and its own receiver, epoch and shape guards. */
      xz_read:
        vmfetch();
        if (GET_OPCODE(i) == OP_ADD) goto xz_add;
        if (GET_OPCODE(i) != OP_GETTABLE) goto xz_dispatch;
#endif
      vmcase(OP_GETTABLE) {
        StkId rb = RB(i);
        TValue *rc = RKC(i);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        if (ZLUA_VM_LIKELY(ttistable(rb) && !ISK(GETARG_C(i)))) {
          Table *h = hvalue(rb);
          if (ZLUA_VM_LIKELY(ttisinteger(rc))) {
            lua_Integer idx = ivalue(rc);
            if (ZLUA_VM_LIKELY((lua_Unsigned)idx - 1u < (lua_Unsigned)h->sizearray)) {
              const TValue *slot = &h->array[idx - 1];
              if (ZLUA_VM_LIKELY(!ttisnil(slot))) {
                setobj2s(L, ra, slot);
                vmbreak;
              }
              if (ZLUA_VM_LIKELY(h->metatable == NULL)) {
                setnilvalue(ra);
                vmbreak;
              }
            }
          }
          gettableProtected(L, rb, rc, ra);
          vmbreak;
        }
        if (ZLUA_VM_UNLIKELY(icTable == NULL)) {
          gettableProtected(L, rb, rc, ra);
          vmbreak;
        }
        {
          ZLuaICSlot *ic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);
          const uint32_t curEpoch = G(L)->zlua_ic_epoch;
          if (ZLUA_VM_LIKELY(ic->epoch == curEpoch && zlua_ic_try_get(L, ic, rb, rc, ra))) {
            goto xz_read;
          }
          if (ic->kind == XZ_IC_ACCESSOR && ic->epoch == G(L)->zlua_ic_epoch &&
              xzlua_accessor(L,ic,rb,ra,NULL)) {
            base = ci->u.l.base;
            vmbreak;
          }
          const TValue *slot;
          if (luaV_fastget(L, rb, rc, slot, luaH_get)) {
            Table *h = ttistable(rb) ? hvalue(rb) : NULL;
            setobj2s(L, ra, slot);
            if ((ic->kind == ZLUA_IC_EMPTY || ic->epoch != curEpoch ||
                 (ic->kind == ZLUA_IC_LUA_TABLE_SLOT && ic->ptrA == h && ic->u32A != h->zlua_shape_ver)) &&
                ISK(GETARG_C(i)) && ttisshrstring(rc) && h != NULL && h->zlua_mt_kind == 0) {
              memset(ic, 0, sizeof(*ic));
              ic->kind = ZLUA_IC_LUA_TABLE_SLOT;
              ic->ptrA = h;
              ic->ptrB = slot;
              ic->u32A = h->zlua_shape_ver;
              ic->epoch = curEpoch;
              h->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
            }
          }
          else {
            const int icCandidate =
                ttisfulluserdata(rb) ||
#if ZLUA_VM_INLINE_VEC
                ttis_zvec(rb) ||
#endif
                (ttistable(rb) && hvalue(rb)->metatable != NULL && zlua_ic_dispatchable(hvalue(rb)->metatable));
            const int needAnchor = icCandidate && (GETARG_A(i) == GETARG_B(i)) && (ic->kind == ZLUA_IC_EMPTY || ic->epoch != curEpoch);
            ptrdiff_t anchorOff = 0;
            if (needAnchor) {
              Protect(luaD_checkstack(L, 1));
              ra = RA(i); rb = RB(i); rc = RKC(i);
              anchorOff = savestack(L, L->top);
              setobjs2s(L, L->top, rb);
              L->top++;
            }
            Protect(luaV_finishget(L, rb, rc, ra, slot));
            if (icCandidate && (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch)) {
              const TValue *origTbl = needAnchor ? restorestack(L, anchorOff) : RB(i);
              zlua_ic_populate_access(L, ic, ZLUA_READ, origTbl, RKC(i), ISK(GETARG_C(i)));
            }
            if (needAnchor) {
              L->top = ci->top;
            }
          }
        }
#else
        gettableProtected(L, rb, rc, ra);
#endif
        vmbreak;
      }
      vmcase(OP_SETTABUP) {
        TValue *upval = cl->upvals[GETARG_A(i)]->v;
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        if (ZLUA_VM_LIKELY(ttistable(upval))) {
          settableProtected(L, upval, rb, rc);
          vmbreak;
        }
        if (ZLUA_VM_UNLIKELY(icTable == NULL)) {
          settableProtected(L, upval, rb, rc);
          vmbreak;
        }
        {
          ZLuaICSlot *ic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);
          if (ZLUA_VM_LIKELY(ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, upval, rb, rc))) {
            vmbreak;
          }
          if (ic->kind == XZ_IC_ACCESSOR && ic->epoch == G(L)->zlua_ic_epoch &&
              xzlua_accessor(L,ic,upval,NULL,rc)) {
            base = ci->u.l.base;
            vmbreak;
          }
          settableProtected(L, upval, rb, rc);
          if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch) {
            zlua_ic_populate_access(L, ic, ZLUA_WRITE, cl->upvals[GETARG_A(i)]->v, RKB(i), ISK(GETARG_B(i)));
          }
        }
#else
        settableProtected(L, upval, rb, rc);
#endif
        vmbreak;
      }
      vmcase(OP_SETUPVAL) {
        UpVal *uv = cl->upvals[GETARG_B(i)];
        setobj(L, uv->v, ra);
        luaC_upvalbarrier(L, uv);
        vmbreak;
      }
      vmcase(OP_SETTABLE) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        if (ZLUA_VM_LIKELY(ttistable(ra))) {
          Table *h = hvalue(ra);
          if (ZLUA_VM_LIKELY(ttisinteger(rb) && !zlua_table_watches_mutation(h))) {
            lua_Integer idx = ivalue(rb);
            if (ZLUA_VM_LIKELY((lua_Unsigned)idx - 1u < (lua_Unsigned)h->sizearray)) {
              TValue *slot = &h->array[idx - 1];
              if (ZLUA_VM_LIKELY(!ttisnil(slot) || h->metatable == NULL)) {
                setobj2t(L, slot, rc);
                luaC_barrierback(L, h, rc);
                vmbreak;
              }
            }
          }
          settableProtected(L, ra, rb, rc);
          vmbreak;
        }
        if (ZLUA_VM_UNLIKELY(icTable == NULL)) {
          settableProtected(L, ra, rb, rc);
          vmbreak;
        }
        {
          ZLuaICSlot *ic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);
          if (ZLUA_VM_LIKELY(ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, ra, rb, rc))) {
            vmbreak;
          }
          if (ic->kind == XZ_IC_ACCESSOR && ic->epoch == G(L)->zlua_ic_epoch &&
              xzlua_accessor(L,ic,ra,NULL,rc)) {
            base = ci->u.l.base;
            vmbreak;
          }
          settableProtected(L, ra, rb, rc);
          if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch) {
            zlua_ic_populate_access(L, ic, ZLUA_WRITE, RA(i), RKB(i), ISK(GETARG_B(i)));
          }
        }
#else
        settableProtected(L, ra, rb, rc);
#endif
        vmbreak;
      }
      vmcase(OP_NEWTABLE) {
        int b = GETARG_B(i);
        int c = GETARG_C(i);
        Table *t = luaH_new(L);
        sethvalue(L, ra, t);
        if (b != 0 || c != 0)
          luaH_resize(L, t, luaO_fb2int(b), luaO_fb2int(c));
        checkGC(L, ra + 1);
        vmbreak;
      }
      vmcase(OP_SELF) {
        const TValue *aux;
        StkId rb = RB(i);
        TValue *rc = RKC(i);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        if (ZLUA_VM_LIKELY(ttistable(rb) || icTable == NULL)) {
          TString *key = tsvalue(rc);  /* key must be a string */
          setobjs2s(L, ra + 1, rb);
          if (luaV_fastget(L, rb, key, aux, luaH_getstr)) {
            setobj2s(L, ra, aux);
          }
          else Protect(luaV_finishget(L, rb, rc, ra, aux));
          vmbreak;
        }
        {
          ZLuaICSlot *ic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);
          const uint32_t curEpoch = G(L)->zlua_ic_epoch;
          if (ZLUA_VM_LIKELY(ic->epoch == curEpoch && ic->kind == ZLUA_IC_OBJ_METHOD &&
                             ttisfulluserdata(rb) && uvalue(rb)->metatable == (const Table *)ic->ptrA &&
                             zlua_ic_dispatchable(uvalue(rb)->metatable) &&
                             zlua_mt_index_tbl(G(L), uvalue(rb)->metatable) != NULL &&
                             zlua_mt_index_tbl(G(L), uvalue(rb)->metatable)->zlua_shape_ver == ic->u32A &&
                             !ttisnil((const TValue *)ic->ptrB))) {
            setobjs2s(L, ra + 1, rb);
            setobj2s(L, ra, (const TValue *)ic->ptrB);
            vmbreak;
          }
          TString *key = tsvalue(rc);  /* key must be a string */
          setobjs2s(L, ra + 1, rb);
          if (luaV_fastget(L, rb, key, aux, luaH_getstr)) {
            setobj2s(L, ra, aux);
          }
          else {
            Protect(luaV_finishget(L, rb, rc, ra, aux));
            if (g_zlua_rt_layout.initialized && (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch)) {
              /* The saved receiver survives A == B and stack growth in finishget. */
              zlua_ic_populate_access(L, ic, ZLUA_METHOD, RA(i) + 1, RKC(i), ISK(GETARG_C(i)));
            }
          }
        }
#else
        TString *key = tsvalue(rc);  /* key must be a string */
        setobjs2s(L, ra + 1, rb);
        if (luaV_fastget(L, rb, key, aux, luaH_getstr)) {
          setobj2s(L, ra, aux);
        }
        else Protect(luaV_finishget(L, rb, rc, ra, aux));
#endif
        vmbreak;
      }
      vmcase(OP_ADD)
      xz_add: {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Number nb; lua_Number nc;
        if (ttisinteger(rb) && ttisinteger(rc)) {
          lua_Integer ib = ivalue(rb); lua_Integer ic = ivalue(rc);
          setivalue(ra, intop(+, ib, ic));
        }
        else if (tonumber(rb, &nb) && tonumber(rc, &nc)) {
          setfltvalue(ra, luai_numadd(L, nb, nc));
        }
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
        else if (rb->tt_ == rc->tt_ && ttis_zvec(rb)) {
          uint16_t vid = zvec_id(rb);
          if (ZLUA_VM_LIKELY((G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_ADD) != 0)) {
            float rx = rb->value_.v2.x + rc->value_.v2.x;
            float ry = rb->value_.v2.y + rc->value_.v2.y;
            float rz = rb->z_ + rc->z_;
            setzvec3value(ra, rb->tt_, rx, ry, rz);
            vmbreak;
          }
          Protect(luaT_trybinTM(L, rb, rc, ra, TM_ADD));
        }
#endif
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_ADD)); }
        XZ_FINISH_SUM();
      }
      vmcase(OP_SUB)
      xz_sub: {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Number nb; lua_Number nc;
        if (ttisinteger(rb) && ttisinteger(rc)) {
          lua_Integer ib = ivalue(rb); lua_Integer ic = ivalue(rc);
          setivalue(ra, intop(-, ib, ic));
        }
        else if (tonumber(rb, &nb) && tonumber(rc, &nc)) {
          setfltvalue(ra, luai_numsub(L, nb, nc));
        }
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
        else if (rb->tt_ == rc->tt_ && ttis_zvec(rb)) {
          uint16_t vid = zvec_id(rb);
          if (ZLUA_VM_LIKELY((G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_SUB) != 0)) {
            float rx = rb->value_.v2.x - rc->value_.v2.x;
            float ry = rb->value_.v2.y - rc->value_.v2.y;
            float rz = rb->z_ - rc->z_;
            setzvec3value(ra, rb->tt_, rx, ry, rz);
            vmbreak;
          }
          Protect(luaT_trybinTM(L, rb, rc, ra, TM_SUB));
        }
#endif
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_SUB)); }
        XZ_FINISH_SUM();
      }
      vmcase(OP_MUL) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Number nb; lua_Number nc;
        if (ttisinteger(rb) && ttisinteger(rc)) {
          lua_Integer ib = ivalue(rb); lua_Integer ic = ivalue(rc);
          setivalue(ra, intop(*, ib, ic));
        }
        else if (tonumber(rb, &nb) && tonumber(rc, &nc)) {
          setfltvalue(ra, luai_nummul(L, nb, nc));
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_MUL)); }
        XZ_FINISH_TERM();
      }
      vmcase(OP_DIV) {  /* float division (always with floats) */
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Number nb; lua_Number nc;
        if (tonumber(rb, &nb) && tonumber(rc, &nc)) {
          setfltvalue(ra, luai_numdiv(L, nb, nc));
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_DIV)); }
        XZ_FINISH_TERM();
      }
      vmcase(OP_BAND) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Integer ib; lua_Integer ic;
        if (tointeger(rb, &ib) && tointeger(rc, &ic)) {
          setivalue(ra, intop(&, ib, ic));
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_BAND)); }
        vmbreak;
      }
      vmcase(OP_BOR) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Integer ib; lua_Integer ic;
        if (tointeger(rb, &ib) && tointeger(rc, &ic)) {
          setivalue(ra, intop(|, ib, ic));
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_BOR)); }
        vmbreak;
      }
      vmcase(OP_BXOR) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Integer ib; lua_Integer ic;
        if (tointeger(rb, &ib) && tointeger(rc, &ic)) {
          setivalue(ra, intop(^, ib, ic));
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_BXOR)); }
        vmbreak;
      }
      vmcase(OP_SHL) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Integer ib; lua_Integer ic;
        if (tointeger(rb, &ib) && tointeger(rc, &ic)) {
          setivalue(ra, luaV_shiftl(ib, ic));
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_SHL)); }
        vmbreak;
      }
      vmcase(OP_SHR) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Integer ib; lua_Integer ic;
        if (tointeger(rb, &ib) && tointeger(rc, &ic)) {
          setivalue(ra, luaV_shiftl(ib, -ic));
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_SHR)); }
        vmbreak;
      }
      vmcase(OP_MOD) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Number nb; lua_Number nc;
        if (ttisinteger(rb) && ttisinteger(rc)) {
          lua_Integer ib = ivalue(rb); lua_Integer ic = ivalue(rc);
          setivalue(ra, luaV_mod(L, ib, ic));
        }
        else if (tonumber(rb, &nb) && tonumber(rc, &nc)) {
          lua_Number m;
          luai_nummod(L, nb, nc, m);
          setfltvalue(ra, m);
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_MOD)); }
        XZ_FINISH_TERM();
      }
      vmcase(OP_IDIV) {  /* floor division */
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Number nb; lua_Number nc;
        if (ttisinteger(rb) && ttisinteger(rc)) {
          lua_Integer ib = ivalue(rb); lua_Integer ic = ivalue(rc);
          setivalue(ra, luaV_div(L, ib, ic));
        }
        else if (tonumber(rb, &nb) && tonumber(rc, &nc)) {
          setfltvalue(ra, luai_numidiv(L, nb, nc));
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_IDIV)); }
        XZ_FINISH_TERM();
      }
      vmcase(OP_POW) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        lua_Number nb; lua_Number nc;
        if (tonumber(rb, &nb) && tonumber(rc, &nc)) {
          setfltvalue(ra, luai_numpow(L, nb, nc));
        }
        else { Protect(luaT_trybinTM(L, rb, rc, ra, TM_POW)); }
        vmbreak;
      }
      vmcase(OP_UNM) {
        TValue *rb = RB(i);
        lua_Number nb;
        if (ttisinteger(rb)) {
          lua_Integer ib = ivalue(rb);
          setivalue(ra, intop(-, 0, ib));
        }
        else if (tonumber(rb, &nb)) {
          setfltvalue(ra, luai_numunm(L, nb));
        }
#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC
        else if (ttis_zvec(rb)) {
          uint16_t vid = zvec_id(rb);
          if (ZLUA_VM_LIKELY((G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_NEG) != 0)) {
            float rx = -rb->value_.v2.x;
            float ry = -rb->value_.v2.y;
            float rz = -rb->z_;
            setzvec3value(ra, rb->tt_, rx, ry, rz);
            vmbreak;
          }
          Protect(luaT_trybinTM(L, rb, rb, ra, TM_UNM));
        }
#endif
        else {
          Protect(luaT_trybinTM(L, rb, rb, ra, TM_UNM));
        }
        vmbreak;
      }
      vmcase(OP_BNOT) {
        TValue *rb = RB(i);
        lua_Integer ib;
        if (tointeger(rb, &ib)) {
          setivalue(ra, intop(^, ~l_castS2U(0), ib));
        }
        else {
          Protect(luaT_trybinTM(L, rb, rb, ra, TM_BNOT));
        }
        vmbreak;
      }
      vmcase(OP_NOT) {
        TValue *rb = RB(i);
        int res = l_isfalse(rb);  /* next assignment may change this value */
        setbvalue(ra, res);
        vmbreak;
      }
      vmcase(OP_LEN) {
        Protect(luaV_objlen(L, ra, RB(i)));
        vmbreak;
      }
      vmcase(OP_CONCAT) {
        int b = GETARG_B(i);
        int c = GETARG_C(i);
        StkId rb;
        L->top = base + c + 1;  /* mark the end of concat operands */
        Protect(luaV_concat(L, c - b + 1));
        ra = RA(i);  /* 'luaV_concat' may invoke TMs and move the stack */
        rb = base + b;
        setobjs2s(L, ra, rb);
        checkGC(L, (ra >= rb ? ra + 1 : rb));
        L->top = ci->top;  /* restore top */
        vmbreak;
      }
      vmcase(OP_JMP) {
        dojump(ci, i, 0);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        if (ZLUA_VM_UNLIKELY(GETARG_sBx(i) < 0))
          zlua_check_loop_ic(L, ci, cl, icTable, base);
#endif
        vmbreak;
      }
      vmcase(OP_EQ) {
        TValue *rb = RKB(i);
        TValue *rc = RKC(i);
        Protect(
          if (luaV_equalobj(L, rb, rc) != GETARG_A(i))
            ci->u.l.savedpc++;
          else
            donextjump(ci);
        )
        vmbreak;
      }
      vmcase(OP_LT) {
        Protect(
          if (luaV_lessthan(L, RKB(i), RKC(i)) != GETARG_A(i))
            ci->u.l.savedpc++;
          else
            donextjump(ci);
        )
        vmbreak;
      }
      vmcase(OP_LE) {
        Protect(
          if (luaV_lessequal(L, RKB(i), RKC(i)) != GETARG_A(i))
            ci->u.l.savedpc++;
          else
            donextjump(ci);
        )
        vmbreak;
      }
      vmcase(OP_TEST) {
        if (GETARG_C(i) ? l_isfalse(ra) : !l_isfalse(ra))
            ci->u.l.savedpc++;
          else
          donextjump(ci);
        vmbreak;
      }
      vmcase(OP_TESTSET) {
        TValue *rb = RB(i);
        if (GETARG_C(i) ? l_isfalse(rb) : !l_isfalse(rb))
          ci->u.l.savedpc++;
        else {
          setobjs2s(L, ra, rb);
          donextjump(ci);
        }
        vmbreak;
      }
      vmcase(OP_CALL)
      xz_call: {
        int b = GETARG_B(i);
        int nresults = GETARG_C(i) - 1;
        if (b != 0) L->top = ra+b;  /* else previous instruction set top */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        if (ZLUA_VM_UNLIKELY(ttisCclosure(ra)) && ZLUA_VM_LIKELY(icTable != NULL && L->hookmask == 0 && b != 0)) {
          ZLuaICSlot *ic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);
          const uint32_t curEpoch = G(L)->zlua_ic_epoch;
          CClosure *ccl = clCvalue(ra);
          if (ZLUA_VM_LIKELY(ic->epoch == curEpoch && ic->ptrA == ccl)) {
            if (ZLUA_VM_LIKELY(zlua_ic_try_call(L, ci, ic, ra, b, nresults))) {
              base = ci->u.l.base;
              vmbreak;
            }
          }
          else if ((ccl->xzInvoke || ccl->xzMethod) &&
                   (ic->kind == ZLUA_IC_EMPTY || ic->epoch != curEpoch)) {
            memset(ic, 0, sizeof(*ic));
            if (zlua_rt_populate_call_ic(L, ccl, b - 1, ra + 1, ic)) {
              if (ic->kind == ZLUA_IC_CALL_CTOR_F3 || (ic->flags & 4) != 0) {
                memset(ic, 0, sizeof(*ic));
              }
              else {
                ic->ptrA = ccl;
                ic->epoch = G(L)->zlua_ic_epoch;
                ccl->zlua_ic_cached = ZLUA_WATCH_ADDRESS;
                if (ic->ptrD != NULL)
                  ((Table *)ic->ptrD)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
                if (ic->kind == ZLUA_IC_CALL_INST_OBJ_R4 && ic->ptrE != NULL)
                  ((Table *)ic->ptrE)->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
              }
            }
            base = ci->u.l.base;
            ra = RA(i);
          }
        }
#if ZLUA_VM_INLINE_VEC
        else if (ZLUA_VM_UNLIKELY(ttistable(ra)) && ZLUA_VM_LIKELY(icTable != NULL && L->hookmask == 0 && b != 0)) {
          ZLuaICSlot *ic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);
          const uint32_t curEpoch = G(L)->zlua_ic_epoch;
          Table *h = hvalue(ra);
          if (ZLUA_VM_LIKELY(ic->epoch == curEpoch && ic->ptrA == h)) {
            if (ZLUA_VM_LIKELY(zlua_ic_construct(L, ic, ra, b, nresults))) vmbreak;
          }
          else if (g_zlua_rt_layout.initialized && h->metatable != NULL &&
                   (ic->kind == ZLUA_IC_EMPTY || ic->epoch != curEpoch)) {
            const TValue *tm = luaH_getshortstr(h->metatable, G(L)->tmname[TM_CALL]);
            if (tm != NULL && ttisCclosure(tm) && (clCvalue(tm)->f == zlua_fast_call_struct_ctor || (h->metatable->zlua_ic_cached & ZLUA_WATCH_XLUA))) {
              memset(ic, 0, sizeof(*ic));
              if (zlua_rt_populate_call_ic(L, clCvalue(tm), b, ra, ic)) {
                ic->ptrA = h;
                ic->flags |= 4; /* table __call only */
                ic->epoch = G(L)->zlua_ic_epoch;
                h->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
                h->metatable->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_BINDING;
              }
              base = ci->u.l.base;
              ra = RA(i);
            }
          }
        }
#endif
#endif
        {
          int pr = luaD_precall(L, ra, nresults);
          if (ZLUA_VM_UNLIKELY(pr < 0))
            return;  /* fast yield */
          if (pr) {  /* C function? */
            if (nresults >= 0)
              L->top = ci->top;  /* adjust results */
            Protect((void)0);  /* update 'base' */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
            icTable = cl->p->zlua_ic;
#endif
          }
          else {  /* Lua function */
            ci = L->ci;
            goto newframe;  /* restart luaV_execute over new Lua function */
          }
        }
        vmbreak;
      }
      vmcase(OP_TAILCALL) {
        int b = GETARG_B(i);
        if (b != 0) L->top = ra+b;  /* else previous instruction set top */
        lua_assert(GETARG_C(i) - 1 == LUA_MULTRET);
        {
          int pr = luaD_precall(L, ra, LUA_MULTRET);
          if (ZLUA_VM_UNLIKELY(pr < 0))
            return;  /* fast yield */
          if (pr) {  /* C function? */
            Protect((void)0);  /* update 'base' */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
            icTable = cl->p->zlua_ic;
#endif
          }
          else {
            /* tail call: put called frame (n) in place of caller one (o) */
            CallInfo *nci = L->ci;  /* called frame */
            CallInfo *oci = nci->previous;  /* caller frame */
            StkId nfunc = nci->func;  /* called function */
            StkId ofunc = oci->func;  /* caller function */
            /* last stack slot filled by 'precall' */
            StkId lim = nci->u.l.base + getproto(nfunc)->numparams;
            int aux;
            /* close all upvalues from previous call */
            if (cl->p->sizep > 0) luaF_close(L, oci->u.l.base);
            /* move new frame into old one */
            for (aux = 0; nfunc + aux < lim; aux++)
              setobjs2s(L, ofunc + aux, nfunc + aux);
            oci->u.l.base = ofunc + (nci->u.l.base - nfunc);  /* correct base */
            oci->top = L->top = ofunc + (L->top - nfunc);  /* correct top */
            oci->u.l.savedpc = nci->u.l.savedpc;
            oci->callstatus |= CIST_TAIL;  /* function was tail called */
            ci = L->ci = oci;  /* remove new frame */
            lua_assert(L->top == oci->u.l.base + getproto(ofunc)->maxstacksize);
            goto newframe;  /* restart luaV_execute over new Lua function */
          }
        }
        vmbreak;
      }
      vmcase(OP_RETURN)
      xz_return: {
        int b = GETARG_B(i);
        if (cl->p->sizep > 0) luaF_close(L, base);
        b = luaD_poscall(L, ci, ra, (b != 0 ? b - 1 : cast_int(L->top - ra)));
        if (ci->callstatus & CIST_FRESH)  /* local 'ci' still from callee */
          return;  /* external invocation: return */
        else {  /* invocation via reentry: continue execution */
          ci = L->ci;
          if (b) L->top = ci->top;
          lua_assert(isLua(ci));
          lua_assert(GET_OPCODE(*((ci)->u.l.savedpc - 1)) == OP_CALL);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
          goto returnframe;  /* resume caller frame without counting a new call */
#else
          goto newframe;  /* restart luaV_execute over new Lua function */
#endif
        }
      }
      vmcase(OP_FORLOOP)
      xz_loop: {
        if (ttisinteger(ra)) {  /* integer loop? */
          lua_Integer step = ivalue(ra + 2);
          lua_Integer idx = intop(+, ivalue(ra), step); /* increment index */
          lua_Integer limit = ivalue(ra + 1);
          if ((0 < step) ? (idx <= limit) : (limit <= idx)) {
            ci->u.l.savedpc += GETARG_sBx(i);  /* jump back */
            chgivalue(ra, idx);  /* update internal index... */
            setivalue(ra + 3, idx);  /* ...and external index */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
            zlua_check_loop_ic(L, ci, cl, icTable, base);
#endif
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT
            if (ZLUA_VM_LIKELY(icTable != NULL) && L->hookmask == 0) {
              Proto *fp = cl->p;
              const int forPc = (int)((ci->u.l.savedpc - GETARG_sBx(i)) - fp->code - 1);
              ZLuaICSlot *forIc = &icTable[forPc];
              if (ZLUA_VM_UNLIKELY(forIc->kind == ZLUA_IC_FORLOOP_COMPILED ||
                                   (forIc->kind == ZLUA_IC_FORLOOP_FAILED &&
                                    forIc->epoch != G(L)->zlua_ic_epoch) ||
                                   (forIc->kind == ZLUA_IC_EMPTY && !G(L)->zlua_in_jit_loop &&
                                    ++forIc->u32A >= ZLUA_JIT_HOT_THRESHOLD))) {
                if (zlua_jit_exec_or_compile_loop(L, ci, cl, forPc) != 0) {
                  base = ci->u.l.base;
                }
              }
            }
#endif
          }
        }
        else {  /* floating loop */
          lua_Number step = fltvalue(ra + 2);
          lua_Number idx = luai_numadd(L, fltvalue(ra), step); /* inc. index */
          lua_Number limit = fltvalue(ra + 1);
          if (luai_numlt(0, step) ? luai_numle(idx, limit)
                                  : luai_numle(limit, idx)) {
            ci->u.l.savedpc += GETARG_sBx(i);  /* jump back */
            chgfltvalue(ra, idx);  /* update internal index... */
            setfltvalue(ra + 3, idx);  /* ...and external index */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
            zlua_check_loop_ic(L, ci, cl, icTable, base);
#endif
          }
        }
        vmbreak;
      }
      vmcase(OP_FORPREP) {
        TValue *init = ra;
        TValue *plimit = ra + 1;
        TValue *pstep = ra + 2;
        lua_Integer ilimit;
        int stopnow;
        if (ttisinteger(init) && ttisinteger(pstep) &&
            forlimit(plimit, &ilimit, ivalue(pstep), &stopnow)) {
          /* all values are integer */
          lua_Integer initv = (stopnow ? 0 : ivalue(init));
          setivalue(plimit, ilimit);
          setivalue(init, intop(-, initv, ivalue(pstep)));
        }
        else {  /* try making all values floats */
          lua_Number ninit; lua_Number nlimit; lua_Number nstep;
          if (!tonumber(plimit, &nlimit))
            luaG_runerror(L, "'for' limit must be a number");
          setfltvalue(plimit, nlimit);
          if (!tonumber(pstep, &nstep))
            luaG_runerror(L, "'for' step must be a number");
          setfltvalue(pstep, nstep);
          if (!tonumber(init, &ninit))
            luaG_runerror(L, "'for' initial value must be a number");
          setfltvalue(init, luai_numsub(L, ninit, nstep));
        }
        ci->u.l.savedpc += GETARG_sBx(i);
        vmbreak;
      }
      vmcase(OP_TFORCALL) {
        StkId cb = ra + 3;  /* call base */
        setobjs2s(L, cb+2, ra+2);
        setobjs2s(L, cb+1, ra+1);
        setobjs2s(L, cb, ra);
        L->top = cb + 3;  /* func. + 2 args (state and index) */
        Protect(luaD_call(L, cb, GETARG_C(i)));
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        icTable = cl->p->zlua_ic;
#endif
        L->top = ci->top;
        i = *(ci->u.l.savedpc++);  /* go to next instruction */
        ra = RA(i);
        lua_assert(GET_OPCODE(i) == OP_TFORLOOP);
        goto l_tforloop;
      }
      vmcase(OP_TFORLOOP) {
        l_tforloop:
        if (!ttisnil(ra + 1)) {  /* continue loop? */
          setobjs2s(L, ra, ra + 1);  /* save control variable */
           ci->u.l.savedpc += GETARG_sBx(i);  /* jump back */
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
          zlua_check_loop_ic(L, ci, cl, icTable, base);
#endif
        }
        vmbreak;
      }
      vmcase(OP_SETLIST) {
        int n = GETARG_B(i);
        int c = GETARG_C(i);
        unsigned int last;
        Table *h;
        if (n == 0) n = cast_int(L->top - ra) - 1;
        if (c == 0) {
          lua_assert(GET_OPCODE(*ci->u.l.savedpc) == OP_EXTRAARG);
          c = GETARG_Ax(*ci->u.l.savedpc++);
        }
        h = hvalue(ra);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        zlua_check_not_frozen(L, h);
#endif
        last = ((c-1)*LFIELDS_PER_FLUSH) + n;
        if (last > h->sizearray)  /* needs more space? */
          luaH_resizearray(L, h, last);  /* preallocate it at once */
        for (; n > 0; n--) {
          TValue *val = ra+n;
          luaH_setint(L, h, last--, val);
          luaC_barrierback(L, h, val);
        }
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
        zlua_check_table_mutated(L, h);
#endif
        L->top = ci->top;  /* correct top (in case of previous open call) */
        vmbreak;
      }
      vmcase(OP_CLOSURE) {
        Proto *p = cl->p->p[GETARG_Bx(i)];
        LClosure *ncl = getcached(p, cl->upvals, base);  /* cached closure */
        if (ncl == NULL)  /* no match? */
          pushclosure(L, p, cl->upvals, base, ra);  /* create a new one */
        else
          setclLvalue(L, ra, ncl);  /* push cashed closure */
        checkGC(L, ra + 1);
        vmbreak;
      }
      vmcase(OP_VARARG) {
        int b = GETARG_B(i) - 1;  /* required results */
        int j;
        int n = cast_int(base - ci->func) - cl->p->numparams - 1;
        if (n < 0)  /* less arguments than parameters? */
          n = 0;  /* no vararg arguments */
        if (b < 0) {  /* B == 0? */
          b = n;  /* get all var. arguments */
          Protect(luaD_checkstack(L, n));
          ra = RA(i);  /* previous call may change the stack */
          L->top = ra + n;
        }
        for (j = 0; j < b && j < n; j++)
          setobjs2s(L, ra + j, base - n + j);
        for (; j < b; j++)  /* complete required results with nil */
          setnilvalue(ra + j);
        vmbreak;
      }
      vmcase(OP_EXTRAARG) {
        lua_assert(0);
        vmbreak;
      }
#if !ZLUA_USE_COMPUTED_GOTO
    }
#endif
  }
}

/* }================================================================== */


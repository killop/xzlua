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
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
    if (table->zlua_ic_cached & ZLUA_WATCH_FROZEN) return 0;
#endif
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
#ifdef XZ_STANDARD
    // Root the current token in this environment, including across a GC.
    static const char key = 0;
    setsvalue2s(L,L->top,ts);
    L->top++;
    lua_rawsetp(L,LUA_REGISTRYINDEX,&key);
    ctx->outTs = ts;
#else
    G(L)->xzKey = ctx->outTs = ts;
#endif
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

#include "records.h"

typedef struct ZLuaCallS {
  StkId func;
  int nresults;
} ZLuaCallS;

static void zlua_f_call (lua_State *L, void *ud) {
  ZLuaCallS *c = cast(ZLuaCallS *, ud);
  luaD_callnoyield(L, c->func, c->nresults);
}

struct XZRecordCall {
  const XZRecord *record;
  const XZVector *input;
};

// Allocate inside luaD_pcall. The argument can escape into Lua and must
// retain its own identity. A GC step can relocate both function and result.
static void callRecord(lua_State *L, void *ud) {
  const auto *call = static_cast<const XZRecordCall *>(ud);
  pushRecord(L,call->record,*call->input);
  luaD_callnoyield(L,L->top-2,1);
}

ZLUA_FAST_INLINE int zlua_finish_call (lua_State *L, StkId base, int expectedRetTag, ZLuaFastVal *outRet,
                                    XZRecordCall *packed = nullptr, XZVector *result = nullptr) {
  ptrdiff_t baseOff = savestack(L, base);
  ZLuaCallS c;
  int status;
  c.func = base + 1;
  c.nresults = (expectedRetTag != 0) ? 1 : 0;
  status = luaD_pcall(L, packed ? callRecord : zlua_f_call,
                      packed ? static_cast<void *>(packed) : &c, savestack(L, c.func), baseOff);
  base = restorestack(L, baseOff);
  if (status != LUA_OK)
    return status;
  if (packed) {
    if (!unpack(base+1,packed->record,result)) return -1;
    xzlua_frame_hit(L,TransformRecord);
    L->top = base;
    return LUA_OK;
  }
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

// Only prepare a protected Lua frame after direct dispatch has declined.
// On a JIT host keep stack growth and error recovery out of the entry stub.
#if defined(ZLUA_VM) && ZLUA_VM_NATIVE_JIT
static ZLUA_JIT_NOINLINE
#else
ZLUA_FAST_INLINE
#endif
int stack_call (lua_State *L, int errRef, int funcRef, int nargs,
                const ZLuaFastVal *args, int expectedRetTag, ZLuaFastVal *outRet,
                const XZVector *input, XZVector *result, const XZRecord *record) {
  Table *reg = hvalue(&G(L)->l_registry);
  StkId base = L->top;
  ptrdiff_t baseOff = savestack(L, base);
  int needed = nargs + 4;
  int i;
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
  if (record) {
    XZRecordCall call{record,input};
    L->top = base + 2;
    return zlua_finish_call(L,base,expectedRetTag,outRet,&call,result);
  }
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
#if ZLUA_VM_INLINE_VEC
  if (result && status == LUA_OK) *result = {outRet->u.v3.x,outRet->u.v3.y,outRet->u.v3.z};
#endif
  return status;
}

#if defined(ZLUA_VM) && ZLUA_VM_NATIVE_JIT
// Resolve on every call. A registry reference can be rebound, and hooks
// or VM shutdown can make a previously compiled entry ineligible.
struct XZDirect {
  void *entry;
  uint8_t signature;

  bool integer(int n, lua_Integer a, lua_Integer b, lua_Integer &value) const {
    if (signature == ZLUA_JIT_CSIG_I64_I64_RI64 && n == 2)
      value = ((ZLuaJitFnI64_I64_RI64)entry)(a, b);
    else if (signature == ZLUA_JIT_CSIG_I64_RI64 && n == 1)
      value = ((ZLuaJitFnI64_RI64)entry)(a);
    else return false;
    return true;
  }
};

ZLUA_FAST_INLINE XZDirect direct_target(lua_State *L, int ref) {
  if (!L->hookmask) {
    const TValue *fn = luaH_getint(hvalue(&G(L)->l_registry), ref);
    if (ttisLclosure(fn)) {
      Proto *p = clLvalue(fn)->p;
      void *entry = zlua_jit_direct_entry(L, p);
      if (entry) return {entry, p->zlua_jit_c_sig};
    }
  }
  return {nullptr, ZLUA_JIT_CSIG_NONE};
}
#endif

ZLUA_FAST_INLINE int pcall_prim (lua_State *L, int errRef, int funcRef,
                                  int nargs, const ZLuaFastVal *args,
                                  int expectedRetTag, ZLuaFastVal *outRet,
                                  const XZVector *input = nullptr, XZVector *result = nullptr,
                                  const XZRecord *record = nullptr) {
#if defined(ZLUA_VM) && ZLUA_VM_NATIVE_JIT
  if (!record && nargs >= 1 && nargs <= 2 && (args[0].tag == 1 || args[0].tag == 4)) {
    const XZDirect target = direct_target(L,funcRef);
    if (args[0].tag == 1 && (nargs == 1 || args[1].tag == 1) &&
        (expectedRetTag == 1 || expectedRetTag == 2 || expectedRetTag == 5)) {
      lua_Integer r;
      if (target.integer(nargs,args[0].u.i,nargs == 2 ? args[1].u.i : 0,r) &&
          (expectedRetTag == 2 ||
           (expectedRetTag == 1 && r >= INT32_MIN && r <= INT32_MAX) ||
           (expectedRetTag == 5 && r >= 0 && r <= (int64_t)UINT32_MAX))) {
        outRet->u.i = r;
        return LUA_OK;
      }
    }
#if ZLUA_VM_INLINE_VEC
    else if (target.signature == ZLUA_JIT_CSIG_V3_RV3 && nargs == 1 &&
             args[0].tag == 4 && expectedRetTag == 6 &&
             args[0].u.v3.fullTt == outRet->u.v3.fullTt) {
      ((ZLuaJitFnV3_RV3)target.entry)(input ? &input->x : &args[0].u.v3.x,
                                     result ? &result->x : &outRet->u.v3.x);
      return LUA_OK;
    }
#endif
  }
#endif
  return stack_call(L,errRef,funcRef,nargs,args,expectedRetTag,outRet,input,result,record);
}

LUA_API int zlua_fast_pcall_prim (lua_State *L, int errRef, int funcRef,
                                  int nargs, const ZLuaFastVal *args,
                                  int expectedRetTag, ZLuaFastVal *outRet) {
  return pcall_prim(L,errRef,funcRef,nargs,args,expectedRetTag,outRet);
}

// Keep typed exports next to their common protected call implementation.
// The compiler can fold constant argument counts and tags in the hot path.
extern "C" {
ZLUA_FAST_INLINE int stackInt(lua_State *L, int err, int fn, ZLuaFastVal *args, int n, int *result) {
    ZLuaFastVal out;
    // Use the full Lua integer result before applying xlua_tointeger narrowing.
    int status = stack_call(L,err,fn,n,args,2,&out,nullptr,nullptr,nullptr);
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
    return stackInt(L,err,fn,&arg,1,result);
}

#if defined(ZLUA_VM) && ZLUA_VM_NATIVE_JIT
static ZLUA_JIT_NOINLINE
#else
ZLUA_FAST_INLINE
#endif
int stackPair(lua_State *L, int err, int fn, TString *key, int a, int b, int *result) {
    // Only construct live slots. The common marshaller reads the union
    // member selected by each tag and never needs cleared vector storage.
    ZLuaFastVal args[3];
    int n = 0;
    if (key) {
        args[n].tag = 6;
        args[n++].u.key = key;
    }
    args[n].tag = 1;
    args[n++].u.i = a;
    args[n].tag = 1;
    args[n++].u.i = b;
    return stackInt(L,err,fn,args,n,result);
}

// Try the same signature as the generic adapter before materializing slots.
ZLUA_FAST_INLINE int callPair(lua_State *L, int err, int fn, TString *key, int a, int b, int *result) {
#if defined(ZLUA_VM) && ZLUA_VM_NATIVE_JIT
    lua_Integer r;
    if (!key && direct_target(L,fn).integer(2,a,b,r)) {
        *result = static_cast<int>(r);
        return LUA_OK;
    }
#endif
    return stackPair(L,err,fn,key,a,b,result);
}

LUA_API int xzlua_call_pair_member(lua_State *L, int err, int fn, TString *key, int a, int b, int *result) {
    return callPair(L,err,fn,key,a,b,result);
}

LUA_API int xzlua_call_pair(lua_State *L, int err, int fn, int a, int b, int *result) {
    return callPair(L,err,fn,nullptr,a,b,result);
}

LUA_API int xzlua_call_record(lua_State *L, int err, int fn, const XZRecord *record, XZVector *input, XZVector *result) {
    if (!record || record->owner != G(L) || !ready(L,record)) return -2;
    // No argument is written until the protected callback is entered.
    return pcall_prim(L,err,fn,0,nullptr,6,nullptr,input,result,record);
}

LUA_API int xzlua_call_vector(lua_State *L, int err, int fn, int tag, XZVector *input, XZVector *result) {
#if !ZLUA_VM_INLINE_VEC
    return -2;
#else
    ZLuaFastVal arg{}, out{};
    arg.tag = 4;
    arg.u.v3.fullTt = out.u.v3.fullTt = tag;
    return pcall_prim(L,err,fn,1,&arg,6,&out,input,result);
#endif
}
}

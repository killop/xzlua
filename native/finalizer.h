#pragma once
#include "packed.h"

#ifdef __cplusplus
extern "C" {
#endif
int xzlua_pool_gc(lua_State *);
void xzlua_packed_hit(lua_State *, int);
#ifdef __cplusplus
}
#endif

static inline int xzlua_noop_finalizer(const TValue *tm, Udata *u) {
  return tm && ttisCclosure(tm) && clCvalue(tm)->f == xzlua_pool_gc &&
         xzlua_is_packed(getudatamem(u),u->len);
}

/* Called after dequeue and after reading the current __gc. Only the exact
   xLua callback for a value without an object slot can finish here. */
static inline int xzlua_finish_packed(lua_State *L, const TValue *tm, const TValue *v) {
  if (!ttisfulluserdata(v) || !xzlua_noop_finalizer(tm,uvalue(v))) return 0;
  xzlua_packed_hit(L,1);
  return 1;
}

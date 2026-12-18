#pragma once
#include "object.h"
// Only this adapter knows which Lua core supplies the stack and closures.
#ifdef XZ_STANDARD
extern "C" {
#include "lua.h"
#include "lauxlib.h"
#include "lstate.h"
#include "lfunc.h"
#include "lstring.h"
#include "ltable.h"
#include "lgc.h"
#include "ltm.h"
#include "ldo.h"
#include "lvm.h"
}
typedef int (*XZScalar)(lua_State *, int, int, int, int *);
#define XZ_FRAME_CALL 64
struct XZLayouts;
inline XZLayouts *&xzlua_store(global_State *g) {
    return *static_cast<XZLayouts **>(lua_getextraspace(g->mainthread));
}

// Standard Lua leaves CClosure untouched. Slots are the existing xLua
// fixed-function indices and belong to exactly one LuaEnv.
struct XZBound {
    const CClosure *source = nullptr;
    const void *owner = nullptr;
    const void *staticBase = nullptr;
    unsigned offset = 0;
    uint8_t element = 0;
    lua_CFunction f = nullptr;
    int xzSlot = -1;
    int xzKind = 0;
    const void *xzMethod = nullptr;
    XZScalar xzInvoke = nullptr;
};
static inline const CClosure *xzlua_source(const XZBound *slot) { return slot->source; }
#else
#include "lua.h"
#include "lauxlib.h"
#include "lstate.h"
#include "lfunc.h"
#include "ltable.h"
#include "lgc.h"
#include "ltm.h"
#include "ldo.h"
#include "lvm.h"
using XZBound = CClosure;
inline XZLayouts *&xzlua_store(global_State *g) { return g->xzLayouts; }
static inline const CClosure *xzlua_source(const XZBound *slot) { return slot; }
#endif
#include "zluavm/zlua_fastmt.h"
#include "zluavm/zlua_ic.h"
#include "frame.h"
#include "packed.h"

#ifdef XZ_STANDARD
extern "C" XZBound *xzlua_bind_plan(lua_State *, CClosure *);
extern "C" int xzlua_defer(lua_State *, CClosure *, int);
extern "C" XZBound *xzlua_registered(lua_State *, CClosure *, int);
#else
static inline XZBound *xzlua_bind_plan(lua_State *, CClosure *c) { return c; }
static inline XZBound *xzlua_registered(lua_State *, CClosure *c, int) { return c; }
#endif

// xLua's wrapper ABI supplies the slot and stack depth in one callback.
// Minimized wrappers own non-negative ids. Legacy slots keep the 3rd upvalue.
inline int xzlua_fixed_slot(const CClosure *c) {
    const int n = c->nupvalues;
    if (n != 2 && n != 3) return -1;
    const auto *key = c->upvalue+(n == 2 ? 0 : 2);
    if (!ttisinteger(key)) return -1;
    const auto id = ivalue(key);
    if (n == 2) return id < 0 && id >= INT32_MIN ? ~static_cast<int>(id) : -1;
    return id >= 0 && id <= INT32_MAX ? static_cast<int>(id) : -1;
}

extern "C" int xzlua_execute_method(lua_State *, const XZBound *);
extern "C" int xzlua_codecs_invalidated(lua_State *);
#ifndef XZ_STANDARD
extern "C" void xzlua_zvec_finishset(lua_State *, const TValue *, const TValue *, TValue *, StkId);
#endif

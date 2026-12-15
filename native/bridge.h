#pragma once
#include "object.h"
// Only this adapter knows which Lua core supplies the stack and closures.
#ifdef XZ_STANDARD
extern "C" {
#include "lua.h"
#include "lauxlib.h"
#include "lstate.h"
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
#include "ltable.h"
#include "lgc.h"
#include "ltm.h"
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
extern "C" XZBound *xzlua_bound(lua_State *, CClosure *, bool);
#else
static inline XZBound *xzlua_bound(lua_State *, CClosure *c, bool) { return c; }
#endif

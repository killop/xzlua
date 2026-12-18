// C API and stock 5.3 stack adapter. No ZLuaVM bytecode, IC or JIT.
#include <cstring>
#include "platform.h"
#include "bridge.h"
#include "offsets.inl"

TValue *zlua_index2value(lua_State *L, int index) {
    if (index > 0 && index < L->top - L->ci->func) return L->ci->func + index;
    if (index < 0 && index > L->ci->func - L->top) return L->top + index;
    return const_cast<TValue *>(luaO_nilobject);
}

// The shared reverse calls use the stock protected-call implementation.
#undef LUA_API
#define LUA_API extern "C" XZ_EXPORT
#include "userdata.inl"
#include "reverse.inl"

LUA_API int xzlua_trim_ic(lua_State *L) {
    lua_pushinteger(L, 0);
    lua_pushinteger(L, 0);
    return 2;
}

LUA_API int xzlua_freeze(lua_State *L) {
    luaL_checktype(L, 1, LUA_TTABLE);
    lua_pushvalue(L, 1);
    lua_pushinteger(L, 0);
    return 2;
}

LUA_API int xzlua_is_frozen(lua_State *L) {
    (void)L;
    lua_pushboolean(L, 0);
    return 1;
}

LUA_API int xzlua_freeze_batch(lua_State *L) {
    luaL_checktype(L, 1, LUA_TTABLE);
    lua_pushinteger(L, 0);
    lua_pushinteger(L, 0);
    return 2;
}

LUA_API int xzlua_freeze_protos(lua_State *L) {
    lua_pushinteger(L, 0);
    return 1;
}

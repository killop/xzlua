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

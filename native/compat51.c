/*
 * Optional Lua 5.1 / LuaJIT compatibility layer enabled ONLY when compiled
 * with -DXZLUA_COMPAT_5_1 (default OFF to preserve strict Lua 5.3.5 semantics).
 * Provides:
 *   - LuaJIT BitOp library (`bit.tobit/bnot/band/bor/bxor/lshift/rshift/arshift/rol/ror/bswap/tohex`)
 *   - LuaJIT `table.new(narr, nrec)` and `table.clear(t)`
 *   - Global aliases `unpack = table.unpack`, `loadstring = load`
 *   - `math.mod = math.fmod`
 */
#if defined(XZLUA_COMPAT_5_1)

#include <stdint.h>
#include <math.h>
#include "lua.h"
#include "lauxlib.h"
#include "lualib.h"

#ifdef __cplusplus
extern "C" {
#endif

static uint32_t bit_arg_u32(lua_State *L, int idx) {
    int isint = 0;
    lua_Integer iv = lua_tointegerx(L, idx, &isint);
    if (isint) return (uint32_t)iv;
    lua_Number d = luaL_checknumber(L, idx);
    if (!isfinite(d)) return 0u;
    /* Reduce finite double modulo 2^32 safely without C float->int UB */
    double r = fmod(d, 4294967296.0);
    if (r < 0.0) r += 4294967296.0;
    return (uint32_t)r;
}

static int bit_push_i32(lua_State *L, uint32_t v) {
    lua_pushinteger(L, (lua_Integer)(int32_t)v);
    return 1;
}

static int bit_tobit(lua_State *L) {
    return bit_push_i32(L, bit_arg_u32(L, 1));
}

static int bit_bnot(lua_State *L) {
    return bit_push_i32(L, ~bit_arg_u32(L, 1));
}

static int bit_band(lua_State *L) {
    uint32_t acc = bit_arg_u32(L, 1);
    int n = lua_gettop(L);
    for (int i = 2; i <= n; ++i) acc &= bit_arg_u32(L, i);
    return bit_push_i32(L, acc);
}

static int bit_bor(lua_State *L) {
    uint32_t acc = bit_arg_u32(L, 1);
    int n = lua_gettop(L);
    for (int i = 2; i <= n; ++i) acc |= bit_arg_u32(L, i);
    return bit_push_i32(L, acc);
}

static int bit_bxor(lua_State *L) {
    uint32_t acc = bit_arg_u32(L, 1);
    int n = lua_gettop(L);
    for (int i = 2; i <= n; ++i) acc ^= bit_arg_u32(L, i);
    return bit_push_i32(L, acc);
}

static int bit_lshift(lua_State *L) {
    uint32_t v = bit_arg_u32(L, 1);
    uint32_t s = bit_arg_u32(L, 2) & 31u;
    return bit_push_i32(L, v << s);
}

static int bit_rshift(lua_State *L) {
    uint32_t v = bit_arg_u32(L, 1);
    uint32_t s = bit_arg_u32(L, 2) & 31u;
    return bit_push_i32(L, v >> s);
}

static int bit_arshift(lua_State *L) {
    int32_t v = (int32_t)bit_arg_u32(L, 1);
    uint32_t s = bit_arg_u32(L, 2) & 31u;
    uint32_t res = (v < 0 && s > 0) ? (((uint32_t)v >> s) | (~0u << (32u - s))) : ((uint32_t)v >> s);
    return bit_push_i32(L, res);
}

static int bit_rol(lua_State *L) {
    uint32_t v = bit_arg_u32(L, 1);
    uint32_t s = bit_arg_u32(L, 2) & 31u;
    return bit_push_i32(L, s == 0 ? v : ((v << s) | (v >> (32u - s))));
}

static int bit_ror(lua_State *L) {
    uint32_t v = bit_arg_u32(L, 1);
    uint32_t s = bit_arg_u32(L, 2) & 31u;
    return bit_push_i32(L, s == 0 ? v : ((v >> s) | (v << (32u - s))));
}

static int bit_bswap(lua_State *L) {
    uint32_t v = bit_arg_u32(L, 1);
    uint32_t r = ((v & 0x000000FFu) << 24) |
                 ((v & 0x0000FF00u) << 8)  |
                 ((v & 0x00FF0000u) >> 8)  |
                 ((v & 0xFF000000u) >> 24);
    return bit_push_i32(L, r);
}

static int bit_tohex(lua_State *L) {
    uint32_t v = bit_arg_u32(L, 1);
    int n = lua_isnoneornil(L, 2) ? 8 : (int)luaL_checkinteger(L, 2);
    const char *digits = "0123456789abcdef";
    if (n < 0) {
        n = -n;
        digits = "0123456789ABCDEF";
    }
    if (n > 8) n = 8;
    if (n == 0) n = 1;
    char buf[8];
    for (int i = n - 1; i >= 0; --i) {
        buf[i] = digits[v & 0xFu];
        v >>= 4;
    }
    lua_pushlstring(L, buf, (size_t)n);
    return 1;
}

static const luaL_Reg xz_bit_funcs[] = {
    {"tobit",   bit_tobit},
    {"bnot",    bit_bnot},
    {"band",    bit_band},
    {"bor",     bit_bor},
    {"bxor",    bit_bxor},
    {"lshift",  bit_lshift},
    {"rshift",  bit_rshift},
    {"arshift", bit_arshift},
    {"rol",     bit_rol},
    {"ror",     bit_ror},
    {"bswap",   bit_bswap},
    {"tohex",   bit_tohex},
    {NULL, NULL}
};

LUALIB_API int luaopen_bit(lua_State *L) {
    luaL_newlib(L, xz_bit_funcs);
    return 1;
}

static int xz_table_new(lua_State *L) {
    int narr = (int)luaL_optinteger(L, 1, 0);
    int nrec = (int)luaL_optinteger(L, 2, 0);
    if (narr < 0) narr = 0;
    if (nrec < 0) nrec = 0;
    lua_createtable(L, narr, nrec);
    return 1;
}

static int xz_table_clear(lua_State *L) {
    luaL_checktype(L, 1, LUA_TTABLE);
    lua_pushnil(L);
    while (lua_next(L, 1) != 0) {
        lua_pop(L, 1);          /* pop value, keep key */
        lua_pushvalue(L, -1);   /* duplicate key for next iteration */
        lua_pushnil(L);
        lua_rawset(L, 1);       /* t[key] = nil */
    }
    return 0;
}

static int xz_table_isempty(lua_State *L) {
    luaL_checktype(L, 1, LUA_TTABLE);
    lua_pushnil(L);
    if (lua_next(L, 1) == 0) {
        lua_pushboolean(L, 1);
    } else {
        lua_pop(L, 2);
        lua_pushboolean(L, 0);
    }
    return 1;
}

static int xz_table_isarray(lua_State *L) {
    luaL_checktype(L, 1, LUA_TTABLE);
    int isarr = 1;
    lua_pushnil(L);
    while (lua_next(L, 1) != 0) {
        lua_pop(L, 1); /* pop value, keep key at -1 */
        if (lua_type(L, -1) != LUA_TNUMBER) {
            lua_pop(L, 1);
            isarr = 0;
            break;
        }
        int isint = 0;
        lua_Integer k = lua_tointegerx(L, -1, &isint);
        if (!isint || k <= 0) {
            lua_pop(L, 1);
            isarr = 0;
            break;
        }
    }
    lua_pushboolean(L, isarr);
    return 1;
}

static int xz_table_nkeys(lua_State *L) {
    luaL_checktype(L, 1, LUA_TTABLE);
    lua_Integer count = 0;
    lua_pushnil(L);
    while (lua_next(L, 1) != 0) {
        ++count;
        lua_pop(L, 1);
    }
    lua_pushinteger(L, count);
    return 1;
}

static int xz_table_clone(lua_State *L) {
    luaL_checktype(L, 1, LUA_TTABLE);
    luaL_checkstack(L, 4, "table.clone");
    /* AD14: Avoid O(rawlen) array blowup on sparse tables (e.g. keys 2^0..2^16
     * where lua_rawlen returns 65536 for 17 entries). Cap pre-sizing to small
     * hints (<=64); larger dense arrays grow geometrically on insert. */
    size_t rawlen = lua_rawlen(L, 1);
    int narr = (rawlen <= 64u) ? (int)rawlen : 0;
    lua_createtable(L, narr, 0);
    int dst = lua_gettop(L);
    lua_pushnil(L);
    while (lua_next(L, 1) != 0) {
        lua_pushvalue(L, -2); /* push key copy */
        lua_insert(L, -2);    /* stack: key, key_copy, val */
        lua_rawset(L, dst);   /* dst[key_copy] = val; stack: key */
    }
    return 1;
}

static int xz_preload_return_upval(lua_State *L) {
    lua_pushvalue(L, lua_upvalueindex(1));
    return 1;
}

static void xz_register_table_ext(lua_State *L, int tblIdx, int preloadIdx, const char *name, lua_CFunction fn) {
    lua_pushcfunction(L, fn);
    lua_setfield(L, tblIdx, name);
    if (preloadIdx != 0) {
        char modname[32];
        int i = 0;
        const char *prefix = "table.";
        while (*prefix) modname[i++] = *prefix++;
        while (*name && i < (int)sizeof(modname) - 1) modname[i++] = *name++;
        modname[i] = '\0';
        lua_pushcfunction(L, fn);
        lua_pushcclosure(L, xz_preload_return_upval, 1);
        lua_setfield(L, preloadIdx, modname);
    }
}

void xzlua_compat51_openlibs(lua_State *L) {
    /* 1. Register LuaJIT-compatible bit library globally and in package.loaded */
    luaL_requiref(L, "bit", luaopen_bit, 1);
    lua_pop(L, 1);

    /* 2. Add OpenResty/LuaJIT table extensions + package.preload["table.*"] and global unpack */
    int preloadIdx = 0;
    lua_getglobal(L, "package");
    if (lua_istable(L, -1)) {
        lua_getfield(L, -1, "preload");
        if (lua_istable(L, -1)) {
            preloadIdx = lua_gettop(L);
        } else {
            lua_pop(L, 1);
        }
    }
    lua_getglobal(L, "table");
    if (lua_istable(L, -1)) {
        int tblIdx = lua_gettop(L);
        xz_register_table_ext(L, tblIdx, preloadIdx, "new",     xz_table_new);
        xz_register_table_ext(L, tblIdx, preloadIdx, "clear",   xz_table_clear);
        xz_register_table_ext(L, tblIdx, preloadIdx, "isempty", xz_table_isempty);
        xz_register_table_ext(L, tblIdx, preloadIdx, "isarray", xz_table_isarray);
        xz_register_table_ext(L, tblIdx, preloadIdx, "nkeys",   xz_table_nkeys);
        xz_register_table_ext(L, tblIdx, preloadIdx, "clone",   xz_table_clone);
        lua_getfield(L, tblIdx, "unpack");
        if (!lua_isnil(L, -1)) {
            lua_setglobal(L, "unpack");
        } else {
            lua_pop(L, 1);
        }
    }
    lua_pop(L, 1); /* table */
    if (preloadIdx != 0) lua_pop(L, 1); /* package.preload */
    lua_pop(L, 1); /* package */

    /* 3. Ensure math.mod = math.fmod and global loadstring = load */
    lua_getglobal(L, "math");
    if (lua_istable(L, -1)) {
        lua_getfield(L, -1, "fmod");
        if (!lua_isnil(L, -1)) {
            lua_setfield(L, -2, "mod");
        } else {
            lua_pop(L, 1);
        }
    }
    lua_pop(L, 1);

    lua_getglobal(L, "load");
    if (!lua_isnil(L, -1)) {
        lua_setglobal(L, "loadstring");
    } else {
        lua_pop(L, 1);
    }
}

#ifdef __cplusplus
}
#endif

#endif /* XZLUA_COMPAT_5_1 */

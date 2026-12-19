// C API and stock 5.3 stack adapter. No ZLuaVM bytecode, IC or JIT.
#include <cstring>
#include "platform.h"
#include "bridge.h"
#include "offsets.inl"
#include "xz_alloc.h"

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

static void xz_std_accum_gc_list(const GCObject *head, int isFixed,
                                 lua_Integer *protoCount, lua_Integer *protoBytes,
                                 lua_Integer *fixedCount) {
    for (const GCObject *co = head; co != nullptr; co = co->next) {
        if (isFixed) (*fixedCount)++;
        if (co->tt == LUA_TPROTO) {
            const Proto *p = gco2p(co);
            (*protoCount)++;
            size_t pb = sizeof(Proto)
                      + static_cast<size_t>(p->sizecode) * sizeof(Instruction)
                      + static_cast<size_t>(p->sizep) * sizeof(Proto *)
                      + static_cast<size_t>(p->sizek) * sizeof(TValue)
                      + static_cast<size_t>(p->sizelineinfo) * sizeof(int)
                      + static_cast<size_t>(p->sizelocvars) * sizeof(LocVar)
                      + static_cast<size_t>(p->sizeupvalues) * sizeof(Upvaldesc);
            *protoBytes += static_cast<lua_Integer>(pb);
        }
    }
}

LUA_API int xzlua_memory_stats(lua_State *L) {
    global_State *g = G(L);
    lua_Integer totalBytes = static_cast<lua_Integer>(gettotalbytes(g));
    lua_Integer protoCount = 0;
    lua_Integer protoBytes = 0;
    lua_Integer fixedCount = 0;
    xz_std_accum_gc_list(g->allgc, 0, &protoCount, &protoBytes, &fixedCount);
    xz_std_accum_gc_list(g->finobj, 0, &protoCount, &protoBytes, &fixedCount);
    xz_std_accum_gc_list(g->fixedgc, 1, &protoCount, &protoBytes, &fixedCount);

    size_t slabs = 0, slabBytes = 0, usedBlocks = 0;
    int slabActive = xzlua_alloc_stats(L, &slabs, &slabBytes, &usedBlocks);
    size_t largePages = 0, largePageBytes = 0;
    int pageHookActive = xzlua_page_stats(L, &largePages, &largePageBytes);

    lua_createtable(L, 0, 15);
    lua_pushinteger(L, totalBytes);                  lua_setfield(L, -2, "total_bytes");
    lua_pushinteger(L, protoBytes);                  lua_setfield(L, -2, "proto_bytes");
    lua_pushinteger(L, protoCount);                  lua_setfield(L, -2, "proto_count");
    lua_pushinteger(L, 0);                           lua_setfield(L, -2, "ic_bytes");
    lua_pushinteger(L, 0);                           lua_setfield(L, -2, "ic_proto_count");
    lua_pushinteger(L, 0);                           lua_setfield(L, -2, "frozen_table_count");
    lua_pushinteger(L, 0);                           lua_setfield(L, -2, "compact_frozen_table_count");
    lua_pushinteger(L, fixedCount);                  lua_setfield(L, -2, "fixedgc_count");
    lua_pushboolean(L, slabActive);                  lua_setfield(L, -2, "slab_active");
    lua_pushinteger(L, static_cast<lua_Integer>(slabs));          lua_setfield(L, -2, "slab_count");
    lua_pushinteger(L, static_cast<lua_Integer>(slabBytes));      lua_setfield(L, -2, "slab_bytes");
    lua_pushinteger(L, static_cast<lua_Integer>(usedBlocks));     lua_setfield(L, -2, "slab_used_blocks");
    lua_pushboolean(L, pageHookActive);                           lua_setfield(L, -2, "page_hook_active");
    lua_pushinteger(L, static_cast<lua_Integer>(largePages));     lua_setfield(L, -2, "large_page_count");
    lua_pushinteger(L, static_cast<lua_Integer>(largePageBytes)); lua_setfield(L, -2, "large_page_bytes");
    return 1;
}

LUA_API int xzlua_jit_stats(lua_State *L) {
    lua_createtable(L, 0, 13);
    lua_pushboolean(L, 0); lua_setfield(L, -2, "enabled");
    lua_pushboolean(L, 0); lua_setfield(L, -2, "disabled");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "compiled_loops");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "failed_loops");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "active_loops");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "code_bytes");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "code_cap");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "entries");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "deopts");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "retires");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "direct_c_compiled");
    lua_pushinteger(L, 0); lua_setfield(L, -2, "direct_c_failed");
    lua_createtable(L, 0, 0); lua_setfield(L, -2, "bailout_by_op");
    return 1;
}

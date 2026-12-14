// xLua holds the only managed object registry. Never apply ZLua's object
// offsets to an xLua userdata. Only explicitly registered scalar calls enter ICs.
#include "lua.h"
#include "lauxlib.h"
#include "lstate.h"
#include "zlua_fastmt.h"
#include "zlua_ic.h"
#include <cstring>

static thread_local unsigned long long entries, cachedCalls, compiledCalls;
static thread_local char message[1024];
void xzlua_record_entry() { ++entries; }

extern "C" {
LUA_API unsigned long long xzlua_jit_entries() { return entries; }
LUA_API unsigned long long xzlua_cached_calls() { return cachedCalls; }
LUA_API unsigned long long xzlua_compiled_calls() { return compiledCalls; }
LUA_API int xzlua_jit_enabled() { return ZLUA_VM_NATIVE_JIT; }

LUA_API void xzlua_set_error(const char *text) {
    strncpy_s(message, text ? text : "managed exception", _TRUNCATE);
}

LUA_API int xzlua_bind(lua_State *L, int slot, XZScalar invoke) {
    if (L->top <= L->ci->func + 1 || !ttisCclosure(L->top - 1) || slot < 0 || !invoke)
        return 0;
    CClosure *c = clCvalue(L->top - 1);
    if (c->xzInvoke || c->zlua_ic_cached) return 0;
    c->xzSlot = slot;
    c->xzInvoke = invoke;
    return 1;
}

int zlua_rt_populate_call_ic(lua_State *L, const void *fn, int n, const void *, ZLuaICSlot *slot) {
    const auto *c = static_cast<const CClosure *>(fn);
    if (n != 2 || !c->xzInvoke) return 0;
    slot->kind = ZLUA_IC_CALL_STATIC_I4_I4_R4;
    // The environment outlives this prototype. A coroutine need not.
    slot->ptrB = G(L)->mainthread;
    slot->ptrC = c;
    return 1;
}

static int invoke(const void *state, const void *closure, int a, int b, int *result) {
    auto *c = static_cast<const CClosure *>(closure);
    return c->xzInvoke((lua_State *)state, c->xzSlot, a, b, result);
}

int32_t zlua_rt_call_static_i4_i4_r4(lua_State *L, const void *state, const void *fn, int a, int b) {
    ++cachedCalls;
    int result;
    if (invoke(state, fn, a, b, &result)) return luaL_error(L, "%s", message);
    return result;
}

int zlua_jit_tramp_static_i4_i4_r4(const void *state, const void *fn, int a, int b, int *result, void **error) {
    ++compiledCalls;
    if (!invoke(state, fn, a, b, result)) return 0;
    *error = message;
    return 1; // business code ran, never replay
}

void zlua_rt_raise_pending_exc(lua_State *L, void *error) {
    luaL_error(L, "%s", error == message ? message : "unexpected managed exception");
}
}

// The xLua host exposes no raw object layout. Cache misses fall back before invocation.
int zlua_rt_populate_get_ic(lua_State *, const void *, const void *, const void *, int, int, ZLuaICSlot *) { return 0; }
int zlua_rt_populate_set_ic(lua_State *, const void *, const void *, const void *, int, int, ZLuaICSlot *) { return 0; }
int32_t zlua_rt_call_inst_i4_i4_r4(lua_State *L, const void *, const void *, void *, int32_t, int32_t) { return luaL_error(L, "incompatible object layout"); }
int32_t zlua_rt_call_inst_obj_r4(lua_State *L, const void *, const void *, void *, void *) { return luaL_error(L, "incompatible object layout"); }
int32_t zlua_rt_call_inst_i4_r4(lua_State *L, const void *, const void *, void *, int32_t) { return luaL_error(L, "incompatible object layout"); }
int32_t zlua_rt_call_inst_str_r4(lua_State *L, const void *, const void *, void *, const void *) { return luaL_error(L, "incompatible object layout"); }
int zlua_jit_tramp_inst_i4_i4_r4(const void *, const void *, void *, int32_t, int32_t, int32_t *, void **) { return -1; }
int zlua_jit_tramp_inst_obj_r4(const void *, const void *, void *, void *, int32_t *, void **) { return -1; }
int zlua_jit_tramp_inst_i4_r4(const void *, const void *, void *, int32_t, int32_t *, void **) { return -1; }
int zlua_jit_tramp_inst_v3_rv3(const void *, const void *, void *, const float *, float *, void **) { return -1; }
int zlua_jit_tramp_inst_str_r4(const void *, const void *, void *, const void *, int32_t *, void **) { return -1; }
int zlua_jit_tramp_event(lua_State *, const void *, const void *, void *, const void *, void *, void **) { return -1; }
int zlua_index_getter(lua_State *L) { return luaL_error(L, "incompatible object layout"); }
int zlua_index_setter(lua_State *L) { return luaL_error(L, "incompatible object layout"); }
int zlua_fast_call_static(lua_State *L) { return luaL_error(L, "incompatible object layout"); }
int zlua_fast_call_instance(lua_State *L) { return luaL_error(L, "incompatible object layout"); }
int zlua_fast_call_overload(lua_State *L) { return luaL_error(L, "incompatible object layout"); }
int zlua_fast_call_struct_ctor(lua_State *L) { return luaL_error(L, "incompatible object layout"); }
int zlua_fast_call_event(lua_State *L) { return luaL_error(L, "incompatible object layout"); }
int zlua_fast_direct_get(lua_State *, const void *, void *, lua_Integer *, lua_Number *, int *, ZLuaFastBlitInfo *) { return 0; }
int zlua_fast_direct_set(lua_State *, const void *, void *, int, lua_Integer, lua_Number, int) { return 0; }
int zlua_fast_array_get(lua_State *, void *, lua_Integer, lua_Integer *, lua_Number *, int *) { return 0; }
int zlua_fast_array_set(lua_State *, void *, lua_Integer, int, lua_Integer, lua_Number, int) { return 0; }
void zlua_fast_invoke_method(lua_State *, int, const void *, int, const TValue *, ZLuaFastCallResult *out) { out->status = 0; }
void zlua_fast_invoke_indexer_get(lua_State *, const void *, const TValue *, const TValue *, ZLuaFastCallResult *out) { out->status = 0; }
int zlua_fast_invoke_indexer_set(lua_State *, const void *, const TValue *, const TValue *, const TValue *) { return 0; }

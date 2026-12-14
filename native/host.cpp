// xLua holds the only managed object registry. Never apply ZLua's object
// offsets to an xLua userdata. Layout-backed ICs are supplied by layout.cpp.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include "lua.h"
#include "lauxlib.h"
#include "lstate.h"
#include "zlua_fastmt.h"
#include "zlua_ic.h"
#include <cstring>

static thread_local unsigned long long entries, cachedCalls, compiledCalls;
static thread_local char message[1024];
void xzlua_record_entry() { ++entries; }

// Win64 Unity 2022.3 uses a trailing MethodInfo* on generated calls. The
// first managed invocation supplies the exact member. Never search by name.
namespace {
struct Vec3 { float x, y, z; };
using FormatException = void (*)(const void *, char *, int);
}
struct Il2CppException;
struct Il2CppExceptionWrapper { Il2CppException *ex; };

static void formatFailure(Il2CppException *exception) {
    static auto format = reinterpret_cast<FormatException>(
        GetProcAddress(GetModuleHandleW(L"GameAssembly.dll"),"il2cpp_format_exception"));
    if (exception && format) {
        format(exception,message,sizeof(message));
        message[sizeof(message)-1] = 0;
    } else {
        strcpy_s(message,"IL2CPP method raised an exception");
    }
}

// Both VM paths use the same invocation and exception boundary. An error
// after entry may only be propagated, never classified as a cache miss.
template<class R, class... Args>
static inline int invokeNative(const void *method, R *out, void **error, Args... args) {
    using Call = R (*)(Args...,const void *);
    Call entry;
    memcpy(&entry,method,sizeof(entry));
    try {
        *out = entry(args...,method);
        return ZLUA_TRAMP_OK;
    } catch (const Il2CppExceptionWrapper &e) {
        formatFailure(e.ex);
    } catch (...) {
        strcpy_s(message,"IL2CPP method failed");
    }
    *error = message;
    return ZLUA_TRAMP_EXCEPTION;
}

template<class R, class... Args>
static inline R interpreted(lua_State *L, const void *method, Args... args) {
    ++cachedCalls;
    R result{};
    void *error = nullptr;
    if (invokeNative(method,&result,&error,args...)) zlua_rt_raise_pending_exc(L,error);
    return result;
}

int32_t zlua_rt_call_inst_i4_i4_r4(lua_State *L,const void *,const void *m,void *self,int a,int b) {
    return interpreted<int>(L,m,self,a,b);
}
int32_t zlua_rt_call_inst_i4_r4(lua_State *L,const void *,const void *m,void *self,int a) {
    return interpreted<int>(L,m,self,a);
}
int32_t zlua_rt_call_inst_obj_r4(lua_State *L,const void *,const void *m,void *self,void *arg) {
    return interpreted<int>(L,m,self,arg);
}
void zlua_rt_call_inst_v3_rv3(lua_State *L,const void *,const void *m,void *self,
                               float x,float y,float z,float *ox,float *oy,float *oz) {
    Vec3 r = interpreted<Vec3>(L,m,self,Vec3{x,y,z});
    *ox=r.x; *oy=r.y; *oz=r.z;
}

int zlua_jit_tramp_inst_i4_i4_r4(const void *,const void *m,void *self,int a,int b,int *out,void **error) {
    ++compiledCalls;
    return invokeNative(m,out,error,self,a,b);
}
int zlua_jit_tramp_inst_i4_r4(const void *,const void *m,void *self,int a,int *out,void **error) {
    ++compiledCalls;
    return invokeNative(m,out,error,self,a);
}
int zlua_jit_tramp_inst_obj_r4(const void *,const void *m,void *self,void *arg,int *out,void **error) {
    ++compiledCalls;
    return invokeNative(m,out,error,self,arg);
}
int zlua_jit_tramp_inst_v3_rv3(const void *,const void *m,void *self,const float *arg,float *out,void **error) {
    ++compiledCalls;
    Vec3 ret;
    int status = invokeNative(m,&ret,error,self,Vec3{arg[0],arg[1],arg[2]});
    if (status == ZLUA_TRAMP_OK) memcpy(out,&ret,sizeof(ret));
    return status;
}

extern "C" {
LUA_API unsigned long long xzlua_jit_entries() { return entries; }
LUA_API unsigned long long xzlua_cached_calls() { return cachedCalls; }
LUA_API unsigned long long xzlua_compiled_calls() { return compiledCalls; }
LUA_API int xzlua_jit_enabled() { return ZLUA_VM_NATIVE_JIT; }

static int callInt(lua_State *L, int err, int fn, ZLuaFastVal *args, int n, int *result) {
    ZLuaFastVal out{};
    // Use the full Lua integer result before applying xlua_tointeger narrowing.
    int status = zlua_fast_pcall_prim(L,err,fn,n,args,2,&out);
    if (status == LUA_OK) *result = static_cast<int>(out.u.i);
    return status;
}

LUA_API int xzlua_call_text(lua_State *L, int err, int fn, TString *key, int *result) {
    ZLuaFastVal arg{};
    arg.tag = 5;
    arg.u.key = key;
    return callInt(L,err,fn,&arg,1,result);
}

LUA_API int xzlua_call_pair_member(lua_State *L, int err, int fn, TString *key, int a, int b, int *result) {
    ZLuaFastVal args[3]{};
    args[0].tag = 6;
    args[0].u.key = key;
    args[1].tag = args[2].tag = 1;
    args[1].u.i = a;
    args[2].u.i = b;
    return callInt(L,err,fn,key ? args : args+1,key ? 3 : 2,result);
}

LUA_API int xzlua_call_pair(lua_State *L, int err, int fn, int a, int b, int *result) {
    return xzlua_call_pair_member(L,err,fn,nullptr,a,b,result);
}

LUA_API int xzlua_call_vector(lua_State *L, int err, int fn, int tag, Vec3 *input, Vec3 *result) {
    ZLuaFastVal arg{}, out{};
    arg.tag = 4;
    arg.u.v3 = {tag,input->x,input->y,input->z};
    out.u.v3.fullTt = tag;
    int status = zlua_fast_pcall_prim(L,err,fn,1,&arg,6,&out);
    if (status == LUA_OK) *result = {out.u.v3.x,out.u.v3.y,out.u.v3.z};
    return status;
}

LUA_API void xzlua_set_error(const char *text) {
    strncpy_s(message, text ? text : "managed exception", _TRUNCATE);
}

LUA_API int xzlua_bind(lua_State *L, int slot, XZScalar invoke) {
    if (L->top <= L->ci->func + 1 || !ttisCclosure(L->top - 1) || slot < 0)
        return 0;
    CClosure *c = clCvalue(L->top - 1);
    if (c->xzSlot >= 0 || c->zlua_ic_cached) return 0;
    c->xzSlot = slot;
    c->xzInvoke = invoke;
    return 1;
}

int xzlua_method_ic(lua_State *, const CClosure *, int, const TValue *, ZLuaICSlot *);
int xzlua_constructor_ic(lua_State *, const void *, int, const void *, ZLuaICSlot *);
int zlua_rt_populate_call_ic(lua_State *L, const void *fn, int n, const void *args, ZLuaICSlot *slot) {
    const auto *c = static_cast<const CClosure *>(fn);
    if (c->xzMethod) return xzlua_method_ic(L,c,n,static_cast<const TValue *>(args),slot);
    if (n == 4) return xzlua_constructor_ic(L,fn,n,args,slot);
    if (n != 2 || !c->xzInvoke) return 0;
    slot->kind = ZLUA_IC_CALL_STATIC_I4_I4_R4;
    // The environment outlives this prototype. A coroutine need not.
    slot->ptrB = G(L)->mainthread;
    slot->ptrC = c;
    return 1;
}

static int invoke(const void *state, const void *closure, int a, int b, int *result) {
    auto *c = static_cast<const CClosure *>(closure);
    if (c->xzMethod) {
        void *error = nullptr;
        return invokeNative(c->xzMethod,result,&error,a,b);
    }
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

// Guarded VM exits for unsupported signatures.
void zlua_rt_call_ctor_f3(lua_State *L, const void *, const void *, float, float, float, float *, float *, float *) {
    luaL_error(L, "unregistered vector constructor");
}
// Preserve the normal allocation/identity of a freshly decoded CLR string.
// Non-ASCII and large inputs stay on xLua's original converter.
static int callText(const void *m, void *self, const void *text, int *out, void **error) {
    using NewString = void *(*)(const char *,uint32_t);
    static auto create = reinterpret_cast<NewString>(
        GetProcAddress(GetModuleHandleW(L"GameAssembly.dll"),"il2cpp_string_new_len"));
    const auto *key = static_cast<const TString *>(text);
    try {
        void *arg = create ? create(getstr(key),key->shrlen) : nullptr;
        if (arg) return invokeNative(m,out,error,self,arg);
        strcpy_s(message,"could not create CLR string");
    } catch (const Il2CppExceptionWrapper &e) {
        formatFailure(e.ex);
    } catch (...) {
        strcpy_s(message,"CLR string conversion failed");
    }
    *error = message;
    return ZLUA_TRAMP_EXCEPTION;
}

int32_t zlua_rt_call_inst_str_r4(lua_State *L, const void *, const void *m, void *self, const void *key) {
    int out;
    void *error = nullptr;
    ++cachedCalls;
    if (callText(m,self,key,&out,&error)) zlua_rt_raise_pending_exc(L,error);
    return out;
}
int zlua_jit_tramp_inst_str_r4(const void *, const void *m, void *self, const void *key, int *out, void **error) {
    ++compiledCalls;
    return callText(m,self,key,out,error);
}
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

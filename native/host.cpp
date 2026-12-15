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
#include <type_traits>
#include "ltable.h"
#include "lvm.h"
#include "frame.h"
#include "packed.h"

static thread_local unsigned long long entries, cachedCalls, compiledCalls;
static thread_local char message[1024];
void xzlua_record_entry() { ++entries; }

// Win64 Unity 2022.3 uses a trailing MethodInfo* on generated calls. The
// first managed invocation supplies the exact member. Never search by name.
namespace {
using Vec3 = XZVector;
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
        if constexpr (std::is_void_v<R>) entry(args...,method);
        else *out = entry(args...,method);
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
// MSVC x64 passes a twelve-byte aggregate by address, with the hidden
// result buffer first. Both callers supply private aligned input scratch.
// Forward these buffers through the same exception boundary, without
// materializing a second pair of by-value temporaries in the trampoline.
static inline int invokeVector(const void *m, void *self, const float *input, float *out, void **error) {
#if defined(_MSC_VER) && defined(_M_X64)
    static_assert(sizeof(Vec3) == 3*sizeof(float));
    void *returned;
    return invokeNative(m,&returned,error,out,self,input);
#else
    Vec3 value;
    int status = invokeNative(m,&value,error,self,Vec3{input[0],input[1],input[2]});
    if (status == ZLUA_TRAMP_OK) memcpy(out,&value,sizeof(value));
    return status;
#endif
}

void zlua_rt_call_inst_v3_rv3(lua_State *L,const void *m,void *self,const Vec3 *arg,Vec3 *out) {
    ++cachedCalls;
    void *error = nullptr;
    if (invokeVector(m,self,&arg->x,&out->x,&error)) zlua_rt_raise_pending_exc(L,error);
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
    return invokeVector(m,self,arg,out,error);
}

extern "C" {
LUA_API unsigned long long xzlua_jit_entries() { return entries; }
LUA_API unsigned long long xzlua_cached_calls() { return cachedCalls; }
LUA_API unsigned long long xzlua_compiled_calls() { return compiledCalls; }
LUA_API int xzlua_jit_enabled() { return ZLUA_VM_NATIVE_JIT; }

// The xLua registry remains authoritative. Read both directions of the
// mapping without pushing, creating references or caching event lifetimes.
int xzlua_published_index(const TValue *);
static int bridgeRef(lua_State *L,const TValue *cb) {
    if (!ttisfunction(cb)) return 0;
    auto *registry = hvalue(&G(L)->l_registry);
    const auto *ref = luaH_get(registry,cb);
    if (!ttisnumber(ref) || !(nvalue(ref) > 0 && nvalue(ref) <= INT32_MAX)) return 0;
    int id = (int)nvalue(ref);
    return id == nvalue(ref) && luaV_rawequalobj(luaH_getint(registry,id),cb) ? id : 0;
}

// Every backend enters the same managed plan. A missing bridge or changed
// receiver can deopt before execution. An exception can never become a miss.
static int dispatchEvent(lua_State *L, const CClosure *fn, int index, void *expected,
                         int sign, const TValue *cb, void **error) {
    if (fn->xzKind != EventAccess || !ttisinteger(fn->upvalue+2) ||
        ivalue(fn->upvalue+2) != fn->xzSlot) return ZLUA_TRAMP_MISS;
    int id = bridgeRef(L,cb);
    if (!id) return ZLUA_TRAMP_MISS;
    auto *plan = static_cast<const XZFrame *>(fn->xzMethod);
    int handled;
    if (invokeNative(plan->method,&handled,error,G(L),fn->xzSlot,index,sign*id,expected))
        return ZLUA_TRAMP_EXCEPTION;
    if (!handled) return ZLUA_TRAMP_MISS;
    xzlua_frame_hit(L,EventAccess);
    return ZLUA_TRAMP_OK;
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

// A delayed plan may only activate its own still-intact closure. The top
// of the current stack now holds arguments, not the closure being registered.
LUA_API void xzlua_enable_scalar(lua_State *L, int slot, XZScalar invoke) {
    if (!ttisCclosure(L->ci->func)) return;
    auto *c = clCvalue(L->ci->func);
    if (slot >= 0 && c->xzSlot == slot && !c->xzMethod) c->xzInvoke = invoke;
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

// xLua CopyByValue buffers have an eight-byte header. Require the exact
// serializer metatable, even for two records with identical physical layout.
static bool unpack(const TValue *v, const XZRecord *record, Vec3 *value) {
    if (!ttisfulluserdata(v) || uvalue(v)->metatable != record->mt ||
        uvalue(v)->len != 8 + sizeof(Vec3)) return false;
    auto *data = getudatamem(uvalue(v));
    if (!xzlua_is_packed(data,uvalue(v)->len)) return false;
    memcpy(value,data+8,sizeof(Vec3));
    return true;
}

static bool ready(lua_State *L, const XZRecord *record) {
    const auto *mt = luaH_getint(hvalue(&G(L)->l_registry),record->ref);
    return record->mt && ttistable(mt) && hvalue(mt) == record->mt;
}

static int pushRecord(lua_State *L, const XZRecord *record, const Vec3 &value) {
    auto *data = static_cast<char *>(xlua_pushstruct(L,sizeof(value),record->ref));
    memcpy(data+8,&value,sizeof(value));
    return 1;
}

// A public field is data only. Copy before allocating, because a GC step
// can run a user finalizer that mutates the owner or grows the stack.
extern "C" int xzlua_read_record(lua_State *L, const void *frame, const void *self) {
    const auto &plan = *static_cast<const XZFrame *>(frame);
    if (!ready(L,plan.record)) return 0;
    Vec3 value;
    memcpy(&value,static_cast<const char *>(self)+plan.offset,sizeof(value));
    xzlua_frame_hit(L,ReadRecord);
    return pushRecord(L,plan.record,value);
}

extern "C" int xzlua_frame_call(lua_State *L) {
    const auto *fn = clCvalue(L->ci->func);
    const auto &plan = *static_cast<const XZFrame *>(fn->xzMethod);
    const auto *args = L->ci->func+1;
    const auto n = L->top-args;
    const int kind = fn->xzKind;
    const auto *record = plan.record;
    const auto *method = plan.method;
    if (kind == EventAccess) {
        if (n != plan.offset+2) return fn->f(L);
        int sign = xzlua_event_sign(args+plan.offset);
        if (!sign) return fn->f(L);
        int index = plan.offset ? xzlua_published_index(args) : -1;
        if (plan.offset && index < 0) return fn->f(L);
        void *error = nullptr;
        int status = dispatchEvent(L,fn,index,nullptr,sign,args+plan.offset+1,&error);
        if (status == ZLUA_TRAMP_MISS) return fn->f(L);
        if (status != ZLUA_TRAMP_OK) zlua_rt_raise_pending_exc(L,error);
        return 0;
    }
    if (record && kind != ReadRecord && !ready(L,record)) return fn->f(L);
    void *self = nullptr;
    if (kind != ConstructRecord && kind != CombineRecords) {
        if (!n || !(self = xzlua_receiver(args,plan.owner))) return fn->f(L);
    }
    int result = 0, extra = 0;
    alignas(16) Vec3 a;
    alignas(16) Vec3 b;
    alignas(16) Vec3 value{};
    void *error = nullptr;
    // No fallback after entry. Reentrant calls can relocate the Lua stack,
    // so all inputs are copied before entry and all outputs use the new top.
    switch (kind) {
    case Notify:
    case IntOut: {
        if (n != 2 || !ttisinteger(args+1) || ivalue(args+1) < INT32_MIN ||
            ivalue(args+1) > INT32_MAX) return fn->f(L);
        int x = (int)ivalue(args+1);
        if (kind == Notify) invokeNative<void>(method,nullptr,&error,self,x);
        else invokeNative(method,&result,&error,self,x,&extra);
        break;
    }
    case GetVector:
        if (n != 1 || !xzlua_vector_id(L)) return fn->f(L);
        invokeNative(method,&value,&error,self);
        break;
    case SetVector:
        if (n != 2 || !ttis_zvec3(args+1) || rttype(args+1) != xzlua_vector_id(L)) return fn->f(L);
        a = {args[1].value_.v2.x,args[1].value_.v2.y,args[1].z_};
        invokeNative<void>(method,nullptr,&error,self,a);
        break;
    case ConstructRecord:
        if (n != 4 || !ttistable(args) || !ttisnumber(args+1) || !ttisnumber(args+2) ||
            !ttisnumber(args+3)) return fn->f(L);
        invokeNative<void>(method,nullptr,&error,&value,(float)nvalue(args+1),
                           (float)nvalue(args+2),(float)nvalue(args+3));
        break;
    case CombineRecords:
        if (n != 2 || !unpack(args,record,&a) || !unpack(args+1,record,&b)) return fn->f(L);
#if defined(_MSC_VER) && defined(_M_X64)
        // The first by-value operand uses the same register as a receiver.
        // Both copies are private even if the Lua operands alias each other.
        invokeVector(method,&a,&b.x,&value.x,&error);
#else
        invokeNative(method,&value,&error,a,b);
#endif
        break;
    case TransformRecord:
        if (n != 2 || !unpack(args+1,record,&a)) return fn->f(L);
        invokeVector(method,self,&a.x,&value.x,&error);
        break;
    case ReadRecord:
        if (n == 1 && xzlua_read_record(L,&plan,self)) return 1;
        return fn->f(L);
    default: return fn->f(L);
    }
    if (error) zlua_rt_raise_pending_exc(L,error);
    xzlua_frame_hit(L,kind);
    if (kind == Notify || kind == SetVector) return 0;
    if (kind == IntOut) {
        lua_pushinteger(L,result);
        lua_pushinteger(L,extra);
        return 2;
    }
    if (record) return pushRecord(L,record,value);
    zlua_push_zvec3(L,xzlua_vector_id(L),value.x,value.y,value.z);
    return 1;
}

// Guarded VM exits for unsupported signatures.
void zlua_rt_call_ctor_f3(lua_State *L, const void *, const void *, float, float, float, float *, float *, float *) {
    luaL_error(L, "unregistered vector constructor");
}
extern "C" void *xzlua_text_arg(const void *, const TString *);
static int callText(const void *context, const void *m, void *self, const void *text, int *out, void **error) {
    try {
        void *arg = xzlua_text_arg(context,static_cast<const TString *>(text));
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

int32_t zlua_rt_call_inst_str_r4(lua_State *L, const void *context, const void *m, void *self, const void *key) {
    int out;
    void *error = nullptr;
    ++cachedCalls;
    if (callText(context,m,self,key,&out,&error)) zlua_rt_raise_pending_exc(L,error);
    return out;
}
int zlua_jit_tramp_inst_str_r4(const void *context, const void *m, void *self, const void *key, int *out, void **error) {
    ++compiledCalls;
    return callText(context,m,self,key,out,error);
}
int zlua_jit_tramp_event(lua_State *L, const void *fn, const void *method, void *self,
                         const void *callback, void *context, void **error) {
    auto *closure = static_cast<const CClosure *>(fn);
    auto hint = reinterpret_cast<intptr_t>(context);
    if (!self || !hint || closure->xzMethod != method) return ZLUA_TRAMP_MISS;
    int sign = hint > 0 ? 1 : -1;
    int code = dispatchEvent(L,closure,(int)(sign*hint-1),self,sign,static_cast<const TValue *>(callback),error);
    if (code == ZLUA_TRAMP_OK) { ++compiledCalls; xzlua_compiled_event(L); }
    return code;
}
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

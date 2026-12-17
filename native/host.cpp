// xLua holds the only managed object registry. Never apply ZLua's object
// offsets to an xLua userdata. Layout-backed ICs are supplied by layout.cpp.
#include <atomic>
#include <cstring>
#include <tuple>
#include <type_traits>
#include <utility>
#include "platform.h"
#include "bridge.h"

static thread_local unsigned long long entries, cachedCalls, compiledCalls;
static thread_local char message[2048];
void xzlua_record_entry() { ++entries; }

// In-DSO IL2CPP C-ABI exception trampoline supplied by XZLuaIl2CppGuard.cpp
// (compiled directly into GameAssembly / libil2cpp) so C++ exceptions never
// unwind into libxlua.so's separate libc++abi / libsupc++ runtime.
using XZLuaIl2CppPCall = int (*)(void (*)(void *), void *, void **);
static std::atomic<XZLuaIl2CppPCall> g_il2cpp_pcall{nullptr};

extern "C" {
LUA_API void xzlua_set_il2cpp_pcall(void *fn) {
    g_il2cpp_pcall.store(reinterpret_cast<XZLuaIl2CppPCall>(fn), std::memory_order_release);
}
}

extern "C" int xzlua_has_il2cpp_pcall() {
    return g_il2cpp_pcall.load(std::memory_order_acquire) != nullptr ? 1 : 0;
}

// Win64 Unity 2022.3 uses a trailing MethodInfo* on generated calls. The
// first managed invocation supplies the exact member. Never search by name.
namespace {
using Vec3 = XZVector;
using FormatException = void (*)(const void *, char *, int);
}
struct Il2CppException;
#if defined(_WIN32)
struct Il2CppExceptionWrapper { Il2CppException *ex; };
#else
struct __attribute__((visibility("default"))) Il2CppExceptionWrapper { Il2CppException *ex; };
#endif

static void formatFailure(Il2CppException *exception) {
    static const XZRuntimeModule mod;
    static auto format = mod.resolve<FormatException>("il2cpp_format_exception");
    static auto formatStack = mod.resolve<FormatException>("il2cpp_format_stack_trace");
    if (exception && format) {
        char excBuf[1024]{};
        format(exception, excBuf, sizeof(excBuf));
        excBuf[sizeof(excBuf) - 1] = 0;
        char stackBuf[896]{};
        if (formatStack) {
            formatStack(exception, stackBuf, sizeof(stackBuf));
            stackBuf[sizeof(stackBuf) - 1] = 0;
        }
        static const char kPrefix[] = "c# exception:";
        static const char kStackSep[] = ",stack:";
        size_t pos = 0;
        auto append = [&](const char *s) {
            if (!s) return;
            while (*s && pos + 1 < sizeof(message)) message[pos++] = *s++;
        };
        append(kPrefix);
        append(excBuf);
        if (stackBuf[0]) {
            append(kStackSep);
            append(stackBuf);
        }
        message[pos] = 0;
    } else {
        xz_copy_str(message, sizeof(message), "c# exception:IL2CPP method raised an exception");
    }
}

#if defined(_MSC_VER)
#define XZ_NOINLINE __declspec(noinline)
#else
#define XZ_NOINLINE __attribute__((noinline))
#endif

static XZ_NOINLINE int runLocalFallbackIl2Cpp(void (*thunk)(void *), void *ctx, void **error, const char *fallbackMsg) {
    try {
        thunk(ctx);
        return ZLUA_TRAMP_OK;
    } catch (const Il2CppExceptionWrapper &e) {
        formatFailure(e.ex);
    } catch (...) {
        xz_copy_str(message, sizeof(message), fallbackMsg);
    }
    if (error) *error = message;
    return ZLUA_TRAMP_EXCEPTION;
}

// Single protected execution boundary for ALL IL2CPP calls.
// When g_il2cpp_pcall is registered (all UPM IL2CPP builds via XZLuaIl2CppGuard.cpp),
// `thunk` and all callers have zero try/catch and zero .gcc_except_table entries, so
// Itanium/SEH unwind walks directly into xzlua_il2cpp_pcall inside the throwing DSO
// without touching libxlua.so's personality routine or TLS __cxa_eh_globals.
static inline int runProtectedIl2Cpp(void (*thunk)(void *), void *ctx, void **error, const char *fallbackMsg) {
    if (auto pcall = g_il2cpp_pcall.load(std::memory_order_acquire)) {
        void *rawEx = nullptr;
        int rc = pcall(thunk, ctx, &rawEx);
        if (rc == 0) return ZLUA_TRAMP_OK;
        if (rc == 1 && rawEx) formatFailure(static_cast<Il2CppException *>(rawEx));
        else xz_copy_str(message, sizeof(message), fallbackMsg);
        if (error) *error = message;
        return ZLUA_TRAMP_EXCEPTION;
    }
    return runLocalFallbackIl2Cpp(thunk, ctx, error, fallbackMsg);
}

template<class R, class Call, class Tuple, size_t... I>
static inline void invokeCtx(Call fn, const void *method, R *out, Tuple &args, std::index_sequence<I...>) {
    if constexpr (std::is_void_v<R>) fn(std::get<I>(args)..., method);
    else *out = fn(std::get<I>(args)..., method);
}

// Both VM paths use the same invocation and exception boundary. An error
// after entry may only be propagated, never classified as a cache miss.
template<class R, class... Args>
static inline int invokeNative(const void *method, R *out, void **error, Args... args) {
    using Call = R (*)(Args..., const void *);
    Call entry;
    memcpy(&entry, method, sizeof(entry));
    struct Ctx {
        Call fn;
        const void *method;
        R *out;
        std::tuple<Args...> args;
    };
    Ctx ctx{entry, method, out, std::tuple<Args...>(args...)};
    return runProtectedIl2Cpp(
        [](void *p) {
            auto *c = static_cast<Ctx *>(p);
            invokeCtx<R>(c->fn, c->method, c->out, c->args, std::index_sequence_for<Args...>{});
        },
        &ctx, error, "c# exception:IL2CPP method failed");
}

template<class R, class... Args>
static inline R interpreted(lua_State *L, const void *method, Args... args) {
    ++cachedCalls;
    R result{};
    void *error = nullptr;
    if (invokeNative(method,&result,&error,args...)) zlua_rt_raise_pending_exc(L,error);
    return result;
}

extern "C" int32_t zlua_rt_call_inst_i4_i4_r4(lua_State *L,const void *,const void *m,void *self,int a,int b) {
    return interpreted<int>(L,m,self,a,b);
}
extern "C" int32_t zlua_rt_call_inst_i4_r4(lua_State *L,const void *,const void *m,void *self,int a) {
    return interpreted<int>(L,m,self,a);
}
extern "C" int32_t zlua_rt_call_inst_obj_r4(lua_State *L,const void *,const void *m,void *self,void *arg) {
    return interpreted<int>(L,m,self,arg);
}
// MSVC x64 passes a twelve-byte aggregate by address, with the hidden
// result buffer first. Copy caller inputs to a stack-local buffer so a callee
// mutating its value parameter can never alias or clobber a const caller buffer.
// AAPCS64 and SysV AMD64 pass homogeneous float3 (Vector3/Vec3) in SIMD
// registers (s0-s2 / xmm0-xmm1), while homogeneous 3x int32 uses GPRs.
static inline int invokeVector(const void *m, void *self, const float *input, float *out, void **error) {
#if defined(_MSC_VER) && defined(_M_X64)
    static_assert(sizeof(Vec3) == 3*sizeof(float));
    Vec3 argCopy{input[0], input[1], input[2]};
    void *returned;
    return invokeNative(m,&returned,error,out,self,&argCopy);
#else
    Vec3 value;
    int status = invokeNative(m,&value,error,self,Vec3{input[0],input[1],input[2]});
    if (status == ZLUA_TRAMP_OK) memcpy(out,&value,sizeof(value));
    return status;
#endif
}

static inline int invokePod12(const void *m, void *self, const void *input, void *out, void **error) {
#if defined(_MSC_VER) && defined(_M_X64)
    static_assert(sizeof(XZPod12) == 12);
    XZPod12 argCopy;
    memcpy(&argCopy,input,sizeof(argCopy));
    void *returned;
    return invokeNative(m,&returned,error,out,self,&argCopy);
#else
    XZPod12 argVal, resVal;
    memcpy(&argVal,input,sizeof(argVal));
    int status = invokeNative(m,&resVal,error,self,argVal);
    if (status == ZLUA_TRAMP_OK) memcpy(out,&resVal,sizeof(resVal));
    return status;
#endif
}

static inline int invokeCombineRecord(const XZRecord *record, const void *m,
                                      const Vec3 &a, const Vec3 &b, Vec3 *out, void **error) {
#if defined(_MSC_VER) && defined(_M_X64)
    (void)record;
    Vec3 aCopy = a;
    Vec3 bCopy = b;
    void *returned;
    return invokeNative(m,&returned,error,out,&aCopy,&bCopy);
#else
    if (record && record->abi == XZ_ABI_FLOAT3) {
        return invokeNative(m,out,error,a,b);
    }
    XZPod12 pa, pb, pr;
    memcpy(&pa,&a,sizeof(pa));
    memcpy(&pb,&b,sizeof(pb));
    int status = invokeNative(m,&pr,error,pa,pb);
    if (status == ZLUA_TRAMP_OK) memcpy(out,&pr,sizeof(pr));
    return status;
#endif
}

extern "C" int xzlua_probe_invoke(const void *addMethod, const void *vecMethod,
                                  const void *pod12Method, const void *throwMethod,
                                  void *sentinelObj, uint32_t *outMask) {
    uint32_t mask = 0;
    void *err = nullptr;
    if (addMethod) {
        const void *entry = nullptr;
        memcpy(&entry, addMethod, sizeof(entry));
        int sum = 0;
        if (entry && invokeNative(addMethod, &sum, &err, 19, 23) == ZLUA_TRAMP_OK && sum == 42)
            mask |= 0x10u;
    }
    if (vecMethod && sentinelObj) {
        const void *entry = nullptr;
        memcpy(&entry, vecMethod, sizeof(entry));
        const float inV[3] = { 1.0f, 2.0f, 3.0f };
        float outV[3] = { 0.0f, 0.0f, 0.0f };
        err = nullptr;
        if (entry && invokeVector(vecMethod, sentinelObj, inV, outV, &err) == ZLUA_TRAMP_OK &&
            outV[0] == 2.0f && outV[1] == 4.0f && outV[2] == 6.0f)
            mask |= 0x20u;
    }
    if (pod12Method && sentinelObj) {
        const void *entry = nullptr;
        memcpy(&entry, pod12Method, sizeof(entry));
        const XZPod12 inP = { 3, 5, 7 };
        XZPod12 outP = { 0, 0, 0 };
        err = nullptr;
        if (entry && invokePod12(pod12Method, sentinelObj, &inP, &outP, &err) == ZLUA_TRAMP_OK &&
            outP.a == 4 && outP.b == 7 && outP.c == 10)
            mask |= 0x40u;
    }
    // Verify cross-DSO C++ exception unwinding, Il2CppExceptionWrapper RTTI match,
    // and il2cpp_format_exception formatting before enabling any native fast path.
    if (throwMethod) {
        const void *entry = nullptr;
        memcpy(&entry, throwMethod, sizeof(entry));
        err = nullptr;
        if (entry && invokeNative<void>(throwMethod, nullptr, &err) == ZLUA_TRAMP_EXCEPTION &&
            err && std::strstr(static_cast<const char *>(err), "XZLUA_PROBE_EXC") != nullptr)
            mask |= 0x200u;
    }
    if (outMask) *outMask |= mask;
    return ((mask & 0x270u) == 0x270u) ? 1 : 0;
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
static int dispatchEvent(lua_State *L, const XZBound *fn, int index, void *expected,
                         int sign, const TValue *cb, void **error) {
    if (fn->xzKind != EventAccess || xzlua_fixed_slot(xzlua_source(fn)) != fn->xzSlot) return ZLUA_TRAMP_MISS;
    int id = bridgeRef(L,cb);
    if (!id) return ZLUA_TRAMP_MISS;
    auto *plan = static_cast<const XZFrame *>(fn->xzMethod);
    int handled = 0;
    if (invokeNative(plan->method,&handled,error,G(L),fn->xzSlot,index,sign*id,expected))
        return ZLUA_TRAMP_EXCEPTION;
    if (!handled) return ZLUA_TRAMP_MISS;
    xzlua_frame_hit(L,EventAccess);
    return ZLUA_TRAMP_OK;
}

LUA_API void xzlua_set_error(const char *text) {
    xz_copy_str(message, sizeof(message), text ? text : "managed exception");
}

LUA_API int xzlua_bind(lua_State *L, int slot, XZScalar invoke) {
    if (L->top <= L->ci->func + 1 || !ttisCclosure(L->top - 1) || slot < 0)
        return 0;
    if (invoke && xzlua_codecs_invalidated(L)) invoke = nullptr;
#ifdef XZ_STANDARD
    if (!invoke) return xzlua_defer(L,clCvalue(L->top-1),slot);
#endif
    auto *c = xzlua_bind_plan(L,clCvalue(L->top-1));
    if (!c || c->xzSlot >= 0 || xzlua_fixed_slot(xzlua_source(c)) != slot) return 0;
#ifndef XZ_STANDARD
    if (c->zlua_ic_cached) return 0;
#endif
    c->xzSlot = slot;
    c->xzInvoke = invoke;
    return 1;
}

// A delayed plan may only activate its own still-intact closure. The top
// of the current stack now holds arguments, not the closure being registered.
LUA_API void xzlua_enable_scalar(lua_State *L, int slot, XZScalar invoke) {
    if (xzlua_codecs_invalidated(L) || !ttisCclosure(L->ci->func)) return;
    auto *c = xzlua_registered(L,clCvalue(L->ci->func),slot);
    if (c && slot >= 0 && c->xzSlot == slot && !c->xzMethod) c->xzInvoke = invoke;
}

#ifndef XZ_STANDARD
int xzlua_method_ic(lua_State *, const CClosure *, int, const TValue *, ZLuaICSlot *);
int xzlua_constructor_ic(lua_State *, const void *, int, const void *, ZLuaICSlot *);
int zlua_rt_populate_call_ic(lua_State *L, const void *fn, int n, const void *args, ZLuaICSlot *slot) {
    if (xzlua_codecs_invalidated(L)) return 0;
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

#endif

static int invoke(const void *state, const void *closure, int a, int b, int *result) {
    // A resolved static target carries only MethodInfo. The managed
    // fallback still owns its state and xLua callback slot.
    if (!state) {
        void *error = nullptr;
        return invokeNative(closure,result,&error,a,b);
    }
    auto *c = static_cast<const XZBound *>(closure);
    return c->xzInvoke((lua_State *)state, c->xzSlot, a, b, result);
}

int32_t zlua_rt_call_static_i4_i4_r4(lua_State *L, const void *state, const void *fn, int a, int b) {
    ++cachedCalls;
    int result = 0;
    if (invoke(state, fn, a, b, &result)) {
        char copy[sizeof(message)];
        xz_copy_str(copy, sizeof(copy), message);
        return luaL_error(L, "%s", copy);
    }
    return result;
}

int zlua_jit_tramp_static_i4_i4_r4(const void *state, const void *fn, int a, int b, int *result, void **error) {
    ++compiledCalls;
    if (!invoke(state, fn, a, b, result)) return 0;
    *error = message;
    return 1; // business code ran, never replay
}

void zlua_rt_raise_pending_exc(lua_State *L, void *error) {
    char copy[sizeof(message)];
    xz_copy_str(copy, sizeof(copy), error == message ? message : "unexpected managed exception");
    luaL_error(L, "%s", copy);
}
}

#include "records.h"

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

// Conversion is shared by the protected call frame, interpreter and JIT.
// Invalid encodings, nil and large inputs must reach the managed reader.
// Routed through runProtectedIl2Cpp so IL2CPP OOM exceptions never unwind across DSOs.
static void *convertText(const void *context, const TString *text, void **error) {
    struct Ctx {
        const void *context;
        const TString *text;
        void *result;
    } ctx{context, text, nullptr};
    auto thunk = [](void *raw) {
        auto *c = static_cast<Ctx *>(raw);
        c->result = xzlua_text_arg(c->context, c->text);
    };
    if (runProtectedIl2Cpp(thunk, &ctx, error, "CLR string conversion failed"))
        return nullptr;
    if (ctx.result) return ctx.result;
    xz_copy_str(message, sizeof(message), "could not create CLR string");
    *error = message;
    return nullptr;
}

extern "C" XZTextCache *xzlua_arguments(lua_State *);
extern "C" void *xzlua_read_argument(lua_State *L, const TValue *input) {
    if (!ttisstring(input)) return nullptr;
    auto *cache = xzlua_arguments(L);
    if (!cache) return nullptr;
    const auto *text = tsvalue(input);
    if (void *arg = cache->lookup(text)) return arg;
    if (!xzlua_valid_text(text)) return nullptr;
    void *error = nullptr;
    auto *value = convertText(cache,text,&error);
    if (error) zlua_rt_raise_pending_exc(L,error);
    return value;
}

static int callText(const void *context, const void *m, void *self, const void *text, int *out, void **error) {
    void *arg = convertText(context,static_cast<const TString *>(text),error);
    return arg ? invokeNative(m,out,error,self,arg) : ZLUA_TRAMP_EXCEPTION;
}

static int executeRoute(lua_State *L, const XZBound *fn) {
    const TValue *args = L->ci->func + 1;
    const int n = int(L->top-args);
    const XZRoute *route = static_cast<const XZRoute *>(fn->xzMethod);
    bool text = n > 1 && ttisstring(args+1);
    while (route && (route->count != n || !!route->element != text)) route=route->next;
    if (!route || !xzlua_route_args(args,n,text)) return fn->f(L);
    void *self = xzlua_receiver(args,route->owner);
    if (!self) return fn->f(L);
    auto *m = route->method;
    int result;
    void *error = nullptr;
    if (text) {
        auto *input = xzlua_read_argument(L,args+1);
        if (!input) return fn->f(L);
        struct ArrayCtx {
            void *element;
            const TValue *args;
            int count;
            void *result;
        } actx{route->element, args + 3, n - 3, nullptr};
        auto arrayThunk = [](void *raw) {
            auto *c = static_cast<ArrayCtx *>(raw);
            c->result = xzlua_argument_array(c->element, c->args, c->count);
        };
        runProtectedIl2Cpp(arrayThunk, &actx, &error, "managed array allocation failed");
        void *array = actx.result;
        if (!array) {
            char copy[sizeof(message)];
            xz_copy_str(copy, sizeof(copy), error ? static_cast<const char *>(error) : "managed array allocation failed");
            return luaL_error(L, "%s", copy);
        }
        invokeNative(m,&result,&error,self,input,(int)ivalue(args+2),array);
    } else {
        const int a = n > 1 ? int(ivalue(args+1)) : route->fallback;
        const int b = n > 2 ? int(ivalue(args+2)) : route->fallback;
        const int c = n > 3 ? int(ivalue(args+3)) : route->fallback;
        switch (route->arity) {
            case 1: invokeNative(m,&result,&error,self,a); break;
            case 2: invokeNative(m,&result,&error,self,a,b); break;
            case 3: invokeNative(m,&result,&error,self,a,b,c); break;
            default: return fn->f(L);
        }
    }
    if (error) zlua_rt_raise_pending_exc(L,error);
    xzlua_frame_hit(L,SelectedRoute);
    lua_pushinteger(L,result);
    return 1;
}


extern "C" int xzlua_invoke_ctor(const void *method, void *self, void **error) {
    return invokeNative<void>(method, nullptr, error, self);
}

// Unified IL2CPP exception boundaries for runtime calls that can throw
// Il2CppExceptionWrapper (static constructors, object allocation, type objects).
extern "C" int xzlua_il2cpp_class_init(void (*classInit)(void *), void *klass, void **error) {
    if (!classInit || !klass) return ZLUA_TRAMP_OK;
    struct Ctx { void (*fn)(void *); void *klass; } ctx{classInit, klass};
    return runProtectedIl2Cpp(
        [](void *p) { auto *c = static_cast<Ctx *>(p); c->fn(c->klass); },
        &ctx, error, "c# exception:IL2CPP static constructor failed");
}

extern "C" void *xzlua_il2cpp_object_new(void *(*objectNew)(void *), void *klass, void **error) {
    if (!objectNew || !klass) {
        xz_copy_str(message, sizeof(message), "c# exception:IL2CPP object allocation unavailable");
        if (error) *error = message;
        return nullptr;
    }
    struct Ctx { void *(*fn)(void *); void *klass; void *result; } ctx{objectNew, klass, nullptr};
    if (runProtectedIl2Cpp(
            [](void *p) { auto *c = static_cast<Ctx *>(p); c->result = c->fn(c->klass); },
            &ctx, error, "c# exception:IL2CPP object allocation failed") != ZLUA_TRAMP_OK)
        return nullptr;
    if (ctx.result) return ctx.result;
    xz_copy_str(message, sizeof(message), "c# exception:IL2CPP object allocation returned null");
    if (error) *error = message;
    return nullptr;
}

extern "C" void *xzlua_il2cpp_type_object(void *(*typeObject)(const void *), const void *il2cppType, void **error) {
    if (!typeObject || !il2cppType) return nullptr;
    struct Ctx { void *(*fn)(const void *); const void *type; void *result; } ctx{typeObject, il2cppType, nullptr};
    if (runProtectedIl2Cpp(
            [](void *p) { auto *c = static_cast<Ctx *>(p); c->result = c->fn(c->type); },
            &ctx, error, "c# exception:IL2CPP type materialization failed") != ZLUA_TRAMP_OK)
        return nullptr;
    return ctx.result;
}

// Guard the entire frame before entering managed code. The first call
// returns an error to its managed caller, never longjmps through P/Invoke.
extern "C" int xzlua_invoke_action(lua_State *L, int kind, const void *method,
                                   const void *owner, void **error) {
    const auto *args = L->ci->func+1;
    if (L->top-args != (kind == NotifyEmpty ? 1 : 2)) return ZLUA_TRAMP_MISS;
    void *self = xzlua_receiver(args,owner);
    if (!self) return ZLUA_TRAMP_MISS;
    if (kind == NotifyEmpty) return invokeNative<void>(method,nullptr,error,self);
    const auto *value = args+1;
    if (kind == Notify && xzlua_i32(value))
        return invokeNative<void>(method,nullptr,error,self,int(ivalue(value)));
    if (kind == NotifySingle && ttisnumber(value))
        return invokeNative<void>(method,nullptr,error,self,float(nvalue(value)));
    if (kind == NotifyDouble && ttisnumber(value))
        return invokeNative<void>(method,nullptr,error,self,double(nvalue(value)));
    return ZLUA_TRAMP_MISS;
}

extern "C" int xzlua_execute_frame(lua_State *L, const XZBound *fn) {
    if (xzlua_codecs_invalidated(L)) return fn->f(L);
    if (fn->xzKind == SelectedRoute) return executeRoute(L,fn);
    const auto &plan = *static_cast<const XZFrame *>(fn->xzMethod);
    const auto *args = L->ci->func+1;
    const auto n = L->top-args;
    const int kind = fn->xzKind;
    const auto *record = plan.record;
    const auto *method = plan.method;
    if (kind == Notify || (kind >= NotifySingle && kind <= NotifyEmpty)) {
        void *error = nullptr;
        int status = xzlua_invoke_action(L,kind,method,plan.owner,&error);
        if (status == ZLUA_TRAMP_MISS) return fn->f(L);
        if (status != ZLUA_TRAMP_OK) zlua_rt_raise_pending_exc(L,error);
        xzlua_frame_hit(L,kind);
        return 0;
    }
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
    alignas(16) Vec3 a{};
    alignas(16) Vec3 b{};
    alignas(16) Vec3 value{};
    void *error = nullptr;
    // No fallback after entry. Reentrant calls can relocate the Lua stack,
    // so all inputs are copied before entry and all outputs use the new top.
    switch (kind) {
    case IntegerOrText:
    case TextInteger: {
        const bool setter = kind == TextInteger;
        if (n != (setter ? 3 : 2)) return fn->f(L);
        if (!setter && xzlua_i32(args+1)) {
            invokeNative(method,&result,&error,self,(int)ivalue(args+1));
            break;
        }
        if (setter && !xzlua_i32(args+2)) return fn->f(L);
        void *arg = xzlua_read_argument(L,args+1);
        if (!arg) return fn->f(L);
        if (setter) invokeNative<void>(method,nullptr,&error,self,arg,(int)ivalue(args+2));
        else invokeNative(plan.textMethod,&result,&error,self,arg);
        break;
    }
    case IntOut: {
        if (n != 2 || !xzlua_i32(args+1)) return fn->f(L);
        int x = (int)ivalue(args+1);
        invokeNative(method,&result,&error,self,x,&extra);
        break;
    }
    case GetVector:
        if (n != 1 || (!record && !xzlua_vector_id(L))) return fn->f(L);
        invokeNative(method,&value,&error,self);
        break;
    case SetVector:
        if (n != 2) return fn->f(L);
        if (record) {
            if (!unpack(args+1,record,&a)) return fn->f(L);
        } else {
#if ZLUA_VM_INLINE_VEC
            if (!ttis_zvec3(args+1) || rttype(args+1) != xzlua_vector_id(L)) return fn->f(L);
            a = {args[1].value_.v2.x,args[1].value_.v2.y,args[1].z_};
#else
            return fn->f(L);
#endif
        }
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
        invokeCombineRecord(record,method,a,b,&value,&error);
        break;
    case TransformRecord:
        if (n != 2 || !unpack(args+1,record,&a)) return fn->f(L);
        if (record && record->abi == XZ_ABI_FLOAT3)
            invokeVector(method,self,&a.x,&value.x,&error);
        else
            invokePod12(method,self,&a,&value,&error);
        break;
    case ReadRecord:
        if (n == 1 && xzlua_read_record(L,&plan,self)) return 1;
        return fn->f(L);
    default: return fn->f(L);
    }
    if (error) zlua_rt_raise_pending_exc(L,error);
    xzlua_frame_hit(L,kind);
    if (kind == SetVector || kind == TextInteger) return 0;
    if (kind == IntegerOrText) { lua_pushinteger(L,result); return 1; }
    if (kind == IntOut) {
        lua_pushinteger(L,result);
        lua_pushinteger(L,extra);
        return 2;
    }
    if (record) return pushRecord(L,record,value);
#if ZLUA_VM_INLINE_VEC
    zlua_push_zvec3(L,xzlua_vector_id(L),value.x,value.y,value.z);
    return 1;
#else
    return luaL_error(L,"unavailable vector result");
#endif
}

#ifndef XZ_STANDARD
extern "C" int xzlua_frame_call(lua_State *L) {
    auto *fn = clCvalue(L->ci->func);
    return fn->xzKind >= XZ_FRAME_CALL ? xzlua_execute_frame(L,fn) : xzlua_execute_method(L,fn);
}
#endif

extern "C" int32_t zlua_rt_call_inst_str_r4(lua_State *L, const void *context, const void *m, void *self, const void *key) {
    int out = 0;
    void *error = nullptr;
    ++cachedCalls;
    if (callText(context,m,self,key,&out,&error)) zlua_rt_raise_pending_exc(L,error);
    return out;
}
int zlua_jit_tramp_inst_str_r4(const void *context, const void *m, void *self, const void *key, int *out, void **error) {
    ++compiledCalls;
    return callText(context,m,self,key,out,error);
}
#ifndef XZ_STANDARD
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
#endif

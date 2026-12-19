// Compiled directly into Unity's IL2CPP binary (GameAssembly / libil2cpp) via
// Unity PluginImporter (defineConstraints: ENABLE_IL2CPP) so C++ exception
// catching executes INSIDE the throwing DSO with the exact same libc++abi /
// libsupc++ / VCRUNTIME EH runtime, TLS __cxa_eh_globals, and COMDAT-merged
// _ZTI22Il2CppExceptionWrapper (zero cross-DSO C++ exception unwinding!).

#if defined(__has_include)
#  if __has_include("il2cpp-object-internals.h")
#    include "il2cpp-object-internals.h"
#    define XZLUA_HAS_IL2CPP_OBJECT_INTERNALS 1
#  endif
#endif

#ifndef XZLUA_HAS_IL2CPP_OBJECT_INTERNALS
struct Il2CppException;
struct Il2CppExceptionWrapper {
    Il2CppException *ex;
};
#endif

typedef void (*XZLuaProtectedFn)(void *ctx);

extern "C" int xzlua_il2cpp_pcall(XZLuaProtectedFn fn, void *ctx, void **outException) {
    if (outException) *outException = nullptr;
    try {
        fn(ctx);
        return 0;
    } catch (const Il2CppExceptionWrapper &e) {
        if (outException) *outException = e.ex;
        return 1;
    } catch (...) {
        return 2;
    }
}

// Exposed to C# via [DllImport("__Internal")] so ScalarHost hands the exact
// function pointer directly to xlua.dll / libxlua.so during ProbeNativeAbi(),
// working even when dlsym(RTLD_DEFAULT) is unavailable or symbols are hidden.
extern "C" void *xzlua_il2cpp_get_pcall(void) {
    return reinterpret_cast<void *>(&xzlua_il2cpp_pcall);
}

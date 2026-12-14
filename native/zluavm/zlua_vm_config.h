/* ZLuaVM build configuration (overwritten by ZLua LocalInstaller from Settings). */
#ifndef zlua_vm_config_h
#define zlua_vm_config_h

#if !defined(ZLUA_VM_INLINE_VEC)
#define ZLUA_VM_INLINE_VEC 1
#endif

#if !defined(ZLUA_VM_NATIVE_JIT)
#define ZLUA_VM_NATIVE_JIT 1
#endif

/* Both Inline Vec and Native JIT require ZLUA_FAST_METATABLE == 1. */
#if defined(ZLUA_FAST_METATABLE) && !ZLUA_FAST_METATABLE
#undef ZLUA_VM_INLINE_VEC
#define ZLUA_VM_INLINE_VEC 0
#undef ZLUA_VM_NATIVE_JIT
#define ZLUA_VM_NATIVE_JIT 0
#endif

/* Hard platform gate: never compile JIT codegen/W^X symbols on iOS, WebGL, UWP, or consoles. */
#if defined(__EMSCRIPTEN__) || defined(__SWITCH__) || defined(__ORBIS__) || defined(__PROSPERO__) || defined(_GAMING_XBOX) || defined(_XBOX_ONE)
#undef ZLUA_VM_NATIVE_JIT
#define ZLUA_VM_NATIVE_JIT 0
#elif defined(WINAPI_FAMILY)
#include <winapifamily.h>
#if !WINAPI_FAMILY_PARTITION(WINAPI_PARTITION_DESKTOP)
#undef ZLUA_VM_NATIVE_JIT
#define ZLUA_VM_NATIVE_JIT 0
#endif
#elif defined(__APPLE__)
#include <TargetConditionals.h>
#if TARGET_OS_IPHONE
#undef ZLUA_VM_NATIVE_JIT
#define ZLUA_VM_NATIVE_JIT 0
#endif
#endif

#endif

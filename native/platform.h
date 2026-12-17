#pragma once
#include <cstddef>
#include <cstdint>
#include <cstring>

#if defined(__APPLE__)
#include <TargetConditionals.h>
#endif

// Hard W^X JIT compile-time guard: never allow JIT codegen on consoles, WebGL, or Apple mobile.
#if defined(ZLUA_VM_NATIVE_JIT) && ZLUA_VM_NATIVE_JIT
#if (defined(__APPLE__) && (TARGET_OS_IPHONE || TARGET_OS_TV)) || \
    defined(__PROSPERO__) || defined(__ORBIS__) || defined(__SWITCH__) || \
    defined(__EMSCRIPTEN__) || defined(_GAMING_XBOX) || defined(_XBOX_ONE)
#error "Target platform forbids runtime JIT (W^X); build with ZLUA_VM_NATIVE_JIT=0"
#endif
#endif

#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#elif defined(__PROSPERO__)
#if defined(XZLUA_PS5_USE_PRX) && XZLUA_PS5_USE_PRX
#include <kernel.h>
#include <mutex>
#endif
#else
#include <dlfcn.h>
#endif

#if defined(_MSC_VER)
#define XZ_FORCEINLINE __forceinline
#define XZ_NOINLINE __declspec(noinline)
#else
#define XZ_FORCEINLINE inline __attribute__((always_inline))
#define XZ_NOINLINE __attribute__((noinline))
#endif

#if defined(_WIN32)
#define XZ_EXPORT __declspec(dllexport)
#elif defined(XZLUA_STATIC_LIB)
#define XZ_EXPORT
#else
#define XZ_EXPORT __attribute__((visibility("default")))
#endif

// Optional host-supplied symbol resolver (primarily for statically linked consoles such as PS5).
using XZSymbolResolver = void *(*)(const char *name);

extern "C" {
XZ_EXPORT void xzlua_set_symbol_resolver(XZSymbolResolver resolver);
XZSymbolResolver xzlua_get_symbol_resolver();
}

#if defined(__PROSPERO__) && defined(XZLUA_STATIC_IL2CPP) && XZLUA_STATIC_IL2CPP
// Direct static IL2CPP symbol table for PS5 when libxlua.a links into the same
// executable image as Unity's libil2cpp. Deliberately omits mono_gc_register_root
// so linking succeeds even if stripped; NativeObjectStore degrades cleanly to
// il2cpp_gc_alloc_fixed or the managed slot pool.
extern "C" {
void *il2cpp_gchandle_get_target(uint32_t);
void *il2cpp_string_new_len(const char *, uint32_t);
void il2cpp_gc_wbarrier_set_field(void *, void **, void *);
uint32_t il2cpp_gchandle_new(void *, bool);
void il2cpp_gchandle_free(uint32_t);
void *il2cpp_array_new(void *, uintptr_t);
void *il2cpp_method_get_from_reflection(const void *);
void *il2cpp_method_get_declaring_type(const void *);
void *il2cpp_class_from_system_type(const void *);
void *il2cpp_object_get_class(const void *);
void *il2cpp_field_get_parent(const void *);
void *il2cpp_class_get_static_field_data(const void *);
void *il2cpp_class_get_field_from_name(void *, const char *);
size_t il2cpp_field_get_offset(void *);
int il2cpp_field_get_flags(void *);
int il2cpp_class_instance_size(void *);
int il2cpp_array_element_size(void *);
int il2cpp_class_value_size(void *, uint32_t *);
uint32_t il2cpp_offset_of_array_length_in_array_object_header();
uint32_t il2cpp_array_object_header_size();
void *il2cpp_gc_alloc_fixed(size_t);
void il2cpp_gc_free_fixed(void *);
void *il2cpp_domain_get();
const void **il2cpp_domain_get_assemblies(const void *, size_t *);
const void *il2cpp_assembly_get_image(const void *);
const char *il2cpp_image_get_name(const void *);
void *il2cpp_class_from_name(const void *, const char *, const char *);
const void *il2cpp_class_get_type(void *);
void *il2cpp_type_get_object(const void *);
void *il2cpp_class_from_type(const void *);
const char *il2cpp_class_get_name(void *);
const char *il2cpp_class_get_namespace(void *);
int il2cpp_class_get_flags(const void *);
void *il2cpp_class_get_parent(void *);
bool il2cpp_class_is_valuetype(const void *);
bool il2cpp_class_is_subclass_of(void *, void *, bool);
bool il2cpp_class_is_generic(const void *);
bool il2cpp_class_is_inflated(const void *);
void *il2cpp_class_get_nested_types(void *, void **);
void *il2cpp_class_get_interfaces(void *, void **);
void *il2cpp_class_get_properties(void *, void **);
void *il2cpp_class_get_methods(void *, void **);
void *il2cpp_class_get_method_from_name(void *, const char *, int);
void *il2cpp_class_get_fields(void *, void **);
void *il2cpp_class_get_events(void *, void **);
const char *il2cpp_method_get_name(const void *);
uint32_t il2cpp_method_get_flags(const void *, uint32_t *);
bool il2cpp_method_is_generic(const void *);
uint32_t il2cpp_method_get_param_count(const void *);
const void *il2cpp_method_get_param(const void *, uint32_t);
const void *il2cpp_method_get_return_type(const void *);
const char *il2cpp_field_get_name(void *);
const void *il2cpp_field_get_type(void *);
int il2cpp_type_get_type(const void *);
bool il2cpp_type_is_byref(const void *);
uint32_t il2cpp_type_get_attrs(const void *);
void *il2cpp_object_new(void *);
void il2cpp_runtime_class_init(void *);
void il2cpp_format_exception(const void *, char *, int);
void il2cpp_format_stack_trace(const void *, char *, int);
}

static inline void *xzlua_resolve_static_il2cpp(const char *name) {
    struct Entry { const char *key; void *fn; };
    static const Entry table[] = {
#define XZ_SYM(s) { #s, reinterpret_cast<void *>(&s) }
        XZ_SYM(il2cpp_gchandle_get_target),
        XZ_SYM(il2cpp_string_new_len),
        XZ_SYM(il2cpp_gc_wbarrier_set_field),
        XZ_SYM(il2cpp_gchandle_new),
        XZ_SYM(il2cpp_gchandle_free),
        XZ_SYM(il2cpp_array_new),
        XZ_SYM(il2cpp_method_get_from_reflection),
        XZ_SYM(il2cpp_method_get_declaring_type),
        XZ_SYM(il2cpp_class_from_system_type),
        XZ_SYM(il2cpp_object_get_class),
        XZ_SYM(il2cpp_field_get_parent),
        XZ_SYM(il2cpp_class_get_static_field_data),
        XZ_SYM(il2cpp_class_get_field_from_name),
        XZ_SYM(il2cpp_field_get_offset),
        XZ_SYM(il2cpp_field_get_flags),
        XZ_SYM(il2cpp_class_instance_size),
        XZ_SYM(il2cpp_array_element_size),
        XZ_SYM(il2cpp_class_value_size),
        XZ_SYM(il2cpp_offset_of_array_length_in_array_object_header),
        XZ_SYM(il2cpp_array_object_header_size),
        XZ_SYM(il2cpp_gc_alloc_fixed),
        XZ_SYM(il2cpp_gc_free_fixed),
        XZ_SYM(il2cpp_domain_get),
        XZ_SYM(il2cpp_domain_get_assemblies),
        XZ_SYM(il2cpp_assembly_get_image),
        XZ_SYM(il2cpp_image_get_name),
        XZ_SYM(il2cpp_class_from_name),
        XZ_SYM(il2cpp_class_get_type),
        XZ_SYM(il2cpp_type_get_object),
        XZ_SYM(il2cpp_class_from_type),
        XZ_SYM(il2cpp_class_get_name),
        XZ_SYM(il2cpp_class_get_namespace),
        XZ_SYM(il2cpp_class_get_flags),
        XZ_SYM(il2cpp_class_get_parent),
        XZ_SYM(il2cpp_class_is_valuetype),
        XZ_SYM(il2cpp_class_is_subclass_of),
        XZ_SYM(il2cpp_class_is_generic),
        XZ_SYM(il2cpp_class_is_inflated),
        XZ_SYM(il2cpp_class_get_nested_types),
        XZ_SYM(il2cpp_class_get_interfaces),
        XZ_SYM(il2cpp_class_get_properties),
        XZ_SYM(il2cpp_class_get_methods),
        XZ_SYM(il2cpp_class_get_method_from_name),
        XZ_SYM(il2cpp_class_get_fields),
        XZ_SYM(il2cpp_class_get_events),
        XZ_SYM(il2cpp_method_get_name),
        XZ_SYM(il2cpp_method_get_flags),
        XZ_SYM(il2cpp_method_is_generic),
        XZ_SYM(il2cpp_method_get_param_count),
        XZ_SYM(il2cpp_method_get_param),
        XZ_SYM(il2cpp_method_get_return_type),
        XZ_SYM(il2cpp_field_get_name),
        XZ_SYM(il2cpp_field_get_type),
        XZ_SYM(il2cpp_type_get_type),
        XZ_SYM(il2cpp_type_is_byref),
        XZ_SYM(il2cpp_type_get_attrs),
        XZ_SYM(il2cpp_object_new),
        XZ_SYM(il2cpp_runtime_class_init),
        XZ_SYM(il2cpp_format_exception),
        XZ_SYM(il2cpp_format_stack_trace),
#undef XZ_SYM
    };
    if (!name) return nullptr;
    for (const auto &entry : table) {
        if (std::strcmp(entry.key, name) == 0) return entry.fn;
    }
    return nullptr;
}
#endif

// Portable 64-bit IL2CPP runtime module discovery.
// Win64: GameAssembly.dll; macOS: GameAssembly.dylib / RTLD_DEFAULT;
// Android: libil2cpp.so / RTLD_DEFAULT; iOS: RTLD_DEFAULT;
// PS5 (__PROSPERO__): custom resolver / sceKernelDlsym (PRX) / static IL2CPP table.
struct XZRuntimeModule {
#if defined(_WIN32)
    HMODULE handle = GetModuleHandleW(L"GameAssembly.dll");
    template <class F>
    F resolve(const char *name) const {
        if (auto custom = xzlua_get_symbol_resolver()) {
            if (void *sym = custom(name)) return reinterpret_cast<F>(sym);
        }
        return handle ? reinterpret_cast<F>(GetProcAddress(handle, name)) : nullptr;
    }
#elif defined(__PROSPERO__)
#if defined(XZLUA_PS5_USE_PRX) && XZLUA_PS5_USE_PRX
    mutable SceKernelModule handle = -1;
    mutable std::once_flag prxOnce;
    SceKernelModule ensurePrx() const {
        std::call_once(prxOnce, [this]() {
#ifndef XZLUA_PS5_IL2CPP_PRX
#define XZLUA_PS5_IL2CPP_PRX "GameAssembly.prx"
#endif
            SceKernelModule mod = sceKernelLoadStartModule(XZLUA_PS5_IL2CPP_PRX, 0, nullptr, 0, nullptr, nullptr);
            handle = mod >= 0 ? mod : -1;
        });
        return handle;
    }
#endif
    template <class F>
    F resolve(const char *name) const {
        if (auto custom = xzlua_get_symbol_resolver()) {
            if (void *sym = custom(name)) return reinterpret_cast<F>(sym);
        }
#if defined(XZLUA_STATIC_IL2CPP) && XZLUA_STATIC_IL2CPP
        if (void *sym = xzlua_resolve_static_il2cpp(name)) return reinterpret_cast<F>(sym);
#endif
#if defined(XZLUA_PS5_USE_PRX) && XZLUA_PS5_USE_PRX
        SceKernelModule mod = ensurePrx();
        if (mod >= 0) {
            void *sym = nullptr;
            if (sceKernelDlsym(mod, name, &sym) == 0 && sym) return reinterpret_cast<F>(sym);
        }
#endif
        return nullptr;
    }
#else
    void *handle = open();
    static void *open() {
#if defined(__ANDROID__)
        if (void *h = dlopen("libil2cpp.so", RTLD_NOLOAD | RTLD_LAZY)) return h;
#elif defined(__APPLE__) && !TARGET_OS_IPHONE
        if (void *h = dlopen("GameAssembly.dylib", RTLD_NOLOAD | RTLD_LAZY)) return h;
#elif defined(__linux__) && !defined(__ANDROID__)
        if (void *h = dlopen("GameAssembly.so", RTLD_NOLOAD | RTLD_LAZY)) return h;
#endif
        return RTLD_DEFAULT;
    }
    template <class F>
    F resolve(const char *name) const {
        if (auto custom = xzlua_get_symbol_resolver()) {
            if (void *sym = custom(name)) return reinterpret_cast<F>(sym);
        }
        void *sym = dlsym(handle, name);
        if (!sym && handle != RTLD_DEFAULT) sym = dlsym(RTLD_DEFAULT, name);
        return reinterpret_cast<F>(sym);
    }
#endif
};

static inline void xz_copy_str(char *dst, size_t cap, const char *src) {
    if (!dst || !cap) return;
    if (!src) { dst[0] = '\0'; return; }
    size_t len = std::strlen(src);
    if (len >= cap) len = cap - 1;
    std::memcpy(dst, src, len);
    dst[len] = '\0';
}

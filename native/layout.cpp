// Cross-platform 64-bit xLua adapter (Win64 / macOS / Android ARM64 / iOS ARM64 / PS5).
// Only metadata from the current Unity runtime may describe fields.
// IC reads/writes and JIT guards are shared with the VM interpreter.
#include <cstring>
#include <new>
#include <string>
#include <vector>
#include <type_traits>
#include "platform.h"
#include "bridge.h"
#define ZLUA_VM_FORCEINLINE XZ_FORCEINLINE
#include "elements.h"
#include <deque>
#include <atomic>
#include <mutex>

static std::atomic<XZSymbolResolver> customSymbolResolver{nullptr};

extern "C" XZ_EXPORT void xzlua_set_symbol_resolver(XZSymbolResolver resolver) {
    customSymbolResolver.store(resolver, std::memory_order_release);
}

extern "C" XZSymbolResolver xzlua_get_symbol_resolver() {
    return customSymbolResolver.load(std::memory_order_acquire);
}

TValue *zlua_index2value(lua_State *, int);
static_assert(XZ_OBJECT_MAGIC == ZLUA_UD_OBJ_MAGIC && sizeof(void*) == 8);
static_assert(sizeof(XZObject) == offsetof(XZObject, receiver) + 2 * sizeof(void*));

namespace {
struct Metadata {
    XZRuntimeModule module;
    template<class F> F resolve(const char *name) const {
        return module.resolve<F>(name);
    }
    using Query = void *(*)(const void *);
    using Size = uint32_t (*)();
    auto target(uint32_t id) const { return id && handle ? handle(id) : nullptr; }
    void *(*handle)(uint32_t) =
        resolve<void *(*)(uint32_t)>("il2cpp_gchandle_get_target");
    void *(*text)(const char*,uint32_t) = resolve<decltype(text)>("il2cpp_string_new_len");
    void (*store)(void *,void **,void *) = resolve<decltype(store)>("il2cpp_gc_wbarrier_set_field");
    uint32_t (*retain)(void*,bool) = resolve<decltype(retain)>("il2cpp_gchandle_new");
    void (*release)(uint32_t) = resolve<decltype(release)>("il2cpp_gchandle_free");
    void *(*array)(void*,uintptr_t) = resolve<decltype(array)>("il2cpp_array_new");
    Query method = resolve<Query>("il2cpp_method_get_from_reflection");
    Query declaring = resolve<Query>("il2cpp_method_get_declaring_type");
    Query type = resolve<Query>("il2cpp_class_from_system_type");
    Query klass = resolve<Query>("il2cpp_object_get_class");
    Query parent = resolve<Query>("il2cpp_field_get_parent");
    Query statics = resolve<Query>("il2cpp_class_get_static_field_data");
    void *(*field)(void*,const char*) =
        resolve<decltype(field)>("il2cpp_class_get_field_from_name");
    size_t (*offset)(void*) = resolve<decltype(offset)>("il2cpp_field_get_offset");
    int (*flags)(void*) = resolve<decltype(flags)>("il2cpp_field_get_flags");
    int (*instanceSize)(void*) = resolve<decltype(instanceSize)>("il2cpp_class_instance_size");
    int (*elementSize)(void*) = resolve<decltype(elementSize)>("il2cpp_array_element_size");
    int (*valueSize)(void*,uint32_t*) = resolve<decltype(valueSize)>("il2cpp_class_value_size");
    Size length = resolve<Size>("il2cpp_offset_of_array_length_in_array_object_header");
    Size header = resolve<Size>("il2cpp_array_object_header_size");

    // Root / GC and Il2CppClass* discovery APIs (all exported by Unity 2022.3 GameAssembly.dll)
    int (*registerRoot)(char *, size_t, void *, int32_t, void *, const char *) =
        resolve<decltype(registerRoot)>("mono_gc_register_root");
    void (*deregisterRoot)(char *) =
        resolve<decltype(deregisterRoot)>("mono_gc_deregister_root");
    void *(*allocFixed)(size_t) = resolve<decltype(allocFixed)>("il2cpp_gc_alloc_fixed");
    void (*freeFixed)(void *) = resolve<decltype(freeFixed)>("il2cpp_gc_free_fixed");
    void *(*domainGet)() = resolve<decltype(domainGet)>("il2cpp_domain_get");
    const void **(*domainAssemblies)(const void *, size_t *) =
        resolve<decltype(domainAssemblies)>("il2cpp_domain_get_assemblies");
    const void *(*assemblyImage)(const void *) =
        resolve<decltype(assemblyImage)>("il2cpp_assembly_get_image");
    const char *(*imageName)(const void *) = resolve<decltype(imageName)>("il2cpp_image_get_name");
    void *(*classFromName)(const void *, const char *, const char *) =
        resolve<decltype(classFromName)>("il2cpp_class_from_name");
    const void *(*classType)(void *) = resolve<decltype(classType)>("il2cpp_class_get_type");
    void *(*typeObject)(const void *) = resolve<decltype(typeObject)>("il2cpp_type_get_object");
    void *(*classFromType)(const void *) = resolve<decltype(classFromType)>("il2cpp_class_from_type");
    const char *(*className)(void *) = resolve<decltype(className)>("il2cpp_class_get_name");
    const char *(*classNamespace)(void *) = resolve<decltype(classNamespace)>("il2cpp_class_get_namespace");
    int (*classFlags)(const void *) = resolve<decltype(classFlags)>("il2cpp_class_get_flags");
    void *(*classParent)(void *) = resolve<decltype(classParent)>("il2cpp_class_get_parent");
    bool (*classIsValueType)(const void *) =
        resolve<decltype(classIsValueType)>("il2cpp_class_is_valuetype");
    bool (*classIsSubclassOf)(void *, void *, bool) =
        resolve<decltype(classIsSubclassOf)>("il2cpp_class_is_subclass_of");
    bool (*classIsGeneric)(const void *) =
        resolve<decltype(classIsGeneric)>("il2cpp_class_is_generic");
    bool (*classIsInflated)(const void *) =
        resolve<decltype(classIsInflated)>("il2cpp_class_is_inflated");
    void *(*classNestedTypes)(void *, void **) =
        resolve<decltype(classNestedTypes)>("il2cpp_class_get_nested_types");
    void *(*classInterfaces)(void *, void **) =
        resolve<decltype(classInterfaces)>("il2cpp_class_get_interfaces");
    void *(*classProperties)(void *, void **) =
        resolve<decltype(classProperties)>("il2cpp_class_get_properties");
    void *(*classMethods)(void *, void **) =
        resolve<decltype(classMethods)>("il2cpp_class_get_methods");
    void *(*classMethodFromName)(void *, const char *, int) =
        resolve<decltype(classMethodFromName)>("il2cpp_class_get_method_from_name");
    void *(*classFields)(void *, void **) =
        resolve<decltype(classFields)>("il2cpp_class_get_fields");
    void *(*classEvents)(void *, void **) =
        resolve<decltype(classEvents)>("il2cpp_class_get_events");
    const char *(*methodName)(const void *) = resolve<decltype(methodName)>("il2cpp_method_get_name");
    uint32_t (*methodFlags)(const void *, uint32_t *) =
        resolve<decltype(methodFlags)>("il2cpp_method_get_flags");
    bool (*methodIsGeneric)(const void *) =
        resolve<decltype(methodIsGeneric)>("il2cpp_method_is_generic");
    uint32_t (*methodParamCount)(const void *) =
        resolve<decltype(methodParamCount)>("il2cpp_method_get_param_count");
    const void *(*methodParam)(const void *, uint32_t) =
        resolve<decltype(methodParam)>("il2cpp_method_get_param");
    const void *(*methodReturnType)(const void *) =
        resolve<decltype(methodReturnType)>("il2cpp_method_get_return_type");
    const char *(*fieldName)(void *) = resolve<decltype(fieldName)>("il2cpp_field_get_name");
    const void *(*fieldType)(void *) = resolve<decltype(fieldType)>("il2cpp_field_get_type");
    int (*typeEnum)(const void *) = resolve<decltype(typeEnum)>("il2cpp_type_get_type");
    bool (*typeIsByRef)(const void *) = resolve<decltype(typeIsByRef)>("il2cpp_type_is_byref");
    uint32_t (*typeAttrs)(const void *) = resolve<decltype(typeAttrs)>("il2cpp_type_get_attrs");
    void *(*objectNew)(void *) = resolve<decltype(objectNew)>("il2cpp_object_new");
    void (*classInit)(void *) = resolve<decltype(classInit)>("il2cpp_runtime_class_init");

    bool available() const {
        return handle && type && klass && field && parent && flags && offset && instanceSize &&
               length && header && elementSize && length() + sizeof(uintptr_t) <= header();
    }
    bool nativePoolReady() const {
        return available() && store && (registerRoot || (allocFixed && freeFixed));
    }
    bool nativeTypesReady() const {
        return nativePoolReady() && domainGet && domainAssemblies && assemblyImage && imageName &&
               classFromName && classType && typeObject && classFromType && classFlags &&
               classParent && classIsValueType && classIsGeneric && classIsInflated &&
               classNestedTypes && classInterfaces && classProperties && classMethods &&
               classMethodFromName && classFields && classEvents && methodName && methodFlags &&
               methodIsGeneric && methodParamCount && methodParam && methodReturnType &&
               fieldName && fieldType && typeEnum && typeIsByRef && typeAttrs && objectNew &&
               classInit && declaring;
    }
    uint32_t member(void *owner, const char *name, bool shared, size_t width) const {
        void *f = field(owner, name);
        if (!f || parent(f) != owner || !!(flags(f) & 0x10) != shared) return UINT32_MAX;
        size_t n = offset(f);
        if (n >= INT32_MAX || (!shared && (n < sizeof(void*)*2 || n + width > (size_t)instanceSize(owner))))
            return UINT32_MAX;
        return (uint32_t)n;
    }
};

const Metadata &runtime() {
    static const Metadata api;
    static std::once_flag layoutOnce;
    std::call_once(layoutOnce, [&] {
        // The xLua packed-struct header is not a ZLua by-value header.
        zlua_ic_set_runtime_layout(offsetof(XZObject,receiver), 0, 0,
            api.available() ? api.length() : 0, api.available() ? api.header() : 0);
    });
    return api;
}

struct Member {
    std::string name;
    unsigned offset;
    uint8_t kind;
    bool shared, writable;
};
struct Layout {
    global_State *owner = nullptr;
    void *klass = nullptr;
    Table *mt = nullptr, *type = nullptr;
    const CClosure *read = nullptr, *write = nullptr;
    std::vector<Member> fields;
    ZLuaICSlot index{};
#ifdef XZ_STANDARD
    XZRecord *element = nullptr;
    const void *getIndex = nullptr, *setIndex = nullptr;
#endif
    int typeId = 0;
    int clsRef = LUA_NOREF;
    const void *ctor = nullptr;
    bool hasCctor = false;
    bool nativeType = false;
    bool materialized = false;
    std::string fullName;
    Table *methodsTable = nullptr;
    Table *gettersTable = nullptr;
    Table *settersTable = nullptr;
    Table *clsMeta = nullptr;
    Layout(global_State *o, void *k, Table *m, Table *t)
        : owner(o), klass(k), mt(m), type(t) {}
};

Table *table(lua_State *L, int idx) {
    if (!idx) return nullptr;
    auto *v = zlua_index2value(L,idx);
    return ttistable(v) ? hvalue(v) : nullptr;
}

#ifndef XZ_STANDARD
bool watch(Table *mt) {
    if (!mt || (mt->zlua_ic_cached & ZLUA_WATCH_REVOKED)) return false;
    mt->zlua_ic_cached |= ZLUA_WATCH_XLUA | ZLUA_WATCH_MUTATION;
    return true;
}

#else
bool watch(Table *mt) { return mt != nullptr; }
#endif

// Follow the same private upvalue tables read by xLua's obj_indexer,
// obj_newindexer and cls_indexer. Rebinding any entry revokes the plan.
const CClosure *binding(lua_State *L, Table *owner, TMS event) {
    const TValue *fn = luaH_getshortstr(owner,G(L)->tmname[event]);
    return ttisCclosure(fn) ? clCvalue(fn) : nullptr;
}

#ifndef XZ_STANDARD
void dependency(lua_State *L, Table *owner, TMS event, int index) {
    const TValue *fn = luaH_getshortstr(owner,G(L)->tmname[event]);
    if (!ttisCclosure(fn) || clCvalue(fn)->nupvalues <= index) return;
    const TValue *v = &clCvalue(fn)->upvalue[index];
    if (!ttistable(v)) return;
    Table *source = hvalue(v);
    if (source == owner || zlua_ic_dispatchable(source)) return;
    ZLuaMtCache *mc = zlua_mt_ensure_cache(L, source);
    if (!mc) return;
    source->zlua_ic_cached |= ZLUA_WATCH_SOURCE | ZLUA_WATCH_MUTATION;
    sethvalue(L, &mc->zlua_newindex, owner);
    luaC_barrierback(L, source, &mc->zlua_newindex);
}

#endif

XZObject *object(lua_State *L, int index) {
    const TValue *v = zlua_index2value(L,index);
    if (!ttisfulluserdata(v) || uvalue(v)->len != sizeof(XZObject)) return nullptr;
    auto *o = reinterpret_cast<XZObject *>(getudatamem(uvalue(v)));
    return o->magic == XZ_OBJECT_MAGIC ? o : nullptr;
}
}

// Count state-owned storage, including unfilled vector capacity. Managed
// tests sample only at lifecycle boundaries. No per-call instrumentation.
static std::atomic<uint64_t> createdStores{}, liveStores{}, peakStores{};

static void createdLayoutStore() {
    ++createdStores;
    const auto live = ++liveStores;
    auto peak = peakStores.load();
    while (peak < live && !peakStores.compare_exchange_weak(peak,live)) {}
}

#include "native_store.inl"

struct XZLayouts {
    XZLayouts() { createdLayoutStore(); }
    std::vector<Layout*> types;
    NativeObjectStore objectStore;
    PtrMap classToLayout;
    PtrMap typeIdToLayout;
    PtrMap excludedClasses;
    PtrMap slotToUdata; // fallback direct backpointer when NativeObjectStore is inactive
    std::string primaryAssembly;
    std::vector<const void *> images;
    size_t lastAssemblyCount = 0;
    void *objectClass = nullptr;
    void *runtimeTypeClass = nullptr;
    int objectTypeRef = 0;
    int gcMetaRef = 0, toStringMetaRef = 0;
    int importTypeRef = 0, materializeRef = 0;
    bool typesReady = false;
    bool freshStrings = false;
    uint32_t codecsInvalidated = 0;
    uint64_t nativeTyped = 0;
#ifdef XZ_STANDARD
    const void *fieldText[64]{};
    // An unused method needs only its Lua identity. Active plans never
    // move, even when managed reentry grows the directory.
    struct Entry { const CClosure *source = nullptr; XZBound *plan = nullptr; };
    std::vector<Entry> slots;
    std::deque<XZBound> active;
#endif
    Table *vectorClass[2]{};
    Table *vectorMeta[2]{};
    const CClosure *vectorNewIndex[2]{};
    lua_CFunction vectorNewIndexFn[2]{};
    int vectorMetaRef[2]{};
    uint8_t vectorReplaced[2]{};
    const CClosure *ctor[2]{};
    int tags[2]{};
#ifndef XZ_STANDARD
    struct ZVecWriteback {
        lua_State *state = nullptr;
        const CClosure *dispatcher = nullptr;
        lua_CFunction dispatcherFn = nullptr;
        ptrdiff_t dispatchFuncOff = 0;
        int origTag = 0;
        bool modified = false;
        float x = 0.0f, y = 0.0f, z = 0.0f;
        ZVecWriteback *prev = nullptr;
    };
    ZVecWriteback *activeZVecWriteback = nullptr;
#endif
    uint64_t fields = 0, indices = 0, vectorOps = 0, constructors = 0, methods = 0;
    uint64_t packedReads = 0, packedCollections = 0;
    XZTextCache strings;
    std::deque<XZRecord> records;
    std::deque<XZFrame> frames;
    std::deque<XZRoute> routes;
    uint64_t frameCalls = 0, recordCalls = 0, packedBuffers = 0, eventCalls = 0, compiledEvents = 0;
    ~XZLayouts() {
        for (auto &s : strings.entries) if (s.root) runtime().release(s.root);
        for (auto *p : types) delete p;
        objectStore.clear();
        if (--liveStores == 0) rootPagePool().drain(runtime());
    }
};

static XZLayouts *layouts(lua_State *L) {
    auto *&p = xzlua_store(G(L));
    if (!p) p = new(std::nothrow) XZLayouts;
    return p;
}

extern "C" int xzlua_codecs_invalidated(lua_State *L) {
    auto *p = L ? xzlua_store(G(L)) : nullptr;
    return (p && p->codecsInvalidated) ? 1 : 0;
}

extern "C" XZ_EXPORT void xzlua_invalidate_codecs(lua_State *L) {
    if (!L) return;
    auto *p = layouts(L);
    if (!p) return;
    p->codecsInvalidated = 1;
#ifndef XZ_STANDARD
    zlua_ic_invalidate_all(L);
#endif
}

void xzlua_close_layouts(global_State *g) {
    delete xzlua_store(g);
    xzlua_store(g) = nullptr;
}

template <class Fn>
static bool runLuaProtected(lua_State *L, Fn &&fn) {
    struct Box { Fn *f; };
    Box box{&fn};
    const ptrdiff_t oldTopOff = savestack(L, L->top);
    const int status = luaD_pcall(L, [](lua_State *s, void *ud) {
        (*static_cast<Box *>(ud)->f)(s);
    }, &box, oldTopOff, 0);
    if (status != LUA_OK) {
        // luaD_pcall already restored L->ci, closed open upvalues, restored
        // allowhook/nny/nCcalls/stacksize, and placed the error object at oldTopOff.
        L->top = restorestack(L, oldTopOff);
        return false;
    }
    return true;
}

extern "C" void xzlua_udata_free(global_State *g, void *rawUdata) {
    auto *u = static_cast<Udata *>(rawUdata);
    if (!g || !u || u->len != sizeof(XZObject)) return;
    auto *o = reinterpret_cast<XZObject *>(getudatamem(u));
    if (o->magic != XZ_OBJECT_MAGIC) return;
    if (auto *p = xzlua_store(g)) {
        if (o->index >= 0) {
            if (p->objectStore.active) {
                p->objectStore.detachUdata(o->index, o);
            } else {
                const uintptr_t key = static_cast<uintptr_t>(o->index) + 1;
                if (p->slotToUdata.find(key) == o) p->slotToUdata.remove(key);
            }
        }
    }
    o->magic = 0;
    o->receiver = nullptr;
    o->layout = nullptr;
    o->index = -1;
}

extern "C" {
#ifdef XZ_STANDARD
void xzlua_state_open(lua_State *L) { xzlua_store(G(L)) = nullptr; }
void xzlua_state_close(lua_State *L) { xzlua_close_layouts(G(L)); }
#endif
// RAII guard for populating a watched private binding table without revoking
// its owning metatable IC, even if lua_rawset raises LUA_ERRMEM.
// If insertion grew/rehashed the table (zlua_shape_ver changed), bump the IC
// epoch on exit WITHOUT revoking ZLUA_WATCH_XLUA so previously-warmed
// ZLUA_IC_OBJ_METHOD slots & JIT loops cleanly repopulate instead of dying!
#if !defined(XZ_STANDARD) && defined(LUA_USE_LONGJMP)
#error "ZLuaVM builds require C++ exceptions for WatchedTableGuard RAII safety (do not define LUA_USE_LONGJMP)"
#endif
struct WatchedTableGuard {
#ifndef XZ_STANDARD
    lua_State *L;
    Table *h;
    lu_byte saved;
    uint32_t shapeBefore;
    explicit WatchedTableGuard(lua_State *state, int tblIdx)
        : L(state), h(table(state, tblIdx)), saved(h ? h->zlua_ic_cached : 0),
          shapeBefore(h ? h->zlua_shape_ver : 0) {
        if (h) h->zlua_ic_cached = static_cast<lu_byte>(saved & ~ZLUA_WATCH_MUTATION);
    }
    ~WatchedTableGuard() {
        if (h) {
            h->zlua_ic_cached = saved;
            if (h->zlua_shape_ver != shapeBefore)
                zlua_ic_invalidate_all(L);
        }
    }
#else
    explicit WatchedTableGuard(lua_State *, int) {}
#endif
};

static void rawsetWatched(lua_State *L, int tblIdx) {
    WatchedTableGuard guard(L, tblIdx);
    lua_rawset(L, tblIdx);
}

// Upvalues hold an immutable name map, the owning table, a declaration resolver
// and a per-table bitset. A deleted or replaced method must stay deleted
// or replaced. All successful lookups return normal xLua wrapper closures.
static int delayedMethod(lua_State *L) {
    if (!lua_rawequal(L,1,lua_upvalueindex(2))) return 0;
    lua_pushvalue(L,2);
    lua_rawget(L,lua_upvalueindex(1));
    if (!lua_isinteger(L,-1)) return 0;
    const auto index = lua_tointeger(L,-1);
    lua_pop(L,1);
    const auto count = lua_tointeger(L,lua_upvalueindex(4));
    const auto used = uint64_t(lua_tointeger(L,lua_upvalueindex(5)));
    if (index < 0 || index >= count || index >= 64)
        return 0;
    uint64_t bit = uint64_t(1) << index;
    if (used & bit) return 0;
    lua_pushvalue(L,lua_upvalueindex(3));
    lua_pushinteger(L,index);
    lua_call(L,1,1);
    if (!lua_isfunction(L,-1)) return 0;
    // An allocation may have run a finalizer and published a method.
    const auto published = uint64_t(lua_tointeger(L,lua_upvalueindex(5)));
    if (published & bit) {
        lua_pushvalue(L,2);
        lua_rawget(L,1);
        return 1;
    }
    lua_pushvalue(L,2);
    lua_pushvalue(L,-2);
    rawsetWatched(L,1);
    lua_pushinteger(L,static_cast<lua_Integer>(published | bit));
    lua_replace(L,lua_upvalueindex(5));
    return 1;
}

LUA_API void xzlua_defer_names(lua_State *L,int methods,int count) {
    const int resolver = lua_gettop(L);
    if (resolver < 2) return;
    methods = lua_absindex(L,methods);
    if (!lua_checkstack(L, 8)) {
        lua_pop(L, 2);
        return;
    }
    if (!runLuaProtected(L, [&](lua_State *s) {
        lua_createtable(s,0,1);
        lua_pushvalue(s,resolver-1);
        lua_pushvalue(s,methods);
        lua_pushvalue(s,resolver);
        lua_pushinteger(s,count);
        lua_pushinteger(s,0);
        lua_pushcclosure(s,delayedMethod,5);
        lua_setfield(s,-2,"__index");
        lua_setmetatable(s,methods);
    })) {
        lua_settop(L, resolver - 2);
        return;
    }
    lua_pop(L,2);
}

void xzlua_sweep_text(global_State *g) {
    if (auto *p = xzlua_store(g)) {
        const auto &api = runtime();
        for (auto &slot : p->strings.entries) {
            if (slot.key && iswhite(slot.key)) {
                slot.key = nullptr;
                slot.value = nullptr;
                if (slot.root && api.release) api.release(slot.root);
                slot.root = 0;
            }
        }
    }
}

bool xzlua_store_text(lua_State *L, uint8_t *self, uint8_t *address, const TValue *input) {
    auto barrier = runtime().store;
    if (!barrier) return false;
    void *value = xzlua_read_argument(L,input);
    if (!value) return false;
    barrier(self,reinterpret_cast<void **>(address),value);
    return true;
}

XZTextCache *xzlua_arguments(lua_State *L) {
    auto *p = xzlua_store(G(L));
    return p && runtime().text ? &p->strings : nullptr;
}

int xzlua_valid_text(const TString *s) {
    const size_t size = tsslen(s);
    if (size > 256) return 0;
    const auto *p = reinterpret_cast<const unsigned char *>(getstr(s));
    // Leave malformed input (including embedded NUL, overlong, surrogates, >U+10FFFF)
    // to xLua's configured decoder. Strict RFC-3629 UTF-8 validation across all platforms.
    size_t i = 0;
    while (i < size) {
        const unsigned char c = p[i];
        if (c == 0) return 0;
        if (c < 0x80u) { ++i; continue; }
        if (c >= 0xC2u && c <= 0xDFu) {
            if (i + 1 >= size || (p[i + 1] & 0xC0u) != 0x80u) return 0;
            i += 2;
        } else if (c >= 0xE0u && c <= 0xEFu) {
            if (i + 2 >= size) return 0;
            const unsigned char c1 = p[i + 1], c2 = p[i + 2];
            if ((c1 & 0xC0u) != 0x80u || (c2 & 0xC0u) != 0x80u) return 0;
            if (c == 0xE0u && c1 < 0xA0u) return 0; // overlong
            if (c == 0xEDu && c1 >= 0xA0u) return 0; // UTF-16 surrogate U+D800..U+DFFF
            i += 3;
        } else if (c >= 0xF0u && c <= 0xF4u) {
            if (i + 3 >= size) return 0;
            const unsigned char c1 = p[i + 1], c2 = p[i + 2], c3 = p[i + 3];
            if ((c1 & 0xC0u) != 0x80u || (c2 & 0xC0u) != 0x80u || (c3 & 0xC0u) != 0x80u) return 0;
            if (c == 0xF0u && c1 < 0x90u) return 0; // overlong
            if (c == 0xF4u && c1 > 0x8Fu) return 0; // > U+10FFFF
            i += 4;
        } else {
            return 0;
        }
    }
    return 1;
}

void *xzlua_text_arg(const void *context, const TString *text) {
    auto &cache = xzlua_text_cache(context);
    if (void *hit = cache.lookup(text)) return hit;
    const auto &api = runtime();
    void *s = api.text(getstr(text),(uint32_t)tsslen(text));
    if (s && api.retain && api.release) {
        uint32_t handle = api.retain(s,false);
        if (handle) {
            auto &slot = cache.victim(text);
            if (slot.root) api.release(slot.root);
            slot.root = handle;
            slot.value = s;
            slot.key = text;
        }
    }
    return s;
}

void xzlua_packed_hit(lua_State *L, int collected) {
    if (auto *p = xzlua_store(G(L))) {
        if (collected) ++p->packedCollections;
        else ++p->packedReads;
    }
}

#ifndef XZ_STANDARD
extern "C" const int xzlua_staged_lgc_guard;
#endif

LUA_API int xzlua_inline_vectors() {
#ifndef XZ_STANDARD
    return xzlua_staged_lgc_guard ? ZLUA_VM_INLINE_VEC : 0;
#else
    return ZLUA_VM_INLINE_VEC;
#endif
}

// The byte counts are lower bounds. Deque spare blocks, string allocations,
// VM stacks and JIT pages are deliberately outside this accounting.
LUA_API uint64_t xzlua_storage(lua_State *L, int metric) {
    if (metric == 0) return createdStores.load();
    if (metric == 1) return liveStores.load();
    if (metric == 2) return peakStores.load();
    const auto *p = L ? xzlua_store(G(L)) : nullptr;
    if (!p) return 0;
    uint64_t reserved = p->types.capacity()*sizeof(Layout*) + p->objectStore.reservedBytes();
    uint64_t used = p->types.size()*sizeof(Layout*) + p->objectStore.usedBytes();
    uint64_t fixed = sizeof(XZLayouts)+p->records.size()*sizeof(XZRecord)+
                     p->frames.size()*sizeof(XZFrame) + p->routes.size()*sizeof(XZRoute);
#ifdef XZ_STANDARD
    fixed += p->active.size()*sizeof(XZBound);
    reserved += p->slots.capacity()*sizeof(XZLayouts::Entry);
    used += p->slots.size()*sizeof(XZLayouts::Entry);
#endif
    for (auto *t : p->types) {
        if (!t) continue;
        fixed += sizeof(Layout);
        reserved += t->fields.capacity()*sizeof(Member);
        used += t->fields.size()*sizeof(Member);
    }
    return metric == 3 ? fixed+used : metric == 4 ? fixed+reserved : 0;
}

LUA_API uint64_t xzlua_layout_count(lua_State *L, int kind) {
    const auto *p = xzlua_store(G(L));
    return !p ? 0 : kind == 0 ? p->fields : kind == 1 ? p->indices :
           kind == 2 ? p->vectorOps : kind == 3 ? p->constructors : kind == 4 ? p->methods :
           kind == 5 ? p->packedReads : kind == 6 ? p->packedCollections :
           kind == 7 ? p->strings.hits : kind == 8 ? p->frameCalls : kind == 9 ? p->recordCalls : kind == 10 ? p->packedBuffers : kind == 11 ? p->eventCalls : kind == 12 ? p->compiledEvents : kind == 13 ? p->nativeTyped : 0;
}

// typeHandle exists only for this call. The class metadata, unlike a managed
// object, is stable for the lifetime of the IL2CPP player.
LUA_API Layout *xzlua_layout(lua_State *L, uint32_t typeHandle, int mt, int cls) {
    const auto &api = runtime();
    if (!api.available()) return nullptr;
    void *type = api.target(typeHandle);
    void *klass = type ? api.type(type) : nullptr;
    XZLayouts *all = layouts(L);
    if (!klass || !all) return nullptr;
    auto *plan = new(std::nothrow) Layout(G(L),klass,table(L,mt),table(L,cls));
    if (!plan) return nullptr;
    try {
        all->types.push_back(plan);
        all->classToLayout.set(reinterpret_cast<uintptr_t>(klass), plan, false);
    }
    catch (...) { delete plan; return nullptr; }
    return plan;
}

LUA_API int xzlua_keep_text(lua_State *L, uint32_t handle) {
    auto *text = runtime().target(handle);
    if (!text || !ttisshrstring(L->top-1)) return -1;
    int slot = (int)zlua_cs_str_slot(text);
#ifdef XZ_STANDARD
    auto *p = xzlua_store(G(L));
    if (!p || !lua_checkstack(L, 2)) return -1;
    // Registry lookup keeps the string alive without a borrowed TString.
    if (!runLuaProtected(L, [&](lua_State *s) {
        lua_pushvalue(s,-1);
        lua_rawsetp(s,LUA_REGISTRYINDEX,&p->fieldText[slot]);
    })) return -1;
    p->fieldText[slot] = text;
#else
    zlua_fast_store_cs_str_top(L,text);
#endif
    return slot;
}

LUA_API void xzlua_field(Layout *p, const char *name, const char *field, int element,
                         int shared, int writable) {
    static const uint8_t fields[] = {0,ZLUA_IC_OBJ_FIELD_I32,ZLUA_IC_OBJ_FIELD_I64,
        ZLUA_IC_OBJ_FIELD_BOOL,ZLUA_IC_OBJ_FIELD_F32,ZLUA_IC_OBJ_FIELD_F64,
        ZLUA_IC_OBJ_FIELD_ZVEC2,ZLUA_IC_OBJ_FIELD_ZVEC3,ZLUA_IC_OBJ_FIELD_STRING};
    static const uint8_t sizes[] = {0,4,8,1,4,8,8,12,sizeof(void*)};
    if (!p || !name || !field || element < 1 || element > 8 || (shared && element > 5)) return;
    const auto &api = runtime();
    unsigned offset = api.member(p->klass, field, shared != 0, sizes[element]);
    if (offset == UINT32_MAX) return;
    uint8_t kind = fields[element];
    if (kind == ZLUA_IC_OBJ_FIELD_STRING && !api.store) writable = 0;
    if (shared) {
        if (!api.statics || !p->type) return;
        kind += ZLUA_IC_STATIC_FIELD_I32 - ZLUA_IC_OBJ_FIELD_I32;
    }
    try { p->fields.push_back({name,offset,kind,shared!=0,writable!=0}); }
    catch (...) { /* retain the ordinary xLua accessor */ }
}

#ifdef XZ_STANDARD
static void publishAccessors(lua_State *, Layout *);
#endif

LUA_API void xzlua_publish_class(lua_State *L, Layout *p, int methods) {
    if (!p) return;
    if (p->mt && methods && table(L,methods)) {
        // GetTypeId still has to install __pairs and the type id. Seal at
        // first attachment, after verifying both original dispatch closures.
        p->read = binding(L,p->mt,TM_INDEX);
        p->write = binding(L,p->mt,TM_NEWINDEX);
#ifndef XZ_STANDARD
        dependency(L,p->mt,TM_INDEX,0);
        dependency(L,p->mt,TM_INDEX,1);
        dependency(L,p->mt,TM_NEWINDEX,0);
        if (ZLuaMtCache *mc = zlua_mt_ensure_cache(L, p->mt)) {
            const auto *v = zlua_index2value(L,methods);
            setobj(L,&mc->zlua_index,v);
            luaC_barrierback(L,p->mt,v);
        }
#endif
    }
#ifdef XZ_STANDARD
    runLuaProtected(L, [&](lua_State *s) { publishAccessors(s, p); });
#else
    for (const auto &m : p->fields)
        if (m.shared && p->type && watch(p->type->metatable)) {
            p->clsMeta = p->type->metatable;
            dependency(L,p->type->metatable,TM_INDEX,0);
            break;
        }
#endif
}

LUA_API void xzlua_index_plan(Layout *p, int element, int list, int tag, XZRecord *record) {
    static const uint8_t arrays[] = {0,ZLUA_IC_SZARRAY_I32,0,0,ZLUA_IC_SZARRAY_F32,
        ZLUA_IC_SZARRAY_F64,ZLUA_IC_SZARRAY_ZVEC2,ZLUA_IC_SZARRAY_ZVEC3};
    static const uint8_t lists[] = {0,ZLUA_IC_LIST_I32,0,0,ZLUA_IC_LIST_F32,
        ZLUA_IC_LIST_F64,ZLUA_IC_LIST_ZVEC2,ZLUA_IC_LIST_ZVEC3};
    static const int widths[] = {0,4,0,0,4,8,8,12};
    if (!p || element < 1 || element > 7 || !arrays[element] || (element >= 6 && !tag)) return;
#ifndef XZ_STANDARD
    // ZLuaVM array/list IC stores an inline zvec tag (1..15) in u32B/ptrC, never a boxed XZRecord.
    if (record) return;
#endif
    const auto &api = runtime();
    ZLuaICSlot slot{};
    slot.kind = list ? lists[element] : arrays[element];
    slot.ptrF = p->klass;
    if (list) {
        const auto items = api.member(p->klass,"_items",false,sizeof(void*));
        const auto size = api.member(p->klass,"_size",false,4);
        const auto version = api.member(p->klass,"_version",false,4);
        if (items == UINT32_MAX || size == UINT32_MAX || version >= UINT16_MAX) return;
        slot.u32A = items;
        slot.u32B = size;
        slot.aux16 = (uint16_t)version;
        slot.ptrC = (void *)(uintptr_t)tag;
    } else {
        if (api.elementSize(p->klass) != widths[element]) return;
        slot.u32B = tag;
    }
#ifdef XZ_STANDARD
    if (!zlua_ic_prepare_index(&slot,1)) return;
    p->element = record;
#endif
    p->index = slot;
}

// Only the xLua pool owns the object. A borrowed pointer is valid for the
// exact pool slot on Unity's non-moving IL2CPP GC, never on Editor Mono.
LUA_API void xzlua_attach(lua_State *L, Layout *p, uint32_t handle, int key) {
    XZObject *o = object(L,-1);
    if (!p || p->owner != G(L) || !o || o->index != key) return;
    Table *mt = uvalue(L->top-1)->metatable;
    if (!mt || (p->mt && p->mt != mt)) return;
    if (p->read && (binding(L,mt,TM_INDEX) != p->read || binding(L,mt,TM_NEWINDEX) != p->write))
        return;
    const auto &api = runtime();
    void *receiver = api.target(handle);
    if (!receiver || api.klass(receiver) != p->klass || !watch(mt)) return;
    if (!p->read) {
        p->read = binding(L,mt,TM_INDEX);
        p->write = binding(L,mt,TM_NEWINDEX);
#ifdef XZ_STANDARD
        runLuaProtected(L, [&](lua_State *s) { publishAccessors(s, p); });
#else
        dependency(L,mt,TM_INDEX,0);
        dependency(L,mt,TM_INDEX,1);
        dependency(L,mt,TM_NEWINDEX,0);
#endif
    }
    p->mt = mt;
    bool tracked = false;
    if (auto *store = xzlua_store(G(L))) {
        if (store->objectStore.active) tracked = store->objectStore.attachUdata(key, o);
        else tracked = store->slotToUdata.set(static_cast<uintptr_t>(key) + 1, o);
    }
    if (tracked) {
        o->layout = p;
        o->receiver = receiver;
    }
}

LUA_API void xzlua_detach(lua_State *L, int index, int finalizing) {
    XZObject *o = object(L,index);
    if (!o) return;
#ifndef XZ_STANDARD
    if (o->receiver) zlua_ic_invalidate_if_in_jit(L);
#endif
    if (o->index >= 0) {
        if (auto *store = xzlua_store(G(L))) {
            if (store->objectStore.active) store->objectStore.detachUdata(o->index, o);
            else if (store->slotToUdata.find(static_cast<uintptr_t>(o->index) + 1) == o)
                store->slotToUdata.remove(static_cast<uintptr_t>(o->index) + 1);
        }
    }
    o->receiver = nullptr;
    o->layout = nullptr;
    if (finalizing) o->index = -1;
}

int obj_indexer(lua_State *);
int obj_newindexer(lua_State *);

int xzlua_read_packed(lua_State *);
int xzlua_write_packed(lua_State *);
int xzlua_packed_element(int);

static int packedField(const CClosure *c, Table *mt, ZLuaICSlot *slot, bool write = false) {
    if (c->f != (write ? xzlua_write_packed : xzlua_read_packed) || c->nupvalues != 5) return 0;
    const auto *v = c->upvalue;
    if (!ttisinteger(v) || !ttisinteger(v+1) || !ttisinteger(v+2) ||
        !ttistable(v+3) || hvalue(v+3) != mt) return 0;
    const int element = xzlua_packed_element((int)ivalue(v+1));
    const auto size = ivalue(v+2);
    if (!element || size < 4 || size > INT32_MAX || ivalue(v) < 0 ||
        ivalue(v) > size - (element == 5 ? 8 : 4)) return 0;
    slot->kind = element == 1 ? XZ_IC_PACKED_I32 : element == 4 ? XZ_IC_PACKED_F32 : XZ_IC_PACKED_F64;
    slot->ptrA = mt;
    slot->u32A = (unsigned)ivalue(v);
    slot->u32B = (unsigned)size;
    return 1;
}

// Use the same layout and scalar codec for reads and writes, including an
// explicit call to an accessor extracted from the metatable.
static ZLUA_VM_FORCEINLINE bool packedAccess(lua_State *L, const CClosure *fn, const TValue *arg,
                                                const TValue *input, TValue *dest = nullptr) {
    if (!ttisfulluserdata(arg)) return false;
    auto *ud = uvalue(arg);
    ZLuaICSlot field;
    if (!packedField(fn,ud->metatable,&field,input != nullptr) || ud->len != 8ull+field.u32B) return false;
    auto *bytes = reinterpret_cast<uint8_t *>(getudatamem(ud));
    if (!xzlua_is_packed(bytes,ud->len)) return false;
    auto *address = bytes+8+field.u32A;
    const auto kind = zlua_field_element(field.kind);
    if (input) return zlua_store_element(address,kind,0,input);
    if (!zlua_load_element(address,kind,0,dest ? dest : L->top)) return false;
    if (!dest) ++L->top;
    xzlua_packed_hit(L,0);
    return true;
}

static int packedAccessor(lua_State *L, bool writing) {
    int count = 1 + writing;
    auto *args = L->ci->func+1;
    if (L->top-args == count && packedAccess(L,clCvalue(L->ci->func),args,writing ? args+1 : nullptr))
        return !writing;
    lua_settop(L,count);
    lua_pushvalue(L,lua_upvalueindex(5));
    lua_insert(L,1);
    lua_call(L,count,!writing);
    return !writing;
}
int xzlua_read_packed(lua_State *L) { return packedAccessor(L,false); }
int xzlua_write_packed(lua_State *L) { return packedAccessor(L,true); }

#ifndef XZ_STANDARD
static int accessPlan(lua_State *L, const void *tablePtr, const void *ud, const void *key,
                      bool shared, bool integer, bool writing, ZLuaICSlot *slot) {
    XZLayouts *all = xzlua_store(G(L));
    if (!all || all->codecsInvalidated) return 0;
    const Layout *plan = nullptr;
    const Table *cls = nullptr;
    if (shared) {
        if (writing || integer) return 0;
        cls = static_cast<const Table *>(tablePtr);
        if (!cls->metatable || !(cls->metatable->zlua_ic_cached & ZLUA_WATCH_XLUA)) return 0;
        for (auto *p : all->types)
            if (p->type == cls && p->clsMeta == cls->metatable) { plan = p; break; }
    } else {
        const auto *o = static_cast<const XZObject *>(ud);
        if (!o || o->magic != XZ_OBJECT_MAGIC || !o->receiver || !o->layout) return 0;
        plan = static_cast<const Layout *>(o->layout);
        if (plan->mt != tablePtr || !(plan->mt->zlua_ic_cached & ZLUA_WATCH_XLUA)) return 0;
    }
    if (!plan || plan->owner != G(L)) return 0;
    if (integer) {
        if (!plan->index.kind) return 0;
        *slot = plan->index;
        slot->ptrA = tablePtr;
        ++all->indices;
        return 1;
    }
    if (!key) return 0;
    const auto *str = static_cast<const TString *>(key);
    if (shared) {
        if (plan->hasCctor) return 0;
        // Never populate a static-field IC when the class table itself has a raw key
        // (e.g. rawset(A, "StaticInt", 99) or an __index metamethod swapped receivers).
        const TValue *raw = luaH_getshortstr(const_cast<Table *>(cls), const_cast<TString *>(str));
        if (!ttisnil(raw)) return 0;
    }
    const TValue *mtIdx = zlua_mt_index(G(L), plan->mt);
    if (!shared && !writing && ttistable(mtIdx)) {
        auto *methods = hvalue(mtIdx);
        const auto *value = luaH_getshortstr(methods,const_cast<TString *>(str));
        if (ttisCclosure(value)) {
            slot->kind = ZLUA_IC_OBJ_METHOD;
            slot->ptrA = tablePtr;
            slot->ptrB = value;
            return 1;
        }
        if (!ttisnil(value)) return 0;
    }
    for (const Member &m : plan->fields) {
        if (m.shared != shared || (writing && !m.writable) ||
            m.name.size() != str->shrlen || memcmp(m.name.data(),getstr(str),str->shrlen)) continue;
        if (shared) {
            // The class accessor has already run, including .cctor.
            auto *base = static_cast<uint8_t *>(runtime().statics(plan->klass));
            if (!base) return 0;
            slot->ptrB = base + m.offset;
        } else {
            slot->u32A = m.offset;
        }
        if (m.kind == ZLUA_IC_OBJ_FIELD_ZVEC2 || m.kind == ZLUA_IC_OBJ_FIELD_ZVEC3) {
            const int tag = all->tags[m.kind == ZLUA_IC_OBJ_FIELD_ZVEC3];
            if (!tag) return 0;
            slot->u32B = tag;
        }
        slot->kind = m.kind;
        slot->ptrA = tablePtr;
        slot->ptrF = plan->klass;
        if (!m.writable) slot->flags |= 2;
        ++all->fields;
        return 1;
    }
    // A verified getter/setter can reuse the same C closure as obj_indexer.
    // Its input guards and side effects remain in the ordinary call frame.
    if (shared) return 0;
    const auto *index = writing ? plan->write : plan->read;
    const int pos = writing ? 0 : 1;
    if (!index || index->f != (writing ? obj_newindexer : obj_indexer) ||
        index->nupvalues <= pos || !ttistable(&index->upvalue[pos])) return 0;
    Table *source = hvalue(&index->upvalue[pos]);
    if (!(source->zlua_ic_cached & ZLUA_WATCH_SOURCE) || source->metatable) return 0;
    const auto *v = luaH_getshortstr(source,const_cast<TString *>(str));
    if (!ttisCclosure(v)) return 0;
    auto *c = clCvalue(v);
    if (writing ? c->xzKind != SetVector : c->xzKind != GetVector && c->xzKind != ReadRecord) return 0;
    c->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
    slot->kind = XZ_IC_ACCESSOR;
    slot->ptrA = tablePtr;
    slot->ptrB = c;
    slot->ptrF = plan->klass;
    ++all->fields;
    return 1;
}

int zlua_rt_populate_get_ic(lua_State *L, const void *t, const void *o, const void *k,
                             int shared, int integer, ZLuaICSlot *slot) {
    return accessPlan(L,t,o,k,shared,integer,false,slot);
}
int zlua_rt_populate_set_ic(lua_State *L, const void *t, const void *o, const void *k,
                             int shared, int integer, ZLuaICSlot *slot) {
    return accessPlan(L,t,o,k,shared,integer,true,slot);
}

// Only Unity's known component-wise math types opt into value semantics.
// Other structs, including user types of identical size, keep their own operators.
LUA_API void xzlua_vector_class(lua_State *L, int cls, int dims) {
    XZLayouts *p = layouts(L);
    Table *h = table(L,cls);
    if (!p || !h || dims < 2 || dims > 3 || !watch(h->metatable)) return;
    const TValue *tm = luaH_getshortstr(h->metatable,G(L)->tmname[TM_CALL]);
    if (!ttisCclosure(tm)) return;
    p->vectorClass[dims-2] = h;
    p->ctor[dims-2] = clCvalue(tm);
}

LUA_API int xzlua_vector_tag(lua_State *L, int ref, int dims) {
    runtime();
    XZLayouts *p = layouts(L);
    if (dims == 0) {
        // xlua.setmetatable replaced registry[ref]: update existing inline vector vtype mt,
        // clear fast field/arithmetic flags, disable future inline writes/ctors for that dim,
        // and bump zlua_ic_epoch so all cached vector ICs & JIT traces invalidate immediately.
        global_State *g = G(L);
        const TValue *mtv = luaH_getint(hvalue(&g->l_registry), ref);
        Table *newMt = ttistable(mtv) ? hvalue(mtv) : nullptr;
        int matched = 0;
        for (int id = 1; id < g->zlua_vtype_count; ++id) {
            if (g->zlua_vtypes[id].mtRef == ref) {
                g->zlua_vtypes[id].mt = newMt;
                g->zlua_vtypes[id].flags = 0;
                std::memset(g->zlua_vtypes[id].fieldChar, 0, sizeof(g->zlua_vtypes[id].fieldChar));
                matched = 1;
            }
        }
        if (p) {
            for (int i = 0; i < 2; ++i) {
                if (p->vectorMetaRef[i] == ref) {
                    p->vectorReplaced[i] = 1;
                    p->vectorMeta[i] = newMt;
                    p->vectorNewIndex[i] = nullptr;
                    p->vectorNewIndexFn[i] = nullptr;
                    matched = 1;
                }
            }
        }
        if (matched) ++g->zlua_ic_epoch;
        return 0;
    }
    if (!p || dims < 2 || dims > 3) return 0;
    int i = dims - 2;
    if (p->vectorReplaced[i] || !p->vectorClass[i]) return 0;
    const TValue *mt = luaH_getint(hvalue(&G(L)->l_registry),ref);
    if (!ttistable(mt) || !watch(hvalue(mt))) return 0;
    p->vectorMeta[i] = hvalue(mt);
    p->vectorMetaRef[i] = ref;
    const TValue *ni = luaH_getshortstr(hvalue(mt), G(L)->tmname[TM_NEWINDEX]);
    p->vectorNewIndex[i] = ttisCclosure(ni) ? clCvalue(ni) : nullptr;
    p->vectorNewIndexFn[i] = ttislcf(ni) ? fvalue(ni) : nullptr;
#ifndef XZ_STANDARD
    dependency(L, hvalue(mt), TM_INDEX, 0);
    dependency(L, hvalue(mt), TM_INDEX, 1);
    dependency(L, hvalue(mt), TM_NEWINDEX, 0);
#endif
    p->tags[i] = zlua_vtype_register(L,&p->tags[i],ref,dims,
        ZLUA_VTYPE_COMP_ADD | ZLUA_VTYPE_COMP_SUB | ZLUA_VTYPE_COMP_NEG |
        ZLUA_VTYPE_TRIVIAL_CTOR,'x','y','z');
    return p->tags[i];
}

LUA_API int xzlua_read_vector(lua_State *L, int index, int dims, float *x, float *y, float *z) {
    const XZLayouts *p = xzlua_store(G(L));
    const TValue *v = zlua_index2value(L,index);
    if (!p || dims < 2 || dims > 3 || !ttis_zvec(v) || rttype(v) != p->tags[dims-2]) return 0;
    *x = v->value_.v2.x;
    *y = v->value_.v2.y;
    *z = dims == 3 ? v->z_ : 0;
    return 1;
}

LUA_API int xzlua_write_vector(lua_State *L, int index, int tag, float x, float y, float z) {
    XZLayouts *p = xzlua_store(G(L));
    if (!p || !tag || (tag != p->tags[0] && tag != p->tags[1])) return 0;
    int i = (tag == p->tags[1]) ? 1 : 0;
    if (p->vectorReplaced[i]) return 0;
    if (!index) {
        if (i == 1) zlua_push_zvec3(L,tag,x,y,z);
        else zlua_push_zvec2(L,tag,x,y);
    } else {
        TValue *v = zlua_index2value(L,index);
        if (rttype(v) != tag) return 0;
        v->value_.v2.x = x;
        v->value_.v2.y = y;
        if (i == 1) v->z_ = z;
#ifndef XZ_STANDARD
        auto *wb = p->activeZVecWriteback;
        if (wb && wb->state == L && wb->origTag == tag && index == 1 && L->ci != nullptr) {
            auto matchesDispatcher = [&](const TValue *fn) {
                return (wb->dispatcher && ttisCclosure(fn) && clCvalue(fn) == wb->dispatcher) ||
                       (wb->dispatcherFn && ttislcf(fn) && fvalue(fn) == wb->dispatcherFn);
            };
            bool exactReceiver = false;
            if (savestack(L, L->ci->func) == wb->dispatchFuncOff && matchesDispatcher(L->ci->func)) {
                exactReceiver = true;
            } else if (L->ci->previous != nullptr &&
                       savestack(L, L->ci->previous->func) == wb->dispatchFuncOff &&
                       matchesDispatcher(L->ci->previous->func)) {
                exactReceiver = true;
            }
            if (exactReceiver) {
                wb->x = x;
                wb->y = y;
                wb->z = z;
                wb->modified = true;
            }
        }
#endif
    }
    ++p->vectorOps;
    return 1;
}

#ifndef XZ_STANDARD
extern "C" void xzlua_zvec_finishset(lua_State *L, const TValue *tm, const TValue *t, TValue *key, StkId val) {
    auto *p = xzlua_store(G(L));
    if (!p || !ttis_zvec(t)) {
        luaT_callTM(L, tm, t, key, val, 0);
        return;
    }
    const int tTag = rttype(t);
    const int dimIdx = (tTag == p->tags[1]) ? 1 : (tTag == p->tags[0] ? 0 : -1);
    const bool matchCcl = dimIdx >= 0 && ttisCclosure(tm) && p->vectorNewIndex[dimIdx] != nullptr &&
                          clCvalue(tm) == p->vectorNewIndex[dimIdx];
    const bool matchLcf = dimIdx >= 0 && ttislcf(tm) && p->vectorNewIndexFn[dimIdx] != nullptr &&
                          fvalue(tm) == p->vectorNewIndexFn[dimIdx];
    if (!matchCcl && !matchLcf) {
        luaT_callTM(L, tm, t, key, val, 0);
        return;
    }
    int mode = 0;
    ptrdiff_t tOff = 0;
    int uvIdx = -1;
    if (t >= L->stack && t < L->stack_last) {
        mode = 1;
        tOff = savestack(L, const_cast<StkId>(t));
    } else if (L->ci != nullptr && isLua(L->ci) && ttisLclosure(L->ci->func)) {
        LClosure *lcl = clLvalue(L->ci->func);
        for (int ui = 0; ui < lcl->nupvalues; ++ui) {
            if (lcl->upvals[ui] != nullptr && lcl->upvals[ui]->v == t) {
                mode = 2;
                uvIdx = ui;
                break;
            }
        }
    }
    XZLayouts::ZVecWriteback wb{};
    wb.state = L;
    wb.dispatcher = matchCcl ? clCvalue(tm) : nullptr;
    wb.dispatcherFn = matchLcf ? fvalue(tm) : nullptr;
    wb.dispatchFuncOff = savestack(L, L->top);
    wb.origTag = tTag;
    wb.prev = p->activeZVecWriteback;
    p->activeZVecWriteback = &wb;
    struct Guard {
        XZLayouts *store;
        XZLayouts::ZVecWriteback *prev;
        ~Guard() { store->activeZVecWriteback = prev; }
    } guard{p, wb.prev};
    luaT_callTM(L, tm, t, key, val, 0);
    if (wb.modified && mode != 0) {
        TValue *dst = nullptr;
        if (mode == 1) {
            dst = restorestack(L, tOff);
        } else if (L->ci != nullptr && isLua(L->ci) && ttisLclosure(L->ci->func)) {
            LClosure *lcl = clLvalue(L->ci->func);
            if (uvIdx >= 0 && uvIdx < lcl->nupvalues && lcl->upvals[uvIdx] != nullptr)
                dst = lcl->upvals[uvIdx]->v;
        }
        if (dst != nullptr && rttype(dst) == wb.origTag && ttis_zvec(dst)) {
            dst->value_.v2.x = wb.x;
            dst->value_.v2.y = wb.y;
            if (ttis_zvec3(dst)) dst->z_ = wb.z;
        }
    }
}
#endif

int xzlua_constructor_ic(lua_State *L, const void *fn, int n, const void *raw, ZLuaICSlot *slot) {
    XZLayouts *p = xzlua_store(G(L));
    const auto *args = static_cast<const TValue *>(raw);
    if (!p || p->vectorReplaced[1] || !p->tags[1] || p->ctor[1] != fn || !raw || n != 4 ||
        !ttistable(args) || hvalue(args) != p->vectorClass[1] ||
        !(zlua_vtype_get_flags(L,p->tags[1]) & ZLUA_VTYPE_TRIVIAL_CTOR)) return 0;
    slot->kind = ZLUA_IC_CALL_CTOR_F3;
    slot->flags = 4;
    slot->aux16 = ZLUA_VTYPE_TRIVIAL_CTOR;
    slot->u32A = 3 * sizeof(float);
    slot->u32B = p->tags[1];
    ++p->constructors;
    return 1;
}

// Derive the IC from the actual generated getter, never from a field name
// alone. Mutating the lookup chain or its upvalues invalidates the epoch.
int xzlua_packed_ic(lua_State *L, Table *mt, const TString *key, ZLuaICSlot *slot) {
    const auto *index = binding(L,mt,TM_INDEX);
    if (!index || index->f != obj_indexer || index->nupvalues < 2) return 0;
    auto *name = const_cast<TString *>(key);
    const auto *tables = index->upvalue;
    if (!ttisnil(tables) && (!ttistable(tables) || hvalue(tables)->metatable ||
        !ttisnil(luaH_getshortstr(hvalue(tables),name)))) return 0;
    if (!ttistable(tables+1) || hvalue(tables+1)->metatable) return 0;
    const auto *getter = luaH_getshortstr(hvalue(tables+1),name);
    if (!ttisCclosure(getter)) return 0;
    auto *c = clCvalue(getter);
    if (!packedField(c,mt,slot) || !watch(mt)) return 0;
    dependency(L,mt,TM_INDEX,0);
    dependency(L,mt,TM_INDEX,1);
    c->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
    mt->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;
    return 1;
}

#else
LUA_API void xzlua_vector_class(lua_State *, int, int) {}
LUA_API int xzlua_vector_tag(lua_State *, int, int) { return 0; }
LUA_API int xzlua_read_vector(lua_State *, int, int, float *, float *, float *) { return 0; }
LUA_API int xzlua_write_vector(lua_State *, int, int, float, float, float) { return 0; }
#endif

static const XZObject *receiver(const TValue *v, const void *owner = nullptr) {
    if (!ttisfulluserdata(v) || uvalue(v)->len != sizeof(XZObject)) return nullptr;
    const auto *o = reinterpret_cast<const XZObject *>(getudatamem(uvalue(v)));
    if (o->magic != XZ_OBJECT_MAGIC || !o->layout || !o->receiver) return nullptr;
    auto *p = static_cast<const Layout *>(o->layout);
    if ((owner && p->klass != owner) || p->mt != uvalue(v)->metatable) return nullptr;
#ifndef XZ_STANDARD
    if (!(p->mt->zlua_ic_cached & ZLUA_WATCH_XLUA)) return nullptr;
#endif
    return o;
}

int xzlua_published_index(const TValue *v) {
    const auto *o = receiver(v);
    return o ? o->index : -1;
}

void *xzlua_receiver(const TValue *v, const void *owner) {
    const auto *o = receiver(v,owner);
    return o ? o->receiver : nullptr;
}

int xzlua_vector_id(lua_State *L) { return xzlua_store(G(L))->tags[1]; }
void xzlua_compiled_event(lua_State *L) { ++xzlua_store(G(L))->compiledEvents; }
void xzlua_frame_hit(lua_State *L, int kind) {
    auto *p = xzlua_store(G(L));
    if (kind == EventAccess) ++p->eventCalls;
    else if (kind >= ConstructRecord && kind <= ReadRecord) ++p->recordCalls;
    else ++p->frameCalls;
}

LUA_API XZRecord *xzlua_record(lua_State *L, uint32_t type, const char *a, const char *b, const char *c, int floatHfa) {
    const auto &api = runtime();
    if (!api.available() || !api.valueSize || !api.fieldType || !api.typeEnum || !a || !b || !c) return nullptr;
    void *t = api.target(type);
    void *klass = t ? api.type(t) : nullptr;
    uint32_t align = 0;
    if (!klass || api.valueSize(klass,&align) != 12 || align != alignof(float)) return nullptr;
    const char *names[] = {a,b,c};
    const bool allFloat = floatHfa != 0;
    // Strict ABI whitelist: only homogeneous 3x float (XZ_ABI_FLOAT3) or homogeneous
    // 3x int32 (XZ_ABI_POD12). Reject mixed {float, int} structs so System V AMD64
    // eightbyte SSE/INTEGER register classification never corrupts trailing MethodInfo*.
    const int expectedEnum = allFloat ? 0x0c /* R4 */ : 0x08 /* I4 */;
    for (unsigned i = 0; i < 3; ++i) {
        if (api.member(klass,names[i],false,4) != sizeof(void*)*2+i*4) return nullptr;
        void *f = api.field(klass,names[i]);
        const void *ft = f ? api.fieldType(f) : nullptr;
        if (!ft || api.typeEnum(ft) != expectedEnum) return nullptr;
    }
    auto *p = layouts(L);
    if (!p) return nullptr;
    try { p->records.push_back({G(L), klass, nullptr, 0, allFloat ? XZ_ABI_FLOAT3 : XZ_ABI_POD12}); }
    catch (...) { return nullptr; }
    return &p->records.back();
}

// Equivalent to xLua's userdata/type-id checks on a packed return. Leave
// boxes, tables, custom conversion and errors to the ordinary reader.
LUA_API void *xzlua_packed_buffer(lua_State *L, int index, int reference, unsigned size) {
    if (reference <= 0) return nullptr;
    const TValue *v = zlua_index2value(L,index);
    if (!ttisfulluserdata(v)) return nullptr;
    Udata *u = uvalue(v);
    if (u->len != 8ull + size || !u->metatable) return nullptr;
    const TValue *id = luaH_getint(u->metatable,1);
    void *p = getudatamem(u);
    // ObjectTranslator writes the registry reference with lua_pushnumber.
    if (!ttisnumber(id) || nvalue(id) != reference || !xzlua_is_packed(p,u->len)) return nullptr;
    if (auto *plans = xzlua_store(G(L))) ++plans->packedBuffers;
    return p;
}

LUA_API void xzlua_record_ready(lua_State *L, XZRecord *record, int ref) {
    if (!record || record->owner != G(L) || record->mt || ref <= 0) return;
    const auto *v = luaH_getint(hvalue(&G(L)->l_registry),ref);
    if (!ttistable(v)) return;
    record->mt = hvalue(v);
    record->ref = ref;
}

static int attachFrame(lua_State *L, XZBound *closure, int kind, XZFrame frame) {
    if (!closure || closure->xzInvoke || kind < Notify || kind > NotifyEmpty || kind == SelectedRoute) return 0;
    if (closure->xzMethod && kind != IntegerOrText) return 0;
    if (kind >= ConstructRecord && kind <= ReadRecord && (!frame.record || frame.record->owner != G(L))) return 0;
    if ((kind == ConstructRecord || kind == CombineRecords) && frame.owner != frame.record->klass) return 0;
    auto &plans = xzlua_store(G(L))->frames;
    try { plans.push_back(frame); }
    catch (...) { return 0; }
    closure->xzMethod = &plans.back();
    closure->xzKind = (uint8_t)kind;
    return 1;
}

static const void *resolveMethod(uint32_t handle) {
    const auto &api = runtime();
    if (!api.available() || !api.method || !api.declaring) return nullptr;
    auto *reflection = api.target(handle);
    auto *method = reflection ? api.method(reflection) : nullptr;
    const void *entry = nullptr;
    if (method) memcpy(&entry,method,sizeof(entry));
    return entry ? method : nullptr;
}

LUA_API int xzlua_catalog_action(lua_State *L, int id, const void *method, int kind, void **error) {
    *error = nullptr;
    if (!method || !runtime().available() || L->hookmask || !ttisCclosure(L->ci->func))
        return ZLUA_TRAMP_MISS;
    const void *entry = nullptr;
    memcpy(&entry,method,sizeof(entry));
    auto *owner = runtime().declaring(method);
    if (!entry || !owner) return ZLUA_TRAMP_MISS;
    auto *c = xzlua_registered(L,clCvalue(L->ci->func),id);
    if (!c || c->xzSlot != id || c->xzKind || c->xzMethod || c->xzInvoke) return ZLUA_TRAMP_MISS;
    int status = xzlua_invoke_action(L,kind,method,owner,error);
    if (status == ZLUA_TRAMP_OK && !c->xzMethod) attachFrame(L,c,kind,{owner,method,nullptr});
    return status;
}

LUA_API int xzlua_try_action(lua_State *L, uint32_t handle, int kind, void **error) {
    *error = nullptr;
    if (L->hookmask || !ttisCclosure(L->ci->func)) return ZLUA_TRAMP_MISS;
    const auto *method = resolveMethod(handle);
    auto *owner = method ? runtime().declaring(method) : nullptr;
    if (!owner) return ZLUA_TRAMP_MISS;
    return xzlua_invoke_action(L,kind,method,owner,error);
}

LUA_API void xzlua_bind_event(lua_State *L, int slot, unsigned offset, uint32_t handle) {
    if (slot < 0 || offset > 1 || L->top <= L->ci->func+1 || !ttisCclosure(L->top-1)) return;
    auto *c = xzlua_bind_plan(L,clCvalue(L->top-1));
    if (!c || c->xzSlot >= 0 || xzlua_fixed_slot(xzlua_source(c)) != slot) return;
    const auto *method = resolveMethod(handle);
    if (method && layouts(L) && attachFrame(L,c,EventAccess,{nullptr,method,nullptr,offset}))
        c->xzSlot = slot;
}

LUA_API void xzlua_record_field(lua_State *L, Layout *p, XZRecord *record, const char *name) {
    if (!p || p->owner != G(L) || !name || !ttisCclosure(L->top-1)) return;
    auto offset = runtime().member(p->klass,name,false,12);
    if (offset != UINT32_MAX)
        attachFrame(L,xzlua_bind_plan(L,clCvalue(L->top-1)),ReadRecord,{p->klass,nullptr,record,offset});
}

// Validate the same concrete input shape on first exposure and on IC fill.
// The interpreter and generated code enforce tags, ranges and classes on hits.
static bool callShape(lua_State *L, int kind, const void *owner, int n, const TValue *args,
                      ZLuaICSlot *slot) {
    if (kind == ZLUA_IC_CALL_STATIC_I4_I4_R4)
        return n == 2 && xzlua_i32(args) && xzlua_i32(args+1);
    if (n != (kind == ZLUA_IC_CALL_INST_I4_I4_R4 ? 3 : 2)) return false;
    const auto match = [owner](const TValue *v) -> const Table * {
        return receiver(v,owner) ? uvalue(v)->metatable : nullptr;
    };
    slot->ptrD = match(args);
    if (!slot->ptrD) return false;
    slot->ptrF = owner;
    switch (kind) {
    case ZLUA_IC_CALL_INST_STR_R4:
        if (!runtime().text || !ttisstring(args+1)) return false;
        return xzlua_store(G(L))->strings.lookup(tsvalue(args+1)) || xzlua_valid_text(tsvalue(args+1));
    case ZLUA_IC_CALL_INST_I4_R4: return xzlua_i32(args+1);
    case ZLUA_IC_CALL_INST_I4_I4_R4: return xzlua_i32(args+1) && xzlua_i32(args+2);
    case ZLUA_IC_CALL_INST_OBJ_R4:
        slot->ptrE = match(args+1);
        slot->ptrG = owner;
        return slot->ptrE != nullptr;
#if ZLUA_VM_INLINE_VEC
    case ZLUA_IC_CALL_INST_V3_RV3:
        if (!ttis_zvec3(args+1) || rttype(args+1) != xzlua_store(G(L))->tags[1]) return false;
        slot->u32A = slot->u32B = rttype(args+1);
        return true;
#endif
    default: return false;
    }
}

// Tail calls and uncached calls keep a real C frame. Both Lua engines
// consume the same already selected method, with ordinary dispatch on miss.
int xzlua_execute_method(lua_State *L, const XZBound *c) {
    if (!c->xzMethod && !c->xzInvoke) return c->f(L);
    const auto *args = L->ci->func+1;
    const auto n = L->top-args;
    auto *p = xzlua_store(G(L));
    if (!p || p->codecsInvalidated) return c->f(L);
#ifdef XZ_STANDARD
    const void *owner = c->owner;
#else
    const void *owner = c->xzMethod ? runtime().declaring(c->xzMethod) : nullptr;
#endif
    int kind = c->xzInvoke ? ZLUA_IC_CALL_STATIC_I4_I4_R4 : c->xzKind;
    // A hit does not require a second lookup of the same receiver.
    if (kind == ZLUA_IC_CALL_INST_I4_R4) {
        if (n != 2 || !xzlua_i32(args+1)) return c->f(L);
        void *self = xzlua_receiver(args,owner);
        if (!self) return c->f(L);
        const int value = zlua_rt_call_inst_i4_r4(L,nullptr,c->xzMethod,self,(int)ivalue(args+1));
        ++p->methods;
        setivalue(L->top,value);
        ++L->top;
        return 1;
    }
    ZLuaICSlot check;
    if (!callShape(L,kind,owner,(int)n,args,&check)) return c->f(L);
    const void *m = c->xzMethod;
    int result;
    if (kind == ZLUA_IC_CALL_STATIC_I4_I4_R4)
        result = zlua_rt_call_static_i4_i4_r4(L,m ? nullptr : L,m ? m : c,(int)ivalue(args),(int)ivalue(args+1));
    else {
        void *self = xzlua_receiver(args,owner);
        switch (kind) {
        case ZLUA_IC_CALL_INST_I4_I4_R4:
            result = zlua_rt_call_inst_i4_i4_r4(L,nullptr,m,self,(int)ivalue(args+1),(int)ivalue(args+2)); break;
        case ZLUA_IC_CALL_INST_OBJ_R4:
            result = zlua_rt_call_inst_obj_r4(L,nullptr,m,self,xzlua_receiver(args+1,owner)); break;
        case ZLUA_IC_CALL_INST_STR_R4:
            result = zlua_rt_call_inst_str_r4(L,&p->strings,m,self,tsvalue(args+1)); break;
        default: return c->f(L);
        }
    }
    if (c->xzMethod) ++p->methods;
    lua_pushinteger(L,result);
    return 1;
}

LUA_API void xzlua_learn_route(lua_State *L, int id, uint32_t handle, int arity, int optional,
                              int fallback, uint32_t element) {
    const auto *func = L->ci->func;
    if (!ttisCclosure(func) || id < 0 || arity < 1 || arity > 3) return;
    // A successful single-result method leaves its result above the inputs.
    int n = int(L->top - func) - 2;
    if (n < 1 || n > 16 || !xzlua_i32(L->top-1)) return;
    if (element) {
        if (arity != 3 || optional) return;
    } else if (n != arity+1 && (!optional || n != arity)) return;
    auto *c = xzlua_registered(L,clCvalue(func),id);
    if (!c || c->xzSlot != id || c->xzInvoke || (c->xzKind && c->xzKind != SelectedRoute)) return;
    const auto *method = resolveMethod(handle);
    if (!method) return;
    const auto &api = runtime();
    const void *owner = api.declaring(method);
    if (!owner || !receiver(func+1,owner) || !xzlua_route_args(func+1,n,element != 0)) return;
    void *klass = nullptr;
    if (element) {
        void *t = api.target(element);
        if (!api.array || !api.text || !t || !(klass = api.type(t)) || !api.valueSize) return;
        uint32_t align = 0;
        if (api.valueSize(klass,&align) != sizeof(int32_t) || align != alignof(int32_t)) return;
    }
    auto *prev = static_cast<const XZRoute *>(c->xzMethod);
    for (auto *p = prev; p; p=p->next)
        if (p->count == n && p->element == klass) return;
    auto &routes = xzlua_store(G(L))->routes;
    try { routes.push_back({prev,owner,method,klass,n,arity,fallback}); }
    catch (...) { return; }
    c->xzMethod = &routes.back();
    c->xzKind = SelectedRoute;
}

// An array passed to C# may escape. Always allocate an exact-length array
// in the managed heap and copy only after validating every element.
void *xzlua_argument_array(void *element, const TValue *values, int count) {
    const auto &api = runtime();
    auto *array = static_cast<uint8_t *>(api.array(element,static_cast<uintptr_t>(count)));
    if (array) {
        auto *data = reinterpret_cast<int32_t *>(array+api.header());
        for (int i=0; i<count; ++i) data[i] = int32_t(ivalue(values+i));
    }
    return array;
}


LUA_API int xzlua_learn(lua_State *L, int id, uint32_t handle, int signature, int n, XZRecord *record) {
    const auto &api = runtime();
    auto *func = L->ci->func;
    if (!ttisCclosure(func) ||
        L->top - func <= n || n < 1 || n > 4) return 0;
    auto *c = xzlua_registered(L,clCvalue(func),id);
    if (!c || c->xzSlot != id || c->xzInvoke || c->xzKind >= Notify) return 0;
    const auto *method = resolveMethod(handle);
    if (!method) return 0;
    const void *owner = api.declaring(method);
    ZLuaICSlot check{};
    if (!owner || !layouts(L)) return 0;
    if (signature >= Notify) return attachFrame(L,c,signature,{owner,method,record});
    if (!callShape(L,signature,owner,n,func+1,&check)) return 0;
    if (c->xzMethod) {
        // Keep the two disjoint targets only after the managed selector has
        // proved both. Existing single-tag ICs remain valid for their own tag.
        if (api.declaring(c->xzMethod) != owner) return 0;
        const auto integer = ZLUA_IC_CALL_INST_I4_R4, text = ZLUA_IC_CALL_INST_STR_R4;
        if (c->xzKind == integer && signature == text)
            return attachFrame(L,c,IntegerOrText,{owner,c->xzMethod,nullptr,0,method});
        if (c->xzKind == text && signature == integer)
            return attachFrame(L,c,IntegerOrText,{owner,method,nullptr,0,c->xzMethod});
        return 0;
    }
#ifdef XZ_STANDARD
    c->owner = owner;
#endif
    c->xzMethod = method;
    c->xzKind = (uint8_t)signature;
    return 1;
}

#ifndef XZ_STANDARD
int xzlua_method_ic(lua_State *L, const CClosure *fn, int n, const TValue *args, ZLuaICSlot *slot) {
    if (auto *p = xzlua_store(G(L)); p && p->codecsInvalidated) return 0;
    if (fn->xzKind == EventAccess && n == 3) {
        auto *plan = static_cast<const XZFrame *>(fn->xzMethod);
        int sign = xzlua_event_sign(args+1);
        const auto *o = receiver(args);
        if (!sign || !plan->offset || !ttisfunction(args+2) || !o || o->index < 0) return 0;
        auto *layout = static_cast<const Layout *>(o->layout);
        slot->kind = ZLUA_IC_CALL_EVENT;
        slot->ptrB = fn;
        slot->ptrC = plan;
        slot->ptrD = uvalue(args)->metatable;
        slot->ptrF = layout->klass;
        slot->aux16 = sign > 0 ? '+' : '-';
        // The signed slot is a hint only. Dispatch validates object identity
        // against the current pool before invoking a possibly reentrant accessor.
        slot->ptrE = reinterpret_cast<const void *>(sign*(intptr_t(o->index)+1));
        return 1;
    }
    int kind = fn->xzKind;
    const auto *m = fn->xzMethod;
    if (kind == IntegerOrText && n == 2) {
        const auto *plan = static_cast<const XZFrame *>(m);
        kind = ttisstring(args+1) ? ZLUA_IC_CALL_INST_STR_R4 : ZLUA_IC_CALL_INST_I4_R4;
        m = ttisstring(args+1) ? plan->textMethod : plan->method;
    }
    if (kind >= XZ_FRAME_CALL || !m || !callShape(L,kind,runtime().declaring(m),n,args,slot)) return 0;
    slot->kind = (uint8_t)kind;
    if (kind == ZLUA_IC_CALL_STATIC_I4_I4_R4) {
        slot->ptrB = nullptr;
        slot->ptrC = m;
    } else {
        if (kind == ZLUA_IC_CALL_INST_STR_R4) slot->ptrB = &xzlua_store(G(L))->strings;
        else memcpy(&slot->ptrB,m,sizeof(void *));
        slot->ptrC = m;
    }
    ++xzlua_store(G(L))->methods;
    return 1;
}
#endif
}

#include "native_types.inl"

extern "C" {
int xlua_tryget_cachedud(lua_State *, int, int);

// Initialize per-LuaEnv native object store (using C#'s 1-element bridgeBox[]).
LUA_API int xzlua_pool_init(lua_State *L, uint32_t boxHandle, int cacheRef, uint32_t unityTypeHandle) {
    const auto &api = runtime();
    if (!api.nativePoolReady() || !boxHandle || !cacheRef) return 0;
    auto *p = layouts(L);
    if (!p) return 0;
    void *box = api.target(boxHandle);
    if (!box) return 0;
    auto &store = p->objectStore;
    store.boxHandle = boxHandle;
    store.boxPtr = box;
    store.arrayHeader = api.header();
    store.cacheRef = cacheRef;
    if (unityTypeHandle) {
        void *ut = api.target(unityTypeHandle);
        store.unityObjClass = ut ? api.type(ut) : nullptr;
    }
    store.active = true;
    return 1;
}

// Single-point retirement invariant: whenever a pool slot's rooted Il2CppObject*
// is cleared or replaced (via ObjectPool.Check, Replace, Remove, Clear, or Shutdown),
// immediately invalidate any borrowed XZObject::receiver via BOTH the direct non-owning
// slot backpointer (survives Lua incremental GC atomic() clearing weak table cacheRef!)
// AND the weak-value registry[cacheRef][slot] table, without allocating or pushing.
static void retireObjectPtr(lua_State *L, XZObject *o, int expectedSlot) {
    if (!o || o->magic != XZ_OBJECT_MAGIC) return;
    if (expectedSlot >= 0 && o->index != expectedSlot) return;
#ifndef XZ_STANDARD
    if (o->receiver) zlua_ic_invalidate_if_in_jit(L);
#endif
    o->receiver = nullptr;
    o->layout = nullptr;
}

static void retireCachedSlot(lua_State *L, int cacheRef, int slot, XZObject *takenUdata = nullptr) {
    if (!L || slot < 0) return;
    if (takenUdata) retireObjectPtr(L, takenUdata, slot);
    if (auto *p = xzlua_store(G(L))) {
        XZObject *direct = nullptr;
        if (p->objectStore.active) {
            direct = p->objectStore.takeUdata(slot);
        } else {
            const uintptr_t key = static_cast<uintptr_t>(slot) + 1;
            direct = static_cast<XZObject *>(p->slotToUdata.find(key));
            if (direct) p->slotToUdata.remove(key);
        }
        if (direct && direct != takenUdata) retireObjectPtr(L, direct, slot);
    }
    if (cacheRef <= 0) return;
    const TValue *regVal = &G(L)->l_registry;
    if (!ttistable(regVal)) return;
    const TValue *cacheVal = luaH_getint(hvalue(regVal), cacheRef);
    if (!ttistable(cacheVal)) return;
    const TValue *udVal = luaH_getint(hvalue(cacheVal), slot);
    if (!ttisfulluserdata(udVal)) return;
    Udata *u = uvalue(udVal);
    if (u->len != sizeof(XZObject)) return;
    retireObjectPtr(L, reinterpret_cast<XZObject *>(getudatamem(u)), slot);
}

static void retireAllActiveSlots(lua_State *L, XZLayouts *p) {
    auto &store = p->objectStore;
    const int total = store.count;
    const int cacheRef = store.cacheRef;
    for (int i = 0; i < total; ++i) {
        void *obj = nullptr;
        XZObject *u = store.takeUdata(i);
        if (u || (store.tryGet(i, obj) && obj)) {
            retireCachedSlot(L, cacheRef, i, u);
        }
    }
}

LUA_API void xzlua_pool_shutdown(lua_State *L) {
    auto *p = xzlua_store(G(L));
    if (!p) return;
    if (p->objectStore.active) retireAllActiveSlots(L, p);
    p->objectStore.clear();
    p->objectStore.boxHandle = 0;
    p->objectStore.boxPtr = nullptr;
    p->objectStore.active = false;
}

LUA_API int xzlua_pool_add(lua_State *L, int trackReverse, int managedCleanup) {
    auto *p = xzlua_store(G(L));
    if (!p || !p->objectStore.active) return -1;
    void *obj = p->objectStore.readBox();
    return p->objectStore.add(obj, trackReverse != 0, managedCleanup != 0);
}

LUA_API int xzlua_pool_find(lua_State *L) {
    auto *p = xzlua_store(G(L));
    if (!p || !p->objectStore.active) return -1;
    void *obj = p->objectStore.readBox();
    int slot = -1;
    return p->objectStore.reverse.find(obj, slot) ? slot : -1;
}

LUA_API int xzlua_pool_try_push_cached(lua_State *L) {
    auto *p = xzlua_store(G(L));
    if (!p || !p->objectStore.active) return 0;
    void *obj = p->objectStore.readBox();
    int slot = -1;
    if (!p->objectStore.reverse.find(obj, slot)) return 0;
    return xlua_tryget_cachedud(L, slot, p->objectStore.cacheRef);
}

LUA_API int xzlua_pool_get(lua_State *L, int index) {
    auto *p = xzlua_store(G(L));
    if (!p || !p->objectStore.active) return 0;
    void *obj = nullptr;
    if (!p->objectStore.tryGet(index, obj)) return 0;
    p->objectStore.writeBox(obj);
    return 1;
}

LUA_API void xzlua_retire_slot(lua_State *L, int cacheRef, int slot) {
    retireCachedSlot(L, cacheRef, slot);
}

LUA_API int xzlua_pool_replace(lua_State *L, int index, int clearReverse) {
    auto *p = xzlua_store(G(L));
    if (!p || !p->objectStore.active) return 0;
    void *newObj = p->objectStore.readBox();
    void *oldObj = nullptr;
    if (!p->objectStore.replace(index, newObj, oldObj)) return 0;
    if (oldObj && oldObj != newObj) retireCachedSlot(L, p->objectStore.cacheRef, index);
    if (clearReverse && oldObj && oldObj != newObj) p->objectStore.reverse.removeIf(oldObj, index);
    if (clearReverse && newObj && oldObj != newObj) {
        const auto &api = runtime();
        void *klass = api.klass ? api.klass(newObj) : nullptr;
        bool isValue = klass && api.classIsValueType && api.classIsValueType(klass);
        int existing = -1;
        if (!isValue && !p->objectStore.reverse.find(newObj, existing))
            p->objectStore.reverse.set(newObj, index);
    }
    p->objectStore.writeBox(oldObj);
    return 1;
}

LUA_API int xzlua_pool_remove(lua_State *L, int index, int collectReverse) {
    auto *p = xzlua_store(G(L));
    if (!p || !p->objectStore.active) return 0;
    void *oldObj = nullptr;
    bool hadCleanup = false;
    XZObject *takenUdata = nullptr;
    if (!p->objectStore.remove(index, oldObj, hadCleanup, &takenUdata)) return 0;
    if (oldObj || takenUdata) retireCachedSlot(L, p->objectStore.cacheRef, index, takenUdata);
    if (collectReverse && oldObj) p->objectStore.reverse.removeIf(oldObj, index);
    p->objectStore.writeBox(oldObj);
    return 1;
}

LUA_API void xzlua_pool_clear(lua_State *L) {
    auto *p = xzlua_store(G(L));
    if (!p || !p->objectStore.active) return;
    retireAllActiveSlots(L, p);
    auto &store = p->objectStore;
    void *savedBox = store.boxPtr;
    uint32_t savedHdr = store.arrayHeader;
    void *savedUnity = store.unityObjClass;
    int savedCache = store.cacheRef;
    store.clear();
    store.boxPtr = savedBox;
    store.arrayHeader = savedHdr;
    store.unityObjClass = savedUnity;
    store.cacheRef = savedCache;
    store.active = true;
}

LUA_API void xzlua_pool_remove_reverse(lua_State *L, int expectedSlot) {
    auto *p = xzlua_store(G(L));
    if (!p || !p->objectStore.active) return;
    void *obj = p->objectStore.readBox();
    if (!obj) return;
    if (expectedSlot < 0) p->objectStore.reverse.remove(obj);
    else p->objectStore.reverse.removeIf(obj, expectedSlot);
}

LUA_API void xzlua_pool_mark_cleanup(lua_State *L, int index) {
    auto *p = xzlua_store(G(L));
    if (p && p->objectStore.active) p->objectStore.markManagedCleanup(index);
}

LUA_API void xzlua_pool_trim(lua_State *L) {
    auto *p = xzlua_store(G(L));
    if (p && p->objectStore.active) p->objectStore.reverse.trim();
}

LUA_API int xzlua_pool_check_next(lua_State *L, int checkPos, int maxCheck, int *outNextPos, int *outScanned) {
    auto *p = xzlua_store(G(L));
    if (!p || !p->objectStore.active || p->objectStore.count == 0 || p->objectStore.unityLive == 0 || maxCheck <= 0) {
        if (outNextPos) *outNextPos = 0;
        if (outScanned) *outScanned = 0;
        return -1;
    }
    auto &store = p->objectStore;
    const int n = store.count;
    const int limit = maxCheck < n ? maxCheck : n;
    int pos = ((checkPos % n) + n) % n;
    int scanned = 0;
    while (scanned < limit) {
        const int id = pos >> kObjPageShift;
        const auto *page = store.pages[id];
        if (!page->slots) {
            int skip = kObjPageSize - (pos & kObjPageMask);
            if (pos + skip > n) skip = n - pos;
            if (scanned + skip > limit) skip = limit - scanned;
            scanned += skip;
            pos = (pos + skip) % n;
            continue;
        }
        const int s = pos & kObjPageMask;
        ++scanned;
        const int nextPos = (pos + 1) % n;
        if (NativeObjectStore::testBit(page->liveBits, s) &&
            NativeObjectStore::testBit(page->unityBits, s) && page->slots[s]) {
            store.writeBox(page->slots[s]);
            if (outNextPos) *outNextPos = nextPos;
            if (outScanned) *outScanned = scanned;
            return pos;
        }
        pos = nextPos;
    }
    if (outNextPos) *outNextPos = pos;
    if (outScanned) *outScanned = scanned;
    return -1;
}

// Stage 1 (right after OpenLib, before init_xlua captures xlua.import_type):
// wrap xlua.import_type with xzlua_native_import_type (protected against LUA_ERRMEM
// and using raw _G access so strict global __index metatables cannot interfere).
LUA_API int xzlua_install_import_type(lua_State *L) {
    const auto &api = runtime();
    if (!api.nativeTypesReady()) return 0;
    auto *p = layouts(L);
    if (!p || !p->objectStore.active || !lua_checkstack(L, 6)) return 0;
    int installed = 0;
    int savedRef = LUA_NOREF;
    if (!runLuaProtected(L, [&](lua_State *s) {
        lua_rawgeti(s, LUA_REGISTRYINDEX, LUA_RIDX_GLOBALS);
        if (!lua_istable(s, -1)) { lua_pop(s, 1); return; }
        lua_pushlstring(s, "xlua", 4);
        lua_rawget(s, -2);
        lua_remove(s, -2);
        if (!lua_istable(s, -1)) { lua_pop(s, 1); return; }
        lua_pushlstring(s, "import_type", 11);
        lua_rawget(s, -2);
        if (!lua_isfunction(s, -1)) { lua_pop(s, 2); return; }
        savedRef = luaL_ref(s, LUA_REGISTRYINDEX);
        lua_pushlstring(s, "import_type", 11);
        lua_pushcclosure(s, xzlua_native_import_type, 0);
        lua_rawset(s, -3);
        lua_pop(s, 1);
        installed = 1;
    })) {
        if (savedRef != LUA_NOREF)
            runLuaProtected(L, [&](lua_State *s) { luaL_unref(s, LUA_REGISTRYINDEX, savedRef); });
        return 0;
    }
    if (installed) p->importTypeRef = savedRef;
    return installed;
}

// Stage 2 (end of LuaEnv ctor): save fallback refs and activate native discovery.
// Stack top on entry: [objectType, gcMeta, toStringMeta, materializeFn]
LUA_API int xzlua_types_init(lua_State *L, void *objectTypeHandle, void *runtimeTypeClassHandle,
                             const char *primaryAssembly, int freshStrings) {
    const auto &api = runtime();
    if (!api.nativeTypesReady() || !objectTypeHandle) return 0;
    auto *p = layouts(L);
    if (!p || !p->objectStore.active || !p->importTypeRef || lua_gettop(L) < 4 || !lua_checkstack(L, 4)) return 0;
    void *objKlass = api.classFromType(objectTypeHandle);
    if (!objKlass) return 0;
    void *rtKlass = runtimeTypeClassHandle ? api.classFromType(runtimeTypeClassHandle) : nullptr;
    if (primaryAssembly && *primaryAssembly) {
        try { p->primaryAssembly.assign(primaryAssembly); }
        catch (...) {}
    }
    int matRef = LUA_NOREF, strRef = LUA_NOREF, gcRef = LUA_NOREF, objRef = LUA_NOREF;
    if (!runLuaProtected(L, [&](lua_State *s) {
        // Pop 4 refs in reverse order from top of stack.
        matRef = luaL_ref(s, LUA_REGISTRYINDEX);
        strRef = luaL_ref(s, LUA_REGISTRYINDEX);
        gcRef = luaL_ref(s, LUA_REGISTRYINDEX);
        objRef = luaL_ref(s, LUA_REGISTRYINDEX);
    })) {
        runLuaProtected(L, [&](lua_State *s) {
            if (matRef != LUA_NOREF) luaL_unref(s, LUA_REGISTRYINDEX, matRef);
            if (strRef != LUA_NOREF) luaL_unref(s, LUA_REGISTRYINDEX, strRef);
            if (gcRef != LUA_NOREF) luaL_unref(s, LUA_REGISTRYINDEX, gcRef);
            if (objRef != LUA_NOREF) luaL_unref(s, LUA_REGISTRYINDEX, objRef);
        });
        return 0;
    }
    p->objectClass = objKlass;
    p->runtimeTypeClass = rtKlass;
    p->materializeRef = matRef;
    p->toStringMetaRef = strRef;
    p->gcMetaRef = gcRef;
    p->objectTypeRef = objRef;
    p->freshStrings = freshStrings != 0;
    p->typesReady = true;
    return 1;
}

LUA_API void xzlua_types_exclude(lua_State *L, void *runtimeTypeHandle) {
    auto *p = xzlua_store(G(L));
    const auto &api = runtime();
    if (!p || !runtimeTypeHandle || !api.classFromType) return;
    void *klass = api.classFromType(runtimeTypeHandle);
    if (klass) p->excludedClasses.set(reinterpret_cast<uintptr_t>(klass), reinterpret_cast<void *>(1));
}

extern "C" void *xzlua_il2cpp_type_object(void *(*typeObject)(const void *), const void *il2cppType, void **error);

// Check if a CLR Type (by RuntimeTypeHandle) was already natively registered,
// or optionally register it natively if eligible and not excluded.
// Uses lua_pcall protection so no Lua error/longjmp can ever escape across P/Invoke.
LUA_API int xzlua_find_native_type(lua_State *L, void *runtimeTypeHandle, int allowCreate, Layout **outLayout) {
    if (outLayout) *outLayout = nullptr;
    auto *p = xzlua_store(G(L));
    const auto &api = runtime();
    if (!p || !runtimeTypeHandle || !api.classFromType) return 0;
    void *klass = api.classFromType(runtimeTypeHandle);
    if (!klass) return 0;
    auto *plan = static_cast<Layout *>(p->classToLayout.find(reinterpret_cast<uintptr_t>(klass)));
    if (!plan && allowCreate && p->typesReady && p->objectStore.active && !L->hookmask && api.className) {
        const char *name = api.className(klass);
        const char *ns = api.classNamespace ? api.classNamespace(klass) : nullptr;
        if (name && *name) {
            bool created = false;
            try {
                std::string fqn;
                if (ns && *ns) { fqn = ns; fqn.push_back('.'); fqn += name; }
                else fqn = name;
                if (!hasSpecialTypeChar(fqn.c_str(), fqn.size()))
                    created = tryRegisterNativeTypeProtected(L, p, klass, fqn.c_str(), fqn.size());
            } catch (...) {
                created = false;
            }
            if (created)
                plan = static_cast<Layout *>(p->classToLayout.find(reinterpret_cast<uintptr_t>(klass)));
        }
    }
    if (!plan || !plan->nativeType) return 0;
    if (outLayout) *outLayout = plan;
    return plan->typeId;
}

// Push the GC-rooted native cls table (via LUA_REGISTRYINDEX[plan->clsRef]) onto the
// Lua stack so adoption never resurrects a collected Table* after xlua.setclass / CS.T = nil.
LUA_API int xzlua_push_native_cls(lua_State *L, int typeId) {
    auto *p = xzlua_store(G(L));
    if (!p || !lua_checkstack(L, 2)) return 0;
    auto *plan = static_cast<Layout *>(p->typeIdToLayout.find(static_cast<uintptr_t>(typeId) + 1));
    if (!plan || plan->clsRef == LUA_NOREF) return 0;
    lua_rawgeti(L, LUA_REGISTRYINDEX, plan->clsRef);
    if (!lua_istable(L, -1)) {
        lua_pop(L, 1);
        return 0;
    }
    return 1;
}

// Atomically adopt a natively registered type into xLua's full 4-table contract:
// LuaIndexs, LuaNewIndexs, LuaClassIndexs, LuaClassNewIndexs, CS[type] = cls,
// cls.UnderlyingSystemType, and clsMeta.__index/__newindex.
// Protected against LUA_ERRMEM across P/Invoke.
// Stack on entry (not popped): [..., type, cls, cls_index, cls_newindex]
LUA_API int xzlua_adopt_native_type(lua_State *L, int typeId) {
    auto *p = xzlua_store(G(L));
    if (!p) return 0;
    auto *plan = static_cast<Layout *>(p->typeIdToLayout.find(static_cast<uintptr_t>(typeId) + 1));
    if (!plan) return 0;
    const int top = lua_gettop(L);
    if (top < 4 || !lua_checkstack(L, 12)) return 0;
    const int typeIdx = top - 3;
    const int clsIdx = top - 2;
    const int clsIndexIdx = top - 1;
    const int clsNewIndexIdx = top;

    const bool ok = runLuaProtected(L, [&](lua_State *s) {
        lua_rawgeti(s, LUA_REGISTRYINDEX, typeId);
        const int mtIdx = lua_gettop(s);
        if (lua_istable(s, mtIdx)) {
            lua_pushlstring(s, "LuaIndexs", 9);
            lua_rawget(s, LUA_REGISTRYINDEX);
            if (lua_istable(s, -1)) {
                lua_pushvalue(s, typeIdx);
                lua_pushlstring(s, "__index", 7);
                lua_rawget(s, mtIdx);
                lua_rawset(s, -3);
            }
            lua_pop(s, 1);

            lua_pushlstring(s, "LuaNewIndexs", 12);
            lua_rawget(s, LUA_REGISTRYINDEX);
            if (lua_istable(s, -1)) {
                lua_pushvalue(s, typeIdx);
                lua_pushlstring(s, "__newindex", 10);
                lua_rawget(s, mtIdx);
                lua_rawset(s, -3);
            }
            lua_pop(s, 1);
        }

        lua_pushlstring(s, "LuaClassIndexs", 14);
        lua_rawget(s, LUA_REGISTRYINDEX);
        if (lua_istable(s, -1)) {
            lua_pushvalue(s, typeIdx);
            lua_pushvalue(s, clsIndexIdx);
            lua_rawset(s, -3);
        }
        lua_pop(s, 1);

        lua_pushlstring(s, "LuaClassNewIndexs", 17);
        lua_rawget(s, LUA_REGISTRYINDEX);
        if (lua_istable(s, -1)) {
            lua_pushvalue(s, typeIdx);
            lua_pushvalue(s, clsNewIndexIdx);
            lua_rawset(s, -3);
        }
        lua_pop(s, 1);

        if (lua_istable(s, clsIdx)) {
            lua_pushlstring(s, "UnderlyingSystemType", 20);
            lua_pushvalue(s, typeIdx);
            lua_rawset(s, clsIdx);

            // Populate CS[typeof(T)] = cls via registry["xlua_csharp_namespace"] (matches Utils.SetCSTable).
            lua_pushlstring(s, "xlua_csharp_namespace", 21);
            lua_rawget(s, LUA_REGISTRYINDEX);
            if (lua_istable(s, -1)) {
                lua_pushvalue(s, typeIdx);
                lua_pushvalue(s, clsIdx);
                lua_rawset(s, -3);
            }
            lua_pop(s, 1);

            // Replace clsMeta.__index / __newindex LAST so any earlier OOM leaves
            // xzlua_native_cls_index intact for clean retry.
            if (lua_getmetatable(s, clsIdx)) {
                lua_pushlstring(s, "__index", 7);
                lua_pushvalue(s, clsIndexIdx);
                lua_rawset(s, -3);
                lua_pushlstring(s, "__newindex", 10);
                lua_pushvalue(s, clsNewIndexIdx);
                lua_rawset(s, -3);
                lua_pop(s, 1);
            }
        }
        lua_settop(s, top);
    });
    if (ok) plan->materialized = true;
    return ok ? 1 : 0;
}

// Materialize a native type by typeId into bridgeBox[0] (for GetTypeOf / HandleMaterialize).
LUA_API int xzlua_type_by_id(lua_State *L, int typeId) {
    auto *p = xzlua_store(G(L));
    const auto &api = runtime();
    if (!p || !p->objectStore.active || !api.classType || !api.typeObject) return 0;
    auto *plan = static_cast<Layout *>(p->typeIdToLayout.find(static_cast<uintptr_t>(typeId) + 1));
    if (!plan) return 0;
    const void *il2cppType = api.classType(plan->klass);
    void *error = nullptr;
    void *typeObj = il2cppType ? xzlua_il2cpp_type_object(api.typeObject, il2cppType, &error) : nullptr;
    if (!typeObj) return 0;
    p->objectStore.writeBox(typeObj);
    return 1;
}
// Runtime IL2CPP ABI self-probe fuse (called once per process before enabling
// native fast paths). Protects against Unity / IL2CPP version drift (e.g. Unity 6 /
// IL2CPP v31+), calling conventions (Win64 sret vs ARM64 HFA/POD12), and cross-DSO
// C++ exception unwinding/RTTI matching (Il2CppExceptionWrapper).
LUA_API int xzlua_probe_abi(uint32_t sentinelObjHandle,
                            uint32_t sentinelTypeHandle,
                            uint32_t sentinelArrayHandle,
                            uint32_t addMethodHandle,
                            uint32_t vecMethodHandle,
                            uint32_t pod12MethodHandle,
                            uint32_t throwMethodHandle,
                            uint32_t *outMask) {
    uint32_t mask = 0;
    const auto &api = runtime();
    if (api.available() && api.method) mask |= 0x01u;
    void *obj = nullptr;
    void *klass = nullptr;
    if ((mask & 0x01u) != 0) {
        obj = api.target(sentinelObjHandle);
        void *typeObj = api.target(sentinelTypeHandle);
        klass = typeObj ? api.type(typeObj) : nullptr;
        if (obj && klass && api.klass(obj) == klass) mask |= 0x02u;
        if ((mask & 0x02u) != 0) {
            const uint32_t off = api.member(klass, "Magic", false, 4);
            if (off != UINT32_MAX) {
                int32_t magic = 0;
                memcpy(&magic, static_cast<const uint8_t *>(obj) + off, sizeof(magic));
                if (magic == 0x13572468) mask |= 0x04u;
            }
        }
        void *arr = api.target(sentinelArrayHandle);
        if (arr) {
            const auto *bytes = static_cast<const uint8_t *>(arr);
            uintptr_t len = 0;
            memcpy(&len, bytes + api.length(), sizeof(len));
            if (len == 3) {
                int32_t elems[3]{};
                memcpy(elems, bytes + api.header(), sizeof(elems));
                if (elems[0] == 11 && elems[1] == 22 && elems[2] == 33) mask |= 0x08u;
            }
        }
        auto resolveM = [&](uint32_t h) -> const void * {
            void *r = api.target(h);
            return r ? api.method(r) : nullptr;
        };
        const bool hasGuard = xzlua_has_il2cpp_pcall() != 0;
        if (hasGuard) mask |= 0x400u;
        // On separate-DSO ELF targets (Android/Linux libxlua.so with hidden static C++
        // EH runtime), never throw a live cross-DSO Il2CppExceptionWrapper without the
        // in-DSO trampoline registered — fail closed cleanly to managed C# instead.
#if (defined(__ANDROID__) || defined(__linux__)) && !defined(XZLUA_STATIC_LIB)
        const bool canThrowProbe = hasGuard;
        const uint32_t requiredMask = 0x67Fu;
#else
        const bool canThrowProbe = true;
        const uint32_t requiredMask = 0x27Fu;
#endif
        if ((mask & 0x02u) != 0) {
            xzlua_probe_invoke(resolveM(addMethodHandle), resolveM(vecMethodHandle),
                               resolveM(pod12MethodHandle),
                               canThrowProbe ? resolveM(throwMethodHandle) : nullptr,
                               obj, &mask);
        }
        if (api.nativePoolReady()) mask |= 0x80u;
        if (api.nativeTypesReady()) mask |= 0x100u;
        if (outMask) *outMask = mask;
        return ((mask & requiredMask) == requiredMask) ? 1 : 0;
    }
    if (outMask) *outMask = mask;
    return 0;
}
}

#ifdef XZ_STANDARD
#include "standard_dispatch.inl"
#endif

// Comprehensive native C++ fault-injection, exhaustive OOM sweep, Lua __gc re-entrancy,
// page-tail retirement, freeobj unlink, GC-root liveness, cross-DSO EH, and ASan UAF harness.
// Dynamically loads xlua.dll (D+ bridge / E1 aot / E2 jit) and injects a deterministic
// mock IL2CPP C API via xzlua_set_symbol_resolver + xzlua_set_il2cpp_pcall.

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
using DynLibHandle = HMODULE;
static DynLibHandle openDynLib(const char *path) { return LoadLibraryA(path); }
static void *getDynSym(DynLibHandle h, const char *name) { return reinterpret_cast<void *>(GetProcAddress(h, name)); }
#else
#include <dlfcn.h>
using DynLibHandle = void *;
static DynLibHandle openDynLib(const char *path) { return dlopen(path, RTLD_NOW | RTLD_LOCAL); }
static void *getDynSym(DynLibHandle h, const char *name) { return dlsym(h, name); }
#endif

#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <vector>

// ---------------------------------------------------------------------------
// Minimal Lua 5.3 / XZLua ABI definitions
// ---------------------------------------------------------------------------
struct lua_State;
typedef double lua_Number;
typedef long long lua_Integer;
typedef int (*lua_CFunction)(lua_State *L);
typedef void *(*lua_Alloc)(void *ud, void *ptr, size_t osize, size_t nsize);
typedef void *(*XZSymbolResolver)(const char *name);

static constexpr int LUA_REGISTRYINDEX = -1001000;
static constexpr int LUA_RIDX_GLOBALS = 2;
static constexpr int LUA_TNIL = 0;
static constexpr int LUA_TBOOLEAN = 1;
static constexpr int LUA_TLIGHTUSERDATA = 2;
static constexpr int LUA_TNUMBER = 3;
static constexpr int LUA_TSTRING = 4;
static constexpr int LUA_TTABLE = 5;
static constexpr int LUA_TFUNCTION = 6;
static constexpr int LUA_TUSERDATA = 7;
static constexpr int LUA_GCCOLLECT = 2;
static constexpr int LUA_GCSETPAUSE = 6;
static constexpr int LUA_GCSETSTEPMUL = 7;
static constexpr int LUA_GCSTEP = 5;
#include "../native/object.h"

struct LuaApi {
    lua_State *(*newstate)(lua_Alloc f, void *ud);
    lua_State *(*newstate_default)();
    int (*alloc_stats)(lua_State *L, size_t *outSlabs, size_t *outSlabBytes, size_t *outUsedBlocks);
    const void *(*topointer)(lua_State *L, int idx);
    void (*openlibs)(lua_State *L);
    void (*close)(lua_State *L);
    int (*gettop)(lua_State *L);
    void (*settop)(lua_State *L, int idx);
    void (*pushvalue)(lua_State *L, int idx);
    int (*type)(lua_State *L, int idx);
    lua_Integer (*tointegerx)(lua_State *L, int idx, int *isnum);
    lua_Number (*tonumberx)(lua_State *L, int idx, int *isnum);
    const char *(*tolstring)(lua_State *L, int idx, size_t *len);
    void *(*touserdata)(lua_State *L, int idx);
    void (*pushnil)(lua_State *L);
    void (*pushinteger)(lua_State *L, lua_Integer n);
    void (*pushnumber)(lua_State *L, lua_Number n);
    const char *(*pushlstring)(lua_State *L, const char *s, size_t len);
    void (*pushcclosure)(lua_State *L, lua_CFunction fn, int n);
    void (*pushboolean)(lua_State *L, int b);
    void (*pushlightuserdata)(lua_State *L, void *p);
    void (*createtable)(lua_State *L, int narr, int nrec);
    void *(*newuserdata)(lua_State *L, size_t sz);
    int (*getmetatable)(lua_State *L, int objindex);
    int (*setmetatable)(lua_State *L, int objindex);
    int (*rawget)(lua_State *L, int idx);
    int (*rawgeti)(lua_State *L, int idx, lua_Integer n);
    void (*rawset)(lua_State *L, int idx);
    void (*rawseti)(lua_State *L, int idx, lua_Integer n);
    int (*getfield)(lua_State *L, int idx, const char *k);
    void (*setfield)(lua_State *L, int idx, const char *k);
    void (*setglobal)(lua_State *L, const char *name);
    int (*getglobal)(lua_State *L, const char *name);
    int (*ref)(lua_State *L, int t);
    void (*unref)(lua_State *L, int t, int ref);
    int (*gc)(lua_State *L, int what, int data);
    int (*loadstring)(lua_State *L, const char *s);
    int (*xluaL_loadbuffer)(lua_State *L, const char *buff, int size, const char *name);
    int (*pcallk)(lua_State *L, int nargs, int nresults, int errfunc, ptrdiff_t ctx, int (*k)(lua_State *, int, ptrdiff_t));
    void (*open_xlua)(lua_State *L);

    // XZLua native bridge exports
    void (*set_symbol_resolver)(XZSymbolResolver r);
    void (*set_il2cpp_pcall)(void *fn);
    int (*inline_vectors)();
    int (*pool_init)(lua_State *L, uint32_t boxHandle, int cacheRef, uint32_t unityTypeHandle);
    void (*pool_shutdown)(lua_State *L);
    int (*pool_add)(lua_State *L, int trackReverse, int managedCleanup);
    int (*pool_find)(lua_State *L);
    int (*pool_get)(lua_State *L, int index);
    int (*pool_replace)(lua_State *L, int index, int clearReverse);
    int (*pool_remove)(lua_State *L, int index, int collectReverse);
    void (*pool_clear)(lua_State *L);
    void (*invalidate_codecs)(lua_State *L);
    uint64_t (*layout_count)(lua_State *L, int kind);
    void *(*layout)(lua_State *L, uint32_t typeHandle, int mt, int cls);
    void (*field)(void *plan, const char *name, const char *field, int element, int shared, int writable);
    void (*publish_class)(lua_State *L, void *plan, int methods);
    void (*xlua_pushcsobj)(lua_State *L, int key, int meta_ref, int need_cache, int cache_ref);
    int (*open_i64lib)(lua_State *L);
    void (*retire_slot)(lua_State *L, int cacheRef, int slot);
    void (*attach)(lua_State *L, void *plan, uint32_t handle, int key);
    void (*detach)(lua_State *L, int index, int finalizing);
    int (*install_import_type)(lua_State *L);
    int (*types_init)(lua_State *L, void *objectTypeHandle, void *runtimeTypeClassHandle,
                      const char *primaryAssembly, int freshStrings);
    void (*types_exclude)(lua_State *L, void *runtimeTypeHandle);
    int (*find_native_type)(lua_State *L, void *runtimeTypeHandle, int allowCreate, void **outLayout);
    int (*push_native_cls)(lua_State *L, int typeId);
    int (*adopt_native_type)(lua_State *L, int typeId);
    void (*vector_class)(lua_State *L, int cls, int dims);
    int (*vector_tag)(lua_State *L, int ref, int dims);
    int (*write_vector)(lua_State *L, int index, int tag, float x, float y, float z);
    int (*read_vector)(lua_State *L, int index, int dims, float *x, float *y, float *z);
    int (*probe_abi)(uint32_t sentinelObj, uint32_t sentinelType, uint32_t sentinelArray,
                     uint32_t addMethod, uint32_t vecMethod, uint32_t pod12Method,
                     uint32_t throwMethod, uint32_t *outMask);
    void *(*xlua_tag)();
};

static LuaApi G_API{};

#define REQUIRE(cond, msg) do { \
    if (!(cond)) { \
        std::fprintf(stderr, "[FAIL] %s:%d: %s\n", __FILE__, __LINE__, (msg)); \
        std::exit(1); \
    } \
} while (0)

template<class T>
static void loadSym(DynLibHandle mod, const char *name, T &out) {
    out = reinterpret_cast<T>(getDynSym(mod, name));
    if (!out) {
        std::fprintf(stderr, "[FAIL] Missing export in xlua library: %s\n", name);
        std::exit(1);
    }
}

static void loadLuaApi(DynLibHandle mod) {
    loadSym(mod, "lua_newstate", G_API.newstate);
    loadSym(mod, "luaL_newstate", G_API.newstate_default);
    loadSym(mod, "xzlua_alloc_stats", G_API.alloc_stats);
    loadSym(mod, "lua_topointer", G_API.topointer);
    loadSym(mod, "luaL_openlibs", G_API.openlibs);
    loadSym(mod, "lua_close", G_API.close);
    loadSym(mod, "lua_gettop", G_API.gettop);
    loadSym(mod, "lua_settop", G_API.settop);
    loadSym(mod, "lua_pushvalue", G_API.pushvalue);
    loadSym(mod, "lua_type", G_API.type);
    loadSym(mod, "lua_tointegerx", G_API.tointegerx);
    loadSym(mod, "lua_tonumberx", G_API.tonumberx);
    loadSym(mod, "lua_tolstring", G_API.tolstring);
    loadSym(mod, "lua_touserdata", G_API.touserdata);
    loadSym(mod, "lua_pushnil", G_API.pushnil);
    loadSym(mod, "lua_pushinteger", G_API.pushinteger);
    loadSym(mod, "lua_pushnumber", G_API.pushnumber);
    loadSym(mod, "lua_pushlstring", G_API.pushlstring);
    loadSym(mod, "lua_pushcclosure", G_API.pushcclosure);
    loadSym(mod, "lua_pushboolean", G_API.pushboolean);
    loadSym(mod, "lua_pushlightuserdata", G_API.pushlightuserdata);
    loadSym(mod, "lua_createtable", G_API.createtable);
    loadSym(mod, "lua_newuserdata", G_API.newuserdata);
    loadSym(mod, "lua_getmetatable", G_API.getmetatable);
    loadSym(mod, "lua_setmetatable", G_API.setmetatable);
    loadSym(mod, "lua_rawget", G_API.rawget);
    loadSym(mod, "lua_rawgeti", G_API.rawgeti);
    loadSym(mod, "lua_rawset", G_API.rawset);
    loadSym(mod, "lua_rawseti", G_API.rawseti);
    loadSym(mod, "lua_getfield", G_API.getfield);
    loadSym(mod, "lua_setfield", G_API.setfield);
    loadSym(mod, "lua_setglobal", G_API.setglobal);
    loadSym(mod, "lua_getglobal", G_API.getglobal);
    loadSym(mod, "luaL_ref", G_API.ref);
    loadSym(mod, "luaL_unref", G_API.unref);
    loadSym(mod, "lua_gc", G_API.gc);
    loadSym(mod, "luaL_loadstring", G_API.loadstring);
    loadSym(mod, "xluaL_loadbuffer", G_API.xluaL_loadbuffer);
    loadSym(mod, "lua_pcallk", G_API.pcallk);
    loadSym(mod, "luaopen_xlua", G_API.open_xlua);

    loadSym(mod, "xzlua_set_symbol_resolver", G_API.set_symbol_resolver);
    loadSym(mod, "xzlua_set_il2cpp_pcall", G_API.set_il2cpp_pcall);
    loadSym(mod, "xzlua_inline_vectors", G_API.inline_vectors);
    loadSym(mod, "xzlua_pool_init", G_API.pool_init);
    loadSym(mod, "xzlua_pool_shutdown", G_API.pool_shutdown);
    loadSym(mod, "xzlua_pool_add", G_API.pool_add);
    loadSym(mod, "xzlua_pool_find", G_API.pool_find);
    loadSym(mod, "xzlua_pool_get", G_API.pool_get);
    loadSym(mod, "xzlua_pool_replace", G_API.pool_replace);
    loadSym(mod, "xzlua_pool_remove", G_API.pool_remove);
    loadSym(mod, "xzlua_pool_clear", G_API.pool_clear);
    loadSym(mod, "xzlua_invalidate_codecs", G_API.invalidate_codecs);
    loadSym(mod, "xzlua_layout_count", G_API.layout_count);
    loadSym(mod, "xzlua_layout", G_API.layout);
    loadSym(mod, "xzlua_field", G_API.field);
    loadSym(mod, "xzlua_publish_class", G_API.publish_class);
    loadSym(mod, "xlua_pushcsobj", G_API.xlua_pushcsobj);
    loadSym(mod, "luaopen_i64lib", G_API.open_i64lib);
    loadSym(mod, "xzlua_retire_slot", G_API.retire_slot);
    loadSym(mod, "xzlua_attach", G_API.attach);
    loadSym(mod, "xzlua_detach", G_API.detach);
    loadSym(mod, "xzlua_install_import_type", G_API.install_import_type);
    loadSym(mod, "xzlua_types_init", G_API.types_init);
    loadSym(mod, "xzlua_types_exclude", G_API.types_exclude);
    loadSym(mod, "xzlua_find_native_type", G_API.find_native_type);
    loadSym(mod, "xzlua_push_native_cls", G_API.push_native_cls);
    loadSym(mod, "xzlua_adopt_native_type", G_API.adopt_native_type);
    loadSym(mod, "xzlua_vector_class", G_API.vector_class);
    loadSym(mod, "xzlua_vector_tag", G_API.vector_tag);
    loadSym(mod, "xzlua_write_vector", G_API.write_vector);
    loadSym(mod, "xzlua_read_vector", G_API.read_vector);
    loadSym(mod, "xzlua_probe_abi", G_API.probe_abi);
    loadSym(mod, "xlua_tag", G_API.xlua_tag);
}

// ---------------------------------------------------------------------------
// Custom OOM-injecting Lua allocator
// ---------------------------------------------------------------------------
struct OomAllocState {
    int failOnAlloc = -1; // >0: fail on the Nth growth/new allocation
    int allocCount = 0;
    int injectedFails = 0;
    bool enabled = false;
    bool persistent = false; // true: fail EVERY allocation >= failOnAlloc (defeats Lua emergency-GC retry)
};

static void *oomLuaAlloc(void *ud, void *ptr, size_t osize, size_t nsize) {
    auto *st = static_cast<OomAllocState *>(ud);
    if (nsize == 0) {
        std::free(ptr);
        return nullptr;
    }
    const bool growing = (ptr == nullptr) || (nsize > osize);
    if (st && st->enabled && growing) {
        ++st->allocCount;
        const bool hit = st->failOnAlloc > 0 && (st->persistent ? (st->allocCount >= st->failOnAlloc) : (st->allocCount == st->failOnAlloc));
        if (hit) {
            ++st->injectedFails;
            return nullptr;
        }
    }
    return std::realloc(ptr, nsize);
}

// ---------------------------------------------------------------------------
// Deterministic Mock IL2CPP C API + Cross-DSO Exception Trampoline
// ---------------------------------------------------------------------------
struct Il2CppException {
    const char *msg;
    const char *stack;
};
struct Il2CppExceptionWrapper {
    Il2CppException *ex;
};

using RealDsoThrowFn = void (*)(const char *msg, const char *stack);
static RealDsoThrowFn G_REAL_DSO_THROW = nullptr;

static int mockIl2CppPCall(void (*fn)(void *), void *ctx, void **outEx) {
    try {
        fn(ctx);
        return 0;
    } catch (const Il2CppExceptionWrapper &e) {
        if (outEx) *outEx = e.ex;
        return 1;
    } catch (...) {
        if (outEx) *outEx = nullptr;
        return 2;
    }
}

static void raiseMockIl2CppExc(const char *msg, const char *stack) {
    if (G_REAL_DSO_THROW) {
        G_REAL_DSO_THROW(msg, stack);
    }
    static thread_local Il2CppException kEx{};
    kEx.msg = msg;
    kEx.stack = stack;
    throw Il2CppExceptionWrapper{&kEx};
}

struct MockType {
    int typeEnum = 0x12; // CLASS
    bool byref = false;
    uint32_t attrs = 0;
    void *klass = nullptr;
};

struct MockField {
    std::string name;
    void *parent = nullptr;
    size_t offset = 16;
    int flags = 0x06; // Public
    MockType type;
};

struct MockMethod {
    void *methodPointer = nullptr; // MUST be at offset 0 (IL2CPP MethodInfo contract)
    std::string name;
    void *declaring = nullptr;
    uint32_t flags = 0x06;
    bool isGeneric = false;
    std::vector<MockType> params;
    MockType retType;
};

struct MockClass;
struct MockObject {
    MockClass *klass = nullptr;
    void *monitor = nullptr;
    int32_t hp = 0;
    int32_t pad = 0;
    void *label = nullptr;
    MockClass *representedClass = nullptr; // used when object is a mock System.RuntimeType
};

struct MockArray {
    MockClass *klass = nullptr;
    void *monitor = nullptr;
    void *bounds = nullptr;
    uintptr_t maxLength = 0;
    void *items[8] = {};
};

struct MockString {
    MockClass *klass = nullptr;
    void *monitor = nullptr;
    int32_t length = 0;
    char16_t chars[128] = {};
};

struct MockClass {
    std::string ns;
    std::string name;
    int flags = 0x01; // Public
    MockClass *parent = nullptr;
    bool isValueType = false;
    bool isGeneric = false;
    bool isInflated = false;
    int instSize = sizeof(MockObject);
    MockType selfType;
    MockObject runtimeTypeObj;
    int32_t staticData[4] = { 42, 0, 0, 0 };
    std::vector<MockField> fields;
    std::vector<MockMethod> methods;
};

struct MockImage {
    std::string name;
    std::vector<MockClass *> classes;
};

struct MockAssembly {
    MockImage *image = nullptr;
};

struct MockVec3 { float x, y, z; };
struct MockPod12 { int32_t a, b, c; };

static int32_t mockAddFn(int32_t a, int32_t b, const void *) { return a + b; }
static MockVec3 mockVecFn(void *, MockVec3 v, const void *) { return {v.x * 2.0f, v.y * 2.0f, v.z * 2.0f}; }
static MockPod12 mockPod12Fn(void *, MockPod12 p, const void *) { return {p.a + 1, p.b + 2, p.c + 3}; }
static void mockThrowFn(const void *) {
    raiseMockIl2CppExc("XZLUA_PROBE_EXC", "Mock.Throw:42");
}
static void mockCtorFn(void *self, const void *) {
    if (auto *o = static_cast<MockObject *>(self)) o->hp = 100;
}
static void mockThrowCtorFn(void *, const void *) {
    raiseMockIl2CppExc("CtorBoom", "Mock.ThrowCtor:1");
}
static void mockActionFn(void *self, int32_t delta, const void *) {
    if (delta == -999) raiseMockIl2CppExc("ActionBoom", "Mock.AddHp:99");
    if (auto *o = static_cast<MockObject *>(self)) o->hp += delta;
}
static int32_t mockComplexRetFn(void *, int32_t a, const void *) { return a * 2; }

struct MockRuntime {
    std::mutex mu;
    MockClass objectClass;
    MockClass runtimeTypeClass;
    MockClass unityObjClass;
    MockClass stringClass;
    MockClass arrayClass;
    MockClass sentinelClass;

    MockMethod mAdd, mVec, mPod12, mThrow;
    MockObject sentinelObj;
    MockArray sentinelArray;
    MockArray bridgeBox;

    MockImage primaryImage;
    MockAssembly primaryAsm;
    const void *asmList[1];

    std::vector<MockClass *> ownedClasses;
    std::vector<MockObject *> ownedObjects;
    std::vector<MockString *> ownedStrings;
    std::unordered_map<uint32_t, void *> gcHandles;
    uint32_t nextHandle = 1;

    std::unordered_set<void *> activeRoots;
    std::unordered_set<void *> activeFixed;
    bool failRegisterRoot = false;
    bool failAllocFixed = false;

    void init() {
        objectClass.ns = "System"; objectClass.name = "Object";
        objectClass.selfType.klass = &objectClass;
        objectClass.runtimeTypeObj.klass = &runtimeTypeClass;
        objectClass.runtimeTypeObj.representedClass = &objectClass;

        runtimeTypeClass.ns = "System"; runtimeTypeClass.name = "RuntimeType";
        runtimeTypeClass.parent = &objectClass;
        runtimeTypeClass.selfType.klass = &runtimeTypeClass;
        runtimeTypeClass.runtimeTypeObj.klass = &runtimeTypeClass;
        runtimeTypeClass.runtimeTypeObj.representedClass = &runtimeTypeClass;

        unityObjClass.ns = "UnityEngine"; unityObjClass.name = "Object";
        unityObjClass.parent = &objectClass;
        unityObjClass.selfType.klass = &unityObjClass;
        unityObjClass.runtimeTypeObj.klass = &runtimeTypeClass;
        unityObjClass.runtimeTypeObj.representedClass = &unityObjClass;

        stringClass.ns = "System"; stringClass.name = "String";
        stringClass.parent = &objectClass;
        stringClass.selfType.klass = &stringClass;

        arrayClass.ns = "System"; arrayClass.name = "Array";
        arrayClass.parent = &objectClass;
        arrayClass.selfType.klass = &arrayClass;

        sentinelClass.ns = "Mock"; sentinelClass.name = "Sentinel";
        sentinelClass.parent = &objectClass;
        sentinelClass.selfType.klass = &sentinelClass;
        sentinelClass.runtimeTypeObj.klass = &runtimeTypeClass;
        sentinelClass.runtimeTypeObj.representedClass = &sentinelClass;
        {
            MockField fMagic;
            fMagic.name = "Magic"; fMagic.parent = &sentinelClass;
            fMagic.offset = offsetof(MockObject, hp); fMagic.flags = 0x06;
            fMagic.type.typeEnum = 0x08;
            sentinelClass.fields.push_back(fMagic);
        }

        mAdd.methodPointer = reinterpret_cast<void *>(&mockAddFn);
        mAdd.name = "Add"; mAdd.declaring = &sentinelClass;
        mVec.methodPointer = reinterpret_cast<void *>(&mockVecFn);
        mVec.name = "Vec"; mVec.declaring = &sentinelClass;
        mPod12.methodPointer = reinterpret_cast<void *>(&mockPod12Fn);
        mPod12.name = "Pod12"; mPod12.declaring = &sentinelClass;
        mThrow.methodPointer = reinterpret_cast<void *>(&mockThrowFn);
        mThrow.name = "Throw"; mThrow.declaring = &sentinelClass;

        sentinelObj.klass = &sentinelClass;
        sentinelObj.hp = 0x13572468;
        sentinelArray.klass = &arrayClass;
        sentinelArray.maxLength = 3;
        {
            int32_t elems[3] = {11, 22, 33};
            std::memcpy(sentinelArray.items, elems, sizeof(elems));
        }
        bridgeBox.klass = &arrayClass;
        bridgeBox.maxLength = 1;

        primaryImage.name = "Assembly-CSharp.dll";
        primaryAsm.image = &primaryImage;
        asmList[0] = &primaryAsm;
    }

    MockClass *addNativeClass(const char *ns, const char *name, bool throwingCtor = false) {
        std::lock_guard<std::mutex> lock(mu);
        auto *c = new MockClass();
        c->ns = ns;
        c->name = name;
        c->parent = &objectClass;
        c->selfType.klass = c;
        c->runtimeTypeObj.klass = &runtimeTypeClass;
        c->runtimeTypeObj.representedClass = c;

        // Public int32 Hp field + public string Label field
        MockField fHp;
        fHp.name = "Hp"; fHp.parent = c; fHp.offset = offsetof(MockObject, hp);
        fHp.flags = 0x06; fHp.type.typeEnum = 0x08; // I4
        MockField fLabel;
        fLabel.name = "Label"; fLabel.parent = c; fLabel.offset = offsetof(MockObject, label);
        fLabel.flags = 0x06; fLabel.type.typeEnum = 0x0e; // STRING
        c->fields.push_back(fHp);
        c->fields.push_back(fLabel);

        // Default .ctor + public void AddHp(int) + non-action int Compute(int) (exercises MatOp::Method)
        MockMethod ctor;
        ctor.methodPointer = reinterpret_cast<void *>(throwingCtor ? &mockThrowCtorFn : &mockCtorFn);
        ctor.name = ".ctor"; ctor.declaring = c; ctor.flags = 0x1006; // Public | RTSpecialName
        ctor.retType.typeEnum = 0x01; // VOID

        MockMethod act;
        act.methodPointer = reinterpret_cast<void *>(&mockActionFn);
        act.name = "AddHp"; act.declaring = c; act.flags = 0x06;
        act.retType.typeEnum = 0x01;
        MockType pInt; pInt.typeEnum = 0x08;
        act.params.push_back(pInt);

        MockMethod comp;
        comp.methodPointer = reinterpret_cast<void *>(&mockComplexRetFn);
        comp.name = "Compute"; comp.declaring = c; comp.flags = 0x06;
        comp.retType.typeEnum = 0x08; // non-void -> goes through callMaterialize(MatOp::Method)
        comp.params.push_back(pInt);

        c->methods.push_back(ctor);
        c->methods.push_back(act);
        c->methods.push_back(comp);
        primaryImage.classes.push_back(c);
        ownedClasses.push_back(c);
        return c;
    }

    uint32_t allocHandle(void *obj) {
        std::lock_guard<std::mutex> lock(mu);
        uint32_t h = nextHandle++;
        gcHandles[h] = obj;
        return h;
    }

    void freeHandle(uint32_t h) {
        std::lock_guard<std::mutex> lock(mu);
        gcHandles.erase(h);
    }

    void *getHandle(uint32_t h) {
        std::lock_guard<std::mutex> lock(mu);
        auto it = gcHandles.find(h);
        return it != gcHandles.end() ? it->second : nullptr;
    }

    void cleanup() {
        for (auto *o : ownedObjects) delete o;
        ownedObjects.clear();
        for (auto *s : ownedStrings) delete s;
        ownedStrings.clear();
        for (auto *c : ownedClasses) delete c;
        ownedClasses.clear();
    }
};

static MockRuntime G_MOCK;

// C API trampoline functions exposed via mockResolver
static void *m_gchandle_get_target(uint32_t h) { return G_MOCK.getHandle(h); }
static uint32_t m_gchandle_new(void *obj, bool) { return G_MOCK.allocHandle(obj); }
static void m_gchandle_free(uint32_t h) { G_MOCK.freeHandle(h); }
static void *m_string_new_len(const char *s, uint32_t len) {
    auto *str = new MockString();
    str->klass = &G_MOCK.stringClass;
    str->length = static_cast<int32_t>(len < 127 ? len : 127);
    for (int i = 0; i < str->length; ++i) str->chars[i] = static_cast<unsigned char>(s[i]);
    std::lock_guard<std::mutex> lock(G_MOCK.mu);
    G_MOCK.ownedStrings.push_back(str);
    return str;
}
static void m_gc_wbarrier_set_field(void *, void **slot, void *val) { *slot = val; }
static void *m_array_new(void *, uintptr_t len) {
    auto *a = new MockArray();
    a->klass = &G_MOCK.arrayClass;
    a->maxLength = len;
    return a;
}
static void *m_method_from_refl(void *m) { return m; }
static void *m_method_declaring(void *m) { return static_cast<const MockMethod *>(m)->declaring; }
static void *m_class_from_sys_type(void *obj) {
    auto *o = static_cast<const MockObject *>(obj);
    return o ? o->representedClass : nullptr;
}
static void *m_obj_get_class(void *obj) {
    auto *o = static_cast<const MockObject *>(obj);
    return o ? o->klass : nullptr;
}
static void *m_field_parent(void *f) { return static_cast<const MockField *>(f)->parent; }
static void *m_class_statics(void *k) { return k ? static_cast<MockClass *>(k)->staticData : nullptr; }
static void *m_class_field_from_name(void *k, const char *n) {
    auto *c = static_cast<MockClass *>(k);
    for (auto &f : c->fields) if (f.name == n) return &f;
    return nullptr;
}
static size_t m_field_offset(void *f) { return static_cast<MockField *>(f)->offset; }
static int m_field_flags(void *f) { return static_cast<MockField *>(f)->flags; }
static int m_class_inst_size(void *k) { return static_cast<MockClass *>(k)->instSize; }
static int m_array_elem_size(void *) { return sizeof(void *); }
static int m_class_val_size(void *, uint32_t *align) { if (align) *align = 4; return 12; }
static uint32_t m_arr_len_off() { return static_cast<uint32_t>(offsetof(MockArray, maxLength)); }
static uint32_t m_arr_hdr_size() { return static_cast<uint32_t>(offsetof(MockArray, items)); }
static int m_mono_reg_root(char *start, size_t, void *, int32_t, void *, const char *) {
    std::lock_guard<std::mutex> lock(G_MOCK.mu);
    if (G_MOCK.failRegisterRoot) return 0;
    G_MOCK.activeRoots.insert(start);
    return 1;
}
static void m_mono_dereg_root(char *start) {
    std::lock_guard<std::mutex> lock(G_MOCK.mu);
    REQUIRE(G_MOCK.activeRoots.erase(start) == 1, "deregister_root called on unregistered/double-freed root!");
}
static void *m_gc_alloc_fixed(size_t sz) {
    std::lock_guard<std::mutex> lock(G_MOCK.mu);
    if (G_MOCK.failAllocFixed) return nullptr;
    void *p = std::calloc(1, sz);
    G_MOCK.activeFixed.insert(p);
    return p;
}
static void m_gc_free_fixed(void *p) {
    std::lock_guard<std::mutex> lock(G_MOCK.mu);
    REQUIRE(G_MOCK.activeFixed.erase(p) == 1, "gc_free_fixed called on unknown/double-freed block!");
    std::free(p);
}
static void *m_domain_get() { return &G_MOCK; }
static const void **m_domain_asms(const void *, size_t *count) { *count = 1; return G_MOCK.asmList; }
static const void *m_asm_img(const void *a) { return static_cast<const MockAssembly *>(a)->image; }
static const char *m_img_name(const void *i) { return static_cast<const MockImage *>(i)->name.c_str(); }
static void *m_class_from_name(const void *i, const char *ns, const char *name) {
    std::lock_guard<std::mutex> lock(G_MOCK.mu);
    auto *img = static_cast<const MockImage *>(i);
    for (auto *c : img->classes) {
        if (c->ns == (ns ? ns : "") && c->name == name) return c;
    }
    return nullptr;
}
static const void *m_class_type(void *k) { return &static_cast<MockClass *>(k)->selfType; }
static void *m_type_object(const void *t) {
    auto *mt = static_cast<const MockType *>(t);
    auto *c = static_cast<MockClass *>(mt->klass);
    return c ? &c->runtimeTypeObj : nullptr;
}
static void *m_class_from_type(const void *t) { return static_cast<const MockType *>(t)->klass; }
static const char *m_class_name(void *k) { return static_cast<MockClass *>(k)->name.c_str(); }
static const char *m_class_ns(void *k) { return static_cast<MockClass *>(k)->ns.c_str(); }
static int m_class_flags(const void *k) { return static_cast<const MockClass *>(k)->flags; }
static void *m_class_parent(void *k) { return static_cast<MockClass *>(k)->parent; }
static bool m_class_is_vt(const void *k) { return static_cast<const MockClass *>(k)->isValueType; }
static bool m_class_is_sub(void *k, void *b, bool) {
    for (auto *cur = static_cast<MockClass *>(k); cur; cur = cur->parent)
        if (cur == b) return true;
    return false;
}
static bool m_class_is_gen(const void *k) { return static_cast<const MockClass *>(k)->isGeneric; }
static bool m_class_is_inf(const void *k) { return static_cast<const MockClass *>(k)->isInflated; }
static void *m_iter_empty(void *, void **) { return nullptr; }
static void *m_class_methods(void *k, void **iter) {
    auto *c = static_cast<MockClass *>(k);
    size_t idx = reinterpret_cast<size_t>(*iter);
    if (idx >= c->methods.size()) return nullptr;
    *iter = reinterpret_cast<void *>(idx + 1);
    return &c->methods[idx];
}
static void *m_class_method_from_name(void *k, const char *n, int argc) {
    auto *c = static_cast<MockClass *>(k);
    for (auto &m : c->methods)
        if (m.name == n && (argc < 0 || static_cast<int>(m.params.size()) == argc)) return &m;
    return nullptr;
}
static void *m_class_fields(void *k, void **iter) {
    auto *c = static_cast<MockClass *>(k);
    size_t idx = reinterpret_cast<size_t>(*iter);
    if (idx >= c->fields.size()) return nullptr;
    *iter = reinterpret_cast<void *>(idx + 1);
    return &c->fields[idx];
}
static const char *m_method_name(const void *m) { return static_cast<const MockMethod *>(m)->name.c_str(); }
static uint32_t m_method_flags(const void *m, uint32_t *impl) { if (impl) *impl = 0; return static_cast<const MockMethod *>(m)->flags; }
static bool m_method_is_gen(const void *m) { return static_cast<const MockMethod *>(m)->isGeneric; }
static uint32_t m_method_pcount(const void *m) { return static_cast<uint32_t>(static_cast<const MockMethod *>(m)->params.size()); }
static const void *m_method_param(const void *m, uint32_t i) { return &static_cast<const MockMethod *>(m)->params[i]; }
static const void *m_method_ret(const void *m) { return &static_cast<const MockMethod *>(m)->retType; }
static const char *m_field_name(void *f) { return static_cast<MockField *>(f)->name.c_str(); }
static const void *m_field_type(void *f) { return &static_cast<MockField *>(f)->type; }
static int m_type_enum(const void *t) { return static_cast<const MockType *>(t)->typeEnum; }
static bool m_type_byref(const void *t) { return static_cast<const MockType *>(t)->byref; }
static uint32_t m_type_attrs(const void *t) { return static_cast<const MockType *>(t)->attrs; }
static void *m_object_new(void *k) {
    auto *o = new MockObject();
    o->klass = static_cast<MockClass *>(k);
    std::lock_guard<std::mutex> lock(G_MOCK.mu);
    G_MOCK.ownedObjects.push_back(o);
    return o;
}
static void m_class_init(void *) {}
static void m_format_exc(const void *e, char *buf, int sz) {
    auto *ex = static_cast<const Il2CppException *>(e);
    std::snprintf(buf, sz, "%s", ex && ex->msg ? ex->msg : "unknown");
}
static void m_format_stack(const void *e, char *buf, int sz) {
    auto *ex = static_cast<const Il2CppException *>(e);
    std::snprintf(buf, sz, "%s", ex && ex->stack ? ex->stack : "");
}

static void *mockResolver(const char *name) {
    static const std::unordered_map<std::string, void *> kSyms = {
        {"il2cpp_gchandle_get_target", reinterpret_cast<void *>(&m_gchandle_get_target)},
        {"il2cpp_gchandle_new", reinterpret_cast<void *>(&m_gchandle_new)},
        {"il2cpp_gchandle_free", reinterpret_cast<void *>(&m_gchandle_free)},
        {"il2cpp_string_new_len", reinterpret_cast<void *>(&m_string_new_len)},
        {"il2cpp_gc_wbarrier_set_field", reinterpret_cast<void *>(&m_gc_wbarrier_set_field)},
        {"il2cpp_array_new", reinterpret_cast<void *>(&m_array_new)},
        {"il2cpp_method_get_from_reflection", reinterpret_cast<void *>(&m_method_from_refl)},
        {"il2cpp_method_get_declaring_type", reinterpret_cast<void *>(&m_method_declaring)},
        {"il2cpp_class_from_system_type", reinterpret_cast<void *>(&m_class_from_sys_type)},
        {"il2cpp_object_get_class", reinterpret_cast<void *>(&m_obj_get_class)},
        {"il2cpp_field_get_parent", reinterpret_cast<void *>(&m_field_parent)},
        {"il2cpp_class_get_static_field_data", reinterpret_cast<void *>(&m_class_statics)},
        {"il2cpp_class_get_field_from_name", reinterpret_cast<void *>(&m_class_field_from_name)},
        {"il2cpp_field_get_offset", reinterpret_cast<void *>(&m_field_offset)},
        {"il2cpp_field_get_flags", reinterpret_cast<void *>(&m_field_flags)},
        {"il2cpp_class_instance_size", reinterpret_cast<void *>(&m_class_inst_size)},
        {"il2cpp_array_element_size", reinterpret_cast<void *>(&m_array_elem_size)},
        {"il2cpp_class_value_size", reinterpret_cast<void *>(&m_class_val_size)},
        {"il2cpp_offset_of_array_length_in_array_object_header", reinterpret_cast<void *>(&m_arr_len_off)},
        {"il2cpp_array_object_header_size", reinterpret_cast<void *>(&m_arr_hdr_size)},
        {"mono_gc_register_root", reinterpret_cast<void *>(&m_mono_reg_root)},
        {"mono_gc_deregister_root", reinterpret_cast<void *>(&m_mono_dereg_root)},
        {"il2cpp_gc_alloc_fixed", reinterpret_cast<void *>(&m_gc_alloc_fixed)},
        {"il2cpp_gc_free_fixed", reinterpret_cast<void *>(&m_gc_free_fixed)},
        {"il2cpp_domain_get", reinterpret_cast<void *>(&m_domain_get)},
        {"il2cpp_domain_get_assemblies", reinterpret_cast<void *>(&m_domain_asms)},
        {"il2cpp_assembly_get_image", reinterpret_cast<void *>(&m_asm_img)},
        {"il2cpp_image_get_name", reinterpret_cast<void *>(&m_img_name)},
        {"il2cpp_class_from_name", reinterpret_cast<void *>(&m_class_from_name)},
        {"il2cpp_class_get_type", reinterpret_cast<void *>(&m_class_type)},
        {"il2cpp_type_get_object", reinterpret_cast<void *>(&m_type_object)},
        {"il2cpp_class_from_type", reinterpret_cast<void *>(&m_class_from_type)},
        {"il2cpp_class_get_name", reinterpret_cast<void *>(&m_class_name)},
        {"il2cpp_class_get_namespace", reinterpret_cast<void *>(&m_class_ns)},
        {"il2cpp_class_get_flags", reinterpret_cast<void *>(&m_class_flags)},
        {"il2cpp_class_get_parent", reinterpret_cast<void *>(&m_class_parent)},
        {"il2cpp_class_is_valuetype", reinterpret_cast<void *>(&m_class_is_vt)},
        {"il2cpp_class_is_subclass_of", reinterpret_cast<void *>(&m_class_is_sub)},
        {"il2cpp_class_is_generic", reinterpret_cast<void *>(&m_class_is_gen)},
        {"il2cpp_class_is_inflated", reinterpret_cast<void *>(&m_class_is_inf)},
        {"il2cpp_class_get_nested_types", reinterpret_cast<void *>(&m_iter_empty)},
        {"il2cpp_class_get_interfaces", reinterpret_cast<void *>(&m_iter_empty)},
        {"il2cpp_class_get_properties", reinterpret_cast<void *>(&m_iter_empty)},
        {"il2cpp_class_get_methods", reinterpret_cast<void *>(&m_class_methods)},
        {"il2cpp_class_get_method_from_name", reinterpret_cast<void *>(&m_class_method_from_name)},
        {"il2cpp_class_get_fields", reinterpret_cast<void *>(&m_class_fields)},
        {"il2cpp_class_get_events", reinterpret_cast<void *>(&m_iter_empty)},
        {"il2cpp_method_get_name", reinterpret_cast<void *>(&m_method_name)},
        {"il2cpp_method_get_flags", reinterpret_cast<void *>(&m_method_flags)},
        {"il2cpp_method_is_generic", reinterpret_cast<void *>(&m_method_is_gen)},
        {"il2cpp_method_get_param_count", reinterpret_cast<void *>(&m_method_pcount)},
        {"il2cpp_method_get_param", reinterpret_cast<void *>(&m_method_param)},
        {"il2cpp_method_get_return_type", reinterpret_cast<void *>(&m_method_ret)},
        {"il2cpp_field_get_name", reinterpret_cast<void *>(&m_field_name)},
        {"il2cpp_field_get_type", reinterpret_cast<void *>(&m_field_type)},
        {"il2cpp_type_get_type", reinterpret_cast<void *>(&m_type_enum)},
        {"il2cpp_type_is_byref", reinterpret_cast<void *>(&m_type_byref)},
        {"il2cpp_type_get_attrs", reinterpret_cast<void *>(&m_type_attrs)},
        {"il2cpp_object_new", reinterpret_cast<void *>(&m_object_new)},
        {"il2cpp_runtime_class_init", reinterpret_cast<void *>(&m_class_init)},
        {"il2cpp_format_exception", reinterpret_cast<void *>(&m_format_exc)},
        {"il2cpp_format_stack_trace", reinterpret_cast<void *>(&m_format_stack)},
    };
    auto it = kSyms.find(name);
    return it != kSyms.end() ? it->second : nullptr;
}

// ---------------------------------------------------------------------------
// Harness Lua environment setup
// ---------------------------------------------------------------------------
static int G_FALLBACK_IMPORT_CALLS = 0;
static int G_MATERIALIZE_CALLS = 0;
static int G_LAST_MAT_OP = -1;
static bool G_PREPOPULATE_METHOD_IN_MAT = false;

static int mockFallbackImportType(lua_State *L) {
    ++G_FALLBACK_IMPORT_CALLS;
    G_API.pushlstring(L, "FALLBACK_IMPORT", 15);
    return 1;
}

static int mockGcMeta(lua_State *L) {
    auto *o = static_cast<XZObject *>(G_API.touserdata(L, 1));
    if (o && o->magic == XZ_OBJECT_MAGIC) G_API.detach(L, o->index, 1);
    return 0;
}

static int mockToStringMeta(lua_State *L) {
    G_API.pushlstring(L, "MockNativeObj", 13);
    return 1;
}

static int mockClosureFn(lua_State *L) {
    G_API.pushinteger(L, 777);
    return 1;
}

static int mockPrepopFn(lua_State *L) {
    G_API.pushinteger(L, 999);
    return 1;
}

// Called by callMaterialize(typeId, op, name, extra)
static int mockMaterialize(lua_State *L) {
    ++G_MATERIALIZE_CALLS;
    int typeId = static_cast<int>(G_API.tointegerx(L, 1, nullptr));
    int op = static_cast<int>(G_API.tointegerx(L, 2, nullptr));
    const char *name = G_API.tolstring(L, 3, nullptr);
    G_LAST_MAT_OP = op;
    if (op == 0) { // UnderlyingType
        // Return a synthetic table representing cls (or push native cls if exists)
        if (typeId > 0 && G_API.push_native_cls(L, typeId)) return 1;
        G_API.createtable(L, 0, 1);
        G_API.pushlstring(L, "MATERIALIZED_CLS", 16);
        G_API.setfield(L, -2, "tag");
        return 1;
    }
    if (op == 7 && G_PREPOPULATE_METHOD_IN_MAT && name) {
        // Re-entrantly populate methods[name] BEFORE returning a different closure!
        G_API.rawgeti(L, LUA_REGISTRYINDEX, typeId); // mt
        if (G_API.type(L, -1) == LUA_TTABLE) {
            G_API.getfield(L, -1, "__index"); // obj_indexer closure -> upvalue 1 is methods?
            // Use Lua helper global __prepop_methods if set
            G_API.rawgeti(L, LUA_REGISTRYINDEX, LUA_RIDX_GLOBALS);
            G_API.pushlstring(L, "__prepop_methods", 16);
            G_API.rawget(L, -2);
            if (G_API.type(L, -1) == LUA_TTABLE) {
                G_API.pushlstring(L, name, std::strlen(name));
                G_API.pushcclosure(L, mockPrepopFn, 0);
                G_API.rawset(L, -3);
            }
            G_API.settop(L, 4);
        }
        G_API.settop(L, 4);
    }
    G_API.pushcclosure(L, mockClosureFn, 0);
    return 1;
}

struct TestEnv {
    OomAllocState alloc;
    MockArray localBox{};
    lua_State *L = nullptr;
    int cacheRef = 0;
    uint32_t boxHandle = 0;
    uint32_t unityHandle = 0;

    void create(int freshStrings = 0) {
        localBox.klass = &G_MOCK.arrayClass;
        localBox.maxLength = 1;
        L = G_API.newstate(oomLuaAlloc, &alloc);
        REQUIRE(L != nullptr, "lua_newstate failed");
        G_API.openlibs(L);
        G_API.open_xlua(L);
        G_API.settop(L, 0);

        // Set up xlua.import_type, CS, and registry["xlua_csharp_namespace"] + 4 xLua meta tables
        G_API.getglobal(L, "xlua");
        REQUIRE(G_API.type(L, -1) == LUA_TTABLE, "xlua table missing");
        G_API.pushcclosure(L, mockFallbackImportType, 0);
        G_API.setfield(L, -2, "import_type");
        G_API.settop(L, 0);

        G_API.createtable(L, 0, 16); // CS
        G_API.pushvalue(L, -1);
        G_API.setglobal(L, "CS");
        G_API.pushlstring(L, "xlua_csharp_namespace", 21);
        G_API.pushvalue(L, -2);
        G_API.rawset(L, LUA_REGISTRYINDEX);
        G_API.settop(L, 0);

        for (const char *tbl : {"LuaIndexs", "LuaNewIndexs", "LuaClassIndexs", "LuaClassNewIndexs"}) {
            G_API.pushlstring(L, tbl, std::strlen(tbl));
            G_API.createtable(L, 0, 8);
            G_API.rawset(L, LUA_REGISTRYINDEX);
        }

        // Weak-value cacheRef table
        G_API.createtable(L, 0, 16);
        G_API.createtable(L, 0, 2);
        G_API.pushlstring(L, "v", 1);
        G_API.setfield(L, -2, "__mode");
        G_API.setmetatable(L, -2);
        cacheRef = G_API.ref(L, LUA_REGISTRYINDEX);

        boxHandle = G_MOCK.allocHandle(&G_MOCK.bridgeBox);
        unityHandle = G_MOCK.allocHandle(&G_MOCK.unityObjClass.runtimeTypeObj);
        REQUIRE(G_API.pool_init(L, boxHandle, cacheRef, unityHandle) == 1, "xzlua_pool_init failed");
        REQUIRE(G_API.install_import_type(L) == 1, "xzlua_install_import_type failed");

        // Stack top for xzlua_types_init: [objectType, gcMeta, toStringMeta, materializeFn]
        G_API.createtable(L, 0, 1); // objectType placeholder
        G_API.pushcclosure(L, mockGcMeta, 0);
        G_API.pushcclosure(L, mockToStringMeta, 0);
        G_API.pushcclosure(L, mockMaterialize, 0);
        REQUIRE(G_API.types_init(L, &G_MOCK.objectClass.selfType, &G_MOCK.runtimeTypeClass.selfType,
                                 "Assembly-CSharp.dll", freshStrings) == 1,
                "xzlua_types_init failed");
        REQUIRE(G_API.gettop(L) == 0, "xzlua_types_init left garbage on stack");
    }

    void destroy() {
        if (L) {
            alloc.enabled = false;
            G_API.pool_shutdown(L);
            G_API.close(L);
            L = nullptr;
            if (boxHandle) { G_MOCK.freeHandle(boxHandle); boxHandle = 0; }
            if (unityHandle) { G_MOCK.freeHandle(unityHandle); unityHandle = 0; }
        }
    }
};

static int runLua(lua_State *L, const char *code) {
    if (G_API.loadstring(L, code) != 0) {
        const char *err = G_API.tolstring(L, -1, nullptr);
        std::fprintf(stderr, "  [Lua load error] %s\n", err ? err : "(null)");
        return -1;
    }
    int rc = G_API.pcallk(L, 0, 0, 0, 0, nullptr);
    if (rc != 0) {
        const char *err = G_API.tolstring(L, -1, nullptr);
        std::fprintf(stderr, "  [Lua runtime error] %s\n", err ? err : "(null)");
    }
    return rc;
}

// ---------------------------------------------------------------------------
// SUITE 1: NativeObjectStore 4096-slot page-tail retirement, shutdown & root balance
// ---------------------------------------------------------------------------
static void suite1_page_tail_and_roots() {
    std::printf("  [Suite 1] 4096-slot page-tail retirement, pool_shutdown & root balance...\n");
    // 1a (registerRoot=OK), 1c (mid-flight registerRoot degradation), 1b (allocFixed fallback)
    // Run 1a -> 1c -> 1b because RootPagePool::useRegisterRoot latches false once registerRoot fails.
    for (int mode = 0; mode <= 2; ++mode) {
        if (mode == 1) {
            // 1c: Mid-flight registerRoot degradation (page 0 via registerRoot, page 1 falls back to allocFixed)
            G_MOCK.failRegisterRoot = false;
            TestEnv env;
            env.create();
            for (int i = 0; i < 4096; ++i) {
                auto *obj = static_cast<MockObject *>(m_object_new(&G_MOCK.sentinelClass));
                G_MOCK.bridgeBox.items[0] = obj;
                REQUIRE(G_API.pool_add(env.L, 0, 0) >= 0, "1c page0 add failed");
            }
            // Now make registerRoot fail when page 1 is allocated -> flips useRegisterRoot=false!
            G_MOCK.failRegisterRoot = true;
            for (int i = 0; i < 8; ++i) {
                auto *obj = static_cast<MockObject *>(m_object_new(&G_MOCK.sentinelClass));
                G_MOCK.bridgeBox.items[0] = obj;
                REQUIRE(G_API.pool_add(env.L, 0, 0) >= 0, "1c page1 fallback add failed");
            }
            G_MOCK.bridgeBox.items[0] = nullptr;
            env.destroy();
            G_MOCK.failRegisterRoot = false;
            REQUIRE(G_MOCK.activeRoots.empty(), "P3-1 REGRESSION: page 0 root leaked after mid-flight registerRoot fallback!");
            REQUIRE(G_MOCK.activeFixed.empty(), "1c fixed page leaked!");
            continue;
        }
        const int fallbackMode = (mode == 2) ? 1 : 0;
        G_MOCK.failRegisterRoot = (fallbackMode == 1);
        TestEnv env;
        env.create();
        MockClass *pageCls = G_MOCK.addNativeClass("PageNs", fallbackMode ? "PageObjFB" : "PageObjRoot");
        void *realPlan = nullptr;
        int pageTid = G_API.find_native_type(env.L, &pageCls->selfType, 1, &realPlan);
        REQUIRE(pageTid > 0 && realPlan != nullptr, "find_native_type for Suite 1 failed");

        // Allocate 4105 objects across 2 pages (4096 + 9) and attach XZObject userdata
        std::vector<int> slots;
        std::vector<XZObject *> udatas;
        std::vector<int> refs;
        slots.reserve(4105);
        udatas.reserve(4105);
        refs.reserve(4105);

        for (int i = 0; i < 4105; ++i) {
            auto *obj = static_cast<MockObject *>(m_object_new(pageCls));
            obj->hp = i;
            G_MOCK.bridgeBox.items[0] = obj;
            int slot = G_API.pool_add(env.L, 1, 0);
            REQUIRE(slot >= 0, "pool_add failed");
            slots.push_back(slot);

            auto *ud = static_cast<XZObject *>(G_API.newuserdata(env.L, sizeof(XZObject)));
            ud->index = slot;
            ud->magic = XZ_OBJECT_MAGIC;
            ud->receiver = nullptr;
            ud->layout = nullptr;
            G_API.rawgeti(env.L, LUA_REGISTRYINDEX, pageTid);
            G_API.setmetatable(env.L, -2);
            udatas.push_back(ud);

            // Pin userdata in registry so Lua doesn't free it before we inspect receiver!
            G_API.pushvalue(env.L, -1);
            refs.push_back(G_API.ref(env.L, LUA_REGISTRYINDEX));

            // Attach via xzlua_attach (puts ud into cacheRef[slot] AND page->udata[slot])
            uint32_t h = G_MOCK.allocHandle(obj);
            G_API.attach(env.L, realPlan, h, slot);
            G_API.settop(env.L, 0);
            G_MOCK.gcHandles.erase(h);
            REQUIRE(ud->receiver == obj, "xzlua_attach did not set receiver");
        }
        G_MOCK.bridgeBox.items[0] = nullptr;

        // Clear weak cacheRef table completely (simulating Lua GC atomic() clearing weak table!)
        G_API.rawgeti(env.L, LUA_REGISTRYINDEX, env.cacheRef);
        for (int slot : slots) {
            G_API.pushnil(env.L);
            G_API.rawseti(env.L, -2, slot);
        }
        G_API.settop(env.L, 0);

        // Drain ENTIRE page 1 (slots 4096..4104 -> page->live hits 0 -> std::free(page->udata)!)
        for (int i = 4096; i < 4105; ++i) {
            REQUIRE(G_API.pool_remove(env.L, slots[i], 1) == 1, "pool_remove page 1 failed");
            REQUIRE(udatas[i]->receiver == nullptr, "P0-3 REGRESSION: page-tail remove left dangling receiver!");
            REQUIRE(udatas[i]->layout == nullptr, "P0-3 REGRESSION: page-tail remove left dangling layout!");
        }
        G_MOCK.bridgeBox.items[0] = nullptr;

        // Now shutdown pool while page 0 (0..4095) is still live AND cacheRef is empty!
        G_API.pool_shutdown(env.L);
        for (int i = 0; i < 4096; ++i) {
            REQUIRE(udatas[i]->receiver == nullptr, "pool_shutdown left dangling receiver!");
            REQUIRE(udatas[i]->layout == nullptr, "pool_shutdown left dangling layout!");
        }
        for (int r : refs) G_API.unref(env.L, LUA_REGISTRYINDEX, r);
        env.destroy();
        // Once last LuaEnv closes, RootPagePool::drain() MUST release all cached roots & fixed pages!
        REQUIRE(G_MOCK.activeRoots.empty(), "mono_gc_register_root leaked after last LuaEnv close!");
        REQUIRE(G_MOCK.activeFixed.empty(), "il2cpp_gc_alloc_fixed leaked after last LuaEnv close!");
    }
    G_MOCK.failRegisterRoot = false;
}

// ---------------------------------------------------------------------------
// SUITE 2: freeobj(LUA_TUSERDATA) unlink & zlua_ud_freelist reuse torture (P1-1)
// ---------------------------------------------------------------------------
static void suite2_freeobj_unlink_reuse() {
    std::printf("  [Suite 2] freeobj(LUA_TUSERDATA) unlink & freelist reuse UAF torture...\n");
    TestEnv env;
    env.create();
    MockClass *freeCls = G_MOCK.addNativeClass("FreeNs", "FreeObj");
    void *realPlan = nullptr;
    int freeTid = G_API.find_native_type(env.L, &freeCls->selfType, 1, &realPlan);
    REQUIRE(freeTid > 0 && realPlan != nullptr, "find_native_type for Suite 2 failed");

    auto *victimObj = static_cast<MockObject *>(m_object_new(freeCls));
    G_MOCK.bridgeBox.items[0] = victimObj;
    int s1 = G_API.pool_add(env.L, 1, 0);
    G_MOCK.bridgeBox.items[0] = nullptr;
    REQUIRE(s1 >= 0, "pool_add s1 failed");

    auto *ud1 = static_cast<XZObject *>(G_API.newuserdata(env.L, sizeof(XZObject)));
    ud1->index = s1;
    ud1->magic = XZ_OBJECT_MAGIC;
    G_API.rawgeti(env.L, LUA_REGISTRYINDEX, freeTid);
    G_API.setmetatable(env.L, -2);
    uint32_t h1 = G_MOCK.allocHandle(victimObj);
    G_API.attach(env.L, realPlan, h1, s1);
    G_MOCK.gcHandles.erase(h1);
    REQUIRE(ud1->receiver == victimObj, "attach s1 failed");

    // Strip metatable (no __gc!) and drop userdata -> Lua GC freeobj(LUA_TUSERDATA) runs xzlua_udata_free!
    G_API.pushnil(env.L);
    G_API.setmetatable(env.L, -2);
    G_API.settop(env.L, 0);
    G_API.gc(env.L, LUA_GCCOLLECT, 0);
    G_API.gc(env.L, LUA_GCCOLLECT, 0);

    // Allocate 64 new live XZObject userdata (forces zlua_ud_freelist reuse in E1/E2!)
    std::vector<XZObject *> liveUds;
    std::vector<MockObject *> liveObjs;
    std::vector<int> liveRefs;
    for (int i = 0; i < 64; ++i) {
        auto *o = static_cast<MockObject *>(m_object_new(freeCls));
        G_MOCK.bridgeBox.items[0] = o;
        int s = G_API.pool_add(env.L, 1, 0);
        G_MOCK.bridgeBox.items[0] = nullptr;
        auto *u = static_cast<XZObject *>(G_API.newuserdata(env.L, sizeof(XZObject)));
        u->index = s;
        u->magic = XZ_OBJECT_MAGIC;
        G_API.rawgeti(env.L, LUA_REGISTRYINDEX, freeTid);
        G_API.setmetatable(env.L, -2);
        G_API.pushvalue(env.L, -1);
        liveRefs.push_back(G_API.ref(env.L, LUA_REGISTRYINDEX));
        uint32_t h = G_MOCK.allocHandle(o);
        G_API.attach(env.L, realPlan, h, s);
        G_API.settop(env.L, 0);
        G_MOCK.gcHandles.erase(h);
        liveUds.push_back(u);
        liveObjs.push_back(o);
    }

    // Now retire & remove s1! Must NOT UAF old ud1 AND must NOT corrupt any reused liveUds[i]!
    REQUIRE(G_API.pool_remove(env.L, s1, 1) == 1, "pool_remove s1 failed");
    G_MOCK.bridgeBox.items[0] = nullptr;
    for (size_t i = 0; i < liveUds.size(); ++i) {
        REQUIRE(liveUds[i]->receiver == liveObjs[i], "P1-1 REGRESSION: retiring s1 clobbered reused live userdata!");
        REQUIRE(liveUds[i]->layout == realPlan, "P1-1 REGRESSION: layout clobbered!");
    }

    for (int r : liveRefs) G_API.unref(env.L, LUA_REGISTRYINDEX, r);
    env.destroy();
}

// ---------------------------------------------------------------------------
// SUITE 3: Exhaustive 1-by-1 OOM sweep on native type publish, install & adopt
// ---------------------------------------------------------------------------
static void suite3_exhaustive_oom_sweep() {
    std::printf("  [Suite 3] Exhaustive 1-by-1 OOM sweep (publishNativeTypeLua + adopt + install)...\n");

    // 3a: Exhaustive OOM on xzlua_find_native_type (publishNativeTypeLua) across deep namespace
    int maxOomStep = 0;
    for (int failAt = 1; failAt <= 120; ++failAt) {
        TestEnv env;
        env.create();
        char clsName[64];
        std::snprintf(clsName, sizeof(clsName), "OomType_%d", failAt);
        MockClass *cls = G_MOCK.addNativeClass("Deep.Nested.Ns", clsName);
        std::string fqn = std::string("Deep.Nested.Ns.") + clsName;

        int topBefore = G_API.gettop(env.L);
        env.alloc.allocCount = 0;
        env.alloc.injectedFails = 0;
        env.alloc.failOnAlloc = failAt;
        env.alloc.enabled = true;

        void *plan = nullptr;
        int tid = G_API.find_native_type(env.L, &cls->selfType, 1, &plan);
        env.alloc.enabled = false;

        REQUIRE(G_API.gettop(env.L) == topBefore, "OOM in find_native_type leaked Lua stack slots!");

        if (env.alloc.injectedFails == 0) {
            // Reached clean completion!
            REQUIRE(tid > 0 && plan != nullptr, "find_native_type failed without injected OOM!");
            maxOomStep = failAt;
            env.destroy();
            break;
        }
        if (tid == 0) {
            // Verify ZERO orphan registry[fqn] AND ZERO orphan CS.Deep.Nested.Ns.<clsName>!
            G_API.pushlstring(env.L, fqn.c_str(), fqn.size());
            G_API.rawget(env.L, LUA_REGISTRYINDEX);
            REQUIRE(G_API.type(env.L, -1) == LUA_TNIL,
                    "P0-4 REGRESSION: OOM left orphan LUA_REGISTRYINDEX[fqn]!");
            G_API.settop(env.L, 0);

            std::string checkCs = "local t = CS.Deep and CS.Deep.Nested and CS.Deep.Nested.Ns and CS.Deep.Nested.Ns." + std::string(clsName) + "; assert(t == nil, 'P0-2 REGRESSION: orphan CS cls left after OOM!')";
            REQUIRE(runLua(env.L, checkCs.c_str()) == 0,
                    "P0-2 REGRESSION: OOM left orphan CS.<ns>.<Name> pointing to freed Layout*!");

            // Force full GC and retry with OOM disabled -> MUST succeed cleanly!
            G_API.gc(env.L, LUA_GCCOLLECT, 0);
            tid = G_API.find_native_type(env.L, &cls->selfType, 1, &plan);
            REQUIRE(tid > 0 && plan != nullptr, "Retry after OOM failed!");
        }
        // Verify resulting type actually works in Lua (instantiate + field R/W + method call)
        std::string useCode =
            "local o = CS.Deep.Nested.Ns." + std::string(clsName) + "()\n"
            "assert(o.Hp == 100)\n"
            "o.Hp = 250\n"
            "assert(o.Hp == 250)\n"
            "o:AddHp(5)\n"
            "assert(o.Hp == 255)\n";
        REQUIRE(runLua(env.L, useCode.c_str()) == 0, "Native type unusable after OOM recovery!");
        env.destroy();
    }
    REQUIRE(maxOomStep > 10, "OOM sweep finished unexpectedly early!");
    std::printf("    publishNativeTypeLua swept 1..%d OOM injection points cleanly!\n", maxOomStep - 1);

    // 3b: Exhaustive OOM on xzlua_adopt_native_type (P2-1: retryable after mid-sequence OOM!)
    int adoptSteps = 0;
    for (int failAt = 1; failAt <= 60; ++failAt) {
        TestEnv env;
        env.create();
        MockClass *cls = G_MOCK.addNativeClass("AdoptNs", "AdoptTarget");
        void *plan = nullptr;
        int tid = G_API.find_native_type(env.L, &cls->selfType, 1, &plan);
        REQUIRE(tid > 0, "find_native_type for adopt failed");

        // Push 4 stack args: [type, cls, cls_index, cls_newindex]
        G_API.createtable(env.L, 0, 1); // typeKey
        REQUIRE(G_API.push_native_cls(env.L, tid) == 1, "push_native_cls failed");
        G_API.pushcclosure(env.L, mockClosureFn, 0);
        G_API.pushcclosure(env.L, mockClosureFn, 0);
        int topBefore = G_API.gettop(env.L);

        env.alloc.allocCount = 0;
        env.alloc.injectedFails = 0;
        env.alloc.failOnAlloc = failAt;
        env.alloc.enabled = true;
        int ok = G_API.adopt_native_type(env.L, tid);
        env.alloc.enabled = false;
        REQUIRE(G_API.gettop(env.L) == topBefore, "OOM in adopt_native_type corrupted stack top!");

        if (env.alloc.injectedFails == 0) {
            REQUIRE(ok == 1, "adopt_native_type failed without OOM!");
            adoptSteps = failAt;
            env.destroy();
            break;
        }
        if (ok == 0) {
            // Retry without OOM -> MUST succeed!
            REQUIRE(G_API.adopt_native_type(env.L, tid) == 1,
                    "P2-1 REGRESSION: adopt_native_type not retryable after OOM!");
        }
        env.destroy();
    }
    std::printf("    adopt_native_type swept 1..%d OOM injection points cleanly!\n", adoptSteps);

    // 3c: Exhaustive OOM on xzlua_install_import_type & xzlua_types_init
    int initSteps = 0;
    for (int failAt = 1; failAt <= 30; ++failAt) {
        OomAllocState alloc;
        lua_State *L = G_API.newstate(oomLuaAlloc, &alloc);
        REQUIRE(L != nullptr, "3c newstate failed");
        G_API.openlibs(L);
        G_API.open_xlua(L);
        G_API.settop(L, 0);
        G_API.getglobal(L, "xlua");
        G_API.pushcclosure(L, mockFallbackImportType, 0);
        G_API.setfield(L, -2, "import_type");
        G_API.settop(L, 0);
        G_API.createtable(L, 0, 8);
        int cacheRef = G_API.ref(L, LUA_REGISTRYINDEX);
        uint32_t bh = G_MOCK.allocHandle(&G_MOCK.bridgeBox);
        uint32_t uh = G_MOCK.allocHandle(&G_MOCK.unityObjClass.runtimeTypeObj);
        REQUIRE(G_API.pool_init(L, bh, cacheRef, uh) == 1, "3c pool_init failed");

        alloc.allocCount = 0;
        alloc.injectedFails = 0;
        alloc.failOnAlloc = failAt;
        alloc.enabled = true;
        int ok1 = G_API.install_import_type(L);
        int ok2 = 0;
        if (ok1) {
            G_API.createtable(L, 0, 1);
            G_API.pushcclosure(L, mockGcMeta, 0);
            G_API.pushcclosure(L, mockToStringMeta, 0);
            G_API.pushcclosure(L, mockMaterialize, 0);
            ok2 = G_API.types_init(L, &G_MOCK.objectClass.selfType, &G_MOCK.runtimeTypeClass.selfType,
                                   "Assembly-CSharp.dll", 0);
        }
        alloc.enabled = false;
        G_API.settop(L, 0);
        G_API.pool_shutdown(L);
        G_API.close(L);
        if (alloc.injectedFails == 0) {
            REQUIRE(ok1 == 1 && ok2 == 1, "3c init failed without injected OOM!");
            initSteps = failAt;
            break;
        }
    }
    std::printf("    install_import_type + types_init swept 1..%d OOM points cleanly!\n", initSteps);
}

// ---------------------------------------------------------------------------
// SUITE 4: Mid-Publish Lua __gc Re-entrancy Torture (Cross-Type & Same-Type, P0-3)
// ---------------------------------------------------------------------------
struct ReentCtx {
    std::vector<MockClass *> otherClasses;
    MockClass *sameClass = nullptr;
    int fired = 0;
    bool modeSame = false;
    bool inFinalizerPhase = false;
    bool armed = false;
};
static ReentCtx G_REENT;

static int reentGcCallback(lua_State *L) {
    G_REENT.inFinalizerPhase = true;
    if (!G_REENT.armed || G_REENT.fired > 0) return 0;
    ++G_REENT.fired;
    if (G_REENT.modeSame) {
        void *innerPlan = nullptr;
        int innerTid = G_API.find_native_type(L, &G_REENT.sameClass->selfType, 1, &innerPlan);
        REQUIRE(innerTid > 0 && innerPlan != nullptr, "Same-type re-entrant registration failed!");
    } else {
        for (auto *c : G_REENT.otherClasses) {
            void *p = nullptr;
            int tid = G_API.find_native_type(L, &c->selfType, 1, &p);
            REQUIRE(tid > 0 && p != nullptr, "Cross-type re-entrant registration failed!");
        }
    }
    return 0;
}

static void armGcTrigger(lua_State *L) {
    // Finish prior GC cycle, plant 128 dying finalizable userdata, then step GC
    // until the VERY FIRST finalizer runs (confirming g->tobefnz is actively draining),
    // leaving 100+ queued finalizers ready to fire on the next allocation inside publishNativeTypeLua!
    G_REENT.inFinalizerPhase = false;
    G_REENT.armed = false;
    G_API.gc(L, LUA_GCCOLLECT, 0);
    G_API.createtable(L, 0, 1);
    G_API.pushcclosure(L, reentGcCallback, 0);
    G_API.setfield(L, -2, "__gc");
    for (int i = 0; i < 128; ++i) {
        G_API.newuserdata(L, 256);
        G_API.pushvalue(L, -2);
        G_API.setmetatable(L, -2);
        G_API.settop(L, G_API.gettop(L) - 1);
    }
    G_API.settop(L, 0);
    G_API.gc(L, LUA_GCSETPAUSE, 100);
    G_API.gc(L, LUA_GCSETSTEPMUL, 100000);
    for (int step = 0; step < 5000 && !G_REENT.inFinalizerPhase; ++step) {
        G_API.gc(L, LUA_GCSTEP, 0);
    }
    REQUIRE(G_REENT.inFinalizerPhase, "Failed to position Lua GC into finalizer phase!");
    G_REENT.armed = true;
}

static void suite4_mid_publish_gc_reentrancy() {
    std::printf("  [Suite 4] Mid-publish Lua __gc re-entrancy (cross-type + same-type)...\n");

    // 4a: Cross-type re-entrancy forcing C++ container growth while outer TypeA is mid-publish!
    {
        TestEnv env;
        env.create();
        G_REENT = {};
        G_REENT.modeSame = false;
        MockClass *outerCls = G_MOCK.addNativeClass("ReentNs", "OuterType");
        for (int i = 0; i < 24; ++i) {
            char nm[32];
            std::snprintf(nm, sizeof(nm), "Inner_%d", i);
            G_REENT.otherClasses.push_back(G_MOCK.addNativeClass("ReentNs", nm));
        }

        armGcTrigger(env.L);
        void *outerPlan = nullptr;
        int outerTid = G_API.find_native_type(env.L, &outerCls->selfType, 1, &outerPlan);
        REQUIRE(outerTid > 0 && outerPlan != nullptr, "OuterType registration failed under cross-type GC re-entrancy!");

        // Verify outer AND all 24 inner types exist and work!
        REQUIRE(runLua(env.L,
            "local o = CS.ReentNs.OuterType(); o.Hp = 42; assert(o.Hp == 42)\n"
            "for i = 0, 23 do\n"
            "  local c = CS.ReentNs['Inner_' .. i]\n"
            "  if c then local x = c(); x.Hp = i; assert(x.Hp == i) end\n"
            "end\n") == 0, "Cross-type re-entrancy corrupted types!");
        REQUIRE(G_REENT.fired >= 1, "4a cross-type __gc re-entrancy did not trigger!");
        std::printf("    4a cross-type re-entrancy fired=%d OK!\n", G_REENT.fired);
        env.destroy();
    }

    // 4b: Same-type re-entrancy (inner __gc registers the EXACT same TypeSame mid-publish!)
    {
        TestEnv env;
        env.create();
        G_REENT = {};
        G_REENT.modeSame = true;
        MockClass *sameCls = G_MOCK.addNativeClass("ReentNs", "SameType");
        G_REENT.sameClass = sameCls;

        armGcTrigger(env.L);
        void *plan1 = nullptr;
        int tid1 = G_API.find_native_type(env.L, &sameCls->selfType, 1, &plan1);
        REQUIRE(tid1 > 0 && plan1 != nullptr, "SameType registration failed under same-type GC re-entrancy!");
        REQUIRE(G_REENT.fired >= 1, "4b same-type __gc re-entrancy did not trigger!");
        void *plan2 = nullptr;
        int tid2 = G_API.find_native_type(env.L, &sameCls->selfType, 0, &plan2);
        REQUIRE(tid1 == tid2 && plan1 == plan2, "P0-3 REGRESSION: split-brain duplicate typeId/plan!");
        REQUIRE(runLua(env.L, "local o = CS.ReentNs.SameType(); o.Hp = 88; assert(o.Hp == 88)") == 0,
                "SameType unusable after re-entrancy!");
        std::printf("    4b same-type re-entrancy fired=%d OK!\n", G_REENT.fired);
        env.destroy();
    }
}

// ---------------------------------------------------------------------------
// SUITE 5: xlua.setclass / CS.T = nil + GC + xzlua_push_native_cls (P0-1)
// ---------------------------------------------------------------------------
static void suite5_gc_rooted_cls() {
    std::printf("  [Suite 5] CS.T = nil + aggressive GC + xzlua_push_native_cls (P0-1 ASan UAF test)...\n");
    TestEnv env;
    env.create();
    MockClass *cls = G_MOCK.addNativeClass("RootNs", "RootedCls");
    void *plan = nullptr;
    int tid = G_API.find_native_type(env.L, &cls->selfType, 1, &plan);
    REQUIRE(tid > 0, "find_native_type failed");

    // Erase from CS namespace & churn heap + run 3 full GCs
    REQUIRE(runLua(env.L,
        "assert(CS.RootNs.RootedCls ~= nil)\n"
        "CS.RootNs.RootedCls = nil\n"
        "CS.RootNs = nil\n"
        "for i = 1, 2000 do local t = {a=i, b=i+1, c=i+2} end\n"
        "collectgarbage('collect')\n"
        "collectgarbage('collect')\n"
        "collectgarbage('collect')\n") == 0, "GC churn script failed");

    // Push cls via xzlua_push_native_cls -> MUST push a LIVE table (not freed Table*!)
    REQUIRE(G_API.push_native_cls(env.L, tid) == 1, "P0-1 REGRESSION: push_native_cls returned 0!");
    REQUIRE(G_API.type(env.L, -1) == LUA_TTABLE, "P0-1 REGRESSION: push_native_cls did not push table!");
    // Raw-write & raw-read a key on the pushed table (ASan immediately detonates if Table* was freed!)
    G_API.pushlstring(env.L, "__alive_check", 13);
    G_API.pushinteger(env.L, 12345);
    G_API.rawset(env.L, -3);
    G_API.pushlstring(env.L, "__alive_check", 13);
    G_API.rawget(env.L, -2);
    REQUIRE(G_API.tointegerx(env.L, -1, nullptr) == 12345, "cls table write/read failed!");
    G_API.settop(env.L, 0);

    // Also test full adoption with strict _G lock!
    REQUIRE(runLua(env.L,
        "setmetatable(_G, { __index = function(_, k) error('strict _G read: ' .. tostring(k)) end, "
        "                   __newindex = function(_, k) error('strict _G write: ' .. tostring(k)) end })") == 0,
        "strict _G setup failed");
    G_API.createtable(env.L, 0, 1); // typeKey
    REQUIRE(G_API.push_native_cls(env.L, tid) == 1, "push_native_cls under strict _G failed");
    G_API.pushcclosure(env.L, mockClosureFn, 0);
    G_API.pushcclosure(env.L, mockClosureFn, 0);
    REQUIRE(G_API.adopt_native_type(env.L, tid) == 1, "adopt_native_type under strict _G failed!");
    G_API.settop(env.L, 0);

    env.destroy();
}

// ---------------------------------------------------------------------------
// SUITE 6: CS[obj:GetType()] userdata import, unknown FQN fallthrough & non-string keys
// ---------------------------------------------------------------------------
static void suite6_import_type_and_keys() {
    std::printf("  [Suite 6] CS[obj:GetType()] userdata import, unknown FQN fallthrough & non-string keys...\n");
    TestEnv env;
    env.create();
    MockClass *cls = G_MOCK.addNativeClass("ImpNs", "LazyTarget");
    (void)cls;

    // 6a: Unknown FQN must fall through to C# import_type without caching nil (P2-3)
    G_FALLBACK_IMPORT_CALLS = 0;
    REQUIRE(runLua(env.L,
        "local r1 = xlua.import_type('No.Such.Type')\n"
        "local r2 = xlua.import_type('No.Such.Type')\n"
        "assert(r1 == 'FALLBACK_IMPORT' and r2 == 'FALLBACK_IMPORT')\n") == 0,
        "P2-3 REGRESSION: unknown FQN did not fall through cleanly!");
    REQUIRE(G_FALLBACK_IMPORT_CALLS == 2, "P2-3 REGRESSION: unknown FQN cached instead of falling through!");

    // 6b-1: Non-natively-registered RuntimeType userdata MUST fall through to C# ImportType (not return nil!)
    G_MOCK.bridgeBox.items[0] = &cls->runtimeTypeObj;
    int rtSlot = G_API.pool_add(env.L, 1, 0);
    G_MOCK.bridgeBox.items[0] = nullptr;
    REQUIRE(rtSlot >= 0, "pool_add runtimeTypeObj failed");
    auto *rtUd = static_cast<XZObject *>(G_API.newuserdata(env.L, sizeof(XZObject)));
    rtUd->index = rtSlot;
    rtUd->magic = XZ_OBJECT_MAGIC;
    rtUd->receiver = &cls->runtimeTypeObj;
    rtUd->layout = nullptr;
    G_API.setglobal(env.L, "__mock_rt_ud");

    G_FALLBACK_IMPORT_CALLS = 0;
    REQUIRE(runLua(env.L, "assert(xlua.import_type(__mock_rt_ud) == 'FALLBACK_IMPORT')") == 0,
            "Unregistered RuntimeType userdata did not fall through to C# ImportType!");
    REQUIRE(G_FALLBACK_IMPORT_CALLS == 1, "Unregistered RuntimeType userdata skipped C# fallback!");

    // 6b-2: Now register ImpNs.LazyTarget natively, and test BOTH 24-byte XZObject userdata AND tagged 4-byte userdata!
    void *lazyPlan = nullptr;
    REQUIRE(G_API.find_native_type(env.L, &cls->selfType, 1, &lazyPlan) > 0, "find_native_type LazyTarget failed");
    auto *rtUd4 = static_cast<int *>(G_API.newuserdata(env.L, sizeof(int)));
    *rtUd4 = rtSlot;
    G_API.createtable(env.L, 0, 1);
    G_API.pushlightuserdata(env.L, G_API.xlua_tag());
    G_API.pushnumber(env.L, 1);
    G_API.rawset(env.L, -3);
    G_API.setmetatable(env.L, -2);
    G_API.setglobal(env.L, "__mock_rt_ud4");

    // 6b-3 (0.2.19 P3-1): Foreign 4-byte userdata colliding with rtSlot WITHOUT xlua_tag() MUST NOT trigger materialize!
    auto *foreignUd4 = static_cast<int *>(G_API.newuserdata(env.L, sizeof(int)));
    *foreignUd4 = rtSlot;
    G_API.setglobal(env.L, "__foreign_ud4");

    G_MATERIALIZE_CALLS = 0;
    G_LAST_MAT_OP = -1;
    G_FALLBACK_IMPORT_CALLS = 0;
    REQUIRE(runLua(env.L,
        "assert(xlua.import_type(__mock_rt_ud) == true)\n"
        "assert(xlua.import_type(__mock_rt_ud4) == true)\n"
        "assert(xlua.import_type(__foreign_ud4) == 'FALLBACK_IMPORT')\n") == 0,
        "P1-1/P3-1 REGRESSION: xlua.import_type(RuntimeType/foreign userdata) failed!");
    REQUIRE(G_MATERIALIZE_CALLS == 2 && G_LAST_MAT_OP == 0 && G_FALLBACK_IMPORT_CALLS == 1,
            "P1-1/P3-1 REGRESSION: RuntimeType/foreign userdata materialize counts wrong!");

    // 6c: Non-string key (integer 123) on native instance must NOT coerce number to string or trigger materialize (P3-1)
    MockClass *keyCls = G_MOCK.addNativeClass("KeyNs", "KeyTarget");
    void *plan = nullptr;
    int tid = G_API.find_native_type(env.L, &keyCls->selfType, 1, &plan);
    REQUIRE(tid > 0, "find_native_type KeyTarget failed");
    int matBefore = G_MATERIALIZE_CALLS;
    REQUIRE(runLua(env.L,
        "local o = CS.KeyNs.KeyTarget()\n"
        "local v = o[123]\n"
        "assert(v == nil)\n") == 0, "P3-1 REGRESSION: numeric key on native instance failed!");
    REQUIRE(G_MATERIALIZE_CALLS == matBefore, "P3-1 REGRESSION: numeric key on instance triggered materialize!");

    env.destroy();
}

// ---------------------------------------------------------------------------
// SUITE 7: XZLUA_FRESH_STRINGS (freshStrings=1) + Cross-DSO EH trampoline + ABI probe
// ---------------------------------------------------------------------------
static void suite7_fresh_strings_and_eh() {
    std::printf("  [Suite 7] freshStrings=1 string field writability + Cross-DSO EH + probe_abi...\n");

    // 7a: freshStrings=1 disables native string field write (forces materialize callback)
    {
        TestEnv env;
        env.create(/*freshStrings=*/1);
        MockClass *cls = G_MOCK.addNativeClass("FreshNs", "FreshObj");
        void *plan = nullptr;
        REQUIRE(G_API.find_native_type(env.L, &cls->selfType, 1, &plan) > 0, "find_native_type FreshObj failed");
        G_MATERIALIZE_CALLS = 0;
        G_LAST_MAT_OP = -1;
        REQUIRE(runLua(env.L, "local o = CS.FreshNs.FreshObj(); o.Label = 'hello'") == 0,
                "FreshObj string write failed");
        // With freshStrings=1, native write MUST fall back to MatOp::FieldSet (6)!
        REQUIRE(G_MATERIALIZE_CALLS >= 1 && G_LAST_MAT_OP == 6,
                "P2-5 REGRESSION: freshStrings=1 bypassed C# FieldSet for string field!");
        env.destroy();
    }

    // 7b: freshStrings=0 allows native string field write without invoking materialize
    {
        TestEnv env;
        env.create(/*freshStrings=*/0);
        MockClass *cls = G_MOCK.addNativeClass("FreshNs", "FastStrObj");
        void *plan = nullptr;
        REQUIRE(G_API.find_native_type(env.L, &cls->selfType, 1, &plan) > 0, "find_native_type FastStrObj failed");
        G_MATERIALIZE_CALLS = 0;
        REQUIRE(runLua(env.L, "local o = CS.FreshNs.FastStrObj(); o.Label = 'hello'") == 0,
                "FastStrObj string write failed");
        REQUIRE(G_MATERIALIZE_CALLS == 0, "freshStrings=0 unexpectedly fell back to C# FieldSet!");
        env.destroy();
    }

    // 7c: Real 2-DLL Cross-DSO EH trampoline (XZLuaIl2CppGuard.cpp) + xzlua_probe_abi == 0x7FF (2047)
    uint32_t hObj = G_MOCK.allocHandle(&G_MOCK.sentinelObj);
    uint32_t hType = G_MOCK.allocHandle(&G_MOCK.sentinelClass.runtimeTypeObj);
    uint32_t hArr = G_MOCK.allocHandle(&G_MOCK.sentinelArray);
    uint32_t hAdd = G_MOCK.allocHandle(&G_MOCK.mAdd);
    uint32_t hVec = G_MOCK.allocHandle(&G_MOCK.mVec);
    uint32_t hPod = G_MOCK.allocHandle(&G_MOCK.mPod12);
    uint32_t hThr = G_MOCK.allocHandle(&G_MOCK.mThrow);
    uint32_t mask = 0;
    int ok = G_API.probe_abi(hObj, hType, hArr, hAdd, hVec, hPod, hThr, &mask);
    std::printf("    xzlua_probe_abi => ok=%d mask=0x%X (%u)\n", ok, mask, mask);
    REQUIRE(ok == 1 && mask == 0x7FFu, "xzlua_probe_abi did not achieve full 0x7FF mask!");
}

// ---------------------------------------------------------------------------
// SUITE 8: Inline Vector (E1/E2) float-int keys, fractional reject & genaccessor error
// ---------------------------------------------------------------------------
static int dummyCtor(lua_State *) { return 0; }

static int mockVec3Index(lua_State *L) {
    float x = 0, y = 0, z = 0;
    if (!G_API.read_vector(L, 1, 3, &x, &y, &z)) return 0;
    if (G_API.type(L, 2) == LUA_TSTRING) {
        const char *k = G_API.tolstring(L, 2, nullptr);
        if (k && k[0] == 'x' && k[1] == 0) { G_API.pushnumber(L, x); return 1; }
        if (k && k[0] == 'y' && k[1] == 0) { G_API.pushnumber(L, y); return 1; }
        if (k && k[0] == 'z' && k[1] == 0) { G_API.pushnumber(L, z); return 1; }
    } else if (G_API.type(L, 2) == LUA_TNUMBER) {
        int isnum = 0;
        lua_Number n = G_API.tonumberx(L, 2, &isnum);
        if (isnum) {
            if (n == 0.0) { G_API.pushnumber(L, x); return 1; }
            if (n == 1.0) { G_API.pushnumber(L, y); return 1; }
            if (n == 2.0) { G_API.pushnumber(L, z); return 1; }
        }
    }
    return 0;
}

static void suite8_inline_vectors(int expectInline) {
    int gotInline = G_API.inline_vectors();
    REQUIRE(gotInline == expectInline, "xzlua_inline_vectors mismatch!");
    if (!expectInline) {
        std::printf("  [Suite 8] Inline vectors disabled on bridge (D+) OK!\n");
        return;
    }
    std::printf("  [Suite 8] Inline vectors v[0.0..2.0] R/W + JIT loop + genaccessor guidance...\n");
    TestEnv env;
    env.create();

    G_API.createtable(env.L, 0, 2);
    G_API.createtable(env.L, 0, 2);
    G_API.pushnil(env.L);
    G_API.pushcclosure(env.L, dummyCtor, 1);
    G_API.setfield(env.L, -2, "__call");
    G_API.setmetatable(env.L, -2);
    G_API.vector_class(env.L, -1, 3);
    G_API.setglobal(env.L, "Vec3Cls");

    G_API.createtable(env.L, 0, 4);
    G_API.pushnil(env.L);
    G_API.pushcclosure(env.L, mockVec3Index, 1);
    G_API.setfield(env.L, -2, "__index");
    int mtRef = G_API.ref(env.L, LUA_REGISTRYINDEX);
    int vtag = G_API.vector_tag(env.L, mtRef, 3);
    REQUIRE(vtag > 0, "xzlua_vector_tag failed");
    REQUIRE(G_API.write_vector(env.L, 0, vtag, 1.5f, 2.5f, 3.5f) != 0, "xzlua_write_vector failed");
    G_API.setglobal(env.L, "gvec");

    REQUIRE(runLua(env.L,
        "local v = gvec\n"
        "assert(v.x == 1.5 and v.y == 2.5 and v.z == 3.5)\n"
        "assert(v[0] == 1.5 and v[1] == 2.5 and v[2] == 3.5)\n"
        "assert(v[0.0] == 1.5 and v[1.0] == 2.5 and v[2.0] == 3.5)\n"
        "local function hot(u)\n"
        "  for i = 1, 200 do\n"
        "    u[0.0] = 9.25; u[1.0] = 8.5; u[2.0] = 7.75\n"
        "    assert(u[0.0] == 9.25 and u[1.0] == 8.5 and u[2.0] == 7.75)\n"
        "  end\n"
        "  return u\n"
        "end\n"
        "v = hot(v)\n"
        "assert(not pcall(function() v[0.5] = 1 end))\n"
        "local g, s = xlua.genaccessor(0, 8)\n"
        "assert(g(v) == 9.25)\n"
        "local ok, err = pcall(s, v, 42.0)\n"
        "assert(not ok and tostring(err):find('XZLUA_BOXED_VECTORS', 1, true))\n"
        "gvec = v\n") == 0, "Inline vector Lua assertions failed!");

    G_API.getglobal(env.L, "gvec");
    float x = 0, y = 0, z = 0;
    REQUIRE(G_API.read_vector(env.L, -1, 3, &x, &y, &z) != 0, "xzlua_read_vector failed");
    REQUIRE(x == 9.25f && y == 8.5f && z == 7.75f, "xzlua_read_vector values wrong");
    G_API.settop(env.L, 0);

    // 8b: Verify debug.sethook (hookmask) does not corrupt inline vector reads/writes & native hot loop stays intact
    MockClass *hotCls = G_MOCK.addNativeClass("HotNs", "HotObj");
    void *hotPlan = nullptr;
    REQUIRE(G_API.find_native_type(env.L, &hotCls->selfType, 1, &hotPlan) > 0, "find_native_type HotObj failed");
    REQUIRE(runLua(env.L,
        "local o = CS.HotNs.HotObj()\n"
        "local function hotCall(x)\n"
        "  for i = 1, 200 do x:AddHp(1) end\n"
        "  return x.Hp\n"
        "end\n"
        "assert(hotCall(o) == 300)\n"
        "local hooks = 0\n"
        "debug.sethook(function() hooks = hooks + 1 end, 'c')\n"
        "local v = gvec\n"
        "v[0.0] = 3.25\n"
        "assert(v.x == 3.25 and v[0.0] == 3.25)\n"
        "debug.sethook()\n"
        "assert(hooks > 0)\n") == 0, "Suite 8b hot loop / hookmask check failed!");

    env.destroy();
}

// ---------------------------------------------------------------------------
// SUITE 9: 4-Thread Concurrent Multi-LuaEnv Lifecycle Stress under ASan
// ---------------------------------------------------------------------------
static void suite9_multithread_envs() {
    std::printf("  [Suite 9] 4-thread concurrent multi-LuaEnv lifecycle stress (4x12=48 envs)...\n");
    std::vector<MockClass *> sharedClasses;
    for (int i = 0; i < 8; ++i) {
        char nm[32];
        std::snprintf(nm, sizeof(nm), "MtCls_%d", i);
        sharedClasses.push_back(G_MOCK.addNativeClass("MtNs", nm));
    }

    std::vector<std::thread> threads;
    for (int tid = 0; tid < 4; ++tid) {
        threads.emplace_back([tid, &sharedClasses]() {
            for (int iter = 0; iter < 12; ++iter) {
                OomAllocState alloc;
                MockArray box{};
                box.klass = &G_MOCK.arrayClass;
                box.maxLength = 1;
                lua_State *L = G_API.newstate(oomLuaAlloc, &alloc);
                REQUIRE(L != nullptr, "MT newstate failed");
                G_API.openlibs(L);
                G_API.open_xlua(L);
                G_API.settop(L, 0);

                G_API.getglobal(L, "xlua");
                G_API.pushcclosure(L, mockFallbackImportType, 0);
                G_API.setfield(L, -2, "import_type");
                G_API.settop(L, 0);

                G_API.createtable(L, 0, 8);
                G_API.pushvalue(L, -1);
                G_API.setglobal(L, "CS");
                G_API.pushlstring(L, "xlua_csharp_namespace", 21);
                G_API.pushvalue(L, -2);
                G_API.rawset(L, LUA_REGISTRYINDEX);
                G_API.settop(L, 0);
                for (const char *tbl : {"LuaIndexs", "LuaNewIndexs", "LuaClassIndexs", "LuaClassNewIndexs"}) {
                    G_API.pushlstring(L, tbl, std::strlen(tbl));
                    G_API.createtable(L, 0, 4);
                    G_API.rawset(L, LUA_REGISTRYINDEX);
                }
                G_API.createtable(L, 0, 16);
                int cacheRef = G_API.ref(L, LUA_REGISTRYINDEX);
                uint32_t bh = G_MOCK.allocHandle(&box);
                uint32_t uh = G_MOCK.allocHandle(&G_MOCK.unityObjClass.runtimeTypeObj);
                REQUIRE(G_API.pool_init(L, bh, cacheRef, uh) == 1, "MT pool_init failed");
                REQUIRE(G_API.install_import_type(L) == 1, "MT install_import_type failed");
                G_API.createtable(L, 0, 1);
                G_API.pushcclosure(L, mockGcMeta, 0);
                G_API.pushcclosure(L, mockToStringMeta, 0);
                G_API.pushcclosure(L, mockMaterialize, 0);
                REQUIRE(G_API.types_init(L, &G_MOCK.objectClass.selfType, &G_MOCK.runtimeTypeClass.selfType,
                                         "Assembly-CSharp.dll", 0) == 1, "MT types_init failed");

                // Add/remove 200 objects per cycle (concurrent RootPagePool pressure)
                std::vector<int> slots;
                slots.reserve(200);
                for (int k = 0; k < 200; ++k) {
                    box.items[0] = m_object_new(sharedClasses[(tid + k) & 7]);
                    int s = G_API.pool_add(L, 1, 0);
                    REQUIRE(s >= 0, "MT pool_add failed");
                    slots.push_back(s);
                }
                box.items[0] = nullptr;

                // Register & exercise native classes concurrently inside each independent LuaEnv
                for (auto *c : sharedClasses) {
                    void *pl = nullptr;
                    REQUIRE(G_API.find_native_type(L, &c->selfType, 1, &pl) > 0, "MT find_native_type failed");
                }
                REQUIRE(runLua(L,
                    "local o = CS.MtNs.MtCls_0()\n"
                    "for i = 1, 50 do o:AddHp(2) end\n"
                    "assert(o.Hp == 200)\n") == 0, "MT Lua loop failed");

                for (int s : slots) {
                    REQUIRE(G_API.pool_remove(L, s, 1) == 1, "MT pool_remove failed");
                }
                box.items[0] = nullptr;
                G_API.pool_shutdown(L);
                G_API.close(L);
                G_MOCK.freeHandle(bh);
                G_MOCK.freeHandle(uh);
            }
        });
    }
    for (auto &th : threads) th.join();
    REQUIRE(G_MOCK.activeRoots.empty(), "Suite 9 MT leaked mono_gc_register_root!");
    REQUIRE(G_MOCK.activeFixed.empty(), "Suite 9 MT leaked il2cpp_gc_alloc_fixed!");
}

// ---------------------------------------------------------------------------
// SUITE 10: Seeded Chaos Monkey Fuzzing (2 seeds x 3,000 ops = 6,000 ops/engine under ASan)
// ---------------------------------------------------------------------------
static uint64_t xorshift64(uint64_t &s) {
    s ^= s << 13;
    s ^= s >> 7;
    s ^= s << 17;
    return s;
}

static void suite10_chaos_fuzz() {
    std::printf("  [Suite 10] Seeded Chaos Monkey ASan Fuzzing (2 seeds x 3,000 ops = 6,000 ops)...\n");
    for (int seedIdx = 0; seedIdx < 2; ++seedIdx) {
        uint64_t rng = seedIdx == 0 ? 0x123456789ABCDEF0ULL : 0xFEDCBA9876543211ULL;
        TestEnv env;
        env.create();

        std::vector<MockClass *> fuzzClasses;
        std::vector<int> fuzzTids;
        std::vector<void *> fuzzPlans;
        for (int i = 0; i < 12; ++i) {
            char nm[32];
            std::snprintf(nm, sizeof(nm), "Fuzz_%d_%d", seedIdx, i);
            fuzzClasses.push_back(G_MOCK.addNativeClass("FuzzNs", nm));
            fuzzTids.push_back(0);
            fuzzPlans.push_back(nullptr);
        }

        struct LiveSlot {
            int slot;
            int ref; // LUA_NOREF if dropped/unpinned
            XZObject *ud;
            MockObject *obj;
        };
        std::vector<LiveSlot> live;
        live.reserve(6000);
        int oomHits = 0;

        for (int op = 0; op < 3000; ++op) {
            uint64_t r = xorshift64(rng);
            int action = static_cast<int>(r % 100);
            if (action < 28 && live.size() < 4500) {
                // Add object + attach XZObject userdata (crosses 4096-slot page boundary!)
                size_t ci = r % fuzzClasses.size();
                if (fuzzTids[ci] == 0) {
                    void *pl = nullptr;
                    int tid = G_API.find_native_type(env.L, &fuzzClasses[ci]->selfType, 1, &pl);
                    if (tid > 0) { fuzzTids[ci] = tid; fuzzPlans[ci] = pl; }
                }
                if (fuzzTids[ci] > 0) {
                    auto *obj = static_cast<MockObject *>(m_object_new(fuzzClasses[ci]));
                    obj->hp = op;
                    G_MOCK.bridgeBox.items[0] = obj;
                    int slot = G_API.pool_add(env.L, 1, 0);
                    G_MOCK.bridgeBox.items[0] = nullptr;
                    REQUIRE(slot >= 0, "Fuzz pool_add failed");
                    auto *ud = static_cast<XZObject *>(G_API.newuserdata(env.L, sizeof(XZObject)));
                    ud->magic = XZ_OBJECT_MAGIC;
                    ud->index = slot;
                    ud->receiver = nullptr;
                    ud->layout = nullptr;
                    G_API.rawgeti(env.L, LUA_REGISTRYINDEX, fuzzTids[ci]);
                    G_API.setmetatable(env.L, -2);
                    G_API.pushvalue(env.L, -1);
                    int uref = G_API.ref(env.L, LUA_REGISTRYINDEX);
                    uint32_t h = G_MOCK.allocHandle(obj);
                    G_API.attach(env.L, fuzzPlans[ci], h, slot);
                    G_API.settop(env.L, 0);
                    G_MOCK.freeHandle(h);
                    live.push_back({slot, uref, ud, obj});
                }
            } else if (action < 48 && !live.empty()) {
                // Remove random slot (optionally clearing cacheRef first to force direct backpointer path!)
                size_t idx = r % live.size();
                LiveSlot ls = live[idx];
                if ((r & 1) == 0) {
                    G_API.rawgeti(env.L, LUA_REGISTRYINDEX, env.cacheRef);
                    G_API.pushnil(env.L);
                    G_API.rawseti(env.L, -2, ls.slot);
                    G_API.settop(env.L, 0);
                }
                REQUIRE(G_API.pool_remove(env.L, ls.slot, 1) == 1, "Fuzz pool_remove failed");
                G_MOCK.bridgeBox.items[0] = nullptr;
                if (ls.ref != -2) {
                    REQUIRE(ls.ud->receiver == nullptr && ls.ud->layout == nullptr,
                            "FUZZ UAF DETECTED: pool_remove left dangling receiver/layout!");
                    // Simulate __gc completion so Lua does not invoke a second __gc on the recycled slot index.
                    G_API.rawgeti(env.L, LUA_REGISTRYINDEX, ls.ref);
                    G_API.pushnil(env.L);
                    G_API.setmetatable(env.L, -2);
                    G_API.settop(env.L, 0);
                    G_API.unref(env.L, LUA_REGISTRYINDEX, ls.ref);
                }
                live[idx] = live.back();
                live.pop_back();
            } else if (action < 58 && !live.empty()) {
                // Strip metatable + unpin -> forces Lua GC freeobj(LUA_TUSERDATA) -> xzlua_udata_free!
                size_t idx = r % live.size();
                if (live[idx].ref != -2) {
                    G_API.rawgeti(env.L, LUA_REGISTRYINDEX, live[idx].ref);
                    G_API.pushnil(env.L);
                    G_API.setmetatable(env.L, -2);
                    G_API.settop(env.L, 0);
                    G_API.unref(env.L, LUA_REGISTRYINDEX, live[idx].ref);
                    live[idx].ref = -2; // ud may now be freed by Lua GC!
                    live[idx].ud = nullptr;
                }
            } else if (action < 68 && !live.empty()) {
                // Replace object in slot
                size_t idx = r % live.size();
                auto *newObj = static_cast<MockObject *>(m_object_new(&G_MOCK.sentinelClass));
                G_MOCK.bridgeBox.items[0] = newObj;
                REQUIRE(G_API.pool_replace(env.L, live[idx].slot, 1) == 1, "Fuzz pool_replace failed");
                G_MOCK.bridgeBox.items[0] = nullptr;
                if (live[idx].ref != -2) {
                    REQUIRE(live[idx].ud->receiver == nullptr, "FUZZ: pool_replace left old receiver!");
                }
                live[idx].obj = newObj;
            } else if (action < 78) {
                // Register a brand-new class, optionally with 1-shot OOM injected!
                char nm[48];
                std::snprintf(nm, sizeof(nm), "Dyn_%d_%d", seedIdx, op);
                MockClass *nc = G_MOCK.addNativeClass("FuzzDyn", nm);
                bool doOom = ((r % 5) == 0);
                if (doOom) {
                    env.alloc.allocCount = 0;
                    env.alloc.injectedFails = 0;
                    env.alloc.failOnAlloc = 1 + static_cast<int>(r % 25);
                    env.alloc.enabled = true;
                }
                void *pl = nullptr;
                int tid = G_API.find_native_type(env.L, &nc->selfType, 1, &pl);
                env.alloc.enabled = false;
                if (doOom && env.alloc.injectedFails > 0) ++oomHits;
                if (tid > 0) {
                    // Randomly null out CS.FuzzDyn[nm] then verify push_native_cls stays GC-rooted!
                    if ((r & 3) == 0) {
                        std::string killCs = std::string("CS.FuzzDyn.") + nm + " = nil";
                        REQUIRE(runLua(env.L, killCs.c_str()) == 0, "Fuzz null CS failed");
                        G_API.gc(env.L, LUA_GCSTEP, 8);
                    }
                    REQUIRE(G_API.push_native_cls(env.L, tid) == 1, "FUZZ P0-1: push_native_cls lost clsRef!");
                    REQUIRE(G_API.type(env.L, -1) == LUA_TTABLE, "FUZZ P0-1: cls not table!");
                    G_API.settop(env.L, 0);
                }
            } else if (action < 88) {
                // Incremental or full GC step
                G_API.gc(env.L, (r & 3) == 0 ? LUA_GCCOLLECT : LUA_GCSTEP, 4);
            } else if (action < 94) {
                // Exercise Lua native ctor + field R/W + method call
                size_t ci = r % fuzzClasses.size();
                if (fuzzTids[ci] > 0) {
                    char code[256];
                    std::snprintf(code, sizeof(code),
                        "local c = CS.FuzzNs.Fuzz_%d_%zu; if c then local o = c(); o.Hp = 77; o:AddHp(3); assert(o.Hp == 80) end",
                        seedIdx, ci);
                    REQUIRE(runLua(env.L, code) == 0, "Fuzz Lua execution failed!");
                }
            } else {
                // Toggle debug.sethook briefly
                REQUIRE(runLua(env.L,
                    "debug.sethook(function() end, 'c'); local x = 1 + 2; debug.sethook()") == 0,
                    "Fuzz sethook toggle failed!");
            }
            REQUIRE(G_API.gettop(env.L) == 0, "Fuzz leaked Lua stack!");
        }

        // Shutdown & verify every still-pinned userdata got cleanly retired!
        G_API.pool_shutdown(env.L);
        for (auto &ls : live) {
            if (ls.ref != -2) {
                REQUIRE(ls.ud->receiver == nullptr && ls.ud->layout == nullptr,
                        "Fuzz pool_shutdown missed retiring a live userdata!");
                G_API.unref(env.L, LUA_REGISTRYINDEX, ls.ref);
            }
        }
        env.destroy();
        REQUIRE(G_MOCK.activeRoots.empty(), "Suite 10 fuzz leaked mono_gc_register_root!");
        REQUIRE(G_MOCK.activeFixed.empty(), "Suite 10 fuzz leaked il2cpp_gc_alloc_fixed!");
        std::printf("    seed %d: 3,000 chaos ops + %d OOM injections passed with 0 UAF / 0 leaks!\n", seedIdx, oomHits);
    }
}

// ---------------------------------------------------------------------------
// SUITE 11: Native Ctor/Method Exceptions (Cold+Hot/JIT) + Method-Index Re-entrancy +
//           Watch Revocation Deopt + Poisoned Userdata Boundary Torture
// ---------------------------------------------------------------------------
static void suite11_exceptions_reentrancy_and_poison(int expectInline) {
    std::printf("  [Suite 11] Cold+Hot/JIT native exceptions, method re-entrancy, watch revoke & poisoned inputs...\n");
    TestEnv env;
    env.create();

    // 11a: Throwing native .ctor -> propagates "c# exception:CtorBoom" cleanly without leaking slot!
    MockClass *throwCtorCls = G_MOCK.addNativeClass("ExcNs", "BadCtor", /*throwingCtor=*/true);
    void *tcPlan = nullptr;
    REQUIRE(G_API.find_native_type(env.L, &throwCtorCls->selfType, 1, &tcPlan) > 0, "find BadCtor failed");
    REQUIRE(runLua(env.L,
        "local ok, err = pcall(function() return CS.ExcNs.BadCtor() end)\n"
        "assert(not ok and tostring(err):find('CtorBoom', 1, true), 'BadCtor err: ' .. tostring(err))\n") == 0,
        "11a throwing native ctor failed!");

    // 11b: Throwing native action BOTH cold (call #1) AND hot/JIT-compiled (call #150)!
    MockClass *actCls = G_MOCK.addNativeClass("ExcNs", "ActObj");
    void *actPlan = nullptr;
    REQUIRE(G_API.find_native_type(env.L, &actCls->selfType, 1, &actPlan) > 0, "find ActObj failed");
    REQUIRE(runLua(env.L,
        "local o = CS.ExcNs.ActObj()\n"
        "local ok1, err1 = pcall(function() o:AddHp(-999) end)\n"
        "assert(not ok1 and tostring(err1):find('ActionBoom', 1, true), 'cold AddHp err: ' .. tostring(err1))\n"
        "local function hotRun(x, d)\n"
        "  for i = 1, 150 do x:AddHp(d) end\n"
        "end\n"
        "hotRun(o, 1)\n"
        "assert(o.Hp == 250)\n"
        "local ok2, err2 = pcall(hotRun, o, -999)\n"
        "assert(not ok2 and tostring(err2):find('ActionBoom', 1, true), 'hot/JIT AddHp err: ' .. tostring(err2))\n"
        "assert(o.Hp == 250)\n") == 0,
        "11b cold/hot native action exception failed!");

    // 11c: xzlua_native_method_index re-entrant population (P2-2): must return pre-populated 999, NOT 777!
    MockClass *reCls = G_MOCK.addNativeClass("ExcNs", "ReMethodObj");
    void *rePlan = nullptr;
    int reTid = G_API.find_native_type(env.L, &reCls->selfType, 1, &rePlan);
    REQUIRE(reTid > 0, "find ReMethodObj failed");
    // Grab methods table (upvalue 1 of mt.__index) via Lua debug.getupvalue so mockMaterialize can pre-populate it!
    REQUIRE(runLua(env.L,
        "local o = CS.ExcNs.ReMethodObj()\n"
        "local mt = getmetatable(o)\n"
        "local _, methods = debug.getupvalue(mt.__index, 1)\n"
        "__prepop_methods = methods\n") == 0, "11c setup methods failed");
    G_PREPOPULATE_METHOD_IN_MAT = true;
    REQUIRE(runLua(env.L,
        "local o = CS.ExcNs.ReMethodObj()\n"
        "local r = o:Compute(5)\n"
        "assert(r == 999, 'P2-2 REGRESSION: re-entrant methods[name] overwritten! got ' .. tostring(r))\n") == 0,
        "11c xzlua_native_method_index re-entrancy failed!");
    G_PREPOPULATE_METHOD_IN_MAT = false;

    // 11d: Warm up hot IC/JIT field read (150x), then mutate mt.__index live!
    // Must cleanly revoke watch, deopt hotRead() to return 8888 (NOT stale 100!),
    // serve o.Custom == 4242, and on ZLuaVM (expectInline=1) cleanly deopt orig(o, 'Hp')
    // through MatOp::FieldGet (mockMaterialize -> 777) while bridge returns direct 100!
    G_LAST_MAT_OP = -1;
    REQUIRE(runLua(env.L, expectInline
        ? "local o = CS.ExcNs.ActObj()\n"
          "local function hotRead(x) return x.Hp end\n"
          "for i = 1, 150 do assert(hotRead(o) == 100) end\n"
          "local mt = getmetatable(o)\n"
          "local orig = mt.__index\n"
          "mt.__index = function(self, k)\n"
          "  if k == 'Hp' then return 8888 end\n"
          "  if k == 'Custom' then return 4242 end\n"
          "  return orig(self, k)\n"
          "end\n"
          "assert(hotRead(o) == 8888, 'stale IC/JIT after mt.__index mutation: ' .. tostring(hotRead(o)))\n"
          "assert(o.Custom == 4242)\n"
          "assert(orig(o, 'Hp') == 777, 'expected ZLuaVM FieldGet deopt (777), got ' .. tostring(orig(o, 'Hp')))\n"
        : "local o = CS.ExcNs.ActObj()\n"
          "local function hotRead(x) return x.Hp end\n"
          "for i = 1, 150 do assert(hotRead(o) == 100) end\n"
          "local mt = getmetatable(o)\n"
          "local orig = mt.__index\n"
          "mt.__index = function(self, k)\n"
          "  if k == 'Hp' then return 8888 end\n"
          "  if k == 'Custom' then return 4242 end\n"
          "  return orig(self, k)\n"
          "end\n"
          "assert(hotRead(o) == 8888)\n"
          "assert(o.Custom == 4242)\n"
          "assert(orig(o, 'Hp') == 100)\n") == 0,
        "11d watch revocation / hot JIT deopt failed!");
    if (expectInline) {
        REQUIRE(G_LAST_MAT_OP == 5, "11d expected MatOp::FieldGet (5) after ZLuaVM watch revocation!");
    }

    // 11e: Poisoned / corrupted userdata & out-of-range slot inputs (MUST NOT crash or OOB under ASan!)
    {
        // Bad magic XZObject
        auto *badMagic = static_cast<XZObject *>(G_API.newuserdata(env.L, sizeof(XZObject)));
        badMagic->magic = 0xDEADBEEFu;
        badMagic->index = 0;
        badMagic->receiver = reinterpret_cast<void *>(0x1);
        badMagic->layout = reinterpret_cast<void *>(0x2);
        G_API.attach(env.L, actPlan, 0, 0);
        G_API.setglobal(env.L, "__bad_magic");

        // Tiny 1-byte and oversized 64-byte userdata
        G_API.newuserdata(env.L, 1);
        G_API.setglobal(env.L, "__ud_1b");
        G_API.newuserdata(env.L, 64);
        G_API.setglobal(env.L, "__ud_64b");

        // Negative & huge out-of-range slot indices
        G_API.detach(env.L, -1, 1);
        G_API.detach(env.L, 9999999, 1);
        G_API.retire_slot(env.L, env.cacheRef, -1);
        G_API.retire_slot(env.L, env.cacheRef, 9999999);
        REQUIRE(G_API.pool_get(env.L, -1) == 0, "pool_get(-1) must return 0");
        REQUIRE(G_API.pool_get(env.L, 9999999) == 0, "pool_get(9999999) must return 0");
        REQUIRE(G_API.pool_remove(env.L, -1, 1) == 0, "pool_remove(-1) must return 0");
        REQUIRE(G_API.pool_remove(env.L, 9999999, 1) == 0, "pool_remove(9999999) must return 0");
        REQUIRE(G_API.pool_replace(env.L, -1, 1) == 0, "pool_replace(-1) must return 0");
        REQUIRE(G_API.pool_replace(env.L, 9999999, 1) == 0, "pool_replace(9999999) must return 0");

        REQUIRE(runLua(env.L,
            "assert(xlua.import_type(__bad_magic) == 'FALLBACK_IMPORT')\n"
            "assert(xlua.import_type(__ud_1b) == 'FALLBACK_IMPORT')\n"
            "assert(xlua.import_type(__ud_64b) == 'FALLBACK_IMPORT')\n") == 0,
            "11e poisoned userdata import_type failed!");
    }

    G_API.settop(env.L, 0);
    env.destroy();
    REQUIRE(G_MOCK.activeRoots.empty(), "Suite 11 leaked mono_gc_register_root!");
}

// ---------------------------------------------------------------------------
// SUITE 12: 0.2.19 Adversarial Review Regressions (P1-1, P1-2, P2-1, P3-2)
// ---------------------------------------------------------------------------
static void suite12_review_0219_regressions() {
    std::printf("  [Suite 12] 0.2.19 review regressions (long-FQN OOM rollback, non-table metamethods, spare-page OOM, fallback retire)...\n");

    // 12a (P1-2): Exhaustive PERSISTENT OOM sweep on >40-byte LONG FQN class ->
    // zero-alloc clearRegistryEntryZeroAlloc must NEVER leave zombie REGISTRY[fqn] even when ALL Lua allocs fail!
    {
        MockClass *longCls = G_MOCK.addNativeClass(
            "VeryLongNamespaceForZeroAllocOomRollbackCheck.DeepSubNamespace",
            "LongClassNameExceeding40BytesForTStringCheck");
        std::string fqn = longCls->ns + "." + longCls->name;
        int maxHit = 0;
        for (int k = 1; k <= 64; ++k) {
            TestEnv env;
            env.create();
            env.alloc.enabled = true;
            env.alloc.persistent = true;
            env.alloc.allocCount = 0;
            env.alloc.injectedFails = 0;
            env.alloc.failOnAlloc = k;
            void *p = nullptr;
            int tid = G_API.find_native_type(env.L, &longCls->selfType, 1, &p);
            env.alloc.enabled = false;
            env.alloc.persistent = false;
            G_API.settop(env.L, 0);
            if (env.alloc.injectedFails == 0) {
                REQUIRE(tid > 0, "12a long-FQN registration should succeed when no OOM injected");
                maxHit = k - 1;
                REQUIRE(runLua(env.L,
                    "local o = CS.VeryLongNamespaceForZeroAllocOomRollbackCheck.DeepSubNamespace.LongClassNameExceeding40BytesForTStringCheck()\n"
                    "assert(o.Hp == 100)\n") == 0, "12a long-FQN class unusable after OOM sweep!");
                env.destroy();
                break;
            }
            REQUIRE(tid == 0, "12a long-FQN registration succeeded despite persistent OOM");
            // Verify LUA_REGISTRYINDEX[longFqn] is NIL (NOT a zombie mt pointing to freed Layout*!)
            G_API.pushlstring(env.L, fqn.c_str(), fqn.size());
            G_API.rawget(env.L, LUA_REGISTRYINDEX);
            REQUIRE(G_API.type(env.L, -1) == LUA_TNIL, "P1-2 REGRESSION: zombie plan->mt left in LUA_REGISTRYINDEX[longFqn]!");
            G_API.settop(env.L, 0);
            // Retry with OOM disabled -> MUST succeed cleanly!
            tid = G_API.find_native_type(env.L, &longCls->selfType, 1, &p);
            REQUIRE(tid > 0, "12a long-FQN retry after persistent OOM failed!");
            env.destroy();
        }
        REQUIRE(maxHit >= 20, "12a long-FQN persistent OOM sweep did not hit expected allocation points");
    }

    // 12b (P2-1): Unprivileged Lua calling cls_index / method_index / field_index with non-table arg 1 MUST NOT crash!
    {
        TestEnv env;
        env.create();
        MockClass *cls = G_MOCK.addNativeClass("Rev12Ns", "MetaGuardObj");
        void *plan = nullptr;
        REQUIRE(G_API.find_native_type(env.L, &cls->selfType, 1, &plan) > 0, "12b find MetaGuardObj failed");
        REQUIRE(runLua(env.L,
            "local c = CS.Rev12Ns.MetaGuardObj\n"
            "local cmt = getmetatable(c)\n"
            "assert(cmt.__index(123, 'UnderlyingSystemType') == nil)\n"
            "assert(cmt.__index({}, 'UnderlyingSystemType') == nil)\n"
            "local o = c()\n"
            "local omt = getmetatable(o)\n"
            "local _, methods = debug.getupvalue(omt.__index, 1)\n"
            "local _, getters = debug.getupvalue(omt.__index, 2)\n"
            "local _, setters = debug.getupvalue(omt.__newindex, 1)\n"
            "assert(getmetatable(methods).__index(123, 'AddHp') == nil)\n"
            "assert(getmetatable(methods).__index({}, 'AddHp') == nil)\n"
            "assert(getmetatable(getters).__index(123, 'Hp') == nil)\n"
            "assert(getmetatable(setters).__index(123, 'Hp') == nil)\n"
            "assert(o.Hp == 100)\n") == 0, "P2-1 REGRESSION: non-table metamethod call crashed or failed!");
        env.destroy();
    }

    // 12c (P1-1): Managed-pool fallback mode (pool_init NOT active -> slotToUdata + xzlua_retire_slot clears receiver!)
    {
        TestEnv env;
        env.create();
        // Shut down native objectStore so xzlua_attach uses fallback slotToUdata path!
        G_API.pool_shutdown(env.L);
        MockClass *cls = G_MOCK.addNativeClass("Rev12Ns", "FallbackObj");
        // Re-create a fresh Lua state without pool_init to exercise pure managed-pool fallback!
        env.destroy();

        OomAllocState alloc;
        lua_State *L = G_API.newstate(oomLuaAlloc, &alloc);
        REQUIRE(L != nullptr, "12c newstate failed");
        G_API.openlibs(L);
        G_API.open_xlua(L);
        G_API.createtable(L, 0, 4);
        int cRef = G_API.ref(L, LUA_REGISTRYINDEX);
        G_API.settop(L, 0);

        auto *obj = static_cast<MockObject *>(m_object_new(cls));
        uint32_t objH = G_MOCK.allocHandle(obj);
        auto *ud = static_cast<XZObject *>(G_API.newuserdata(L, sizeof(XZObject)));
        ud->magic = XZ_OBJECT_MAGIC;
        ud->index = 42;
        ud->receiver = obj;
        ud->layout = reinterpret_cast<void *>(0x1234);
        G_API.rawgeti(L, LUA_REGISTRYINDEX, cRef);
        G_API.pushvalue(L, -2);
        G_API.rawseti(L, -2, 42);
        G_API.settop(L, 0);

        // Retiring slot 42 via xzlua_retire_slot MUST clear ud->receiver & ud->layout to nullptr!
        G_API.retire_slot(L, cRef, 42);
        REQUIRE(ud->receiver == nullptr && ud->layout == nullptr,
                "P1-1 REGRESSION: xzlua_retire_slot failed to clear receiver/layout in fallback mode!");
        G_MOCK.freeHandle(objH);
        G_API.close(L);
    }

    // 12d (P3-2): NativeObjectStore::add reuses already-backed spare page under total native OOM!
    {
        G_MOCK.failRegisterRoot = false;
        G_MOCK.failAllocFixed = false;
        TestEnv env;
        env.create();
        std::vector<int> p0, p1;
        p0.reserve(4096);
        p1.reserve(4096);
        for (int i = 0; i < 4096; ++i) {
            G_MOCK.bridgeBox.items[0] = m_object_new(&G_MOCK.sentinelClass);
            int s = G_API.pool_add(env.L, 0, 0);
            REQUIRE(s >= 0, "12d page0 add failed");
            p0.push_back(s);
        }
        for (int i = 0; i < 4096; ++i) {
            G_MOCK.bridgeBox.items[0] = m_object_new(&G_MOCK.sentinelClass);
            int s = G_API.pool_add(env.L, 0, 0);
            REQUIRE(s >= 0, "12d page1 add failed");
            p1.push_back(s);
        }
        // Drain page 0 first -> spare = 0 (retains backed slots), then drain page 1 -> page 1 releases slots (available = 1)!
        for (int s : p0) REQUIRE(G_API.pool_remove(env.L, s, 0) == 1, "12d p0 remove failed");
        for (int s : p1) REQUIRE(G_API.pool_remove(env.L, s, 0) == 1, "12d p1 remove failed");
        // Now inject TOTAL native OOM: neither registerRoot nor allocFixed can allocate a new page!
        G_MOCK.failRegisterRoot = true;
        G_MOCK.failAllocFixed = true;
        G_MOCK.bridgeBox.items[0] = m_object_new(&G_MOCK.sentinelClass);
        int reused = G_API.pool_add(env.L, 0, 0);
        G_MOCK.bridgeBox.items[0] = nullptr;
        G_MOCK.failRegisterRoot = false;
        G_MOCK.failAllocFixed = false;
        REQUIRE(reused >= 0 && reused < 4096,
                "P3-2 REGRESSION: pool_add returned false OOM instead of reusing backed spare page 0!");
        env.destroy();
    }

    // 12e (#24): Native lazy method/event/UnderlyingSystemType lookup MUST reject embedded NUL keys!
    {
        TestEnv env;
        env.create();
        MockClass *cls = G_MOCK.addNativeClass("NulNs", "NulProbe");
        void *plan = nullptr;
        int tid = G_API.find_native_type(env.L, &cls->selfType, 1, &plan);
        REQUIRE(tid > 0 && plan != nullptr, "12e find_native_type failed");
        const char *nulTest =
            "local C = CS.NulNs.NulProbe\n"
            "local o = C()\n"
            "-- Normal method & field work\n"
            "o:AddHp(5)\n"
            "assert(o.Hp == 105, 'normal AddHp failed')\n"
            "-- Embedded NUL suffix MUST NOT match AddHp or UnderlyingSystemType or pollute cache!\n"
            "local badKey = 'AddHp' .. string.char(0) .. 'x'\n"
            "local ok1, v1 = pcall(function() return o[badKey] end)\n"
            "assert(not ok1 or v1 == nil, '#24 REGRESSION: embedded NUL method key matched AddHp!')\n"
            "-- Repeat query to confirm nothing bogus was cached\n"
            "local ok2, v2 = pcall(function() return o[badKey] end)\n"
            "assert(not ok2 or v2 == nil, '#24 REGRESSION: repeated embedded NUL method key matched!')\n"
            "-- UnderlyingSystemType with embedded NUL must NOT hit UnderlyingSystemType fast path or cache into cls\n"
            "local badUnder = 'UnderlyingSystemType' .. string.char(0) .. 'x'\n"
            "assert(rawget(C, badUnder) == nil, 'unexpected pre-existing badUnder')\n"
            "local _ = C[badUnder]\n"
            "assert(rawget(C, badUnder) == nil, '#24 REGRESSION: embedded NUL cached into cls table!')\n";
        G_LAST_MAT_OP = -1;
        REQUIRE(runLua(env.L, nulTest) == 0, "#24 REGRESSION: embedded NUL native lookup check failed!");
        REQUIRE(G_LAST_MAT_OP != 0, "#24 REGRESSION: embedded NUL triggered MatOp::UnderlyingType!");
        env.destroy();
    }

    // 12f (#25): OP_SHR & constant-folded LUA_OPSHR with LUA_MININTEGER must be UB-free under UBSan!
    {
        TestEnv env;
        env.create();
        const char *shrTest =
            "local n = math.mininteger\n"
            "assert((1 >> n) == 0, 'runtime 1 >> mininteger != 0')\n"
            "assert((-1 >> n) == 0, 'runtime -1 >> mininteger != 0')\n"
            "assert((1 >> 0x8000000000000000) == 0, 'const-fold 1 >> mininteger != 0')\n"
            "assert((-1 >> 0x8000000000000000) == 0, 'const-fold -1 >> mininteger != 0')\n"
            "assert((16 >> 2) == 4, 'normal right shift broken')\n"
            "assert((1 >> -4) == 16, 'negative right shift broken')\n";
        REQUIRE(runLua(env.L, shrTest) == 0, "#25 REGRESSION: OP_SHR mininteger check failed!");
        env.destroy();
    }

    REQUIRE(G_MOCK.activeRoots.empty(), "Suite 12 leaked mono_gc_register_root!");
    REQUIRE(G_MOCK.activeFixed.empty(), "Suite 12 leaked il2cpp_gc_alloc_fixed!");
}

static lua_State *G_SELF_PUB_L = nullptr;
static int G_SELF_PUB_TID = 0;
static int G_SELF_PUB_CACHE = 0;
static int G_SELF_PUB_SLOT = -1;
static void *G_SELF_PUB_OBJ = nullptr;

static void mockSelfPubCtorFn(void *self, const void *) {
    if (auto *o = static_cast<MockObject *>(self)) o->hp = 321;
    // Simulate C# ctor calling env.Global.Set("seen", this) BEFORE returning to xzlua_native_ctor!
    G_SELF_PUB_OBJ = self;
    G_MOCK.bridgeBox.items[0] = self;
    int slot = G_API.pool_add(G_SELF_PUB_L, 1, 0);
    G_MOCK.bridgeBox.items[0] = nullptr;
    G_SELF_PUB_SLOT = slot;
    G_API.xlua_pushcsobj(G_SELF_PUB_L, slot, G_SELF_PUB_TID, 1, G_SELF_PUB_CACHE);
    G_API.setglobal(G_SELF_PUB_L, "seen");
}

static void suite13_review_0223_regressions(int expectInline) {
    std::printf("[Suite 13] 0.2.23 native regressions (Hyp1 ctor self-pub, Hyp2 static IC vs rawset, T18 uint64.parse, T06 pool_replace, codec invalidation)...\n");

    // 13a (IL2CPP Hyp 1): Ctor publishing `this` into Lua before returning must preserve identity & reverse map!
    {
        TestEnv env;
        env.create();
        MockClass *cls = G_MOCK.addNativeClass("SelfPubNs", "SelfPub");
        cls->methods[0].methodPointer = reinterpret_cast<void *>(&mockSelfPubCtorFn);
        void *plan = nullptr;
        int tid = G_API.find_native_type(env.L, &cls->selfType, 1, &plan);
        REQUIRE(tid > 0 && plan != nullptr, "13a find_native_type failed");
        G_SELF_PUB_L = env.L;
        G_SELF_PUB_TID = tid;
        G_SELF_PUB_CACHE = env.cacheRef;
        G_SELF_PUB_SLOT = -1;
        G_SELF_PUB_OBJ = nullptr;
        const char *script =
            "local x = CS.SelfPubNs.SelfPub()\n"
            "assert(seen ~= nil, '13a seen global was nil')\n"
            "assert(rawequal(x, seen), 'Hyp1 REGRESSION: rawequal(x, seen) was false!')\n"
            "local map = {}\n"
            "map[seen] = 777\n"
            "assert(map[x] == 777, 'Hyp1 REGRESSION: map[x] != 777!')\n"
            "assert(x.Hp == 321, '13a Hp field mismatch')\n";
        REQUIRE(runLua(env.L, script) == 0, "13a Hyp1 ctor self-publication script failed!");
        REQUIRE(G_SELF_PUB_OBJ != nullptr && G_SELF_PUB_SLOT >= 0, "13a ctor did not publish");
        G_MOCK.bridgeBox.items[0] = G_SELF_PUB_OBJ;
        int foundSlot = G_API.pool_find(env.L);
        G_MOCK.bridgeBox.items[0] = nullptr;
        REQUIRE(foundSlot == G_SELF_PUB_SLOT, "Hyp1 REGRESSION: reverse map was overwritten by duplicate slot!");
        G_SELF_PUB_L = nullptr;
        env.destroy();
    }

    // 13b (IL2CPP Hyp 2): Upvalue-swapping __index metamethod must NOT populate static field IC shadowing rawset!
    {
        TestEnv env;
        env.create();
        MockClass *cls = G_MOCK.addNativeClass("StaticIcNs", "BoxA");
        MockField fStatic;
        fStatic.name = "StaticInt"; fStatic.parent = cls; fStatic.offset = 0;
        fStatic.flags = 0x16; // Public | Static
        fStatic.type.typeEnum = 0x08; // I4
        cls->fields.push_back(fStatic);
        cls->staticData[0] = 42;

        // Create mt + cls table A with watched cls metatable, register layout + static int field
        G_API.createtable(env.L, 0, 4); // mt at -1
        int mtIdx = G_API.gettop(env.L);
        G_API.createtable(env.L, 0, 4); // cls A at -1
        int clsIdx = G_API.gettop(env.L);
        // Attach a class metatable with an __index returning 42 (simulating xLua static getter)
        G_API.createtable(env.L, 0, 2); // clsMt
        G_API.pushcclosure(env.L, [](lua_State *s) -> int {
            G_API.pushinteger(s, 42);
            return 1;
        }, 0);
        G_API.setfield(env.L, -2, "__index");
        G_API.setmetatable(env.L, clsIdx);

        uint32_t th = G_MOCK.allocHandle(&cls->runtimeTypeObj);
        void *plan = G_API.layout(env.L, th, mtIdx, clsIdx);
        G_MOCK.freeHandle(th);
        REQUIRE(plan != nullptr, "13b xzlua_layout returned null");
        // Element::Int32 = 1, shared = 1, writable = 1
        G_API.field(plan, "StaticInt", "StaticInt", 1, 1, 1);
        G_API.publish_class(env.L, plan, 0);

        G_API.pushvalue(env.L, clsIdx);
        G_API.setglobal(env.L, "A");
        G_API.settop(env.L, 0);

        uint64_t icBefore = G_API.layout_count(env.L, 0);
        const char *probeClean =
            "function readClean13b() return A.StaticInt end\n"
            "for round = 1, 80 do\n"
            "  assert(readClean13b() == 42, '13b clean static read != 42')\n"
            "end\n";
        REQUIRE(runLua(env.L, probeClean) == 0, "13b clean static IC probe failed!");
        uint64_t icAfter = G_API.layout_count(env.L, 0);
        if (expectInline) {
            REQUIRE(icAfter > icBefore, "Static Lead 3 REGRESSION: 13b clean static read did not populate static field IC!");
        }
        // Lead #3 (0.2.26): SAME warmed function must observe rawset override 99 and deletion back to 42!
        const char *sameFnMutate =
            "rawset(A, 'StaticInt', 99)\n"
            "for round = 1, 5 do\n"
            "  assert(readClean13b() == 99, 'Lead #3 REGRESSION: same-fn IC shadowed rawset(A, StaticInt, 99), got ' .. tostring(readClean13b()))\n"
            "end\n"
            "rawset(A, 'StaticInt', nil)\n"
            "for round = 1, 5 do\n"
            "  assert(readClean13b() == 42, 'Lead #3 REGRESSION: same-fn read after clearing rawset != 42, got ' .. tostring(readClean13b()))\n"
            "end\n";
        REQUIRE(runLua(env.L, sameFnMutate) == 0, "13b Lead #3 same-function IC invalidation (42->99->42) failed!");

        const char *script =
            "rawset(A, 'StaticInt', 99)\n"
            "for round = 1, 20 do\n"
            "  local t\n"
            "  t = setmetatable({}, {\n"
            "    __index = function()\n"
            "      t = A\n"
            "      return 1\n"
            "    end\n"
            "  })\n"
            "  local function read() return t.StaticInt end\n"
            "  assert(read() == 1, '13b first read != 1')\n"
            "  assert(read() == 99, 'Hyp2 REGRESSION: static field IC shadowed rawset(A, StaticInt, 99)!')\n"
            "  assert(read() == 99, 'Hyp2 REGRESSION: repeated read != 99!')\n"
            "end\n";
        REQUIRE(runLua(env.L, script) == 0, "13b Hyp2 static field IC vs rawset script failed!");
        env.destroy();
    }

    // 13c (T18): Strict uint64.parse validation across valid bases and invalid/overflow inputs
    {
        TestEnv env;
        env.create();
        G_API.open_i64lib(env.L);
        G_API.settop(env.L, 0);
        const char *script =
            "assert(uint64.compare(uint64.parse('0'), uint64.parse('0x0')) == 0)\n"
            "assert(uint64.compare(uint64.parse('18446744073709551615'), uint64.parse('0xffffffffffffffff')) == 0)\n"
            "assert(uint64.compare(uint64.parse('077'), uint64.parse('63')) == 0)\n"
            "assert(uint64.compare(uint64.parse('  42  '), uint64.parse('+42')) == 0)\n"
            "local bad = {'18446744073709551616', '32xyz', 'oops', '-1', '', '   ', '0x', '+ 1', '1' .. string.char(0) .. '2'}\n"
            "for i = 1, #bad do\n"
            "  local ok = pcall(uint64.parse, bad[i])\n"
            "  assert(not ok, 'T18 REGRESSION: uint64.parse accepted invalid input #' .. i)\n"
            "end\n";
        REQUIRE(runLua(env.L, script) == 0, "13c T18 uint64.parse validation failed!");
        env.destroy();
    }

    // 13d (T06): pool_replace(L, slot, 1) must clear old reverse mapping!
    {
        TestEnv env;
        env.create();
        void *a = m_object_new(&G_MOCK.sentinelClass);
        void *b = m_object_new(&G_MOCK.sentinelClass);
        G_MOCK.bridgeBox.items[0] = a;
        int slotA = G_API.pool_add(env.L, 1, 0);
        REQUIRE(slotA >= 0, "13d add a failed");
        REQUIRE(G_API.pool_find(env.L) == slotA, "13d find a failed");
        G_MOCK.bridgeBox.items[0] = b;
        REQUIRE(G_API.pool_replace(env.L, slotA, 1) == 1, "13d replace failed");
        REQUIRE(G_MOCK.bridgeBox.items[0] == a, "13d replace did not return old a");
        REQUIRE(G_API.pool_find(env.L) == -1, "T06 REGRESSION: pool_replace left stale reverse entry for a!");
        REQUIRE(G_API.pool_get(env.L, slotA) == 1 && G_MOCK.bridgeBox.items[0] == b, "13d slot does not hold b");
        // Lead #1 (0.2.26): pool_replace(slotA, b, 1) must record reverse mapping b -> slotA
        G_MOCK.bridgeBox.items[0] = b;
        REQUIRE(G_API.pool_find(env.L) == slotA, "Lead #1 REGRESSION: pool_replace did not register new reverse entry for b!");
        G_MOCK.bridgeBox.items[0] = nullptr;
        env.destroy();
    }

    // 13e (T01/T07): xzlua_invalidate_codecs cleanly disables native field/action fast paths
    {
        TestEnv env;
        env.create();
        MockClass *cls = G_MOCK.addNativeClass("InvNs", "InvProbe");
        void *plan = nullptr;
        int tid = G_API.find_native_type(env.L, &cls->selfType, 1, &plan);
        REQUIRE(tid > 0 && plan != nullptr, "13e find_native_type failed");
        REQUIRE(runLua(env.L, "o = CS.InvNs.InvProbe(); o:AddHp(5); assert(o.Hp == 105)") == 0, "13e warmup failed");
        G_API.invalidate_codecs(env.L);
        G_LAST_MAT_OP = -1;
        // After invalidating codecs, calling AddHp must fall back to materialize instead of native fast path!
        REQUIRE(runLua(env.L, "o:AddHp(1)") == 0, "13e post-invalidate call failed");
        REQUIRE(G_LAST_MAT_OP >= 0, "T01/T07 REGRESSION: xzlua_invalidate_codecs did not divert native fast path!");
        env.destroy();
    }

    REQUIRE(G_MOCK.activeRoots.empty(), "Suite 13 leaked mono_gc_register_root!");
    REQUIRE(G_MOCK.activeFixed.empty(), "Suite 13 leaked il2cpp_gc_alloc_fixed!");
}

// ---------------------------------------------------------------------------
// SUITE 14: 0.2.24 Review Regressions (Same-ref pool_replace, clsMeta swap IC guard,
//           U02 lua_touint64 2^63 float, U20 inline zvec fallback writeback after rawset)
// ---------------------------------------------------------------------------
static int g_suite14_vtag = 0;

static int mockVec3NewIndex(lua_State *L) {
    // (1: vec, 2: key, 3: val)
    const char *k = G_API.tolstring(L, 2, nullptr);
    double nv = G_API.tonumberx(L, 3, nullptr);
    float x = 0, y = 0, z = 0;
    if (!G_API.read_vector(L, 1, 3, &x, &y, &z)) return 0;
    if (k && k[0] == 'x' && k[1] == '\0') x = (float)nv;
    else if (k && k[0] == 'y' && k[1] == '\0') y = (float)nv;
    else if (k && k[0] == 'z' && k[1] == '\0') z = (float)nv;
    G_API.write_vector(L, 1, g_suite14_vtag, x, y, z);
    return 0;
}

static void suite14_review_0224_regressions(int expectInline) {
    std::printf("[Suite 14] 0.2.24 native regressions (same-ref pool_replace, clsMeta swap, U02 uint64 float, U20 inline zvec fallback)...\n");

    // 14a (Static Lead 1): pool_replace(L, slot, 1) with the SAME object must preserve reverse mapping
    {
        TestEnv env;
        env.create();
        void *a = m_object_new(&G_MOCK.sentinelClass);
        G_MOCK.bridgeBox.items[0] = a;
        int slotA = G_API.pool_add(env.L, 1, 0);
        REQUIRE(slotA >= 0, "14a add a failed");
        G_MOCK.bridgeBox.items[0] = a;
        REQUIRE(G_API.pool_replace(env.L, slotA, 1) == 1, "14a same-ref replace failed");
        G_MOCK.bridgeBox.items[0] = a;
        REQUIRE(G_API.pool_find(env.L) == slotA, "Static Lead 1 REGRESSION: same-ref pool_replace wiped reverse map!");
        G_MOCK.bridgeBox.items[0] = nullptr;
        env.destroy();
    }

    // 14b (Static Lead 2): swapping a class table's metatable to another watched class metatable
    // must NOT populate a static field IC for the old class!
    {
        TestEnv env;
        env.create();
        MockClass *clsA = G_MOCK.addNativeClass("SwapNs", "SwapA");
        MockClass *clsB = G_MOCK.addNativeClass("SwapNs", "SwapB");
        auto attachStatic = [](MockClass *cls, int val) {
            MockField fStatic;
            fStatic.name = "StaticInt"; fStatic.parent = cls; fStatic.offset = 0;
            fStatic.flags = 0x16;
            fStatic.type.typeEnum = 0x08;
            cls->fields.push_back(fStatic);
            cls->staticData[0] = val;
        };
        attachStatic(clsA, 111);
        attachStatic(clsB, 222);

        auto makeManagedCls = [&](MockClass *cls, const char *globalName, int retVal) {
            G_API.createtable(env.L, 0, 2);
            int mtIdx = G_API.gettop(env.L);
            G_API.createtable(env.L, 0, 2);
            int clsIdx = G_API.gettop(env.L);
            G_API.createtable(env.L, 0, 2);
            G_API.pushinteger(env.L, retVal);
            G_API.pushcclosure(env.L, [](lua_State *s) -> int {
                G_API.pushvalue(s, -1001001); // upvalue 1
                return 1;
            }, 1);
            G_API.setfield(env.L, -2, "__index");
            G_API.setmetatable(env.L, clsIdx);

            uint32_t th = G_MOCK.allocHandle(&cls->runtimeTypeObj);
            void *plan = G_API.layout(env.L, th, mtIdx, clsIdx);
            G_MOCK.freeHandle(th);
            REQUIRE(plan != nullptr, "14b xzlua_layout failed");
            G_API.field(plan, "StaticInt", "StaticInt", 1, 1, 1);
            G_API.publish_class(env.L, plan, 0);
            G_API.pushvalue(env.L, clsIdx);
            G_API.setglobal(env.L, globalName);
            G_API.settop(env.L, 0);
        };
        makeManagedCls(clsA, "SwapA", 111);
        makeManagedCls(clsB, "SwapB", 222);

        // Lead #3 (0.2.26): warm readA() BEFORE swapping metatable (111), then verify SAME readA() returns 222!
        uint64_t icBefore14b = G_API.layout_count(env.L, 0);
        const char *warm14b =
            "function readA14b() return SwapA.StaticInt end\n"
            "for i = 1, 80 do\n"
            "  assert(readA14b() == 111, '14b pre-swap readA != 111')\n"
            "end\n";
        REQUIRE(runLua(env.L, warm14b) == 0, "14b pre-swap warmup failed!");
        uint64_t icAfter14b = G_API.layout_count(env.L, 0);
        if (expectInline) {
            REQUIRE(icAfter14b > icBefore14b, "14b pre-swap readA did not populate static field IC!");
        }
        const char *script =
            "setmetatable(SwapA, getmetatable(SwapB))\n"
            "for i = 1, 20 do\n"
            "  assert(readA14b() == 222, 'Lead #3 REGRESSION: same-fn readA hit old static field IC after setmetatable, got ' .. tostring(readA14b()))\n"
            "end\n";
        REQUIRE(runLua(env.L, script) == 0, "14b clsMeta swap same-function static IC invalidation failed!");
        env.destroy();
    }

    // 14c (U02): lua_touint64 handles float 2.0^63 without overflowing to 0
    {
        TestEnv env;
        env.create();
        G_API.open_i64lib(env.L);
        G_API.settop(env.L, 0);
        const char *script =
            "assert(uint64.tostring(2.0^62) == '4611686018427387904', 'U02 2^62 failed')\n"
            "assert(uint64.tostring(2.0^63) == '9223372036854775808', 'U02 REGRESSION: 2^63 became ' .. tostring(uint64.tostring(2.0^63)))\n"
            "assert(uint64.compare(2.0^63, uint64.parse('9223372036854775808')) == 0, 'U02 compare failed')\n"
            "assert(uint64.tostring(uint64.parse('18446744073709551615')) == '18446744073709551615', 'U02 max uint64 failed')\n";
        REQUIRE(runLua(env.L, script) == 0, "14c U02 lua_touint64 float 2^63 failed!");
        env.destroy();
    }

    // 14d (U20): inline vector direct field assignment survives metatable mutation (fastmt revoke)
    if (expectInline) {
        TestEnv env;
        env.create();
        G_API.createtable(env.L, 0, 2);
        G_API.createtable(env.L, 0, 2);
        G_API.pushnil(env.L);
        G_API.pushcclosure(env.L, dummyCtor, 1);
        G_API.setfield(env.L, -2, "__call");
        G_API.setmetatable(env.L, -2);
        G_API.vector_class(env.L, -1, 3);
        G_API.setglobal(env.L, "U20Vec3Cls");

        G_API.createtable(env.L, 0, 4);
        G_API.pushnil(env.L);
        G_API.pushcclosure(env.L, mockVec3Index, 1);
        G_API.setfield(env.L, -2, "__index");
        G_API.pushcclosure(env.L, mockVec3NewIndex, 0);
        G_API.setfield(env.L, -2, "__newindex");
        int mtRef = G_API.ref(env.L, LUA_REGISTRYINDEX);
        int vtag = G_API.vector_tag(env.L, mtRef, 3);
        REQUIRE(vtag > 0, "14d vector_tag failed");
        g_suite14_vtag = vtag;
        REQUIRE(G_API.write_vector(env.L, 0, vtag, 1.0f, 2.0f, 3.0f) != 0, "14d write_vector failed");
        G_API.setglobal(env.L, "u20vec");

        const char *script =
            "local v = u20vec\n"
            "v.x = 4\n"
            "assert(v.x == 4)\n"
            "rawset(debug.getmetatable(v), 'extra', true)\n"
            "v.x = 5\n"
            "assert(v.x == 5, 'U20 REGRESSION: local inline zvec write failed after rawset, got ' .. tostring(v.x))\n"
            "local function setY(n) v.y = n end\n"
            "setY(9)\n"
            "assert(v.y == 9, 'U20 REGRESSION: upvalue inline zvec write failed after rawset, got ' .. tostring(v.y))\n"
            "u20vec = v\n";
        REQUIRE(runLua(env.L, script) == 0, "14d U20 inline zvec fallback writeback failed!");
        env.destroy();
    }

    REQUIRE(G_MOCK.activeRoots.empty(), "Suite 14 leaked mono_gc_register_root!");
    REQUIRE(G_MOCK.activeFixed.empty(), "Suite 14 leaked il2cpp_gc_alloc_fixed!");
}

// ---------------------------------------------------------------------------
// SUITE 15: 0.2.25 Native Regressions (V07 custom __newindex redirecting to
//           another vector must not clobber receiver a, while U20 rawset still works)
// ---------------------------------------------------------------------------
static void suite15_review_0225_regressions(int expectInline) {
    std::printf("[Suite 15] 0.2.25 native regressions (V07 inline zvec receiver isolation)...\n");

    if (expectInline) {
        TestEnv env;
        env.create();
        G_API.createtable(env.L, 0, 2);
        G_API.createtable(env.L, 0, 2);
        G_API.pushnil(env.L);
        G_API.pushcclosure(env.L, dummyCtor, 1);
        G_API.setfield(env.L, -2, "__call");
        G_API.setmetatable(env.L, -2);
        G_API.vector_class(env.L, -1, 3);
        G_API.setglobal(env.L, "V07Vec3Cls");

        G_API.createtable(env.L, 0, 4);
        G_API.pushnil(env.L);
        G_API.pushcclosure(env.L, mockVec3Index, 1);
        G_API.setfield(env.L, -2, "__index");
        G_API.pushcclosure(env.L, mockVec3NewIndex, 0);
        G_API.setfield(env.L, -2, "__newindex");
        int mtRef = G_API.ref(env.L, LUA_REGISTRYINDEX);
        int vtag = G_API.vector_tag(env.L, mtRef, 3);
        REQUIRE(vtag > 0, "15a vector_tag failed");
        g_suite14_vtag = vtag;

        REQUIRE(G_API.write_vector(env.L, 0, vtag, 1.0f, 2.0f, 3.0f) != 0, "15a write_vector a failed");
        G_API.setglobal(env.L, "v07a");
        REQUIRE(G_API.write_vector(env.L, 0, vtag, 4.0f, 5.0f, 6.0f) != 0, "15a write_vector b failed");
        G_API.setglobal(env.L, "v07b");

        const char *script =
            "local a = v07a\n"
            "local b = v07b\n"
            "local mt = debug.getmetatable(a)\n"
            "local orig_setter = rawget(mt, '__newindex')\n"
            "rawset(mt, '__newindex', function(_, k, v) orig_setter(b, k, v) end)\n"
            "a.x = 7\n"
            "rawset(mt, '__newindex', orig_setter)\n"
            "assert(a.x == 1 and a.y == 2 and a.z == 3, 'V07 REGRESSION: a was clobbered to (' .. a.x .. ',' .. a.y .. ',' .. a.z .. ')!')\n"
            "-- After restoring orig_setter, normal writeback (U20) must still work even though fastmt was revoked\n"
            "a.x = 9\n"
            "assert(a.x == 9 and a.y == 2 and a.z == 3, 'U20 REGRESSION after V07 restore: a.x=' .. tostring(a.x))\n";
        REQUIRE(runLua(env.L, script) == 0, "15a V07 custom __newindex vector isolation failed!");
        env.destroy();
    }

    // 15b (0.2.26 Lead #1): pool_replace reverse-map semantics (new ref inserted, existing ref preserved, value type skipped)
    {
        TestEnv env;
        env.create();
        void *a = m_object_new(&G_MOCK.sentinelClass);
        void *b = m_object_new(&G_MOCK.sentinelClass);
        void *c = m_object_new(&G_MOCK.sentinelClass);
        MockClass valCls;
        valCls.ns = "Mock"; valCls.name = "BoxedVal"; valCls.isValueType = true;
        void *v = m_object_new(&valCls);

        G_MOCK.bridgeBox.items[0] = a;
        int slotA = G_API.pool_add(env.L, 1, 0);
        G_MOCK.bridgeBox.items[0] = c;
        int slotC = G_API.pool_add(env.L, 1, 0);
        REQUIRE(slotA >= 0 && slotC >= 0 && slotA != slotC, "15b add failed");

        // Replace slotA: a -> b (uncached ref) => reverse[a] removed, reverse[b] == slotA
        G_MOCK.bridgeBox.items[0] = b;
        REQUIRE(G_API.pool_replace(env.L, slotA, 1) == 1, "15b replace a->b failed");
        G_MOCK.bridgeBox.items[0] = a;
        REQUIRE(G_API.pool_find(env.L) == -1, "15b old a still in reverse");
        G_MOCK.bridgeBox.items[0] = b;
        REQUIRE(G_API.pool_find(env.L) == slotA, "15b new b missing from reverse");

        // Replace slotA: b -> c (already cached at slotC) => reverse[b] removed, reverse[c] stays slotC
        G_MOCK.bridgeBox.items[0] = c;
        REQUIRE(G_API.pool_replace(env.L, slotA, 1) == 1, "15b replace b->c failed");
        G_MOCK.bridgeBox.items[0] = b;
        REQUIRE(G_API.pool_find(env.L) == -1, "15b old b still in reverse");
        G_MOCK.bridgeBox.items[0] = c;
        REQUIRE(G_API.pool_find(env.L) == slotC, "15b existing reverse[c] was overwritten!");

        // Replace slotA: c -> boxed value type v => reverse[v] must NOT be inserted
        G_MOCK.bridgeBox.items[0] = v;
        REQUIRE(G_API.pool_replace(env.L, slotA, 1) == 1, "15b replace c->v failed");
        G_MOCK.bridgeBox.items[0] = v;
        REQUIRE(G_API.pool_find(env.L) == -1, "15b boxed value type wrongly entered reverse map!");
        G_MOCK.bridgeBox.items[0] = c;
        REQUIRE(G_API.pool_find(env.L) == slotC, "15b reverse[c] wrongly removed when replacing slotA!");

        G_MOCK.bridgeBox.items[0] = nullptr;
        env.destroy();
    }

    // 15c (0.2.27 WorldX #4): Native xluaL_loadbuffer strips UTF-8 BOM zero-copy without mangling bytecode or short buffers
    {
        TestEnv env;
        env.create();
        const char bomScript[] = "\xEF\xBB\xBF" "return 42";
        REQUIRE(G_API.xluaL_loadbuffer(env.L, bomScript, (int)(sizeof(bomScript) - 1), "@bom_native.lua") == 0,
                "15c xluaL_loadbuffer failed to strip UTF-8 BOM!");
        REQUIRE(G_API.pcallk(env.L, 0, 1, 0, 0, nullptr) == 0, "15c BOM chunk pcall failed!");
        int isnum = 0;
        REQUIRE(G_API.tointegerx(env.L, -1, &isnum) == 42 && isnum != 0, "15c BOM chunk result != 42!");
        G_API.settop(env.L, 0);

        // Chunk name preserved in error message
        const char bomErr[] = "\xEF\xBB\xBF" "error('native_bom_err')";
        REQUIRE(G_API.xluaL_loadbuffer(env.L, bomErr, (int)(sizeof(bomErr) - 1), "@keep_name.lua") == 0,
                "15c BOM error chunk load failed!");
        REQUIRE(G_API.pcallk(env.L, 0, 0, 0, 0, nullptr) != 0, "15c BOM error chunk did not fail!");
        const char *errMsg = G_API.tolstring(env.L, -1, nullptr);
        REQUIRE(errMsg != nullptr && std::strstr(errMsg, "keep_name.lua") != nullptr,
                "15c BOM error lost chunk name!");
        G_API.settop(env.L, 0);

        // Empty and 2-byte buffers must not OOB-read under ASan
        REQUIRE(G_API.xluaL_loadbuffer(env.L, "", 0, "@empty") == 0, "15c empty buffer load failed!");
        G_API.settop(env.L, 0);
        const char twoBytes[] = "\xEF\xBB";
        REQUIRE(G_API.xluaL_loadbuffer(env.L, twoBytes, 2, "@short") != 0, "15c 2-byte invalid chunk unexpectedly succeeded!");
        G_API.settop(env.L, 0);

        // Binary bytecode chunk (\x1BLua...) must load untouched
        REQUIRE(runLua(env.L, "__bc15c = string.dump(function() return 777 end)") == 0, "15c string.dump failed!");
        G_API.getglobal(env.L, "__bc15c");
        size_t bcLen = 0;
        const char *bcPtr = G_API.tolstring(env.L, -1, &bcLen);
        REQUIRE(bcPtr != nullptr && bcLen > 4 && bcPtr[0] == 0x1B, "15c bytecode header invalid!");
        REQUIRE(G_API.xluaL_loadbuffer(env.L, bcPtr, (int)bcLen, "@bc15c") == 0, "15c binary bytecode load failed!");
        REQUIRE(G_API.pcallk(env.L, 0, 1, 0, 0, nullptr) == 0, "15c binary bytecode pcall failed!");
        REQUIRE(G_API.tointegerx(env.L, -1, &isnum) == 777 && isnum != 0, "15c binary bytecode result != 777!");
        G_API.settop(env.L, 0);
        env.destroy();
    }

    REQUIRE(G_MOCK.activeRoots.empty(), "Suite 15 leaked mono_gc_register_root!");
    REQUIRE(G_MOCK.activeFixed.empty(), "Suite 15 leaked il2cpp_gc_alloc_fixed!");
}

// ---------------------------------------------------------------------------
// SUITE 16: v0.2.28 Memory & VM Slimming Regressions (#9-#15)
// ---------------------------------------------------------------------------
static void suite16_memory_and_vm_0228(int expectInline) {
    std::printf("  [Suite 16] v0.2.28 Memory & VM (#13 Slab, #10 Table 64B, #11 Lazy IC/trim_ic, #9 Node 32B vec3 keys, #12 1B lineinfo, #14 long-const dedup, #15 freeze)...\n");

    // 16a (#13): luaL_newstate -> xzlua_newstate() alloc/realloc/GC/close lifecycle
    {
        lua_State *L = G_API.newstate_default();
        REQUIRE(L != nullptr, "16a luaL_newstate() returned null!");
        G_API.openlibs(L);
        G_API.open_xlua(L);
        G_API.settop(L, 0);
        size_t slabs0 = 0, bytes0 = 0, used0 = 0;
        int slabActive = G_API.alloc_stats(L, &slabs0, &bytes0, &used0);
        REQUIRE(runLua(L,
            "local t = {}\n"
            "for i = 1, 4000 do\n"
            "  t[i] = { a = i, b = i * 2, s = 'k_' .. i }\n"
            "end\n"
            "local big = {}\n"
            "for i = 1, 2000 do big[i] = i end\n"
            "assert(t[4000].a == 4000 and big[2000] == 2000)\n"
            "t = nil; big = nil\n"
            "collectgarbage('collect')\n"
            "collectgarbage('collect')\n") == 0, "16a Slab alloc/GC script failed!");
        size_t slabs1 = 0, bytes1 = 0, used1 = 0;
        int slabActive1 = G_API.alloc_stats(L, &slabs1, &bytes1, &used1);
        REQUIRE(slabActive1 == slabActive, "16a slabActive changed unexpectedly!");
        if (slabActive) {
            REQUIRE(slabs1 >= 1 && bytes1 >= 16384 && (bytes1 % 16384) == 0,
                    "16a Slab stats invariant violated!");
        }
        G_API.close(L);
    }

    // 16b (#10 & #11): Table 64B side-table mt cache + Lazy IC + xlua.trim_ic() active-frame/coroutine safety
    {
        TestEnv env;
        env.create();
        REQUIRE(runLua(env.L,
            "-- 1. Cold functions must not allocate zlua_ic\n"
            "local colds = {}\n"
            "for i = 1, 60 do\n"
            "  colds[i] = load('local x = ...; return (x or 0) + ' .. i)\n"
            "  assert(colds[i](10) == 10 + i)\n"
            "end\n"
            "local fp0, fb0 = xlua.trim_ic()\n"
            "assert(fp0 == 0 and fb0 == 0, '16b cold funcs allocated IC: ' .. tostring(fp0))\n"
            "-- 2. Hot function (>= 16 calls) & single-call loop (>= 4 iters) warm up IC\n"
            "local function hotFn(a) local t = { v = a }; return t.v + 1 end\n"
            "for i = 1, 24 do assert(hotFn(i) == i + 1) end\n"
            "local function loopFn(n)\n"
            "  local s = 0\n"
            "  for i = 1, n do s = s + i end\n"
            "  return s\n"
            "end\n"
            "assert(loopFn(120) == 7260)\n"
            "-- 3. trim_ic() from inside an active hot function AND while a hot coroutine is suspended\n"
            "local co = coroutine.create(function()\n"
            "  local acc = 0\n"
            "  for i = 1, 40 do\n"
            "    acc = acc + i\n"
            "    if i == 20 then coroutine.yield(acc) end\n"
            "  end\n"
            "  return acc\n"
            "end)\n"
            "local ok1, mid = coroutine.resume(co)\n"
            "assert(ok1 and mid == 210)\n"
            "local function activeCaller()\n"
            "  local s = 0\n"
            "  for i = 1, 20 do s = s + i end\n"
            "  local p, b = xlua.trim_ic()\n"
            "  for i = 1, 20 do s = s + i end\n"
            "  return s, p, b\n"
            "end\n"
            "local as, ap, ab = activeCaller()\n"
            "assert(as == 420)\n"
            "local ok2, fin = coroutine.resume(co)\n"
            "assert(ok2 and fin == 820)\n"
            "local fp1, fb1 = xlua.trim_ic()\n"
            "-- Re-calling trimmed hotFn & loopFn must still work cleanly\n"
            "assert(hotFn(99) == 100 and loopFn(120) == 7260)\n"
            "_G.__16b_freed = ap + fp1\n"
            "_G.__16b_bytes = ab + fb1\n") == 0, "16b Lazy IC / trim_ic test failed!");
        G_API.getglobal(env.L, "__16b_freed");
        int isnum = 0;
        lua_Integer freed = G_API.tointegerx(env.L, -1, &isnum);
        G_API.settop(env.L, 0);
        if (expectInline) {
            REQUIRE(isnum && freed >= 2, "16b expected xlua.trim_ic() to reclaim >= 2 hot protos on E1/E2!");
            // Z04: separate genuine call entries vs loop back-edges; OP_RETURN must NOT count;
            // repeat...until donextjump back-edges MUST count.
            REQUIRE(runLua(env.L,
                "xlua.trim_ic()\n"
                "-- 1) Leaf function 63 vs 64 calls (#36 threshold)\n"
                "local leaf = assert(load('local a = ...; return a.x'))\n"
                "local box = { x = 7 }\n"
                "for i = 1, 63 do assert(leaf(box) == 7) end\n"
                "local p63, b63 = xlua.trim_ic()\n"
                "assert(p63 == 0 and b63 == 0, 'Z04 leaf 63 calls warmed early: ' .. p63)\n"
                "assert(leaf(box) == 7)\n"
                "local p64, b64 = xlua.trim_ic()\n"
                "assert(p64 == 1 and b64 > 0, 'Z04 leaf 64th call did not warm IC: ' .. p64)\n"
                "-- 2) 1-shot parent calling g(n+1) sequentially 63 and 64 times\n"
                "local g63 = assert(load('local x = ...; return x'))\n"
                "local lines63 = { 'local g = ...; local n = 0' }\n"
                "for i = 1, 63 do lines63[#lines63 + 1] = 'n = g(n + 1)' end\n"
                "lines63[#lines63 + 1] = 'return n'\n"
                "local parent63 = assert(load(table.concat(lines63, '\\n')))\n"
                "assert(parent63(g63) == 63)\n"
                "local pp63, pb63 = xlua.trim_ic()\n"
                "assert(pp63 == 0 and pb63 == 0, 'Z04 parent/63xOP_RETURN warmed early: ' .. pp63)\n"
                "local g64 = assert(load('local x = ...; return x'))\n"
                "local lines64 = { 'local g = ...; local n = 0' }\n"
                "for i = 1, 64 do lines64[#lines64 + 1] = 'n = g(n + 1)' end\n"
                "lines64[#lines64 + 1] = 'return n'\n"
                "local parent64 = assert(load(table.concat(lines64, '\\n')))\n"
                "assert(parent64(g64) == 64)\n"
                "local pp64, pb64 = xlua.trim_ic()\n"
                "assert(pp64 == 1 and pb64 > 0, 'Z04 expected only g64 (1 proto) warmed, got: ' .. pp64)\n"
                "-- 3) Numeric for loop: 3 back-edges -> cold; 4 back-edges -> warm\n"
                "local for3 = assert(load('local s = 0; for i = 1, 3 do s = s + i end; return s'))\n"
                "assert(for3() == 6)\n"
                "local pf3, bf3 = xlua.trim_ic()\n"
                "assert(pf3 == 0 and bf3 == 0, 'Z04 numeric for(1..3) warmed early: ' .. pf3)\n"
                "local for4 = assert(load('local s = 0; for i = 1, 4 do s = s + i end; return s'))\n"
                "assert(for4() == 10)\n"
                "local pf4, bf4 = xlua.trim_ic()\n"
                "assert(pf4 == 1 and bf4 > 0, 'Z04 numeric for(1..4) did not warm: ' .. pf4)\n"
                "-- 4) repeat...until & while: 3 back-edges -> cold; 4 / 100 back-edges -> warm\n"
                "local rep3 = assert(load('local i = 0; repeat i = i + 1 until i >= 4; return i'))\n"
                "assert(rep3() == 4)\n"
                "local pr3, br3 = xlua.trim_ic()\n"
                "assert(pr3 == 0 and br3 == 0, 'Z04 repeat(3 back-edges) warmed early: ' .. pr3)\n"
                "local rep4 = assert(load('local i = 0; repeat i = i + 1 until i >= 5; return i'))\n"
                "assert(rep4() == 5)\n"
                "local pr4, br4 = xlua.trim_ic()\n"
                "assert(pr4 == 1 and br4 > 0, 'Z04 repeat(4 back-edges) did not warm: ' .. pr4)\n"
                "local rep100 = assert(load('local i = 0; repeat i = i + 1 until i >= 100; return i'))\n"
                "assert(rep100() == 100)\n"
                "local pr100, br100 = xlua.trim_ic()\n"
                "assert(pr100 == 1 and br100 > 0, 'Z04 repeat(100) did not warm: ' .. pr100)\n"
                "local wh100 = assert(load('local i = 0; while i < 100 do i = i + 1 end; return i'))\n"
                "assert(wh100() == 100)\n"
                "local pw100, bw100 = xlua.trim_ic()\n"
                "assert(pw100 == 1 and bw100 > 0, 'Z04 while(100) did not warm: ' .. pw100)\n") == 0,
                "16b Z04 lazy IC call/back-edge boundary suite failed!");
        } else {
            REQUIRE(isnum && freed == 0, "16b expected xlua.trim_ic() to return 0 on D+!");
        }
        env.destroy();
    }

    // 16c (#9): Node 32B transparent ZVec3Key boxing/unboxing + inline Node.i_val + weak-key table
    if (expectInline) {
        TestEnv env;
        env.create();
        auto makeVecTag = [&](int dims, const char *clsName) -> int {
            G_API.createtable(env.L, 0, 2);
            G_API.createtable(env.L, 0, 2);
            G_API.pushnil(env.L);
            G_API.pushcclosure(env.L, dummyCtor, 1);
            G_API.setfield(env.L, -2, "__call");
            G_API.setmetatable(env.L, -2);
            G_API.vector_class(env.L, -1, dims);
            G_API.setglobal(env.L, clsName);
            G_API.createtable(env.L, 0, 4);
            G_API.pushnil(env.L);
            G_API.pushcclosure(env.L, mockVec3Index, 1);
            G_API.setfield(env.L, -2, "__index");
            int mtRef = G_API.ref(env.L, LUA_REGISTRYINDEX);
            return G_API.vector_tag(env.L, mtRef, dims);
        };
        int vtag3 = makeVecTag(3, "Vec3Cls16c");
        REQUIRE(vtag3 > 0, "16c vector_tag(3) failed");
        int vtag2 = makeVecTag(2, "Vec2Cls16c");
        REQUIRE(vtag2 > 0, "16c vector_tag(2) failed");

        G_API.createtable(env.L, 0, 8);
        for (int i = 1; i <= 40; ++i) {
            REQUIRE(G_API.write_vector(env.L, 0, vtag3, (float)i, (float)(i * 2), (float)(i * 3)) != 0, "16c write v3");
            G_API.rawseti(env.L, -2, i);
        }
        G_API.setglobal(env.L, "vecs3");
        REQUIRE(G_API.write_vector(env.L, 0, vtag3, 1.0f, 2.0f, 3.0f) != 0, "16c write dup");
        G_API.setglobal(env.L, "v1_dup");
        REQUIRE(G_API.write_vector(env.L, 0, vtag2, 7.0f, 8.0f, 0.0f) != 0, "16c write v2a");
        G_API.setglobal(env.L, "v2a");
        REQUIRE(G_API.write_vector(env.L, 0, vtag2, 7.0f, 8.0f, 0.0f) != 0, "16c write v2b");
        G_API.setglobal(env.L, "v2b");
        REQUIRE(G_API.write_vector(env.L, 0, vtag3, 2.0f, 0.0f, 0.0f) != 0, "16c write aa03_a");
        G_API.setglobal(env.L, "v3_aa03_a");
        REQUIRE(G_API.write_vector(env.L, 0, vtag3, -2.0f, 0.0f, 3314980.5f) != 0, "16c write aa03_b");
        G_API.setglobal(env.L, "v3_aa03_b");

        REQUIRE(runLua(env.L,
            "local map = {}\n"
            "for i = 1, 40 do map[vecs3[i]] = i * 10 end\n"
            "assert(map[v1_dup] == 10, '16c vec3 key lookup by equal value failed!')\n"
            "map[v1_dup] = 999\n"
            "assert(map[vecs3[1]] == 999, '16c vec3 key overwrite failed!')\n"
            "map[v2a] = 777\n"
            "assert(map[v2b] == 777, '16c vec2 key lookup failed!')\n"
            "-- pairs() must unbox ZVec3Key back to real inline vec3 with readable .x/.y/.z\n"
            "local count, sumZ = 0, 0\n"
            "for k, v in pairs(map) do\n"
            "  count = count + 1\n"
            "  if v ~= 777 then\n"
            "    assert(k.x * 3 == k.z and k.x * 2 == k.y, '16c unboxed vec3 key corrupted!')\n"
            "    sumZ = sumZ + k.z\n"
            "  else\n"
            "    assert(k.x == 7 and k.y == 8, '16c vec2 key corrupted!')\n"
            "  end\n"
            "end\n"
            "assert(count == 41 and sumZ == 3 * (40 * 41 / 2))\n"
            "-- Weak-key table must treat inline vec3 keys as value types (not swept!)\n"
            "local wk = setmetatable({}, { __mode = 'k' })\n"
            "wk[v1_dup] = 'keep_me'\n"
            "collectgarbage('collect'); collectgarbage('collect')\n"
            "assert(wk[vecs3[1]] == 'keep_me', '16c weak-key table wrongly collected vec3 key!')\n"
            "-- Value slots keep vec3 inline\n"
            "local holder = { pos = vecs3[5] }\n"
            "assert(holder.pos.x == 5 and holder.pos.y == 10 and holder.pos.z == 15)\n"
            "-- Z03: deleting current inline Vector3 key + GC mid-pairs() must continue cleanly!\n"
            "local z03 = {}\n"
            "for i = 1, 4 do z03[vecs3[i]] = i end\n"
            "local visited, seen = 0, {}\n"
            "for k, v in pairs(z03) do\n"
            "  assert(not seen[v], 'Z03 visited key twice: ' .. tostring(v))\n"
            "  seen[v] = true\n"
            "  z03[k] = nil\n"
            "  collectgarbage('collect')\n"
            "  visited = visited + 1\n"
            "end\n"
            "assert(visited == 4 and next(z03) == nil, 'Z03 expected 4 visited and empty table, got ' .. visited)\n"
            "-- Z03 weak-value table cleared by GC mid-pairs() must also continue cleanly\n"
            "local wv = setmetatable({}, { __mode = 'v' })\n"
            "local pinned = {}\n"
            "for i = 1, 4 do pinned[i] = { id = i }; wv[vecs3[i]] = pinned[i] end\n"
            "local wvCount = 0\n"
            "for k, v in pairs(wv) do\n"
            "  pinned[v.id] = nil\n"
            "  collectgarbage('collect')\n"
            "  wvCount = wvCount + 1\n"
            "end\n"
            "collectgarbage('collect')\n"
            "assert(wvCount >= 1 and next(wv) == nil, 'Z03 weak-value traversal failed')\n"
            "-- AA03: previously-colliding vector pair V(2,0,0) vs V(-2,0,3314980.5) must advance and terminate!\n"
            "local aa03 = {}\n"
            "aa03[v3_aa03_a] = 1\n"
            "aa03[v3_aa03_b] = 2\n"
            "local a, x = next(aa03)\n"
            "aa03[a] = nil\n"
            "collectgarbage('collect')\n"
            "local b, y = next(aa03, a)\n"
            "local c, z = next(aa03, b)\n"
            "assert((x == 1 and y == 2) or (x == 2 and y == 1), 'AA03 wrong values')\n"
            "assert(c == nil and z == nil and b ~= c, 'AA03 dead vec3 key shadowed live key!')\n") == 0,
            "16c Node 32B vec3 key suite failed!");
        env.destroy();
    }

    // 16d (#12): Proto.lineinfo 1B delta compression + large line jumps + OP_NOT folding + string.dump/load parity
    {
        TestEnv env;
        env.create();
        std::string src = "local function f12(x)\n  local a = x + 1\n";
        for (int i = 0; i < 220; ++i) src += "\n"; // jump > 127 lines (forces ABSLINEINFO anchor!)
        src += "  if not (a == 0) then a = a + 2 end\n"; // exercises OP_NOT removal in jumponcond + removelastlineinfo
        for (int i = 0; i < 160; ++i) src += "  a = a + 1\n"; // > 128 instructions (forces MAXIWTHABS anchor!)
        src += "  if x < 0 then error('boom_16d') end\n"; // exact line = 2 + 220 + 1 + 160 + 1 = 384
        src += "  return a\nend\n";
        src += "assert(f12(1) == 164)\n";
        src += "local ok1, e1 = pcall(f12, -1)\n";
        src += "assert(not ok1 and tostring(e1):find(':384:', 1, true), '16d wrong source line: ' .. tostring(e1))\n";
        src += "local al1 = debug.getinfo(f12, 'L').activelines\n";
        src += "assert(al1[2] and al1[223] and al1[384], '16d activelines missing expected lines')\n";
        src += "local f12_bin = assert(load(string.dump(f12)))\n";
        src += "local ok2, e2 = pcall(f12_bin, -1)\n";
        src += "assert(not ok2 and tostring(e2):find(':384:', 1, true), '16d wrong dump/load line: ' .. tostring(e2))\n";
        src += "local al2 = debug.getinfo(f12_bin, 'L').activelines\n";
        src += "assert(al2[2] and al2[223] and al2[384], '16d dump/load activelines mismatch')\n";
        REQUIRE(runLua(env.L, src.c_str()) == 0, "16d 1B lineinfo compression / dump roundtrip failed!");
        env.destroy();
    }

    // 16e (#14): Load-time long string constant dedup (41..256B) + weak GC sweep + Proto.locvars intact
    {
        TestEnv env;
        env.create();
        REQUIRE(runLua(env.L,
            "local c1 = assert(load([[return 'Assets/Bundles/Characters/Hero/Hero_Long_Const_Path_0123456789_ABCDEF.prefab']]))\n"
            "local c2 = assert(load([[return 'Assets/Bundles/Characters/Hero/Hero_Long_Const_Path_0123456789_ABCDEF.prefab']]))\n"
            "local c3 = assert(load(string.dump(c1)))\n"
            "_G.__s1 = c1(); _G.__s2 = c2(); _G.__s3 = c3()\n"
            "assert(_G.__s1 == _G.__s2 and _G.__s2 == _G.__s3 and #_G.__s1 == 76)\n"
            "-- Verify Proto.locvars is NOT stripped (user requirement)\n"
            "local function withLocal(myParam)\n"
            "  local myLocalVar = myParam + 1\n"
            "  local n1 = debug.getlocal(1, 1)\n"
            "  local n2 = debug.getlocal(1, 2)\n"
            "  return n1, n2, myLocalVar\n"
            "end\n"
            "local ln1, ln2, lv = withLocal(5)\n"
            "assert(ln1 == 'myParam' and ln2 == 'myLocalVar' and lv == 6, '16e Proto.locvars was unexpectedly stripped!')\n") == 0,
            "16e long-const / locvars Lua script failed!");
        G_API.getglobal(env.L, "__s1");
        const char *p1 = G_API.tolstring(env.L, -1, nullptr);
        G_API.getglobal(env.L, "__s2");
        const char *p2 = G_API.tolstring(env.L, -1, nullptr);
        G_API.getglobal(env.L, "__s3");
        const char *p3 = G_API.tolstring(env.L, -1, nullptr);
        G_API.settop(env.L, 0);
        if (expectInline) {
            REQUIRE(p1 != nullptr && p1 == p2 && p2 == p3,
                    "16e long string constants (41..256B) were NOT deduplicated on E1/E2!");
        }
        // Drop all references, run GC (sweeps weak zlua_longk_cache), then reload cleanly (zero ASan UAF!)
        REQUIRE(runLua(env.L,
            "_G.__s1 = nil; _G.__s2 = nil; _G.__s3 = nil\n"
            "collectgarbage('collect'); collectgarbage('collect')\n"
            "local c4 = assert(load([[return 'Assets/Bundles/Characters/Hero/Hero_Long_Const_Path_0123456789_ABCDEF.prefab']]))\n"
            "assert(#c4() == 76)\n") == 0, "16e post-GC weak longk_cache reload failed!");
        env.destroy();
    }

    // 16f (#15): xlua.freeze(t, recursive) + xlua.freeze_protos() via g->fixedgc + write protection
    {
        TestEnv env;
        env.create();
        REQUIRE(runLua(env.L,
            "local cfg = {\n"
            "  id = 1001,\n"
            "  name = 'Long_Config_Static_String_Value_Over_40_Bytes_For_FixedGC_Check',\n"
            "  sub = { hp = 500, mp = 200 },\n"
            "  arr = { 10, 20, 30 },\n"
            "}\n"
            "cfg.selfRef = cfg\n"
            "cfg.deadSlot = { tmp = 1 }\n"
            "cfg.deadSlot = nil\n"
            "local ret, nfixed = xlua.freeze(cfg, true)\n"
            "assert(ret == cfg)\n"
            "_G.__16f_nfixed = nfixed\n"
            "local nonClosed = { fn = function() return 77 end }\n"
            "local ret2, nfixed2 = xlua.freeze(nonClosed, true)\n"
            "assert(ret2 == nonClosed and nfixed2 == 0)\n"
            "_G.__16f_cfg = cfg\n"
            "_G.__16f_nc = nonClosed\n"
            "local pfixed = xlua.freeze_protos()\n"
            "_G.__16f_pfixed = pfixed\n"
            "-- Survive repeated full GC cycles with frozen tables/strings/protos on fixedgc\n"
            "for i = 1, 6 do\n"
            "  local junk = {}; for j = 1, 200 do junk[j] = { j } end\n"
            "  collectgarbage('collect')\n"
            "end\n"
            "assert(_G.__16f_cfg.id == 1001 and _G.__16f_cfg.sub.hp == 500 and _G.__16f_cfg.arr[3] == 30)\n"
            "assert(_G.__16f_cfg.selfRef == _G.__16f_cfg)\n"
            "assert(_G.__16f_nc.fn() == 77)\n") == 0, "16f freeze + GC survival failed!");
        G_API.getglobal(env.L, "__16f_nfixed");
        int isnum1 = 0;
        lua_Integer nfixed = G_API.tointegerx(env.L, -1, &isnum1);
        G_API.getglobal(env.L, "__16f_pfixed");
        int isnum2 = 0;
        lua_Integer pfixed = G_API.tointegerx(env.L, -1, &isnum2);
        G_API.settop(env.L, 0);
        if (expectInline) {
            REQUIRE(isnum1 && nfixed >= 3, "16f expected xlua.freeze(cfg, true) to fix >= 3 objects on E1/E2!");
            REQUIRE(isnum2 && pfixed >= 1, "16f expected xlua.freeze_protos() to fix >= 1 proto on E1/E2!");
            REQUIRE(runLua(env.L,
                "local cfg = _G.__16f_cfg\n"
                "local nc = _G.__16f_nc\n"
                "local function mustFail(fn)\n"
                "  local ok, err = pcall(fn)\n"
                "  assert(not ok and tostring(err):find('frozen read-only table', 1, true),\n"
                "         'expected frozen error, got: ' .. tostring(ok) .. ' / ' .. tostring(err))\n"
                "end\n"
                "mustFail(function() cfg.id = 2002 end)\n"
                "mustFail(function() cfg.brandNew = 1 end)\n"
                "mustFail(function() cfg.sub.hp = 999 end)\n"
                "mustFail(function() cfg.arr[1] = 99 end)\n"
                "mustFail(function() rawset(cfg, 'id', 3003) end)\n"
                "mustFail(function() rawset(cfg.arr, 1, 88) end)\n"
                "mustFail(function() table.insert(cfg.arr, 40) end)\n"
                "mustFail(function() setmetatable(cfg, {}) end)\n"
                "mustFail(function() nc.fn = nil end)\n"
                "-- Creating fresh closures from frozen protos must never corrupt p->cache across GC\n"
                "local function makeAdder(k) return function(v) return v + k end end\n"
                "xlua.freeze_protos()\n"
                "for i = 1, 20 do\n"
                "  local f = makeAdder(i)\n"
                "  assert(f(10) == 10 + i)\n"
                "end\n"
                "collectgarbage('collect'); collectgarbage('collect')\n") == 0,
                "16f frozen write protection / frozen proto closure test failed!");
        }
        env.destroy();
    }

    // 16g (#17 Compact Freeze Level 1+2 & #18 is_frozen / early exit / freeze_batch)
    {
        TestEnv env;
        env.create();
        int vtag3 = 0;
        if (expectInline) {
            G_API.createtable(env.L, 0, 2);
            G_API.createtable(env.L, 0, 2);
            G_API.pushnil(env.L);
            G_API.pushcclosure(env.L, dummyCtor, 1);
            G_API.setfield(env.L, -2, "__call");
            G_API.setmetatable(env.L, -2);
            G_API.vector_class(env.L, -1, 3);
            G_API.setglobal(env.L, "Vec3Cls16g");
            G_API.createtable(env.L, 0, 4);
            G_API.pushnil(env.L);
            G_API.pushcclosure(env.L, mockVec3Index, 1);
            G_API.setfield(env.L, -2, "__index");
            int mtRef = G_API.ref(env.L, LUA_REGISTRYINDEX);
            vtag3 = G_API.vector_tag(env.L, mtRef, 3);
            REQUIRE(vtag3 > 0, "16g vector_tag(3) failed");
            REQUIRE(G_API.write_vector(env.L, 0, vtag3, 3.0f, 4.0f, 5.0f) != 0, "16g write v3a");
            G_API.setglobal(env.L, "v3_16g_a");
            REQUIRE(G_API.write_vector(env.L, 0, vtag3, 3.0f, 4.0f, 5.0f) != 0, "16g write v3b");
            G_API.setglobal(env.L, "v3_16g_b");
        }
        G_API.pushboolean(env.L, expectInline ? 1 : 0);
        G_API.setglobal(env.L, "EXPECT_COMPACT");
        REQUIRE(runLua(env.L,
            "assert(xlua.is_frozen(nil) == false and xlua.is_frozen(42) == false and xlua.is_frozen('abc') == false)\n"
            "-- Sweep exact hash counts 1..65 (primes, non-pow2, pow2) + array tail trim + dead keys\n"
            "local allFrozen = {}\n"
            "for n = 1, 65 do\n"
            "  local t = {}\n"
            "  -- Populate array up to 16 then trim tail down to (n % 5)\n"
            "  for a = 1, 16 do t[a] = a * 100 end\n"
            "  local arrKeep = n % 5\n"
            "  for a = arrKeep + 1, 16 do t[a] = nil end\n"
            "  -- Populate extra hash keys then delete half so liveHash == n < oldhsize\n"
            "  local expected = {}\n"
            "  for a = 1, arrKeep do expected[a] = a * 100 end\n"
            "  for k = 1, n do\n"
            "    local key\n"
            "    local m = k % 6\n"
            "    if m == 0 then key = 'short_' .. k\n"
            "    elseif m == 1 then key = 'very_long_string_key_over_forty_bytes_0123456789_' .. k\n"
            "    elseif m == 2 then key = 100000 + k\n"
            "    elseif m == 3 then key = k + 0.5\n"
            "    elseif m == 4 then key = (k == 4) and true or ('k4_' .. k)\n"
            "    else key = 'mixed_' .. k end\n"
            "    t[key] = k * 7 + n\n"
            "    expected[key] = k * 7 + n\n"
            "  end\n"
            "  for d = 1, n + 7 do local dk = 'dead_' .. d; t[dk] = d; t[dk] = nil end\n"
            "  if EXPECT_COMPACT and n == 17 then\n"
            "    t[v3_16g_a] = 9876\n"
            "  end\n"
            "  assert(xlua.is_frozen(t) == false)\n"
            "  local ret, nfix = xlua.freeze(t, true)\n"
            "  assert(ret == t)\n"
            "  if EXPECT_COMPACT then\n"
            "    assert(xlua.is_frozen(t) == true and nfix >= 1, '16g expected frozen & fixed for n=' .. n)\n"
            "    -- Idempotent O(1) early exit on second freeze (even during incremental GC)\n"
            "    collectgarbage('step', 1)\n"
            "    local ret2, nfix2 = xlua.freeze(t, true)\n"
            "    assert(ret2 == t and nfix2 == 0, '16g idempotent freeze returned ' .. tostring(nfix2))\n"
            "  else\n"
            "    assert(xlua.is_frozen(t) == false and nfix == 0)\n"
            "  end\n"
            "  -- Verify #t, direct lookups, missing lookups, and full pairs() traversal\n"
            "  assert(#t == arrKeep, '16g #t mismatch for n=' .. n .. ': got ' .. tostring(#t))\n"
            "  for ek, ev in pairs(expected) do\n"
            "    assert(t[ek] == ev, '16g lookup mismatch for n=' .. n .. ' key=' .. tostring(ek))\n"
            "  end\n"
            "  assert(t['nonexistent_key_xyz'] == nil and t[999999] == nil and t[arrKeep + 1] == nil)\n"
            "  if EXPECT_COMPACT and n == 17 then\n"
            "    assert(t[v3_16g_b] == 9876, '16g compact frozen vec3 lookup failed!')\n"
            "  end\n"
            "  local seen = 0\n"
            "  for k, v in pairs(t) do\n"
            "    seen = seen + 1\n"
            "    if EXPECT_COMPACT and n == 17 and v == 9876 then\n"
            "      assert(k.x == 3 and k.y == 4 and k.z == 5)\n"
            "    else\n"
            "      assert(expected[k] == v, '16g pairs value mismatch for n=' .. n)\n"
            "    end\n"
            "  end\n"
            "  local wantCount = arrKeep + n + ((EXPECT_COMPACT and n == 17) and 1 or 0)\n"
            "  assert(seen == wantCount, '16g pairs count mismatch for n=' .. n .. ': ' .. seen .. ' vs ' .. wantCount)\n"
            "  allFrozen[n] = t\n"
            "end\n"
            "-- All-empty-hash + all-empty-array table shrinks to dummynode + NULL array\n"
            "local emptied = { 1, 2, 3, a = 10, b = 20, c = 30 }\n"
            "emptied[1], emptied[2], emptied[3], emptied.a, emptied.b, emptied.c = nil, nil, nil, nil, nil, nil\n"
            "xlua.freeze(emptied, true)\n"
            "assert(#emptied == 0 and next(emptied) == nil and emptied.a == nil and emptied[1] == nil)\n"
            "-- Hot loop reading compacted frozen tables (exercises IC + E2 Native JIT)\n"
            "local t17 = allFrozen[17]\n"
            "local t29 = allFrozen[29]\n"
            "local function hotCompactRead(a, b)\n"
            "  local s = 0\n"
            "  for i = 1, 200 do\n"
            "    s = s + a.short_6 + a[100002] + a[1] + b.short_12 + b[100008]\n"
            "  end\n"
            "  return s\n"
            "end\n"
            "local expectHot = 200 * ((6*7+17) + (2*7+17) + 100 + (12*7+29) + (8*7+29))\n"
            "for r = 1, 4 do assert(hotCompactRead(t17, t29) == expectHot) end\n"
            "-- Verify Compact Freeze actually reduces Lua memory footprint on sparse tables\n"
            "collectgarbage('collect'); collectgarbage('collect')\n"
            "local bigSparse = {}\n"
            "for i = 1, 400 do\n"
            "  local row = {}\n"
            "  for k = 1, 9 do row['f' .. k] = k end\n"
            "  for k = 10, 32 do row['tmp' .. k] = k end\n"
            "  for k = 10, 32 do row['tmp' .. k] = nil end\n"
            "  bigSparse[i] = row\n"
            "end\n"
            "collectgarbage('collect'); collectgarbage('collect')\n"
            "local kbBefore = collectgarbage('count')\n"
            "-- #18 xlua.freeze_batch: mix of pure data, shared child, self-ref list, and non-closed table\n"
            "local shared = { tag = 'shared', v = 77 }\n"
            "local nonClosed = { fn = function() return 55 end, child = shared }\n"
            "bigSparse[#bigSparse + 1] = nonClosed\n"
            "bigSparse[#bigSparse + 1] = shared\n"
            "bigSparse[#bigSparse + 1] = bigSparse\n"
            "local nFrozen, nBatchFixed = xlua.freeze_batch(bigSparse, true)\n"
            "collectgarbage('collect'); collectgarbage('collect')\n"
            "local kbAfter = collectgarbage('count')\n"
            "if EXPECT_COMPACT then\n"
            "  assert(nFrozen == 403 and nBatchFixed >= 401,\n"
            "         '16g freeze_batch counts mismatch: ' .. nFrozen .. '/' .. nBatchFixed)\n"
            "  assert(kbAfter < kbBefore - 200,\n"
            "         '16g compact freeze did not shrink sparse hash memory: ' .. kbBefore .. ' -> ' .. kbAfter)\n"
            "  assert(xlua.is_frozen(bigSparse[1]) and xlua.is_frozen(shared) and xlua.is_frozen(nonClosed) and xlua.is_frozen(bigSparse))\n"
            "  local okW = pcall(function() bigSparse[1].f1 = 999 end)\n"
            "  assert(not okW, '16g batch-frozen table allowed mutation!')\n"
            "  local okWList = pcall(function() bigSparse[1] = nil end)\n"
            "  assert(not okWList, '16g self-referenced list was not read-only!')\n"
            "  local nFrozen2, nBatchFixed2 = xlua.freeze_batch(bigSparse, true)\n"
            "  assert(nFrozen2 == 0 and nBatchFixed2 == 0,\n"
            "         '16g 2nd freeze_batch must be idempotent: ' .. nFrozen2 .. '/' .. nBatchFixed2)\n"
            "  -- AA04: Non-recursive freeze_batch must be 100% order-independent ({parent,child} == {child,parent})\n"
            "  local cA = { v = 1 }; local pA = { cA }\n"
            "  local fA1, fixA1 = xlua.freeze_batch({ pA, cA })\n"
            "  local fA2, fixA2 = xlua.freeze_batch({ pA, cA })\n"
            "  assert(fA1 == 2 and fixA1 >= 2 and fA2 == 0 and fixA2 == 0,\n"
            "         'AA04 {parent,child} order failed: ' .. fA1 .. '/' .. fixA1 .. '/' .. fA2 .. '/' .. fixA2)\n"
            "  local cB = { v = 2 }; local pB = { cB }\n"
            "  local fB1, fixB1 = xlua.freeze_batch({ cB, pB })\n"
            "  local fB2, fixB2 = xlua.freeze_batch({ cB, pB })\n"
            "  assert(fB1 == 2 and fixB1 >= 2 and fB2 == 0 and fixB2 == 0,\n"
            "         'AA04 {child,parent} order failed: ' .. fB1 .. '/' .. fixB1)\n"
            "  -- Weak-value survival verifies both pA & cA moved to fixedgc regardless of order\n"
            "  local wv4 = setmetatable({ p = pA, c = cA }, { __mode = 'v' })\n"
            "  pA, cA = nil, nil\n"
            "  collectgarbage('collect'); collectgarbage('collect')\n"
            "  assert(wv4.p ~= nil and wv4.c ~= nil, 'AA04 {parent,child} not both pinned on fixedgc!')\n"
            "  -- Non-recursive without child in list keeps child writable and does not pin parent\n"
            "  local cExt = { v = 3 }; local pExt = { cExt }\n"
            "  local fE, fixE = xlua.freeze_batch({ pExt })\n"
            "  assert(fE == 1 and fixE == 0 and xlua.is_frozen(pExt) and not xlua.is_frozen(cExt))\n"
            "  cExt.v = 99; assert(cExt.v == 99)\n"
            "  -- AA05: Integral float next() cursor matches integer cursor on compact frozen tables\n"
            "  local t5 = { [0] = 2, [-4] = 1, [123456] = 3 }\n"
            "  xlua.freeze(t5)\n"
            "  assert(t5[-4.0] == 1 and rawget(t5, -4.0) == 1)\n"
            "  local k5i, v5i = next(t5, -4)\n"
            "  local ok5, k5f, v5f = pcall(next, t5, -4.0)\n"
            "  assert(ok5 and k5f == k5i and v5f == v5i, 'AA05 compact float cursor mismatch!')\n"
            "  local a5 = { 10, 20, 30 }; xlua.freeze(a5)\n"
            "  local ak1, av1 = next(a5, 1)\n"
            "  local ok5a, ak1f, av1f = pcall(next, a5, 1.0)\n"
            "  assert(ok5a and ak1f == ak1 and av1f == av1, 'AA05 array float cursor mismatch!')\n"
            "  -- AA06: Shared subgraph containing closure is visited once per batch (O(V+E), never O(N^2))\n"
            "  local shared6 = { cb = function() return 1 end }\n"
            "  for j = 1, 128 do shared6[j] = { val = j } end\n"
            "  local roots6 = {}\n"
            "  for i = 1, 128 do roots6[i] = { s = shared6, id = i } end\n"
            "  local f6, fix6 = xlua.freeze_batch(roots6, true)\n"
            "  assert(f6 == 257 and fix6 >= 128, 'AA06 1st batch unexpected counts: ' .. f6 .. '/' .. fix6)\n"
            "  for r = 1, 20 do\n"
            "    local fr, fixr = xlua.freeze_batch(roots6, true)\n"
            "    assert(fr == 0 and fixr == 0)\n"
            "  end\n"
            "  -- AB02: Weak-table entries (v / k / kv) must NOT be permanently pinned on fixedgc unless\n"
            "  -- also strongly reachable or explicitly listed as a root!\n"
            "  local function testWeakV()\n"
            "    local cache = setmetatable({}, { __mode = 'v' })\n"
            "    local row = { 42, sub = { 99 } }\n"
            "    cache[1] = row\n"
            "    local _, fx = xlua.freeze(cache, true)\n"
            "    return cache, fx, xlua.is_frozen(row), xlua.is_frozen(row.sub)\n"
            "  end\n"
            "  local wvCache, wvFx, wvFrz, wvSubFrz = testWeakV()\n"
            "  collectgarbage('collect'); collectgarbage('collect')\n"
            "  assert(wvFx == 0 and wvFrz and wvSubFrz and wvCache[1] == nil,\n"
            "         'AB02 weak-v entry was permanently pinned!')\n"
            "  local function testWeakK()\n"
            "    local cache = setmetatable({}, { __mode = 'k' })\n"
            "    local kTbl = { 1 }; local vTbl = { 2 }\n"
            "    cache[kTbl] = vTbl\n"
            "    local _, fx = xlua.freeze(cache, true)\n"
            "    return cache, fx, xlua.is_frozen(kTbl), xlua.is_frozen(vTbl)\n"
            "  end\n"
            "  local wkCache, wkFx, wkKf, wkVf = testWeakK()\n"
            "  collectgarbage('collect'); collectgarbage('collect')\n"
            "  assert(wkFx == 0 and wkKf and wkVf and next(wkCache) == nil,\n"
            "         'AB02 weak-k ephemeron entry was permanently pinned!')\n"
            "  local function testWeakKV()\n"
            "    local cache = setmetatable({}, { __mode = 'kv' })\n"
            "    local kTbl = { 3 }; local vTbl = { 4 }\n"
            "    cache[kTbl] = vTbl\n"
            "    local _, fx = xlua.freeze(cache, true)\n"
            "    return cache, fx\n"
            "  end\n"
            "  local wkvCache, wkvFx = testWeakKV()\n"
            "  collectgarbage('collect'); collectgarbage('collect')\n"
            "  assert(wkvFx == 0 and next(wkvCache) == nil, 'AB02 weak-kv entry was permanently pinned!')\n"
            "  -- Strong + weak shared: strong path pins sharedRow while weak-only row still collects\n"
            "  local function testStrongWeakShared()\n"
            "    local cache = setmetatable({}, { __mode = 'v' })\n"
            "    local sharedRow = { 101 }\n"
            "    local weakOnlyRow = { 202 }\n"
            "    cache[1] = weakOnlyRow\n"
            "    cache[2] = sharedRow\n"
            "    local top = { cache = cache, strong = { sharedRow } }\n"
            "    local _, fx = xlua.freeze(top, true)\n"
            "    return cache, fx\n"
            "  end\n"
            "  local swCache, swFx = testStrongWeakShared()\n"
            "  collectgarbage('collect'); collectgarbage('collect')\n"
            "  assert(swFx >= 2 and swCache[1] == nil and swCache[2] ~= nil and swCache[2][1] == 101,\n"
            "         'AB02 strong+weak shared behavior mismatch!')\n"
            "  -- Explicit root alongside weak cache: explicitRow IS pinned while otherWeakRow collects\n"
            "  local function testWeakExplicitRoot()\n"
            "    local cache = setmetatable({}, { __mode = 'v' })\n"
            "    local explicitRow = { 303 }\n"
            "    local otherWeakRow = { 404 }\n"
            "    cache[1] = otherWeakRow\n"
            "    cache[2] = explicitRow\n"
            "    local _, fx = xlua.freeze_batch({ cache, explicitRow }, true)\n"
            "    return cache, fx\n"
            "  end\n"
            "  local weCache, weFx = testWeakExplicitRoot()\n"
            "  collectgarbage('collect'); collectgarbage('collect')\n"
            "  assert(weFx >= 1 and weCache[1] == nil and weCache[2] ~= nil and weCache[2][1] == 303,\n"
            "         'AB02 explicit root + weak cache mismatch!')\n"
            "  -- AC02: Repeated freeze_batch({w, k}, true) and pre-frozen key k must NEVER pin weak-key values!\n"
            "  local function testAc02Repeat()\n"
            "    local w = setmetatable({}, { __mode = 'k' })\n"
            "    local roots = { w }\n"
            "    local obsV = setmetatable({}, { __mode = 'v' })\n"
            "    for i = 1, 50 do\n"
            "      local k, v = { i }, { i * 10 }\n"
            "      w[k] = v\n"
            "      roots[#roots + 1] = k\n"
            "      obsV[i] = v\n"
            "    end\n"
            "    local f1, x1 = xlua.freeze_batch(roots, true)\n"
            "    local f2, x2 = xlua.freeze_batch(roots, true)\n"
            "    return obsV, f1, x1, f2, x2\n"
            "  end\n"
            "  local acObs, acF1, acX1, acF2, acX2 = testAc02Repeat()\n"
            "  collectgarbage('collect'); collectgarbage('collect')\n"
            "  assert(acF1 == 101 and acX1 == 50 and acF2 == 0 and acX2 == 0,\n"
            "         'AC02 repeat freeze_batch mismatch: ' .. acF1 .. '/' .. acX1 .. ' -> ' .. acF2 .. '/' .. acX2)\n"
            "  local acAlive = 0\n"
            "  for i = 1, 50 do if acObs[i] ~= nil then acAlive = acAlive + 1 end end\n"
            "  assert(acAlive == 0, 'AC02 repeat freeze_batch leaked ' .. acAlive .. ' weak-key values!')\n"
            "  local function testAc02PreFrozenKey()\n"
            "    local k = { 1 }\n"
            "    local _, kx = xlua.freeze(k, true)\n"
            "    local v = { 99 }\n"
            "    local w = setmetatable({ [k] = v }, { __mode = 'k' })\n"
            "    local obs = setmetatable({ w, k, v }, { __mode = 'v' })\n"
            "    local _, x2 = xlua.freeze_batch({ w, k }, true)\n"
            "    return obs, kx, x2\n"
            "  end\n"
            "  local pfObs, pfKx, pfX2 = testAc02PreFrozenKey()\n"
            "  collectgarbage('collect'); collectgarbage('collect')\n"
            "  assert(pfKx == 1 and pfX2 == 0 and pfObs[1] == nil and pfObs[2] ~= nil and pfObs[3] == nil,\n"
            "         'AC02 pre-frozen key pinned weak-key value!')\n"
            "else\n"
            "  assert(nFrozen == 0 and nBatchFixed == 0)\n"
            "end\n"
            "assert(bigSparse[1].f9 == 9 and bigSparse[400].f1 == 1 and nonClosed.fn() == 55 and shared.v == 77)\n"
            "-- Survive GC cycles with non-fixed frozen tables (metatable) + fixed compact tables\n"
            "local mtFrozen = setmetatable({ a = 1, b = 2, c = 3, d = 4, e = 5 }, { __index = { z = 99 } })\n"
            "xlua.freeze(mtFrozen, false)\n"
            "assert(mtFrozen.e == 5 and mtFrozen.z == 99)\n"
            "mtFrozen = nil\n"
            "for i = 1, 4 do collectgarbage('collect') end\n") == 0,
            "16g Compact Freeze & freeze_batch suite failed!");
        env.destroy();
    }

    // 16h (#29 xlua.memory_stats + #25 OP_GETTABLE same-table shape-version IC refresh)
    {
        TestEnv env;
        env.create();
        REQUIRE(runLua(env.L, expectInline ? "EXPECT_INLINE = true" : "EXPECT_INLINE = false") == 0, "16h flag failed");
        REQUIRE(runLua(env.L,
            "-- #29: xlua.memory_stats() schema and invariants\n"
            "assert(type(xlua.memory_stats) == 'function', '#29 xlua.memory_stats missing!')\n"
            "local s0 = xlua.memory_stats()\n"
            "assert(type(s0) == 'table')\n"
            "assert(type(s0.total_bytes) == 'number' and s0.total_bytes > 0)\n"
            "assert(type(s0.proto_bytes) == 'number' and s0.proto_bytes > 0)\n"
            "assert(type(s0.proto_count) == 'number' and s0.proto_count >= 1)\n"
            "assert(type(s0.ic_bytes) == 'number' and s0.ic_bytes >= 0)\n"
            "assert(type(s0.ic_proto_count) == 'number' and s0.ic_proto_count >= 0)\n"
            "assert(type(s0.frozen_table_count) == 'number')\n"
            "assert(type(s0.compact_frozen_table_count) == 'number')\n"
            "assert(type(s0.fixedgc_count) == 'number' and s0.fixedgc_count >= 0)\n"
            "assert(type(s0.slab_active) == 'boolean')\n"
            "assert(type(s0.slab_count) == 'number' and s0.slab_count >= 0)\n"
            "assert(type(s0.slab_bytes) == 'number' and s0.slab_bytes == s0.slab_count * 16384)\n"
            "assert(type(s0.slab_used_blocks) == 'number' and s0.slab_used_blocks >= 0)\n"
            "-- Create hot function & frozen compact table, verify counts increase\n"
            "local function hotRead(tbl)\n"
            "  local acc = 0\n"
            "  for i = 1, 100 do acc = acc + tbl.x end\n"
            "  return acc\n"
            "end\n"
            "local growTbl = { x = 7 }\n"
            "assert(hotRead(growTbl) == 700)\n"
            "-- #25: grow/rehash same table (bumping zlua_shape_ver) and mutate x -> refreshed IC must read new value!\n"
            "for i = 1, 200 do growTbl['k_' .. i] = i end\n"
            "growTbl.x = 13\n"
            "assert(hotRead(growTbl) == 1300, '#25 REGRESSION: OP_GETTABLE stale slot after same-table rehash!')\n"
            "for i = 201, 600 do growTbl['k_' .. i] = i end\n"
            "growTbl.x = 29\n"
            "assert(hotRead(growTbl) == 2900, '#25 REGRESSION: OP_GETTABLE stale slot after 2nd rehash!')\n"
            "local cfg = { a = 1, b = 2, c = 3, d = 4, e = 5 }\n"
            "xlua.freeze(cfg)\n"
            "local s1 = xlua.memory_stats()\n"
            "-- AD15: Frozen table with __gc finalizer lives on g->finobj and MUST be counted!\n"
            "local cfgGc = setmetatable({ a = 1, b = 2, c = 3 }, { __gc = function() end })\n"
            "xlua.freeze(cfgGc)\n"
            "local s1b = xlua.memory_stats()\n"
            "if EXPECT_INLINE then\n"
            "  assert(s1.frozen_table_count >= s0.frozen_table_count + 1, '#29 frozen_table_count did not rise')\n"
            "  assert(s1.compact_frozen_table_count >= s0.compact_frozen_table_count + 1, '#29 compact_frozen_table_count did not rise')\n"
            "  assert(s1b.frozen_table_count >= s1.frozen_table_count + 1, 'AD15 finobj frozen table missed in frozen_table_count')\n"
            "  assert(s1b.compact_frozen_table_count >= s1.compact_frozen_table_count + 1, 'AD15 finobj frozen table missed in compact_frozen_table_count')\n"
            "  assert(s1.ic_proto_count >= 1 and s1.ic_bytes > 0, '#29 ic_bytes should be > 0 after hotRead')\n"
            "  local freedP, freedB = xlua.trim_ic()\n"
            "  assert(freedP >= 1 and freedB > 0)\n"
            "  local s2 = xlua.memory_stats()\n"
            "  assert(s2.ic_bytes < s1.ic_bytes, '#29 ic_bytes did not drop after trim_ic')\n"
            "else\n"
            "  assert(s1.ic_bytes == 0 and s1.frozen_table_count == 0 and s1b.frozen_table_count == 0)\n"
            "end\n"
            "-- #35: OP_NEWTABLE / luaH_new_sized / luaH_resize (hash, array, mixed literals & growth)\n"
            "local sum35 = 0\n"
            "for i = 1, 2000 do\n"
            "  local th = { x = i, y = i + 1, z = i + 2 }\n"
            "  local ta = { i, i + 1, i + 2 }\n"
            "  local tm = { i, i + 1, k = i + 2 }\n"
            "  th.w = i + 3; ta[4] = i + 4; tm.extra = i + 5\n"
            "  sum35 = sum35 + th.x + th.w + ta[1] + ta[4] + tm[1] + tm.k + tm.extra\n"
            "end\n"
            "assert(sum35 > 0)\n"
            "-- #32/#33: E1 Lua OOP OP_SELF IC, multi-instance table hints, E2 JIT 3A+3B & xlua.jit_stats()\n"
            "local Cls33 = {}; Cls33.__index = Cls33\n"
            "function Cls33:bump(d) self.v = self.v + d; return self.v end\n"
            "local o33 = setmetatable({ v = 0 }, Cls33)\n"
            "for i = 1, 200 do assert(o33:bump(1) == i) end\n"
            "local function j32_div()\n"
            "  local s = 0.0\n"
            "  for x = 1.0, 200.0, 0.5 do s = s + x / 2.0 end\n"
            "  return s\n"
            "end\n"
            "assert(j32_div() == 20049.75)\n"
            "local function j32_bit()\n"
            "  local s = 0\n"
            "  for i = 1, 200 do\n"
            "    s = s + ((i & 15) | (i ~ 7)) + ((~i) & 255) + (i << 2) + (i >> 1) + (i << -1) + (i >> -2) + (i << 64)\n"
            "  end\n"
            "  return s\n"
            "end\n"
            "local eb32 = 0\n"
            "for i = 1, 200 do eb32 = eb32 + ((i & 15) | (i ~ 7)) + ((~i) & 255) + (i << 2) + (i >> 1) + (i << -1) + (i >> -2) + (i << 64) end\n"
            "assert(j32_bit() == eb32)\n"
            "local function j32_arr(a)\n"
            "  local s = 0\n"
            "  for i = 1, #a do a[i] = a[i] + 1; s = s + a[i] end\n"
            "  return s\n"
            "end\n"
            "local a32 = {}; for i = 1, 200 do a32[i] = i end\n"
            "assert(j32_arr(a32) == 20300)\n"
            "local function j32_branch_ipairs(list)\n"
            "  local s = 0\n"
            "  for i, e in ipairs(list) do\n"
            "    if e ~= nil and e.active and e.hp > 0 then\n"
            "      if e.hp > 50 then s = s + e.hp * 2 else s = s + e.hp end\n"
            "      e.hp = e.hp - 1\n"
            "    end\n"
            "  end\n"
            "  return s\n"
            "end\n"
            "local el32 = {}\n"
            "for i = 1, 200 do el32[i] = { active = (i % 2 == 0), hp = i % 100 } end\n"
            "local br1 = j32_branch_ipairs(el32)\n"
            "local br2 = j32_branch_ipairs(el32)\n"
            "assert(br1 > 0 and br2 > 0 and br2 < br1)\n"
            "local function j32_nan()\n"
            "  local nan = 0.0 / 0.0; local c = 0\n"
            "  for i = 1, 200 do\n"
            "    if nan < 1.0 then c = c + 1000 end\n"
            "    if not (nan < 1.0) then c = c + 1 end\n"
            "    if nan == nan then c = c + 1000 end\n"
            "  end\n"
            "  return c\n"
            "end\n"
            "assert(j32_nan() == 200)\n"
            "local js = xlua.jit_stats()\n"
            "assert(type(js) == 'table' and type(js.bailout_by_op) == 'table')\n"
            "if js.enabled then assert(js.compiled_loops >= 5 and js.entries >= 5) end\n"
            "-- #36: memory_stats SwapHeap page-hook fields\n"
            "local ms36 = xlua.memory_stats()\n"
            "assert(type(ms36.page_hook_active) == 'boolean' and type(ms36.large_page_count) == 'number' and type(ms36.large_page_bytes) == 'number')\n"
            "-- #37-1 / #38 / #41: OP_TFORCALL (pairs/ipairs), OP_CALL fast builtins (type/rawget/pairs/ipairs/getmetatable), inline Lua call/return\n"
            "local t37 = { 10, 20, 30, a = 1, b = 2 }\n"
            "local ipSum, ipCnt = 0, 0\n"
            "for k, v in ipairs(t37) do ipSum = ipSum + k * v; ipCnt = ipCnt + 1 end\n"
            "assert(ipCnt == 3 and ipSum == 140)\n"
            "local pSum, pCnt = 0, 0\n"
            "for k, v in pairs(t37) do pSum = pSum + v; pCnt = pCnt + 1 end\n"
            "assert(pCnt == 5 and pSum == 63)\n"
            "local mtP = setmetatable({ x = 9 }, { __pairs = function(t) return next, { z = 77 }, nil end, __metatable = 'locked' })\n"
            "local mpSum = 0\n"
            "for k, v in pairs(mtP) do mpSum = mpSum + v end\n"
            "assert(mpSum == 77 and getmetatable(mtP) == 'locked' and getmetatable(t37) == nil)\n"
            "assert(type(t37) == 'table' and type(1) == 'number' and type('hi') == 'string' and type(nil) == 'nil' and type(true) == 'boolean')\n"
            "local t38a, t38b = type(1)\n"
            "assert(t38a == 'number' and t38b == nil)\n"
            "assert(rawget(t37, 'a') == 1 and rawget(t37, 'missing') == nil)\n"
            "local function f41_one(a, b) return (a or 0) + (b or 5) end\n"
            "local function f41_void(t) t.v = t.v + 1 end\n"
            "local box41 = { v = 0 }\n"
            "for i = 1, 200 do\n"
            "  assert(f41_one(i) == i + 5 and f41_one(i, 2) == i + 2 and f41_one(i, 2, 99) == i + 2)\n"
            "  f41_void(box41)\n"
            "end\n"
            "assert(box41.v == 200)\n"
            "-- AG01 / #44: multi-Proto template table GC rooting + Slab reuse UAF regression\n"
            "local tmplFns = {}\n"
            "for p = 1, 12 do\n"
            "  local src = 'local s = 0; for i = 1, 20 do local t = { a = i, b = i + 1, c = i + 2 }; s = s + t.a + t.b + t.c end; return s'\n"
            "  tmplFns[p] = assert(load(src))\n"
            "  assert(tmplFns[p]() == 690)\n"
            "end\n"
            "collectgarbage('collect'); collectgarbage('collect')\n"
            "local churn = {}; for i = 1, 500 do churn[i] = 'value_' .. i end\n"
            "for p = 1, 12 do assert(tmplFns[p]() == 690) end\n") == 0,
            "16h #29/#36 memory_stats, #32/#33 JIT 3A+3B, #35 OP_NEWTABLE, #37/#38/#41 \u0026 AG01/#44 failed!");
        env.destroy();
    }

    REQUIRE(G_MOCK.activeRoots.empty(), "Suite 16 leaked mono_gc_register_root!");
    REQUIRE(G_MOCK.activeFixed.empty(), "Suite 16 leaked il2cpp_gc_alloc_fixed!");
}

int main(int argc, char **argv) {
    if (argc < 3) {
        std::fprintf(stderr, "Usage: fault_harness <path-to-xlua-lib> <expect-inline:0|1> [mock_gameassembly_lib]\n");
        return 2;
    }
    const char *dllPath = argv[1];
    const int expectInline = std::atoi(argv[2]);
    const char *guardDllPath = (argc >= 4 && argv[3][0]) ? argv[3] : nullptr;
    std::printf("=== Native Hell-Mode Fault-Injection & ASan Harness: %s (expectInline=%d) ===\n", dllPath, expectInline);

    G_MOCK.init();
    DynLibHandle mod = openDynLib(dllPath);
    if (!mod) {
        std::fprintf(stderr, "[FAIL] openDynLib failed: %s\n", dllPath);
        return 1;
    }
    loadLuaApi(mod);
    G_API.set_symbol_resolver(mockResolver);

    void *pcallTramp = reinterpret_cast<void *>(&mockIl2CppPCall);
    DynLibHandle guardMod = nullptr;
    if (guardDllPath) {
        guardMod = openDynLib(guardDllPath);
        REQUIRE(guardMod != nullptr, "openDynLib(mock_gameassembly) failed!");
        using GetPCallFn = void *(*)();
        auto getPCall = reinterpret_cast<GetPCallFn>(getDynSym(guardMod, "xzlua_il2cpp_get_pcall"));
        REQUIRE(getPCall != nullptr, "mock_gameassembly missing xzlua_il2cpp_get_pcall export!");
        pcallTramp = getPCall();
        REQUIRE(pcallTramp != nullptr, "xzlua_il2cpp_get_pcall() returned nullptr!");
        G_REAL_DSO_THROW = reinterpret_cast<RealDsoThrowFn>(getDynSym(guardMod, "mock_dso_throw_il2cpp_exc"));
        REQUIRE(G_REAL_DSO_THROW != nullptr, "mock_gameassembly missing mock_dso_throw_il2cpp_exc!");
        std::printf("  [2-DLL EH] Loaded REAL XZLuaIl2CppGuard.cpp from %s!\n", guardDllPath);
    }
    G_API.set_il2cpp_pcall(pcallTramp);

    suite1_page_tail_and_roots();
    suite2_freeobj_unlink_reuse();
    suite3_exhaustive_oom_sweep();
    suite4_mid_publish_gc_reentrancy();
    suite5_gc_rooted_cls();
    suite6_import_type_and_keys();
    suite7_fresh_strings_and_eh();
    suite8_inline_vectors(expectInline);
    suite9_multithread_envs();
    suite10_chaos_fuzz();
    suite11_exceptions_reentrancy_and_poison(expectInline);
    suite12_review_0219_regressions();
    suite13_review_0223_regressions(expectInline);
    suite14_review_0224_regressions(expectInline);
    suite15_review_0225_regressions(expectInline);
    suite16_memory_and_vm_0228(expectInline);

    REQUIRE(G_MOCK.activeRoots.empty(), "Leaked mono_gc_register_root at process exit!");
    REQUIRE(G_MOCK.activeFixed.empty(), "Leaked il2cpp_gc_alloc_fixed at process exit!");
    G_MOCK.cleanup();
    std::printf("=== ALL 16 HELL-MODE ASAN SUITES PASSED (%s) ===\n", dllPath);
    return 0;
}

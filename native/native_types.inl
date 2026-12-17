// Per-LuaEnv Il2CppClass* native type discovery and lazy C# materialization.
// Included by layout.cpp. Never shares state across LuaEnv instances.
// Any unsupported shape, overload, error, hook or reflection request lazily
// materializes System.Type and delegates to the single C# ObjectTranslator rules.

namespace {

enum class MatOp : int {
    UnderlyingType = 0,
    ClsIndex = 1,
    ClsNewIndex = 2,
    Constructor = 3,
    Event = 4,
    FieldGet = 5,
    FieldSet = 6,
    Method = 7,
};

#ifdef _MSC_VER
#pragma optimize("s", on)
#endif
static bool hasSpecialTypeChar(const char *s, size_t len) {
    for (size_t i = 0; i < len; ++i) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        if (c <= ' ' || c == '`' || c == '+' || c == '[' || c == ']' ||
            c == '*' || c == '&' || c == ',' || c == '\\')
            return true;
    }
    return false;
}

static void refreshImages(XZLayouts *p) {
    const auto &api = runtime();
    if (!api.domainGet || !api.domainAssemblies || !api.assemblyImage || !api.imageName) return;
    void *domain = api.domainGet();
    if (!domain) return;
    size_t count = 0;
    const void **asms = api.domainAssemblies(domain, &count);
    if (!asms || (count == p->lastAssemblyCount && !p->images.empty())) return;
    p->images.clear();
    p->images.reserve(count);
    // Match ObjectTranslator.assemblies search order: XZLua.Runtime, mscorlib,
    // System, System.Core, then remaining loaded assemblies in domain order.
    static const char *const priority[] = {
        "XZLua.Runtime.dll", "mscorlib.dll", "System.dll", "System.Core.dll"
    };
    std::vector<bool> used(count, false);
    for (const char *wanted : priority) {
        for (size_t i = 0; i < count; ++i) {
            if (used[i]) continue;
            const void *img = api.assemblyImage(asms[i]);
            const char *name = img ? api.imageName(img) : nullptr;
            if (name && std::strcmp(name, wanted) == 0) {
                p->images.push_back(img);
                used[i] = true;
                break;
            }
        }
    }
    for (size_t i = 0; i < count; ++i) {
        if (used[i]) continue;
        const void *img = api.assemblyImage(asms[i]);
        if (img) p->images.push_back(img);
    }
    p->lastAssemblyCount = count;
}

static void *findClassByFqn(XZLayouts *p, const char *fqn, size_t len) {
    const auto &api = runtime();
    if (!api.classFromName) return nullptr;
    refreshImages(p);
    const char *dot = nullptr;
    for (size_t i = len; i > 0; --i) {
        if (fqn[i - 1] == '.') { dot = fqn + (i - 1); break; }
    }
    std::string ns;
    const char *name = fqn;
    if (dot) {
        ns.assign(fqn, static_cast<size_t>(dot - fqn));
        name = dot + 1;
        if (!*name) return nullptr;
    }
    const char *nsPtr = dot ? ns.c_str() : "";
    for (const void *img : p->images) {
        void *klass = api.classFromName(img, nsPtr, name);
        if (klass) return klass;
    }
    return nullptr;
}

// Forward declarations of C closures installed on native types.
static int xzlua_native_gc(lua_State *L);
static int xzlua_native_tostring(lua_State *L);
static int xzlua_native_ctor(lua_State *L);
static int xzlua_native_cls_index(lua_State *L);
static int xzlua_native_cls_newindex(lua_State *L);
static int xzlua_native_method_index(lua_State *L);
static int xzlua_native_field_index(lua_State *L);
static int xzlua_native_action_call(lua_State *L);
static int xzlua_native_field_call(lua_State *L);

// Push an Il2CppObject* into the per-LuaEnv NativeObjectStore and Lua stack.
static void pushNativeObject(lua_State *L, XZLayouts *p, void *obj, Layout *plan) {
    int slot = p->objectStore.add(obj, true, false);
    if (slot < 0) luaL_error(L, "out of memory registering native object");
    auto *ud = static_cast<XZObject *>(lua_newuserdata(L, sizeof(XZObject)));
    ud->magic = XZ_OBJECT_MAGIC;
    ud->index = slot;
    ud->receiver = obj;
    ud->layout = plan;
    // Cache in xLua's weak-values cache table (same as xlua_pushcsobj).
    lua_rawgeti(L, LUA_REGISTRYINDEX, p->objectStore.cacheRef);
    lua_pushvalue(L, -2);
    lua_rawseti(L, -2, slot);
    lua_pop(L, 1);
    // Attach type metatable.
    lua_rawgeti(L, LUA_REGISTRYINDEX, plan->typeId);
    lua_setmetatable(L, -2);
}

// Call the single per-LuaEnv C# materializer callback by typeId.
// Never stash System.Type in bridgeBox[0] across lua_pushstring/lua_call because
// a Lua GC finalizer could reenter CollectNativeObject and clobber bridgeBox[0].
// C# resolves the type synchronously via xzlua_type_by_id(state, typeId) on entry.
static int callMaterialize(lua_State *L, XZLayouts *p, Layout *plan, MatOp op,
                           const char *member, int nresults) {
    if (!p->materializeRef)
        return luaL_error(L, "native type materialization unavailable");
    lua_rawgeti(L, LUA_REGISTRYINDEX, p->materializeRef);
    lua_pushinteger(L, plan->typeId);
    lua_pushinteger(L, static_cast<int>(op));
    if (member) lua_pushstring(L, member);
    else lua_pushnil(L);
    lua_call(L, 3, nresults);
    plan->materialized = true;
    return nresults;
}

static int xzlua_native_gc(lua_State *L) {
    XZObject *o = object(L, 1);
    auto *p = xzlua_store(G(L));
    if (o && p && p->objectStore.active) {
        const int id = o->index;
        if (id >= 0 && !p->objectStore.hasManagedCleanup(id)) {
#ifndef XZ_STANDARD
            if (o->receiver) zlua_ic_invalidate_if_in_jit(L);
#endif
            o->receiver = nullptr;
            o->layout = nullptr;
            o->index = -1;
            void *oldObj = nullptr;
            bool hadCleanup = false;
            if (p->objectStore.remove(id, oldObj, hadCleanup) && oldObj)
                p->objectStore.reverse.removeIf(oldObj, id);
            return 0;
        }
    }
    lua_pushvalue(L, lua_upvalueindex(1));
    lua_insert(L, 1);
    lua_call(L, lua_gettop(L) - 1, 0);
    return 0;
}

static int xzlua_native_tostring(lua_State *L) {
    lua_pushvalue(L, lua_upvalueindex(1));
    lua_insert(L, 1);
    lua_call(L, lua_gettop(L) - 1, 1);
    return 1;
}

extern "C" {
int xzlua_invoke_ctor(const void *method, void *self, void **error);
int xzlua_il2cpp_class_init(void (*classInit)(void *), void *klass, void **error);
void *xzlua_il2cpp_object_new(void *(*objectNew)(void *), void *klass, void **error);
}

static int xzlua_native_ctor(lua_State *L) {
    auto *plan = static_cast<Layout *>(lua_touserdata(L, lua_upvalueindex(1)));
    auto *p = xzlua_store(G(L));
    const int top = lua_gettop(L);
    if (plan && p && p->objectStore.active && top == 1 && plan->ctor && !L->hookmask) {
        const auto &api = runtime();
        void *error = nullptr;
        if (plan->hasCctor) {
            if (!api.classInit) return luaL_error(L, "IL2CPP class initializer unavailable for %s", plan->fullName.c_str());
            if (xzlua_il2cpp_class_init(api.classInit, plan->klass, &error))
                zlua_rt_raise_pending_exc(L, error);
            plan->hasCctor = false;
        }
        void *obj = xzlua_il2cpp_object_new(api.objectNew, plan->klass, &error);
        if (!obj) zlua_rt_raise_pending_exc(L, error);
        if (xzlua_invoke_ctor(plan->ctor, obj, &error))
            zlua_rt_raise_pending_exc(L, error);
        pushNativeObject(L, p, obj, plan);
        return 1;
    }
    if (!plan || !p) return luaL_error(L, "invalid constructor");
    // Materialize C# constructor closure (returns 1 function on stack) and invoke with all args.
    callMaterialize(L, p, plan, MatOp::Constructor, nullptr, 1);
    lua_insert(L, 1);
    lua_call(L, top, LUA_MULTRET);
    return lua_gettop(L);
}

static int xzlua_native_cls_index(lua_State *L) {
    auto *plan = static_cast<Layout *>(lua_touserdata(L, lua_upvalueindex(1)));
    auto *p = xzlua_store(G(L));
    if (!plan || !p) return 0;
    const char *key = lua_isstring(L, 2) ? lua_tostring(L, 2) : nullptr;
    if (key && std::strcmp(key, "UnderlyingSystemType") == 0) {
        callMaterialize(L, p, plan, MatOp::UnderlyingType, nullptr, 1);
        // Cache cls.UnderlyingSystemType = type so future typeof(T) is a rawget.
        lua_pushvalue(L, 2);
        lua_pushvalue(L, -2);
        lua_rawset(L, 1);
        return 1;
    }
    // Hydrate standard cls_indexer and replay lookup.
    callMaterialize(L, p, plan, MatOp::ClsIndex, nullptr, 1);
    if (lua_isfunction(L, -1)) {
        lua_pushvalue(L, 1);
        lua_pushvalue(L, 2);
        lua_call(L, 2, 1);
        return 1;
    }
    lua_pop(L, 1);
    return 0;
}

static int xzlua_native_cls_newindex(lua_State *L) {
    auto *plan = static_cast<Layout *>(lua_touserdata(L, lua_upvalueindex(1)));
    auto *p = xzlua_store(G(L));
    if (!plan || !p) return luaL_error(L, "invalid class write");
    callMaterialize(L, p, plan, MatOp::ClsNewIndex, nullptr, 1);
    if (lua_isfunction(L, -1)) {
        lua_pushvalue(L, 1);
        lua_pushvalue(L, 2);
        lua_pushvalue(L, 3);
        lua_call(L, 3, 0);
        return 0;
    }
    return luaL_error(L, "no static field %s", lua_tostring(L, 2));
}

#ifdef _MSC_VER
#pragma optimize("", on)
#endif
// Fast-path native action call installed after first successful call.
// Reads upvalues directly from CClosure without lua_to* API overhead.
// Upvalues: 1=method, 2=plan, 3=kind, 4=name, 5=seenFlag, 6=managedFallback
static int xzlua_native_action_fast(lua_State *L) {
    CClosure *cl = clCvalue(L->ci->func);
    if (!L->hookmask && cl->nupvalues >= 3 &&
        ttislightuserdata(&cl->upvalue[0]) &&
        ttislightuserdata(&cl->upvalue[1]) &&
        ttisinteger(&cl->upvalue[2])) {
        const void *method = pvalue(&cl->upvalue[0]);
        auto *plan = static_cast<Layout *>(pvalue(&cl->upvalue[1]));
        const int kind = static_cast<int>(ivalue(&cl->upvalue[2]));
        if (method && plan) {
            void *error = nullptr;
            int status = xzlua_invoke_action(L, kind, method, plan->klass, &error);
            if (status == ZLUA_TRAMP_OK) {
                if (auto *p = xzlua_store(G(L))) ++p->frameCalls;
                return 0;
            }
            if (status != ZLUA_TRAMP_MISS)
                zlua_rt_raise_pending_exc(L, error);
        }
    }
    return xzlua_native_action_call(L);
}

// Upvalues: 1=method, 2=plan, 3=kind, 4=name, 5=seenFlag, 6=managedFallback
static int xzlua_native_action_call(lua_State *L) {
    const void *method = lua_touserdata(L, lua_upvalueindex(1));
    auto *plan = static_cast<Layout *>(lua_touserdata(L, lua_upvalueindex(2)));
    const int kind = static_cast<int>(lua_tointeger(L, lua_upvalueindex(3)));
    if (!L->hookmask && method && plan) {
        void *error = nullptr;
        int status = xzlua_invoke_action(L, kind, method, plan->klass, &error);
        if (status == ZLUA_TRAMP_OK) {
            auto *p = xzlua_store(G(L));
            if (p) {
                ++p->frameCalls;
                if (lua_tointeger(L, lua_upvalueindex(5)) == 0) {
                    lua_pushinteger(L, 1);
                    lua_replace(L, lua_upvalueindex(5));
                    ++p->nativeTyped;
                }
            }
            if (ttisCclosure(L->ci->func)) {
                CClosure *cl = clCvalue(L->ci->func);
                cl->f = xzlua_native_action_fast;
#ifndef XZ_STANDARD
                auto *c = xzlua_bind_plan(L, cl);
                if (c && !c->xzMethod) attachFrame(L, c, kind, {plan->klass, method, nullptr});
#endif
            }
            return 0;
        }
        if (status != ZLUA_TRAMP_MISS)
            zlua_rt_raise_pending_exc(L, error);
    }
    // Pre-invocation miss (wrong arg count/type, nil, wrong receiver, or hook).
    const int nargs = lua_gettop(L);
    lua_pushvalue(L, lua_upvalueindex(6));
    if (lua_isnil(L, -1)) {
        lua_pop(L, 1);
        auto *p = xzlua_store(G(L));
        const char *name = lua_tostring(L, lua_upvalueindex(4));
        callMaterialize(L, p, plan, MatOp::Method, name, 1);
        lua_pushvalue(L, -1);
        lua_replace(L, lua_upvalueindex(6));
    }
    lua_insert(L, 1);
    lua_call(L, nargs, LUA_MULTRET);
    return lua_gettop(L);
}

// Upvalues: 1=plan, 2=fieldIndex, 3=write, 4=managedFallback
static int xzlua_native_field_call(lua_State *L) {
    auto *plan = static_cast<Layout *>(lua_touserdata(L, lua_upvalueindex(1)));
    const size_t idx = static_cast<size_t>(lua_tointeger(L, lua_upvalueindex(2)));
    const bool write = lua_tointeger(L, lua_upvalueindex(3)) != 0;
    const int nargs = lua_gettop(L);
    if (!L->hookmask && plan && idx < plan->fields.size() && nargs == (write ? 2 : 1)) {
        const Member &m = plan->fields[idx];
        if (!write || m.writable) {
            const auto *args = L->ci->func + 1;
            auto *self = static_cast<uint8_t *>(xzlua_receiver(args, plan->klass));
            if (self) {
                auto *address = self + m.offset;
                const auto elem = zlua_field_element(m.kind);
                auto *p = xzlua_store(G(L));
                if (write) {
                    bool ok = (elem == ZLUA_ELEM_NONE)
                        ? xzlua_store_text(L, self, address, args + 1)
                        : zlua_store_element(address, elem, 0, args + 1);
                    if (ok) { if (p) ++p->fields; return 0; }
                } else if (elem != ZLUA_ELEM_NONE) {
                    if (zlua_load_element(address, elem, 0, L->top)) {
                        ++L->top;
                        if (p) ++p->fields;
                        return 1;
                    }
                }
            }
        }
    }
    // Miss (readonly write, string read, wrong type, hook): materialize C# accessor.
    lua_pushvalue(L, lua_upvalueindex(4));
    if (lua_isnil(L, -1)) {
        lua_pop(L, 1);
        auto *p = xzlua_store(G(L));
        const char *fname = (plan && idx < plan->fields.size()) ? plan->fields[idx].name.c_str() : "";
        callMaterialize(L, p, plan, write ? MatOp::FieldSet : MatOp::FieldGet, fname, 1);
        lua_pushvalue(L, -1);
        lua_replace(L, lua_upvalueindex(4));
    }
    lua_insert(L, 1);
    lua_call(L, nargs, write ? 0 : 1);
    return write ? 0 : 1;
}

#ifdef _MSC_VER
#pragma optimize("s", on)
#endif
static int classifyNativeAction(const Metadata &api, const void *method) {
    const void *ret = api.methodReturnType(method);
    if (!ret || api.typeIsByRef(ret) || api.typeEnum(ret) != 0x01 /* VOID */) return 0;
    const uint32_t pc = api.methodParamCount(method);
    if (pc == 0) return NotifyEmpty;
    if (pc != 1) return 0;
    const void *param = api.methodParam(method, 0);
    if (!param || api.typeIsByRef(param)) return 0;
    // Reject Optional (0x0010) or Out (0x0002).
    if ((api.typeAttrs(param) & (0x0010u | 0x0002u)) != 0) return 0;
    switch (api.typeEnum(param)) {
    case 0x08: return Notify;       // I4
    case 0x0c: return NotifySingle; // R4
    case 0x0d: return NotifyDouble; // R8
    default: return 0;
    }
}

// Find a declared public instance method matching name (skipping any non-public
// overload that il2cpp_class_get_method_from_name(klass, name, -1) might hit first).
static void *findPublicDeclaredMethod(const Metadata &api, void *klass, const char *name,
                                      uint32_t requiredMask, uint32_t requiredValue, int exactParams) {
    void *iter = nullptr;
    while (void *m = api.classMethods(klass, &iter)) {
        if (api.declaring(m) != klass) continue;
        uint32_t impl = 0;
        const uint32_t flags = api.methodFlags(m, &impl);
        if ((flags & requiredMask) != requiredValue) continue;
        const char *mname = api.methodName(m);
        if (!mname || std::strcmp(mname, name) != 0) continue;
        if (exactParams >= 0 && static_cast<int>(api.methodParamCount(m)) != exactParams) continue;
        return m;
    }
    return nullptr;
}

// methods.__index: resolve declared method or event lazily on first access.
static int xzlua_native_method_index(lua_State *L) {
    if (!lua_isstring(L, 2)) return 0;
    auto *plan = static_cast<Layout *>(lua_touserdata(L, lua_upvalueindex(1)));
    auto *p = xzlua_store(G(L));
    if (!plan || !p) return 0;
    const char *name = lua_tostring(L, 2);
    const auto &api = runtime();
    // Public (6), non-Static (0x10), non-SpecialName (0x800), non-Virtual (0x40), non-generic.
    const uint32_t mask = 0x07u | 0x10u | 0x800u | 0x40u;
    void *m = findPublicDeclaredMethod(api, plan->klass, name, mask, 0x06u, -1);
    if (m && !api.methodIsGeneric(m)) {
        const void *entry = nullptr;
        std::memcpy(&entry, m, sizeof(entry));
        int kind = entry ? classifyNativeAction(api, m) : 0;
        if (kind) {
            lua_pushlightuserdata(L, m);
            lua_pushlightuserdata(L, plan);
            lua_pushinteger(L, kind);
            lua_pushvalue(L, 2);
            lua_pushinteger(L, 0);
            lua_pushnil(L);
            lua_pushcclosure(L, xzlua_native_action_call, 6);
        } else {
            callMaterialize(L, p, plan, MatOp::Method, name, 1);
        }
        // Cache in methods[name] so subsequent lookups are rawget hits.
        lua_pushvalue(L, 2);
        lua_pushvalue(L, -2);
        rawsetWatched(L, 1);
        return 1;
    }
    // Check if it is a declared public instance event (add_<name> exists on klass).
    std::string addName("add_");
    addName += name;
    const uint32_t evtMask = 0x07u | 0x10u | 0x40u | 0x800u;
    void *addM = findPublicDeclaredMethod(api, plan->klass, addName.c_str(), evtMask, 0x06u | 0x800u, 1);
    if (addM) {
        callMaterialize(L, p, plan, MatOp::Event, name, 1);
        lua_pushvalue(L, 2);
        lua_pushvalue(L, -2);
        rawsetWatched(L, 1);
        return 1;
    }
    return 0;
}

// getters.__index / setters.__index: create lazy field accessor only if needed.
static int xzlua_native_field_index(lua_State *L) {
    if (!lua_isstring(L, 2)) return 0;
    auto *plan = static_cast<Layout *>(lua_touserdata(L, lua_upvalueindex(1)));
    const int write = static_cast<int>(lua_tointeger(L, lua_upvalueindex(2)));
    if (!plan) return 0;
    size_t len = 0;
    const char *name = lua_tolstring(L, 2, &len);
    for (size_t i = 0; i < plan->fields.size(); ++i) {
        if (plan->fields[i].name.size() == len &&
            std::memcmp(plan->fields[i].name.data(), name, len) == 0) {
            lua_pushlightuserdata(L, plan);
            lua_pushinteger(L, static_cast<lua_Integer>(i));
            lua_pushinteger(L, write);
            lua_pushnil(L);
            lua_pushcclosure(L, xzlua_native_field_call, 4);
            lua_pushvalue(L, 2);
            lua_pushvalue(L, -2);
            rawsetWatched(L, 1);
            return 1;
        }
    }
    return 0;
}

// Set CS.<ns>.<name> = cls (cls is at top of Lua stack, pops nothing).
static bool installCSTable(lua_State *L, const char *fqn, size_t len, int clsIdx) {
    clsIdx = lua_absindex(L, clsIdx);
    lua_pushlstring(L, "xlua_csharp_namespace", 21);
    lua_rawget(L, LUA_REGISTRYINDEX);
    if (!lua_istable(L, -1)) { lua_pop(L, 1); return false; }
    size_t start = 0;
    for (size_t i = 0; i < len; ++i) {
        if (fqn[i] != '.') continue;
        lua_pushlstring(L, fqn + start, i - start);
        lua_rawget(L, -2);
        if (!lua_istable(L, -1)) {
            lua_pop(L, 1);
            lua_newtable(L);
            lua_pushlstring(L, fqn + start, i - start);
            lua_pushvalue(L, -2);
            lua_rawset(L, -4);
        }
        lua_remove(L, -2);
        start = i + 1;
    }
    lua_pushlstring(L, fqn + start, len - start);
    lua_pushvalue(L, clsIdx);
    lua_rawset(L, -3);
    lua_pop(L, 1);
    return true;
}

extern "C" {
void *xlua_tag();
int gen_obj_indexer(lua_State *);
int gen_obj_newindexer(lua_State *);
}

static bool tryRegisterNativeType(lua_State *L, XZLayouts *p, void *klass, const char *fqn, size_t len) {
    const auto &api = runtime();
    if (!api.nativeTypesReady() || !p->objectClass || !p->objectTypeRef ||
        !p->gcMetaRef || !p->toStringMetaRef || !p->materializeRef)
        return false;
    if (p->excludedClasses.find(reinterpret_cast<uintptr_t>(klass))) return false;

    const int cflags = api.classFlags(klass);
    // Public (1), non-Abstract (0x80), non-Interface (0x20), non-ValueType, non-Generic.
    if ((cflags & 0x07) != 0x01 || (cflags & (0x80 | 0x20)) != 0) return false;
    if (api.classIsValueType(klass) || api.classIsGeneric(klass) || api.classIsInflated(klass))
        return false;
    if (api.classParent(klass) != p->objectClass) return false;

    // Must have no nested types, no interfaces, no properties.
    void *iter = nullptr;
    if (api.classNestedTypes(klass, &iter) != nullptr) return false;
    iter = nullptr;
    if (api.classInterfaces(klass, &iter) != nullptr) return false;
    iter = nullptr;
    if (api.classProperties(klass, &iter) != nullptr) return false;

    // Scan methods: reject static, virtual, generic, operators, overloads, non-default ctors.
    std::vector<const char *> methodNames;
    std::vector<const char *> eventAdds;
    int ctorCount = 0;
    const void *defaultCtor = nullptr;
    bool hasCctor = false;
    iter = nullptr;
    while (void *m = api.classMethods(klass, &iter)) {
        uint32_t impl = 0;
        const uint32_t mflags = api.methodFlags(m, &impl);
        const char *mname = api.methodName(m);
        // ECMA-335: .cctor is always private + RTSpecialName, so detect it before the public filter.
        if ((mflags & 0x1000u) != 0 && mname && std::strcmp(mname, ".cctor") == 0) {
            hasCctor = true;
            continue;
        }
        if ((mflags & 0x07u) != 0x06u) continue; // non-public
        if (!mname || !*mname) return false;
        if ((mflags & 0x1000u) != 0) { // RTSpecialName
            if (std::strcmp(mname, ".ctor") == 0) {
                if (api.methodIsGeneric(m)) return false;
                ++ctorCount;
                if (api.methodParamCount(m) == 0) defaultCtor = m;
                continue;
            }
            return false;
        }
        if ((mflags & (0x40u | 0x10u)) != 0 || api.methodIsGeneric(m)) return false; // Virtual or Static or Generic
        if ((mflags & 0x0800u) != 0) { // SpecialName
            if (std::strncmp(mname, "add_", 4) == 0) { eventAdds.push_back(mname + 4); continue; }
            if (std::strncmp(mname, "remove_", 7) == 0) continue;
            return false;
        }
        if (std::strncmp(mname, "add_", 4) == 0 || std::strncmp(mname, "remove_", 7) == 0 ||
            std::strncmp(mname, "op_", 3) == 0)
            return false;
        for (const char *prev : methodNames)
            if (std::strcmp(prev, mname) == 0) return false; // overloaded
        methodNames.push_back(mname);
    }
    if (ctorCount > 1 || (ctorCount == 1 && !defaultCtor)) return false;
    if (defaultCtor) {
        const void *entry = nullptr;
        std::memcpy(&entry, defaultCtor, sizeof(entry));
        if (!entry) return false;
    }

    // Validate events match add_/remove_ and do not collide with methods.
    size_t evtCount = 0;
    iter = nullptr;
    while (api.classEvents(klass, &iter) != nullptr) ++evtCount;
    if (evtCount != eventAdds.size()) return false;
    for (const char *ename : eventAdds) {
        for (const char *mn : methodNames)
            if (std::strcmp(mn, ename) == 0) return false;
        std::string rem("remove_");
        rem += ename;
        if (!api.classMethodFromName(klass, rem.c_str(), 1)) return false;
    }

    // Scan fields: only public instance primitive/string fields.
    std::vector<Member> fields;
    const size_t instSize = static_cast<size_t>(api.instanceSize(klass));
    iter = nullptr;
    while (void *f = api.classFields(klass, &iter)) {
        const int fflags = api.flags(f);
        if ((fflags & 0x07) != 0x06) continue; // non-public
        if ((fflags & (0x10 | 0x40 | 0x200)) != 0) return false; // Static | Literal | SpecialName
        if (api.parent(f) != klass) continue;
        const char *fname = api.fieldName(f);
        if (!fname || !*fname) return false;
        for (const char *mn : methodNames) if (std::strcmp(mn, fname) == 0) return false;
        for (const char *en : eventAdds) if (std::strcmp(en, fname) == 0) return false;
        const void *ftype = api.fieldType(f);
        if (!ftype || api.typeIsByRef(ftype)) return false;
        uint8_t kind = 0;
        size_t width = 0;
        switch (api.typeEnum(ftype)) {
        case 0x08: kind = ZLUA_IC_OBJ_FIELD_I32; width = 4; break;
        case 0x0a: kind = ZLUA_IC_OBJ_FIELD_I64; width = 8; break;
        case 0x02: kind = ZLUA_IC_OBJ_FIELD_BOOL; width = 1; break;
        case 0x0c: kind = ZLUA_IC_OBJ_FIELD_F32; width = 4; break;
        case 0x0d: kind = ZLUA_IC_OBJ_FIELD_F64; width = 8; break;
        case 0x0e: kind = ZLUA_IC_OBJ_FIELD_STRING; width = sizeof(void *); break;
        default: return false;
        }
        const size_t off = api.offset(f);
        if (off >= INT32_MAX || off < sizeof(void *) * 2 || off + width > instSize) return false;
        bool writable = (fflags & 0x0020) == 0; // !InitOnly
        if (kind == ZLUA_IC_OBJ_FIELD_STRING && !api.store) writable = false;
        fields.push_back({fname, static_cast<unsigned>(off), kind, false, writable});
    }

    // All eligibility checks passed! Create Layout + xLua metatable/class tables in Lua.
    auto *plan = new(std::nothrow) Layout{G(L), klass, nullptr, nullptr};
    if (!plan) return false;
    plan->nativeType = true;
    plan->ctor = defaultCtor;
    plan->hasCctor = hasCctor;
    plan->fullName.assign(fqn, len);
    plan->fields = std::move(fields);
    try { p->types.push_back(plan); }
    catch (...) { delete plan; return false; }

    lua_checkstack(L, 16);
    const int savedTop = lua_gettop(L);

    // 1. Create metatable registered under fqn in LUA_REGISTRYINDEX.
    // Abort cleanly if another type already registered the same FQN (cross-assembly collision).
    if (!luaL_newmetatable(L, plan->fullName.c_str())) {
        lua_settop(L, savedTop);
        p->types.pop_back();
        delete plan;
        return false;
    }
    const int mtIdx = lua_gettop(L);
    plan->mt = table(L, mtIdx);

    lua_pushlightuserdata(L, xlua_tag());
    lua_pushnumber(L, 1);
    lua_rawset(L, mtIdx);

    lua_pushvalue(L, mtIdx);
    const int typeId = luaL_ref(L, LUA_REGISTRYINDEX);
    plan->typeId = typeId;
    lua_pushnumber(L, typeId);
    lua_rawseti(L, mtIdx, 1);

    // __gc -> xzlua_native_gc(upvalue 1 = GcMeta)
    lua_pushlstring(L, "__gc", 4);
    lua_rawgeti(L, LUA_REGISTRYINDEX, p->gcMetaRef);
    lua_pushcclosure(L, xzlua_native_gc, 1);
    lua_rawset(L, mtIdx);

    // __tostring -> xzlua_native_tostring(upvalue 1 = ToStringMeta)
    lua_pushlstring(L, "__tostring", 10);
    lua_rawgeti(L, LUA_REGISTRYINDEX, p->toStringMetaRef);
    lua_pushcclosure(L, xzlua_native_tostring, 1);
    lua_rawset(L, mtIdx);

    // Create empty lazy methods/getters/setters tables with tiny C __index metatables.
    lua_createtable(L, 0, 0); // methods
    const int methodsIdx = lua_gettop(L);
    plan->methodsTable = table(L, methodsIdx);
    lua_createtable(L, 0, 1);
    lua_pushlightuserdata(L, plan);
    lua_pushcclosure(L, xzlua_native_method_index, 1);
    lua_setfield(L, -2, "__index");
    lua_setmetatable(L, methodsIdx);

    lua_createtable(L, 0, 0); // getters
    const int gettersIdx = lua_gettop(L);
    plan->gettersTable = table(L, gettersIdx);
    if (!plan->fields.empty()) {
        lua_createtable(L, 0, 1);
        lua_pushlightuserdata(L, plan);
        lua_pushinteger(L, 0);
        lua_pushcclosure(L, xzlua_native_field_index, 2);
        lua_setfield(L, -2, "__index");
        lua_setmetatable(L, gettersIdx);
    }

    lua_createtable(L, 0, 0); // setters
    const int settersIdx = lua_gettop(L);
    plan->settersTable = table(L, settersIdx);
    if (!plan->fields.empty()) {
        lua_createtable(L, 0, 1);
        lua_pushlightuserdata(L, plan);
        lua_pushinteger(L, 1);
        lua_pushcclosure(L, xzlua_native_field_index, 2);
        lua_setfield(L, -2, "__index");
        lua_setmetatable(L, settersIdx);
    }

    // mt.__index = obj_indexer(methods, getters, nil, System.Object, LuaIndexs, nil)
    lua_pushlstring(L, "__index", 7);
    lua_pushvalue(L, methodsIdx);
    lua_pushvalue(L, gettersIdx);
    lua_pushnil(L);
    lua_rawgeti(L, LUA_REGISTRYINDEX, p->objectTypeRef);
    lua_pushlstring(L, "LuaIndexs", 9);
    lua_rawget(L, LUA_REGISTRYINDEX);
    lua_pushnil(L);
    gen_obj_indexer(L);
    lua_rawset(L, mtIdx);

    // mt.__newindex = obj_newindexer(setters, nil, System.Object, LuaNewIndexs, nil)
    lua_pushlstring(L, "__newindex", 10);
    lua_pushvalue(L, settersIdx);
    lua_pushnil(L);
    lua_rawgeti(L, LUA_REGISTRYINDEX, p->objectTypeRef);
    lua_pushlstring(L, "LuaNewIndexs", 12);
    lua_rawget(L, LUA_REGISTRYINDEX);
    lua_pushnil(L);
    gen_obj_newindexer(L);
    lua_rawset(L, mtIdx);

    // 2. Create class table (cls) and cls_meta.
    lua_createtable(L, 0, 0);
    const int clsIdx = lua_gettop(L);
    plan->type = table(L, clsIdx);

    lua_createtable(L, 0, 3);
    const int clsMetaIdx = lua_gettop(L);
    plan->clsMeta = table(L, clsMetaIdx);

    lua_pushlstring(L, "__call", 6);
    lua_pushlightuserdata(L, plan);
    lua_pushcclosure(L, xzlua_native_ctor, 1);
    lua_rawset(L, clsMetaIdx);

    lua_pushlstring(L, "__index", 7);
    lua_pushlightuserdata(L, plan);
    lua_pushcclosure(L, xzlua_native_cls_index, 1);
    lua_rawset(L, clsMetaIdx);

    lua_pushlstring(L, "__newindex", 10);
    lua_pushlightuserdata(L, plan);
    lua_pushcclosure(L, xzlua_native_cls_newindex, 1);
    lua_rawset(L, clsMetaIdx);

    lua_pushvalue(L, clsMetaIdx);
    lua_setmetatable(L, clsIdx);

    // Install CS.<ns>.<name> = cls.
    installCSTable(L, fqn, len, clsIdx);

    // Connect Layout IC hooks (same as xzlua_publish_class).
    plan->read = binding(L, plan->mt, TM_INDEX);
    plan->write = binding(L, plan->mt, TM_NEWINDEX);
#ifndef XZ_STANDARD
    if (watch(plan->mt)) {
        dependency(L, plan->mt, TM_INDEX, 0);
        dependency(L, plan->mt, TM_INDEX, 1);
        dependency(L, plan->mt, TM_NEWINDEX, 0);
        const auto *mv = zlua_index2value(L, methodsIdx);
        setobj(L, &plan->mt->zlua_index, mv);
        luaC_barrierback(L, plan->mt, mv);
    }
#endif

    p->classToLayout.set(reinterpret_cast<uintptr_t>(klass), plan);
    p->typeIdToLayout.set(static_cast<uintptr_t>(typeId) + 1, plan);

    lua_settop(L, savedTop);
    return true;
}

static int xzlua_native_import_type(lua_State *L) {
    auto *p = xzlua_store(G(L));
    if (!L->hookmask && p && p->typesReady && p->objectStore.active && lua_type(L, 1) == LUA_TSTRING) {
        size_t len = 0;
        const char *fqn = lua_tolstring(L, 1, &len);
        if (fqn && len > 0 && !hasSpecialTypeChar(fqn, len)) {
            void *klass = findClassByFqn(p, fqn, len);
            if (!klass) {
                lua_pushnil(L);
                return 1;
            }
            auto *existing = static_cast<Layout *>(p->classToLayout.find(reinterpret_cast<uintptr_t>(klass)));
            if (existing && existing->nativeType) {
                lua_pushboolean(L, 1);
                return 1;
            }
            if (!existing && tryRegisterNativeType(L, p, klass, fqn, len)) {
                lua_pushboolean(L, 1);
                return 1;
            }
        }
    }
    // Fallback to original C# StaticLuaCallbacks.ImportType.
    lua_rawgeti(L, LUA_REGISTRYINDEX, p ? p->importTypeRef : LUA_NOREF);
    lua_insert(L, 1);
    lua_call(L, lua_gettop(L) - 1, 1);
    return 1;
}
#ifdef _MSC_VER
#pragma optimize("", on)
#endif

} // namespace

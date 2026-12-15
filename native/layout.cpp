// Win64 xLua adapter. Only metadata from the current Unity runtime may describe
// fields. IC reads/writes and JIT guards are shared with the VM interpreter.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <cstring>
#include <new>
#include <string>
#include <vector>
#include <cstring>
#include <type_traits>
#include "bridge.h"
#define ZLUA_VM_FORCEINLINE __forceinline
#include "elements.h"
#include <deque>

TValue *zlua_index2value(lua_State *, int);
static_assert(XZ_OBJECT_MAGIC == ZLUA_UD_OBJ_MAGIC && sizeof(void*) == 8);
static_assert(sizeof(XZObject) == offsetof(XZObject, receiver) + 2 * sizeof(void*));

namespace {
struct Metadata {
    HMODULE module = GetModuleHandleW(L"GameAssembly.dll");
    template<class F> F resolve(const char *name) {
        return module ? reinterpret_cast<F>(GetProcAddress(module, name)) : nullptr;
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

    bool available() const {
        return handle && type && klass && field && parent && flags && offset && instanceSize &&
               length && header && elementSize && length() + sizeof(uintptr_t) <= header();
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
    static const bool configured = [] {
        // The xLua packed-struct header is not a ZLua by-value header.
        zlua_ic_set_runtime_layout(offsetof(XZObject,receiver), 0, 0,
            api.available() ? api.length() : 0, api.available() ? api.header() : 0);
        return true;
    }();
    (void)configured;
    return api;
}

struct Member {
    std::string name;
    unsigned offset;
    uint8_t kind;
    bool shared, writable;
};
struct Layout {
    global_State *owner;
    void *klass;
    Table *mt, *type;
    const CClosure *read = nullptr, *write = nullptr;
    std::vector<Member> fields;
    ZLuaICSlot index{};
#ifdef XZ_STANDARD
    XZRecord *element = nullptr;
    const void *getIndex = nullptr, *setIndex = nullptr;
#endif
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
    source->zlua_ic_cached |= ZLUA_WATCH_SOURCE | ZLUA_WATCH_MUTATION;
    sethvalue(L,&source->zlua_newindex,owner);
    luaC_barrierback(L,source,&source->zlua_newindex);
}

#endif

XZObject *object(lua_State *L, int index) {
    const TValue *v = zlua_index2value(L,index);
    if (!ttisfulluserdata(v) || uvalue(v)->len != sizeof(XZObject)) return nullptr;
    auto *o = reinterpret_cast<XZObject *>(getudatamem(uvalue(v)));
    return o->magic == XZ_OBJECT_MAGIC ? o : nullptr;
}
}

struct XZLayouts {
    std::vector<Layout*> types;
#ifdef XZ_STANDARD
    const void *fieldText[64]{};
    std::deque<XZBound> slots;  // stable addresses during reentrant registration
#endif
    Table *vectorClass[2]{};
    Table *vectorMeta[2]{};
    const CClosure *ctor[2]{};
    int tags[2]{};
    uint64_t fields = 0, indices = 0, vectorOps = 0, constructors = 0, methods = 0;
    uint64_t packedReads = 0, packedCollections = 0;
    XZTextCache strings;
    std::deque<XZRecord> records;
    std::deque<XZFrame> frames;
    uint64_t frameCalls = 0, recordCalls = 0, packedBuffers = 0, eventCalls = 0, compiledEvents = 0;
    ~XZLayouts() {
        for (auto &s : strings.entries) if (s.root) runtime().release(s.root);
        for (auto *p : types) delete p;
    }
};

static XZLayouts *layouts(lua_State *L) {
    auto *&p = xzlua_store(G(L));
    if (!p) p = new(std::nothrow) XZLayouts;
    return p;
}

void xzlua_close_layouts(global_State *g) {
    delete xzlua_store(g);
    xzlua_store(g) = nullptr;
}

extern "C" {
#ifdef XZ_STANDARD
void xzlua_state_open(lua_State *L) { xzlua_store(G(L)) = nullptr; }
void xzlua_state_close(lua_State *L) { xzlua_close_layouts(G(L)); }
#endif
void xzlua_sweep_text(global_State *g) {
    if (auto *p = xzlua_store(g))
        for (auto &slot : p->strings.entries)
            if (slot.key && iswhite(slot.key)) slot.key = nullptr;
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
    if (size > 256 || memchr(getstr(s),0,size)) return 0;
    // Leave malformed input to xLua's configured decoder. The native
    // constructor is used only on a complete, validated UTF-8 sequence.
    return !size || MultiByteToWideChar(CP_UTF8,MB_ERR_INVALID_CHARS,getstr(s),(int)size,nullptr,0) > 0;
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

LUA_API int xzlua_inline_vectors() { return ZLUA_VM_INLINE_VEC; }

LUA_API uint64_t xzlua_layout_count(lua_State *L, int kind) {
    const auto *p = xzlua_store(G(L));
    return !p ? 0 : kind == 0 ? p->fields : kind == 1 ? p->indices :
           kind == 2 ? p->vectorOps : kind == 3 ? p->constructors : kind == 4 ? p->methods :
           kind == 5 ? p->packedReads : kind == 6 ? p->packedCollections :
           kind == 7 ? p->strings.hits : kind == 8 ? p->frameCalls : kind == 9 ? p->recordCalls : kind == 10 ? p->packedBuffers : kind == 11 ? p->eventCalls : kind == 12 ? p->compiledEvents : 0;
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
    auto *plan = new(std::nothrow) Layout{G(L),klass,table(L,mt),table(L,cls)};
    if (!plan) return nullptr;
    try { all->types.push_back(plan); }
    catch (...) { delete plan; return nullptr; }
    return plan;
}

LUA_API int xzlua_keep_text(lua_State *L, uint32_t handle) {
    auto *text = runtime().target(handle);
    if (!text || !ttisshrstring(L->top-1)) return -1;
    int slot = (int)zlua_cs_str_slot(text);
#ifdef XZ_STANDARD
    auto *p = xzlua_store(G(L));
    if (!p) return -1;
    // Registry lookup keeps the string alive without a borrowed TString.
    lua_pushvalue(L,-1);
    lua_rawsetp(L,LUA_REGISTRYINDEX,&p->fieldText[slot]);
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
    if (p->mt && methods && table(L,methods)) {
        // GetTypeId still has to install __pairs and the type id. Seal at
        // first attachment, after verifying both original dispatch closures.
        p->read = binding(L,p->mt,TM_INDEX);
        p->write = binding(L,p->mt,TM_NEWINDEX);
#ifndef XZ_STANDARD
        dependency(L,p->mt,TM_INDEX,0);
        dependency(L,p->mt,TM_INDEX,1);
        dependency(L,p->mt,TM_NEWINDEX,0);
        const auto *v = zlua_index2value(L,methods);
        setobj(L,&p->mt->zlua_index,v);
        luaC_barrierback(L,p->mt,v);
#endif
    }
#ifdef XZ_STANDARD
    publishAccessors(L,p);
#else
    for (const auto &m : p->fields)
        if (m.shared && watch(p->type->metatable)) {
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
#ifdef XZ_STANDARD
    if (!p->read) {
        p->read = binding(L,mt,TM_INDEX);
        p->write = binding(L,mt,TM_NEWINDEX);
        publishAccessors(L,p);
    }
#endif
    p->mt = mt;
    o->layout = p;
    o->receiver = receiver;
}

LUA_API void xzlua_detach(lua_State *L, int index, int finalizing) {
    XZObject *o = object(L,index);
    if (!o) return;
#ifndef XZ_STANDARD
    if (o->receiver) zlua_ic_invalidate_if_in_jit(L);
#endif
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
static ZLUA_VM_FORCEINLINE bool packedAccess(lua_State *L, const CClosure *fn, const TValue *arg, const TValue *input) {
    if (!ttisfulluserdata(arg)) return false;
    auto *ud = uvalue(arg);
    ZLuaICSlot field;
    if (!packedField(fn,ud->metatable,&field,input != nullptr) || ud->len != 8ull+field.u32B) return false;
    auto *bytes = reinterpret_cast<uint8_t *>(getudatamem(ud));
    if (!xzlua_is_packed(bytes,ud->len)) return false;
    auto *address = bytes+8+field.u32A;
    const auto kind = zlua_field_element(field.kind);
    if (input) return zlua_store_element(address,kind,0,input);
    if (!zlua_load_element(address,kind,0,L->top)) return false;
    ++L->top;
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
    if (!all) return 0;
    const Layout *plan = nullptr;
    if (shared) {
        if (writing || integer) return 0;
        const Table *cls = static_cast<const Table *>(tablePtr);
        if (!cls->metatable || !(cls->metatable->zlua_ic_cached & ZLUA_WATCH_XLUA)) return 0;
        for (auto *p : all->types)
            if (p->type == cls) { plan = p; break; }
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
    if (!shared && !writing && ttistable(&plan->mt->zlua_index)) {
        auto *methods = hvalue(&plan->mt->zlua_index);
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
    if (!p || dims < 2 || dims > 3) return 0;
    int i = dims - 2;
    if (!p->vectorClass[i]) return 0;
    const TValue *mt = luaH_getint(hvalue(&G(L)->l_registry),ref);
    if (!ttistable(mt) || !watch(hvalue(mt))) return 0;
    p->vectorMeta[i] = hvalue(mt);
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
    if (!index) {
        if (tag == p->tags[1]) zlua_push_zvec3(L,tag,x,y,z);
        else zlua_push_zvec2(L,tag,x,y);
    } else {
        TValue *v = zlua_index2value(L,index);
        if (rttype(v) != tag) return 0;
        v->value_.v2.x = x;
        v->value_.v2.y = y;
        if (tag == p->tags[1]) v->z_ = z;
    }
    ++p->vectorOps;
    return 1;
}

int xzlua_constructor_ic(lua_State *L, const void *fn, int n, const void *raw, ZLuaICSlot *slot) {
    XZLayouts *p = xzlua_store(G(L));
    const auto *args = static_cast<const TValue *>(raw);
    if (!p || !p->tags[1] || p->ctor[1] != fn || !raw || n != 4 ||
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
    else if (kind >= ConstructRecord) ++p->recordCalls;
    else ++p->frameCalls;
}

LUA_API XZRecord *xzlua_record(lua_State *L, uint32_t type, const char *a, const char *b, const char *c) {
    const auto &api = runtime();
    if (!api.available() || !api.valueSize || !a || !b || !c) return nullptr;
    void *t = api.target(type);
    void *klass = t ? api.type(t) : nullptr;
    uint32_t align = 0;
    if (!klass || api.valueSize(klass,&align) != 12 || align != alignof(float)) return nullptr;
    const char *names[] = {a,b,c};
    for (unsigned i = 0; i < 3; ++i)
        if (api.member(klass,names[i],false,4) != sizeof(void*)*2+i*4) return nullptr;
    auto *p = layouts(L);
    if (!p) return nullptr;
    try { p->records.push_back({G(L),klass}); }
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
    if (!closure || closure->xzInvoke || kind < Notify || kind > IntegerOrText) return 0;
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

static const void *resolveMethod(int handle) {
    const auto &api = runtime();
    if (!api.available() || !api.method || !api.declaring) return nullptr;
    auto *reflection = api.target(handle);
    auto *method = reflection ? api.method(reflection) : nullptr;
    const void *entry = nullptr;
    if (method) memcpy(&entry,method,sizeof(entry));
    return entry ? method : nullptr;
}

LUA_API void xzlua_bind_event(lua_State *L, int slot, unsigned offset, int handle) {
    if (slot < 0 || offset > 1 || L->top <= L->ci->func+1 || !ttisCclosure(L->top-1)) return;
    auto *c = xzlua_bound(L,clCvalue(L->top-1),true);
    if (!c || c->xzSlot >= 0 || xzlua_source(c)->nupvalues != 3) return;
    const auto *method = resolveMethod(handle);
    if (method && layouts(L) && attachFrame(L,c,EventAccess,{nullptr,method,nullptr,offset}))
        c->xzSlot = slot;
}

LUA_API void xzlua_record_field(lua_State *L, Layout *p, XZRecord *record, const char *name) {
    if (!p || p->owner != G(L) || !name || !ttisCclosure(L->top-1)) return;
    auto offset = runtime().member(p->klass,name,false,12);
    if (offset != UINT32_MAX)
        attachFrame(L,xzlua_bound(L,clCvalue(L->top-1),true),ReadRecord,{p->klass,nullptr,record,offset});
}

// Validate the same concrete input shape on first exposure and on IC fill.
// The interpreter and generated code enforce tags, ranges and classes on hits.
static bool callShape(lua_State *L, int kind, const void *owner, int n, const TValue *args,
                      ZLuaICSlot *slot) {
    const auto integer = [](const TValue *v) {
        return ttisinteger(v) && ivalue(v) >= INT32_MIN && ivalue(v) <= INT32_MAX;
    };
    if (kind == ZLUA_IC_CALL_STATIC_I4_I4_R4)
        return n == 2 && integer(args) && integer(args+1);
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
    case ZLUA_IC_CALL_INST_I4_R4: return integer(args+1);
    case ZLUA_IC_CALL_INST_I4_I4_R4: return integer(args+1) && integer(args+2);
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

LUA_API int xzlua_learn(lua_State *L, int id, int handle, int signature, int n, XZRecord *record) {
    const auto &api = runtime();
    auto *func = L->ci->func;
    if (!ttisCclosure(func) ||
        L->top - func <= n || n < 1 || n > 4) return 0;
    auto *c = xzlua_bound(L,clCvalue(func),false);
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

#ifdef XZ_STANDARD
#include "standard_dispatch.inl"
#endif

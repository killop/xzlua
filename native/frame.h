#pragma once

// Match NativeSignature in Layout.cs. The C frame remains live for callbacks,
// multiple returns and userdata allocation, in both VM configurations.
enum XZFrameKind {
    Notify = XZ_FRAME_CALL, IntOut, GetVector, SetVector, ConstructRecord,
    CombineRecords, TransformRecord, ReadRecord, EventAccess, TextInteger, IntegerOrText, SelectedRoute,
    NotifySingle, NotifyDouble, NotifyEmpty
};

static inline int xzlua_event_sign(const TValue *v) {
    if (!ttisshrstring(v) || tsvalue(v)->shrlen != 1) return 0;
    char op = getstr(tsvalue(v))[0];
    return op == '+' ? 1 : op == '-' ? -1 : 0;
}

struct XZVector { float x, y, z; };
struct XZPod12 { int32_t a, b, c; };

enum XZRecordAbi : uint8_t {
    XZ_ABI_POD12 = 0,
    XZ_ABI_FLOAT3 = 1
};

struct XZRecord {
    global_State *owner;
    void *klass;
    Table *mt = nullptr;
    int ref = 0;
    uint8_t abi = XZ_ABI_POD12;
};

extern "C" int xzlua_probe_invoke(const void *addMethod, const void *vecMethod,
                                  const void *pod12Method, const void *throwMethod,
                                  void *sentinelObj, uint32_t *outMask);
extern "C" int xzlua_has_il2cpp_pcall();

// A route contains the winner chosen by the common binder, keyed by
// exact Lua arity and tag class. It has no scoring or conversion fallback.
struct XZRoute {
    const XZRoute *next;
    const void *owner, *method;
    void *element;
    int count, arity, fallback;
};

inline bool xzlua_i32(const TValue *v) {
    return ttisinteger(v) && ivalue(v) >= INT32_MIN && ivalue(v) <= INT32_MAX;
}

inline bool xzlua_route_args(const TValue *args, int n, bool text) {
    if (text && (n < 3 || !ttisstring(args+1))) return false;
    for (int i = text ? 2 : 1; i < n; ++i)
        if (!xzlua_i32(args+i)) return false;
    return true;
}

extern "C" void *xzlua_argument_array(void *, const TValue *, int);


extern "C" int xzlua_invoke_action(lua_State *, int, const void *, const void *, void **);

struct XZFrame {
    const void *owner, *method;
    XZRecord *record;
    unsigned offset = 0;
    const void *textMethod = nullptr;
};

// Both collectors retire weak keys in the atomic phase. Handles belong to
// the environment, with bounded eviction even for streams of unique keys.
struct XZTextCache {
    struct Slot {
        const TString *key = nullptr;
        void *value = nullptr;
        uint32_t root = 0;
    };
    static constexpr int Ways = 4, SetBits = 7, Sets = 1 << SetBits;
    Slot entries[Sets*Ways];
    uint64_t hits = 0;

    // Two choices keep small working sets from evicting each other
    // solely because the Lua allocator happened to align their addresses.
    // Both buckets stay inside the original fixed budget.
    static unsigned hash(const TString *s) {
        return uint32_t(uintptr_t(s) >> 3) * 2654435761u;
    }
    Slot *bucket(unsigned h) {
        return entries + ((h >> (32-SetBits)) * Ways);
    }
    static unsigned alternate(unsigned h) {
        return h ^ (((h >> 12) | 1u) << (32-SetBits));
    }
    Slot &victim(const TString *s) {
        unsigned h = hash(s);
        Slot *first = bucket(h), *second = bucket(alternate(h));
        for (int i=0; i<Ways; ++i) {
            if (!first[i].key) return first[i];
            if (!second[i].key) return second[i];
        }
        Slot old = first[Ways-1];
        for (int i=Ways-1; i>0; --i) first[i] = first[i-1];
        first[0] = old;
        return first[0];
    }
    void *find(const Slot *slots, const TString *s) {
        for (int i=0; i<Ways; ++i)
            if (slots[i].key == s) {
                ++hits;
                return slots[i].value;
            }
        return nullptr;
    }
    void *lookup(const TString *s) {
        unsigned h = hash(s);
        if (void *v = find(bucket(h),s)) return v;
        return find(bucket(alternate(h)),s);
    }
};

extern "C" void *xzlua_read_argument(lua_State *, const TValue *);
extern "C" bool xzlua_store_text(lua_State *, uint8_t *, uint8_t *, const TValue *);
extern "C" void *xzlua_text_arg(const void *, const TString *);

static inline XZTextCache &xzlua_text_cache(const void *context) {
    return *static_cast<XZTextCache *>(const_cast<void *>(context));
}

extern "C" void *xzlua_receiver(const TValue *, const void *);
extern "C" int xzlua_vector_id(lua_State *);
extern "C" void xzlua_compiled_event(lua_State *);
extern "C" void xzlua_frame_hit(lua_State *, int);
extern "C" void *xlua_pushstruct(lua_State *, unsigned int, int);

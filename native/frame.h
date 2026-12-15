#pragma once

// Match NativeSignature in Layout.cs. The C frame remains live for callbacks,
// multiple returns and userdata allocation, in both VM configurations.
enum XZFrameKind {
    Notify = XZ_FRAME_CALL, IntOut, GetVector, SetVector, ConstructRecord,
    CombineRecords, TransformRecord, ReadRecord, EventAccess, TextInteger, IntegerOrText
};

static inline int xzlua_event_sign(const TValue *v) {
    if (!ttisshrstring(v) || tsvalue(v)->shrlen != 1) return 0;
    char op = getstr(tsvalue(v))[0];
    return op == '+' ? 1 : op == '-' ? -1 : 0;
}

struct XZVector { float x, y, z; };

struct XZRecord {
    global_State *owner;
    void *klass;
    Table *mt = nullptr;
    int ref = 0;
};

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

    Slot *bucket(const TString *s) {
        // Lua computes a long string's hash lazily. Its address stays stable
        // while live, even if a subsequent table operation changes s->hash.
        uint32_t hash = uint32_t(uintptr_t(s) >> 3) * 2654435761u;
        return entries + ((hash >> (32-SetBits)) * Ways);
    }
    Slot &victim(const TString *s) {
        Slot *slots = bucket(s);
        int i = 0;
        while (i < Ways-1 && slots[i].key) ++i;
        Slot old = slots[i];
        while (i > 0) { slots[i] = slots[i-1]; --i; }
        slots[0] = old;
        return slots[0];
    }
    void *lookup(const TString *s) {
        const auto *slots = bucket(s);
        for (int i = 0; i < Ways; ++i)
            if (slots[i].key == s) {
                ++hits;
                return slots[i].value;
            }
        return nullptr;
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

#pragma once

// Match NativeSignature in Layout.cs. The C frame remains live for callbacks,
// multiple returns and userdata allocation, in both VM configurations.
enum XZFrameKind {
    Notify = XZ_FRAME_CALL, IntOut, GetVector, SetVector, ConstructRecord,
    CombineRecords, TransformRecord, ReadRecord, EventAccess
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
};

// The Lua sweep clears weak keys. The owning layout releases each CLR
// handle on eviction or state close. Only validated short keys enter here.
struct XZTextCache {
    struct Slot {
        uint32_t root = 0;
        void *value = nullptr;
#ifdef XZ_STANDARD
        // Stock Lua has no weak string sweep hook. Retain the short bytes,
        // never a borrowed TString pointer across a collection.
        unsigned char size = 0;
        char bytes[LUAI_MAXSHORTLEN];
        bool matches(const TString *s) const {
            return value && size == s->shrlen && !memcmp(bytes,getstr(s),size);
        }
        void remember(const TString *s) {
            size = s->shrlen;
            memcpy(bytes,getstr(s),size);
        }
#else
        const TString *key = nullptr;
        bool matches(const TString *s) const { return key == s; }
        void remember(const TString *s) { key = s; }
#endif
    } entries[64];
    uint64_t hits = 0;

    Slot &slot(const TString *text) { return entries[text->hash & 63]; }
    void *lookup(const TString *text) {
        const auto &s = slot(text);
        if (!s.matches(text)) return nullptr;
        ++hits;
        return s.value;
    }
};

static inline XZTextCache &xzlua_text_cache(const void *context) {
    return *static_cast<XZTextCache *>(const_cast<void *>(context));
}

extern "C" void *xzlua_receiver(const TValue *, const void *);
extern "C" int xzlua_vector_id(lua_State *);
extern "C" void xzlua_compiled_event(lua_State *);
extern "C" void xzlua_frame_hit(lua_State *, int);
extern "C" void *xlua_pushstruct(lua_State *, unsigned int, int);

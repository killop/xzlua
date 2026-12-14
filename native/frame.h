#pragma once

// Match NativeSignature in Layout.cs. The C frame remains live for callbacks,
// multiple returns and userdata allocation, in both VM configurations.
enum XZFrameKind {
    Notify = XZ_FRAME_CALL, IntOut, GetVector, SetVector, ConstructRecord,
    CombineRecords, TransformRecord, ReadRecord
};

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

extern "C" void *xzlua_receiver(const TValue *, const void *);
extern "C" int xzlua_vector_id(lua_State *);
extern "C" void xzlua_frame_hit(lua_State *, int);
extern "C" void *xlua_pushstruct(lua_State *, unsigned int, int);

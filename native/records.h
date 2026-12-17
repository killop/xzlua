#pragma once
#include "packed.h"

// xLua CopyByValue buffers have an eight-byte header. Require the exact
// serializer metatable, even for two records with identical physical layout.
static bool unpack(const TValue *v, const XZRecord *record, XZVector *value) {
    if (!record || !ttisfulluserdata(v) || uvalue(v)->metatable != record->mt ||
        uvalue(v)->len != 8 + sizeof(XZVector)) return false;
    auto *data = getudatamem(uvalue(v));
    if (!xzlua_is_packed(data,uvalue(v)->len)) return false;
    memcpy(value,data+8,sizeof(XZVector));
    return true;
}

static bool ready(lua_State *L, const XZRecord *record) {
    if (!record) return false;
    const auto *mt = luaH_getint(hvalue(&G(L)->l_registry),record->ref);
    return record->mt && ttistable(mt) && hvalue(mt) == record->mt;
}

extern "C" int xzlua_push_record(lua_State *L, Table *mt, const void *payload, unsigned int size);

static int pushRecord(lua_State *L, const XZRecord *record, const XZVector &value) {
    return xzlua_push_record(L, record->mt, &value, sizeof(value));
}

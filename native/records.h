#pragma once
#include "packed.h"

// xLua CopyByValue buffers have an eight-byte header. Require the exact
// serializer metatable, even for two records with identical physical layout.
static bool unpack(const TValue *v, const XZRecord *record, XZVector *value) {
    if (!ttisfulluserdata(v) || uvalue(v)->metatable != record->mt ||
        uvalue(v)->len != 8 + sizeof(XZVector)) return false;
    auto *data = getudatamem(uvalue(v));
    if (!xzlua_is_packed(data,uvalue(v)->len)) return false;
    memcpy(value,data+8,sizeof(XZVector));
    return true;
}

static bool ready(lua_State *L, const XZRecord *record) {
    const auto *mt = luaH_getint(hvalue(&G(L)->l_registry),record->ref);
    return record->mt && ttistable(mt) && hvalue(mt) == record->mt;
}

static int pushRecord(lua_State *L, const XZRecord *record, const XZVector &value) {
    auto *data = static_cast<char *>(xlua_pushstruct(L,sizeof(value),record->ref));
    memcpy(data+8,&value,sizeof(value));
    return 1;
}

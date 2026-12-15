// Included by layout.cpp for the unmodified Lua 5.3 core. xLua still
// resolves every key and metamethod. Only its selected C closures change.
#define ZLUA_VM_FORCEINLINE __forceinline
#include "elements.h"
#include "records.h"

extern "C" {
int xzlua_execute_frame(lua_State *, const XZBound *);

enum { ReadField = 1, WriteField = 2, StaticField = 3, ReadText = 4 };
static int dispatch(lua_State *L);

XZBound *xzlua_bound(lua_State *L, CClosure *c, bool create) {
    if (c->nupvalues != 3 || !ttisinteger(c->upvalue+2)) return nullptr;
    auto id = ivalue(c->upvalue+2);
    if (id < 0 || id > INT32_MAX) return nullptr;
    auto *p = create ? layouts(L) : xzlua_store(G(L));
    if (!p) return nullptr;
    if (id >= p->slots.size()) {
        if (!create) return nullptr;
        try { p->slots.resize((size_t)id+1); }
        catch (...) { return nullptr; }
    }
    auto &slot = p->slots[(size_t)id];
    if (!slot.source && create) {
        slot.source = c;
        slot.f = c->f;
        c->f = dispatch;
    }
    return slot.source == c ? &slot : nullptr;
}

static const void *indexFunction(const CClosure *c, bool write) {
    if (!c || c->nupvalues < (write ? 5 : 6)) return nullptr;
    const TValue *value = c->upvalue + (write ? 1 : 2);
    if (ttisnil(value)) value = c->upvalue + (write ? 4 : 5);
    return ttisCclosure(value) ? clCvalue(value) : nullptr;
}

static void publishAccessors(lua_State *L, Layout *p) {
    p->getIndex = indexFunction(p->read,false);
    p->setIndex = indexFunction(p->write,true);
    for (const auto &m : p->fields) {
        auto element = zlua_field_element(m.kind);
        if (!element && m.kind != ZLUA_IC_OBJ_FIELD_STRING) continue;
        if (m.shared && (!p->type || !p->type->metatable)) continue;
        auto *read = m.shared ? binding(L,p->type->metatable,TM_INDEX) : p->read;
        auto *key = luaS_newlstr(L,m.name.data(),m.name.size());
        for (int write = 0; write <= (int)(m.writable && !m.shared); ++write) {
            auto *access = write ? p->write : read;
            int pos = write || m.shared ? 0 : 1;
            if (!access || access->nupvalues <= pos || !ttistable(access->upvalue+pos)) continue;
            const auto *v = luaH_getstr(hvalue(access->upvalue+pos),key);
            if (!ttisCclosure(v)) continue;
            auto *c = xzlua_bound(L,clCvalue(v),true);
            if (!c || c->xzMethod || c->xzInvoke || c->xzKind) continue;
            c->owner = p->klass;
            c->offset = m.offset;
            c->element = (uint8_t)element;
            c->xzKind = m.kind == ZLUA_IC_OBJ_FIELD_STRING ? ReadText :
                        m.shared ? StaticField : write ? WriteField : ReadField;
        }
    }
}

// The same check applies to a resolved member and an explicit call to its
// accessor. Only a successful store may consume the assignment.
static bool fieldAccess(lua_State *L, const XZBound *c, const TValue *arg, const TValue *input) {
    auto *self = static_cast<uint8_t *>(xzlua_receiver(arg,c->owner));
    if (!self) return false;
    auto *p = xzlua_store(G(L));
    auto *address = self+c->offset;
    const auto kind = (ZLuaElementKind)c->element;
    if (input) {
        if (!zlua_store_element(address,kind,0,input)) return false;
    } else if (c->xzKind == ReadText) {
        const void *text;
        memcpy(&text,address,sizeof(text));
        if (!text) { setnilvalue(L->top); }
        else {
            auto *slot = &p->fieldText[zlua_cs_str_slot(text)];
            if (*slot != text) return false;
            TValue k;
            setpvalue(&k,slot);
            const auto *value = luaH_get(hvalue(&G(L)->l_registry),&k);
            if (!ttisshrstring(value)) return false;
            setobj2s(L,L->top,value);
        }
    } else if (!zlua_load_element(address,kind,0,L->top)) return false;
    ++p->fields;
    if (!input) ++L->top;
    return true;
}

static int dispatch(lua_State *L) {
    auto *c = xzlua_bound(L,clCvalue(L->ci->func),false);
    if (!c) return luaL_error(L,"invalid xLua callback slot");
    if (L->hookmask) return c->f(L);
    if (c->xzKind >= XZ_FRAME_CALL) return xzlua_execute_frame(L,c);
    const auto *args = L->ci->func+1;
    const auto n = L->top-args;
    auto *p = xzlua_store(G(L));
    if (c->xzKind == StaticField) {
        if (n) return c->f(L);
        // The first successful accessor owns .cctor execution.
        if (!c->staticBase) {
            int count = c->f(L);
            if (count == 1) c->staticBase = runtime().statics(c->owner);
            return count;
        }
        auto *bytes = static_cast<const uint8_t *>(c->staticBase);
        if (!zlua_load_element(bytes+c->offset,(ZLuaElementKind)c->element,0,L->top))
            return c->f(L);
        ++p->fields;
        ++L->top;
        return 1;
    }
    if (c->xzKind == ReadField || c->xzKind == WriteField || c->xzKind == ReadText) {
        bool write = c->xzKind == WriteField;
        if (n != (write ? 2 : 1) || !fieldAccess(L,c,args,write ? args+1 : nullptr)) return c->f(L);
        return write ? 0 : 1;
    }
    if (!c->xzMethod && !c->xzInvoke) return c->f(L);
    int kind = c->xzInvoke ? ZLUA_IC_CALL_STATIC_I4_I4_R4 : c->xzKind;
    ZLuaICSlot check;
    if (!callShape(L,kind,c->owner,(int)n,args,&check)) return c->f(L);
    const void *m = c->xzMethod;
    int result;
    if (kind == ZLUA_IC_CALL_STATIC_I4_I4_R4)
        result = zlua_rt_call_static_i4_i4_r4(L,L,c,(int)ivalue(args),(int)ivalue(args+1));
    else {
        void *self = xzlua_receiver(args,c->owner);
        switch (kind) {
        case ZLUA_IC_CALL_INST_I4_R4:
            result = zlua_rt_call_inst_i4_r4(L,nullptr,m,self,(int)ivalue(args+1)); break;
        case ZLUA_IC_CALL_INST_I4_I4_R4:
            result = zlua_rt_call_inst_i4_i4_r4(L,nullptr,m,self,(int)ivalue(args+1),(int)ivalue(args+2)); break;
        case ZLUA_IC_CALL_INST_OBJ_R4:
            result = zlua_rt_call_inst_obj_r4(L,nullptr,m,self,xzlua_receiver(args+1,c->owner)); break;
        case ZLUA_IC_CALL_INST_STR_R4:
            result = zlua_rt_call_inst_str_r4(L,&p->strings,m,self,tsvalue(args+1)); break;
        default: return c->f(L);
        }
    }
    if (c->xzMethod) ++p->methods;
    lua_pushinteger(L,result);
    return 1;
}

int xzlua_read_record(lua_State *, const void *, const void *);

// Resolve plain tables in xLua order on every access. Hooks, inherited
// members and tables with metamethods retain the original xLua lookup.
int xzlua_standard_member(lua_State *L, int write) {
    const auto *arg = L->ci->func+1;
    if (L->hookmask || L->top-arg != 2+write || !ttisshrstring(arg+1) ||
        !ttisfulluserdata(arg) || !ttisCclosure(L->ci->func)) return 0;
    auto *index = clCvalue(L->ci->func);
    if (index->nupvalues < 2) return 0;
    const auto *up = index->upvalue;
    auto *key = tsvalue(arg+1);
    if (!write && !ttisnil(up)) {
        if (!ttistable(up) || hvalue(up)->metatable) return 0;
        const auto *method = luaH_getshortstr(hvalue(up),key);
        if (!ttisnil(method)) {
            setobj2s(L,L->top,method);
            ++L->top;
            return 1;
        }
    }
    const auto *accessors = up + (write ? 0 : 1);
    if (!ttistable(accessors) || hvalue(accessors)->metatable) return 0;
    const auto *entry = luaH_getshortstr(hvalue(accessors),key);
    if (!ttisCclosure(entry)) return 0;
    auto *fn = clCvalue(entry);
    if (fn->f == dispatch) {
        const auto *c = xzlua_bound(L,fn,false);
        if (!c) return 0;
        if (write ? c->xzKind == WriteField : (c->xzKind == ReadField || c->xzKind == ReadText))
            return fieldAccess(L,c,arg,write ? arg+2 : nullptr);
        if (!write && c->xzKind == ReadRecord) {
            const auto *frame = static_cast<const XZFrame *>(c->xzMethod);
            auto *self = xzlua_receiver(arg,frame->owner);
            return self && xzlua_read_record(L,frame,self);
        }
        // Retain the selected C frame for properties, including reentry,
        // fallback and exceptions. The current C frame has LUA_MINSTACK.
        auto *target = L->top;
        setobj2s(L,target,entry);
        setobj2s(L,target+1,arg);
        if (write) { setobj2s(L,target+2,arg+2); }
        L->top = target+2+write;
        luaD_callnoyield(L,target,write ? 0 : 1);
        return 1;
    }
    if (write) return 0;
    ZLuaICSlot field;
    auto *ud = uvalue(arg);
    if (!packedField(fn,ud->metatable,&field) || ud->len != 8ull+field.u32B) return 0;
    auto *bytes = reinterpret_cast<const uint8_t *>(getudatamem(ud));
    if (!xzlua_is_packed(bytes,ud->len) ||
        !zlua_load_element(bytes+8+field.u32A,zlua_field_element(field.kind),0,L->top)) return 0;
    ++L->top;
    xzlua_packed_hit(L,0);
    return 1;
}

// Called after xLua checks named methods and properties. Replacing the
// indexer, installing a hook or changing the argument shape forces fallback.
int xzlua_standard_index(lua_State *L, int write) {
    auto *args = L->ci->func+1;
    if (L->hookmask || L->top-args != 2+write || !ttisinteger(args+1)) return 0;
    auto *o = receiver(args);
    if (!o) return 0;
    auto *p = static_cast<const Layout *>(o->layout);
    auto *fn = clCvalue(L->ci->func);
    const void *indexer = write ? p->setIndex : p->getIndex;
    if (!indexer || fn != (write ? p->write : p->read) || indexFunction(fn,write) != indexer) return 0;
    const auto &slot = p->index;
    ZLuaIndexLayout layout;
    if (!zlua_ic_index_layout(&slot,write,&layout)) return 0;
    auto *obj = static_cast<uint8_t *>(o->receiver);
    auto *address = zlua_index_address(&slot,layout,obj,ivalue(args+1));
    if (!address) return 0;
    if (p->element) {
        if (!ready(L,p->element)) return 0;
        XZVector value;
        if (write) {
            if (!unpack(args+2,p->element,&value)) return 0;
            memcpy(address,&value,sizeof(value));
        } else {
            memcpy(&value,address,sizeof(value));
            pushRecord(L,p->element,value);
        }
    } else if (write) {
        if (!zlua_store_element(address,layout.element,0,args+2)) return 0;
    } else {
        if (!zlua_load_element(address,layout.element,0,L->top)) return 0;
        ++L->top;
    }
    if (write) xzlua_written(&slot,layout,obj);
    ++xzlua_store(G(L))->indices;
    return 1;
}
}

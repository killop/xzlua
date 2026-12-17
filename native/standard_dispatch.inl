// Included by layout.cpp for the unmodified Lua 5.3 core. xLua still
// resolves every key and metamethod. Only its selected C closures change.
#include "records.h"

extern "C" {
int xzlua_execute_frame(lua_State *, const XZBound *);

enum { ReadField = 1, WriteField = 2, StaticField = 3, ReadText = 4 };
static int dispatch(lua_State *L);

static XZLayouts::Entry *reserveEntry(lua_State *L, int id) {
    if (id < 0) return nullptr;
    auto *p = layouts(L);
    if (!p) return nullptr;
    if (size_t(id) >= p->slots.size()) {
        try { p->slots.resize(size_t(id)+1); }
        catch (...) { return nullptr; }
    }
    return &p->slots[size_t(id)];
}

int xzlua_defer(lua_State *L, CClosure *c, int id) {
    if (xzlua_fixed_slot(c) != id) return 0;
    auto *entry = reserveEntry(L,id);
    if (!entry || entry->source) return 0;
    entry->source = c;
    return 1;
}

static XZBound *activate(lua_State *L, XZLayouts::Entry &entry, CClosure *c, int slot) {
    auto &plans = xzlua_store(G(L))->active;
    try { plans.emplace_back(); }
    catch (...) { return nullptr; }
    auto *plan = &plans.back();
    plan->source = c;
    plan->f = c->f;
    plan->xzSlot = slot;
    entry.source = c;
    entry.plan = plan;
    c->f = dispatch;
    return plan;
}

// A lookup never allocates or grows the directory. Validate both the live
// Lua upvalue and its original closure before using a prepared plan.
static XZ_FORCEINLINE XZLayouts::Entry *lookupEntry(lua_State *L, const CClosure *c, int slot) {
    auto *all = xzlua_store(G(L));
    if (!all || size_t(slot) >= all->slots.size()) return nullptr;
    auto &entry = all->slots[size_t(slot)];
    return entry.source == c ? &entry : nullptr;
}

static XZ_FORCEINLINE XZBound *activePlan(lua_State *L, const CClosure *c) {
    auto *entry = lookupEntry(L,c,xzlua_fixed_slot(c));
    return entry ? entry->plan : nullptr;
}

XZBound *xzlua_registered(lua_State *L, CClosure *c, int id) {
    if (xzlua_fixed_slot(c) != id) return nullptr;
    auto *entry = lookupEntry(L,c,id);
    if (!entry) return nullptr;
    return entry->plan ? entry->plan : activate(L,*entry,c,id);
}

XZBound *xzlua_bind_plan(lua_State *L, CClosure *c) {
    int id = xzlua_fixed_slot(c);
    auto *entry = reserveEntry(L,id);
    if (!entry || (entry->source && entry->source != c)) return nullptr;
    if (entry->plan) return entry->plan;
    // A deferred property already owns its slot when the type publishes
    // its accessors. Only a fresh registration still needs the -1 sentinel.
    return activate(L,*entry,c,entry->source ? id : -1);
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
            auto *c = xzlua_bind_plan(L,clCvalue(v));
            if (!c || c->xzMethod || c->xzInvoke || c->xzKind) continue;
            c->owner = p->klass;
            c->offset = m.offset;
            c->element = (uint8_t)element;
            c->xzKind = !write && m.kind == ZLUA_IC_OBJ_FIELD_STRING ? ReadText :
                        m.shared ? StaticField : write ? WriteField : ReadField;
        }
    }
}

// The same check applies to a resolved member and an explicit call to its
// accessor. Only a successful store may consume the assignment.
static bool fieldAccess(lua_State *L, const XZBound *c, const TValue *arg, const TValue *input,
                        TValue *dest = nullptr) {
    bool push = !dest;
    if (push) dest = L->top;
    auto *self = static_cast<uint8_t *>(xzlua_receiver(arg,c->owner));
    if (!self) return false;
    auto *p = xzlua_store(G(L));
    auto *address = self+c->offset;
    const auto kind = (ZLuaElementKind)c->element;
    if (input) {
        if (kind == ZLUA_ELEM_NONE) {
            if (!xzlua_store_text(L,self,address,input)) return false;
        } else if (!zlua_store_element(address,kind,0,input)) return false;
    } else if (c->xzKind == ReadText) {
        const void *text;
        memcpy(&text,address,sizeof(text));
        if (!text) { setnilvalue(dest); }
        else {
            auto *slot = &p->fieldText[zlua_cs_str_slot(text)];
            if (*slot != text) return false;
            TValue k;
            setpvalue(&k,slot);
            const auto *value = luaH_get(hvalue(&G(L)->l_registry),&k);
            if (!ttisshrstring(value)) return false;
            setobj2s(L,dest,value);
        }
    } else if (!zlua_load_element(address,kind,0,dest)) return false;
    ++p->fields;
    if (!input && push) ++L->top;
    return true;
}

static int dispatch(lua_State *L) {
    auto *c = activePlan(L,clCvalue(L->ci->func));
    if (!c) return luaL_error(L,"invalid xLua callback slot");
    auto *p = xzlua_store(G(L));
    if (L->hookmask || (p && p->codecsInvalidated)) return c->f(L);
    if (c->xzKind >= XZ_FRAME_CALL) return xzlua_execute_frame(L,c);
    const auto *args = L->ci->func+1;
    const auto n = L->top-args;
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
    return xzlua_execute_method(L,c);
}

int xzlua_read_record(lua_State *, const void *, const void *);

// Direct native field access for lazy native-registered types without
// allocating getters/setters closures in Lua tables.
static XZ_NOINLINE bool tryNativeTypeField(lua_State *L, const Layout *plan, const TValue *arg,
                               const TString *key, const TValue *input, TValue *dest, bool allowText) {
    if (!plan || !plan->nativeType) return false;
    if (auto *st = xzlua_store(G(L)); st && st->codecsInvalidated) return false;
    const bool write = input != nullptr;
    for (const Member &m : plan->fields) {
        if (m.name.size() != key->shrlen ||
            std::memcmp(m.name.data(), getstr(key), key->shrlen) != 0)
            continue;
        if (write && !m.writable) return false;
        auto *self = static_cast<uint8_t *>(xzlua_receiver(arg, plan->klass));
        if (!self) return false;
        auto *address = self + m.offset;
        const auto elem = zlua_field_element(m.kind);
        auto *p = xzlua_store(G(L));
        if (write) {
            if (elem == ZLUA_ELEM_NONE) {
                if (!allowText || !xzlua_store_text(L, self, address, input)) return false;
            } else if (!zlua_store_element(address, elem, 0, input)) return false;
        } else {
            if (elem == ZLUA_ELEM_NONE) return false;
            TValue *out = dest ? dest : L->top;
            if (!zlua_load_element(address, elem, 0, out)) return false;
            if (!dest) ++L->top;
        }
        if (p) ++p->fields;
        return true;
    }
    return false;
}

static XZ_NOINLINE int tryMethodMeta(lua_State *L, Table *meta, const TValue *gettersUp,
                                     const TValue *arg, TString *key, TValue *dest) {
    const auto *v = luaH_getshortstr(meta, G(L)->tmname[TM_INDEX]);
    if (ttisCclosure(v) && clCvalue(v)->f == xzlua_native_method_index) {
        // Respect custom/hotfixed getters[key] overrides AND custom getters metatables
        // before taking the direct native field read fast path.
        if (gettersUp) {
            if (!ttistable(gettersUp)) return -1;
            Table *gt = hvalue(gettersUp);
            if (!ttisnil(luaH_getshortstr(gt, key))) return -1;
            if (gt->metatable) {
                const auto *gv = luaH_getshortstr(gt->metatable, G(L)->tmname[TM_INDEX]);
                if (!ttisCclosure(gv) || clCvalue(gv)->f != xzlua_native_field_index) return -1;
            }
        }
        auto *plan = static_cast<const Layout *>(pvalue(clCvalue(v)->upvalue));
        return tryNativeTypeField(L, plan, arg, key, nullptr, dest, false) ? 1 : -1;
    }
    if (!ttisCclosure(v) || clCvalue(v)->f != delayedMethod) return -1;
    auto *keys = clCvalue(v)->upvalue;
    if (!ttistable(keys) || !ttisnil(luaH_getshortstr(hvalue(keys), key))) return -1;
    return 0;
}

static XZ_NOINLINE int tryWriteMeta(lua_State *L, Table *accMeta, const TValue *arg,
                                    TString *key, const TValue *input, TValue *dest, bool allowText) {
    const auto *v = luaH_getshortstr(accMeta, G(L)->tmname[TM_INDEX]);
    if (ttisCclosure(v) && clCvalue(v)->f == xzlua_native_field_index) {
        auto *plan = static_cast<const Layout *>(pvalue(clCvalue(v)->upvalue));
        return tryNativeTypeField(L, plan, arg, key, input, dest, allowText) ? 1 : 0;
    }
    return 0;
}

static XZ_NOINLINE int tryMemberFallback(lua_State *L, const TValue *entry, const XZBound *c,
                                                  const TValue *arg, const TValue *input, bool write) {
    if (!write && c->xzKind == ReadRecord) {
        const auto *frame = static_cast<const XZFrame *>(c->xzMethod);
        auto *self = xzlua_receiver(arg, frame->owner);
        return self && xzlua_read_record(L, frame, self);
    }
    // Retain the selected C frame for properties, including reentry,
    // fallback and exceptions. The current C frame has LUA_MINSTACK.
    auto *target = L->top;
    setobj2s(L, target, entry);
    setobj2s(L, target + 1, arg);
    if (write) { setobj2s(L, target + 2, input); }
    L->top = target + 2 + write;
    luaD_callnoyield(L, target, write ? 0 : 1);
    return 1;
}

} // extern "C"

// Specialized inline CopyByValue struct field access (T_INT32=4, T_FLOAT=8, T_DOUBLE=9).
template <bool Write, bool DirectDest>
static XZ_FORCEINLINE int packedAccessFast(lua_State *L, const CClosure *fn, const TValue *arg,
                                           const TValue *input, TValue *dest) {
    if (fn->f != (Write ? xzlua_write_packed : xzlua_read_packed) || fn->nupvalues != 5) return 0;
    if (!ttisfulluserdata(arg)) return 0;
    Udata *ud = uvalue(arg);
    const TValue *v = fn->upvalue;
    if (!ttisinteger(v) || !ttisinteger(v + 1) || !ttisinteger(v + 2) ||
        !ttistable(v + 3) || hvalue(v + 3) != ud->metatable) return 0;
    const lua_Integer off = ivalue(v);
    const lua_Integer tag = ivalue(v + 1);
    const lua_Integer size = ivalue(v + 2);
    const lua_Integer width = (tag == 9) ? 8 : 4;
    if ((tag != 4 && tag != 8 && tag != 9) || size < 4 || size > INT32_MAX ||
        off < 0 || off > size - width || ud->len != 8ull + static_cast<size_t>(size)) return 0;
    uint8_t *bytes = reinterpret_cast<uint8_t *>(getudatamem(ud));
    if (!xzlua_is_packed(bytes, ud->len)) return 0;
    uint8_t *address = bytes + 8 + static_cast<size_t>(off);
    if (Write) {
        if (tag == 4) {
            if (!ttisinteger(input) || ivalue(input) < INT32_MIN || ivalue(input) > INT32_MAX) return 0;
            int32_t x = static_cast<int32_t>(ivalue(input));
            memcpy(address, &x, sizeof(x));
        } else if (tag == 8) {
            if (!ttisnumber(input)) return 0;
            float x = ttisfloat(input) ? static_cast<float>(fltvalue(input)) : static_cast<float>(ivalue(input));
            memcpy(address, &x, sizeof(x));
        } else {
            if (!ttisnumber(input)) return 0;
            double x = ttisfloat(input) ? static_cast<double>(fltvalue(input)) : static_cast<double>(ivalue(input));
            memcpy(address, &x, sizeof(x));
        }
        return 1;
    }
    TValue *out = DirectDest ? dest : L->top;
    if (tag == 4) {
        int32_t x;
        memcpy(&x, address, sizeof(x));
        setivalue(out, x);
    } else if (tag == 8) {
        float x;
        memcpy(&x, address, sizeof(x));
        setfltvalue(out, x);
    } else {
        double x;
        memcpy(&x, address, sizeof(x));
        setfltvalue(out, x);
    }
    if (!DirectDest) ++L->top;
    if (auto *p = xzlua_store(G(L))) ++p->packedReads;
    return 1;
}

// Resolve plain tables in xLua order on every access. Hooks, inherited
// members and tables with metamethods retain the original xLua lookup.
template <bool Write, bool DirectDest>
static XZ_FORCEINLINE int tryMemberFast(lua_State *L, const CClosure *index, const TValue *arg,
                                       TString *key, const TValue *input, TValue *dest) {
    if (index->nupvalues < 2) return 0;
    const auto *up = index->upvalue;
    if (!Write && !ttisnil(up)) {
        if (!ttistable(up)) return 0;
        Table *methods = hvalue(up);
        const auto *method = luaH_getshortstr(methods, key);
        if (!ttisnil(method)) {
            if (DirectDest) {
                setobj2s(L, dest, method);
            } else {
                setobj2s(L, L->top, method);
                ++L->top;
            }
            return 1;
        }
        // Preserve table semantics for foreign metamethods. A declared
        // name needs an allocating Lua frame on the very first lookup.
        if (methods->metatable) {
            int r = tryMethodMeta(L, methods->metatable, up + 1, arg, key, DirectDest ? dest : nullptr);
            if (r != 0) return r > 0 ? 1 : 0;
        }
    }
    const auto *accessors = up + (Write ? 0 : 1);
    if (!ttistable(accessors)) return 0;
    Table *accTable = hvalue(accessors);
    const auto *entry = luaH_getshortstr(accTable, key);
    if (accTable->metatable) {
        if (Write && ttisnil(entry))
            return tryWriteMeta(L, accTable->metatable, arg, key, input, DirectDest ? dest : nullptr, !DirectDest);
        return 0;
    }
    if (!ttisCclosure(entry)) return 0;
    auto *fn = clCvalue(entry);
    if (fn->f == dispatch) {
        const int slot = xzlua_fixed_slot(fn);
        if (slot < 0) return 0;
        auto *all = xzlua_store(G(L));
        if (!all || all->codecsInvalidated || static_cast<size_t>(slot) >= all->slots.size()) return 0;
        const auto &e = all->slots[static_cast<size_t>(slot)];
        const auto *c = (e.source == fn) ? e.plan : nullptr;
        if (!c) return 0;
        if (Write) {
            if (c->xzKind == WriteField) {
                if (DirectDest && c->element == ZLUA_ELEM_NONE) return 0;
                auto *self = static_cast<uint8_t *>(xzlua_receiver(arg, c->owner));
                if (!self) return 0;
                auto *address = self + c->offset;
                const auto elem = static_cast<ZLuaElementKind>(c->element);
                if (elem == ZLUA_ELEM_NONE) {
                    if (!xzlua_store_text(L, self, address, input)) return 0;
                } else if (!zlua_store_element(address, elem, 0, input)) return 0;
                ++all->fields;
                return 1;
            }
        } else if (c->xzKind == ReadField) {
            auto *self = static_cast<uint8_t *>(xzlua_receiver(arg, c->owner));
            if (!self) return 0;
            TValue *out = DirectDest ? dest : L->top;
            if (!zlua_load_element(self + c->offset, static_cast<ZLuaElementKind>(c->element), 0, out)) return 0;
            ++all->fields;
            if (!DirectDest) ++L->top;
            return 1;
        } else if (!DirectDest && c->xzKind == ReadText) {
            return fieldAccess(L, c, arg, nullptr, nullptr) ? 1 : 0;
        }
        if (DirectDest) return 0;
        return tryMemberFallback(L, entry, c, arg, input, Write);
    }
    return packedAccessFast<Write, DirectDest>(L, fn, arg, input, DirectDest ? dest : nullptr);
}

extern "C" {
int xzlua_standard_member(lua_State *L, int write) {
    const auto *arg = L->ci->func+1;
    if (L->hookmask || L->top-arg != 2+write || !ttisshrstring(arg+1) ||
        !ttisfulluserdata(arg) || !ttisCclosure(L->ci->func)) return 0;
    auto *index = clCvalue(L->ci->func);
    return write
        ? tryMemberFast<true, false>(L, index, arg, tsvalue(arg+1), arg+2, nullptr)
        : tryMemberFast<false, false>(L, index, arg, tsvalue(arg+1), nullptr, nullptr);
}

int xzlua_try_member(lua_State *L, const void *closure, const void *object,
                     const void *key, void *value, int write) {
    const auto *index = static_cast<const CClosure *>(closure);
    auto *dest = static_cast<TValue *>(value);
    if (write) {
        if (index->f != obj_newindexer) return 0;
        return tryMemberFast<true, true>(L, index, static_cast<const TValue *>(object),
                                         tsvalue(static_cast<const TValue *>(key)), dest, dest);
    }
    if (index->f != obj_indexer) return 0;
    return tryMemberFast<false, true>(L, index, static_cast<const TValue *>(object),
                                      tsvalue(static_cast<const TValue *>(key)), nullptr, dest);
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

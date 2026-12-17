#pragma once

static inline size_t zlua_element_size (ZLuaElementKind kind) {
  switch (kind) {
    case ZLUA_ELEM_BOOL: return 1;
    case ZLUA_ELEM_I32: case ZLUA_ELEM_F32: return 4;
    case ZLUA_ELEM_I64: case ZLUA_ELEM_F64: case ZLUA_ELEM_VEC2: return 8;
    case ZLUA_ELEM_VEC3: return 12;
    default: return 0;
  }
}

static ZLUA_VM_FORCEINLINE int zlua_load_element (const uint8_t *p, ZLuaElementKind kind,
                                                 uint32_t fullTt, StkId out) {
  switch (kind) {
    case ZLUA_ELEM_I32: { int32_t v; memcpy(&v, p, sizeof(v)); setivalue(out, v); return 1; }
    case ZLUA_ELEM_I64: { int64_t v; memcpy(&v, p, sizeof(v)); setivalue(out, v); return 1; }
    case ZLUA_ELEM_F32: { float v; memcpy(&v, p, sizeof(v)); setfltvalue(out, v); return 1; }
    case ZLUA_ELEM_F64: { double v; memcpy(&v, p, sizeof(v)); setfltvalue(out, v); return 1; }
    case ZLUA_ELEM_BOOL: { setbvalue(out, *p != 0); return 1; }
#if ZLUA_VM_INLINE_VEC
    case ZLUA_ELEM_VEC2: {
      float v[2]; memcpy(v, p, sizeof(v));
      setzvec2value(out, (int)fullTt, v[0], v[1]);
      return 1;
    }
    case ZLUA_ELEM_VEC3: {
      float v[3]; memcpy(v, p, sizeof(v));
      setzvec3value(out, (int)fullTt, v[0], v[1], v[2]);
      return 1;
    }
#endif
    default: return 0;
  }
}

/* A rejected conversion has no side effect. The normal setter owns errors
** and any conversions outside the exact types supported by the cache. */
static ZLUA_VM_FORCEINLINE int zlua_store_element (uint8_t *p, ZLuaElementKind kind,
                                                  uint32_t fullTt, const TValue *val) {
  switch (kind) {
    case ZLUA_ELEM_I32: {
      if (!ttisinteger(val) || ivalue(val) < INT32_MIN || ivalue(val) > INT32_MAX) return 0;
      int32_t v = (int32_t)ivalue(val); memcpy(p, &v, sizeof(v)); return 1;
    }
    case ZLUA_ELEM_I64: {
      if (!ttisinteger(val)) return 0;
      int64_t v = ivalue(val); memcpy(p, &v, sizeof(v)); return 1;
    }
    case ZLUA_ELEM_F32: {
      if (!ttisnumber(val)) return 0;
      float v = ttisfloat(val) ? (float)fltvalue(val) : (float)(double)ivalue(val);
      memcpy(p, &v, sizeof(v)); return 1;
    }
    case ZLUA_ELEM_F64: {
      if (!ttisnumber(val)) return 0;
      double v = ttisfloat(val) ? (double)fltvalue(val) : (double)ivalue(val);
      memcpy(p, &v, sizeof(v)); return 1;
    }
    case ZLUA_ELEM_BOOL:
      if (!ttisboolean(val)) return 0;
      *p = bvalue(val) ? 1 : 0;
      return 1;
#if ZLUA_VM_INLINE_VEC
    case ZLUA_ELEM_VEC2: case ZLUA_ELEM_VEC3:
      if (rttype(val) != (int)fullTt) return 0;
      memcpy(p, &val->value_.v2, 2 * sizeof(float));
      if (kind == ZLUA_ELEM_VEC3) memcpy(p + 2 * sizeof(float), &val->z_, sizeof(float));
      return 1;
#endif
    default: return 0;
  }
}

static inline ZLuaElementKind zlua_field_element (uint8_t kind) {
  switch (kind) {
    case ZLUA_IC_OBJ_FIELD_I32: case ZLUA_IC_STATIC_FIELD_I32: case ZLUA_IC_BYVAL_FIELD_I32: case XZ_IC_PACKED_I32: return ZLUA_ELEM_I32;
    case ZLUA_IC_OBJ_FIELD_I64: case ZLUA_IC_STATIC_FIELD_I64: return ZLUA_ELEM_I64;
    case ZLUA_IC_OBJ_FIELD_F32: case ZLUA_IC_STATIC_FIELD_F32: case ZLUA_IC_BYVAL_FIELD_F32: case XZ_IC_PACKED_F32: return ZLUA_ELEM_F32;
    case ZLUA_IC_OBJ_FIELD_F64: case ZLUA_IC_STATIC_FIELD_F64: case ZLUA_IC_BYVAL_FIELD_F64: case XZ_IC_PACKED_F64: return ZLUA_ELEM_F64;
    case ZLUA_IC_OBJ_FIELD_BOOL: case ZLUA_IC_STATIC_FIELD_BOOL: return ZLUA_ELEM_BOOL;
#if ZLUA_VM_INLINE_VEC
    case ZLUA_IC_OBJ_FIELD_ZVEC2: return ZLUA_ELEM_VEC2;
    case ZLUA_IC_OBJ_FIELD_ZVEC3: return ZLUA_ELEM_VEC3;
#endif
    default: return ZLUA_ELEM_NONE;
  }
}

/* Check both the List count and backing array capacity on every access.
** Neither the array pointer nor its length survives a managed resize. */
static ZLUA_VM_FORCEINLINE uint8_t *zlua_index_address (const ZLuaICSlot *ic, const ZLuaIndexLayout &layout,
                                                        uint8_t *obj, lua_Integer index) {
  if (index < 0) return NULL;
  uint8_t *array = obj;
  if (layout.isList) {
    int32_t count;
    memcpy(&count, obj + ic->u32B, sizeof(count));
    if (index >= count) return NULL;
    memcpy(&array, obj + ic->u32A, sizeof(array));
    if (array == NULL) return NULL;
  }
  uintptr_t len;
  memcpy(&len, array + g_zlua_rt_layout.arrayLenOffset, sizeof(len));
  if ((lua_Unsigned)index >= len) return NULL;
  return array + g_zlua_rt_layout.arrayDataOffset + (size_t)index * zlua_element_size(layout.element);
}

static inline void xzlua_written(const ZLuaICSlot *ic, const ZLuaIndexLayout &layout, uint8_t *obj) {
  if (layout.isList) {
    uint32_t version;
    memcpy(&version, obj + ic->aux16, sizeof(version));
    ++version;  /* List<T> uses unchecked 32-bit addition. */
    memcpy(obj + ic->aux16, &version, sizeof(version));
  }
}

/*
** ZLuaVM Bytecode Inline Cache (IC) & Type-Feedback Substrate.
** Shared between ZLuaVM (lvm.cpp, lobject.h, lstate.h, ltable.cpp, lfunc.cpp)
** and zlua-runtime (FastMetatable.cpp, MetaBinding.cpp) as well as zlua-jit.
*/
#ifndef zlua_ic_h
#define zlua_ic_h

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include <luaconf.h>
#include <lua.h>

#if (defined(ZLUA_VM) || defined(XZ_STANDARD)) && ZLUA_FAST_METATABLE

#if defined(__cplusplus)
extern "C" {
#endif

typedef enum ZLuaICKind {
  ZLUA_IC_EMPTY = 0,
  /* Normal Lua table constant-key lookup (e.g. _G["CS"], CS["Bench"], ...). */
  ZLUA_IC_LUA_TABLE_SLOT = 1,

  /* ZLua ByObj instance primitive field (also covers Roslyn auto-properties). */
  ZLUA_IC_OBJ_FIELD_I32  = 2,
  ZLUA_IC_OBJ_FIELD_I64  = 3,
  ZLUA_IC_OBJ_FIELD_F32  = 4,
  ZLUA_IC_OBJ_FIELD_F64  = 5,
  ZLUA_IC_OBJ_FIELD_BOOL = 6,

  /* ZLua Static primitive field (e.g. Target.StaticInt). */
  ZLUA_IC_STATIC_FIELD_I32  = 7,
  ZLUA_IC_STATIC_FIELD_I64  = 8,
  ZLUA_IC_STATIC_FIELD_F32  = 9,
  ZLUA_IC_STATIC_FIELD_F64  = 10,
  ZLUA_IC_STATIC_FIELD_BOOL = 11,

  /* ZLua ByVal struct primitive field (e.g. v.x, v.y, v.z). */
  ZLUA_IC_BYVAL_FIELD_I32  = 12,
  ZLUA_IC_BYVAL_FIELD_F32  = 13,
  ZLUA_IC_BYVAL_FIELD_F64  = 14,

  /* ZLua 0-based 1D primitive SZARRAY (int[], float[], double[]). */
  ZLUA_IC_SZARRAY_I32 = 15,
  ZLUA_IC_SZARRAY_F32 = 16,
  ZLUA_IC_SZARRAY_F64 = 17,

  /* ZLua List<T> direct _items + _size indexer (zero C# call, bounds-checked). */
  ZLUA_IC_LIST_I32 = 18,
  ZLUA_IC_LIST_F32 = 19,
  ZLUA_IC_LIST_F64 = 20,

  /* ZLua cached method closure lookup on OP_SELF / OP_GETTABLE. */
  ZLUA_IC_OBJ_METHOD    = 21,
  ZLUA_IC_STATIC_METHOD = 22,

  /* ZLua OP_GETTABLE Blittable struct field (feeds Step 3 inline Vec3 & Step 4 JIT). */
  ZLUA_IC_OBJ_FIELD_BLIT = 23,

  /* ZLua OP_CALL direct fast-call IC (feeds Step 2 direct call & Step 4 JIT). */
  ZLUA_IC_CALL_INST_I4_I4_R4 = 24,
  ZLUA_IC_CALL_INST_OBJ_R4   = 25,
  ZLUA_IC_CALL_INST_I4_R4    = 26,
  ZLUA_IC_CALL_STATIC_I4_I4_R4 = 27,
  ZLUA_IC_CALL_INST_V3_RV3   = 28,
  ZLUA_IC_CALL_CTOR_F3       = 29,

  /* ZLua Step 3 inline non-GC Vec2/Vec3 ICs. */
  ZLUA_IC_OBJ_FIELD_ZVEC3    = 30,
  ZLUA_IC_OBJ_FIELD_ZVEC2    = 31,
  ZLUA_IC_ZVEC_FIELD         = 32,

  /* ZLua Step 4 additional call ICs (Dict<string,int> / Event). */
  ZLUA_IC_CALL_INST_STR_R4   = 33,
  ZLUA_IC_CALL_EVENT         = 34,

  /* ZLua Step 5 string field + List/SZArray inline Vec2/Vec3 ICs. */
  ZLUA_IC_OBJ_FIELD_STRING   = 35,
  ZLUA_IC_LIST_ZVEC3         = 36,
  ZLUA_IC_LIST_ZVEC2         = 37,
  ZLUA_IC_SZARRAY_ZVEC3      = 38,
  ZLUA_IC_SZARRAY_ZVEC2      = 39,

  /* Per-loop Native JIT state stored directly at icTable[forLoopPc]. */
  ZLUA_IC_FORLOOP_COMPILED   = 40,
  ZLUA_IC_FORLOOP_FAILED     = 41,

  /* xLua serialized userdata has its own header, no ZLua class pointer. */
  XZ_IC_PACKED_I32 = 42, XZ_IC_PACKED_F32 = 43, XZ_IC_PACKED_F64 = 44,
  XZ_IC_ACCESSOR = 45,

  /* #33/#32: Pure Lua table OOP metatable IC, multi-instance slot hint & array feedback. */
  ZLUA_IC_LUA_MT_METHOD    = 46,
  ZLUA_IC_LUA_TABLE_HINT   = 47,
  ZLUA_IC_LUA_ARR_FEEDBACK = 48
} ZLuaICKind;

/* Lazy IC warm-up thresholds: cold & one-shot init functions pay 0 bytes for zlua_ic.
** #36: raise call-only threshold from 16 -> 64 to suppress entity/UI init burst IC. */
#define ZLUA_IC_HOT_THRESHOLD  64u
#define ZLUA_IC_LOOP_THRESHOLD 4u

/*
** Compact 64-byte (1 cache line) per-PC inline cache + JIT type feedback entry.
** Guarded by epoch == G(L)->zlua_ic_epoch (invalidated on metatable mutation or cached table/closure GC).
*/
typedef struct ZLuaICSlot {
  uint32_t epoch;       /* must match G(L)->zlua_ic_epoch */
  uint8_t  kind;        /* ZLuaICKind */
  uint8_t  flags;       /* bit0: isLeaf, bit1: isReadOnly, bit2: tableCallOnly (CTOR_F3), bits 3..7: access plan */
  uint16_t aux16;       /* extra metadata (e.g. payloadSize / list versionOffset / event opChar) */
  union {
    struct {
      uint32_t u32A;    /* field offset / table shape_ver / list itemsOffset / mt->__index shape_ver */
      uint32_t u32B;    /* extra offset (e.g. list sizeOffset) / mtRef / vtype fullTt */
    };
    const void *ptrG;   /* exact arg0 Il2CppClass* (ZLUA_IC_CALL_INST_OBJ_R4 only; exclusive with u32A/u32B) */
  };
  const void *ptrA;     /* guard pointer: Table* (mt or Lua table) or CClosure* */
  const void *ptrB;     /* target: TValue* slot / staticAddr / fnPtr / expected List klass */
  const void *ptrC;     /* secondary: MethodInfo* / klass */
  const void *ptrD;     /* receiver Table* mt */
  const void *ptrE;     /* arg0 Table* mt (for OBJ param methods) / key TString* / eventContext */
  const void *ptrF;     /* exact receiver Il2CppClass* (virtual/interface/List/SZArray/supertype-facade guard) */
} ZLuaICSlot;

#if defined(__cplusplus)
static_assert(sizeof(void *) != 8 || sizeof(ZLuaICSlot) == 64, "ZLuaICSlot must stay 64 bytes on 64-bit");
#endif

/* An indexed access is valid only with the concrete receiver type. List
** stores also need _version so they have the same effect as set_Item. */
typedef enum ZLuaElementKind {
  ZLUA_ELEM_NONE, ZLUA_ELEM_I32, ZLUA_ELEM_I64, ZLUA_ELEM_BOOL, ZLUA_ELEM_F32, ZLUA_ELEM_F64,
  ZLUA_ELEM_VEC2, ZLUA_ELEM_VEC3
} ZLuaElementKind;

typedef struct ZLuaIndexLayout {
  ZLuaElementKind element;
  int isList;
  uint32_t fullTt;
} ZLuaIndexLayout;

/* An access slot belongs to one bytecode instruction. Decode invariant
** metadata once, before publishing the slot to the interpreter and JIT. */
enum { ZLUA_IC_INDEXED = 8, ZLUA_IC_IS_LIST = 16, ZLUA_IC_ELEMENT_SHIFT = 5 };

static inline ZLuaElementKind zlua_ic_element (const ZLuaICSlot *ic) {
  return (ZLuaElementKind)(ic->flags >> ZLUA_IC_ELEMENT_SHIFT);
}

static inline uint32_t zlua_ic_index_tag (const ZLuaICSlot *ic, int isList) {
  return isList ? (uint32_t)(uintptr_t)ic->ptrC : ic->u32B;
}

static inline int zlua_ic_prepare_index (ZLuaICSlot *ic, int writing) {
  ZLuaIndexLayout plan;
  if (ic->ptrF == NULL || (writing && (ic->flags & 2)))
    return 0;
  switch (ic->kind) {
    case ZLUA_IC_SZARRAY_I32: plan.element = ZLUA_ELEM_I32; plan.isList = 0; break;
    case ZLUA_IC_LIST_I32: plan.element = ZLUA_ELEM_I32; plan.isList = 1; break;
    case ZLUA_IC_SZARRAY_F32: plan.element = ZLUA_ELEM_F32; plan.isList = 0; break;
    case ZLUA_IC_LIST_F32: plan.element = ZLUA_ELEM_F32; plan.isList = 1; break;
    case ZLUA_IC_SZARRAY_F64: plan.element = ZLUA_ELEM_F64; plan.isList = 0; break;
    case ZLUA_IC_LIST_F64: plan.element = ZLUA_ELEM_F64; plan.isList = 1; break;
#if ZLUA_VM_INLINE_VEC || defined(XZ_STANDARD)
    case ZLUA_IC_SZARRAY_ZVEC2: plan.element = ZLUA_ELEM_VEC2; plan.isList = 0; break;
    case ZLUA_IC_LIST_ZVEC2: plan.element = ZLUA_ELEM_VEC2; plan.isList = 1; break;
    case ZLUA_IC_SZARRAY_ZVEC3: plan.element = ZLUA_ELEM_VEC3; plan.isList = 0; break;
    case ZLUA_IC_LIST_ZVEC3: plan.element = ZLUA_ELEM_VEC3; plan.isList = 1; break;
#endif
    default: return 0;
  }
  if (plan.isList && (ic->u32A == 0 || ic->u32B == 0 || (writing && ic->aux16 == 0)))
    return 0;
  if ((plan.element == ZLUA_ELEM_VEC2 || plan.element == ZLUA_ELEM_VEC3) &&
      !zlua_ic_index_tag(ic, plan.isList)) return 0;
  ic->flags |= (uint8_t)(ZLUA_IC_INDEXED | (plan.isList ? ZLUA_IC_IS_LIST : 0) |
                         (plan.element << ZLUA_IC_ELEMENT_SHIFT));
  return 1;
}

static inline int zlua_ic_index_layout (const ZLuaICSlot *ic, int writing, ZLuaIndexLayout *layout) {
  if (!(ic->flags & ZLUA_IC_INDEXED) || (writing && (ic->flags & 2))) return 0;
  layout->isList = (ic->flags & ZLUA_IC_IS_LIST) != 0;
  if (writing && layout->isList && !ic->aux16) return 0;
  layout->element = zlua_ic_element(ic);
  layout->fullTt = zlua_ic_index_tag(ic, layout->isList);
  return 1;
}

/* Runtime IL2CPP layout offsets registered once by zlua-runtime at initialization. */
typedef struct ZLuaRuntimeLayout {
  uint32_t objPtrOffsetInUd;   /* offsetof(ZLuaObjectUserData, obj) */
  uint32_t byValPooledOffset;  /* offsetof(ByValUserDataHeader, pooled) */
  uint32_t byValPayloadOffset; /* sizeof(ByValUserDataHeader) */
  uint32_t arrayLenOffset;     /* offsetof(Il2CppArray, max_length) */
  uint32_t arrayDataOffset;    /* sizeof(Il2CppArray) */
  uint32_t initialized;
} ZLuaRuntimeLayout;

extern ZLuaRuntimeLayout g_zlua_rt_layout;

/* Keep the VM, fast metatable and native entry guards on the same header
** contract. LuaEnv checks these offsets against the actual IL2CPP structs. */
enum { ZLUA_UD_BYOBJ = 1, ZLUA_UD_BYVAL = 2, ZLUA_UD_OBJ_MAGIC = 0x004C5A01 };

static inline size_t zlua_ic_object_size (void) {
  return (size_t)g_zlua_rt_layout.objPtrOffsetInUd + 2 * sizeof(void *);
}

static inline int zlua_ic_valid_ud (const void *memory, size_t len, int kind) {
  const uint8_t *b = (const uint8_t *)memory;
  if (!g_zlua_rt_layout.initialized) return 0;
  if (kind == ZLUA_UD_BYOBJ) {
    // Match the full object header checked by both machine-code backends.
    if (len < zlua_ic_object_size()) return 0;
    uint32_t magic;
    memcpy(&magic,memory,sizeof(magic));
    return magic == ZLUA_UD_OBJ_MAGIC;
  }
  if (len < 3 || b[0] != kind || b[1] != 'Z' || b[2] != 'L') return 0;
  return kind == ZLUA_UD_BYVAL && len >= (size_t)g_zlua_rt_layout.byValPayloadOffset &&
         len > (size_t)g_zlua_rt_layout.byValPooledOffset;
}

/* Set runtime offsets once during LuaEnv::Initialize(). */
LUA_API void zlua_ic_set_runtime_layout (uint32_t objPtrOffsetInUd,
                                         uint32_t byValPooledOffset,
                                         uint32_t byValPayloadOffset,
                                         uint32_t arrayLenOffset,
                                         uint32_t arrayDataOffset);

#ifndef XZ_STANDARD
/* Bump global IC epoch (called on metatable unseal/mutation/private_accessible). */
LUA_API void zlua_ic_invalidate_all (lua_State *L);
/* Bump global IC epoch only when executing inside a Native JIT loop (avoids GC churn thrashing). */
LUA_API void zlua_ic_invalidate_if_in_jit (lua_State *L);

/* Runtime callbacks implemented in zlua-runtime (FastMetatable.cpp) to populate IC slots on miss. */
LUA_API int zlua_rt_populate_get_ic (lua_State *L, const void *mt, const void *objUd,
                                     const void *keyTs, int isTableObj, int isKeyInt,
                                     ZLuaICSlot *outSlot);
LUA_API int zlua_rt_populate_set_ic (lua_State *L, const void *mt, const void *objUd,
                                     const void *keyTs, int isTableObj, int isKeyInt,
                                     ZLuaICSlot *outSlot);
LUA_API int zlua_rt_populate_call_ic (lua_State *L, const void *cclosure, int nargs,
                                      const void *argsTv, ZLuaICSlot *outSlot);

#endif

/* Direct 1-hop exception-safe AOT call wrappers (zero-cost C++ try/catch on non-throwing path). */
LUA_API int32_t zlua_rt_call_inst_i4_i4_r4 (lua_State *L, const void *fnPtr, const void *methodInfo,
                                            void *self, int32_t a0, int32_t a1);
LUA_API int32_t zlua_rt_call_inst_obj_r4   (lua_State *L, const void *fnPtr, const void *methodInfo,
                                            void *self, void *arg0);
LUA_API int32_t zlua_rt_call_inst_i4_r4    (lua_State *L, const void *fnPtr, const void *methodInfo,
                                            void *self, int32_t a0);
LUA_API int32_t zlua_rt_call_static_i4_i4_r4 (lua_State *L, const void *fnPtr, const void *methodInfo,
                                              int32_t a0, int32_t a1);
#if ZLUA_VM_INLINE_VEC
struct XZVector;
LUA_API void zlua_rt_call_inst_v3_rv3 (lua_State *L, const void *methodInfo, void *self,
                                       const struct XZVector *arg, struct XZVector *result);
#endif
LUA_API int32_t zlua_rt_call_inst_str_r4 (lua_State *L, const void *fnPtr, const void *methodInfo,
                                          void *self, const void *keyTs);

/* Only a pre-invocation miss can replay setup. No C++ exception may
** cross a JIT frame. An exception with a NULL payload is an unknown error. */
enum { ZLUA_TRAMP_MISS = -1, ZLUA_TRAMP_OK = 0, ZLUA_TRAMP_EXCEPTION = 1 };
LUA_API void zlua_rt_raise_pending_exc (lua_State *L, void *exc);
#ifndef XZ_STANDARD
LUA_API int zlua_jit_tramp_inst_i4_i4_r4 (const void *fnPtr, const void *methodInfo,
                                          void *self, int32_t a0, int32_t a1,
                                          int32_t *outRet, void **outExc);
LUA_API int zlua_jit_tramp_inst_obj_r4 (const void *fnPtr, const void *methodInfo,
                                        void *self, void *arg0,
                                        int32_t *outRet, void **outExc);
LUA_API int zlua_jit_tramp_inst_i4_r4 (const void *fnPtr, const void *methodInfo,
                                       void *self, int32_t a0,
                                       int32_t *outRet, void **outExc);
LUA_API int zlua_jit_tramp_static_i4_i4_r4 (const void *fnPtr, const void *methodInfo,
                                            int32_t a0, int32_t a1,
                                            int32_t *outRet, void **outExc);
LUA_API int zlua_jit_tramp_inst_v3_rv3 (const void *fnPtr, const void *methodInfo,
                                        void *self, const float *in3,
                                        float *out3, void **outExc);
LUA_API int zlua_jit_tramp_inst_str_r4 (const void *fnPtr, const void *methodInfo,
                                        void *self, const void *keyTs,
                                        int32_t *outRet, void **outExc);
LUA_API int zlua_jit_tramp_event (lua_State *L, const void *accessorFn, const void *accessorMethod,
                                  void *self, const void *cbTv, void *eventContext,
                                  void **outExc);

#endif
#if defined(__cplusplus)
}
#endif

#endif /* ZLUA_VM && ZLUA_FAST_METATABLE */

#endif

/*
** $Id: ltable.h,v 2.23.1.2 2018/05/24 19:39:05 roberto Exp $
** Lua tables (hash)
** See Copyright Notice in lua.h
*/

#ifndef ltable_h
#define ltable_h

#include "lobject.h"


#define gnode(t,i)	(&(t)->node[i])
#define gval(n)		(&(n)->i_val)
#define gnext(n)	((n)->i_key.nk.next)


/* 'const' to avoid wrong writings that can mess up field 'next' */
#define gkey(n)		cast(const TValue*, (&(n)->i_key.tvk))

/*
** writable version of 'gkey'; allows updates to individual fields,
** but not to the whole (which has incompatible type)
*/
#define wgkey(n)		(&(n)->i_key.nk)

#define invalidateTMcache(t)	((t)->flags = 0)


/* true when 't' is using 'dummynode' as its hash part */
#define isdummy(t)		((t)->lastfree == NULL)


/* allocated size for hash nodes */
#define allocsizenode(t)	(isdummy(t) ? 0 : sizenode(t))


/* returns the key, given the value of a table entry */
#define keyfromval(v) \
  (gkey(cast(Node *, cast(char *, (v)) - offsetof(Node, i_val))))


LUAI_FUNC const TValue *luaH_getinthash (Table *t, lua_Integer key);

/* Keep registry and ordinary table reads on the same array/hash split. */
static inline const TValue *luaH_getint (Table *t, lua_Integer key) {
  if (l_castS2U(key) - 1 < t->sizearray)
    return &t->array[key - 1];
  return luaH_getinthash(t, key);
}
LUAI_FUNC void luaH_setint (lua_State *L, Table *t, lua_Integer key,
                                                    TValue *value);
#define hashpow2(t,n)		(gnode(t, lmod((n), sizenode_pow2(t))))
#define hashstr(t,str)		hashpow2(t, (str)->hash)
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
#if defined(__GNUC__) || defined(__clang__)
#define zlua_tbl_unlikely(x)	__builtin_expect(!!(x), 0)
#else
#define zlua_tbl_unlikely(x)	(x)
#endif
static inline Node *zlua_compact_slot (const Table *t, uint32_t h) {
  size_t nsize = (size_t)(t->lastfree - t->node);
  return gnode(t, (size_t)(((uint64_t)h * (uint64_t)nsize) >> 32));
}
static inline uint32_t zlua_compact_str_hash (unsigned int h) {
  return (uint32_t)h * 2654435761u;
}
#endif
/*
** search function for short strings
*/
#if defined(_MSC_VER)
static __forceinline
#else
static inline
#endif
const TValue *luaH_getshortstr (Table *t, TString *key) {
  Node *n;
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
  if (zlua_tbl_unlikely(zlua_table_is_compact(t)))
    n = zlua_compact_slot(t, zlua_compact_str_hash(key->hash));
  else
#endif
    n = hashstr(t, key);
  lua_assert(key->tt == LUA_TSHRSTR);
  for (;;) {  /* check whether 'key' is somewhere in the chain */
    const TValue *k = gkey(n);
    if (ttisshrstring(k) && gcvalue(k) == cast(GCObject *, key))
      return gval(n);  /* that's it */
    else {
      int nx = gnext(n);
      if (nx == 0)
        return luaO_nilobject;  /* not found */
      n += nx;
    }
  }
}
LUAI_FUNC const TValue *luaH_getstr (Table *t, TString *key);
LUAI_FUNC const TValue *luaH_get (Table *t, const TValue *key);
LUAI_FUNC TValue *luaH_newkey (lua_State *L, Table *t, const TValue *key);
LUAI_FUNC TValue *luaH_set (lua_State *L, Table *t, const TValue *key);
LUAI_FUNC Table *luaH_new (lua_State *L);
LUAI_FUNC void luaH_new_sized (lua_State *L, TValue *slot, unsigned int nasize,
                                                           unsigned int nhsize);
LUAI_FUNC void luaH_init_sized (lua_State *L, Table *t, unsigned int nasize,
                                                        unsigned int nhsize);
LUAI_FUNC void luaH_resize (lua_State *L, Table *t, unsigned int nasize,
                                                    unsigned int nhsize);
LUAI_FUNC void luaH_resizearray (lua_State *L, Table *t, unsigned int nasize);
LUAI_FUNC void luaH_free (lua_State *L, Table *t);
LUAI_FUNC int luaH_next (lua_State *L, Table *t, StkId key);
LUAI_FUNC lua_Unsigned luaH_getn (Table *t);
#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE
LUAI_FUNC void luaH_compact_frozen (lua_State *L, Table *t);
LUAI_FUNC void luaH_clone_template (lua_State *L, TValue *slot, const Table *tmpl);
LUAI_FUNC Table *luaH_build_template (lua_State *L, unsigned int nhsize, TString **keys, int nkeys);
#endif


#if defined(LUA_DEBUG)
LUAI_FUNC Node *luaH_mainposition (const Table *t, const TValue *key);
LUAI_FUNC int luaH_isdummy (const Table *t);
#endif


#endif

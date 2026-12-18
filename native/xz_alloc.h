#ifndef XZ_ALLOC_H
#define XZ_ALLOC_H

#include <stddef.h>
#if defined(__cplusplus) && defined(XZ_STANDARD)
extern "C" {
#include "lua.h"
}
#else
#include "lua.h"
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* Create a lua_State backed by XZLua's single-threaded aligned small-block Slab
 * allocator (zero per-block header, 16 KiB aligned slabs, retains up to 1 hot
 * spare slab per size class [max 160 KiB across 10 classes], frees surplus empty
 * slabs via free/_aligned_free, full teardown on lua_close). Automatically
 * bypasses under ASan/TSan. */
LUA_API lua_State *xzlua_newstate(void);

/* Query live slab statistics for a lua_State created via xzlua_newstate().
 * Returns 1 if slab allocator is active on L, 0 otherwise (e.g. custom alloc or ASan). */
LUA_API int xzlua_alloc_stats(lua_State *L, size_t *outSlabs, size_t *outSlabBytes, size_t *outUsedBlocks);

#ifdef __cplusplus
}
#endif

#endif /* XZ_ALLOC_H */

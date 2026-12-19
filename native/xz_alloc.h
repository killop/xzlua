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

/* Optional host page/slab allocator hooks (e.g. Unity IUnitySwapHeap / SwapHeapMapRaw).
 * - `align` is always 16384 (16 KiB) for both 16 KiB slabs and large >=16 KiB blocks.
 * - Returned pointer MUST be aligned to `align` bytes (or NULL on OOM).
 * - `freeFn` receives the exact `ptr` and `size` passed to `allocFn`.
 * - Hooks are snapshotted per lua_State at xzlua_newstate() time, so changing or clearing
 *   hooks never mismatches alloc/free pairs across existing states. */
typedef void *(*xz_page_alloc_fn)(size_t align, size_t size);
typedef void (*xz_page_free_fn)(void *ptr, size_t size);

/* Register/override process-wide aligned page allocator hooks for subsequent xzlua_newstate() calls.
 * Pass both non-NULL to install custom hooks, or (NULL, NULL) to restore platform defaults.
 * Returns 1 on success, 0 if only one pointer is NULL. */
LUA_API int xzlua_set_page_allocator(xz_page_alloc_fn allocFn, xz_page_free_fn freeFn);

/* Create a lua_State backed by XZLua's single-threaded aligned small-block Slab
 * allocator (zero per-block header, 16 KiB aligned slabs, retains up to 1 hot
 * spare slab per size class [max 160 KiB across 10 classes], frees surplus empty
 * slabs via free/_aligned_free or registered page hook, full teardown on lua_close).
 * Automatically bypasses under ASan/TSan. */
LUA_API lua_State *xzlua_newstate(void);

/* Query live slab statistics for a lua_State created via xzlua_newstate().
 * Returns 1 if slab allocator is active on L, 0 otherwise (e.g. custom alloc or ASan). */
LUA_API int xzlua_alloc_stats(lua_State *L, size_t *outSlabs, size_t *outSlabBytes, size_t *outUsedBlocks);

/* Query SwapHeap / aligned page-hook statistics for a lua_State created via xzlua_newstate().
 * Returns 1 if custom/compile-time page hook is active on L, 0 otherwise. */
LUA_API int xzlua_page_stats(lua_State *L, size_t *outLargePages, size_t *outLargePageBytes);

#ifdef __cplusplus
}
#endif

#endif /* XZ_ALLOC_H */

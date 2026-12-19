/*
 * XZLua single-threaded aligned small-block Slab allocator for lua_Alloc (Handoff #13).
 *
 * - Serves Lua's dominant small allocations (16..256 B across 10 size classes)
 *   from 16 KiB aligned slabs with ZERO per-block header, ZERO locks/atomics/TLS,
 *   and lazy bump allocation (untouched OS pages stay uncommitted).
 * - Because lua_Alloc passes exact `osize` on every free/realloc, freeing a small
 *   block locates its slab in O(1) via `(ptr & ~(16384 - 1))` with no metadata lookup.
 * - Empty slabs are returned immediately to the OS (keeping at most 1 spare slab
 *   per size class to avoid page thrashing).
 * - Automatically frees all remaining slabs and allocator state when lua_close(L)
 *   releases the state's initial `LG` main block.
 * - Uses pure platform-standard aligned allocation (_aligned_malloc on Windows,
 *   posix_memalign on POSIX/iOS/Android/macOS/Linux/PS5) with zero forbidden syscalls.
 * - Automatically bypasses under ASan/TSan so sanitizers inspect every small block.
 */
#if !defined(_WIN32) && !defined(__APPLE__) && !defined(_POSIX_C_SOURCE) && !defined(_GNU_SOURCE)
#define _POSIX_C_SOURCE 200112L
#endif

#include "xz_alloc.h"

#include <atomic>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
#include <malloc.h>
#endif

#if defined(__SANITIZE_ADDRESS__) || defined(__SANITIZE_THREAD__)
#define XZ_ALLOC_BYPASS 1
#elif defined(__has_feature)
#if __has_feature(address_sanitizer) || __has_feature(thread_sanitizer)
#define XZ_ALLOC_BYPASS 1
#endif
#endif

#ifndef XZ_ALLOC_BYPASS
#define XZ_ALLOC_BYPASS 0
#endif

#define XZ_SLAB_SIZE       16384u
#define XZ_SLAB_MASK       (~(uintptr_t)(XZ_SLAB_SIZE - 1u))
#define XZ_SLAB_HDR_SIZE   64u
#define XZ_SLAB_PAYLOAD    (XZ_SLAB_SIZE - XZ_SLAB_HDR_SIZE)
#define XZ_MAX_SMALL_SIZE  256u
#define XZ_NUM_BUCKETS     10u

static const uint16_t kBucketSizes[XZ_NUM_BUCKETS] = {
    16, 24, 32, 48, 64, 80, 96, 128, 192, 256
};

static inline uint8_t size_to_bucket(size_t sz) {
    if (sz <= 16u) return 0u;
    if (sz <= 24u) return 1u;
    if (sz <= 32u) return 2u;
    if (sz <= 48u) return 3u;
    if (sz <= 64u) return 4u;
    if (sz <= 80u) return 5u;
    if (sz <= 96u) return 6u;
    if (sz <= 128u) return 7u;
    if (sz <= 192u) return 8u;
    return 9u;
}

static std::atomic_flag g_page_hook_lock = ATOMIC_FLAG_INIT;
static xz_page_alloc_fn g_page_alloc = nullptr;
static xz_page_free_fn  g_page_free  = nullptr;

static inline void xz_lock_page_hooks(void) {
    while (g_page_hook_lock.test_and_set(std::memory_order_acquire)) {}
}

static inline void xz_unlock_page_hooks(void) {
    g_page_hook_lock.clear(std::memory_order_release);
}

#if !XZ_ALLOC_BYPASS

enum XZSlabState {
    XZ_SLAB_SPARE   = 0,
    XZ_SLAB_PARTIAL = 1,
    XZ_SLAB_FULL    = 2
};

struct XZSlab {
    XZSlab  *prev;
    XZSlab  *next;
    void    *freelist;
    uint32_t used;
    uint32_t capacity;
    uint32_t nextFresh;
    uint16_t bucket;
    uint16_t state;
};

static_assert(sizeof(XZSlab) <= XZ_SLAB_HDR_SIZE, "XZSlab header must fit within 64 bytes");

struct XZBucket {
    XZSlab *partial;
    XZSlab *full;
    XZSlab *spare;
};

struct XZLargePageEntry {
    void  *ptr;
    size_t cap;
};

struct XZAllocState {
    void             *mainBlock;
    size_t            mainSize;
    bool             *initFreedFlag;
    xz_page_alloc_fn  pageAlloc;
    xz_page_free_fn   pageFree;
    size_t            liveSlabs;
    size_t            usedBlocks;
    size_t            largePageCount;
    size_t            largePageBytes;
    XZLargePageEntry *largeTable;
    size_t            largeTableCap;
    size_t            largeTableCount;
    size_t            largeTableTombstones;
    XZBucket          buckets[XZ_NUM_BUCKETS];
};

static void *xz_default_page_alloc(size_t align, size_t size) {
#if defined(_WIN32)
    return _aligned_malloc(size, align);
#else
    void *p = nullptr;
    if (posix_memalign(&p, align, size) != 0) {
        return nullptr;
    }
    return p;
#endif
}

static void xz_default_page_free(void *p, size_t size) {
    (void)size;
    if (!p) return;
#if defined(_WIN32)
    _aligned_free(p);
#else
    free(p);
#endif
}

#ifndef XZ_PAGE_ALLOC
#define XZ_PAGE_ALLOC(align, size) xz_default_page_alloc((align), (size))
#define XZ_HAS_COMPILE_TIME_PAGE_HOOK 0
#else
#define XZ_HAS_COMPILE_TIME_PAGE_HOOK 1
#endif

#ifndef XZ_PAGE_FREE
#define XZ_PAGE_FREE(ptr, size) xz_default_page_free((ptr), (size))
#endif

static inline bool xz_uses_page_hook(const XZAllocState *st) {
    return st->pageAlloc != nullptr || XZ_HAS_COMPILE_TIME_PAGE_HOOK != 0;
}

static void *xz_aligned_alloc_slab(const XZAllocState *st) {
    void *p = (st->pageAlloc != nullptr)
        ? st->pageAlloc(XZ_SLAB_SIZE, XZ_SLAB_SIZE)
        : XZ_PAGE_ALLOC(XZ_SLAB_SIZE, XZ_SLAB_SIZE);
    if (p != nullptr && ((reinterpret_cast<uintptr_t>(p) & (XZ_SLAB_SIZE - 1u)) != 0u)) {
        /* Defensive alignment guard: a misaligned slab would corrupt O(1) mask lookup. */
        if (st->pageFree != nullptr) st->pageFree(p, XZ_SLAB_SIZE);
        else XZ_PAGE_FREE(p, XZ_SLAB_SIZE);
        return nullptr;
    }
    return p;
}

static void xz_aligned_free_slab(const XZAllocState *st, void *p) {
    if (!p) return;
    if (st->pageFree != nullptr) st->pageFree(p, XZ_SLAB_SIZE);
    else XZ_PAGE_FREE(p, XZ_SLAB_SIZE);
}

static inline bool xz_is_page_aligned(const void *p) {
    return (reinterpret_cast<uintptr_t>(p) & (XZ_SLAB_SIZE - 1u)) == 0u;
}

static inline void *xz_tombstone_ptr(void) {
    return reinterpret_cast<void *>(static_cast<uintptr_t>(1u));
}

static inline size_t xz_ptr_hash(const void *p) {
    uintptr_t x = reinterpret_cast<uintptr_t>(p) >> 14;
    x ^= x >> 16;
    x *= static_cast<uintptr_t>(0x45d9f3bu);
    x ^= x >> 16;
    return static_cast<size_t>(x);
}

static bool xz_large_table_rehash(XZAllocState *st, size_t newCap) {
    XZLargePageEntry *nt = static_cast<XZLargePageEntry *>(calloc(newCap, sizeof(XZLargePageEntry)));
    if (nt == nullptr) return false;
    const size_t mask = newCap - 1u;
    void *const tomb = xz_tombstone_ptr();
    if (st->largeTable != nullptr) {
        for (size_t i = 0; i < st->largeTableCap; ++i) {
            void *p = st->largeTable[i].ptr;
            if (p != nullptr && p != tomb) {
                size_t slot = xz_ptr_hash(p) & mask;
                while (nt[slot].ptr != nullptr) slot = (slot + 1u) & mask;
                nt[slot] = st->largeTable[i];
            }
        }
        free(st->largeTable);
    }
    st->largeTable = nt;
    st->largeTableCap = newCap;
    st->largeTableTombstones = 0;
    return true;
}

static bool xz_large_table_reserve(XZAllocState *st) {
    if (st->largeTableCap == 0) {
        return xz_large_table_rehash(st, 16u);
    }
    if ((st->largeTableCount + st->largeTableTombstones + 1u) * 10u >= st->largeTableCap * 7u) {
        size_t nextCap = (st->largeTableCount * 2u >= st->largeTableCap)
            ? (st->largeTableCap * 2u)
            : st->largeTableCap;
        return xz_large_table_rehash(st, nextCap);
    }
    return true;
}

static void xz_large_table_put(XZAllocState *st, void *ptr, size_t cap) {
    const size_t mask = st->largeTableCap - 1u;
    void *const tomb = xz_tombstone_ptr();
    size_t slot = xz_ptr_hash(ptr) & mask;
    size_t firstTomb = SIZE_MAX;
    for (;;) {
        void *cur = st->largeTable[slot].ptr;
        if (cur == nullptr) {
            size_t dst = (firstTomb != SIZE_MAX) ? firstTomb : slot;
            if (firstTomb != SIZE_MAX) --st->largeTableTombstones;
            st->largeTable[dst].ptr = ptr;
            st->largeTable[dst].cap = cap;
            ++st->largeTableCount;
            return;
        }
        if (cur == tomb && firstTomb == SIZE_MAX) {
            firstTomb = slot;
        } else if (cur == ptr) {
            st->largeTable[slot].cap = cap;
            return;
        }
        slot = (slot + 1u) & mask;
    }
}

static bool xz_large_table_find(const XZAllocState *st, const void *ptr, size_t *outCap) {
    if (st->largeTableCount == 0 || !xz_is_page_aligned(ptr)) return false;
    const size_t mask = st->largeTableCap - 1u;
    size_t slot = xz_ptr_hash(ptr) & mask;
    for (;;) {
        void *cur = st->largeTable[slot].ptr;
        if (cur == nullptr) return false;
        if (cur == ptr) {
            if (outCap) *outCap = st->largeTable[slot].cap;
            return true;
        }
        slot = (slot + 1u) & mask;
    }
}

static bool xz_large_table_take(XZAllocState *st, const void *ptr, size_t *outCap) {
    if (st->largeTableCount == 0 || !xz_is_page_aligned(ptr)) return false;
    const size_t mask = st->largeTableCap - 1u;
    size_t slot = xz_ptr_hash(ptr) & mask;
    for (;;) {
        void *cur = st->largeTable[slot].ptr;
        if (cur == nullptr) return false;
        if (cur == ptr) {
            if (outCap) *outCap = st->largeTable[slot].cap;
            st->largeTable[slot].ptr = xz_tombstone_ptr();
            st->largeTable[slot].cap = 0;
            --st->largeTableCount;
            ++st->largeTableTombstones;
            return true;
        }
        slot = (slot + 1u) & mask;
    }
}

static void *xz_large_page_alloc(XZAllocState *st, size_t size) {
    if (!xz_large_table_reserve(st)) {
        return nullptr;
    }
    void *p = (st->pageAlloc != nullptr)
        ? st->pageAlloc(XZ_SLAB_SIZE, size)
        : XZ_PAGE_ALLOC(XZ_SLAB_SIZE, size);
    if (p != nullptr && !xz_is_page_aligned(p)) {
        if (st->pageFree != nullptr) st->pageFree(p, size);
        else XZ_PAGE_FREE(p, size);
        return nullptr;
    }
    if (p != nullptr) {
        xz_large_table_put(st, p, size);
        ++st->largePageCount;
        st->largePageBytes += size;
    }
    return p;
}

static void xz_large_page_free_exact(XZAllocState *st, void *p, size_t cap) {
    if (!p) return;
    if (st->largePageCount > 0) --st->largePageCount;
    if (st->largePageBytes >= cap) st->largePageBytes -= cap;
    else st->largePageBytes = 0;
    if (st->pageFree != nullptr) st->pageFree(p, cap);
    else XZ_PAGE_FREE(p, cap);
}

static inline void list_push(XZSlab **head, XZSlab *s) {
    s->prev = nullptr;
    s->next = *head;
    if (*head != nullptr) {
        (*head)->prev = s;
    }
    *head = s;
}

static inline void list_remove(XZSlab **head, XZSlab *s) {
    if (s->prev != nullptr) {
        s->prev->next = s->next;
    } else {
        *head = s->next;
    }
    if (s->next != nullptr) {
        s->next->prev = s->prev;
    }
    s->prev = nullptr;
    s->next = nullptr;
}

static void *xz_slab_alloc(XZAllocState *st, uint8_t cls) {
    XZBucket *b = &st->buckets[cls];
    XZSlab *slab = b->partial;
    if (slab == nullptr) {
        if (b->spare != nullptr) {
            slab = b->spare;
            b->spare = nullptr;
        } else {
            slab = static_cast<XZSlab *>(xz_aligned_alloc_slab(st));
            if (slab == nullptr) {
                return nullptr;
            }
            slab->prev = nullptr;
            slab->next = nullptr;
            slab->freelist = nullptr;
            slab->used = 0;
            slab->capacity = XZ_SLAB_PAYLOAD / kBucketSizes[cls];
            slab->nextFresh = 0;
            slab->bucket = cls;
            ++st->liveSlabs;
        }
        slab->state = XZ_SLAB_PARTIAL;
        list_push(&b->partial, slab);
    }

    void *blk;
    if (slab->freelist != nullptr) {
        blk = slab->freelist;
        memcpy(&slab->freelist, blk, sizeof(void *));
    } else {
        blk = reinterpret_cast<uint8_t *>(slab) + XZ_SLAB_HDR_SIZE +
              static_cast<size_t>(slab->nextFresh) * kBucketSizes[cls];
        ++slab->nextFresh;
    }
    ++slab->used;
    ++st->usedBlocks;

    if (slab->used == slab->capacity) {
        list_remove(&b->partial, slab);
        slab->state = XZ_SLAB_FULL;
        list_push(&b->full, slab);
    }
    return blk;
}

static void xz_slab_free(XZAllocState *st, void *ptr) {
    XZSlab *slab = reinterpret_cast<XZSlab *>(reinterpret_cast<uintptr_t>(ptr) & XZ_SLAB_MASK);
    uint8_t cls = slab->bucket;
    XZBucket *b = &st->buckets[cls];

    memcpy(ptr, &slab->freelist, sizeof(void *));
    slab->freelist = ptr;
    --slab->used;
    --st->usedBlocks;

    if (slab->state == XZ_SLAB_FULL) {
        list_remove(&b->full, slab);
        slab->state = XZ_SLAB_PARTIAL;
        list_push(&b->partial, slab);
    }

    if (slab->used == 0) {
        list_remove(&b->partial, slab);
        if (b->spare == nullptr) {
            slab->freelist = nullptr;
            slab->nextFresh = 0;
            slab->state = XZ_SLAB_SPARE;
            b->spare = slab;
        } else {
            xz_aligned_free_slab(st, slab);
            --st->liveSlabs;
        }
    }
}

static void xz_destroy_state(XZAllocState *st) {
    for (unsigned i = 0; i < XZ_NUM_BUCKETS; ++i) {
        XZBucket *b = &st->buckets[i];
        XZSlab *s = b->partial;
        while (s != nullptr) {
            XZSlab *nxt = s->next;
            xz_aligned_free_slab(st, s);
            s = nxt;
        }
        s = b->full;
        while (s != nullptr) {
            XZSlab *nxt = s->next;
            xz_aligned_free_slab(st, s);
            s = nxt;
        }
        if (b->spare != nullptr) {
            xz_aligned_free_slab(st, b->spare);
        }
    }
    free(st->largeTable);
    free(st);
}

static inline bool xz_is_page_large(const XZAllocState *st, size_t sz) {
    return xz_uses_page_hook(st) && sz >= XZ_SLAB_SIZE;
}

static void *xz_alloc_tier(XZAllocState *st, size_t nsize) {
    if (nsize <= XZ_MAX_SMALL_SIZE) {
        return xz_slab_alloc(st, size_to_bucket(nsize));
    }
    if (xz_is_page_large(st, nsize)) {
        return xz_large_page_alloc(st, nsize);
    }
    return malloc(nsize);
}

static void xz_free_tier(XZAllocState *st, void *ptr, size_t osize) {
    size_t realCap = 0;
    if (xz_large_table_take(st, ptr, &realCap)) {
        xz_large_page_free_exact(st, ptr, realCap);
        return;
    }
    if (osize > 0 && osize <= XZ_MAX_SMALL_SIZE) {
        xz_slab_free(st, ptr);
    } else if (osize > XZ_MAX_SMALL_SIZE) {
        free(ptr);
    }
}

static void *xzlua_slab_allocf(void *ud, void *ptr, size_t osize, size_t nsize) {
    XZAllocState *st = static_cast<XZAllocState *>(ud);

    if (ptr == nullptr) {
        if (nsize == 0) return nullptr;
        void *p = xz_alloc_tier(st, nsize);
        if (p != nullptr && st->mainBlock == nullptr && osize == LUA_TTHREAD) {
            st->mainBlock = p;
            st->mainSize = nsize;
        }
        return p;
    }

    if (nsize == 0) {
        if (ptr == st->mainBlock) {
            if (st->initFreedFlag != nullptr) {
                *st->initFreedFlag = true;
            }
            size_t mainCap = 0;
            if (xz_large_table_take(st, ptr, &mainCap)) {
                xz_large_page_free_exact(st, ptr, mainCap);
            } else {
                free(ptr);
            }
            xz_destroy_state(st);
            return nullptr;
        }
        xz_free_tier(st, ptr, osize);
        return nullptr;
    }

    if (osize == nsize) {
        return ptr;
    }

    // Tracked large page block (AD02): preserve Lua's invariant that shrinking a
    // non-zero allocation never returns NULL even when the host page quota is full.
    size_t oldPageCap = 0;
    if (xz_large_table_find(st, ptr, &oldPageCap)) {
        if (nsize <= oldPageCap) {
            // Keep in place when staying within the same page tier or if shrinking
            // into a smaller tier fails under quota pressure.
            if (xz_is_page_large(st, nsize)) {
                return ptr;
            }
            void *np = xz_alloc_tier(st, nsize);
            if (np == nullptr) {
                return ptr;
            }
            memcpy(np, ptr, osize < nsize ? osize : nsize);
            if (xz_large_table_take(st, ptr, &oldPageCap)) {
                xz_large_page_free_exact(st, ptr, oldPageCap);
            }
            return np;
        }
        void *np = xz_alloc_tier(st, nsize);
        if (np == nullptr) return nullptr;
        memcpy(np, ptr, osize < nsize ? osize : nsize);
        if (xz_large_table_take(st, ptr, &oldPageCap)) {
            xz_large_page_free_exact(st, ptr, oldPageCap);
        }
        return np;
    }

    const bool oldSmall = (osize > 0 && osize <= XZ_MAX_SMALL_SIZE);
    const bool newSmall = (nsize <= XZ_MAX_SMALL_SIZE);
    const bool newPage  = !newSmall && xz_is_page_large(st, nsize);

    if (oldSmall && newSmall) {
        XZSlab *oldSlab = reinterpret_cast<XZSlab *>(reinterpret_cast<uintptr_t>(ptr) & XZ_SLAB_MASK);
        uint8_t oldCls = oldSlab->bucket;
        uint8_t newCls = size_to_bucket(nsize);
        if (oldCls == newCls) {
            return ptr;
        }
        void *np = xz_slab_alloc(st, newCls);
        if (np == nullptr) {
            // Preserve Lua's non-zero shrink invariant when slab quota is full.
            return (newCls < oldCls) ? ptr : nullptr;
        }
        memcpy(np, ptr, osize < nsize ? osize : nsize);
        xz_slab_free(st, ptr);
        return np;
    }

    if (!oldSmall && !newSmall && !newPage) {
        return realloc(ptr, nsize);
    }

    void *np = xz_alloc_tier(st, nsize);
    if (np == nullptr) return nullptr;
    memcpy(np, ptr, osize < nsize ? osize : nsize);
    xz_free_tier(st, ptr, osize);
    return np;
}

#else /* XZ_ALLOC_BYPASS */

static void *xzlua_bypass_allocf(void *ud, void *ptr, size_t osize, size_t nsize) {
    (void)ud;
    (void)osize;
    if (nsize == 0) {
        free(ptr);
        return nullptr;
    }
    return realloc(ptr, nsize);
}

#endif /* XZ_ALLOC_BYPASS */

extern "C" {

LUA_API int xzlua_set_page_allocator(xz_page_alloc_fn allocFn, xz_page_free_fn freeFn) {
    if ((allocFn == nullptr) != (freeFn == nullptr)) {
        return 0;
    }
    xz_lock_page_hooks();
    g_page_alloc = allocFn;
    g_page_free = freeFn;
    xz_unlock_page_hooks();
    return 1;
}

LUA_API lua_State *xzlua_newstate(void) {
#if !XZ_ALLOC_BYPASS
    XZAllocState *st = static_cast<XZAllocState *>(calloc(1, sizeof(XZAllocState)));
    if (st == nullptr) {
        return nullptr;
    }
    xz_lock_page_hooks();
    st->pageAlloc = g_page_alloc;
    st->pageFree = g_page_free;
    xz_unlock_page_hooks();
    bool freedDuringInit = false;
    st->initFreedFlag = &freedDuringInit;
    lua_State *L = lua_newstate(xzlua_slab_allocf, st);
    if (L != nullptr) {
        st->initFreedFlag = nullptr;
    } else if (!freedDuringInit) {
        xz_destroy_state(st);
    }
    return L;
#else
    return lua_newstate(xzlua_bypass_allocf, nullptr);
#endif
}

LUA_API int xzlua_alloc_stats(lua_State *L, size_t *outSlabs, size_t *outSlabBytes, size_t *outUsedBlocks) {
    if (outSlabs) *outSlabs = 0;
    if (outSlabBytes) *outSlabBytes = 0;
    if (outUsedBlocks) *outUsedBlocks = 0;
#if !XZ_ALLOC_BYPASS
    if (L == nullptr) return 0;
    void *ud = nullptr;
    lua_Alloc fn = lua_getallocf(L, &ud);
    if (fn != xzlua_slab_allocf || ud == nullptr) return 0;
    const XZAllocState *st = static_cast<const XZAllocState *>(ud);
    if (outSlabs) *outSlabs = st->liveSlabs;
    if (outSlabBytes) *outSlabBytes = st->liveSlabs * XZ_SLAB_SIZE;
    if (outUsedBlocks) *outUsedBlocks = st->usedBlocks;
    return 1;
#else
    (void)L;
    return 0;
#endif
}

LUA_API int xzlua_page_stats(lua_State *L, size_t *outLargePages, size_t *outLargePageBytes) {
    if (outLargePages) *outLargePages = 0;
    if (outLargePageBytes) *outLargePageBytes = 0;
#if !XZ_ALLOC_BYPASS
    if (L == nullptr) return 0;
    void *ud = nullptr;
    lua_Alloc fn = lua_getallocf(L, &ud);
    if (fn != xzlua_slab_allocf || ud == nullptr) return 0;
    const XZAllocState *st = static_cast<const XZAllocState *>(ud);
    if (outLargePages) *outLargePages = st->largePageCount;
    if (outLargePageBytes) *outLargePageBytes = st->largePageBytes;
    return xz_uses_page_hook(st) ? 1 : 0;
#else
    (void)L;
    return 0;
#endif
}

} /* extern "C" */

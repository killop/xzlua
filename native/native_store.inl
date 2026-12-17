// Per-LuaEnv native object slot pool and compact reverse identity map.
// Included by layout.cpp. Every LuaEnv owns its own NativeObjectStore inside
// XZLayouts; only zeroed 32 KiB root-registered backing pages are recycled.
#include <cstdlib>
#include <mutex>

namespace {

static constexpr int kObjPageShift = 12;
static constexpr int kObjPageSize = 1 << kObjPageShift; // 4096 slots = 32 KiB
static constexpr int kObjPageMask = kObjPageSize - 1;
static constexpr int kObjWordCount = kObjPageSize / 64;

struct RootPagePool {
    std::mutex mu;
    std::vector<void **> freePages;
    bool useRegisterRoot = false;
    bool initialized = false;

    void **acquire(const Metadata &api, bool &outGcHeap) {
        outGcHeap = false;
        std::lock_guard<std::mutex> lock(mu);
        if (!initialized) {
            useRegisterRoot = api.registerRoot != nullptr;
            initialized = true;
        }
        // Always reuse already-registered non-GC-heap pages first, even if registerRoot
        // degraded mid-flight (prevents stranding freed pages when deregisterRoot == nullptr).
        if (!freePages.empty()) {
            void **page = freePages.back();
            freePages.pop_back();
            return page;
        }
        if (useRegisterRoot) {
            void **page = static_cast<void **>(std::calloc(kObjPageSize, sizeof(void *)));
            if (!page) return nullptr;
            if (!api.registerRoot(reinterpret_cast<char *>(page),
                                  kObjPageSize * sizeof(void *), nullptr, 0, nullptr, nullptr)) {
                std::free(page);
                // Fall through to il2cpp_gc_alloc_fixed when Boehm root-set is full or stubbed.
                useRegisterRoot = false;
            } else {
                return page;
            }
        }
        // Boehm GC_MALLOC_UNCOLLECTABLE pages live inside the GC heap and MUST
        // use il2cpp_gc_wbarrier_set_field on every pointer write under Incremental GC.
        if (api.allocFixed && api.freeFixed && api.store) {
            void **page = static_cast<void **>(api.allocFixed(kObjPageSize * sizeof(void *)));
            if (page) {
                std::memset(page, 0, kObjPageSize * sizeof(void *));
                outGcHeap = true;
            }
            return page;
        }
        return nullptr;
    }

    static constexpr size_t kMaxCachedPages = 8;

    void release(const Metadata &api, void **page, bool gcHeap) {
        if (!page) return;
        std::memset(page, 0, kObjPageSize * sizeof(void *));
        std::lock_guard<std::mutex> lock(mu);
        if (!gcHeap) {
            if (useRegisterRoot && api.registerRoot && freePages.size() < kMaxCachedPages) {
                try { freePages.push_back(page); return; }
                catch (...) {}
            }
            if (api.deregisterRoot) {
                api.deregisterRoot(reinterpret_cast<char *>(page));
                std::free(page);
            } else {
                try { freePages.push_back(page); } catch (...) {}
            }
        } else if (api.freeFixed) {
            api.freeFixed(page);
        }
    }

    // Release all cached root pages once the last LuaEnv shuts down (Enter Play Mode / teardown).
    void drain(const Metadata &api) {
        if (!api.deregisterRoot) return;
        std::lock_guard<std::mutex> lock(mu);
        for (void **page : freePages) {
            api.deregisterRoot(reinterpret_cast<char *>(page));
            std::free(page);
        }
        freePages.clear();
    }
};

RootPagePool &rootPagePool() {
    static RootPagePool pool;
    return pool;
}

// Compact open-addressed identity map (void* obj -> int slot).
// 16 bytes/entry, backward-shift deletion (no tombstones), shrinks on trim().
struct NativeReverseMap {
    struct Entry {
        void *key;
        int slot;
        int pad;
    };
    Entry *table = nullptr;
    size_t cap = 0;
    size_t count = 0;
    size_t peak = 0;
    unsigned shift = 0;

    static size_t hashPtr(void *key, unsigned sh) {
        uintptr_t h = reinterpret_cast<uintptr_t>(key);
        h ^= h >> 16;
        h *= 0x9e3779b97f4a7c15ull;
        return static_cast<size_t>(h >> (64 - sh));
    }

    bool rehash(size_t newCap) {
        unsigned newShift = 0;
        for (size_t c = newCap; c > 1; c >>= 1) ++newShift;
        auto *next = static_cast<Entry *>(std::calloc(newCap, sizeof(Entry)));
        if (!next) return false;
        const size_t mask = newCap - 1;
        if (table) {
            for (size_t i = 0; i < cap; ++i) {
                if (!table[i].key) continue;
                size_t pos = hashPtr(table[i].key, newShift);
                while (next[pos].key) pos = (pos + 1) & mask;
                next[pos] = table[i];
            }
            std::free(table);
        }
        table = next;
        cap = newCap;
        shift = newShift;
        return true;
    }

    bool find(void *key, int &outSlot) const {
        if (!key || !table) return false;
        const size_t mask = cap - 1;
        size_t pos = hashPtr(key, shift);
        for (;;) {
            void *k = table[pos].key;
            if (!k) return false;
            if (k == key) {
                outSlot = table[pos].slot;
                return true;
            }
            pos = (pos + 1) & mask;
        }
    }

    bool set(void *key, int slot) {
        if (!key) return false;
        if (!table) {
            if (!rehash(64)) return false;
        } else if ((count + 1) * 10 >= cap * 7) {
            if (!rehash(cap * 2)) return false;
        }
        const size_t mask = cap - 1;
        size_t pos = hashPtr(key, shift);
        for (;;) {
            void *k = table[pos].key;
            if (!k) {
                table[pos] = {key, slot, 0};
                ++count;
                if (count > peak) peak = count;
                return true;
            }
            if (k == key) {
                table[pos].slot = slot;
                return true;
            }
            pos = (pos + 1) & mask;
        }
    }

    void eraseAt(size_t pos) {
        const size_t mask = cap - 1;
        size_t hole = pos;
        for (;;) {
            pos = (pos + 1) & mask;
            void *k = table[pos].key;
            if (!k) {
                table[hole] = {nullptr, 0, 0};
                --count;
                return;
            }
            size_t ideal = hashPtr(k, shift);
            // Move entry back if ideal is cyclically at or before hole.
            if (((pos - ideal) & mask) >= ((pos - hole) & mask)) {
                table[hole] = table[pos];
                hole = pos;
            }
        }
    }

    bool remove(void *key) {
        if (!key || !table) return false;
        const size_t mask = cap - 1;
        size_t pos = hashPtr(key, shift);
        for (;;) {
            void *k = table[pos].key;
            if (!k) return false;
            if (k == key) {
                eraseAt(pos);
                return true;
            }
            pos = (pos + 1) & mask;
        }
    }

    bool removeIf(void *key, int expectedSlot) {
        if (!key || !table) return false;
        const size_t mask = cap - 1;
        size_t pos = hashPtr(key, shift);
        for (;;) {
            void *k = table[pos].key;
            if (!k) return false;
            if (k == key) {
                if (table[pos].slot == expectedSlot) {
                    eraseAt(pos);
                    return true;
                }
                return false;
            }
            pos = (pos + 1) & mask;
        }
    }

    void trim() {
        if (peak < 4096 || count > peak / 4) return;
        if (count == 0) {
            std::free(table);
            table = nullptr;
            cap = shift = 0;
            peak = 0;
            return;
        }
        size_t target = 64;
        while (target * 7 < count * 10 * 2) target <<= 1;
        if (target < cap) rehash(target);
        peak = count;
    }

    void clear() {
        std::free(table);
        table = nullptr;
        cap = count = peak = shift = 0;
    }

    size_t usedBytes() const { return count * sizeof(Entry); }
    size_t reservedBytes() const { return cap * sizeof(Entry); }
    ~NativeReverseMap() { clear(); }
};

// Minimal non-template uintptr_t -> void* map (zero STL template bloat).
// Key 0 is reserved as empty slot.
struct PtrMap {
    struct Entry { uintptr_t key; void *val; };
    Entry *table = nullptr;
    size_t cap = 0;
    size_t count = 0;
    unsigned shift = 0;

    static size_t hashKey(uintptr_t k, unsigned sh) {
        k ^= k >> 16;
        k *= 0x9e3779b97f4a7c15ull;
        return static_cast<size_t>(k >> (64 - sh));
    }

    bool rehash(size_t newCap) {
        unsigned newShift = 0;
        for (size_t c = newCap; c > 1; c >>= 1) ++newShift;
        auto *next = static_cast<Entry *>(std::calloc(newCap, sizeof(Entry)));
        if (!next) return false;
        const size_t mask = newCap - 1;
        if (table) {
            for (size_t i = 0; i < cap; ++i) {
                if (!table[i].key) continue;
                size_t pos = hashKey(table[i].key, newShift);
                while (next[pos].key) pos = (pos + 1) & mask;
                next[pos] = table[i];
            }
            std::free(table);
        }
        table = next;
        cap = newCap;
        shift = newShift;
        return true;
    }

    void *find(uintptr_t key) const {
        if (!key || !table) return nullptr;
        const size_t mask = cap - 1;
        size_t pos = hashKey(key, shift);
        for (;;) {
            uintptr_t k = table[pos].key;
            if (!k) return nullptr;
            if (k == key) return table[pos].val;
            pos = (pos + 1) & mask;
        }
    }

    bool reserve(size_t extra) {
        size_t need = count + extra;
        if (!table) {
            size_t c = 64;
            while (need * 10 >= c * 7) c <<= 1;
            return rehash(c);
        }
        if (need * 10 < cap * 7) return true;
        size_t c = cap;
        while (need * 10 >= c * 7) c <<= 1;
        return rehash(c);
    }

    bool set(uintptr_t key, void *val, bool overwrite = true) {
        if (!key) return false;
        if (!table) {
            if (!rehash(64)) return false;
        } else if ((count + 1) * 10 >= cap * 7) {
            if (!rehash(cap * 2)) return false;
        }
        const size_t mask = cap - 1;
        size_t pos = hashKey(key, shift);
        for (;;) {
            uintptr_t k = table[pos].key;
            if (!k) {
                table[pos] = {key, val};
                ++count;
                return true;
            }
            if (k == key) {
                if (overwrite || table[pos].val == nullptr) table[pos].val = val;
                return true;
            }
            pos = (pos + 1) & mask;
        }
    }

    bool remove(uintptr_t key) {
        if (!key || !table) return false;
        const size_t mask = cap - 1;
        size_t pos = hashKey(key, shift);
        for (;;) {
            uintptr_t k = table[pos].key;
            if (!k) return false;
            if (k == key) {
                size_t hole = pos;
                for (;;) {
                    pos = (pos + 1) & mask;
                    uintptr_t nk = table[pos].key;
                    if (!nk) {
                        table[hole] = {0, nullptr};
                        --count;
                        return true;
                    }
                    size_t ideal = hashKey(nk, shift);
                    if (((pos - ideal) & mask) >= ((pos - hole) & mask)) {
                        table[hole] = table[pos];
                        hole = pos;
                    }
                }
            }
            pos = (pos + 1) & mask;
        }
    }

    size_t usedBytes() const { return count * sizeof(Entry); }
    size_t reservedBytes() const { return cap * sizeof(Entry); }
    ~PtrMap() { std::free(table); }
};

struct NativeObjectStore {
    struct Page {
        void **slots = nullptr;
        // Direct non-owning backpointer from pool slot to live Lua XZObject userdata
        // so slot retirement succeeds even AFTER Lua GC atomic() clears weak table cacheRef.
        XZObject **udata = nullptr;
        uint64_t liveBits[kObjWordCount]{};
        uint64_t cleanupBits[kObjWordCount]{};
        uint64_t unityBits[kObjWordCount]{};
        std::vector<uint16_t> freeSlots;
        int nextSlot = 0;
        int live = 0;
        int nextAvail = -1;
        bool gcHeap = false;
    };

    // Unified GC-safe slot writer: never bare-write into a GC-heap fixed page.
    // Pass nullptr as object owner (matching IL2CPP internal non-object root barrier usage).
    static void writeSlot(const Metadata &api, Page *page, int s, void *obj) {
        if (page->gcHeap && api.store)
            api.store(nullptr, &page->slots[s], obj);
        else
            page->slots[s] = obj;
    }

    bool attachUdata(int index, XZObject *o) {
        if (!o || index < 0 || index >= count) return false;
        Page *page = pages[index >> kObjPageShift];
        if (!page->slots) return false;
        const int s = index & kObjPageMask;
        if (!testBit(page->liveBits, s)) return false;
        if (!page->udata) {
            page->udata = static_cast<XZObject **>(std::calloc(kObjPageSize, sizeof(XZObject *)));
            if (!page->udata) return false;
        }
        page->udata[s] = o;
        return true;
    }

    void detachUdata(int index, XZObject *o) {
        if (index < 0 || index >= count) return;
        Page *page = pages[index >> kObjPageShift];
        if (!page->udata) return;
        const int s = index & kObjPageMask;
        if (!o || page->udata[s] == o) page->udata[s] = nullptr;
    }

    XZObject *takeUdata(int index) {
        if (index < 0 || index >= count) return nullptr;
        Page *page = pages[index >> kObjPageShift];
        if (!page->udata) return nullptr;
        const int s = index & kObjPageMask;
        XZObject *o = page->udata[s];
        page->udata[s] = nullptr;
        return o;
    }

    static int findFreeBit(const uint64_t *bits) {
        for (int w = 0; w < kObjWordCount; ++w) {
            uint64_t freeMask = ~bits[w];
            if (freeMask != 0) {
                int b = 0;
                while ((freeMask & 1ull) == 0) { freeMask >>= 1; ++b; }
                return (w << 6) | b;
            }
        }
        return -1;
    }

    std::vector<Page *> pages;
    int count = 0;
    int available = -1;
    int spare = -1;
    int unityLive = 0;
    NativeReverseMap reverse;

    // 1-element object[] transfer box owned by ObjectTranslator (never freed by C++).
    uint32_t boxHandle = 0;
    void *boxPtr = nullptr;
    uint32_t arrayHeader = 0;
    int cacheRef = 0;
    void *unityObjClass = nullptr;
    bool active = false;

    static bool testBit(const uint64_t *bits, int s) {
        return (bits[s >> 6] & (1ull << (s & 63))) != 0;
    }
    static void setBit(uint64_t *bits, int s) {
        bits[s >> 6] |= (1ull << (s & 63));
    }
    static void clearBit(uint64_t *bits, int s) {
        bits[s >> 6] &= ~(1ull << (s & 63));
    }

    void *readBox() const {
        if (!boxPtr) return nullptr;
        void *obj = nullptr;
        std::memcpy(&obj, static_cast<const char *>(boxPtr) + arrayHeader, sizeof(void *));
        return obj;
    }

    void writeBox(void *obj) const {
        if (!boxPtr) return;
        const auto &api = runtime();
        if (!api.store) return;
        auto **slot = reinterpret_cast<void **>(static_cast<char *>(boxPtr) + arrayHeader);
        api.store(boxPtr, slot, obj);
    }

    bool isUnityObject(void *obj) const {
        if (!obj || !unityObjClass) return false;
        const auto &api = runtime();
        if (!api.klass || !api.classIsSubclassOf) return false;
        void *k = api.klass(obj);
        return k && api.classIsSubclassOf(k, unityObjClass, false);
    }

    int add(void *obj, bool trackReverse, bool managedCleanup) {
        const auto &api = runtime();
        if (available < 0) {
            auto *p = new(std::nothrow) Page;
            if (!p) return -1;
            try { pages.push_back(p); }
            catch (...) { delete p; return -1; }
            available = static_cast<int>(pages.size()) - 1;
        }
        int id = available;
        Page *page = pages[id];
        if (!page->slots) {
            page->slots = rootPagePool().acquire(api, page->gcHeap);
            if (!page->slots) {
                // Under native OOM, fall back to an already-backed spare page if present.
                if (spare >= 0 && spare != id && pages[spare]->slots) {
                    int prev = -1;
                    for (int cur = available; cur >= 0; prev = cur, cur = pages[cur]->nextAvail) {
                        if (cur == spare) {
                            if (prev >= 0) {
                                pages[prev]->nextAvail = pages[cur]->nextAvail;
                                pages[cur]->nextAvail = available;
                                available = cur;
                            }
                            break;
                        }
                    }
                    id = available;
                    page = pages[id];
                }
                if (!page->slots) return -1;
            }
        }
        if (id == spare) spare = -1;
        int s = -1;
        if (!page->freeSlots.empty()) {
            s = page->freeSlots.back();
            page->freeSlots.pop_back();
        } else if (page->nextSlot < kObjPageSize) {
            s = page->nextSlot++;
        } else {
            // Fallback scan if freeSlots previously hit OOM on push_back.
            s = findFreeBit(page->liveBits);
            if (s < 0) return -1;
        }
        writeSlot(api, page, s, obj);
        setBit(page->liveBits, s);
        if (managedCleanup) setBit(page->cleanupBits, s);
        else clearBit(page->cleanupBits, s);
        if (isUnityObject(obj)) {
            setBit(page->unityBits, s);
            ++unityLive;
        } else {
            clearBit(page->unityBits, s);
        }
        if (++page->live == kObjPageSize) {
            available = page->nextAvail;
            page->nextAvail = -1;
        }
        const int index = (id << kObjPageShift) | s;
        if (index >= count) count = index + 1;
        if (trackReverse && obj && !reverse.set(obj, index)) {
            void *discard = nullptr;
            bool discardCleanup = false;
            remove(index, discard, discardCleanup);
            return -1;
        }
        return index;
    }

    bool tryGet(int index, void *&outObj) const {
        if (index < 0 || index >= count) return false;
        const Page *page = pages[index >> kObjPageShift];
        if (!page->slots) return false;
        const int s = index & kObjPageMask;
        if (!testBit(page->liveBits, s)) return false;
        outObj = page->slots[s];
        return true;
    }

    bool hasManagedCleanup(int index) const {
        if (index < 0 || index >= count) return false;
        const Page *page = pages[index >> kObjPageShift];
        if (!page->slots) return false;
        const int s = index & kObjPageMask;
        return testBit(page->liveBits, s) && testBit(page->cleanupBits, s);
    }

    void markManagedCleanup(int index) {
        if (index < 0 || index >= count) return;
        Page *page = pages[index >> kObjPageShift];
        const int s = index & kObjPageMask;
        if (page->slots && testBit(page->liveBits, s)) setBit(page->cleanupBits, s);
    }

    bool replace(int index, void *newObj, void *&oldObj) {
        if (index < 0 || index >= count) return false;
        Page *page = pages[index >> kObjPageShift];
        if (!page->slots) return false;
        const int s = index & kObjPageMask;
        if (!testBit(page->liveBits, s)) return false;
        oldObj = page->slots[s];
        if (testBit(page->unityBits, s)) {
            clearBit(page->unityBits, s);
            --unityLive;
        }
        const auto &api = runtime();
        writeSlot(api, page, s, newObj);
        if (isUnityObject(newObj)) {
            setBit(page->unityBits, s);
            ++unityLive;
        }
        return true;
    }

    bool remove(int index, void *&oldObj, bool &hadCleanup, XZObject **outUdata = nullptr) {
        if (outUdata) *outUdata = nullptr;
        if (index < 0 || index >= count) return false;
        const int id = index >> kObjPageShift;
        Page *page = pages[id];
        if (!page->slots) return false;
        const int s = index & kObjPageMask;
        if (!testBit(page->liveBits, s)) return false;
        // Take the direct userdata backpointer BEFORE clearing the slot or freeing
        // page->udata on page drain so callers can always retire ud->receiver.
        if (page->udata) {
            if (outUdata) *outUdata = page->udata[s];
            page->udata[s] = nullptr;
        }
        oldObj = page->slots[s];
        hadCleanup = testBit(page->cleanupBits, s);
        const auto &api = runtime();
        writeSlot(api, page, s, nullptr);
        clearBit(page->liveBits, s);
        clearBit(page->cleanupBits, s);
        if (testBit(page->unityBits, s)) {
            clearBit(page->unityBits, s);
            --unityLive;
        }
        try { page->freeSlots.push_back(static_cast<uint16_t>(s)); }
        catch (...) {}
        if (page->live-- == kObjPageSize) {
            page->nextAvail = available;
            available = id;
        }
        if (page->live == 0) {
            page->nextSlot = 0;
            page->freeSlots.clear();
            if (page->udata) {
                std::free(page->udata);
                page->udata = nullptr;
            }
            if (spare < 0) {
                spare = id;
            } else {
                rootPagePool().release(api, page->slots, page->gcHeap);
                page->slots = nullptr;
                page->gcHeap = false;
            }
        }
        return true;
    }

    void clear() {
        const auto &api = runtime();
        for (Page *p : pages) {
            if (p->udata) { std::free(p->udata); p->udata = nullptr; }
            if (p->slots) rootPagePool().release(api, p->slots, p->gcHeap);
            delete p;
        }
        pages.clear();
        reverse.clear();
        count = 0;
        available = spare = -1;
        unityLive = 0;
    }

    size_t usedBytes() const {
        size_t n = reverse.usedBytes() + pages.size() * sizeof(Page);
        for (const Page *p : pages) {
            if (p->slots) n += static_cast<size_t>(p->live) * sizeof(void *);
            n += p->freeSlots.size() * sizeof(uint16_t);
        }
        return n;
    }

    size_t reservedBytes() const {
        size_t n = reverse.reservedBytes() + pages.capacity() * sizeof(Page *) + pages.size() * sizeof(Page);
        for (const Page *p : pages) {
            if (p->slots) n += kObjPageSize * sizeof(void *);
            n += p->freeSlots.capacity() * sizeof(uint16_t);
        }
        return n;
    }

    ~NativeObjectStore() { clear(); }
};

} // namespace

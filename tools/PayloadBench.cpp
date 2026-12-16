// Storage A/B only. Both arms use the same production Lua VM, metatable,
// checked values and frame sizes. Neither arm stores managed references.
#include "ByValPayloadPool.h"
#include <windows.h>
#include <chrono>
#include <cstdio>
#include <cassert>
#include <new>
#include <cstring>

using Pool = zlua::ByValPayloadPool;
using Clock = std::chrono::steady_clock;
using State = void*;

static HMODULE dll;
template<class T> T api(const char* name) {
    auto f = GetProcAddress(dll, name);
    assert(f);
    return reinterpret_cast<T>(f);
}

template<bool pooled, int size> void sample(int trial) {
    auto close = api<void(*)(State)>("lua_close");
    auto check = api<int(*)(State,int)>("lua_checkstack");
    auto resize = api<void(*)(State,int)>("lua_settop");
    auto push = api<unsigned char*(*)(State,unsigned,int)>("xlua_pushstruct");
    auto ref = api<int(*)(State,int)>("luaL_ref");
    auto table = api<void(*)(State,int,int)>("lua_createtable");
    auto gc = api<int(*)(State,int,int)>("lua_gc");
    auto L = api<State(*)()>("luaL_newstate")();
    constexpr int count=512, frames=600;
    assert(L && check(L,count+8));
    table(L,0,0);
    int mt=ref(L,-1001000);
    using Handle = Pool::Handle;
    Pool pool;
    unsigned char* data[count];
    unsigned long long checksum=0;
    size_t peak=0, live=0, pending=0, luaPeak=0;
    auto start=Clock::now();
    for (int f=0; f<frames; ++f) {
        for (int i=0;i<count;++i) {
            // xlua_pushstruct returns the start of the xLua two-word header.
            auto p=push(L,pooled?sizeof(Handle):size,mt);
            assert(p && *reinterpret_cast<unsigned*>(p)==UINT_MAX);
            data[i]=p+8;
            if constexpr (pooled) new(data[i]) Handle(pool.Allocate(size));
            auto bytes=pooled?pool.GetData(*reinterpret_cast<Handle*>(data[i])):data[i];
            memset(bytes, (i+f)&255, size);
        }
        auto full=pool.GetStats();
        if (full.reservedBytes>peak) peak=full.reservedBytes;
        if (full.liveSlots>live) live=full.liveSlots;
        size_t heap=gc(L,3,0)*1024ull+gc(L,4,0);
        if (heap>luaPeak) luaPeak=heap;
        for (int i=0;i<count;++i) {
            auto h=reinterpret_cast<Handle*>(data[i]);
            auto bytes=pooled?pool.GetData(*h):data[i];
            for (int j=0;j<size;++j) checksum+=bytes[j];
            if constexpr (pooled) { pool.Retire(*h); h->~Handle(); }
        }
        resize(L,0);
        if constexpr (pooled) {
            pending=pool.GetStats().pendingSlots;
            assert(pending==count && pool.GetStats().liveSlots==0);
            pool.DrainRetired();
            assert(pool.GetStats().pendingSlots==0);
        }
    }
    double ns=std::chrono::duration<double,std::nano>(Clock::now()-start).count()/(count*frames);
    assert(checksum==1275ull*count*frames*size/10);
    gc(L,2,0);
    auto s=pool.GetStats();
    assert(!s.liveSlots && !s.pendingSlots && s.pages<=1);
    close(L);
    pool.BeginShutdown();
    pool.Clear();
    assert(pool.GetStats().reservedBytes==0);
    printf("%d,%d,%d,%.4f,%zu,%zu,%zu,%zu,%zu,%zu,%llu\n",trial,size,pooled,ns,
           luaPeak,peak,live,pending,s.reservedBytes,s.allocatedPages,checksum);
}

template<int N> void pair(int trial) {
    if (trial%2) { sample<true,N>(trial); sample<false,N>(trial); }
    else { sample<false,N>(trial); sample<true,N>(trial); }
}

int wmain(int argc, wchar_t** argv) {
    assert(argc==2);
    dll=LoadLibraryW(argv[1]);
    assert(dll);
    puts("trial,bytes,pooled,ns,luaPeak,poolPeak,live,pending,reservedAfterDrain,pagesAllocated,checksum");
    for (int k=0;k<10;k++) { pair<12>(k); pair<32>(k); pair<64>(k); }
}

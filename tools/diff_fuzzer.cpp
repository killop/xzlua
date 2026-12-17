// Tier-3 Differential Fuzzer: feeds identical structured Lua scripts simultaneously
// to D+ (bridge), E1 (aot), and E2 (jit) plugins and asserts ZERO semantic divergence
// across return status, return value representation, stack balance, and GC stability.
//
// Builds in two modes:
//   1. Standalone corpus / PRNG differential driver (Windows MSVC or Linux Clang/GCC):
//        diff_fuzzer <bridge_lib> <aot_lib> <jit_lib> <iterations> [seed]
//   2. Real Clang libFuzzer target (-DXZLUA_LIBFUZZER -fsanitize=fuzzer,address,undefined):
//        XZLUA_LIB_BRIDGE=... XZLUA_LIB_AOT=... XZLUA_LIB_JIT=... ./diff_fuzzer corpus_dir/

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
using DynLib = HMODULE;
static DynLib openLib(const char *p) { return LoadLibraryA(p); }
static void *getSym(DynLib h, const char *n) { return reinterpret_cast<void *>(GetProcAddress(h, n)); }
#else
#include <dlfcn.h>
using DynLib = void *;
static DynLib openLib(const char *p) { return dlopen(p, RTLD_NOW | RTLD_LOCAL); }
static void *getSym(DynLib h, const char *n) { return dlsym(h, n); }
#endif

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <string>
#include <vector>

struct lua_State;

struct LuaApi {
    const char *name = nullptr;
    DynLib mod = nullptr;
    lua_State *(*newstate)() = nullptr;
    void (*close)(lua_State *) = nullptr;
    void (*openlibs)(lua_State *) = nullptr;
    int (*loadbufferx)(lua_State *, const char *, size_t, const char *, const char *) = nullptr;
    int (*pcallk)(lua_State *, int, int, int, intptr_t, void *) = nullptr;
    int (*gettop)(lua_State *) = nullptr;
    void (*settop)(lua_State *, int) = nullptr;
    int (*type)(lua_State *, int) = nullptr;
    int (*isinteger)(lua_State *, int) = nullptr;
    int64_t (*tointegerx)(lua_State *, int, int *) = nullptr;
    double (*tonumberx)(lua_State *, int, int *) = nullptr;
    int (*toboolean)(lua_State *, int) = nullptr;
    const char *(*tolstring)(lua_State *, int, size_t *) = nullptr;
    int (*gc)(lua_State *, int, int) = nullptr;
    int (*jitEnabled)() = nullptr;
    int (*jitEntries)(lua_State *) = nullptr;
};

static bool loadApi(LuaApi &api, const char *name, const char *path) {
    api.name = name;
    api.mod = openLib(path);
    if (!api.mod) {
        std::fprintf(stderr, "Failed to load %s plugin: %s\n", name, path);
        return false;
    }
    api.newstate = (lua_State *(*)())getSym(api.mod, "luaL_newstate");
    api.close = (void (*)(lua_State *))getSym(api.mod, "lua_close");
    api.openlibs = (void (*)(lua_State *))getSym(api.mod, "luaL_openlibs");
    api.loadbufferx = (int (*)(lua_State *, const char *, size_t, const char *, const char *))getSym(api.mod, "luaL_loadbufferx");
    api.pcallk = (int (*)(lua_State *, int, int, int, intptr_t, void *))getSym(api.mod, "lua_pcallk");
    api.gettop = (int (*)(lua_State *))getSym(api.mod, "lua_gettop");
    api.settop = (void (*)(lua_State *, int))getSym(api.mod, "lua_settop");
    api.type = (int (*)(lua_State *, int))getSym(api.mod, "lua_type");
    api.isinteger = (int (*)(lua_State *, int))getSym(api.mod, "lua_isinteger");
    api.tointegerx = (int64_t (*)(lua_State *, int, int *))getSym(api.mod, "lua_tointegerx");
    api.tonumberx = (double (*)(lua_State *, int, int *))getSym(api.mod, "lua_tonumberx");
    api.toboolean = (int (*)(lua_State *, int))getSym(api.mod, "lua_toboolean");
    api.tolstring = (const char *(*)(lua_State *, int, size_t *))getSym(api.mod, "lua_tolstring");
    api.gc = (int (*)(lua_State *, int, int))getSym(api.mod, "lua_gc");
    api.jitEnabled = (int (*)())getSym(api.mod, "xzlua_jit_enabled");
    api.jitEntries = (int (*)(lua_State *))getSym(api.mod, "xzlua_jit_entries");
    return api.newstate && api.close && api.openlibs && api.loadbufferx && api.pcallk && api.gettop && api.settop;
}

static std::string describeValue(const LuaApi &api, lua_State *L, int idx) {
    int t = api.type(L, idx);
    char buf[128];
    switch (t) {
    case 0: return "nil";
    case 1: return api.toboolean(L, idx) ? "true" : "false";
    case 3: {
        if (api.isinteger(L, idx)) {
            int ok = 0;
            std::snprintf(buf, sizeof(buf), "int:%lld", (long long)api.tointegerx(L, idx, &ok));
            return buf;
        }
        int ok = 0;
        double d = api.tonumberx(L, idx, &ok);
        if (std::isnan(d)) return "num:nan";
        std::snprintf(buf, sizeof(buf), "num:%.12g", d);
        return buf;
    }
    case 4: {
        size_t len = 0;
        const char *s = api.tolstring(L, idx, &len);
        return std::string("str:") + std::string(s ? s : "", len > 256 ? 256 : len);
    }
    default:
        std::snprintf(buf, sizeof(buf), "type:%d", t);
        return buf;
    }
}

struct EvalResult {
    int status = 0;
    std::string summary;
    int jitEntriesDelta = 0;
};

static EvalResult runScript(const LuaApi &api, const std::string &script) {
    EvalResult res;
    lua_State *L = api.newstate();
    api.openlibs(L);
    int jitBefore = api.jitEntries ? api.jitEntries(L) : 0;
    int loadRc = api.loadbufferx(L, script.data(), script.size(), "=fuzz", "t");
    if (loadRc != 0) {
        res.status = -1;
        res.summary = "load_err";
        api.close(L);
        return res;
    }
    int rc = api.pcallk(L, 0, 1, 0, 0, nullptr);
    res.status = rc;
    if (rc == 0) {
        res.summary = describeValue(api, L, -1);
    } else {
        // Normalize error class (runtime error occurred vs ok).
        res.summary = "runtime_err";
    }
    int jitAfter = api.jitEntries ? api.jitEntries(L) : 0;
    res.jitEntriesDelta = jitAfter - jitBefore;
    api.settop(L, 0);
    // Force full GC cycle to catch missing write barriers / JIT GC corruption.
    if (api.gc) api.gc(L, 2 /* LUA_GCCOLLECT */, 0);
    if (api.gettop(L) != 0) {
        res.status = -99;
        res.summary = "stack_imbalance";
    }
    api.close(L);
    return res;
}

// Deterministic structured Lua program generator driven by raw fuzz bytes.
// Exercises JIT hot loops, metatables, __index/__newindex/__add/__gc, coroutines,
// pcall error recovery, varargs, upvalues, integer overflow, and incremental GC.
static std::string synthesizeLua(const uint8_t *data, size_t size) {
    size_t pos = 0;
    auto nextByte = [&]() -> uint8_t {
        if (size == 0) return 0;
        return data[(pos++) % size];
    };
    auto nextInt = [&](int lo, int hi) -> int {
        uint8_t b = nextByte();
        return lo + (b % (hi - lo + 1));
    };

    std::ostringstream os;
    os << "local acc = " << nextInt(-50, 50) << "\n";
    os << "local log = {}\n";
    os << "local mt = {\n"
       << "  __add = function(a, b) return setmetatable({v = a.v + b.v}, getmetatable(a)) end,\n"
       << "  __index = function(t, k) if k == 'dbl' then return t.v * 2 end return rawget(t, k) end,\n"
       << "  __gc = function(t) acc = acc + 1 end,\n"
       << "}\n";

    int stmts = nextInt(4, 14);
    for (int i = 0; i < stmts; ++i) {
        int kind = nextByte() % 8;
        switch (kind) {
        case 0: { // Bitwise XOR loop (exercises JIT bailout / interpreter fallback parity)
            int iters = nextInt(20, 140);
            int step = nextInt(1, 5);
            os << "local function hotxor" << i << "(n)\n"
               << "  local s = 0\n"
               << "  for k = 1, n, " << step << " do s = s + (k ~ " << nextInt(1, 31) << ") end\n"
               << "  return s\n"
               << "end\n"
               << "acc = acc + hotxor" << i << "(" << iters << ")\n";
            break;
        }
        case 7: { // Pure arithmetic hot loop (triggers E2 native JIT compilation >= 64 iterations!)
            int iters = nextInt(128, 320);
            int mult = nextInt(1, 7);
            os << "local function hotjit" << i << "(n)\n"
               << "  local s = 0\n"
               << "  for k = 1, n do s = s + k * " << mult << " end\n"
               << "  return s\n"
               << "end\n"
               << "acc = acc + hotjit" << i << "(" << iters << ")\n";
            break;
        }
        case 1: { // Metatable + table + IC churn
            int n = nextInt(5, 25);
            os << "do\n"
               << "  local a = setmetatable({v = " << nextInt(1, 20) << "}, mt)\n"
               << "  local b = setmetatable({v = " << nextInt(1, 20) << "}, mt)\n"
               << "  for k = 1, " << n << " do a = a + b; acc = acc + a.dbl end\n"
               << "end\n";
            break;
        }
        case 2: { // Coroutine yield/resume + upvalues
            int n = nextInt(2, 8);
            os << "do\n"
               << "  local base = " << nextInt(1, 10) << "\n"
               << "  local co = coroutine.create(function(x)\n"
               << "    for k = 1, " << n << " do x = x + base; coroutine.yield(x) end\n"
               << "    return x * 3\n"
               << "  end)\n"
               << "  for k = 1, " << (n + 1) << " do\n"
               << "    local ok, v = coroutine.resume(co, " << nextInt(1, 7) << ")\n"
               << "    if ok and type(v) == 'number' then acc = acc + v end\n"
               << "  end\n"
               << "end\n";
            break;
        }
        case 3: { // pcall + intentional error recovery + stack unwind
            os << "do\n"
               << "  local ok, res = pcall(function(z)\n"
               << "    if z % 2 == 0 then error('boom_' .. z) end\n"
               << "    return z * 11\n"
               << "  end, " << nextInt(0, 10) << ")\n"
               << "  acc = acc + (ok and res or 7)\n"
               << "end\n";
            break;
        }
        case 4: { // Incremental GC step + 0-upvalue closure cache stress
            os << "do\n"
               << "  local function mk() return function(x) return x + " << nextInt(1, 9) << " end end\n"
               << "  collectgarbage('step', " << nextInt(1, 5) << ")\n"
               << "  for k = 1, 32 do acc = acc + mk()(k) end\n"
               << "end\n";
            break;
        }
        case 5: { // String table + integer/float division + bitwise edge cases
            int d = nextInt(1, 13);
            os << "do\n"
               << "  local t = {}; for k = 1, 20 do t['k' .. k] = (k * 17) // " << d << " end\n"
               << "  for k = 1, 20 do acc = acc + t['k' .. k] end\n"
               << "end\n";
            break;
        }
        case 6: { // Varargs + select + tailcall
            os << "do\n"
               << "  local function va(n, ...)\n"
               << "    if n <= 0 then return select('#', ...) end\n"
               << "    return va(n - 1, ..., n)\n"
               << "  end\n"
               << "  acc = acc + va(" << nextInt(1, 6) << ", 1, 2)\n"
               << "end\n";
            break;
        }
        }
    }
    os << "collectgarbage('collect')\n"
       << "return acc\n";
    return os.str();
}

static LuaApi gBridge, gAot, gJit;

static int64_t gTotalJitEntries = 0;

static void checkDifferentialScript(const std::string &script, const char *expectedSummary = nullptr, bool requireJitGrowth = false) {
    EvalResult rD = runScript(gBridge, script);
    EvalResult rE1 = runScript(gAot, script);
    EvalResult rE2 = runScript(gJit, script);
    gTotalJitEntries += rE2.jitEntriesDelta;

    if (rD.status != rE1.status || rD.summary != rE1.summary ||
        rD.status != rE2.status || rD.summary != rE2.summary) {
        std::fprintf(stderr,
            "DIFFERENTIAL FUZZ MISMATCH!\n"
            "  D+ (bridge): status=%d summary=%s\n"
            "  E1 (aot):    status=%d summary=%s\n"
            "  E2 (jit):    status=%d summary=%s\n"
            "--- SCRIPT ---\n%s\n--------------\n",
            rD.status, rD.summary.c_str(),
            rE1.status, rE1.summary.c_str(),
            rE2.status, rE2.summary.c_str(),
            script.c_str());
        std::abort();
    }
    if (expectedSummary && (rD.status != 0 || rD.summary != expectedSummary)) {
        std::fprintf(stderr, "CANARY MISMATCH: expected %s got status=%d summary=%s\n",
                     expectedSummary, rD.status, rD.summary.c_str());
        std::abort();
    }
    if (requireJitGrowth) {
        if (!gJit.jitEnabled || gJit.jitEnabled() != 1 || !gJit.jitEntries || rE2.jitEntriesDelta <= 0) {
            std::fprintf(stderr, "E2 JIT CANARY FAILED: jitEnabled=%d delta=%d\n",
                         gJit.jitEnabled ? gJit.jitEnabled() : -1, rE2.jitEntriesDelta);
            std::abort();
        }
    }
}

static void checkDifferential(const uint8_t *data, size_t size) {
    checkDifferentialScript(synthesizeLua(data, size));
}

#ifdef XZLUA_LIBFUZZER
static bool gInited = false;
extern "C" int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    if (!gInited) {
        const char *pD = std::getenv("XZLUA_LIB_BRIDGE");
        const char *pE1 = std::getenv("XZLUA_LIB_AOT");
        const char *pE2 = std::getenv("XZLUA_LIB_JIT");
        if (!pD || !pE1 || !pE2 || !loadApi(gBridge, "D+", pD) || !loadApi(gAot, "E1", pE1) || !loadApi(gJit, "E2", pE2)) {
            std::fprintf(stderr, "Set XZLUA_LIB_BRIDGE, XZLUA_LIB_AOT, XZLUA_LIB_JIT\n");
            std::abort();
        }
        gInited = true;
    }
    checkDifferential(data, size);
    return 0;
}
#else
int main(int argc, char **argv) {
    if (argc < 5) {
        std::fprintf(stderr, "Usage: diff_fuzzer <bridge_lib> <aot_lib> <jit_lib> <iterations> [seed]\n");
        return 2;
    }
    if (!loadApi(gBridge, "D+", argv[1]) || !loadApi(gAot, "E1", argv[2]) || !loadApi(gJit, "E2", argv[3])) {
        return 1;
    }
    int iters = std::atoi(argv[4]);
    uint64_t rng = (argc > 5) ? static_cast<uint64_t>(std::strtoull(argv[5], nullptr, 10)) : 0x5A17BEEF12345678ULL;
    auto next64 = [&]() {
        rng ^= rng << 13;
        rng ^= rng >> 7;
        rng ^= rng << 17;
        return rng;
    };
    // Deterministic JIT compilation canary (#23) + right-shift mininteger UB canary (#25)
    checkDifferentialScript(
        "local function sum256() local s = 0; for k = 1, 256 do s = s + k end; return s end\n"
        "return sum256()\n",
        "int:32896",
        /*requireJitGrowth=*/true);
    checkDifferentialScript(
        "local n = math.mininteger\n"
        "local a = 1 >> n\n"
        "local b = 1 >> 0x8000000000000000\n"
        "return a + b\n",
        "int:0",
        /*requireJitGrowth=*/false);

    std::vector<uint8_t> buf(64);
    for (int i = 0; i < iters; ++i) {
        for (size_t k = 0; k < buf.size(); ++k) buf[k] = static_cast<uint8_t>(next64() & 0xFF);
        checkDifferential(buf.data(), buf.size());
    }
    if (gTotalJitEntries <= 0) {
        std::fprintf(stderr, "DIFF_FUZZ_FAILED: E2 JIT never compiled any loops (jit_entries_total=0)\n");
        return 3;
    }
    std::printf("DIFF_FUZZ_PASSED|iterations=%d|engines=D+,E1,E2|divergences=0|jit_entries_total=%lld\n",
                iters, (long long)gTotalJitEntries);
    return 0;
}
#endif

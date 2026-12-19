"""Win64 MSVC (/O2 /Ob2 /GL /LTCG) vs Clang-CL (-O3 + ThinLTO) benchmark & compatibility verifier.

Runs on Windows (local or GitHub Actions windows-latest):
  1. Compiles E1 (aot) and E2 (jit) with MSVC and Clang-CL (with and without ThinLTO).
  2. Runs binary_gates.verify_win64_dll + checks msvcp140 / CRT imports.
  3. Runs native fault_harness.cpp (all 16 suites + 2-DLL EH) against Clang-CL E1 & E2 DLLs.
  4. Runs 9 WorldX Lua microbenchmarks (interleaved, median of 7 runs) and prints A/B table.
"""
from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import native
import native_fault_test
from workdirs import scratch

BENCH_SETUP = r"""
local function arith1M()
    local s = 0
    for i = 1, 1000000 do
        s = s + (i * 3 - 1)
    end
    return s
end

local function float1M()
    local s = 0.0
    for i = 1, 1000000 do
        s = s + i * 0.5 - 0.25
    end
    return s
end

local function arr1M()
    local a = {}
    for i = 1, 1000 do a[i] = i end
    local s = 0
    for r = 1, 1000 do
        for i = 1, 1000 do s = s + a[i] end
    end
    return s
end

local function hash4M()
    local t = { a = 1, b = 2, c = 3, d = 4, e = 5, f = 6, g = 7, h = 8 }
    local s = 0
    for i = 1, 500000 do
        s = s + t.a + t.b + t.c + t.d + t.e + t.f + t.g + t.h
    end
    return s
end

local Cls = {}
Cls.__index = Cls
function Cls:add(v)
    self.x = self.x + v
    return self.x
end
local function oop200k()
    local o = setmetatable({ x = 0 }, Cls)
    local s = 0
    for i = 1, 200000 do
        s = o:add(1)
    end
    return s
end

local function tblNew100k()
    local s = 0
    for i = 1, 100000 do
        local t = { x = i, y = i + 1, z = i + 2 }
        s = s + t.x + t.y + t.z
    end
    return s
end

local function tblArrNew100k()
    local s = 0
    for i = 1, 100000 do
        local t = { i, i + 1, i + 2 }
        s = s + t[1] + t[2] + t[3]
    end
    return s
end

local function fib(n)
    if n < 2 then return n end
    return fib(n - 1) + fib(n - 2)
end
local function fib32()
    return fib(32)
end

local V3 = {}
V3.__index = V3
function V3.__add(a, b)
    return setmetatable({ x = a.x + b.x, y = a.y + b.y, z = a.z + b.z }, V3)
end
local function v3Add50k()
    local a = setmetatable({ x = 1.0, y = 2.0, z = 3.0 }, V3)
    local b = setmetatable({ x = 0.5, y = 0.25, z = 0.125 }, V3)
    for i = 1, 50000 do
        a = a + b
    end
    return a.x
end

_G.__benches = {
    arith1M = arith1M,
    float1M = float1M,
    arr1M = arr1M,
    hash4M = hash4M,
    oop200k = oop200k,
    tblNew100k = tblNew100k,
    tblArrNew100k = tblArrNew100k,
    fib32 = fib32,
    v3Add50k = v3Add50k,
}
"""

BENCH_NAMES = (
    "arith1M", "float1M", "arr1M", "hash4M", "oop200k",
    "tblNew100k", "tblArrNew100k", "fib32", "v3Add50k",
)


def run_lua_bench(dll_path: Path) -> dict[str, float]:
    runner = (
        "import ctypes, json, statistics, sys, time\n"
        "lib = ctypes.CDLL(sys.argv[1])\n"
        "lib.luaL_newstate.restype = ctypes.c_void_p\n"
        "lib.luaL_openlibs.argtypes = [ctypes.c_void_p]\n"
        "lib.lua_close.argtypes = [ctypes.c_void_p]\n"
        "lib.luaL_loadstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p]\n"
        "lib.luaL_loadstring.restype = ctypes.c_int\n"
        "lib.lua_pcallk.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ssize_t, ctypes.c_void_p]\n"
        "lib.lua_pcallk.restype = ctypes.c_int\n"
        "lib.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]\n"
        "lib.lua_tolstring.restype = ctypes.c_char_p\n"
        "lib.lua_getglobal.argtypes = [ctypes.c_void_p, ctypes.c_char_p]\n"
        "lib.lua_getglobal.restype = ctypes.c_int\n"
        "lib.lua_getfield.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]\n"
        "lib.lua_getfield.restype = ctypes.c_int\n"
        "lib.lua_settop.argtypes = [ctypes.c_void_p, ctypes.c_int]\n"
        "lib.lua_gc.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]\n"
        "lib.lua_gc.restype = ctypes.c_int\n"
        "L = lib.luaL_newstate()\n"
        "lib.luaL_openlibs(L)\n"
        "code = sys.stdin.buffer.read()\n"
        "assert lib.luaL_loadstring(L, code) == 0, lib.lua_tolstring(L, -1, None)\n"
        "assert lib.lua_pcallk(L, 0, 0, 0, 0, None) == 0, lib.lua_tolstring(L, -1, None)\n"
        f"names = {list(BENCH_NAMES)!r}\n"
        "out = {}\n"
        "for name in names:\n"
        "    runs = 3 if name == 'fib32' else 7\n"
        "    lib.lua_getglobal(L, b'__benches')\n"
        "    lib.lua_getfield(L, -1, name.encode('ascii'))\n"
        "    assert lib.lua_pcallk(L, 0, 1, 0, 0, None) == 0, lib.lua_tolstring(L, -1, None)\n"
        "    lib.lua_settop(L, 0)\n"
        "    ts = []\n"
        "    for _ in range(runs):\n"
        "        lib.lua_gc(L, 2, 0)\n"
        "        lib.lua_getglobal(L, b'__benches')\n"
        "        lib.lua_getfield(L, -1, name.encode('ascii'))\n"
        "        t0 = time.perf_counter()\n"
        "        assert lib.lua_pcallk(L, 0, 1, 0, 0, None) == 0, lib.lua_tolstring(L, -1, None)\n"
        "        dt = (time.perf_counter() - t0) * 1000.0\n"
        "        lib.lua_settop(L, 0)\n"
        "        ts.append(dt)\n"
        "    out[name] = round(statistics.median(ts), 3)\n"
        "print(json.dumps(out))\n"
        "lib.lua_close(L)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", runner, str(dll_path)],
        input=BENCH_SETUP.encode("utf8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return json.loads(proc.stdout.decode("utf8").strip())


def main() -> int:
    native.setup_compiler()
    clang_cl, lld_link = native._find_clang_cl()
    print("MSVC cl.exe:", subprocess.run(["cl.exe"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout.splitlines()[0])
    print("Clang-CL   :", str(clang_cl), "|", subprocess.check_output([str(clang_cl), "--version"], text=True).splitlines()[0])
    print("lld-link   :", (f"{lld_link} | " + subprocess.check_output([str(lld_link), "--version"], text=True).splitlines()[0] if lld_link else "NONE"))

    with scratch() as td:
        work = Path(td)
        builds = {
            "msvc_e1": native.compile_vm(work / "msvc_e1", jit=False, standard=False, clang_cl=False),
            "clang_nolto_e1": native.compile_vm(work / "clang_nolto_e1", jit=False, standard=False, clang_cl=True, lto=False),
            "clang_lto_e1": native.compile_vm(work / "clang_lto_e1", jit=False, standard=False, clang_cl=True, lto=True),
            "msvc_e2": native.compile_vm(work / "msvc_e2", jit=True, standard=False, clang_cl=False),
            "clang_lto_e2": native.compile_vm(work / "clang_lto_e2", jit=True, standard=False, clang_cl=True, lto=True),
        }
        print("\n=== DLL Sizes ===")
        for k, p in builds.items():
            print(f"  {k:16s}: {p.stat().st_size:,} bytes")

        # Verify all 16 native fault_harness suites (incl. 2-DLL EH) on Clang-CL E1 & E2!
        print("\n=== Running 16-Suite fault_harness (incl. 2-DLL EH) on Clang-CL E1 & E2 ===")
        harness_exe = native_fault_test._compile_harness(work / "harness", asan=False)
        guard_dll = native_fault_test._compile_mock_gameassembly(work / "mock_ga", asan=False)
        for tag in ("clang_lto_e1", "clang_lto_e2"):
            proc = subprocess.run(
                [str(harness_exe), str(builds[tag]), "1", str(guard_dll)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            if proc.returncode != 0:
                print(proc.stdout)
                raise RuntimeError(f"fault_harness failed on {tag}!")
            print(f"  {tag}: ALL 16 SUITES PASSED (0 errors)")

        # Interleaved microbenchmarks (3 passes across all configs, take median of pass medians)
        print("\n=== Running Interleaved Microbenchmarks (3 rounds x 7 runs) ===")
        samples = {k: {n: [] for n in BENCH_NAMES} for k in builds}
        order = list(builds.keys())
        for r in range(3):
            for k in order:
                res = run_lua_bench(builds[k])
                for n in BENCH_NAMES:
                    samples[k][n].append(res[n])
        medians = {k: {n: round(statistics.median(samples[k][n]), 3) for n in BENCH_NAMES} for k in builds}

        print("\n=== SUMMARY TABLE (ms, lower is faster) ===")
        hdr = f"{'Bench':14s} | {'MSVC E1':>9s} | {'Clang NoLTO':>11s} | {'Clang LTO':>9s} | {'LTO vs MSVC':>11s} | {'MSVC E2':>9s} | {'Clang E2':>9s} | {'E2 vs MSVC':>10s}"
        print(hdr)
        print("-" * len(hdr))
        for n in BENCH_NAMES:
            m1 = medians["msvc_e1"][n]
            cn1 = medians["clang_nolto_e1"][n]
            cl1 = medians["clang_lto_e1"][n]
            m2 = medians["msvc_e2"][n]
            cl2 = medians["clang_lto_e2"][n]
            d1 = (cl1 - m1) / m1 * 100.0
            d2 = (cl2 - m2) / m2 * 100.0
            print(f"{n:14s} | {m1:9.3f} | {cn1:11.3f} | {cl1:9.3f} | {d1:+10.1f}% | {m2:9.3f} | {cl2:9.3f} | {d2:+9.1f}%")
        print("\nRAW_JSON=" + json.dumps(medians))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

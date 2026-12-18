"""Build and live-execute -DXZLUA_COMPAT_5_1 (WorldX #3) across D+ (bridge) and E1 (aot),
and verify default builds preserve strict Lua 5.3.5 semantics."""
import ctypes
import json
import os
from pathlib import Path

from freeze import check
import funplus_upm
import native
from workdirs import scratch

COMPAT51_LUA_SCRIPT = r"""
-- 1. Lua 5.1 table __eq rule: only invoke __eq when BOTH tables share the exact same __eq function
local mtQ = {
    __eq = function(a, b)
        if b.w == nil then error("Quaternion.__eq called against Vector3!") end
        return a.x == b.x and a.y == b.y and a.z == b.z and a.w == b.w
    end
}
local mtV = {
    __eq = function(a, b)
        return a.x == b.x and a.y == b.y and a.z == b.z
    end
}
local q1 = setmetatable({x=1, y=2, z=3, w=4}, mtQ)
local q2 = setmetatable({x=1, y=2, z=3, w=4}, mtQ)
local q3 = setmetatable({x=1, y=2, z=3, w=9}, mtQ)
local v3 = setmetatable({x=1, y=2, z=3}, mtV)
local plain = {x=1, y=2, z=3, w=4}
assert((q1 == v3) == false, "5.1 __eq: Quaternion == Vector3 must be false without throwing")
assert((v3 == q1) == false, "5.1 __eq: Vector3 == Quaternion must be false without throwing")
assert((q1 == plain) == false, "5.1 __eq: table with __eq == plain table must be false")
assert((plain == q1) == false, "5.1 __eq: plain table == table with __eq must be false")
assert((q1 == q2) == true, "5.1 __eq: same __eq equal values must be true")
assert((q1 == q3) == false, "5.1 __eq: same __eq unequal values must be false")

-- 2. Permissive table.insert / table.remove + table.maxn / table.new / table.clear
local t = {10, 20}
table.insert(t, 10, 99)
assert(t[10] == 99 and t[1] == 10 and t[2] == 20, "5.1 table.insert pos > #t+1 failed")
table.insert(t, 0, 77)
assert(t[0] == 77 and t[1] == 10 and t[2] == 20, "5.1 table.insert pos <= 0 failed")
table.insert(t, 2, 15)
assert(t[1] == 10 and t[2] == 15 and t[3] == 20, "5.1 normal table.insert shift failed")

assert(table.remove({}) == nil, "5.1 table.remove({}) failed")
assert(table.remove({}, 1) == nil, "5.1 table.remove({}, 1) failed")
assert(table.remove({1, 2}, 99) == nil, "5.1 table.remove(t, 99) failed")
assert(table.remove({1, 2}, 0) == nil, "5.1 table.remove(t, 0) failed")
local r = {10, 20, 30}
assert(table.remove(r, 2) == 20 and r[1] == 10 and r[2] == 30 and r[3] == nil, "5.1 normal table.remove failed")

assert(table.maxn({[1]=1, [10]=2}) == 10, "5.1 table.maxn failed")
local nt = table.new(8, 4)
assert(type(nt) == "table", "table.new did not return table")
nt[1] = "a"; nt.k = "b"
table.clear(nt)
assert(next(nt) == nil, "table.clear did not empty table")

-- 3. luaL_checkinteger finite float truncation
assert(string.format("%d %x", 1.9, 15.7) == "1 f", "5.1 string.format float truncation failed")
assert(string.sub("abcdef", 1.8, 3.9) == "abc", "5.1 string.sub float truncation failed")
assert(math.random(1.2, 1.9) == 1, "5.1 math.random float truncation failed")
assert(not pcall(string.format, "%d", "not_a_number"), "5.1 checkinteger accepted non-numeric string")
assert(not pcall(string.format, "%d", 1/0), "5.1 checkinteger accepted +inf")
assert(not pcall(string.format, "%d", 0/0), "5.1 checkinteger accepted NaN")

-- 4. Legacy stdlib + LuaJIT bit.*
assert(math.mod(7, 3) == 1, "5.1 math.mod failed")
assert(math.pow(2, 3) == 8, "5.1 math.pow failed")
assert(math.log10(100) == 2, "5.1 math.log10 failed")
local a, b, c = unpack({10, 20, 30})
assert(a == 10 and b == 20 and c == 30, "5.1 unpack failed")
assert(loadstring("return 6 * 7")() == 42, "5.1 loadstring failed")

assert(type(bit) == "table" and require("bit") == bit, "bit library missing")
assert(bit.tobit(0xffffffff) == -1, "bit.tobit(-1) failed")
assert(bit.tobit(4294967296.0 + 5.0) == 5, "bit.tobit large float wrap failed")
assert(bit.bnot(0) == -1 and bit.bnot(-1) == 0, "bit.bnot failed")
assert(bit.band(0xF0, 0x3C, 0x1F) == 0x10, "bit.band failed")
assert(bit.bor(0x1, 0x2, 0x4) == 0x7, "bit.bor failed")
assert(bit.bxor(0xFF, 0x0F) == 0xF0, "bit.bxor failed")
assert(bit.lshift(1, 31) == -2147483648, "bit.lshift(1,31) failed")
assert(bit.rshift(-1, 24) == 0xFF, "bit.rshift logical shift failed")
assert(bit.arshift(-16, 2) == -4, "bit.arshift negative sign-extend failed")
assert(bit.arshift(16, 2) == 4, "bit.arshift positive failed")
assert(bit.rol(0x12345678, 8) == 0x34567812, "bit.rol failed")
assert(bit.ror(0x12345678, 8) == -2012072874 + 0x78123456 + 2012072874, "bit.ror sanity")
assert(bit.ror(0x12345678, 4) == bit.tobit(0x81234567), "bit.ror(4) failed")
assert(bit.bswap(0x12345678) == 0x78563412, "bit.bswap failed")
assert(bit.tohex(0x1234abcd) == "1234abcd", "bit.tohex default failed")
assert(bit.tohex(0x1234abcd, -4) == "ABCD", "bit.tohex upper failed")
assert(bit.tohex(0x05, 4) == "0005", "bit.tohex pad failed")
return 2027
"""

STRICT53_LUA_SCRIPT = r"""
assert(bit == nil, "Default 5.3 build must NOT expose bit global")
assert(table.new == nil and table.clear == nil, "Default 5.3 build must NOT expose table.new/clear")
assert(not pcall(table.remove, {1, 2}, 99), "Default 5.3 build must reject out-of-bounds table.remove")
assert(not pcall(string.format, "%d", 1.5), "Default 5.3 build must reject non-integer float in %d")
return 5305
"""


def _run_lua_in_dll(dll_path: Path, script: str) -> int:
    lib = ctypes.CDLL(str(dll_path))
    lib.luaL_newstate.restype = ctypes.c_void_p
    lib.luaL_openlibs.argtypes = [ctypes.c_void_p]
    lib.lua_close.argtypes = [ctypes.c_void_p]
    lib.xluaL_loadbuffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p]
    lib.xluaL_loadbuffer.restype = ctypes.c_int
    lib.lua_pcallk.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ssize_t, ctypes.c_void_p]
    lib.lua_pcallk.restype = ctypes.c_int
    lib.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t)]
    lib.lua_tolstring.restype = ctypes.c_char_p
    lib.lua_tointegerx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    lib.lua_tointegerx.restype = ctypes.c_longlong

    L = lib.luaL_newstate()
    check(bool(L), f'luaL_newstate failed on {dll_path}')
    try:
        lib.luaL_openlibs(L)
        raw = script.encode('utf-8')
        rc = lib.xluaL_loadbuffer(L, raw, len(raw), b'@compat51_gate.lua')
        if rc != 0:
            err = lib.lua_tolstring(L, -1, None)
            raise AssertionError(f'load failed ({rc}): {(err or b"").decode("utf-8", errors="replace")}')
        rc = lib.lua_pcallk(L, 0, 1, 0, 0, None)
        if rc != 0:
            err = lib.lua_tolstring(L, -1, None)
            raise AssertionError(f'pcall failed ({rc}): {(err or b"").decode("utf-8", errors="replace")}')
        isnum = ctypes.c_int(0)
        val = int(lib.lua_tointegerx(L, -1, ctypes.byref(isnum)))
        check(isnum.value != 0, 'script did not return an integer')
        return val
    finally:
        lib.lua_close(L)
        if os.name == 'nt':
            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel32.FreeLibrary.argtypes = [ctypes.c_void_p]
            kernel32.FreeLibrary.restype = ctypes.c_int
            kernel32.FreeLibrary(ctypes.c_void_p(lib._handle))


def run_compat51_gate():
    if os.name != 'nt':
        return {'skipped': True, 'ok': True}
    native.setup_compiler()
    with scratch() as td:
        work = Path(td)
        results = {}
        # 1. Compile and test -DXZLUA_COMPAT_5_1 on BOTH D+ (standard Lua 5.3.5) and E1 (ZLuaVM)
        for tag, std in (('bridge_compat51', True), ('aot_compat51', False)):
            dll = native.compile_vm(work / tag, jit=False, standard=std, target='win64', compat51=True)
            val = _run_lua_in_dll(dll, COMPAT51_LUA_SCRIPT)
            check(val == 2027, f'{tag} returned unexpected {val}')
            results[tag] = {'ok': True, 'result': val}
        # 2. Verify default Win64 DLLs (without -DXZLUA_COMPAT_5_1) preserve strict Lua 5.3.5
        default_dlls = funplus_upm.resolve_win64_dlls()
        for tag in ('bridge', 'aot'):
            val = _run_lua_in_dll(default_dlls[tag], STRICT53_LUA_SCRIPT)
            check(val == 5305, f'default {tag} failed strict 5.3 check: {val}')
            results[f'{tag}_default_strict53'] = {'ok': True, 'result': val}
        return {'skipped': False, 'ok': True, 'engines': results}


if __name__ == '__main__':
    print(json.dumps(run_compat51_gate(), indent=2))

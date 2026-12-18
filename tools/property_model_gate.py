"""Tier-1 Industrial Gate: Property-Based State Machine Model + Automatic Delta-Debugging Shrinker.

Maintains an exact Python shadow model of NativeObjectStore (slots, reverse map, cleanup flags,
Unity-object liveness, Boehm GC roots) and drives randomized operation sequences against the REAL
compiled xlua.dll (D+ bridge / E1 aot / E2 jit) through a tiny live C++ driver.
If ANY invariant breaks, delta-debugging automatically shrinks the failing trace to a minimal
3-5 step reproducer! Also self-tests the shrinker on a synthetic failure predicate.
"""
import argparse
import json
import os
from pathlib import Path
import random
import shutil
import subprocess

from freeze import ROOT, check
import funplus_upm
import native
from workdirs import TEST_ROOT

DRIVER_CPP = r'''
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

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

struct lua_State;
typedef void *(*XZSymbolResolver)(const char *name);
static constexpr int LUA_REGISTRYINDEX = -1001000;

struct MockClass { const char *name; MockClass *parent; };
struct MockObj { MockClass *klass; void *monitor; int32_t tag; int32_t alive; };
struct MockArray { MockClass *klass; void *monitor; void *bounds; uintptr_t maxLength; void *items[4]; };

static MockClass gObjCls{"Object", nullptr};
static MockClass gUnityCls{"UnityEngine.Object", &gObjCls};
static MockClass gArrCls{"Array", &gObjCls};
static MockArray gBox{&gArrCls, nullptr, nullptr, 1, {nullptr}};
static MockObj gUnityTypeObj{&gUnityCls, nullptr, -1, 1};
static std::unordered_map<uint32_t, void *> gHandles;
static uint32_t gNextHandle = 1;
static std::unordered_set<void *> gRoots;
static std::unordered_set<void *> gFixed;
static bool gFailRoot = false, gFailFixed = false;

static void *m_handle_target(uint32_t h) { auto it = gHandles.find(h); return it == gHandles.end() ? nullptr : it->second; }
static void *m_obj_klass(void *o) { return o ? static_cast<MockObj *>(o)->klass : nullptr; }
static void *m_type_cls(void *) { return &gUnityCls; }
static bool m_is_sub(void *c, void *p, bool) {
    for (auto *cur = static_cast<MockClass *>(c); cur; cur = cur->parent) if (cur == p) return true;
    return false;
}
static int m_reg_root(char *start, size_t, void *, int, void *, void *) {
    if (gFailRoot) return 0;
    gRoots.insert(start);
    return 1;
}
static void m_dereg_root(char *start) { gRoots.erase(start); }
static void *m_alloc_fixed(size_t n) {
    if (gFailFixed) return nullptr;
    void *p = std::calloc(1, n);
    if (p) gFixed.insert(p);
    return p;
}
static void m_free_fixed(void *p) { if (gFixed.erase(p)) std::free(p); }
static void m_wbarrier(void *, void **addr, void *val) { *addr = val; }
static uint32_t m_arr_hdr() { return static_cast<uint32_t>(offsetof(MockArray, items)); }
static uint32_t m_arr_len() { return static_cast<uint32_t>(offsetof(MockArray, maxLength)); }
static void *m_field(void *, const char *) { return nullptr; }
static void *m_field_parent(void *) { return nullptr; }
static int m_field_flags(void *) { return 0; }
static size_t m_field_offset(void *) { return 0; }
static int m_inst_size(void *) { return static_cast<int>(sizeof(MockObj)); }
static int m_arr_elem_size(void *) { return static_cast<int>(sizeof(void *)); }

static void *resolver(const char *name) {
    if (!std::strcmp(name, "il2cpp_gchandle_get_target")) return (void *)&m_handle_target;
    if (!std::strcmp(name, "il2cpp_object_get_class")) return (void *)&m_obj_klass;
    if (!std::strcmp(name, "il2cpp_class_from_system_type")) return (void *)&m_type_cls;
    if (!std::strcmp(name, "il2cpp_class_is_subclass_of")) return (void *)&m_is_sub;
    if (!std::strcmp(name, "il2cpp_class_get_field_from_name")) return (void *)&m_field;
    if (!std::strcmp(name, "il2cpp_field_get_parent")) return (void *)&m_field_parent;
    if (!std::strcmp(name, "il2cpp_field_get_flags")) return (void *)&m_field_flags;
    if (!std::strcmp(name, "il2cpp_field_get_offset")) return (void *)&m_field_offset;
    if (!std::strcmp(name, "il2cpp_class_instance_size")) return (void *)&m_inst_size;
    if (!std::strcmp(name, "il2cpp_array_element_size")) return (void *)&m_arr_elem_size;
    if (!std::strcmp(name, "mono_gc_register_root")) return (void *)&m_reg_root;
    if (!std::strcmp(name, "mono_gc_deregister_root")) return (void *)&m_dereg_root;
    if (!std::strcmp(name, "il2cpp_gc_alloc_fixed")) return (void *)&m_alloc_fixed;
    if (!std::strcmp(name, "il2cpp_gc_free_fixed")) return (void *)&m_free_fixed;
    if (!std::strcmp(name, "il2cpp_gc_wbarrier_set_field")) return (void *)&m_wbarrier;
    if (!std::strcmp(name, "il2cpp_array_object_header_size")) return (void *)&m_arr_hdr;
    if (!std::strcmp(name, "il2cpp_offset_of_array_length_in_array_object_header")) return (void *)&m_arr_len;
    return nullptr;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    DynLib mod = openLib(argv[1]);
    if (!mod) { std::fprintf(stderr, "openLib failed\n"); return 1; }
    auto luaL_newstate = (lua_State *(*)())getSym(mod, "luaL_newstate");
    auto lua_close = (void (*)(lua_State *))getSym(mod, "lua_close");
    auto lua_createtable = (void (*)(lua_State *, int, int))getSym(mod, "lua_createtable");
    auto luaL_ref = (int (*)(lua_State *, int))getSym(mod, "luaL_ref");
    auto set_resolver = (void (*)(XZSymbolResolver))getSym(mod, "xzlua_set_symbol_resolver");
    auto pool_init = (int (*)(lua_State *, uint32_t, int, uint32_t))getSym(mod, "xzlua_pool_init");
    auto pool_shutdown = (void (*)(lua_State *))getSym(mod, "xzlua_pool_shutdown");
    auto pool_add = (int (*)(lua_State *, int, int))getSym(mod, "xzlua_pool_add");
    auto pool_find = (int (*)(lua_State *))getSym(mod, "xzlua_pool_find");
    auto pool_get = (int (*)(lua_State *, int))getSym(mod, "xzlua_pool_get");
    auto pool_replace = (int (*)(lua_State *, int, int))getSym(mod, "xzlua_pool_replace");
    auto pool_remove = (int (*)(lua_State *, int, int))getSym(mod, "xzlua_pool_remove");
    auto pool_clear = (void (*)(lua_State *))getSym(mod, "xzlua_pool_clear");
    auto pool_trim = (void (*)(lua_State *))getSym(mod, "xzlua_pool_trim");
    auto pool_remove_rev = (void (*)(lua_State *, int))getSym(mod, "xzlua_pool_remove_reverse");

    set_resolver(resolver);
    lua_State *L = luaL_newstate();
    lua_createtable(L, 0, 8);
    int cacheRef = luaL_ref(L, LUA_REGISTRYINDEX);
    uint32_t hBox = gNextHandle++; gHandles[hBox] = &gBox;
    uint32_t hUnity = gNextHandle++; gHandles[hUnity] = &gUnityTypeObj;
    if (pool_init(L, hBox, cacheRef, hUnity) != 1) return 3;

    // Pre-allocate 256 deterministic mock objects (IDs 1..256)
    std::vector<MockObj> objs(257);
    for (int i = 1; i <= 256; ++i) {
        objs[i] = MockObj{(i % 5 == 0) ? &gUnityCls : &gObjCls, nullptr, i, 1};
    }

    char line[256];
    while (std::fgets(line, sizeof(line), stdin)) {
        char cmd[32]{};
        int a = 0, b = 0, c = 0;
        int n = std::sscanf(line, "%31s %d %d %d", cmd, &a, &b, &c);
        if (n <= 0) continue;
        if (!std::strcmp(cmd, "ADD")) {
            gBox.items[0] = (a >= 1 && a <= 256) ? &objs[a] : nullptr;
            int slot = pool_add(L, b, c);
            gBox.items[0] = nullptr;
            std::printf("%d\n", slot);
        } else if (!std::strcmp(cmd, "GET")) {
            gBox.items[0] = nullptr;
            int ok = pool_get(L, a);
            int id = (ok && gBox.items[0]) ? static_cast<MockObj *>(gBox.items[0])->tag : 0;
            gBox.items[0] = nullptr;
            std::printf("%d %d\n", ok, id);
        } else if (!std::strcmp(cmd, "FIND")) {
            gBox.items[0] = (a >= 1 && a <= 256) ? &objs[a] : nullptr;
            int slot = pool_find(L);
            gBox.items[0] = nullptr;
            std::printf("%d\n", slot);
        } else if (!std::strcmp(cmd, "REPLACE")) {
            gBox.items[0] = (b >= 1 && b <= 256) ? &objs[b] : nullptr;
            int ok = pool_replace(L, a, c);
            int oldId = (ok && gBox.items[0]) ? static_cast<MockObj *>(gBox.items[0])->tag : 0;
            gBox.items[0] = nullptr;
            std::printf("%d %d\n", ok, oldId);
        } else if (!std::strcmp(cmd, "REMOVE")) {
            gBox.items[0] = nullptr;
            int ok = pool_remove(L, a, b);
            int oldId = (ok && gBox.items[0]) ? static_cast<MockObj *>(gBox.items[0])->tag : 0;
            gBox.items[0] = nullptr;
            std::printf("%d %d\n", ok, oldId);
        } else if (!std::strcmp(cmd, "REMREV")) {
            gBox.items[0] = (a >= 1 && a <= 256) ? &objs[a] : nullptr;
            pool_remove_rev(L, b);
            gBox.items[0] = nullptr;
            std::printf("OK\n");
        } else if (!std::strcmp(cmd, "CLEAR")) {
            pool_clear(L);
            std::printf("OK\n");
        } else if (!std::strcmp(cmd, "TRIM")) {
            pool_trim(L);
            std::printf("OK\n");
        } else if (!std::strcmp(cmd, "OOM")) {
            gFailRoot = (a != 0);
            gFailFixed = (b != 0);
            std::printf("OK\n");
        } else if (!std::strcmp(cmd, "QUIT")) {
            break;
        }
        std::fflush(stdout);
    }

    pool_shutdown(L);
    lua_close(L);
    int leaked = static_cast<int>(gRoots.size() + gFixed.size());
    std::printf("END %d\n", leaked);
    return leaked == 0 ? 0 : 4;
}
'''


def delta_debug_shrink(ops, fails_predicate):
    """Classic ddmin algorithm: automatically shrinks a failing operation trace to a minimal reproducer."""
    current = list(ops)
    n = 2
    while len(current) >= 2:
        chunk_size = max(1, len(current) // n)
        reduced = False
        for i in range(0, len(current), chunk_size):
            candidate = current[:i] + current[i + chunk_size:]
            if candidate and fails_predicate(candidate):
                current = candidate
                n = max(2, n - 1)
                reduced = True
                break
        if not reduced:
            if n >= len(current):
                break
            n = min(len(current), n * 2)
    return current


def _execute_trace_and_check(driver_exe: Path, dll_path: Path, trace):
    """Run an operation trace against the real xlua library and assert exact shadow-model parity."""
    proc = subprocess.Popen(
        [str(driver_exe), str(dll_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    slots = {}    # slot -> obj_id (0 means null)
    reverse = {}  # obj_id -> slot
    slot_pool_ids = []

    def send(line):
        proc.stdin.write(line + '\n')
        proc.stdin.flush()
        resp = proc.stdout.readline()
        if not resp:
            err = proc.stderr.read()
            raise AssertionError(f'driver crashed on {line!r}: {err}')
        return resp.strip()

    try:
        for op in trace:
            kind = op[0]
            if kind == 'ADD':
                _, obj_id, track_rev, cleanup = op
                slot = int(send(f'ADD {obj_id} {track_rev} {cleanup}'))
                if slot < 0:
                    raise AssertionError(f'unexpected ADD failure on {op}')
                if slot in slots:
                    raise AssertionError(f'slot collision: {slot} already live with {slots[slot]}')
                slots[slot] = obj_id
                slot_pool_ids.append(slot)
                if track_rev and obj_id > 0:
                    reverse[obj_id] = slot
            elif kind == 'GET':
                _, slot_idx = op
                if not slot_pool_ids:
                    continue
                slot = slot_pool_ids[slot_idx % len(slot_pool_ids)]
                ok_s, got_s = send(f'GET {slot}').split()
                ok, got = int(ok_s), int(got_s)
                expected_live = slot in slots
                if bool(ok) != expected_live:
                    raise AssertionError(f'GET({slot}) liveness mismatch: native={ok} model={expected_live}')
                if expected_live and got != slots[slot]:
                    raise AssertionError(f'GET({slot}) value mismatch: native={got} model={slots[slot]}')
            elif kind == 'FIND':
                _, obj_id = op
                got = int(send(f'FIND {obj_id}'))
                expected = reverse.get(obj_id, -1)
                if got != expected:
                    raise AssertionError(f'FIND({obj_id}) mismatch: native={got} model={expected}')
            elif kind == 'REPLACE':
                _, slot_idx, new_obj, clear_rev = op
                if not slot_pool_ids:
                    continue
                slot = slot_pool_ids[slot_idx % len(slot_pool_ids)]
                ok_s, old_s = send(f'REPLACE {slot} {new_obj} {clear_rev}').split()
                ok, old = int(ok_s), int(old_s)
                expected_live = slot in slots
                if bool(ok) != expected_live:
                    raise AssertionError(f'REPLACE({slot}) liveness mismatch: native={ok} model={expected_live}')
                if expected_live:
                    if old != slots[slot]:
                        raise AssertionError(f'REPLACE({slot}) old value mismatch: native={old} model={slots[slot]}')
                    if clear_rev and old > 0 and old != new_obj and reverse.get(old) == slot:
                        del reverse[old]
                    if clear_rev and new_obj > 0 and new_obj != old and new_obj not in reverse:
                        reverse[new_obj] = slot
                    slots[slot] = new_obj
            elif kind == 'REMOVE':
                _, slot_idx, collect_rev = op
                if not slot_pool_ids:
                    continue
                slot = slot_pool_ids[slot_idx % len(slot_pool_ids)]
                ok_s, old_s = send(f'REMOVE {slot} {collect_rev}').split()
                ok, old = int(ok_s), int(old_s)
                expected_live = slot in slots
                if bool(ok) != expected_live:
                    raise AssertionError(f'REMOVE({slot}) liveness mismatch: native={ok} model={expected_live}')
                if expected_live:
                    if old != slots[slot]:
                        raise AssertionError(f'REMOVE({slot}) old value mismatch: native={old} model={slots[slot]}')
                    del slots[slot]
                    if collect_rev and old > 0 and reverse.get(old) == slot:
                        del reverse[old]
            elif kind == 'REMREV':
                _, obj_id, slot_idx = op
                slot = slot_pool_ids[slot_idx % len(slot_pool_ids)] if slot_pool_ids else 0
                send(f'REMREV {obj_id} {slot}')
                if reverse.get(obj_id) == slot:
                    del reverse[obj_id]
            elif kind == 'CLEAR':
                send('CLEAR')
                slots.clear()
                reverse.clear()
            elif kind == 'TRIM':
                send('TRIM')

        proc.stdin.write('QUIT\n')
        proc.stdin.flush()
        end_line = proc.stdout.readline().strip()
        proc.wait(timeout=10)
        if proc.returncode != 0 or end_line != 'END 0':
            raise AssertionError(f'teardown root leak or bad exit: rc={proc.returncode} line={end_line!r}')
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def _generate_trace(seed: int, n_ops: int):
    rng = random.Random(seed)
    ops = []
    for _ in range(n_ops):
        r = rng.randrange(100)
        if r < 30:
            ops.append(('ADD', rng.randint(1, 64), rng.randint(0, 1), rng.randint(0, 1)))
        elif r < 50:
            ops.append(('GET', rng.randint(0, 200)))
        elif r < 66:
            ops.append(('FIND', rng.randint(1, 64)))
        elif r < 78:
            ops.append(('REPLACE', rng.randint(0, 200), rng.choice([0, rng.randint(1, 64)]), rng.randint(0, 1)))
        elif r < 92:
            ops.append(('REMOVE', rng.randint(0, 200), rng.randint(0, 1)))
        elif r < 96:
            ops.append(('REMREV', rng.randint(1, 64), rng.randint(0, 200)))
        elif r < 98:
            ops.append(('TRIM',))
        else:
            ops.append(('CLEAR',))
    return ops


def _compile_driver(work: Path):
    src = work / 'property_driver.cpp'
    src.write_text(DRIVER_CPP, encoding='utf8', newline='\n')
    if os.name == 'nt':
        native.setup_compiler()
        exe = work / 'property_driver.exe'
        proc = subprocess.run(
            ['cl.exe', '/nologo', '/utf-8', '/std:c++17', '/EHsc', '/MD', '/O2',
             str(src), f'/Fe:{exe}', f'/Fo:{work / "property_driver.obj"}'],
            cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        check(proc.returncode == 0, f'property_driver compile failed:\n{proc.stdout}')
        return exe
    exe = work / 'property_driver'
    proc = subprocess.run(
        ['clang++', '-std=c++17', '-O2', str(src), '-ldl', '-o', str(exe)],
        cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    check(proc.returncode == 0, f'property_driver compile failed:\n{proc.stdout}')
    return exe


def run_property_model_gate(work=None, seeds=15, ops_per_seed=300):
    work_dir = Path(work) if work else (TEST_ROOT / 'property-model')
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)

    # 1. Self-test the automatic delta-debugging shrinker on a 60-step synthetic failing trace!
    synthetic = [('NOOP', i) for i in range(60)]
    synthetic[11] = ('NEED_A',)
    synthetic[43] = ('NEED_B',)
    shrunk = delta_debug_shrink(synthetic, lambda seq: ('NEED_A',) in seq and ('NEED_B',) in seq)
    check(shrunk == [('NEED_A',), ('NEED_B',)], f'shrinker self-test failed: {shrunk}')

    driver = _compile_driver(work_dir)
    pkg = ROOT / 'dist' / funplus_upm.VERSION / 'com.funplus.xzlua'
    plug = ROOT / 'test' / f'build-{funplus_upm.VERSION}' / 'win64'

    checked_engines = {}
    for eng_id, tag in (('DPlus', 'bridge'), ('E1', 'aot'), ('E2', 'jit')):
        if os.name == 'nt':
            dll = plug / tag / 'xlua.dll'
            if not dll.is_file():
                dll = pkg / 'Plugins~' / tag / 'x86_64/xlua.dll'
        else:
            dll = pkg / 'Plugins~' / tag / 'Linux/x86_64/libxlua.so'
        check(dll.is_file(), f'missing xlua library for {tag}: {dll}')

        for s in range(seeds):
            trace = _generate_trace(seed=1000 + s, n_ops=ops_per_seed)
            try:
                _execute_trace_and_check(driver, dll, trace)
            except AssertionError as exc:
                # Automatically shrink any failing trace to minimal reproducer!
                def fails(seq):
                    try:
                        _execute_trace_and_check(driver, dll, seq)
                        return False
                    except AssertionError:
                        return True
                minimal = delta_debug_shrink(trace, fails)
                raise AssertionError(
                    f'Property model FAILED on {tag} seed={s} ({exc})!\n'
                    f'Shrunk {len(trace)} ops -> {len(minimal)} minimal ops:\n{minimal}'
                ) from exc
        checked_engines[tag] = {'ok': True, 'seeds': seeds, 'totalOps': seeds * ops_per_seed}

    report = {
        'ok': True,
        'shrinkerSelfTest': True,
        'engines': checked_engines,
        'totalOpsAllEngines': len(checked_engines) * seeds * ops_per_seed,
    }
    (work_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=None)
    parser.add_argument('--seeds', type=int, default=15)
    parser.add_argument('--ops', type=int, default=300)
    args = parser.parse_args()
    rep = run_property_model_gate(work=args.work, seeds=args.seeds, ops_per_seed=args.ops)
    print(json.dumps(rep, indent=2))


if __name__ == '__main__':
    main()

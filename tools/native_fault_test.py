"""Build Win64 D+/E1/E2 plugins + fault_harness.exe with MSVC AddressSanitizer and run exhaustive OOM/GC/UAF suites."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from freeze import ROOT, check
import native
from workdirs import TEST_ROOT

TOOLS = ROOT / 'tools'
NATIVE = ROOT / 'native'


def _compile_win64_asan(out: Path, jit: bool, *, standard: bool, asan: bool):
    native.setup_compiler()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    vm, xlua, src = native._collect_sources(out, standard=standard, posix=False, luasocket=True)
    common = [
        '/nologo', '/utf-8', '/std:c++17', '/EHsc', '/GR-', '/Gy', '/MD', '/MP5', '/bigobj', '/Zi',
        *(['/fsanitize=address', '/Oy-'] if asan else []),
        '/D_CRT_SECURE_NO_WARNINGS', '/D_WINSOCK_DEPRECATED_NO_WARNINGS',
        '/D_DISABLE_CONSTEXPR_MUTEX_CONSTRUCTOR', '/DLUA_COMPAT_APIINTCASTS',
        '/DLUA_LIB', '/DLUA_BUILD_AS_DLL', '/DZLUA_FAST_METATABLE=1',
        '/DZLUA_VM_NATIVE_JIT=' + str(int(jit)), '/DZLUA_VM_INLINE_VEC=' + str(int(not standard)),
        *(['/DXZ_STANDARD', '/FI' + str(NATIVE / 'standard_hooks.h'), '/I' + str(out)] if standard else []),
        '/I' + str(NATIVE), '/I' + str(vm), '/I' + str(xlua),
    ]
    objs = [out / (p.stem + '.obj') for p in src]
    opt = '/O1' if asan else '/O2'
    compile_args = [*common, opt, '/c', *src]
    link_args = [
        '/nologo', '/DLL', '/DEBUG', '/INCREMENTAL:NO',
        *([] if asan else ['/OPT:REF', '/OPT:ICF']),
        '/OUT:xlua.dll', *objs, 'ws2_32.lib',
    ]
    for name, items in [('compile.rsp', compile_args), ('link.rsp', link_args)]:
        (out / name).write_text(
            '\n'.join(subprocess.list2cmdline([str(arg)]) for arg in items) + '\n',
            encoding='utf-8-sig', newline='\n',
        )
    with (out / 'compile.log').open('wb') as log:
        subprocess.run(['cl.exe', '@compile.rsp'], cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True)
        subprocess.run(['link.exe', '@link.rsp'], cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True)
    return out / 'xlua.dll'


def _compile_harness(out: Path, *, asan: bool):
    native.setup_compiler()
    out.mkdir(parents=True, exist_ok=True)
    exe = out / ('fault_harness_asan.exe' if asan else 'fault_harness.exe')
    cmd = [
        'cl.exe', '/nologo', '/utf-8', '/std:c++17', '/EHsc', '/MD', '/O1', '/Zi',
        *(['/fsanitize=address', '/Oy-'] if asan else []),
        str(TOOLS / 'fault_harness.cpp'),
        f'/Fe:{exe}',
        f'/Fo:{out / (exe.stem + ".obj")}',
        f'/Fd:{out / (exe.stem + ".pdb")}',
        '/link', '/DEBUG', '/INCREMENTAL:NO',
    ]
    proc = subprocess.run(cmd, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    check(proc.returncode == 0, f'fault_harness compile failed:\n{proc.stdout}')
    return exe


def _compile_mock_gameassembly(out: Path, *, asan: bool):
    """Compile the ACTUAL native/XZLuaIl2CppGuard.cpp into a separate DLL (mock_gameassembly.dll)
    with a cross-DLL thrower so fault_harness exercises REAL two-DLL Il2CppExceptionWrapper unwinding!"""
    native.setup_compiler()
    gdir = out / 'mock-gameassembly'
    gdir.mkdir(parents=True, exist_ok=True)
    # Minimal mock IL2CPP header matching Unity 2022.3's il2cpp-object-internals.h contract
    (gdir / 'il2cpp-object-internals.h').write_text(
        '#pragma once\n'
        'struct Il2CppException { const char *msg; const char *stack; };\n'
        'struct Il2CppExceptionWrapper { Il2CppException *ex; };\n',
        encoding='utf-8',
    )
    (gdir / 'thrower.cpp').write_text(
        '#include "il2cpp-object-internals.h"\n'
        'extern "C" __declspec(dllexport) void mock_dso_throw_il2cpp_exc(const char *msg, const char *stack) {\n'
        '    static thread_local Il2CppException kEx{};\n'
        '    kEx.msg = msg;\n'
        '    kEx.stack = stack;\n'
        '    throw Il2CppExceptionWrapper{&kEx};\n'
        '}\n',
        encoding='utf-8',
    )
    dll = gdir / 'mock_gameassembly.dll'
    cmd = [
        'cl.exe', '/nologo', '/utf-8', '/std:c++17', '/EHsc', '/MD', '/O1', '/Zi',
        *(['/fsanitize=address', '/Oy-'] if asan else []),
        '/DENABLE_IL2CPP',
        f'/I{gdir}',
        '/FIil2cpp-object-internals.h',
        str(NATIVE / 'XZLuaIl2CppGuard.cpp'),
        str(gdir / 'thrower.cpp'),
        f'/Fe:{dll}',
        '/link', '/DLL', '/DEBUG', '/INCREMENTAL:NO', '/EXPORT:xzlua_il2cpp_get_pcall',
    ]
    proc = subprocess.run(cmd, cwd=gdir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    check(proc.returncode == 0, f'mock_gameassembly.dll (XZLuaIl2CppGuard.cpp) compile failed:\n{proc.stdout}')
    return dll


def run_fault_tests(work=None, *, asan=True):
    work_dir = Path(work) if work else (TEST_ROOT / 'fault-harness')
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)

    native.setup_compiler()
    harness_exe = _compile_harness(work_dir, asan=asan)
    guard_dll = _compile_mock_gameassembly(work_dir, asan=asan)

    env = os.environ.copy()
    if asan:
        # Ensure MSVC ASan crashes immediately with clear stack traces & no dialog boxes
        env['ASAN_OPTIONS'] = 'detect_leaks=0:abort_on_error=1:halt_on_error=1'

    results = {}
    for tag, jit, std, expect_inline in (
        ('bridge', False, True, 0),
        ('aot', False, False, 1),
        ('jit', True, False, 1),
    ):
        dll = _compile_win64_asan(work_dir / tag, jit=jit, standard=std, asan=asan)
        proc = subprocess.run(
            [str(harness_exe), str(dll), str(expect_inline), str(guard_dll)],
            cwd=work_dir / tag,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
        )
        results[tag] = {
            'ok': proc.returncode == 0,
            'returncode': proc.returncode,
            'asan': asan,
            'output': proc.stdout,
        }
        print(proc.stdout, end='', flush=True)
        check(proc.returncode == 0, f'fault_harness failed on {tag} (rc={proc.returncode}):\n{proc.stdout}')

    report = {'asan': asan, 'engines': results}
    (work_dir / 'fault_report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=None)
    parser.add_argument('--no-asan', action='store_true')
    args = parser.parse_args()
    run_fault_tests(work=args.work, asan=not args.no_asan)


if __name__ == '__main__':
    main()

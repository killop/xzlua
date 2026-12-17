"""Tier-1 Industrial Gate (Linux / CI): Clang ASan+UBSan, TSan, QEMU ARM64 execution & llvm-cov branch coverage.

Compiles libxlua.so (D+/E1/E2), libmock_gameassembly.so (REAL native/XZLuaIl2CppGuard.cpp), and
tools/fault_harness.cpp on Linux under:
  1. Clang ASan + UBSan (-fsanitize=address,undefined -fno-sanitize-recover=all)
  2. Clang TSan (-fsanitize=thread)
  3. QEMU ARM64 (aarch64-linux-gnu cross-compile + qemu-aarch64 real ARM64 instruction & JIT execution!)
  4. llvm-cov source-based branch/line coverage report on native/
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess

from freeze import ROOT, check
import native
from workdirs import TEST_ROOT

NATIVE = ROOT / 'native'
TOOLS = ROOT / 'tools'


def _build_posix_mock_guard(gdir: Path, cxx: str, extra_flags: list):
    gdir.mkdir(parents=True, exist_ok=True)
    (gdir / 'il2cpp-object-internals.h').write_text(
        '#pragma once\n'
        'struct Il2CppException { const char *msg; const char *stack; };\n'
        'struct __attribute__((visibility("default"))) Il2CppExceptionWrapper { Il2CppException *ex; };\n',
        encoding='utf8',
    )
    (gdir / 'thrower.cpp').write_text(
        '#include "il2cpp-object-internals.h"\n'
        'extern "C" __attribute__((visibility("default"))) void mock_dso_throw_il2cpp_exc(const char *msg, const char *stack) {\n'
        '    static thread_local Il2CppException kEx{};\n'
        '    kEx.msg = msg;\n'
        '    kEx.stack = stack;\n'
        '    throw Il2CppExceptionWrapper{&kEx};\n'
        '}\n',
        encoding='utf8',
    )
    out_so = gdir / 'libmock_gameassembly.so'
    cmd = [
        cxx, '-std=c++17', '-O1', '-g', '-fPIC', '-shared', '-fexceptions', '-fvisibility=default',
        *extra_flags,
        '-DENABLE_IL2CPP', f'-I{gdir}', '-include', 'il2cpp-object-internals.h',
        str(NATIVE / 'XZLuaIl2CppGuard.cpp'), str(gdir / 'thrower.cpp'),
        '-o', str(out_so),
    ]
    proc = subprocess.run(cmd, cwd=gdir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    check(proc.returncode == 0, f'libmock_gameassembly.so build failed:\n{proc.stdout}')
    return out_so


def _build_posix_xlua(out: Path, cc: str, cxx: str, *, jit: bool, standard: bool, extra_flags: list):
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    vm, xlua, src = native._collect_sources(out, standard=standard, posix=True, luasocket=True)
    common = [
        '-fPIC', '-O1', '-g',
        '-D_GNU_SOURCE', '-D_DEFAULT_SOURCE=1', '-D_LARGEFILE_SOURCE=1', '-D_FILE_OFFSET_BITS=64',
        '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB', '-DLUA_USE_POSIX', '-DLUA_USE_DLOPEN',
        '-DZLUA_FAST_METATABLE=1',
        f'-DZLUA_VM_NATIVE_JIT={int(jit)}',
        f'-DZLUA_VM_INLINE_VEC={int(not standard)}',
        f'-I{vm}', f'-I{xlua}', f'-I{xlua / "luasocket"}', f'-I{NATIVE}',
        *extra_flags,
    ]
    if standard:
        common += ['-DXZ_STANDARD', '-include', str(NATIVE / 'standard_hooks.h'), f'-I{out}']
    c_compat = ['-std=gnu99', '-Wno-error=incompatible-pointer-types', '-Wno-error=int-conversion']
    cpp_compat = ['-fvisibility-inlines-hidden', '-include', 'cstdint']
    jobs = []
    objs = []
    for p in src:
        obj = out / (p.stem + '.o')
        objs.append(obj)
        cmd = [cxx, '-std=c++17', '-fexceptions', '-fno-rtti', *common, *cpp_compat, '-c', str(p), '-o', str(obj)] if p.suffix == '.cpp' \
            else [cc, *c_compat, *common, '-c', str(p), '-o', str(obj)]
        jobs.append((p.name, cmd))

    def _run_job(item):
        name, cmd = item
        proc = subprocess.run(cmd, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return name, proc.returncode, proc.stdout

    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        for name, rc, text in pool.map(_run_job, jobs):
            check(rc == 0, f'compile failed on {name}:\n{text}')
    so = out / 'libxlua.so'
    link = [cxx, '-shared', *extra_flags, '-o', str(so), *[str(o) for o in objs], '-lm', '-ldl', '-lpthread']
    proc = subprocess.run(link, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    check(proc.returncode == 0, f'link failed:\n{proc.stdout}')
    return so


def run_linux_mode(mode: str, work=None):
    if os.name == 'nt':
        return {'skipped': True, 'reason': f'Linux sanitizer/QEMU mode {mode} runs on Linux hosts / CI'}
    work_dir = Path(work) if work else (TEST_ROOT / f'linux-{mode}')
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)

    cc, cxx = 'clang', 'clang++'
    extra = []
    runner_prefix = []
    env = os.environ.copy()

    if mode == 'asan-ubsan':
        # Keep every UBSan runtime check strict (-fno-sanitize-recover=all) while excluding
        # Clang's C++ -fsanitize=function type-name check on IL2CPP opaque MethodInfo::methodPointer FFI casts.
        extra = ['-fsanitize=address,undefined', '-fno-sanitize=function', '-fno-omit-frame-pointer', '-fno-sanitize-recover=all']
        env['ASAN_OPTIONS'] = 'detect_leaks=0:abort_on_error=1:halt_on_error=1'
        env['UBSAN_OPTIONS'] = 'print_stacktrace=1:halt_on_error=1'
    elif mode == 'tsan':
        extra = ['-fsanitize=thread', '-fno-omit-frame-pointer']
        env['TSAN_OPTIONS'] = 'halt_on_error=1'
    elif mode == 'coverage':
        extra = ['-fprofile-instr-generate', '-fcoverage-mapping']
        env['LLVM_PROFILE_FILE'] = str(work_dir / 'xzlua-%p.profraw')
    elif mode == 'qemu-arm64':
        cc = 'aarch64-linux-gnu-gcc'
        cxx = 'aarch64-linux-gnu-g++'
        runner_prefix = ['qemu-aarch64', '-L', '/usr/aarch64-linux-gnu']
    else:
        raise ValueError(f'Unknown mode: {mode}')

    guard_so = _build_posix_mock_guard(work_dir / 'guard', cxx, extra)
    harness = work_dir / 'fault_harness'
    hcmd = [cxx, '-std=c++17', '-O1', '-g', '-fexceptions', *extra, str(TOOLS / 'fault_harness.cpp'), '-ldl', '-lpthread', '-o', str(harness)]
    proc = subprocess.run(hcmd, cwd=work_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    check(proc.returncode == 0, f'fault_harness ({mode}) build failed:\n{proc.stdout}')

    results = {}
    for tag, jit, std, exp_inl in (('bridge', False, True, 0), ('aot', False, False, 1), ('jit', True, False, 1)):
        so = _build_posix_xlua(work_dir / tag, cc, cxx, jit=jit, standard=std, extra_flags=extra)
        proc = subprocess.run(
            [*runner_prefix, str(harness), str(so), str(exp_inl), str(guard_so)],
            cwd=work_dir / tag, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        print(proc.stdout, end='', flush=True)
        check(proc.returncode == 0, f'fault_harness ({mode}/{tag}) failed (rc={proc.returncode}):\n{proc.stdout}')
        results[tag] = {'ok': True}

    cov_summary = None
    if mode == 'coverage':
        profdata = work_dir / 'xzlua.profdata'
        raws = sorted(work_dir.glob('xzlua-*.profraw'))
        subprocess.run(['llvm-profdata', 'merge', '-sparse', *[str(r) for r in raws], '-o', str(profdata)], check=True)
        aot_so = work_dir / 'aot/libxlua.so'
        cov_out = subprocess.check_output(
            ['llvm-cov', 'report', str(aot_so), f'-instr-profile={profdata}',
             str(NATIVE / 'host.cpp'), str(NATIVE / 'layout.cpp'),
             str(NATIVE / 'native_store.inl'), str(NATIVE / 'native_types.inl')],
            text=True,
        )
        print(cov_out)
        cov_summary = cov_out

    report = {'skipped': False, 'ok': True, 'mode': mode, 'engines': results, 'coverage': cov_summary}
    (work_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('asan-ubsan', 'tsan', 'qemu-arm64', 'coverage'), required=True)
    parser.add_argument('--work', type=Path, default=None)
    args = parser.parse_args()
    run_linux_mode(args.mode, work=args.work)


if __name__ == '__main__':
    main()

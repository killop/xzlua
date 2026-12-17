"""Build Linux x86_64 shared libraries (libxlua.so) for bridge (D+), aot (E1), and jit (E2)."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import binary_gates
from freeze import check, sha
import native


REQUIRED_EXPORTS = (
    'lua_newstate',
    'xlua_pushstruct',
    'xlua_is_eq_str',
    'xzlua_probe_abi',
    'xzlua_probe_invoke',
    'xzlua_set_symbol_resolver',
    'xzlua_jit_enabled',
)


def _find_toolchain():
    """Select a matched C/C++ compiler pair (never mix clang with g++)."""
    clang, clangxx = shutil.which('clang'), shutil.which('clang++')
    if clang and clangxx:
        return clang, clangxx
    gcc, gxx = shutil.which('gcc'), shutil.which('g++')
    if gcc and gxx:
        return gcc, gxx
    raise RuntimeError('Linux x86_64 build requires matched clang/clang++ or gcc/g++')


def _compile_linux_jobs(out, cc, cxx, src, common, *, is_gcc):
    jobs = []
    objs = []
    c_compat = (
        ['-std=gnu99', '-Wno-error=implicit-function-declaration',
         '-Wno-error=incompatible-pointer-types', '-Wno-error=int-conversion']
        if is_gcc else []
    )
    cpp_compat = ['-include', 'cstdint'] if is_gcc else []
    for p in src:
        obj = out / (p.stem + '.o')
        objs.append(obj)
        opt = '-O2' if p.name in native.HOT_NAMES else '-Os'
        if p.suffix == '.cpp':
            cmd = [cxx, '-std=c++17', '-fexceptions', '-fno-rtti', opt, *common, *cpp_compat, '-c', str(p), '-o', str(obj)]
        else:
            cmd = [cc, *c_compat, opt, *common, '-c', str(p), '-o', str(obj)]
        jobs.append((p.name, cmd))

    (out / 'compile-linux.json').write_text(json.dumps([c for _, c in jobs], indent=2) + '\n', encoding='utf8')
    logs = []

    def run_one(item):
        name, cmd = item
        proc = subprocess.run(cmd, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return name, proc.returncode, proc.stdout

    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        for name, rc, text in pool.map(run_one, jobs):
            if text:
                logs.append(f'=== {name} ===\n{text}')
            if rc != 0:
                (out / 'compile.log').write_text('\n'.join(logs), encoding='utf8')
                raise RuntimeError(f'linux-x86_64 compile failed on {name}:\n{text}')
    return objs, logs


def _has_static_libstdcxx(cxx):
    try:
        path = subprocess.check_output([cxx, '-print-file-name=libstdc++.a'], text=True).strip()
        return bool(path) and path != 'libstdc++.a' and Path(path).is_file()
    except Exception:
        return False


def compile_linux(out, jit, *, standard=False, luasocket=True, max_glibc=(2, 28)):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    cc, cxx = _find_toolchain()
    is_gcc = 'clang' not in Path(cc).name.lower()

    vm, xlua, src = native._collect_sources(out, standard=standard, posix=True, luasocket=luasocket)
    # On ELF/Linux, luaconf.h defines LUA_API as `extern`. GCC rejects `extern "C" extern void`
    # ("invalid use of 'extern' in linkage specification"), whereas explicit default visibility
    # inside `extern "C"` works identically on GCC and Clang without altering frozen sources.
    staged_mem = out / 'memory.cpp'
    if not standard and staged_mem.is_file():
        mem_txt = staged_mem.read_text('utf8')
        fixed_mem = mem_txt.replace('extern "C" LUA_API void', 'extern "C" __attribute__((visibility("default"))) void')
        staged_mem.write_text(fixed_mem, encoding='utf8', newline='\n')
    common = [
        '-fPIC', '-ffunction-sections', '-fdata-sections',
        '-D_GNU_SOURCE', '-D_DEFAULT_SOURCE=1', '-D_LARGEFILE_SOURCE=1', '-D_FILE_OFFSET_BITS=64',
        '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB', '-DLUA_USE_POSIX', '-DLUA_USE_DLOPEN',
        *(['-DXLUA_NO_LUASOCKET'] if not luasocket else []),
        '-DZLUA_FAST_METATABLE=1',
        '-DZLUA_VM_NATIVE_JIT=' + str(int(jit)),
        '-DZLUA_VM_INLINE_VEC=' + str(int(not standard)),
        '-I' + str(vm), '-I' + str(xlua), '-I' + str(xlua / 'luasocket'), '-I' + str(native.NATIVE),
    ]
    if standard:
        common.extend(['-DXZ_STANDARD', '-include', str(native.NATIVE / 'standard_hooks.h'), '-I' + str(out)])

    objs, logs = _compile_linux_jobs(out, cc, cxx, src, common, is_gcc=is_gcc)
    target = out / 'libxlua.so'

    def run_link(static_stdcxx):
        cmd = [
            cxx, '-shared', '-Wl,--gc-sections', '-Wl,--exclude-libs,ALL',
            '-Wl,-z,noexecstack', '-Wl,--build-id=none',
            *(['-static-libstdc++'] if static_stdcxx else []),
            '-static-libgcc',
            '-o', str(target), *[str(o) for o in objs], '-lm', '-ldl', '-lpthread',
        ]
        return subprocess.run(cmd, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    proc = None
    if _has_static_libstdcxx(cxx):
        proc = run_link(static_stdcxx=True)
        if proc.stdout:
            logs.append('=== link (static-libstdc++) ===\n' + proc.stdout)
        if proc.returncode != 0:
            # In manylinux_2_28 (gcc-toolset-14), libstdc++.a may be non-PIC whereas the default
            # libstdc++.so linker script combines baseline RHEL 8 libstdc++.so.6 (<= GLIBCXX_3.4.25)
            # with PIC libstdc++_nonshared.a.
            print('  Note: -static-libstdc++ unavailable for shared link; falling back to manylinux libstdc++_nonshared.a',
                  flush=True)
            proc = run_link(static_stdcxx=False)
            if proc.stdout:
                logs.append('=== link (shared-libstdc++ + nonshared) ===\n' + proc.stdout)
    else:
        proc = run_link(static_stdcxx=False)
        if proc.stdout:
            logs.append('=== link ===\n' + proc.stdout)

    (out / 'compile.log').write_text('\n'.join(logs), encoding='utf8')
    if proc.returncode != 0:
        raise RuntimeError('linux-x86_64 link failed:\n' + proc.stdout)

    strip = shutil.which('strip')
    if strip:
        subprocess.run([strip, '--strip-unneeded', str(target)], cwd=out, check=True)
    os.chmod(target, 0o755)

    # Mandatory export verification (never silently skip if nm is missing).
    nm = shutil.which('nm')
    check(nm is not None, 'Linux build verification requires nm on PATH')
    syms = subprocess.check_output([nm, '-D', '--defined-only', str(target)], text=True)
    for sym in REQUIRED_EXPORTS:
        check(f' {sym}\n' in syms or f' {sym}@' in syms, f'missing Linux export {sym}')

    # Mandatory GLIBC (<= 2.28) + GLIBCXX (<= 3.4.25) compatibility gate.
    info = binary_gates.verify_linux_so(target, max_glibc=max_glibc, max_glibcxx=(3, 4, 25))
    max_found = max(info['glibc_versions']) if info['glibc_versions'] else (0, 0, 0)
    max_cxx = max(info['glibcxx_versions']) if info.get('glibcxx_versions') else None
    print(f'  GLIBC gate OK (max required: {max_found[:2]}, limit: {max_glibc[:2]}, max GLIBCXX: {max_cxx or "static"})',
          flush=True)
    return target


def build_all(out_root, *, stage_dir=None, max_glibc=(2, 28)):
    out_root = Path(out_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    stage = Path(stage_dir).resolve() if stage_dir else out_root
    stage.mkdir(parents=True, exist_ok=True)
    result = {}
    for tag, jit, std in (('bridge', False, True), ('aot', False, False), ('jit', True, False)):
        so = compile_linux(out_root / tag, jit=jit, standard=std, max_glibc=max_glibc)
        final_so = stage / tag / 'libxlua.so'
        if final_so != so:
            final_so.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(so, final_so)
            os.chmod(final_so, 0o755)
        result[tag] = dict(path=str(final_so), bytes=final_so.stat().st_size, sha256=sha(final_so.read_bytes()))
        print(f'linux-x86_64 {tag}: {final_so.stat().st_size:,} B  {result[tag]["sha256"]}', flush=True)
    (stage / 'linux.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--stage', type=Path, default=None, help='optional clean output folder containing only .so + linux.json')
    args = parser.parse_args()
    try:
        build_all(args.out, stage_dir=args.stage)
    except Exception as exc:
        msg = str(exc)
        print(msg, file=sys.stderr, flush=True)
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            lines = [line.strip() for line in msg.splitlines() if line.strip()]
            # Surface key diagnostic lines directly in GitHub Actions annotations.
            summary = ' | '.join(lines[:10])[:1800].replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
            print(f'::error::{summary}', flush=True)
        sys.exit(1)

"""Build Linux x86_64 shared libraries (libxlua.so) for bridge (D+), aot (E1), and jit (E2)."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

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


def compile_linux(out, jit, *, standard=False, luasocket=True, max_glibc=(2, 28)):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    cc, cxx = _find_toolchain()

    vm, xlua, src = native._collect_sources(out, standard=standard, posix=True, luasocket=luasocket)
    common = [
        '-fPIC', '-ffunction-sections', '-fdata-sections',
        '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB', '-DLUA_USE_POSIX', '-DLUA_USE_DLOPEN',
        *(['-DXLUA_NO_LUASOCKET'] if not luasocket else []),
        '-DZLUA_FAST_METATABLE=1',
        '-DZLUA_VM_NATIVE_JIT=' + str(int(jit)),
        '-DZLUA_VM_INLINE_VEC=' + str(int(not standard)),
        '-I' + str(vm), '-I' + str(xlua), '-I' + str(xlua / 'luasocket'), '-I' + str(native.NATIVE),
    ]
    if standard:
        common.extend(['-DXZ_STANDARD', '-include', str(native.NATIVE / 'standard_hooks.h'), '-I' + str(out)])

    objs, logs = native._run_clang_jobs(out, cc, cxx, src, common, restricted=False, manifest_name='compile-linux.json')
    target = out / 'libxlua.so'
    link_cmd = [
        cxx, '-shared', '-Wl,--gc-sections', '-Wl,--exclude-libs,ALL',
        '-Wl,-z,noexecstack', '-Wl,--build-id=none',
        '-static-libstdc++', '-static-libgcc',
        '-o', str(target), *[str(o) for o in objs], '-lm', '-ldl', '-lpthread',
    ]
    proc = subprocess.run(link_cmd, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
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

    # Mandatory GLIBC compatibility gate (blocks GLIBC_2.38+ drift from Ubuntu 24.04).
    info = binary_gates.verify_linux_so(target, max_glibc=max_glibc)
    max_found = max(info['glibc_versions']) if info['glibc_versions'] else (0, 0, 0)
    print(f'  GLIBC gate OK (max required: {max_found[:2]}, limit: {max_glibc[:2]})', flush=True)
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
    build_all(args.out, stage_dir=args.stage)

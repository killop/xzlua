"""Build Linux x86_64 shared libraries (libxlua.so) for bridge (D+), aot (E1), and jit (E2)."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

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


def compile_linux(out, jit, *, standard=False, luasocket=True):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    cc = shutil.which('clang') or shutil.which('gcc')
    cxx = shutil.which('clang++') or shutil.which('g++')
    check(cc and cxx, 'Linux x86_64 build requires clang/clang++ or gcc/g++')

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

    # Verify required symbols are exported
    nm = shutil.which('nm')
    if nm:
        syms = subprocess.check_output([nm, '-D', '--defined-only', str(target)], text=True)
        for sym in REQUIRED_EXPORTS:
            check(f' {sym}\n' in syms or f' {sym}@' in syms, f'missing Linux export {sym}')
    return target


def build_all(out_root):
    out_root = Path(out_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    result = {}
    for tag, jit, std in (('bridge', False, True), ('aot', False, False), ('jit', True, False)):
        so = compile_linux(out_root / tag, jit=jit, standard=std)
        result[tag] = dict(path=str(so), bytes=so.stat().st_size, sha256=sha(so.read_bytes()))
        print(f'linux-x86_64 {tag}: {so.stat().st_size:,} B  {result[tag]["sha256"]}', flush=True)
    (out_root / 'linux.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    build_all(args.out)

"""Strict NDK Clang warning & UB audit for XZLua native C++ sources across ARM64, x86_64, and PS5-static."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from freeze import ROOT, check
import native
from workdirs import TEST_ROOT, work_directory

STRICT_FLAGS = (
    '-Wall',
    '-Wextra',
    '-Wformat=2',
    '-Werror',
    '-Wno-unused-parameter',
    '-Wno-format-nonliteral',
)


def _configs():
    return [
        ('arm64_bridge', 'aarch64-linux-android21', True, False, ()),
        ('arm64_aot', 'aarch64-linux-android21', False, False, ()),
        ('arm64_jit', 'aarch64-linux-android21', False, True, ()),
        ('x86_64_bridge', 'x86_64-linux-android21', True, False, ()),
        ('x86_64_aot', 'x86_64-linux-android21', False, False, ()),
        ('x86_64_jit', 'x86_64-linux-android21', False, True, ()),
        ('ps5_static_aot', 'x86_64-linux-android21', False, False,
         ('-D__PROSPERO__=1', '-DXZLUA_STATIC_LIB=1', '-DXZLUA_STATIC_IL2CPP=1', '-DXLUA_NO_LUASOCKET=1')),
    ]


def run_audit(work=None, ndk=None):
    work = work_directory(work or (TEST_ROOT / 'clang-ub-audit'))
    check(work.is_relative_to(TEST_ROOT.resolve()), 'use test/ for clang audit outputs')
    work.mkdir(parents=True, exist_ok=True)
    ndk_root, bin_dir = native.find_ndk(ndk)
    exe = '.exe' if os.name == 'nt' else ''
    cxx = str(bin_dir / ('clang++' + exe))

    lua_src, lua_cfg = native.standard_lua()
    lua_hdr = work / 'lua53-hdr'
    lua_hdr.mkdir(parents=True, exist_ok=True)
    (lua_hdr / 'luaconf.h').write_text(lua_cfg, encoding='utf8', newline='\n')

    results = {}
    warnings_total = 0
    for label, triple, standard, jit, extra in _configs():
        common = [
            cxx, f'--target={triple}', '-std=c++17', '-O2', '-fexceptions', '-fno-rtti',
            '-fsyntax-only',
            *STRICT_FLAGS,
            '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB',
            '-DZLUA_FAST_METATABLE=1',
            f'-DZLUA_VM_NATIVE_JIT={1 if jit else 0}',
            f'-DZLUA_VM_INLINE_VEC={0 if standard else 1}',
            *extra,
        ]
        if standard:
            common += [
                '-DXZ_STANDARD',
                '-include', str(ROOT / 'native/standard_hooks.h'),
                '-isystem', str(lua_hdr),
                '-isystem', str(lua_src),
                '-isystem', str(ROOT / 'native/xlua'),
            ]
        else:
            common += [
                '-isystem', str(ROOT / 'native/zluavm'),
                '-isystem', str(ROOT / 'native/xlua'),
            ]
        common += ['-I', str(ROOT / 'native')]

        sources = ['native/host.cpp', 'native/layout.cpp', 'native/xz_alloc.cpp']
        if label in ('arm64_bridge', 'x86_64_bridge'):
            sources.append('native/XZLuaIl2CppGuard.cpp')

        cfg_warns = []
        for rel in sources:
            proc = subprocess.run(
                [*common, str(ROOT / rel)],
                cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            out = (proc.stdout or '').strip()
            check(proc.returncode == 0, f'Clang strict UB audit failed on {label}/{rel}:\n{out}')
            if out:
                cfg_warns.append(f'{rel}: {out}')
                warnings_total += out.count('warning:')
        results[label] = dict(ok=True, sources=sources, warnings=cfg_warns)

    check(warnings_total == 0, f'Clang strict UB audit emitted {warnings_total} warning(s)')
    report = dict(
        ok=True,
        ndk=str(ndk_root),
        configs=len(results),
        warningsTotal=warnings_total,
        results=results,
    )
    (work / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf8', newline='\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=TEST_ROOT / 'clang-ub-audit')
    parser.add_argument('--ndk', type=Path, default=None)
    args = parser.parse_args()
    rep = run_audit(work=args.work, ndk=args.ndk)
    print(json.dumps(rep, indent=2))
    if rep['warningsTotal'] > 0:
        sys.stderr.write(f"WARNING: {rep['warningsTotal']} non-fatal warnings detected\n")


if __name__ == '__main__':
    main()

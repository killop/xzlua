"""Tier-1 Industrial Gate: Path-sensitive Clang Static Analyzer & bugprone audit via clang-tidy."""
import argparse
import json
import os
from pathlib import Path
import subprocess

from freeze import ROOT, check
import native
from workdirs import TEST_ROOT, work_directory

CHECKS = ','.join([
    '-*',
    'clang-analyzer-core.DivideZero',
    'clang-analyzer-core.NullDereference',
    'clang-analyzer-core.UndefinedBinaryOperatorResult',
    'clang-analyzer-core.uninitialized.*',
    'clang-analyzer-cplusplus.NewDelete',
    'clang-analyzer-cplusplus.NewDeleteLeaks',
    'clang-analyzer-deadcode.DeadStores',
    'bugprone-dangling-handle',
    'bugprone-infinite-loop',
    'bugprone-suspicious-memset-usage',
    'bugprone-use-after-move',
])

# Fail only on our own XZLua native sources (never on frozen upstream vendor/xlua/zluavm headers).
HEADER_FILTER = r'.*native[/\\](host|layout|xz_alloc|native_store|native_types|standard_dispatch|reverse|bridge|frame|object|platform|records|elements|packed|XZLuaIl2CppGuard)\.(cpp|h|inl)$'


def find_clang_tidy(ndk=None):
    exe = '.exe' if os.name == 'nt' else ''
    try:
        _, bin_dir = native.find_ndk(ndk)
        cand = bin_dir / ('clang-tidy' + exe)
        if cand.is_file():
            return cand
    except Exception:
        pass
    import shutil
    found = shutil.which('clang-tidy')
    return Path(found) if found else None


def run_clang_tidy(work=None, ndk=None):
    tidy = find_clang_tidy(ndk)
    if tidy is None:
        return {'skipped': True, 'reason': 'clang-tidy not found'}

    work = work_directory(work or (TEST_ROOT / 'clang-tidy-gate'))
    check(work.is_relative_to(TEST_ROOT.resolve()), 'use test/ for clang-tidy outputs')
    work.mkdir(parents=True, exist_ok=True)

    lua_src, lua_cfg = native.standard_lua()
    lua_hdr = work / 'lua53-hdr'
    lua_hdr.mkdir(parents=True, exist_ok=True)
    (lua_hdr / 'luaconf.h').write_text(lua_cfg, encoding='utf8', newline='\n')

    results = {}
    findings = []

    configs = [
        ('arm64_bridge', 'aarch64-linux-android21', True, False),
        ('arm64_aot', 'aarch64-linux-android21', False, False),
        ('x86_64_jit', 'x86_64-linux-android21', False, True),
    ]

    for label, triple, standard, jit in configs:
        flags = [
            f'--target={triple}', '-std=c++17', '-O2', '-fexceptions', '-fno-rtti',
            '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB',
            '-DZLUA_FAST_METATABLE=1',
            f'-DZLUA_VM_NATIVE_JIT={1 if jit else 0}',
            f'-DZLUA_VM_INLINE_VEC={0 if standard else 1}',
        ]
        if standard:
            flags += [
                '-DXZ_STANDARD',
                '-include', str(ROOT / 'native/standard_hooks.h'),
                '-isystem', str(lua_hdr),
                '-isystem', str(lua_src),
                '-isystem', str(ROOT / 'native/xlua'),
            ]
        else:
            flags += [
                '-isystem', str(ROOT / 'native/zluavm'),
                '-isystem', str(ROOT / 'native/xlua'),
            ]
        flags += ['-I', str(ROOT / 'native')]

        sources = ['native/host.cpp', 'native/layout.cpp', 'native/xz_alloc.cpp']
        if label == 'arm64_bridge':
            sources.append('native/XZLuaIl2CppGuard.cpp')

        cfg_issues = []
        for rel in sources:
            cmd = [
                str(tidy),
                f'--checks={CHECKS}',
                f'--header-filter={HEADER_FILTER}',
                '--warnings-as-errors=clang-analyzer-core.*,clang-analyzer-cplusplus.*,bugprone-*',
                str(ROOT / rel),
                '--',
                *flags,
            ]
            proc = subprocess.run(cmd, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            out = (proc.stdout or '').strip()
            # Filter out harmless summary lines like "123 warnings generated." from suppressed upstream headers.
            real_lines = [
                ln for ln in out.splitlines()
                if ('error:' in ln or 'warning:' in ln)
                and ('native\\host.cpp' in ln or 'native/host.cpp' in ln
                     or 'native\\layout.cpp' in ln or 'native/layout.cpp' in ln
                     or 'native\\xz_alloc.' in ln or 'native/xz_alloc.' in ln
                     or 'native\\native_' in ln or 'native/native_' in ln
                     or 'native\\standard_dispatch' in ln or 'native/standard_dispatch' in ln
                     or 'native\\reverse.inl' in ln or 'native/reverse.inl' in ln
                     or 'native\\XZLuaIl2CppGuard.cpp' in ln or 'native/XZLuaIl2CppGuard.cpp' in ln)
            ]
            if proc.returncode != 0 or real_lines:
                cfg_issues.append({'source': rel, 'rc': proc.returncode, 'lines': real_lines, 'raw': out})
                findings.extend(real_lines)
        results[label] = {'ok': len(cfg_issues) == 0, 'sources': sources, 'issues': cfg_issues}
        check(len(cfg_issues) == 0, f'clang-tidy static analyzer failed on {label}:\n' + json.dumps(cfg_issues, indent=2))

    report = {'skipped': False, 'ok': True, 'clangTidy': str(tidy), 'configs': len(results), 'findings': len(findings), 'results': results}
    (work / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf8', newline='\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=TEST_ROOT / 'clang-tidy-gate')
    parser.add_argument('--ndk', type=Path, default=None)
    args = parser.parse_args()
    rep = run_clang_tidy(work=args.work, ndk=args.ndk)
    print(json.dumps(rep, indent=2))


if __name__ == '__main__':
    main()

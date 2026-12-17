"""Tier-3 Gate: Structured Differential Fuzzing across D+ (bridge), E1 (aot), and E2 (jit).

Compiles tools/diff_fuzzer.cpp (MSVC on Windows, Clang + optional libFuzzer on Linux) and runs
structured randomized Lua programs simultaneously against all 3 engines, asserting 0 divergences.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

from freeze import ROOT, check
import funplus_upm
import native
from workdirs import TEST_ROOT

TOOLS = ROOT / 'tools'


def run_diff_fuzz(iterations=1000, seed=20261217, work=None):
    work_dir = Path(work) if work else (TEST_ROOT / 'diff-fuzz')
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)

    pkg = ROOT / 'dist' / funplus_upm.VERSION / 'com.funplus.xzlua'
    if os.name == 'nt':
        libs = funplus_upm.resolve_win64_dlls()
    else:
        libs = {}
        for tag in ('bridge', 'aot', 'jit'):
            p = pkg / 'Plugins~' / tag / 'Linux/x86_64/libxlua.so'
            check(p.is_file(), f'missing xlua library for {tag}: {p}')
            libs[tag] = p

    if os.name == 'nt':
        native.setup_compiler()
        exe = work_dir / 'diff_fuzzer.exe'
        cmd = [
            'cl.exe', '/nologo', '/utf-8', '/std:c++17', '/EHsc', '/MD', '/O2',
            str(TOOLS / 'diff_fuzzer.cpp'),
            f'/Fe:{exe}',
            f'/Fo:{work_dir / "diff_fuzzer.obj"}',
            '/link', '/INCREMENTAL:NO',
        ]
    else:
        exe = work_dir / 'diff_fuzzer'
        cmd = [
            'clang++', '-std=c++17', '-O2', '-fexceptions',
            str(TOOLS / 'diff_fuzzer.cpp'), '-ldl', '-o', str(exe),
        ]
    proc = subprocess.run(cmd, cwd=work_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    check(proc.returncode == 0, f'diff_fuzzer compile failed:\n{proc.stdout}')

    run = subprocess.run(
        [str(exe), str(libs['bridge']), str(libs['aot']), str(libs['jit']), str(iterations), str(seed)],
        cwd=work_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    print(run.stdout, end='', flush=True)
    check(run.returncode == 0, f'Differential fuzzing detected a divergence (rc={run.returncode}):\n{run.stdout}')
    jit_entries_total = 0
    for token in run.stdout.strip().split('|'):
        if token.startswith('jit_entries_total='):
            jit_entries_total = int(token.split('=', 1)[1])
    check(jit_entries_total > 0, f'Differential fuzzer did not execute E2 JIT loops: {run.stdout}')

    report = {
        'ok': True,
        'iterations': iterations,
        'seed': seed,
        'engines': ['D+', 'E1', 'E2'],
        'divergences': 0,
        'jitEntriesTotal': jit_entries_total,
        'output': run.stdout.strip(),
    }
    (work_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--iterations', type=int, default=1000)
    parser.add_argument('--seed', type=int, default=20261217)
    parser.add_argument('--work', type=Path, default=None)
    args = parser.parse_args()
    rep = run_diff_fuzz(iterations=args.iterations, seed=args.seed, work=args.work)
    print(json.dumps(rep, indent=2))


if __name__ == '__main__':
    main()

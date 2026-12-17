"""Cumulative 3-Tier Test System for XZLua.

Tier 1 (Default / Fast Comprehensive Gate — ~1-2 min local):
  - All offline unit & architecture regression suites (tools/test_*.py, 186+ tests)
  - 5 Hell-Mode local real-execution gates:
      * Unity Roslyn csc.dll 24-case cross-assembly & macro matrix
      * Mono.Cecil multi-asmdef Hotfix injection (+ P1-4 generic downgrade & P2-4 exit code)
      * .NET 6 managed LuaEnv <-> Win64 3-engine (D+/E1/E2) + HOTFIX_ENABLE 8-thread + M10 0.2.19 review torture
      * MSVC ASan 12-suite native fault injection + 2-DLL EH + Suite 12 (0.2.19 review) + 18k chaos fuzz
      * Android NDK Clang -Wall -Wextra -Werror 7-config strict UB audit (ARM64 / x86_64 / PS5-static)
  - 6 Lightweight Industrial Gates:
      * clang-tidy path-sensitive Clang Static Analyzer & bugprone audit
      * Property-based NativeObjectStore shadow model + automatic ddmin shrinker across D+/E1/E2
      * Systematic concurrency interleaving torture (Dispose/Tick/DetachEvents/DoString + InvokeSessionEnd lock leak)
      * Linux CI Clang ASan+UBSan / TSan / QEMU ARM64 / llvm-cov gate (contract check on Win, live exec on Linux)

Tier 2 (Release Merge Verification — Approval-Gated via --approve-tier2):
  - CUMULATIVE: Full Tier 1
  - 5-Platform Cloud CI prebuilt binary compliance gates (Win64 / Android 16KB / Linux glibc<=2.28 / macOS Universal / iOS)
  - Real Unity 2022.3 IL2CPP & Standalone Mono end-to-end verification (tools/verify_funplus_upm.py + LinkScanner High-Strip A/B)

Tier 3 (Full Heavy Endurance, Fuzzing, Mutation & Benchmarks — Approval-Gated via --approve-tier3):
  - CUMULATIVE: Full Tier 1 + Full Tier 2
  - 809-case Cross-Host Semantic Parity Matrix (tools/parity.py)
  - Performance & Memory Benchmarks (Scale60 / GC60 / 11-op / 1,200-frame / 1,000-type retention)
  - Long-duration Soak Memory-Slope Test (tools/soak_test.py, 15 min)
  - Structured Differential Fuzzing across D+/E1/E2 (tools/diff_fuzz_gate.py)
  - Targeted Mutation Testing (tools/mutation_test.py)
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from workdirs import TEST_ROOT

# Tests inside tools/test_funplus_upm.py that specifically require Tier-2 Cloud 5-platform binaries
# or live Unity IL2CPP Player verification runs.
TIER2_ONLY_TEST_METHODS = {
    'test_prebuilt_five_platform_binary_compliance_gates',
    'test_live_unity_three_engine_switch_and_hardening_verification',
    'test_live_unity_high_stripping_lua_link_scanner_ab',
}

# Pure C++ native-only gates that can be safely skipped in --managed-only (Channel A)
# when sources.fingerprint() proves native/ C/C++ sources are bit-for-bit unchanged.
NATIVE_CPP_ONLY_TEST_METHODS = {
    'test_native_asan_hell_fault_injection_and_fuzz',
    'test_ndk_clang_strict_ub_audit',
    'test_clang_tidy_path_sensitive_static_analysis',
    'test_property_based_object_store_model_and_shrinker',
}


def _iter_tests(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_tests(item)
        else:
            yield item


def discover_tier1_suite(*, managed_only=False):
    loader = unittest.TestLoader()
    raw = loader.discover(str(TOOLS_DIR), pattern='test_*.py', top_level_dir=str(TOOLS_DIR))
    filtered = unittest.TestSuite()
    excluded = []
    skip_methods = set(TIER2_ONLY_TEST_METHODS)
    if managed_only:
        skip_methods |= NATIVE_CPP_ONLY_TEST_METHODS
    for test in _iter_tests(raw):
        method = getattr(test, '_testMethodName', '')
        if method in skip_methods:
            excluded.append(test.id())
        else:
            filtered.addTest(test)
    return filtered, excluded


def run_tier1(*, verbosity=2, managed_only=False):
    print('=' * 78)
    if managed_only:
        print('[TIER 1 · MANAGED-ONLY] Fast Managed Gate (Offline Suites + Roslyn + Cecil Hotfix + .NET 6 + Concurrency)')
    else:
        print('[TIER 1] Fast Comprehensive Gate (All Offline Suites + 5 Hell-Mode + 6 Industrial Gates)')
    print('=' * 78, flush=True)
    t0 = time.monotonic()
    suite, excluded = discover_tier1_suite(managed_only=managed_only)
    runner = unittest.TextTestRunner(verbosity=verbosity, stream=sys.stdout)
    res = runner.run(suite)
    elapsed = round(time.monotonic() - t0, 2)

    summary = {
        'tier': 1,
        'managedOnly': managed_only,
        'ok': res.wasSuccessful(),
        'testsRun': res.testsRun,
        'failures': len(res.failures),
        'errors': len(res.errors),
        'skipped': len(res.skipped),
        'excludedTier2Only': excluded,
        'elapsedSeconds': elapsed,
    }
    print('\n' + '-' * 78)
    print(
        f"[TIER 1 SCORECARD] status={'PASS' if summary['ok'] else 'FAIL'} | "
        f"run={summary['testsRun']} | fail={summary['failures']} | "
        f"err={summary['errors']} | skip={summary['skipped']} | time={elapsed}s"
    )
    print('-' * 78, flush=True)
    return summary


def run_tier2(*, verbosity=2, run_unity_verify=True):
    t1 = run_tier1(verbosity=verbosity)
    if not t1['ok']:
        return {'tier': 2, 'ok': False, 'failedAt': 'tier1', 'tier1': t1}

    print('\n' + '=' * 78)
    print('[TIER 2] Release Merge Gate (5-Platform Binary Compliance + Real Unity IL2CPP Verification)')
    print('=' * 78, flush=True)
    t0 = time.monotonic()

    steps = []
    if run_unity_verify:
        import csc_matrix
        import funplus_upm
        ed = csc_matrix.find_unity_editor_data()
        candidates = [
            Path(r'D:\Unity\3.0.1.ac955b9a69e3\Unity.exe'),
            *((ed.parent / 'Unity.exe',) if ed is not None else ()),
        ]
        unity_exe = next((
            p for p in candidates
            if p.is_file() and (p.parent / 'Data/PlaybackEngines/WindowsStandaloneSupport/Variations/win64_player_nondevelopment_il2cpp').is_dir()
        ), None)
        if unity_exe is None:
            unity_exe = next((p for p in candidates if p.is_file()), None)
        if unity_exe is None or not unity_exe.is_file():
            return {'tier': 2, 'ok': False, 'failedAt': 'unity_not_found', 'tier1': t1}
        cmd = [
            sys.executable, str(TOOLS_DIR / 'verify_funplus_upm.py'),
            '--pkg', str(ROOT / 'dist' / funplus_upm.VERSION / 'com.funplus.xzlua'),
            '--work', str(TEST_ROOT / f'verify-{funplus_upm.VERSION}'),
            '--unity', str(unity_exe),
        ]
        proc = subprocess.run(cmd, cwd=ROOT)
        steps.append({'step': 'verify_funplus_upm.py', 'rc': proc.returncode})
        if proc.returncode != 0:
            return {'tier': 2, 'ok': False, 'failedAt': 'verify_funplus_upm', 'tier1': t1, 'steps': steps}
        proof_src = TEST_ROOT / f'verify-{funplus_upm.VERSION}' / 'switch_verification.json'
        if proof_src.is_file():
            import shutil
            dst = ROOT / 'reports/package/switch_verification.json'
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(proof_src, dst)

    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    import test_funplus_upm
    for method in sorted(TIER2_ONLY_TEST_METHODS):
        suite.addTest(test_funplus_upm.FunPlusUnifiedPackageTests(method))
    res = unittest.TextTestRunner(verbosity=verbosity, stream=sys.stdout).run(suite)
    elapsed = round(time.monotonic() - t0, 2)

    return {
        'tier': 2,
        'ok': res.wasSuccessful(),
        'tier1': t1,
        'tier2TestsRun': res.testsRun,
        'tier2Failures': len(res.failures),
        'tier2Errors': len(res.errors),
        'steps': steps,
        'elapsedSeconds': elapsed,
    }


def run_tier3(*, verbosity=2, soak_minutes=15.0, fuzz_iterations=5000):
    t2 = run_tier2(verbosity=verbosity)
    if not t2['ok']:
        return {'tier': 3, 'ok': False, 'failedAt': 'tier2', 'tier2': t2}

    print('\n' + '=' * 78)
    print('[TIER 3] Heavy Endurance, 809-Parity, Benchmarks, Diff-Fuzz, Soak & Mutation Gate')
    print('=' * 78, flush=True)
    t0 = time.monotonic()

    heavy_commands = [
        ('parity_809', [sys.executable, str(TOOLS_DIR / 'parity.py'), 'all']),
        ('soak_memory_slope', [sys.executable, str(TOOLS_DIR / 'soak_test.py'), '--minutes', str(soak_minutes)]),
        ('diff_fuzzer', [sys.executable, str(TOOLS_DIR / 'diff_fuzz_gate.py'), '--iterations', str(fuzz_iterations)]),
        ('mutation_test', [sys.executable, str(TOOLS_DIR / 'mutation_test.py')]),
    ]
    steps = []
    all_ok = True
    for name, cmd in heavy_commands:
        print(f'\n>>> [TIER 3] Running {name}: {" ".join(cmd)}', flush=True)
        proc = subprocess.run(cmd, cwd=ROOT)
        steps.append({'step': name, 'rc': proc.returncode})
        if proc.returncode != 0:
            all_ok = False
            break

    return {
        'tier': 3,
        'ok': all_ok,
        'tier2': t2,
        'tier3Steps': steps,
        'elapsedSeconds': round(time.monotonic() - t0, 2),
    }


def print_manifest():
    suite, excluded = discover_tier1_suite()
    managed_suite, _ = discover_tier1_suite(managed_only=True)
    manifest = {
        'workflow_1_lightweight_test_tier1': {
            'label': '轻量级测试 (Tier 1)',
            'command': 'python -B tools/run_tests.py --tier 1  (纯改 C# 可加 --managed-only)',
            'description': 'All offline unit suites + 5 Hell-Mode local execution gates + 6 lightweight industrial gates',
            'estimatedDuration': '~1 min local Windows (--managed-only ~30s; Linux CI sanitizers & QEMU ARM64 ~2-4m)',
            'approvalRequired': False,
            'testCount': suite.countTestCases(),
            'managedOnlyTestCount': managed_suite.countTestCases(),
            'includes': [
                'tools/test_*.py (offline unit, patchset, UPM, ABI, platform & 22-bug regression tests)',
                'tools/csc_matrix.py (Unity Roslyn 24-case cross-assembly & macro matrix)',
                'tools/hotfix_cecil_gate.py (Mono.Cecil multi-asmdef Hotfix + P1-4 + P2-4)',
                'tools/managed_runtime_torture.py (.NET 6 5-config D+/E1/E2 + HOTFIX 8-thread + M10)',
                'tools/native_fault_test.py (MSVC ASan 12-suite + 2-DLL EH + Suite 12 + 18k chaos fuzz)',
                'tools/clang_ub_audit.py (NDK Clang -Wall -Wextra -Werror 7-config)',
                'tools/clang_tidy_gate.py (Path-sensitive Clang Static Analyzer & bugprone audit)',
                'tools/property_model_gate.py (NativeObjectStore shadow model + automatic ddmin shrinker)',
                'tools/concurrency_interleave_gate.py (32x8 Dispose/Tick/DoString races + InvokeSessionEnd lock check)',
                'tools/linux_sanitizer_gate.py + .github/workflows/tier1-sanitizers.yml (ASan+UBSan, TSan, QEMU ARM64, llvm-cov)',
            ],
        },
        'workflow_2_patch_release': {
            'label': '小版本 (Patch Release, <10 min)',
            'command': 'python -B tools/release_patch.py --version <X.Y.Z> [--execute] [--push]',
            'description': 'Auto-routed <10 min patch release with automatic annotated Git tag v<X.Y.Z>',
            'estimatedDuration': 'Channel A (managed-only): 2-3 min | Channel B (native + parallel CI/Unity): 5-8 min',
            'approvalRequired': True,
            'approvalFlag': '--execute / --push',
            'tagsRelease': 'v<X.Y.Z> (annotated tag)',
        },
        'workflow_3_major_release_tier2': {
            'label': '大版本 (Major Release · Tier 2)',
            'command': 'python -B tools/run_tests.py --tier 2 --approve-tier2',
            'description': 'CUMULATIVE: Full Tier 1 + 5-platform Cloud CI binary compliance + clean-workspace real Unity 2022.3 IL2CPP/Mono verification + docs sync + annotated Git tag v<X.Y.Z>',
            'estimatedDuration': '~10-15 min',
            'approvalRequired': True,
            'approvalFlag': '--approve-tier2',
            'tagsRelease': 'v<X.Y.Z> (annotated tag)',
            'adds': [
                *excluded,
                'tools/verify_funplus_upm.py (Live Unity IL2CPP 3-engine switch, kill-switch, LinkScanner High-Strip A/B)',
            ],
        },
        'workflow_4_ultimate_test_tier3': {
            'label': '终极测试 (Ultimate · Tier 3)',
            'command': 'python -B tools/run_tests.py --tier 3 --approve-tier3',
            'description': 'CUMULATIVE: Full Tier 1 + Full Tier 2 + 809-case parity + benchmarks + soak + diff-fuzz + mutation',
            'estimatedDuration': '1-3 hours+',
            'approvalRequired': True,
            'approvalFlag': '--approve-tier3',
            'adds': [
                'tools/parity.py all (809-case cross-host parity matrix)',
                'tools/soak_test.py (15-min steady-state memory slope leak audit)',
                'tools/diff_fuzz_gate.py + tools/diff_fuzzer.cpp (Structured differential fuzzing across D+/E1/E2)',
                'tools/mutation_test.py (Targeted mutation testing & kill score audit)',
                'Benchmarks: tools/scale.py, tools/gc60.py, tools/binding_bench.py, tools/frametime.py, tools/retention.py',
            ],
        },
    }
    print(json.dumps(manifest, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description='XZLua Cumulative 3-Tier Test Runner')
    parser.add_argument('--tier', type=int, choices=(1, 2, 3), default=1,
                        help='Test tier to execute (1=Fast Comprehensive, 2=Tier1+Unity/5-Plat, 3=Tier1+Tier2+Heavy)')
    parser.add_argument('--list', action='store_true', help='Print cumulative 3-tier manifest and exit')
    parser.add_argument('--approve-tier2', action='store_true',
                        help='Explicit user approval required to run Tier 2 (Unity IL2CPP & 5-platform CI gates)')
    parser.add_argument('--approve-tier3', action='store_true',
                        help='Explicit user approval required to run Tier 3 (Soak, Deep Fuzz, Mutation, Benchmarks)')
    parser.add_argument('--skip-unity-verify', action='store_true',
                        help='Tier 2 only: assume verify_funplus_upm.py already ran and validate artifacts only')
    parser.add_argument('--managed-only', action='store_true',
                        help='Tier 1 only: skip pure C++ native gates when native/ sources are unchanged (~25-30s)')
    parser.add_argument('--soak-minutes', type=float, default=15.0, help='Tier 3 soak duration in minutes')
    parser.add_argument('--fuzz-iterations', type=int, default=5000, help='Tier 3 diff-fuzz iteration count')
    parser.add_argument('-q', '--quiet', action='store_true', help='Lower unittest verbosity')
    args = parser.parse_args()

    if args.list:
        print_manifest()
        return 0

    verbosity = 1 if args.quiet else 2

    if args.tier == 2 and not args.approve_tier2:
        print(
            'REFUSED: Tier 2 includes heavy real Unity IL2CPP builds and 5-platform Cloud CI binary gates.\n'
            'Re-run with --tier 2 --approve-tier2 ONLY after explicit user approval.',
            file=sys.stderr,
        )
        return 2

    if args.tier == 3 and not args.approve_tier3:
        print(
            'REFUSED: Tier 3 includes Tier 1 + Tier 2 + 15-min Soak, 809-case Parity, Deep Differential Fuzzing, '
            'Mutation Testing, and Benchmarks.\n'
            'Re-run with --tier 3 --approve-tier3 ONLY after explicit user approval.',
            file=sys.stderr,
        )
        return 2

    if args.tier == 1:
        rep = run_tier1(verbosity=verbosity, managed_only=args.managed_only)
    elif args.tier == 2:
        rep = run_tier2(verbosity=verbosity, run_unity_verify=not args.skip_unity_verify)
    else:
        rep = run_tier3(verbosity=verbosity, soak_minutes=args.soak_minutes, fuzz_iterations=args.fuzz_iterations)

    out_dir = TEST_ROOT / 'tier-reports'
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f'tier{args.tier}-latest.json').write_text(json.dumps(rep, indent=2) + '\n', encoding='utf8')
    return 0 if rep['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

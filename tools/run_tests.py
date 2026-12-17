"""Cumulative 3-Tier Test System & Single-Source Workflow Manifest for XZLua.

All 4 workflows (轻量级测试 / 小版本 / 大版本 / 终极测试) share ONE declarative registry
driving `--list`, command dispatch, unique non-colliding work directories, and CLI validation.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
import uuid

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from workdirs import TEST_ROOT

# Tests inside tools/test_funplus_upm.py that specifically require Tier-2 Cloud 5-platform binaries
# or live Unity IL2CPP Player verification runs.
TIER2_ONLY_TEST_METHODS = (
    'test_prebuilt_five_platform_binary_compliance_gates',
    'test_live_unity_three_engine_switch_and_hardening_verification',
    'test_live_unity_high_stripping_lua_link_scanner_ab',
)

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


def _unity_candidates():
    import csc_matrix
    ed = csc_matrix.find_unity_editor_data()
    seen = set()
    out = []
    for p in (
        Path(r'D:\Unity\3.0.1.ac955b9a69e3\Unity.exe'),
        *((ed.parent / 'Unity.exe',) if ed is not None else ()),
        Path(r'C:\Program Files\Unity\Hub\Editor\2022.3.60f1\Editor\Unity.exe'),
    ):
        if p.is_file():
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(rp)
    hub = Path(r'C:\Program Files\Unity\Hub\Editor')
    if hub.is_dir():
        for folder in sorted(hub.iterdir(), reverse=True):
            exe = folder / 'Editor/Unity.exe'
            if exe.is_file():
                rp = exe.resolve()
                if rp not in seen:
                    seen.add(rp)
                    out.append(rp)
    return out


def find_unity_for_backend(backend: str, explicit: Path | None = None) -> Path | None:
    """Locate a Unity 2022.3 editor with Win64 IL2CPP or Win64 Mono playback support."""
    if explicit is not None:
        return Path(explicit)
    marker = (
        'Data/PlaybackEngines/WindowsStandaloneSupport/Variations/win64_player_nondevelopment_il2cpp'
        if backend == 'il2cpp'
        else 'Data/PlaybackEngines/WindowsStandaloneSupport/Variations/win64_player_nondevelopment_mono'
    )
    for exe in _unity_candidates():
        if (exe.parent / marker).is_dir():
            return exe
    return None


def allocate_fresh_workdir(prefix: str, *, base: Path = TEST_ROOT) -> Path:
    """Allocate a guaranteed non-existent work directory under test/ so repeated runs never collide."""
    stamp = time.strftime('%Y%m%d-%H%M%S')
    for _ in range(16):
        cand = base / f'{prefix}-{stamp}-{os.getpid()}-{uuid.uuid4().hex[:6]}'
        if not cand.exists():
            return cand
    raise RuntimeError(f'Unable to allocate unique work directory for prefix {prefix}')


def prepare_profile_dist(work_root: Path, *, explicit_dist: Path | None = None) -> Path:
    """Ensure a valid profile-organized dist directory (with profiles D/D+/E1/E2) exists for Tier 3."""
    if explicit_dist is not None:
        val = Path(explicit_dist) / 'validation.json'
        if val.is_file() and 'profiles' in json.loads(val.read_text('utf8')):
            return Path(explicit_dist)
        raise ValueError(f'Invalid --profile-dist (missing profiles validation.json): {explicit_dist}')

    default_auto = ROOT / 'dist/auto'
    if (default_auto / 'validation.json').is_file():
        doc = json.loads((default_auto / 'validation.json').read_text('utf8'))
        if 'profiles' in doc:
            return default_auto

    # Build a fresh profile-organized bundle inside work_root using verified Win64 plugins.
    import autobuild
    import funplus_upm
    import sources
    dlls = funplus_upm.resolve_win64_dlls()
    bundle_work = work_root / 'profile-bundle'
    plugins_stage = bundle_work / 'plugins'
    fp = sources.fingerprint()
    hashes = {}
    for tag, src_dll in dlls.items():
        dst = plugins_stage / tag / 'xlua.dll'
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_dll, dst)
        from freeze import sha
        hashes[tag] = sha(dst.read_bytes())
    sources.save(plugins_stage / 'build.json', {'inputs': fp, 'dlls': hashes})
    autobuild.bundle(bundle_work, plugins=plugins_stage)
    return bundle_work / 'dist'


def build_tier2_plan(
    *,
    pkg_dir: Path,
    il2cpp_unity: Path | None,
    mono_unity: Path | None,
    il2cpp_work: Path,
    mono_work: Path,
    run_unity_verify: bool = True,
):
    """Single source of truth for Tier-2 (大版本) executable steps and artifacts."""
    steps = []
    if run_unity_verify:
        steps.append({
            'id': 'unity_il2cpp_full',
            'label': 'Live Unity IL2CPP (E1/D+/E2 switch, Kill-Switch, High-Strip A/B)',
            'cmd': [
                sys.executable, '-B', str(TOOLS_DIR / 'verify_funplus_upm.py'),
                '--backend', 'il2cpp',
                '--pkg', str(pkg_dir),
                '--work', str(il2cpp_work),
                '--unity', str(il2cpp_unity or Path('<UNITY_IL2CPP>')),
            ],
            'requiresUnity': 'il2cpp',
            'workDir': str(il2cpp_work),
            'proofOutput': str(il2cpp_work / 'switch_verification.json'),
            'publishReport': str(ROOT / 'reports/package/switch_verification.json'),
        })
        steps.append({
            'id': 'unity_standalone_mono',
            'label': 'Live Unity Standalone Mono Player verification',
            'cmd': [
                sys.executable, '-B', str(TOOLS_DIR / 'verify_funplus_upm.py'),
                '--backend', 'mono',
                '--pkg', str(pkg_dir),
                '--work', str(mono_work),
                '--unity', str(mono_unity or Path('<UNITY_MONO>')),
            ],
            'requiresUnity': 'mono',
            'workDir': str(mono_work),
            'proofOutput': str(mono_work / 'mono_verification.json'),
            'publishReport': str(ROOT / 'reports/package/mono_verification.json'),
        })
    return steps


def build_tier3_plan(
    *,
    unity_exe: Path,
    profile_dist: Path,
    work_root: Path,
    soak_minutes: float = 15.0,
    fuzz_iterations: int = 5000,
):
    """Single source of truth for ALL Tier-3 (终极测试) executable commands."""
    py = sys.executable
    return [
        {
            'id': 'parity_809',
            'label': '809-case Cross-Host Semantic Parity Matrix (D/D+/E1/E2 Editor + Player)',
            'cmd': [py, '-B', str(TOOLS_DIR / 'parity.py'), 'all',
                    '--unity', str(unity_exe), '--dist', str(profile_dist),
                    '--work', str(work_root / 'parity')],
            'report': str(work_root / 'parity/parity.json'),
        },
        {
            'id': 'benchmark_scale',
            'label': 'Scale60 / 1,000-type Scale Benchmark (E1)',
            'cmd': [py, '-B', str(TOOLS_DIR / 'scale.py'), 'E1',
                    '--size', '1000', '--unity', str(unity_exe),
                    '--dist', str(profile_dist), '--work', str(work_root / 'scale')],
            'report': str(work_root / 'scale'),
        },
        {
            'id': 'benchmark_gc60',
            'label': 'GC60 Allocation & Retention Benchmark (E1 release)',
            'cmd': [py, '-B', str(TOOLS_DIR / 'gc60.py'), 'E1', 'release',
                    '--unity', str(unity_exe), '--work', str(work_root / 'gc60')],
            'report': str(work_root / 'gc60'),
        },
        {
            'id': 'benchmark_binding_11op',
            'label': '11-op Binding Benchmark vs Stock ZLua (--all-profiles)',
            'cmd': [py, '-B', str(TOOLS_DIR / 'binding_bench.py'), 'measure',
                    '--unity', str(unity_exe), '--dist', str(profile_dist),
                    '--work', str(work_root / 'binding-bench'), '--all-profiles'],
            'report': str(work_root / 'binding-bench'),
        },
        {
            'id': 'benchmark_frametime',
            'label': '1,200-frame P50/P95/P99/P99.9 Frame-Time Benchmark',
            'cmd': [py, '-B', str(TOOLS_DIR / 'frametime.py'), 'measure',
                    '--unity', str(unity_exe), '--dist', str(profile_dist),
                    '--work', str(work_root / 'frametime')],
            'report': str(work_root / 'frametime'),
        },
        {
            'id': 'benchmark_retention',
            'label': '1,000-type Post-Collection Memory Retention Benchmark (E1)',
            'cmd': [py, '-B', str(TOOLS_DIR / 'retention.py'), 'E1',
                    '--unity', str(unity_exe), '--dist', str(profile_dist),
                    '--work', str(work_root / 'retention')],
            'report': str(work_root / 'retention'),
        },
        {
            'id': 'soak_memory_slope',
            'label': f'Steady-State Memory Slope Soak Audit ({soak_minutes} min)',
            'cmd': [py, '-B', str(TOOLS_DIR / 'soak_test.py'),
                    '--minutes', str(soak_minutes), '--work', str(work_root / 'soak')],
            'report': str(work_root / 'soak'),
        },
        {
            'id': 'diff_fuzzer',
            'label': f'Structured Differential Fuzzing across D+/E1/E2 ({fuzz_iterations} iters + JIT canary)',
            'cmd': [py, '-B', str(TOOLS_DIR / 'diff_fuzz_gate.py'),
                    '--iterations', str(fuzz_iterations), '--work', str(work_root / 'diff-fuzz')],
            'report': str(work_root / 'diff-fuzz/report.json'),
        },
        {
            'id': 'mutation_test',
            'label': 'Targeted Mutation Testing & Kill Score Audit',
            'cmd': [py, '-B', str(TOOLS_DIR / 'mutation_test.py'),
                    '--work', str(work_root / 'mutation')],
            'report': str(work_root / 'mutation'),
        },
    ]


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


def run_tier2(*, verbosity=2, run_unity_verify=True, unity_il2cpp: Path | None = None, unity_mono: Path | None = None):
    t1 = run_tier1(verbosity=verbosity)
    if not t1['ok']:
        return {'tier': 2, 'ok': False, 'failedAt': 'tier1', 'tier1': t1}

    print('\n' + '=' * 78)
    print('[TIER 2] Release Merge Gate (5-Platform Binary Compliance + Real Unity IL2CPP & Standalone Mono)')
    print('=' * 78, flush=True)
    t0 = time.monotonic()

    import funplus_upm
    pkg_dir = ROOT / 'dist' / funplus_upm.VERSION / 'com.funplus.xzlua'
    il2cpp_exe = find_unity_for_backend('il2cpp', unity_il2cpp)
    mono_exe = find_unity_for_backend('mono', unity_mono)
    il2cpp_work = allocate_fresh_workdir(f'verify-{funplus_upm.VERSION}-il2cpp')
    mono_work = allocate_fresh_workdir(f'verify-{funplus_upm.VERSION}-mono')

    plan = build_tier2_plan(
        pkg_dir=pkg_dir,
        il2cpp_unity=il2cpp_exe,
        mono_unity=mono_exe,
        il2cpp_work=il2cpp_work,
        mono_work=mono_work,
        run_unity_verify=run_unity_verify,
    )

    steps = []
    for item in plan:
        if item['requiresUnity'] == 'il2cpp' and (il2cpp_exe is None or not il2cpp_exe.is_file()):
            return {'tier': 2, 'ok': False, 'failedAt': 'unity_il2cpp_not_found', 'tier1': t1, 'steps': steps}
        if item['requiresUnity'] == 'mono' and (mono_exe is None or not mono_exe.is_file()):
            return {'tier': 2, 'ok': False, 'failedAt': 'unity_mono_not_found', 'tier1': t1, 'steps': steps}
        print(f"\n>>> [TIER 2] Running {item['id']}: {' '.join(item['cmd'])}", flush=True)
        proc = subprocess.run(item['cmd'], cwd=ROOT)
        steps.append({'step': item['id'], 'rc': proc.returncode, 'workDir': item['workDir']})
        if proc.returncode != 0:
            return {'tier': 2, 'ok': False, 'failedAt': item['id'], 'tier1': t1, 'steps': steps}
        proof_src = Path(item['proofOutput'])
        if not proof_src.is_file():
            return {'tier': 2, 'ok': False, 'failedAt': f"{item['id']}_missing_proof", 'tier1': t1, 'steps': steps}
        dst = Path(item['publishReport'])
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(proof_src, dst)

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


def run_tier3(
    *,
    verbosity=2,
    soak_minutes=15.0,
    fuzz_iterations=5000,
    unity_il2cpp: Path | None = None,
    unity_mono: Path | None = None,
    profile_dist: Path | None = None,
    skip_tier2_unity: bool = False,
):
    il2cpp_exe = find_unity_for_backend('il2cpp', unity_il2cpp)
    if il2cpp_exe is None or not il2cpp_exe.is_file():
        return {'tier': 3, 'ok': False, 'failedAt': 'unity_il2cpp_not_found'}

    t2 = run_tier2(
        verbosity=verbosity,
        run_unity_verify=not skip_tier2_unity,
        unity_il2cpp=il2cpp_exe,
        unity_mono=unity_mono,
    )
    if not t2['ok']:
        return {'tier': 3, 'ok': False, 'failedAt': 'tier2', 'tier2': t2}

    print('\n' + '=' * 78)
    print('[TIER 3] Heavy Endurance, 809-Parity, All 5 Benchmarks, Diff-Fuzz, Soak & Mutation Gate')
    print('=' * 78, flush=True)
    t0 = time.monotonic()

    work_root = allocate_fresh_workdir('tier3')
    work_root.mkdir(parents=True)
    resolved_dist = prepare_profile_dist(work_root, explicit_dist=profile_dist)

    plan = build_tier3_plan(
        unity_exe=il2cpp_exe,
        profile_dist=resolved_dist,
        work_root=work_root,
        soak_minutes=soak_minutes,
        fuzz_iterations=fuzz_iterations,
    )

    steps = []
    all_ok = True
    for item in plan:
        print(f"\n>>> [TIER 3] Running {item['id']}: {' '.join(item['cmd'])}", flush=True)
        proc = subprocess.run(item['cmd'], cwd=ROOT)
        steps.append({'step': item['id'], 'rc': proc.returncode, 'report': item['report']})
        if proc.returncode != 0:
            all_ok = False
            break

    return {
        'tier': 3,
        'ok': all_ok and len(steps) == len(plan),
        'tier2': t2,
        'profileDist': str(resolved_dist),
        'workRoot': str(work_root),
        'tier3Steps': steps,
        'elapsedSeconds': round(time.monotonic() - t0, 2),
    }


def build_manifest():
    """Generate the canonical 4-workflow manifest directly from the executable Tier-2/Tier-3 plans."""
    import funplus_upm
    suite, excluded = discover_tier1_suite()
    managed_suite, _ = discover_tier1_suite(managed_only=True)
    t2_plan = build_tier2_plan(
        pkg_dir=ROOT / 'dist' / funplus_upm.VERSION / 'com.funplus.xzlua',
        il2cpp_unity=Path('<UNITY_IL2CPP>'),
        mono_unity=Path('<UNITY_MONO>'),
        il2cpp_work=TEST_ROOT / 'verify-<ver>-il2cpp-<run_id>',
        mono_work=TEST_ROOT / 'verify-<ver>-mono-<run_id>',
        run_unity_verify=True,
    )
    t3_plan = build_tier3_plan(
        unity_exe=Path('<UNITY_IL2CPP>'),
        profile_dist=Path('<PROFILE_DIST>'),
        work_root=TEST_ROOT / 'tier3-<run_id>',
    )
    return {
        'workflow_1_lightweight_test_tier1': {
            'label': '轻量级测试 (Tier 1)',
            'command': 'python -B tools/run_tests.py --tier 1  (纯改 C# 可加 --managed-only)',
            'description': 'All offline unit suites + 5 Hell-Mode local execution gates + 6 lightweight industrial gates',
            'estimatedDuration': '~1 min local Windows (--managed-only ~30s; Linux CI sanitizers & QEMU ARM64 ~2-4m)',
            'approvalRequired': False,
            'testCount': suite.countTestCases(),
            'managedOnlyTestCount': managed_suite.countTestCases(),
            'includes': [
                'tools/test_*.py (offline unit, patchset, UPM, ABI, platform & all code-review regression tests)',
                'tools/csc_matrix.py (Unity Roslyn 24-case cross-assembly, macro matrix & Hotfix CLI /t:exe)',
                'tools/hotfix_cecil_gate.py (Mono.Cecil multi-asmdef Hotfix + generic [Hotfix] + standalone CLI)',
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
            'description': 'Auto-routed <10 min patch release with atomic staging, provenance checks & annotated Git tag v<X.Y.Z>',
            'estimatedDuration': 'Channel A (managed-only): 2-3 min | Channel B (native + parallel CI/Unity): 5-8 min',
            'approvalRequired': True,
            'approvalFlag': '--execute / --push',
            'tagsRelease': 'v<X.Y.Z> (annotated tag)',
        },
        'workflow_3_major_release_tier2': {
            'label': '大版本 (Major Release · Tier 2)',
            'command': 'python -B tools/run_tests.py --tier 2 --approve-tier2',
            'description': 'CUMULATIVE: Full Tier 1 + 5-platform Cloud CI binary compliance + clean-workspace real Unity 2022.3 IL2CPP & Standalone Mono verification + docs sync + annotated Git tag v<X.Y.Z>',
            'estimatedDuration': '~10-15 min',
            'approvalRequired': True,
            'approvalFlag': '--approve-tier2',
            'tagsRelease': 'v<X.Y.Z> (annotated tag)',
            'adds': [
                *excluded,
                *[f"{item['id']}: {item['label']}" for item in t2_plan],
            ],
            'commands': [{'id': item['id'], 'cmd': item['cmd']} for item in t2_plan],
        },
        'workflow_4_ultimate_test_tier3': {
            'label': '终极测试 (Ultimate · Tier 3)',
            'command': 'python -B tools/run_tests.py --tier 3 --approve-tier3',
            'description': 'CUMULATIVE: Full Tier 1 + Full Tier 2 + 809-case parity + all 5 benchmarks + soak + diff-fuzz + mutation',
            'estimatedDuration': '1-3 hours+',
            'approvalRequired': True,
            'approvalFlag': '--approve-tier3',
            'adds': [f"{item['id']}: {item['label']}" for item in t3_plan],
            'commands': [{'id': item['id'], 'cmd': item['cmd']} for item in t3_plan],
        },
    }


def print_manifest():
    print(json.dumps(build_manifest(), indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description='XZLua Cumulative 3-Tier Test Runner')
    parser.add_argument('--tier', type=int, choices=(1, 2, 3), default=1,
                        help='Test tier to execute (1=Fast Comprehensive, 2=Tier1+Unity/5-Plat, 3=Tier1+Tier2+Heavy)')
    parser.add_argument('--list', action='store_true', help='Print cumulative 4-workflow manifest and exit')
    parser.add_argument('--approve-tier2', action='store_true',
                        help='Explicit user approval required to run Tier 2 (Unity IL2CPP/Mono & 5-platform CI gates)')
    parser.add_argument('--approve-tier3', action='store_true',
                        help='Explicit user approval required to run Tier 3 (Soak, Deep Fuzz, Mutation, Benchmarks)')
    parser.add_argument('--skip-unity-verify', action='store_true',
                        help='Tier 2 only: assume Unity verification already ran and validate artifacts only')
    parser.add_argument('--managed-only', action='store_true',
                        help='Tier 1 only: skip pure C++ native gates when native/ sources are unchanged (~25-30s)')
    parser.add_argument('--unity', type=Path, default=None, help='Explicit Unity 2022.3 IL2CPP editor executable')
    parser.add_argument('--unity-mono', type=Path, default=None, help='Explicit Unity 2022.3 Mono editor executable')
    parser.add_argument('--profile-dist', type=Path, default=None, help='Pre-built profile-organized dist directory for Tier 3')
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
            'REFUSED: Tier 2 includes heavy real Unity IL2CPP & Standalone Mono builds and 5-platform Cloud CI binary gates.\n'
            'Re-run with --tier 2 --approve-tier2 ONLY after explicit user approval.',
            file=sys.stderr,
        )
        return 2

    if args.tier == 3 and not args.approve_tier3:
        print(
            'REFUSED: Tier 3 includes Tier 1 + Tier 2 + 15-min Soak, 809-case Parity, Deep Differential Fuzzing, '
            'Mutation Testing, and all 5 Benchmarks.\n'
            'Re-run with --tier 3 --approve-tier3 ONLY after explicit user approval.',
            file=sys.stderr,
        )
        return 2

    if args.tier == 1:
        rep = run_tier1(verbosity=verbosity, managed_only=args.managed_only)
    elif args.tier == 2:
        rep = run_tier2(
            verbosity=verbosity,
            run_unity_verify=not args.skip_unity_verify,
            unity_il2cpp=args.unity,
            unity_mono=args.unity_mono,
        )
    else:
        rep = run_tier3(
            verbosity=verbosity,
            soak_minutes=args.soak_minutes,
            fuzz_iterations=args.fuzz_iterations,
            unity_il2cpp=args.unity,
            unity_mono=args.unity_mono,
            profile_dist=args.profile_dist,
            skip_tier2_unity=args.skip_unity_verify,
        )

    out_dir = TEST_ROOT / 'tier-reports'
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f'tier{args.tier}-latest.json').write_text(json.dumps(rep, indent=2) + '\n', encoding='utf8')
    return 0 if rep['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

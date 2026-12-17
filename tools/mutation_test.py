"""Tier-3 Gate: Targeted Mutation Testing for Critical XZLua Guards & Invariants.

Verifies the real fault-detection power of our Tier-1 test suite by injecting atomic single-point
mutants into critical C++/C#/Python guards (on a strictly restored copy) and asserting that
our automated tests KILL each mutant. Always restores original files inside a try/finally guard.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from freeze import ROOT, check
from workdirs import TEST_ROOT

# Curated high-value critical invariants (never weakens frozen upstream dirs).
DEFAULT_MUTANTS = [
    {
        'id': 'M1_p2_2_nil_overload_cost',
        'file': 'runtime/Binding.cs',
        'find': 'if (Lua.lua_isnil(L, index)) return 0;',
        'replace': 'if (Lua.lua_isnil(L, index)) return 99;',
        'killer_cmd': [sys.executable, str(ROOT / 'tools/test_p0_gates.py'),
                       'P0EliminationGatesTest.test_live_three_engine_managed_native_torture'],
        'needs_rebuild_dist': True,
    },
    {
        'id': 'M2_p2_7_win64_siggen_demorgan',
        'file': 'runtime/Editor/SignatureGenerator.cs',
        'find': '!((UNITY_STANDALONE_WIN && UNITY_64) || UNITY_STANDALONE_OSX || UNITY_STANDALONE_LINUX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5)',
        'replace': '!UNITY_STANDALONE_WIN || !UNITY_64',
        'killer_cmd': [sys.executable, str(ROOT / 'tools/test_funplus_upm.py'),
                       'FunPlusUnifiedPackageTests.test_architectural_hardening_source_invariants'],
        'needs_rebuild_dist': False,
    },
    {
        'id': 'M3_p1_2_native_types_commit_order',
        'file': 'native/native_types.inl',
        'find': 'if (!reserveNativeTypeCommit(p)) {',
        'replace': 'if (false && !reserveNativeTypeCommit(p)) {',
        'killer_cmd': [sys.executable, str(ROOT / 'tools/native_fault_test.py')],
        'needs_rebuild_dist': False,
    },
    {
        'id': 'M4_p3_1_import_type_tag_check',
        'file': 'native/native_types.inl',
        'find': 'if (isXluaUd) std::memcpy(&slot, ud, sizeof(slot));',
        'replace': 'std::memcpy(&slot, ud, sizeof(slot));',
        'killer_cmd': [sys.executable, str(ROOT / 'tools/native_fault_test.py')],
        'needs_rebuild_dist': False,
    },
    {
        'id': 'M5_binary_gate_16kb_align',
        'file': 'tools/binary_gates.py',
        'find': 'check(p_align >= 0x4000 and (p_align & (p_align - 1)) == 0,',
        'replace': 'check(p_align >= 0x1000 and (p_align & (p_align - 1)) == 0,',
        'killer_cmd': [sys.executable, str(ROOT / 'tools/test_funplus_upm.py'),
                       'FunPlusUnifiedPackageTests.test_binary_gates_fail_closed_synthetic'],
        'needs_rebuild_dist': False,
    },
]


def run_mutation_test(*, dry_run=False, work=None):
    work_dir = Path(work) if work else (TEST_ROOT / 'mutation-test')
    work_dir.mkdir(parents=True, exist_ok=True)

    results = []
    killed = 0
    survived = 0

    for m in DEFAULT_MUTANTS:
        path = ROOT / m['file']
        original = path.read_text(encoding='utf8')
        check(m['find'] in original, f"Mutant anchor missing in {m['file']}: {m['find']}")
        if dry_run:
            results.append({'id': m['id'], 'file': m['file'], 'status': 'ready'})
            continue
        if m.get('needs_rebuild_dist'):
            results.append({'id': m['id'], 'file': m['file'], 'status': 'skipped_needs_dist_rebuild'})
            continue

        mutated = original.replace(m['find'], m['replace'], 1)
        try:
            path.write_text(mutated, encoding='utf8', newline='\n')
            proc = subprocess.run(
                m['killer_cmd'], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            was_killed = proc.returncode != 0
        finally:
            path.write_text(original, encoding='utf8', newline='\n')

        if was_killed:
            killed += 1
        else:
            survived += 1
        results.append({
            'id': m['id'],
            'file': m['file'],
            'status': 'killed' if was_killed else 'SURVIVED',
            'rc': proc.returncode,
        })

    evaluated = killed + survived
    score = (100.0 * killed / evaluated) if evaluated > 0 else 100.0
    report = {
        'ok': (survived == 0),
        'dryRun': dry_run,
        'killed': killed,
        'survived': survived,
        'evaluated': evaluated,
        'killScorePct': round(score, 1),
        'mutants': results,
    }
    (work_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
    if not dry_run:
        check(survived == 0, f'Mutation testing found {survived} surviving mutant(s):\n{json.dumps(results, indent=2)}')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--work', type=Path, default=None)
    args = parser.parse_args()
    rep = run_mutation_test(dry_run=args.dry_run, work=args.work)
    print(json.dumps(rep, indent=2))


if __name__ == '__main__':
    main()

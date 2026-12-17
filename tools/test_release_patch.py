"""Unit tests for the codified 4-workflow system & <10 min Patch Release orchestrator."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

from freeze import ROOT
import funplus_upm
import release_patch
import run_tests


class CodifiedFourWorkflowsTest(unittest.TestCase):
    def test_detect_channel_auto_routes_managed_vs_native(self):
        latest = release_patch.find_latest_published_version()
        self.assertEqual(latest, funplus_upm.VERSION)

        # Matching fingerprint against current 5-platform published package -> Channel A (managed-only)
        ch_a = release_patch.detect_channel(prev_version=latest)
        self.assertEqual(ch_a['channel'], 'A')
        self.assertEqual(ch_a['mode'], 'managed-only')
        self.assertFalse(ch_a['nativeChanged'])

        # Changed native fingerprint -> Channel B (native-parallel)
        ch_b = release_patch.detect_channel(prev_version=latest, current_fp='0' * 64)
        self.assertEqual(ch_b['channel'], 'B')
        self.assertEqual(ch_b['mode'], 'native-parallel')
        self.assertTrue(ch_b['nativeChanged'])

    def test_patch_release_dry_run_and_tag_format(self):
        plan = release_patch.run_patch_release('0.2.99', execute=False)
        self.assertTrue(plan['dryRun'])
        self.assertFalse(plan['willPushAndTag'])
        self.assertEqual(plan['tag'], 'v0.2.99')
        self.assertIn(plan['route']['channel'], ('A', 'B'))
        self.assertEqual(len(plan['steps']), 5)

        with self.assertRaises(ValueError):
            release_patch.parse_semver('v0.2.99')
        with self.assertRaises(ValueError):
            release_patch.parse_semver('0.2')

    def test_run_tests_managed_only_excludes_pure_cpp_gates_only(self):
        full_suite, _ = run_tests.discover_tier1_suite(managed_only=False)
        mgd_suite, excluded = run_tests.discover_tier1_suite(managed_only=True)
        self.assertEqual(
            full_suite.countTestCases() - mgd_suite.countTestCases(),
            len(run_tests.NATIVE_CPP_ONLY_TEST_METHODS),
        )
        # Managed-only MUST still retain Roslyn 24-case, Cecil Hotfix, .NET 6 torture & Concurrency!
        kept_ids = {t.id() for t in run_tests._iter_tests(mgd_suite)}
        for must_keep in (
            'test_roslyn_cross_assembly_macro_matrix',
            'test_hotfix_cecil_multi_asmdef_injection',
            'test_live_three_engine_managed_native_torture',
            'test_systematic_concurrency_interleaving_torture',
        ):
            self.assertTrue(any(tid.endswith('.' + must_keep) for tid in kept_ids), f'Missing {must_keep}')

    def test_four_workflows_manifest_and_docs_codified(self):
        docs = (ROOT / 'docs/workflows.md').read_text('utf8')
        for name in ('轻量级测试', '小版本', '大版本', '终极测试', 'vX.Y.Z'):
            self.assertIn(name, docs)
        proc = subprocess.run(
            [sys.executable, '-B', str(ROOT / 'tools/run_tests.py'), '--list'],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
        )
        manifest = json.loads(proc.stdout)
        for key in (
            'workflow_1_lightweight_test_tier1',
            'workflow_2_patch_release',
            'workflow_3_major_release_tier2',
            'workflow_4_ultimate_test_tier3',
        ):
            self.assertIn(key, manifest)


if __name__ == '__main__':
    unittest.main()

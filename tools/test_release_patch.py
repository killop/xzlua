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
from workdirs import scratch


def _make_synthetic_dist(dist_root: Path, ver: str, fp: str, *, complete_5_plat: bool):
    ver_dir = dist_root / ver
    pkg = ver_dir / funplus_upm.NAME
    aot = pkg / 'Plugins~/aot'
    rels = (
        release_patch.FIVE_PLATFORM_MARKER_FILES
        if complete_5_plat
        else ('x86_64/xlua.dll', 'Android/libs/arm64-v8a/libxlua.so', 'Android/libs/x86_64/libxlua.so')
    )
    for rel in rels:
        p = aot / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'stub')
    (ver_dir / 'validation.json').write_text(
        json.dumps({'version': ver, 'native': {'inputs': fp}}, indent=2) + '\n',
        encoding='utf8',
    )


class CodifiedFourWorkflowsTest(unittest.TestCase):
    def test_detect_channel_auto_routes_managed_vs_native(self):
        # Isolated fixtures so partial Channel B candidates in repo dist/ never break unit tests (#03).
        fp_a = 'a' * 64
        fp_b = 'b' * 64
        with scratch() as tmp:
            dist_root = Path(tmp) / 'dist'
            _make_synthetic_dist(dist_root, '0.2.20', fp_a, complete_5_plat=True)
            # Add a newer partial Win64+Android Channel B candidate (missing Linux/macOS/iOS).
            _make_synthetic_dist(dist_root, '0.2.21', fp_a, complete_5_plat=False)

            # Complete-only discovery MUST pick 0.2.20 and ignore partial 0.2.21!
            self.assertEqual(release_patch.find_latest_published_version(dist_root, require_all_platforms=True), '0.2.20')
            self.assertEqual(release_patch.find_latest_published_version(dist_root, require_all_platforms=False), '0.2.21')

            # Complete 5-plat package + matching fp -> Channel A
            ch_a = release_patch.detect_channel(prev_version='0.2.20', dist_root=dist_root, current_fp=fp_a)
            self.assertEqual(ch_a['channel'], 'A')
            self.assertEqual(ch_a['mode'], 'managed-only')
            self.assertFalse(ch_a['nativeChanged'])

            # Partial package even with matching fp -> Channel B
            ch_partial = release_patch.detect_channel(prev_version='0.2.21', dist_root=dist_root, current_fp=fp_a)
            self.assertEqual(ch_partial['channel'], 'B')
            self.assertEqual(ch_partial['mode'], 'native-parallel')

            # Complete package + changed fp -> Channel B
            ch_b = release_patch.detect_channel(prev_version='0.2.20', dist_root=dist_root, current_fp=fp_b)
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

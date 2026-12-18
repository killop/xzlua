"""Tier-1 Hell-Mode & Industrial Real-Execution Gates:
1. Unity Roslyn csc.dll 24-case cross-assembly & macro matrix (+ IL2CPP symbol audit)
2. Real Mono.Cecil multi-asmdef Hotfix.HotfixInject execution, P1-4 generic downgrade & P2-4 exit-code verification
3. Live .NET 6 managed LuaEnv <-> Win64 3-engine (D+/E1/E2) + HOTFIX_ENABLE 8-thread + M10 0.2.19 review torture
4. MSVC AddressSanitizer 12-suite native fault injection, 2-DLL EH, 4-thread, Suite 12 (0.2.19 review) & 18k chaos fuzz
5. Android NDK Clang -Wall -Wextra -Werror strict UB audit across ARM64, x86_64 & PS5-static
6. Path-sensitive Clang Static Analyzer & bugprone audit via clang-tidy
7. Property-based NativeObjectStore shadow model + automatic delta-debugging shrinker across D+/E1/E2
8. Systematic concurrency interleaving torture (Dispose/Tick/DetachEvents/DoString races + InvokeSessionEnd lock-leak)
9. Linux CI Clang ASan+UBSan / TSan / QEMU ARM64 / llvm-cov workflow & runner gate
"""
import os
from pathlib import Path
import unittest

import clang_tidy_gate
import clang_ub_audit
import compat51_gate
import concurrency_interleave_gate
import csc_matrix
from freeze import ROOT
import hotfix_cecil_gate
import linux_sanitizer_gate
import managed_differential_gate
import managed_runtime_torture
import native
import native_fault_test
import property_model_gate


class P0EliminationGatesTest(unittest.TestCase):
    def test_roslyn_cross_assembly_macro_matrix(self):
        ed = csc_matrix.find_unity_editor_data()
        if ed is None:
            self.skipTest('Unity 2022.3 Editor Roslyn csc.dll not installed on this host')
        report = csc_matrix.run_matrix()
        self.assertFalse(report.get('skipped'))
        self.assertEqual(report['failed'], 0)
        self.assertGreaterEqual(report['passed'], 25)
        self.assertTrue(report['cases']['player_win64_il2cpp_boxed_vectors']['ok'])
        self.assertTrue(report['cases']['player_win64_il2cpp_inline_vectors']['ok'])
        self.assertTrue(report['cases']['editor_mono_gcm']['ok'])
        self.assertTrue(report['cases']['editor_mono_dynamic_native']['ok'])
        self.assertTrue(report['cases']['player_win64_il2cpp_single_env_gcm']['ok'])
        self.assertTrue(report['cases']['player_win32_il2cpp']['ok'])
        self.assertTrue(report['cases']['player_android_il2cpp']['ok'])
        self.assertTrue(report['cases']['guard_use_uni_lua']['ok'])
        self.assertTrue(report['cases']['guard_runtime_xlua_general']['ok'])
        self.assertTrue(report['cases']['hotfix_cli_xlua_general']['ok'])

    def test_hotfix_cecil_multi_asmdef_injection(self):
        ed = csc_matrix.find_unity_editor_data()
        if ed is None or not (ed / 'NetCoreRuntime/dotnet.exe').is_file():
            self.skipTest('Unity 2022.3 NetCoreRuntime / Mono.Cecil not installed on this host')
        report = hotfix_cecil_gate.run_hotfix_gate()
        self.assertFalse(report.get('skipped'))
        self.assertTrue(report['ok'])
        self.assertIn('HOTFIX CECIL GATE PASSED 100%!', report['output'])

    def test_live_three_engine_managed_native_torture(self):
        if os.name != 'nt':
            self.skipTest('Live Win64 xlua.dll managed-native torture runs on Windows hosts')
        ed = csc_matrix.find_unity_editor_data()
        if ed is None or not (ed / 'NetCoreRuntime/dotnet.exe').is_file():
            self.skipTest('Unity 2022.3 NetCoreRuntime not installed on this host')
        report = managed_runtime_torture.run_managed_torture()
        self.assertFalse(report.get('skipped'))
        self.assertTrue(report['ok'])
        s = report['summaries']
        self.assertEqual(s['bridge']['m5_mode'], 'boxed_xlua')
        self.assertEqual(s['bridge']['m10_review_0219'], '143,110,20,1122,34,7')
        self.assertEqual(s['bridge']['m11_review_25'], 'ov25_ok,priv_idx_ok,shr_ok')
        self.assertEqual(s['bridge']['m8_event_dispose'], '15,detached,paramless_consistent,reentrant_ok')
        self.assertEqual(s['bridge'], s['aot'])
        self.assertEqual(s['aot'], s['jit'])
        self.assertEqual(s['aot_hotfix_8threads'], s['bridge'])
        self.assertEqual(s['aot_inline_optin']['m5_mode'], 'inline')
        self.assertEqual(s['aot_inline_optin']['m10_review_0219'], '143,110,20,1122,34,7')
        self.assertEqual(s['aot_inline_optin']['m11_review_25'], 'ov25_ok,priv_idx_ok,shr_ok')

    def test_native_asan_hell_fault_injection_and_fuzz(self):
        if os.name != 'nt':
            self.skipTest('MSVC ASan Win64 native fault harness runs on Windows hosts')
        try:
            native.setup_compiler()
        except Exception as exc:
            self.skipTest(f'MSVC compiler not available: {exc}')
        report = native_fault_test.run_fault_tests(asan=True)
        self.assertTrue(report['asan'])
        for eng in ('bridge', 'aot', 'jit'):
            self.assertTrue(report['engines'][eng]['ok'], f'{eng} ASan fault harness failed')
            self.assertIn('Suite 12', report['engines'][eng]['output'])
            self.assertIn('Suite 15', report['engines'][eng]['output'])
            self.assertIn('ALL 16 HELL-MODE ASAN SUITES PASSED', report['engines'][eng]['output'])

    def test_ndk_clang_strict_ub_audit(self):
        try:
            native.find_ndk()
        except Exception as exc:
            self.skipTest(f'Android NDK Clang not available: {exc}')
        report = clang_ub_audit.run_audit()
        self.assertTrue(report['ok'])
        self.assertEqual(report['warningsTotal'], 0)
        self.assertGreaterEqual(report['configs'], 7)

    def test_clang_tidy_path_sensitive_static_analysis(self):
        if clang_tidy_gate.find_clang_tidy() is None:
            self.skipTest('clang-tidy not available on this host')
        report = clang_tidy_gate.run_clang_tidy()
        self.assertFalse(report.get('skipped'))
        self.assertTrue(report['ok'])
        self.assertEqual(report['findings'], 0)
        self.assertGreaterEqual(report['configs'], 3)

    def test_property_based_object_store_model_and_shrinker(self):
        if os.name == 'nt':
            try:
                native.setup_compiler()
            except Exception as exc:
                self.skipTest(f'MSVC compiler not available: {exc}')
        report = property_model_gate.run_property_model_gate()
        self.assertTrue(report['ok'])
        self.assertTrue(report['shrinkerSelfTest'])
        self.assertGreaterEqual(report['totalOpsAllEngines'], 13500)
        for eng in ('bridge', 'aot', 'jit'):
            self.assertTrue(report['engines'][eng]['ok'])

    def test_systematic_concurrency_interleaving_torture(self):
        if os.name != 'nt':
            self.skipTest('Managed concurrency interleaving gate runs against Win64 xlua.dll on Windows')
        ed = csc_matrix.find_unity_editor_data()
        if ed is None or not (ed / 'NetCoreRuntime/dotnet.exe').is_file():
            self.skipTest('Unity 2022.3 NetCoreRuntime not installed on this host')
        report = concurrency_interleave_gate.run_concurrency_gate()
        self.assertFalse(report.get('skipped'))
        self.assertTrue(report['ok'])
        self.assertIn('CONCURRENCY INTERLEAVING GATE PASSED 100%', report['output'])

    def test_managed_differential_and_property_oracle_gate(self):
        report = managed_differential_gate.run_managed_differential_gate()
        self.assertTrue(report['lintOk'])
        if report.get('skipped'):
            self.skipTest('Live Win64 .NET 6 managed differential oracle skipped on this host')
        self.assertTrue(report['ok'])
        self.assertGreaterEqual(report['runs'], 9)

    def test_compat51_optional_vm_build_and_runtime(self):
        if os.name != 'nt':
            self.skipTest('Win64 -DXZLUA_COMPAT_5_1 native build+runtime test runs on Windows hosts')
        try:
            native.setup_compiler()
        except Exception as exc:
            self.skipTest(f'MSVC compiler not available: {exc}')
        report = compat51_gate.run_compat51_gate()
        self.assertFalse(report.get('skipped'))
        self.assertTrue(report['ok'])
        self.assertTrue(report['engines']['bridge_compat51']['ok'])
        self.assertTrue(report['engines']['aot_compat51']['ok'])
        self.assertTrue(report['engines']['bridge_default_strict53']['ok'])
        self.assertTrue(report['engines']['aot_default_strict53']['ok'])

    def test_linux_sanitizers_and_qemu_arm64_gate(self):
        wf = ROOT / '.github/workflows/tier1-sanitizers.yml'
        self.assertTrue(wf.is_file(), 'Missing Tier-1 Linux sanitizer workflow')
        text = wf.read_text(encoding='utf8')
        for mode in ('asan-ubsan', 'tsan', 'coverage', 'qemu-arm64'):
            self.assertIn(f'--mode {mode}', text)
        if os.name == 'nt':
            rep = linux_sanitizer_gate.run_linux_mode('asan-ubsan')
            self.assertTrue(rep.get('skipped'))
        else:
            rep = linux_sanitizer_gate.run_linux_mode('asan-ubsan')
            self.assertTrue(rep['ok'])


if __name__ == '__main__':
    unittest.main()

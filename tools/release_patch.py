"""XZLua 小版本 (<10 min) 自动分流并行发版编排器 (Patch Release Orchestrator).

归属四套固化流程之第 2 套「小版本」:
  1. 轻量级测试: python -B tools/run_tests.py --tier 1 [--managed-only]   (~30s-1m)
  2. 小版本:     python -B tools/release_patch.py --version X.Y.Z ...     (2-8m, 严格 <10m)
  3. 大版本:     python -B tools/run_tests.py --tier 2 --approve-tier2    (~10-15m)
  4. 终极测试:   python -B tools/run_tests.py --tier 3 --approve-tier3    (1-3h+)

自动分流策略 (按 sources.fingerprint() 与上一版 validation.json 比对):
  - 通道 A (managed-only, ~2-3 min): native/ C/C++ 一字节未改 -> 直接复用上版已过门禁的
    5 端 17 份二进制 -> 跑 Tier-1 --managed-only (~30s) -> 跑增量 Unity E1 实机冒烟
    (--reuse-work --fast-e1-only, ~45-75s) -> 5 端 17 项二进制门禁 -> 终版提交 + 打 Tag vX.Y.Z
  - 通道 B (native-parallel, ~5-8 min): 改动了 native/ -> 本机编 Win64+Android (~35s) ->
    跑完整 Tier 1 (65s) -> 推送触发云端 5 端编译 + Linux Sanitizers/QEMU, 与此同时本机
    并行执行 Unity 增量 IL2CPP 验收 (~2m) -> 合入 ci/prebuilt-X.Y.Z -> 仅补跑 3 项 Tier-2
    门禁 (<1s) -> 终版提交 + 自动打 annotated Tag vX.Y.Z + 推送 main 与 Tag。

默认运行在安全 --dry-run 模式 (仅打印计划，不改写任何文件)；需显式传入 --execute 执行构建测试，
传入 --push 才会执行 git commit / tag / push。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import arm64_verify
import build_linux
import csc_matrix
from freeze import check, sha
import funplus_upm
import native
import package
import patchset
import sources
import upm
import upstream
from workdirs import TEST_ROOT, scratch

SEMVER_RE = re.compile(r'^\d+\.\d+\.\d+$')


def parse_semver(ver: str):
    check(bool(SEMVER_RE.match(ver)), f'Invalid semver version (expected X.Y.Z): {ver!r}')
    return tuple(int(p) for p in ver.split('.'))


def find_latest_published_version(dist_root: Path = ROOT / 'dist'):
    """Find the highest X.Y.Z release directory containing validation.json + com.funplus.xzlua."""
    found = []
    if dist_root.is_dir():
        for child in dist_root.iterdir():
            if not child.is_dir() or not SEMVER_RE.match(child.name):
                continue
            val = child / 'validation.json'
            pkg = child / funplus_upm.NAME
            if val.is_file() and pkg.is_dir():
                found.append((parse_semver(child.name), child.name))
    if not found:
        return None
    found.sort()
    return found[-1][1]


def detect_channel(prev_version: str | None = None, *, dist_root: Path = ROOT / 'dist', current_fp: str | None = None):
    """Auto-route between Channel A (managed-only) and Channel B (native-parallel).

    Returns dict with keys: channel ('A' | 'B'), mode, prevVersion, currentFingerprint,
    prevFingerprint, nativeChanged, reason, estimatedMinutes.
    """
    fp = current_fp or sources.fingerprint()
    prev = prev_version or find_latest_published_version(dist_root)
    if not prev:
        return {
            'channel': 'B',
            'mode': 'native-parallel',
            'prevVersion': None,
            'currentFingerprint': fp,
            'prevFingerprint': None,
            'nativeChanged': True,
            'reason': 'No previous published dist/<ver>/validation.json found; full native build required.',
            'estimatedMinutes': '5-8 min',
        }
    val_path = dist_root / prev / 'validation.json'
    val = json.loads(val_path.read_text('utf8'))
    prev_fp = val.get('native', {}).get('inputs')
    prev_pkg = dist_root / prev / funplus_upm.NAME
    has_all_5 = all((prev_pkg / 'Plugins~/aot' / rel).exists() for rel in (
        'x86_64/xlua.dll',
        'Android/libs/arm64-v8a/libxlua.so',
        'Android/libs/x86_64/libxlua.so',
        'Linux/x86_64/libxlua.so',
        'macOS/xlua.bundle/Contents/MacOS/xlua',
        'iOS/libxlua.a',
    ))
    if prev_fp == fp and has_all_5:
        return {
            'channel': 'A',
            'mode': 'managed-only',
            'prevVersion': prev,
            'currentFingerprint': fp,
            'prevFingerprint': prev_fp,
            'nativeChanged': False,
            'reason': f'native/ fingerprint matches {prev} and all 5-platform prebuilt plugins are present.',
            'estimatedMinutes': '2-3 min',
        }
    reason = (
        f'native/ fingerprint changed ({(prev_fp or "none")[:12]} -> {fp[:12]})'
        if prev_fp != fp
        else f'previous release {prev} is missing one or more 5-platform prebuilt plugins'
    )
    return {
        'channel': 'B',
        'mode': 'native-parallel',
        'prevVersion': prev,
        'currentFingerprint': fp,
        'prevFingerprint': prev_fp,
        'nativeChanged': True,
        'reason': reason,
        'estimatedMinutes': '5-8 min',
    }


def find_il2cpp_unity():
    ed = csc_matrix.find_unity_editor_data()
    candidates = [
        Path(r'D:\Unity\3.0.1.ac955b9a69e3\Unity.exe'),
        *((ed.parent / 'Unity.exe',) if ed is not None else ()),
    ]
    for p in candidates:
        if p.is_file() and (p.parent / 'Data/PlaybackEngines/WindowsStandaloneSupport/Variations/win64_player_nondevelopment_il2cpp').is_dir():
            return p
    return None


def bump_version_files(old_ver: str, new_ver: str):
    """Update version constants and .gitignore whitelist for the new patch version."""
    replacements = [
        (ROOT / 'tools/funplus_upm.py', f"VERSION = '{old_ver}'", f"VERSION = '{new_ver}'"),
        (ROOT / 'tools/upm.py', f"VERSION = '{old_ver}'", f"VERSION = '{new_ver}'"),
        (ROOT / 'tools/native.py', f"or '{old_ver}'", f"or '{new_ver}'"),
        (ROOT / '.github/workflows/build-plugins.yml', f"XZLUA_VERSION: '{old_ver}'", f"XZLUA_VERSION: '{new_ver}'"),
        (ROOT / 'tools/verify_funplus_upm.py', f'({old_ver})', f'({new_ver})'),
        (ROOT / 'tools/verify_funplus_upm.py', f'ALL {old_ver} ARCHITECTURAL', f'ALL {new_ver} ARCHITECTURAL'),
        (ROOT / 'tools/test_funplus_upm.py', f'dist/{old_ver}/com.funplus.xzlua', f'dist/{new_ver}/com.funplus.xzlua'),
    ]
    for path, src, dst in replacements:
        text = path.read_text('utf8')
        if src in text:
            path.write_text(text.replace(src, dst), encoding='utf8', newline='\n')

    gi = ROOT / '.gitignore'
    gi_txt = gi.read_text('utf8')
    marker = f'!/dist/{new_ver}/'
    if marker not in gi_txt:
        block = (
            f'!/dist/{new_ver}/\n'
            f'/dist/{new_ver}/*\n'
            f'!/dist/{new_ver}/com.funplus.xzlua/\n'
            f'!/dist/{new_ver}/validation.json\n'
        )
        check('/test/\n' in gi_txt, 'Expected /test/ anchor in .gitignore')
        gi.write_text(gi_txt.replace('/test/\n', block + '/test/\n', 1), encoding='utf8', newline='\n')


def _set_executable_git_modes(pkg_dir: Path):
    for p in sorted(pkg_dir.rglob('*')):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT).as_posix()
        if p.suffix == '.so' or rel.endswith('/Contents/MacOS/xlua'):
            subprocess.run(['git', '-C', str(ROOT), 'update-index', '--chmod=+x', rel], check=True)


def create_version_tag(version: str, *, push: bool = False, commit_ref: str = 'HEAD'):
    """Create annotated version tag vX.Y.Z on commit_ref (and optionally push to origin)."""
    parse_semver(version)
    tag = f'v{version}'
    existing = subprocess.run(
        ['git', '-C', str(ROOT), 'rev-parse', '-q', '--verify', f'refs/tags/{tag}'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    check(existing.returncode != 0, f'Tag {tag} already exists locally; refusing to overwrite release tag.')
    subprocess.run(
        ['git', '-C', str(ROOT), 'tag', '-a', tag, commit_ref, '-m', f'XZLua {version}'],
        check=True,
    )
    print(f'[TAG] Created annotated tag {tag} -> {commit_ref}', flush=True)
    if push:
        subprocess.run(['git', '-C', str(ROOT), 'push', 'origin', f'refs/tags/{tag}'], check=True)
        print(f'[TAG] Pushed refs/tags/{tag} to origin', flush=True)
    return tag


def verify_clean_git_archive(version: str):
    val = json.loads((ROOT / f'dist/{version}/validation.json').read_text('utf8'))
    with tempfile.TemporaryDirectory(dir=TEST_ROOT) as tmp:
        tar_path = Path(tmp) / 'head.tar'
        subprocess.run(
            ['git', '-C', str(ROOT), 'archive', '--format=tar', '-o', str(tar_path),
             'HEAD', f'dist/{version}/com.funplus.xzlua'],
            check=True,
        )
        out = Path(tmp) / 'extracted'
        with tarfile.open(tar_path, 'r') as tf:
            tf.extractall(out)
        pkg = out / f'dist/{version}/com.funplus.xzlua'
        got = upm.digest(upm.manifest(pkg))
        check(got == val['content'], f'git archive content mismatch: {got} != {val["content"]}')
        funplus_upm.verify(pkg)
    return val['content'], val['sha256']


def _stage_previous_plugins_into_build_dir(prev_ver: str, build_dir: Path):
    """Reuse verified 5-platform plugins from dist/<prev_ver>/com.funplus.xzlua/Plugins~/."""
    prev_plugins = ROOT / 'dist' / prev_ver / funplus_upm.NAME / 'Plugins~'
    prev_val = json.loads((ROOT / 'dist' / prev_ver / 'validation.json').read_text('utf8'))
    fp = sources.fingerprint()
    check(prev_val['native']['inputs'] == fp, 'Cannot reuse plugins when native fingerprint changed!')

    if build_dir.exists():
        shutil.rmtree(build_dir)
    for target, rel, key in (
        ('win64', 'x86_64/xlua.dll', 'dlls'),
        ('android-arm64', 'Android/libs/arm64-v8a/libxlua.so', 'sos'),
        ('android-x86_64', 'Android/libs/x86_64/libxlua.so', 'sos'),
    ):
        t_dir = build_dir / target
        hashes = {}
        for _, tag in funplus_upm.ENGINES:
            dst = t_dir / tag / Path(rel).name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(prev_plugins / tag / rel, dst)
            hashes[tag] = sha(dst.read_bytes())
        sources.save(t_dir / 'build.json', {'inputs': fp, key: hashes})
    return prev_plugins


def _overlay_non_win_android_from_prev(prev_plugins: Path, pkg_dir: Path):
    """Overlay Linux, macOS Universal2, and iOS ARM64 binaries from previous verified release."""
    overlays = [
        ('D+', 'ios-arm64', 'bridge/iOS/libxlua.a'),
        ('E1', 'ios-arm64', 'aot/iOS/libxlua.a'),
        ('D+', 'macos-universal', 'bridge/macOS/xlua.bundle'),
        ('E1', 'macos-universal', 'aot/macOS/xlua.bundle'),
        ('E2', 'macos-universal', 'jit/macOS/xlua.bundle'),
        ('D+', 'linux-x86_64', 'bridge/Linux/x86_64/libxlua.so'),
        ('E1', 'linux-x86_64', 'aot/Linux/x86_64/libxlua.so'),
        ('E2', 'linux-x86_64', 'jit/Linux/x86_64/libxlua.so'),
    ]
    for eng, target, rel in overlays:
        funplus_upm.overlay(pkg_dir, eng, target, prev_plugins / rel)
    funplus_upm.refresh_validation(pkg_dir)
    funplus_upm.verify(pkg_dir)


def _compile_win64_and_android_parallel(build_dir: Path):
    """Compile Win64 (3) + Android ARM64/x86_64 (6) concurrently for Channel B."""
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True)
    fp = sources.fingerprint()

    def build_win64():
        return package.plugins(build_dir / 'win64')

    def build_android(target):
        t_dir = build_dir / target
        t_dir.mkdir(parents=True)
        so_hashes = {}
        for _, tag in funplus_upm.ENGINES:
            so = native.compile_vm(t_dir / tag, jit=(tag == 'jit'), standard=(tag == 'bridge'), target=target)
            so_hashes[tag] = sha(so.read_bytes())
        sources.save(t_dir / 'build.json', {'inputs': fp, 'sos': so_hashes})
        return target, so_hashes

    with ThreadPoolExecutor(max_workers=3) as pool:
        f_win = pool.submit(build_win64)
        f_arm = pool.submit(build_android, 'android-arm64')
        f_x64 = pool.submit(build_android, 'android-x86_64')
        win_stamp = f_win.result()
        f_arm.result()
        f_x64.result()

    _, llvm_bin = native.find_ndk()
    llvm_nm = llvm_bin / 'llvm-nm.exe'
    readelf = str(llvm_bin / 'llvm-readelf.exe')
    required_all = sorted(set(build_linux.REQUIRED_EXPORTS) | set(arm64_verify.REQUIRED_EXPORTS))
    for target in ('android-arm64', 'android-x86_64'):
        arch = 'arm64' if target == 'android-arm64' else 'x86_64'
        for _, tag in funplus_upm.ENGINES:
            so = build_dir / target / tag / 'libxlua.so'
            arm64_verify.verify_elf(so, llvm_bin, arch=arch)
            raw = subprocess.check_output([str(llvm_nm), '-D', '--defined-only', str(so)], text=True)
            exported = {ln.split()[-1].split('@', 1)[0] for ln in raw.splitlines() if len(ln.split()) >= 3}
            missing = [s for s in required_all if s not in exported]
            check(not missing, f'missing {target} {tag} exports: {missing}')
            sec_out = subprocess.check_output([readelf, '-SW', str(build_dir / target / tag / 'host.o')], text=True)
            except_secs = re.findall(r'\.gcc_except_table\.[^\s]+', sec_out)
            bad = [s for s in except_secs if 'runLocalFallbackIl2Cpp' not in s and 'formatFailure' not in s]
            check(not bad, f'Unexpected stray .gcc_except_table in {target}/{tag}/host.o: {bad}')
    arm64_verify.verify_ps5_preprocessor_and_static_link(build_dir, llvm_bin)
    return win_stamp


def _git_token():
    proc = subprocess.run(
        ['git', 'credential', 'fill'],
        input='protocol=https\nhost=github.com\n\n',
        text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    for line in proc.stdout.splitlines():
        if line.startswith('password='):
            return line.split('=', 1)[1].strip()
    return None


def _wait_github_ci(head_sha: str, *, timeout_sec: int = 480):
    """Wait for both build-plugins.yml and tier1-sanitizers.yml on head_sha to complete."""
    token = _git_token()
    headers = {
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'xzlua-release-patch',
        **({'Authorization': f'Bearer {token}'} if token else {}),
    }
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        req = urllib.request.Request(
            'https://api.github.com/repos/killop/xzlua/actions/runs?per_page=10',
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            runs = json.loads(resp.read().decode('utf8')).get('workflow_runs', [])
        matching = [r for r in runs if r.get('head_sha') == head_sha]
        if len(matching) >= 2 and all(r.get('status') == 'completed' for r in matching):
            failed = [r for r in matching if r.get('conclusion') != 'success']
            check(not failed, 'GitHub Actions failed: ' + ', '.join(f"{r['name']}={r['conclusion']}" for r in failed))
            return [{'id': r['id'], 'name': r['name'], 'conclusion': r['conclusion']} for r in matching]
        time.sleep(15)
    raise TimeoutError(f'Timed out after {timeout_sec}s waiting for GitHub Actions on {head_sha[:7]}')


def run_patch_release(
    version: str,
    *,
    execute: bool = False,
    push: bool = False,
    force_channel: str | None = None,
    skip_unity: bool = False,
):
    parse_semver(version)
    info = detect_channel()
    if force_channel in ('A', 'B'):
        info['channel'] = force_channel
        info['mode'] = 'managed-only' if force_channel == 'A' else 'native-parallel'

    unity = find_il2cpp_unity()
    plan = {
        'workflow': '小版本 (Patch Release, <10 min)',
        'targetVersion': version,
        'tag': f'v{version}',
        'route': info,
        'unityIl2Cpp': str(unity) if unity else None,
        'dryRun': not execute,
        'willPushAndTag': bool(execute and push),
        'steps': (
            [
                '1. Bump version constants & .gitignore (0.1s)',
                f'2. Reuse verified 5-platform plugins from {info["prevVersion"]} -> assemble dist/{version} + 17 binary gates (~10s)',
                '3. Run Tier-1 --managed-only (offline + Roslyn + Cecil Hotfix + .NET 6 + Concurrency, ~30s)',
                '4. Run incremental Unity IL2CPP smoke (--reuse-work --fast-e1-only, ~45-75s)',
                f'5. Verify clean git archive, commit, create annotated tag v{version} & push (~15s)',
            ] if info['channel'] == 'A' else [
                '1. Bump version constants & .gitignore + parallel Win64/Android compile + ELF/EH/PS5 audit (~30s)',
                '2. Run full Tier-1 gate (195 tests, ~65s)',
                '3. Commit & push dist/<ver> to trigger Cloud 5-platform CI + Linux Sanitizers/QEMU (~10s)',
                '4. IN PARALLEL: Wait for Cloud CI (~2.5-4m) WHILE running local Unity incremental IL2CPP (~1.5-2m)',
                f'5. Merge origin/ci/prebuilt-{version}, run 3 Tier-2 gates + git archive, commit, tag v{version} & push (~25s)',
            ]
        ),
    }

    if not execute:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
        return plan

    t0 = time.monotonic()
    prev_ver = info['prevVersion']
    check(prev_ver is not None and prev_ver != version, f'Target version {version} must differ from latest {prev_ver}')
    check(skip_unity or unity is not None, 'Unity 2022.3 Win64 IL2CPP editor not found (pass --skip-unity to bypass)')

    patchset.validate()
    sources.verify()
    upstream.verify_zlua()

    bump_version_files(prev_ver, version)
    build_dir = TEST_ROOT / f'build-{version}'
    dist_dir = ROOT / 'dist' / version
    pkg_dir = dist_dir / funplus_upm.NAME
    if dist_dir.exists():
        shutil.rmtree(dist_dir)

    if info['channel'] == 'A':
        prev_plugins = _stage_previous_plugins_into_build_dir(prev_ver, build_dir)
        funplus_upm.build(dist_dir, version=version, plugins_dir=build_dir)
        _overlay_non_win_android_from_prev(prev_plugins, pkg_dir)

        proc = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'run_tests.py'), '--tier', '1', '--managed-only'], cwd=ROOT)
        check(proc.returncode == 0, 'Channel A managed-only Tier-1 gate failed')

        if not skip_unity:
            inc_work = TEST_ROOT / 'verify-incremental'
            vproc = subprocess.run([
                sys.executable, '-B', str(TOOLS_DIR / 'verify_funplus_upm.py'),
                '--pkg', str(pkg_dir), '--work', str(inc_work), '--unity', str(unity),
                '--reuse-work', '--fast-e1-only',
            ], cwd=ROOT)
            check(vproc.returncode == 0, 'Channel A incremental Unity IL2CPP smoke failed')
            proof_src = inc_work / 'switch_verification.json'
            if proof_src.is_file():
                shutil.copy2(proof_src, ROOT / 'reports/package/switch_verification.json')

        bproc = subprocess.run([
            sys.executable, '-B', str(TOOLS_DIR / 'test_funplus_upm.py'),
            'FunPlusUnifiedPackageTests.test_prebuilt_five_platform_binary_compliance_gates',
        ], cwd=ROOT)
        check(bproc.returncode == 0, '5-platform binary compliance gates failed')

        if push:
            subprocess.run(['git', '-C', str(ROOT), 'add', '-A'], check=True)
            _set_executable_git_modes(pkg_dir)
            subprocess.run(['git', '-C', str(ROOT), 'commit', '-m', f'release({version}): patch release (managed-only fast channel)'], check=True)
            verify_clean_git_archive(version)
            subprocess.run(['git', '-C', str(ROOT), 'push', 'origin', 'main'], check=True)
            create_version_tag(version, push=True)
    else:
        _compile_win64_and_android_parallel(build_dir)
        funplus_upm.build(dist_dir, version=version, plugins_dir=build_dir)

        t1 = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'run_tests.py'), '--tier', '1'], cwd=ROOT)
        check(t1.returncode == 0, 'Channel B full Tier-1 gate failed')

        check(push, 'Channel B requires --push so GitHub Actions can compile Linux/macOS/iOS in parallel with Unity')
        subprocess.run(['git', '-C', str(ROOT), 'add', '-A'], check=True)
        _set_executable_git_modes(pkg_dir)
        subprocess.run(['git', '-C', str(ROOT), 'commit', '-m', f'release({version}): native patch build & Tier-1 gates'], check=True)
        subprocess.run(['git', '-C', str(ROOT), 'push', 'origin', 'main'], check=True)
        head_sha = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()

        inc_work = TEST_ROOT / 'verify-incremental'

        def run_local_unity():
            if skip_unity:
                return 0
            r = subprocess.run([
                sys.executable, '-B', str(TOOLS_DIR / 'verify_funplus_upm.py'),
                '--pkg', str(pkg_dir), '--work', str(inc_work), '--unity', str(unity), '--reuse-work',
            ], cwd=ROOT)
            return r.returncode

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_ci = pool.submit(_wait_github_ci, head_sha)
            f_unity = pool.submit(run_local_unity)
            ci_res = f_ci.result()
            unity_rc = f_unity.result()
        check(unity_rc == 0, f'Parallel local Unity IL2CPP verification failed (rc={unity_rc})')
        print('[PARALLEL] Cloud CI & local Unity BOTH succeeded:', ci_res, flush=True)

        subprocess.run(['git', '-C', str(ROOT), 'fetch', 'origin', f'ci/prebuilt-{version}'], check=True)
        subprocess.run([
            'git', '-C', str(ROOT), 'checkout', f'origin/ci/prebuilt-{version}', '--',
            f'dist/{version}/com.funplus.xzlua', f'dist/{version}/validation.json',
        ], check=True)
        funplus_upm.refresh_validation(pkg_dir)
        if not skip_unity and (inc_work / 'switch_verification.json').is_file():
            # Refresh proof package content digest after merging non-Win64 binaries.
            proof = json.loads((inc_work / 'switch_verification.json').read_text('utf8'))
            proof['package']['content'] = upm.digest(upm.manifest(pkg_dir))
            upm.put(ROOT / 'reports/package/switch_verification.json', proof)

        t2 = subprocess.run([
            sys.executable, '-B', str(TOOLS_DIR / 'test_funplus_upm.py'),
            'FunPlusUnifiedPackageTests.test_prebuilt_five_platform_binary_compliance_gates',
            'FunPlusUnifiedPackageTests.test_live_unity_three_engine_switch_and_hardening_verification',
            'FunPlusUnifiedPackageTests.test_live_unity_high_stripping_lua_link_scanner_ab',
        ], cwd=ROOT)
        check(t2.returncode == 0, 'Final Tier-2 binary/proof verification failed')

        subprocess.run(['git', '-C', str(ROOT), 'add', f'dist/{version}', 'reports/package/switch_verification.json'], check=True)
        _set_executable_git_modes(pkg_dir)
        subprocess.run(['git', '-C', str(ROOT), 'commit', '-m', f'release({version}): bundle 5-platform prebuilt plugins & Unity proofs'], check=True)
        verify_clean_git_archive(version)
        subprocess.run(['git', '-C', str(ROOT), 'push', 'origin', 'main'], check=True)
        create_version_tag(version, push=True)

    elapsed = round(time.monotonic() - t0, 2)
    result = {'ok': True, 'version': version, 'tag': f'v{version}', 'channel': info['channel'], 'elapsedSeconds': elapsed}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return result


def main():
    parser = argparse.ArgumentParser(description='XZLua 小版本 (<10 min) 自动分流并行发版工具')
    parser.add_argument('--version', required=True, help='Target semver version (e.g. 0.2.21)')
    parser.add_argument('--execute', action='store_true', help='Actually execute build & tests (default is safe --dry-run)')
    parser.add_argument('--push', action='store_true', help='Commit, create annotated tag v<version>, and push to origin/main')
    parser.add_argument('--channel', choices=('A', 'B'), default=None, help='Override auto-detected channel (A=managed, B=native-parallel)')
    parser.add_argument('--skip-unity', action='store_true', help='Skip live Unity IL2CPP verification')
    parser.add_argument('--tag-only', action='store_true', help='Only create annotated tag v<version> on current HEAD (plus push with --push)')
    args = parser.parse_args()

    if args.tag_only:
        create_version_tag(args.version, push=args.push)
        return 0

    run_patch_release(
        args.version,
        execute=args.execute,
        push=args.push,
        force_channel=args.channel,
        skip_unity=args.skip_unity,
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

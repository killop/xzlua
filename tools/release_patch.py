"""XZLua 小版本 (<10 min) 自动分流并行发版编排器 (Patch Release Orchestrator).

归属四套固化流程之第 2 套「小版本」:
  1. 轻量级测试: python -B tools/run_tests.py --tier 1 [--managed-only]   (~30s-1m)
  2. 小版本:     python -B tools/release_patch.py --version X.Y.Z ...     (2-8m, 严格 <10m)
  3. 大版本:     python -B tools/run_tests.py --tier 2 --approve-tier2    (~10-15m)
  4. 终极测试:   python -B tools/run_tests.py --tier 3 --approve-tier3    (1-3h+)

工程底座保障:
  - 版本严格单调递增校验 + 禁止覆盖/删除历史 dist/<ver> 目录 (先在 test/ 独立暂存区组装验证再原子落盘)
  - 原生编译指纹与版本号完全解耦; 通道 A 复用前逐一核验上版 17 份来源摘要, 并在暂存副本同步 macOS Info.plist 版本
  - 通道 A 快速冒烟写独立报告 reports/package/fast_smoke_verification.json, 绝不覆盖三引擎完整报告
  - CI 等待器按 head_sha + branch + 工作流路径精确识别双工作流, 去重同工作流重跑
  - 发布前强制检查当前分支/干净工作区/Tag 唯一性, 仅显式暂存本次发布文件 (禁用 git add -A)

默认运行在安全 --dry-run 模式 (仅打印计划，不改写任何文件)；需显式传入 --execute 执行构建测试，
传入 --push 才会执行 git commit / tag / push。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import uuid

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import arm64_verify
import binary_gates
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
from workdirs import TEST_ROOT

SEMVER_RE = re.compile(r'^\d+\.\d+\.\d+$')
REQUIRED_CI_WORKFLOWS = (
    '.github/workflows/build-plugins.yml',
    '.github/workflows/tier1-sanitizers.yml',
)
FIVE_PLATFORM_MARKER_FILES = (
    'x86_64/xlua.dll',
    'Android/libs/arm64-v8a/libxlua.so',
    'Android/libs/x86_64/libxlua.so',
    'Linux/x86_64/libxlua.so',
    'macOS/xlua.bundle/Contents/MacOS/xlua',
    'iOS/libxlua.a',
)
FAST_SMOKE_REPORT = Path('reports/package/fast_smoke_verification.json')
FULL_SWITCH_REPORT = Path('reports/package/switch_verification.json')


def parse_semver(ver: str):
    check(bool(SEMVER_RE.match(ver)), f'Invalid semver version (expected X.Y.Z): {ver!r}')
    return tuple(int(p) for p in ver.split('.'))


def _has_all_five_platforms(pkg_dir: Path) -> bool:
    return all((pkg_dir / 'Plugins~/aot' / rel).exists() for rel in FIVE_PLATFORM_MARKER_FILES)


def find_latest_published_version(dist_root: Path = ROOT / 'dist', *, require_all_platforms: bool = True):
    """Find the highest X.Y.Z release directory containing validation.json + com.funplus.xzlua."""
    found = []
    if dist_root.is_dir():
        for child in dist_root.iterdir():
            if not child.is_dir() or not SEMVER_RE.match(child.name):
                continue
            val = child / 'validation.json'
            pkg = child / funplus_upm.NAME
            if not (val.is_file() and pkg.is_dir()):
                continue
            if require_all_platforms and not _has_all_five_platforms(pkg):
                continue
            found.append((parse_semver(child.name), child.name))
    if not found:
        return None
    found.sort()
    return found[-1][1]


def list_local_release_tags(repo_root: Path = ROOT):
    """Return sorted list of semver strings from local git tags vX.Y.Z."""
    proc = subprocess.run(
        ['git', '-C', str(repo_root), 'tag', '-l', 'v*'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    if proc.returncode != 0:
        return []
    out = []
    for line in proc.stdout.splitlines():
        name = line.strip()
        if name.startswith('v') and SEMVER_RE.match(name[1:]):
            out.append(name[1:])
    return sorted(out, key=parse_semver)


def validate_target_version(
    version: str,
    *,
    dist_root: Path = ROOT / 'dist',
    repo_root: Path | None = ROOT,
    check_git_tags: bool = True,
):
    """Enforce strictly monotonic version progression and immutable historical dist/<ver> directories."""
    target = parse_semver(version)
    known = []
    if dist_root.is_dir():
        for child in dist_root.iterdir():
            if child.is_dir() and SEMVER_RE.match(child.name):
                val = child / 'validation.json'
                pkg = child / funplus_upm.NAME
                if val.is_file() and pkg.is_dir():
                    known.append((parse_semver(child.name), child.name, 'dist'))
    if check_git_tags and repo_root is not None:
        for tver in list_local_release_tags(repo_root):
            known.append((parse_semver(tver), tver, 'tag'))

    if known:
        known.sort()
        highest_tuple, highest_ver, src = known[-1]
        check(
            target > highest_tuple,
            f'Refusing downgrade or reuse of version {version}: must be strictly greater than '
            f'latest published {highest_ver} ({src}).',
        )

    target_dir = dist_root / version
    check(
        not target_dir.exists(),
        f'Refusing to overwrite or delete existing target directory: {target_dir}. '
        'Remove stale failed directory manually or choose a newer version.',
    )
    return target


def detect_channel(prev_version: str | None = None, *, dist_root: Path = ROOT / 'dist', current_fp: str | None = None):
    """Auto-route between Channel A (managed-only) and Channel B (native-parallel).

    Returns dict with keys: channel ('A' | 'B'), mode, prevVersion, currentFingerprint,
    prevFingerprint, nativeChanged, reason, estimatedMinutes.
    """
    fp = current_fp or sources.fingerprint()
    prev = prev_version or find_latest_published_version(dist_root, require_all_platforms=True)
    if not prev:
        return {
            'channel': 'B',
            'mode': 'native-parallel',
            'prevVersion': None,
            'currentFingerprint': fp,
            'prevFingerprint': None,
            'nativeChanged': True,
            'reason': 'No complete 5-platform published dist/<ver>/validation.json found; full native build required.',
            'estimatedMinutes': '5-8 min',
        }
    val_path = dist_root / prev / 'validation.json'
    check(val_path.is_file(), f'Missing previous validation.json: {val_path}')
    val = json.loads(val_path.read_text('utf8'))
    prev_fp = val.get('native', {}).get('inputs')
    prev_pkg = dist_root / prev / funplus_upm.NAME
    has_all_5 = _has_all_five_platforms(prev_pkg)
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
        'nativeChanged': prev_fp != fp,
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


def bump_version_files(old_ver: str, new_ver: str, *, repo_root: Path = ROOT):
    """Update version constants and .gitignore whitelist for the new patch version.

    NOTE: Intentionally NEVER touches tools/native.py so sources.fingerprint() remains
    completely decoupled from the package version string.
    Returns list of repo-relative POSIX paths modified.
    """
    parse_semver(old_ver)
    parse_semver(new_ver)
    replacements = [
        ('tools/funplus_upm.py', f"VERSION = '{old_ver}'", f"VERSION = '{new_ver}'"),
        ('tools/upm.py', f"VERSION = '{old_ver}'", f"VERSION = '{new_ver}'"),
        ('.github/workflows/build-plugins.yml', f"XZLUA_VERSION: '{old_ver}'", f"XZLUA_VERSION: '{new_ver}'"),
        ('tools/verify_funplus_upm.py', f'({old_ver})', f'({new_ver})'),
        ('tools/verify_funplus_upm.py', f'ALL {old_ver} ARCHITECTURAL', f'ALL {new_ver} ARCHITECTURAL'),
        ('tools/test_funplus_upm.py', f'dist/{old_ver}/com.funplus.xzlua', f'dist/{new_ver}/com.funplus.xzlua'),
    ]
    touched = []
    for rel, src, dst in replacements:
        path = repo_root / rel
        if not path.is_file():
            continue
        text = path.read_text('utf8')
        if src in text:
            path.write_text(text.replace(src, dst), encoding='utf8', newline='\n')
            if rel not in touched:
                touched.append(rel)

    gi = repo_root / '.gitignore'
    if gi.is_file():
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
            touched.append('.gitignore')
    return touched


def preflight_git_release(
    version: str,
    *,
    target_branch: str = 'main',
    repo_root: Path = ROOT,
    check_remote_tag: bool = False,
):
    """Verify branch, clean working tree (no unrelated/untracked files), and unused release tag."""
    parse_semver(version)
    br_proc = subprocess.run(
        ['git', '-C', str(repo_root), 'symbolic-ref', '--short', 'HEAD'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    check(br_proc.returncode == 0, 'Refusing release from detached HEAD; checkout ' + target_branch)
    current_branch = br_proc.stdout.strip()
    check(
        current_branch == target_branch,
        f'Refusing release from branch {current_branch!r}; expected {target_branch!r}.',
    )

    st_proc = subprocess.run(
        ['git', '-C', str(repo_root), 'status', '--porcelain'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
    )
    dirty = [ln for ln in st_proc.stdout.splitlines() if ln.strip()]
    check(
        not dirty,
        'Working tree must be completely clean before executing --push release '
        '(commit or stash unrelated/untracked files first): ' + '; '.join(dirty[:8]),
    )

    tag = f'v{version}'
    existing = subprocess.run(
        ['git', '-C', str(repo_root), 'rev-parse', '-q', '--verify', f'refs/tags/{tag}'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    check(existing.returncode != 0, f'Tag {tag} already exists locally; refusing to overwrite release tag.')

    if check_remote_tag:
        rem = subprocess.run(
            ['git', '-C', str(repo_root), 'ls-remote', '--tags', 'origin', f'refs/tags/{tag}'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
        )
        check(not rem.stdout.strip(), f'Tag {tag} already exists on origin; refusing to reuse release tag.')
    return {'branch': current_branch, 'tag': tag}


def _set_executable_git_modes(pkg_dir: Path, *, repo_root: Path = ROOT):
    for p in sorted(pkg_dir.rglob('*')):
        if not p.is_file():
            continue
        rel = p.relative_to(repo_root).as_posix()
        if p.suffix == '.so' or rel.endswith('/Contents/MacOS/xlua'):
            subprocess.run(['git', '-C', str(repo_root), 'update-index', '--chmod=+x', rel], check=True)


def create_version_tag(version: str, *, push: bool = False, commit_ref: str = 'HEAD', repo_root: Path = ROOT):
    """Create annotated version tag vX.Y.Z on commit_ref (and optionally push to origin)."""
    parse_semver(version)
    tag = f'v{version}'
    existing = subprocess.run(
        ['git', '-C', str(repo_root), 'rev-parse', '-q', '--verify', f'refs/tags/{tag}'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    check(existing.returncode != 0, f'Tag {tag} already exists locally; refusing to overwrite release tag.')
    resolved_sha = subprocess.check_output(
        ['git', '-C', str(repo_root), 'rev-parse', '--verify', commit_ref],
        text=True,
    ).strip()
    subprocess.run(
        ['git', '-C', str(repo_root), 'tag', '-a', tag, resolved_sha, '-m', f'XZLua {version}'],
        check=True,
    )
    print(f'[TAG] Created annotated tag {tag} -> {resolved_sha[:12]}', flush=True)
    if push:
        subprocess.run(['git', '-C', str(repo_root), 'push', 'origin', f'refs/tags/{tag}'], check=True)
        print(f'[TAG] Pushed refs/tags/{tag} to origin', flush=True)
    return tag


def verify_clean_git_archive(version: str, *, repo_root: Path = ROOT, commit_ref: str = 'HEAD'):
    val = json.loads((repo_root / f'dist/{version}/validation.json').read_text('utf8'))
    with tempfile.TemporaryDirectory(dir=TEST_ROOT) as tmp:
        tar_path = Path(tmp) / 'head.tar'
        subprocess.run(
            ['git', '-C', str(repo_root), 'archive', '--format=tar', '-o', str(tar_path),
             commit_ref, f'dist/{version}/com.funplus.xzlua'],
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


def sync_macos_bundle_version(
    src_bundle: Path,
    dst_bundle: Path,
    target_version: str,
    *,
    expected_bundle_digest: str | None = None,
):
    """Copy a verified macOS Universal2 .bundle into staging and sync Info.plist version strings.

    Never mutates src_bundle and asserts the Mach-O binary SHA-256 is bit-for-bit preserved.
    """
    src_bundle = Path(src_bundle)
    dst_bundle = Path(dst_bundle)
    check(src_bundle.is_dir() and src_bundle.name.endswith('.bundle'), f'invalid macOS bundle: {src_bundle}')
    if expected_bundle_digest is not None:
        got_digest = upm.digest(upm.manifest(src_bundle))
        check(
            got_digest == expected_bundle_digest,
            f'Source macOS bundle provenance mismatch ({src_bundle}): {got_digest} != {expected_bundle_digest}',
        )

    macho_src = src_bundle / 'Contents/MacOS/xlua'
    check(macho_src.is_file(), f'missing Mach-O binary in {src_bundle}')
    macho_sha = sha(macho_src.read_bytes())

    if dst_bundle.exists():
        shutil.rmtree(dst_bundle)
    dst_bundle.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src_bundle, dst_bundle, ignore=shutil.ignore_patterns('.DS_Store', 'Thumbs.db', '*.meta'))

    plist_path = dst_bundle / 'Contents/Info.plist'
    plist = plistlib.loads(plist_path.read_bytes())
    plist['CFBundleShortVersionString'] = target_version
    plist['CFBundleVersion'] = target_version
    raw_plist = plistlib.dumps(plist, fmt=plistlib.FMT_XML, sort_keys=True).replace(b'\r\n', b'\n')
    plist_path.write_bytes(raw_plist)

    macho_dst = dst_bundle / 'Contents/MacOS/xlua'
    check(sha(macho_dst.read_bytes()) == macho_sha, 'macOS Mach-O binary changed unexpectedly during Info.plist sync')
    if os.name != 'nt':
        os.chmod(macho_dst, 0o755)
    binary_gates.verify_macos_bundle(dst_bundle, expected_version=target_version)
    return {'bundle': dst_bundle, 'machoSha256': macho_sha, 'version': target_version}


def stage_reused_plugins(
    prev_ver: str,
    target_ver: str,
    build_dir: Path,
    *,
    dist_root: Path = ROOT / 'dist',
    current_fp: str | None = None,
):
    """Verify ALL 17 previous-release binaries against prev validation.json and stage them for Channel A reuse.

    Never mutates dist/<prev_ver>. Produces verified Win64/Android build.json files plus
    version-synced macOS Universal2 bundles and verified iOS/Linux binaries under build_dir/extra/.
    """
    prev_val_path = dist_root / prev_ver / 'validation.json'
    prev_plugins = dist_root / prev_ver / funplus_upm.NAME / 'Plugins~'
    check(prev_val_path.is_file() and prev_plugins.is_dir(), f'Missing previous release artifacts for {prev_ver}')
    prev_val = json.loads(prev_val_path.read_text('utf8'))
    fp = current_fp or sources.fingerprint()
    check(prev_val.get('native', {}).get('inputs') == fp,
          f'Cannot reuse plugins when native fingerprint changed ({prev_val.get("native", {}).get("inputs")} != {fp})!')

    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True)

    # 1. Verify & stage Win64 + Android ARM64/x86_64 against prev validation.json provenance
    for target, rel, key in (
        ('win64', 'x86_64/xlua.dll', 'dlls'),
        ('android-arm64', 'Android/libs/arm64-v8a/libxlua.so', 'sos'),
        ('android-x86_64', 'Android/libs/x86_64/libxlua.so', 'sos'),
    ):
        t_dir = build_dir / target
        hashes = {}
        for eng_id, tag in funplus_upm.ENGINES:
            expected_sha = prev_val['engines'][eng_id]['plugins'][rel]
            src = prev_plugins / tag / rel
            check(src.is_file(), f'Missing previous plugin {src}')
            got_sha = sha(src.read_bytes())
            check(
                got_sha == expected_sha,
                f'Previous release provenance mismatch for {eng_id} {rel}: {got_sha} != {expected_sha}',
            )
            dst = t_dir / tag / Path(rel).name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            hashes[tag] = got_sha
        sources.save(t_dir / 'build.json', {'inputs': fp, key: hashes})

    # 2. Verify & stage iOS, Linux, and version-synced macOS bundles
    extra_plan = []
    extra_root = build_dir / 'extra'
    overlays = [
        ('D+', 'bridge', 'ios-arm64', 'iOS/libxlua.a'),
        ('E1', 'aot', 'ios-arm64', 'iOS/libxlua.a'),
        ('D+', 'bridge', 'macos-universal', 'macOS/xlua.bundle'),
        ('E1', 'aot', 'macos-universal', 'macOS/xlua.bundle'),
        ('E2', 'jit', 'macos-universal', 'macOS/xlua.bundle'),
        ('D+', 'bridge', 'linux-x86_64', 'Linux/x86_64/libxlua.so'),
        ('E1', 'aot', 'linux-x86_64', 'Linux/x86_64/libxlua.so'),
        ('E2', 'jit', 'linux-x86_64', 'Linux/x86_64/libxlua.so'),
    ]
    for eng_id, tag, target, rel in overlays:
        expected_sha = prev_val['engines'][eng_id]['plugins'][rel]
        src = prev_plugins / tag / rel
        if target == 'macos-universal':
            staged_bundle = extra_root / tag / 'xlua.bundle'
            sync_macos_bundle_version(src, staged_bundle, target_ver, expected_bundle_digest=expected_sha)
            extra_plan.append((eng_id, target, staged_bundle))
        else:
            check(src.is_file(), f'Missing previous plugin {src}')
            got_sha = sha(src.read_bytes())
            check(
                got_sha == expected_sha,
                f'Previous release provenance mismatch for {eng_id} {rel}: {got_sha} != {expected_sha}',
            )
            dst = extra_root / tag / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            extra_plan.append((eng_id, target, dst))

    return extra_plan


def assemble_channel_a_in_staging(
    prev_ver: str,
    target_ver: str,
    stage_dist_dir: Path,
    build_dir: Path,
    *,
    dist_root: Path = ROOT / 'dist',
    current_fp: str | None = None,
):
    """Assemble and verify a complete 5-platform Channel A candidate package inside an isolated staging directory."""
    extra_plan = stage_reused_plugins(
        prev_ver, target_ver, build_dir, dist_root=dist_root, current_fp=current_fp,
    )
    if stage_dist_dir.exists():
        shutil.rmtree(stage_dist_dir)
    stage_dist_dir.mkdir(parents=True)
    funplus_upm.build(stage_dist_dir, version=target_ver, plugins_dir=build_dir)
    pkg_dir = stage_dist_dir / funplus_upm.NAME
    for eng_id, target, path in extra_plan:
        funplus_upm.overlay(pkg_dir, eng_id, target, path)
    funplus_upm.refresh_validation(pkg_dir, write_tarball=True)
    funplus_upm.verify(pkg_dir, tarball=stage_dist_dir / f'{funplus_upm.NAME}-{target_ver}.tgz')
    funplus_upm.verify_managed_sources_match_head(pkg_dir)
    return pkg_dir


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


def evaluate_ci_runs(
    runs: list,
    head_sha: str,
    *,
    branch: str = 'main',
    required_workflows: tuple[str, ...] = REQUIRED_CI_WORKFLOWS,
):
    """Evaluate GitHub Actions runs by exact workflow path, branch, and head_sha.

    Deduplicates reruns of the same workflow by keeping the highest run_number/id per workflow.
    Returns dict: {state: 'pending'|'success'|'failed', missing: [...], matched: {wf: run}, failed: [...]}.
    """
    latest_by_wf = {}
    req_set = set(required_workflows)
    for r in runs:
        if r.get('head_sha') != head_sha:
            continue
        if branch and r.get('head_branch') and r.get('head_branch') != branch:
            continue
        wf_path = r.get('path') or ''
        if wf_path not in req_set:
            continue
        prev = latest_by_wf.get(wf_path)
        rank = (int(r.get('run_number') or 0), int(r.get('id') or 0))
        prev_rank = (int(prev.get('run_number') or 0), int(prev.get('id') or 0)) if prev else (-1, -1)
        if rank >= prev_rank:
            latest_by_wf[wf_path] = r

    missing = [wf for wf in required_workflows if wf not in latest_by_wf]
    failed = [
        {'workflow': wf, 'id': r.get('id'), 'conclusion': r.get('conclusion')}
        for wf, r in latest_by_wf.items()
        if r.get('status') == 'completed' and r.get('conclusion') != 'success'
    ]
    if failed:
        return {'state': 'failed', 'missing': missing, 'matched': latest_by_wf, 'failed': failed}
    if missing:
        return {'state': 'pending', 'missing': missing, 'matched': latest_by_wf, 'failed': []}
    if all(r.get('status') == 'completed' and r.get('conclusion') == 'success' for r in latest_by_wf.values()):
        return {'state': 'success', 'missing': [], 'matched': latest_by_wf, 'failed': []}
    return {'state': 'pending', 'missing': [], 'matched': latest_by_wf, 'failed': []}


def _dispatch_workflow(wf_path: str, branch: str, headers: dict):
    wf_file = Path(wf_path).name
    url = f'https://api.github.com/repos/killop/xzlua/actions/workflows/{wf_file}/dispatches'
    body = json.dumps({'ref': branch}).encode('utf8')
    req = urllib.request.Request(url, data=body, headers={**headers, 'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=20):
        pass


def _wait_github_ci(
    head_sha: str,
    *,
    branch: str = 'main',
    timeout_sec: int = 900,
    dispatch_missing_after_sec: int = 45,
    required_workflows: tuple[str, ...] = REQUIRED_CI_WORKFLOWS,
):
    """Wait for every required workflow on (branch, head_sha) to succeed, auto-dispatching if untriggered."""
    token = _git_token()
    headers = {
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'xzlua-release-patch',
        **({'Authorization': f'Bearer {token}'} if token else {}),
    }
    qs = urllib.parse.urlencode({'head_sha': head_sha, 'branch': branch, 'per_page': 20})
    url = f'https://api.github.com/repos/killop/xzlua/actions/runs?{qs}'
    start = time.monotonic()
    deadline = start + timeout_sec
    dispatched = set()

    while time.monotonic() < deadline:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            runs = json.loads(resp.read().decode('utf8')).get('workflow_runs', [])
        ev = evaluate_ci_runs(runs, head_sha, branch=branch, required_workflows=required_workflows)
        if ev['state'] == 'failed':
            raise ValueError('GitHub Actions failed: ' + ', '.join(
                f"{f['workflow']}={f['conclusion']}" for f in ev['failed']
            ))
        if ev['state'] == 'success':
            return [
                {'workflow': wf, 'id': r['id'], 'name': r.get('name'), 'conclusion': r['conclusion']}
                for wf, r in ev['matched'].items()
            ]
        if ev['missing'] and (time.monotonic() - start) >= dispatch_missing_after_sec:
            for wf in ev['missing']:
                if wf not in dispatched:
                    if token:
                        _dispatch_workflow(wf, branch, headers)
                        dispatched.add(wf)
                        print(f'[CI] Dispatched untriggered workflow {wf} on {branch}@{head_sha[:7]}', flush=True)
                    else:
                        raise RuntimeError(
                            f'Required workflow {wf} was not triggered for {head_sha[:7]} on {branch} '
                            'and no GitHub token is available to dispatch it.'
                        )
        time.sleep(15)
    raise TimeoutError(f'Timed out after {timeout_sec}s waiting for {list(required_workflows)} on {branch}@{head_sha[:7]}')


def run_patch_release(
    version: str,
    *,
    execute: bool = False,
    push: bool = False,
    force_channel: str | None = None,
    skip_unity: bool = False,
    target_branch: str = 'main',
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
        'targetBranch': target_branch,
        'route': info,
        'unityIl2Cpp': str(unity) if unity else None,
        'dryRun': not execute,
        'willPushAndTag': bool(execute and push),
        'steps': (
            [
                '1. Validate monotonic semver, clean git branch/tree & immutable history (0.1s)',
                f'2. Verify & reuse 17 plugins from {info["prevVersion"]} in staging (sync macOS Info.plist) + bump version (~10s)',
                '3. Run Tier-1 --managed-only (offline + Roslyn + Cecil Hotfix + .NET 6 + Concurrency, ~30s)',
                '4. Run incremental Unity IL2CPP smoke (--reuse-work --fast-e1-only -> fast_smoke_verification.json, ~45-75s)',
                f'5. Promote staged dist/{version}, verify git archive, explicit-file commit, push {target_branch} & tag v{version} (~15s)',
            ] if info['channel'] == 'A' else [
                '1. Validate monotonic semver, clean git branch/tree + parallel Win64/Android compile + ELF/EH/PS5 audit (~30s)',
                '2. Assemble staged candidate, run full Tier-1 gate (195+ tests, ~65s)',
                f'3. Promote staged dist/{version}, explicit-file commit & push {target_branch} to trigger dual Cloud CI (~10s)',
                '4. IN PARALLEL: Wait for both CI workflows by exact path/SHA (~2.5-4m) WHILE running local Unity IL2CPP (~1.5-2m)',
                f'5. Merge origin/ci/prebuilt-{version}, verify managed+5-plat gates + git archive, commit, push & tag v{version} (~25s)',
            ]
        ),
    }

    if not execute:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
        return plan

    t0 = time.monotonic()
    # Fail-closed validation BEFORE mutating a single byte on disk.
    validate_target_version(version, dist_root=ROOT / 'dist', repo_root=ROOT, check_git_tags=True)
    prev_ver = info['prevVersion']
    check(prev_ver is not None, 'No complete previous published release found; run major release first.')
    check(skip_unity or unity is not None, 'Unity 2022.3 Win64 IL2CPP editor not found (pass --skip-unity to bypass)')
    if push:
        preflight_git_release(version, target_branch=target_branch, repo_root=ROOT, check_remote_tag=True)

    patchset.validate()
    sources.verify()
    upstream.verify_zlua()

    stage_token = uuid.uuid4().hex[:8]
    stage_root = TEST_ROOT / f'stage-{version}-{stage_token}'
    stage_dist = stage_root / version
    build_dir = TEST_ROOT / f'build-{version}'
    dist_dir = ROOT / 'dist' / version
    pkg_dir = dist_dir / funplus_upm.NAME

    if info['channel'] == 'A':
        # 1. Assemble and verify entire 5-platform candidate in staging BEFORE touching repo files!
        staged_pkg = assemble_channel_a_in_staging(prev_ver, version, stage_dist, build_dir)

        # 2. Bump version metadata (never touches tools/native.py!) and run managed-only Tier 1
        bumped_files = bump_version_files(prev_ver, version)
        shutil.move(str(stage_dist), str(dist_dir))
        if stage_root.exists():
            shutil.rmtree(stage_root, ignore_errors=True)

        proc = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'run_tests.py'), '--tier', '1', '--managed-only'], cwd=ROOT)
        check(proc.returncode == 0, 'Channel A managed-only Tier-1 gate failed')

        commit_paths = [*bumped_files, f'dist/{version}']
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
                dst_smoke = ROOT / FAST_SMOKE_REPORT
                dst_smoke.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(proof_src, dst_smoke)
                commit_paths.append(FAST_SMOKE_REPORT.as_posix())

        bproc = subprocess.run([
            sys.executable, '-B', str(TOOLS_DIR / 'test_funplus_upm.py'),
            'FunPlusUnifiedPackageTests.test_prebuilt_five_platform_binary_compliance_gates',
        ], cwd=ROOT)
        check(bproc.returncode == 0, '5-platform binary compliance gates failed')

        if push:
            subprocess.run(['git', '-C', str(ROOT), 'add', '--', *commit_paths], check=True)
            _set_executable_git_modes(pkg_dir)
            subprocess.run(['git', '-C', str(ROOT), 'commit', '-m', f'release({version}): patch release (managed-only fast channel)'], check=True)
            head_sha = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
            verify_clean_git_archive(version, commit_ref=head_sha)
            subprocess.run(['git', '-C', str(ROOT), 'push', 'origin', f'{head_sha}:refs/heads/{target_branch}'], check=True)
            create_version_tag(version, push=True, commit_ref=head_sha)
    else:
        check(push, 'Channel B requires --push so GitHub Actions can compile Linux/macOS/iOS in parallel with Unity')
        _compile_win64_and_android_parallel(build_dir)
        stage_dist.mkdir(parents=True)
        funplus_upm.build(stage_dist, version=version, plugins_dir=build_dir)
        funplus_upm.verify_managed_sources_match_head(stage_dist / funplus_upm.NAME)

        bumped_files = bump_version_files(prev_ver, version)
        shutil.move(str(stage_dist), str(dist_dir))
        if stage_root.exists():
            shutil.rmtree(stage_root, ignore_errors=True)

        t1 = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'run_tests.py'), '--tier', '1'], cwd=ROOT)
        check(t1.returncode == 0, 'Channel B full Tier-1 gate failed')

        stage1_paths = [*bumped_files, f'dist/{version}']
        subprocess.run(['git', '-C', str(ROOT), 'add', '--', *stage1_paths], check=True)
        _set_executable_git_modes(pkg_dir)
        subprocess.run(['git', '-C', str(ROOT), 'commit', '-m', f'release({version}): native patch build & Tier-1 gates'], check=True)
        head_sha = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
        subprocess.run(['git', '-C', str(ROOT), 'push', 'origin', f'{head_sha}:refs/heads/{target_branch}'], check=True)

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
            f_ci = pool.submit(_wait_github_ci, head_sha, branch=target_branch)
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
        funplus_upm.verify_managed_sources_match_head(pkg_dir)
        funplus_upm.refresh_validation(pkg_dir)

        final_paths = [f'dist/{version}']
        if not skip_unity and (inc_work / 'switch_verification.json').is_file():
            proof = json.loads((inc_work / 'switch_verification.json').read_text('utf8'))
            check(proof.get('verificationMode') == 'full_three_engine',
                  f'Refusing to overwrite full switch_verification.json with non-full report: {proof.get("verificationMode")}')
            proof['package']['content'] = upm.digest(upm.manifest(pkg_dir))
            upm.put(ROOT / FULL_SWITCH_REPORT, proof)
            final_paths.append(FULL_SWITCH_REPORT.as_posix())

        t2 = subprocess.run([
            sys.executable, '-B', str(TOOLS_DIR / 'test_funplus_upm.py'),
            'FunPlusUnifiedPackageTests.test_prebuilt_five_platform_binary_compliance_gates',
            'FunPlusUnifiedPackageTests.test_live_unity_three_engine_switch_and_hardening_verification',
            'FunPlusUnifiedPackageTests.test_live_unity_high_stripping_lua_link_scanner_ab',
        ], cwd=ROOT)
        check(t2.returncode == 0, 'Final Tier-2 binary/proof verification failed')

        subprocess.run(['git', '-C', str(ROOT), 'add', '--', *final_paths], check=True)
        _set_executable_git_modes(pkg_dir)
        subprocess.run(['git', '-C', str(ROOT), 'commit', '-m', f'release({version}): bundle 5-platform prebuilt plugins & Unity proofs'], check=True)
        final_sha = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
        verify_clean_git_archive(version, commit_ref=final_sha)
        subprocess.run(['git', '-C', str(ROOT), 'push', 'origin', f'{final_sha}:refs/heads/{target_branch}'], check=True)
        create_version_tag(version, push=True, commit_ref=final_sha)

    elapsed = round(time.monotonic() - t0, 2)
    result = {'ok': True, 'version': version, 'tag': f'v{version}', 'channel': info['channel'], 'elapsedSeconds': elapsed}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return result


def main():
    parser = argparse.ArgumentParser(description='XZLua 小版本 (<10 min) 自动分流并行发版工具')
    parser.add_argument('--version', required=True, help='Target semver version (e.g. 0.2.21)')
    parser.add_argument('--execute', action='store_true', help='Actually execute build & tests (default is safe --dry-run)')
    parser.add_argument('--push', action='store_true', help='Commit, create annotated tag v<version>, and push to origin/<branch>')
    parser.add_argument('--branch', default='main', help='Target release branch (default: main)')
    parser.add_argument('--channel', choices=('A', 'B'), default=None, help='Override auto-detected channel (A=managed, B=native-parallel)')
    parser.add_argument('--skip-unity', action='store_true', help='Skip local Unity IL2CPP smoke step')
    parser.add_argument('--tag-only', action='store_true', help='Only create (and with --push, push) annotated tag v<version> on HEAD')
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
        target_branch=args.branch,
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

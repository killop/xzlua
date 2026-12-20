"""Build and verify the unified single-package FunPlus UPM release (com.funplus.xzlua).

Bundles D+ (bridge), E1 (aot, default), and E2 (jit) into one Unity Package at
dist/<version>/com.funplus.xzlua with Project Settings UI switching, full
per-engine upstream xLua / ZLua / ZLuaVM version & Git commit ID metadata,
LF-normalized text files, deterministic +x permissions, and pure-Python
binary compliance gates (Android 16 KB pages, Linux GLIBC <= 2.28, macOS Universal2).
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil

import binary_gates
from freeze import ROOT, check, sha
import package
import sources
import upm
from workdirs import scratch

NAME = 'com.funplus.xzlua'
VERSION = '0.2.36'
DEFAULT_ENGINE = 'E1'
UI_EDITOR_DIR = ROOT / 'upm' / 'Editor'

TEXT_SUFFIXES = {'.cs', '.cpp', '.txt', '.md', '.json', '.meta', '.asmdef', '.plist', '.xml', '.tpl', '.lua'}

# Only D+, E1, and E2 are shipped in the unified package (D / standard is omitted).
ENGINES = (
    ('D+', 'bridge'),
    ('E1', 'aot'),
    ('E2', 'jit'),
)

PLATFORM_FILES = (
    ('win64', 'Win64 (Editor + Player)', 'x86_64/xlua.dll'),
    ('android-arm64', 'Android ARM64', 'Android/libs/arm64-v8a/libxlua.so'),
    ('android-x86_64', 'Android x86_64', 'Android/libs/x86_64/libxlua.so'),
)

EXTRA_TARGET_REL = {
    'win64': ('Win64', 'x86_64/xlua.dll'),
    'ios-arm64': ('iOS ARM64', 'iOS/libxlua.a'),
    'macos-universal': ('macOS Universal2', 'macOS/xlua.bundle'),
    'linux-x86_64': ('Linux x86_64', 'Linux/x86_64/libxlua.so'),
    'ps5': ('PS5 (Prospero)', 'PS5/libxlua.a'),
}


def _is_text_path(path):
    p = Path(path)
    return p.suffix.lower() in TEXT_SUFFIXES


def _normalize_lf(data):
    return data.replace(b'\r\n', b'\n')


def _is_binary_payload(data):
    return data.startswith((b'bplist', b'\x1bLua')) or b'\x00' in data


def _put_lf(path, value):
    """Write text/JSON strictly with LF line endings while never corrupting binary plists/bytecode."""
    path = Path(path)
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, indent=2) + '\n'
    if isinstance(value, str):
        value = value.replace('\r\n', '\n').encode('utf8')
    elif isinstance(value, (bytes, bytearray)) and _is_text_path(path):
        raw = bytes(value)
        value = raw if _is_binary_payload(raw) else _normalize_lf(raw)
    upm.put(path, value)


def _apply_posix_exec_mode(path):
    """Ensure Unix execute bit (+x) is set on shared libraries and macOS bundle executables."""
    if os.name == 'nt':
        return
    p = Path(path)
    if p.is_dir():
        for child in p.rglob('*'):
            if child.is_file() and upm.is_executable_member(child.as_posix()):
                os.chmod(child, 0o755)
    elif p.is_file() and upm.is_executable_member(p.as_posix()):
        os.chmod(p, 0o755)


def load_upstream_provenance():
    """Read verified upstream versions and Git commit IDs from locked baselines."""
    sources.verify()
    xlua_lock = json.loads((ROOT / 'baselines/xlua.json').read_text('utf8'))
    zlua_lock = json.loads((ROOT / 'baselines/zlua.json').read_text('utf8'))
    native_lock = json.loads((ROOT / 'baselines/native.json').read_text('utf8'))
    lua_lock = json.loads((ROOT / 'baselines/lua53.json').read_text('utf8'))

    zluavm_info = native_lock['inputs']['zluavm']
    return dict(
        xlua=dict(
            repo=xlua_lock['url'],
            version=xlua_lock['tag'],
            commit=xlua_lock['commit'],
        ),
        zlua=dict(
            repo=zlua_lock['url'],
            version=zlua_lock['version'],
            commit=zlua_lock['commit'],
        ),
        zluavm=dict(
            repo=zluavm_info['url'],
            commit=zluavm_info['commit'],
        ),
        lua=dict(
            version=lua_lock.get('version', '5.3.5'),
            archiveSha256=lua_lock.get('sha256', ''),
        ),
    )


def engine_metadata(prov):
    xlua = prov['xlua']
    zlua = prov['zlua']
    zluavm = prov['zluavm']
    lua_ver = prov['lua']['version']
    return {
        'D+': dict(
            id='D+',
            tag='bridge',
            displayName='D+ (Standard Lua 5.3.5 + Native Bridge)',
            summary='Standard Lua 5.3.5 VM with XZLua shared native bridge, zero-alloc demand binding, and boxed Vector2/3 aliasing. No JIT.',
            inlineVectors=False,
            defaultVectorMode='boxed',
            jit=False,
            platforms=['Win64', 'macOS', 'Linux', 'Android', 'iOS', 'PS5'],
            blockedPlatforms=[],
            xluaVersion=xlua['version'],
            xluaCommit=xlua['commit'],
            xluaRepo=xlua['repo'],
            zluaVersion=zlua['version'],
            zluaCommit=zlua['commit'],
            zluaRepo=zlua['repo'],
            zluavmCommit='',
            zluavmRepo='',
            zluaUsage='ObjectRegistry slot storage, CodeWriter, ExtensionMethodUtil, ParamsArrayUtil, demand-binding design',
            luaVersion=lua_ver,
        ),
        'E1': dict(
            id='E1',
            tag='aot',
            displayName='E1 (ZLuaVM AOT — Recommended Default)',
            summary='ZLuaVM interpreter with bytecode inline caches and strict xLua boxed Vector2/Vector3 semantics by default (opt-in XZLUA_INLINE_VECTORS). All-platform W^X safe, 0 B steady-frame alloc, no JIT.',
            inlineVectors=True,
            defaultVectorMode='boxed',
            jit=False,
            platforms=['Win64', 'macOS', 'Linux', 'Android', 'iOS', 'PS5'],
            blockedPlatforms=[],
            xluaVersion=xlua['version'],
            xluaCommit=xlua['commit'],
            xluaRepo=xlua['repo'],
            zluaVersion=zlua['version'],
            zluaCommit=zlua['commit'],
            zluaRepo=zlua['repo'],
            zluavmCommit=zluavm['commit'],
            zluavmRepo=zluavm['repo'],
            zluaUsage='ZLuaVM interpreter & inline caches, ObjectRegistry, CodeWriter, ExtensionMethodUtil, ParamsArrayUtil',
            luaVersion=lua_ver,
        ),
        'E2': dict(
            id='E2',
            tag='jit',
            displayName='E2 (ZLuaVM Native JIT)',
            summary='ZLuaVM interpreter + inline caches + native x64/ARM64 JIT with strict xLua boxed Vector2/Vector3 semantics by default (opt-in XZLUA_INLINE_VECTORS). Blocked on iOS / PS5 (W^X).',
            inlineVectors=True,
            defaultVectorMode='boxed',
            jit=True,
            platforms=['Win64', 'macOS', 'Linux', 'Android'],
            blockedPlatforms=['iOS', 'PS5'],
            xluaVersion=xlua['version'],
            xluaCommit=xlua['commit'],
            xluaRepo=xlua['repo'],
            zluaVersion=zlua['version'],
            zluaCommit=zlua['commit'],
            zluaRepo=zlua['repo'],
            zluavmCommit=zluavm['commit'],
            zluavmRepo=zluavm['repo'],
            zluaUsage='ZLuaVM interpreter, inline caches & native x64/ARM64 JIT, ObjectRegistry, CodeWriter, ExtensionMethodUtil, ParamsArrayUtil',
            luaVersion=lua_ver,
        ),
    }


def resolve_binaries_from_dist(source_dist):
    """Load verified Win64 + Android ARM64/x86_64 binaries for D+/E1/E2 from a unified or legacy dist."""
    source_dist = Path(source_dist)
    fp = sources.fingerprint()
    unified_val = source_dist / 'validation.json'
    unified_pkg = source_dist / NAME
    if unified_val.is_file() and (unified_pkg / 'Plugins~/manifest.json').is_file():
        val = json.loads(unified_val.read_text('utf8'))
        check(val.get('native', {}).get('inputs') == fp, 'unified dist native inputs drift')
        binaries = {}
        for eng_id, tag in ENGINES:
            win = unified_pkg / 'Plugins~' / tag / 'x86_64/xlua.dll'
            arm64 = unified_pkg / 'Plugins~' / tag / 'Android/libs/arm64-v8a/libxlua.so'
            x86_64 = unified_pkg / 'Plugins~' / tag / 'Android/libs/x86_64/libxlua.so'
            plugins_map = val['engines'][eng_id]['plugins']
            check(sha(win.read_bytes()) == plugins_map['x86_64/xlua.dll'], f'Win64 DLL mismatch for {eng_id}')
            check(sha(arm64.read_bytes()) == plugins_map['Android/libs/arm64-v8a/libxlua.so'], f'ARM64 .so mismatch for {eng_id}')
            check(sha(x86_64.read_bytes()) == plugins_map['Android/libs/x86_64/libxlua.so'], f'x86_64 .so mismatch for {eng_id}')
            binary_gates.verify_win64_dll(win)
            binary_gates.verify_android_so(arm64, 'arm64')
            binary_gates.verify_android_so(x86_64, 'x86_64')
            binaries[eng_id] = {'win64': win, 'android-arm64': arm64, 'android-x86_64': x86_64}
        return binaries, val['native']

    upm_val = json.loads((source_dist / 'upm/validation.json').read_text('utf8'))
    cross = json.loads((source_dist / 'cross_abi.json').read_text('utf8'))
    check(upm_val['native']['inputs'] == fp, 'source dist native inputs drift')

    binaries = {}
    for eng_id, tag in ENGINES:
        win = source_dist / 'upm' / tag / upm.NAME / upm.PLUGIN
        arm64 = source_dist / cross['engines'][tag]['path']
        x86_64 = source_dist / cross['sysvAmd64'][tag]['path']
        check(sha(win.read_bytes()) == upm_val['native']['dlls'][tag], f'Win64 DLL mismatch for {eng_id}')
        check(sha(arm64.read_bytes()) == cross['engines'][tag]['sha256'], f'ARM64 .so mismatch for {eng_id}')
        check(sha(x86_64.read_bytes()) == cross['sysvAmd64'][tag]['sha256'], f'x86_64 .so mismatch for {eng_id}')
        binaries[eng_id] = {
            'win64': win,
            'android-arm64': arm64,
            'android-x86_64': x86_64,
        }
    return binaries, upm_val['native']


def resolve_binaries_from_plugins_dir(plugins_dir):
    """Load Win64 + Android ARM64/x86_64 binaries from a local build directory (win64/, android-arm64/, android-x86_64/)."""
    root = Path(plugins_dir)
    fp = sources.fingerprint()
    win_stamp_path = root / 'win64/build.json'
    check(win_stamp_path.is_file(), f'missing required build provenance: {win_stamp_path}')
    win_stamp = json.loads(win_stamp_path.read_text('utf8'))
    check(win_stamp.get('inputs') == fp, 'plugins_dir Win64 native inputs drift')
    check(isinstance(win_stamp.get('dlls'), dict), 'plugins_dir Win64 build.json missing dlls map')

    android_stamps = {}
    for sub in ('android-arm64', 'android-x86_64'):
        stamp_path = root / sub / 'build.json'
        check(stamp_path.is_file(), f'missing required Android build provenance: {stamp_path}')
        astamp = json.loads(stamp_path.read_text('utf8'))
        check(astamp.get('inputs') == fp, f'plugins_dir {sub} native inputs drift')
        check(isinstance(astamp.get('sos'), dict), f'plugins_dir {sub} build.json missing sos map')
        android_stamps[sub] = astamp

    binaries = {}
    for eng_id, tag in ENGINES:
        win = root / 'win64' / tag / 'xlua.dll'
        arm64 = root / 'android-arm64' / tag / 'libxlua.so'
        x86_64 = root / 'android-x86_64' / tag / 'libxlua.so'
        check(win.is_file(), f'missing Win64 DLL for {eng_id} ({tag}): {win}')
        check(arm64.is_file(), f'missing Android arm64 .so for {eng_id} ({tag}): {arm64}')
        check(x86_64.is_file(), f'missing Android x86_64 .so for {eng_id} ({tag}): {x86_64}')
        check(tag in win_stamp['dlls'] and sha(win.read_bytes()) == win_stamp['dlls'][tag],
              f'Win64 DLL provenance mismatch for {eng_id} ({tag})')
        check(tag in android_stamps['android-arm64']['sos'] and
              sha(arm64.read_bytes()) == android_stamps['android-arm64']['sos'][tag],
              f'Android arm64 .so provenance mismatch for {eng_id} ({tag})')
        check(tag in android_stamps['android-x86_64']['sos'] and
              sha(x86_64.read_bytes()) == android_stamps['android-x86_64']['sos'][tag],
              f'Android x86_64 .so provenance mismatch for {eng_id} ({tag})')
        binary_gates.verify_win64_dll(win)
        binary_gates.verify_android_so(arm64, 'arm64')
        binary_gates.verify_android_so(x86_64, 'x86_64')
        binaries[eng_id] = {
            'win64': win,
            'android-arm64': arm64,
            'android-x86_64': x86_64,
        }
    return binaries, win_stamp


def stage_managed_tree(dst_dir):
    """Assemble live HEAD managed Runtime/Editor/asmdef/Guard/License files into dst_dir (no prebuilt plugins needed)."""
    dst = Path(dst_dir)
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    prov = load_upstream_provenance()
    with scratch() as tmp:
        stage = Path(tmp)
        dummy_vm = stage / 'dummy_xlua.dll'
        dummy_vm.write_bytes(b'MZ')
        package.assemble(stage / 'tree', dummy_vm)
        assets = stage / 'tree/Assets'
        for p in sorted(assets.rglob('*')):
            if not p.is_file():
                continue
            rel = p.relative_to(assets).as_posix()
            dest = upm.map_path(rel)
            if not dest or dest.startswith('Runtime/Plugins/'):
                continue
            if dest.endswith('.meta'):
                continue
            _put_lf(dst / dest, p.read_bytes())

        check(UI_EDITOR_DIR.is_dir(), 'missing upm/Editor directory')
        ui_files = sorted(UI_EDITOR_DIR.glob('*.cs'))
        check(len(ui_files) >= 4, 'missing unified Editor UI scripts')
        for cs in ui_files:
            _put_lf(dst / 'Editor/XZLua' / cs.name, cs.read_bytes())

        _put_lf(dst / 'Runtime' / (upm.RUNTIME + '.asmdef'),
                dict(name=upm.RUNTIME, autoReferenced=True))
        _put_lf(dst / 'Runtime/SignatureLoader' / (upm.SIGNATURE_LOADER + '.asmdef'),
                dict(name=upm.SIGNATURE_LOADER, references=[upm.RUNTIME], autoReferenced=True))
        _put_lf(dst / 'Editor' / (upm.EDITOR + '.asmdef'),
                dict(name=upm.EDITOR, includePlatforms=['Editor'], references=[upm.RUNTIME], autoReferenced=True))

        _put_lf(dst / 'LICENSE.md', (assets / 'XLua/LICENSE.txt').read_bytes())
        notices = [
            '# Third party notices',
            '## Tencent xLua (' + prov['xlua']['version'] + ', commit ' + prov['xlua']['commit'] + ')',
            'See LICENSE.md.',
            '## Lua (' + prov['lua']['version'] + ')',
            (assets / 'XLua/Lua-License.txt').read_text('utf8'),
            '## Code Philosophy ZLua (' + prov['zlua']['version'] + ', commit ' + prov['zlua']['commit'] + ')',
            (assets / 'XLua/Src/XZLua/ZLua-License.txt').read_text('utf8'),
            '## ZLuaVM (commit ' + prov['zluavm']['commit'] + ')',
            (assets / 'XLua/ZLuaVM-License.txt').read_text('utf8'),
        ]
        _put_lf(dst / 'Third Party Notices.md', '\n\n'.join(notices) + '\n')
    return dst


def _is_managed_source_rel(rel):
    if rel == 'package.json' or rel.endswith('.meta'):
        return False
    if rel.startswith('Plugins~/') or rel.startswith('Runtime/Plugins/'):
        return False
    return True


def managed_manifest(pkg_dir):
    """Return {rel_path: sha256} for all managed C#, asmdef, Guard.cpp, and notice files inside pkg_dir."""
    root = Path(pkg_dir)
    out = {}
    for p in sorted(root.rglob('*')):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if _is_managed_source_rel(rel):
            out[rel] = sha(p.read_bytes())
    return out


def verify_managed_sources_match_head(pkg_dir):
    """Fail if any managed Runtime/Editor/Guard/Notice file in pkg_dir drifts from current HEAD sources."""
    pkg = Path(pkg_dir)
    check((pkg / 'package.json').is_file(), f'expected com.funplus.xzlua directory: {pkg}')
    with scratch() as tmp:
        live = stage_managed_tree(Path(tmp) / 'live')
        expected = managed_manifest(live)
    actual = managed_manifest(pkg)
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    changed = sorted(k for k in (set(expected) & set(actual)) if expected[k] != actual[k])
    if missing or extra or changed:
        details = []
        if missing:
            details.append(f'missing({len(missing)}): {missing[:10]}')
        if extra:
            details.append(f'extra({len(extra)}): {extra[:10]}')
        if changed:
            details.append(f'changed({len(changed)}): {changed[:10]}')
        raise ValueError('Managed sources in package drift from HEAD: ' + '; '.join(details))
    return {'ok': True, 'managedFiles': len(actual)}


def sync_managed_sources(pkg_dir, *, write_tarball=True, check_binaries=True):
    """Re-assemble ALL managed Runtime/Editor/asmdef/Guard/Notice files from HEAD into pkg_dir without touching plugins."""
    pkg = Path(pkg_dir)
    check((pkg / 'package.json').is_file(), f'expected com.funplus.xzlua directory: {pkg}')
    with scratch() as tmp:
        live = stage_managed_tree(Path(tmp) / 'live')
        expected = managed_manifest(live)
        actual = managed_manifest(pkg)
        for stale in sorted(set(actual) - set(expected)):
            f = pkg / stale
            if f.is_file():
                f.unlink()
            meta = pkg / (stale + '.meta')
            if meta.is_file():
                meta.unlink()
        for rel in sorted(expected):
            _put_lf(pkg / rel, (live / rel).read_bytes())
    # Clean up any empty directories or orphan .meta files outside Plugins~/ and Runtime/Plugins/
    for m in sorted(pkg.rglob('*.meta')):
        rel = m.relative_to(pkg).as_posix()
        if rel.startswith('Plugins~/') or rel.startswith('Runtime/Plugins/'):
            continue
        if not m.with_suffix('').exists():
            m.unlink()
    _write_package_meta(pkg)
    _cache_plugin_metas(pkg)
    verify_managed_sources_match_head(pkg)
    return refresh_validation(pkg, write_tarball=write_tarball, check_binaries=check_binaries)


def resolve_win64_dlls(pkg_dir=None, plugins_dir=None, *, auto_build_if_native_changed=True):
    """Resolve verified Win64 (bridge, aot, jit) DLL paths with SHA-256 provenance checking.

    Preference order:
      1. Explicit `plugins_dir` (verified against its build.json when present)
      2. Cached local `test/build-<VERSION>/win64` (only if native fingerprint & hashes match HEAD)
      3. Fingerprint-keyed `test/win64-cache/<fp12>` (only if native fingerprint & hashes match HEAD)
      4. Package `Plugins~/{tag}/x86_64/xlua.dll` resolved via `Plugins~/manifest.json` (SHA-256 verified)
      5. On Windows when live native/ edits differ from packaged binaries and `auto_build_if_native_changed=True`,
         compile fresh Win64 DLLs into `test/win64-cache/<fp12>` so tests exercise live native changes.
    """
    from workdirs import TEST_ROOT
    fp = sources.fingerprint()
    tags = tuple(tag for _, tag in ENGINES)

    def _try_build_dir(bdir, *, require_fp_match):
        bdir = Path(bdir)
        stamp_path = bdir / 'build.json'
        if not stamp_path.is_file():
            if not require_fp_match and all((bdir / t / 'xlua.dll').is_file() for t in tags):
                return {t: bdir / t / 'xlua.dll' for t in tags}, 'explicit-dir'
            return None
        stamp = json.loads(stamp_path.read_text('utf8'))
        if require_fp_match and stamp.get('inputs') != fp:
            return None
        dlls = stamp.get('dlls', {})
        resolved = {}
        for t in tags:
            p = bdir / t / 'xlua.dll'
            if not p.is_file() or t not in dlls or sha(p.read_bytes()) != dlls[t]:
                return None
            resolved[t] = p
        return resolved, str(bdir)

    if plugins_dir is not None:
        hit = _try_build_dir(plugins_dir, require_fp_match=False)
        check(hit is not None, f'Invalid or incomplete Win64 plugins_dir: {plugins_dir}')
        return hit[0]

    def _try_pkg_manifest(pdir, *, require_fp_match):
        if pdir is None:
            return None
        pdir = Path(pdir)
        mpath = pdir / 'Plugins~/manifest.json'
        if not mpath.is_file():
            return None
        man = json.loads(mpath.read_text('utf8'))
        if require_fp_match and man.get('nativeInputs') != fp:
            return None
        resolved = {}
        for e in man.get('engines', []):
            tag = e.get('tag')
            if tag not in tags:
                continue
            finfo = next((f for f in e.get('files', []) if f.get('path') == 'x86_64/xlua.dll'), None)
            if finfo is None:
                return None
            p = pdir / 'Plugins~' / tag / 'x86_64/xlua.dll'
            if not p.is_file():
                return None
            check(sha(p.read_bytes()) == finfo['sha256'],
                  f'Win64 DLL SHA-256 mismatch against Plugins~/manifest.json for {tag}: {p}')
            resolved[tag] = p
        if len(resolved) == len(tags):
            return resolved
        return None

    # When an explicit pkg_dir is supplied, honor its Plugins~/ directly (SHA-256 verified against its manifest).
    if pkg_dir is not None:
        hit = _try_pkg_manifest(pkg_dir, require_fp_match=False)
        check(hit is not None, f'Explicit pkg_dir missing valid Win64 Plugins~/manifest.json: {pkg_dir}')
        return hit

    for cand in (TEST_ROOT / f'build-{VERSION}' / 'win64', TEST_ROOT / 'win64-cache' / fp[:12]):
        hit = _try_build_dir(cand, require_fp_match=True)
        if hit is not None:
            return hit[0]

    default_pkg = ROOT / 'dist' / VERSION / NAME

    # Clean checkout fast path (0s compile): published package matches current native fingerprint.
    hit = _try_pkg_manifest(default_pkg, require_fp_match=True)
    if hit is not None:
        return hit

    # Native sources were modified locally relative to published dist: compile into fingerprint cache on Windows.
    if auto_build_if_native_changed and os.name == 'nt':
        cache_dir = TEST_ROOT / 'win64-cache' / fp[:12]
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
        package.plugins(cache_dir)
        hit = _try_build_dir(cache_dir, require_fp_match=True)
        check(hit is not None, f'Failed to populate Win64 fingerprint cache at {cache_dir}')
        return hit[0]

    # Fallback to published package manifest if compilation is disabled.
    hit = _try_pkg_manifest(default_pkg, require_fp_match=False)
    check(hit is not None, f'Could not locate verified Win64 xlua.dlls for tags {tags}')
    return hit


def _meta_content_for_rel(rel, is_dir):
    guid = sha((NAME + '/' + rel).encode())[:32]
    pm = upm.plugin_meta(rel, guid)
    if pm is not None:
        return pm
    if is_dir:
        importer = 'folderAsset: yes\nDefaultImporter'
    else:
        importer = {
            '.asmdef': 'AssemblyDefinitionImporter',
            '.cs': 'MonoImporter',
            '.txt': 'TextScriptImporter',
        }.get(Path(rel).suffix, 'DefaultImporter')
    return f'fileFormatVersion: 2\nguid: {guid}\n{importer}:\n  externalObjects: {{}}\n'


def _write_package_meta(folder):
    """Generate stable GUID .meta files for com.funplus.xzlua (skipping Plugins~/)."""
    bundle_roots = [p for p in sorted(folder.rglob('*.bundle')) if p.is_dir()]
    for p in sorted(folder.rglob('*')):
        if p.suffix == '.meta':
            continue
        if any(part.endswith('~') for part in p.relative_to(folder).parts):
            continue
        if any(p != b and b in p.parents for b in bundle_roots):
            continue
        meta_path = Path(str(p) + '.meta')
        if meta_path.is_file():
            continue
        rel = p.relative_to(folder).as_posix()
        _put_lf(meta_path, _meta_content_for_rel(rel, p.is_dir()))

    guids = set()
    for p in folder.rglob('*.meta'):
        check(not any(part.endswith('~') for part in p.relative_to(folder).parts),
              'unexpected .meta inside ~ folder: ' + str(p))
        check(p.with_suffix('').exists(), 'orphaned metadata ' + str(p))
        match = re.search(r'^guid: ([0-9a-f]{32})$', p.read_text('utf-8-sig'), re.M)
        check(match and match[1] not in guids, 'duplicate or invalid GUID ' + str(p))
        guids.add(match[1])
    for p in (folder / 'Editor').rglob('*.cs.meta'):
        for g in re.findall(r'guid: ([0-9a-f]{32})', p.read_text('utf-8-sig')):
            check(g in guids, 'unresolved template reference ' + str(p))


def _ensure_meta_templates_for_rel(pkg, rel_path):
    """Ensure Plugins~/meta/<rel_path>.meta.tpl AND all parent folder .meta.tpl templates exist."""
    meta_cache = pkg / 'Plugins~/meta'
    parts = rel_path.split('/')
    for i in range(1, len(parts)):
        parent_rel = '/'.join(parts[:i])
        tpl = meta_cache / (parent_rel + '.meta.tpl')
        if not tpl.is_file():
            active_meta = pkg / 'Runtime/Plugins' / (parent_rel + '.meta')
            if active_meta.is_file():
                _put_lf(tpl, active_meta.read_bytes())
            else:
                _put_lf(tpl, _meta_content_for_rel('Runtime/Plugins/' + parent_rel, is_dir=True))

    leaf_tpl = meta_cache / (rel_path + '.meta.tpl')
    active_leaf_meta = pkg / 'Runtime/Plugins' / (rel_path + '.meta')
    if active_leaf_meta.is_file():
        _put_lf(leaf_tpl, active_leaf_meta.read_bytes())
    elif not leaf_tpl.is_file():
        _put_lf(leaf_tpl, _meta_content_for_rel('Runtime/Plugins/' + rel_path, is_dir=rel_path.endswith('.bundle')))


def _cache_plugin_metas(pkg):
    """Mirror deterministic Runtime/Plugins/**/*.meta AND non-default engine plugin metas into Plugins~/meta/."""
    active_root = pkg / 'Runtime/Plugins'
    meta_cache = pkg / 'Plugins~/meta'
    if meta_cache.exists():
        shutil.rmtree(meta_cache)
    for m in sorted(active_root.rglob('*.meta')):
        rel = m.relative_to(active_root).as_posix() + '.tpl'
        _put_lf(meta_cache / rel, m.read_bytes())
    pm_path = pkg / 'Plugins~/manifest.json'
    if pm_path.is_file():
        pm = json.loads(pm_path.read_text('utf8'))
        for e in pm.get('engines', []):
            for pf in e.get('files', []):
                _ensure_meta_templates_for_rel(pkg, pf['path'])


def build(out_dir, *, version=VERSION, source_dist=None, plugins_dir=None):
    """Build dist/<version>/com.funplus.xzlua, tarball, and validation.json."""
    check(re.fullmatch(r'\d+\.\d+\.\d+', version), 'expected semver X.Y.Z')
    out_dir = Path(out_dir)
    pkg = out_dir / NAME
    check(not pkg.exists(), f'destination already exists: {pkg}')

    prov = load_upstream_provenance()
    meta_by_engine = engine_metadata(prov)
    if plugins_dir is not None:
        binaries, native_info = resolve_binaries_from_plugins_dir(plugins_dir)
    else:
        binaries, native_info = resolve_binaries_from_dist(source_dist or (ROOT / 'dist' / version))

    default_bins = binaries[DEFAULT_ENGINE]
    with scratch() as tmp:
        stage = Path(tmp)
        package.assemble(stage / 'tree', default_bins['win64'])
        assets = stage / 'tree/Assets'
        for p in sorted(assets.rglob('*')):
            if not p.is_file():
                continue
            rel = p.relative_to(assets).as_posix()
            dest = upm.map_path(rel)
            if not dest:
                continue
            raw = p.read_bytes()
            if dest == upm.PLUGIN + '.meta':
                raw = re.sub(rb'(    (?:Linux64|OSXIntel64):\r?\n      enabled: )1', rb'\g<1>0', raw)
            _put_lf(pkg / dest, raw)

        # Attach default engine (E1) Android plugins into Runtime/Plugins/
        upm.attach_plugins(pkg, {
            'android-arm64': default_bins['android-arm64'],
            'android-x86_64': default_bins['android-x86_64'],
        })
        _apply_posix_exec_mode(pkg / 'Runtime/Plugins')

        # Add unified Editor Settings / Switcher / UI / Scanner scripts
        check(UI_EDITOR_DIR.is_dir(), 'missing upm/Editor directory')
        ui_files = sorted(UI_EDITOR_DIR.glob('*.cs'))
        check(len(ui_files) >= 4, 'missing unified Editor UI scripts')
        for cs in ui_files:
            _put_lf(pkg / 'Editor/XZLua' / cs.name, cs.read_bytes())

        # Assembly definitions
        _put_lf(pkg / 'Runtime' / (upm.RUNTIME + '.asmdef'),
                dict(name=upm.RUNTIME, autoReferenced=True))
        _put_lf(pkg / 'Runtime/SignatureLoader' / (upm.SIGNATURE_LOADER + '.asmdef'),
                dict(name=upm.SIGNATURE_LOADER, references=[upm.RUNTIME], autoReferenced=True))
        _put_lf(pkg / 'Editor' / (upm.EDITOR + '.asmdef'),
                dict(name=upm.EDITOR, includePlatforms=['Editor'], references=[upm.RUNTIME], autoReferenced=True))

        # Licenses & notices
        _put_lf(pkg / 'LICENSE.md', (assets / 'XLua/LICENSE.txt').read_bytes())
        notices = [
            '# Third party notices',
            '## Tencent xLua (' + prov['xlua']['version'] + ', commit ' + prov['xlua']['commit'] + ')',
            'See LICENSE.md.',
            '## Lua (' + prov['lua']['version'] + ')',
            (assets / 'XLua/Lua-License.txt').read_text('utf8'),
            '## Code Philosophy ZLua (' + prov['zlua']['version'] + ', commit ' + prov['zlua']['commit'] + ')',
            (assets / 'XLua/Src/XZLua/ZLua-License.txt').read_text('utf8'),
            '## ZLuaVM (commit ' + prov['zluavm']['commit'] + ')',
            (assets / 'XLua/ZLuaVM-License.txt').read_text('utf8'),
        ]
        _put_lf(pkg / 'Third Party Notices.md', '\n\n'.join(notices) + '\n')

    # Populate Plugins~/ with all 3 engines (D+, E1, E2) and flat JsonUtility manifest
    plugins_cache = pkg / 'Plugins~'
    manifest_engines = []
    pkg_engines = {}
    for eng_id, tag in ENGINES:
        info = dict(meta_by_engine[eng_id])
        files_list = []
        for plat_key, plat_label, rel_path in PLATFORM_FILES:
            src = binaries[eng_id][plat_key]
            dst = plugins_cache / tag / rel_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            _apply_posix_exec_mode(dst)
            raw = dst.read_bytes()
            files_list.append(dict(
                path=rel_path,
                platform=plat_label,
                bytes=len(raw),
                sha256=sha(raw),
            ))
        info['files'] = files_list
        manifest_engines.append(info)

        ref_zlua = dict(
            version=info['zluaVersion'],
            commit=info['zluaCommit'],
            repo=info['zluaRepo'],
            usage=info['zluaUsage'],
        )
        if info['zluavmCommit']:
            ref_zlua['zluavmCommit'] = info['zluavmCommit']
            ref_zlua['zluavmRepo'] = info['zluavmRepo']
        pkg_engines[eng_id] = dict(
            tag=tag,
            displayName=info['displayName'],
            summary=info['summary'],
            inlineVectors=info['inlineVectors'],
            jit=info['jit'],
            platforms=info['platforms'],
            blockedPlatforms=info['blockedPlatforms'],
            compatibleXLua=dict(
                version=info['xluaVersion'],
                commit=info['xluaCommit'],
                repo=info['xluaRepo'],
            ),
            referenceZLua=ref_zlua,
            luaCore=info['luaVersion'],
            plugins={f['path']: f['sha256'] for f in files_list},
        )

    plugins_manifest = dict(
        packageName=NAME,
        packageVersion=version,
        protocol=upm.PROTOCOL,
        defaultEngine=DEFAULT_ENGINE,
        nativeInputs=native_info['inputs'],
        engines=manifest_engines,
    )
    _put_lf(plugins_cache / 'manifest.json', plugins_manifest)

    package_json = dict(
        name=NAME,
        version=version,
        unity='2022.3',
        displayName='XZLua',
        description=(
            'Unified xLua-compatible Lua runtime for Unity with UI-switchable '
            'D+ (Bridge), E1 (ZLuaVM AOT), and E2 (ZLuaVM JIT) engines across '
            'Windows, macOS, Linux, Android, iOS, and PS5.'
        ),
        dependencies={'com.unity.modules.jsonserialize': '1.0.0'},
        xzlua=dict(
            protocol=upm.PROTOCOL,
            defaultEngine=DEFAULT_ENGINE,
            nativeInputs=native_info['inputs'],
            upstream=prov,
            engines=pkg_engines,
        ),
    )
    _put_lf(pkg / 'package.json', package_json)

    _write_package_meta(pkg)
    _cache_plugin_metas(pkg)

    # Create tarball and validation manifest
    tarball = out_dir / f'{NAME}-{version}.tgz'
    upm.archive(pkg, tarball)

    verify(pkg, tarball=tarball)

    validation = dict(
        format='upm-unified',
        name=NAME,
        version=version,
        protocol=upm.PROTOCOL,
        defaultEngine=DEFAULT_ENGINE,
        folder=NAME,
        archive=tarball.name,
        sha256=sha(tarball.read_bytes()),
        content=upm.digest(upm.manifest(pkg)),
        native=native_info,
        upstream=prov,
        engines={
            eng_id: dict(
                tag=tag,
                compatibleXLua=pkg_engines[eng_id]['compatibleXLua'],
                referenceZLua=pkg_engines[eng_id]['referenceZLua'],
                plugins=pkg_engines[eng_id]['plugins'],
            )
            for eng_id, tag in ENGINES
        },
    )
    _put_lf(out_dir / 'validation.json', validation)
    return validation


def refresh_validation(pkg_dir, *, write_tarball=True, check_binaries=True):
    """Recompute validation.json (and optional .tgz) next to com.funplus.xzlua after overlays."""
    pkg = Path(pkg_dir)
    out_dir = pkg.parent
    cfg = verify(pkg, check_binaries=check_binaries)
    val_path = out_dir / 'validation.json'
    prev = json.loads(val_path.read_text('utf8')) if val_path.is_file() else {}
    tarball = out_dir / f"{cfg['name']}-{cfg['version']}.tgz"
    if write_tarball:
        if tarball.exists():
            tarball.unlink()
        upm.archive(pkg, tarball)
        verify(pkg, tarball=tarball, check_binaries=check_binaries)
        tarball_sha = sha(tarball.read_bytes())
    else:
        tarball_sha = ''
        if tarball.is_file():
            verify(pkg, tarball=tarball, check_binaries=check_binaries)
            tarball_sha = sha(tarball.read_bytes())

    # Authoritatively derive native metadata from verified package.json (never leave empty or stale).
    native_meta = dict(
        inputs=cfg['xzlua']['nativeInputs'],
        dlls={tag: cfg['xzlua']['engines'][eng_id]['plugins']['x86_64/xlua.dll'] for eng_id, tag in ENGINES},
    )
    if prev.get('native') and prev['native'].get('inputs'):
        check(prev['native']['inputs'] == native_meta['inputs'],
              f'validation.json native.inputs drift: {prev["native"]["inputs"]} != {native_meta["inputs"]}')

    val = dict(
        format='upm-unified',
        name=cfg['name'],
        version=cfg['version'],
        protocol=cfg['xzlua']['protocol'],
        defaultEngine=cfg['xzlua']['defaultEngine'],
        folder=cfg['name'],
        archive=tarball.name,
        sha256=tarball_sha,
        content=upm.digest(upm.manifest(pkg)),
        native=native_meta,
        upstream=cfg['xzlua']['upstream'],
        engines={
            eng_id: dict(
                tag=cfg['xzlua']['engines'][eng_id]['tag'],
                compatibleXLua=cfg['xzlua']['engines'][eng_id]['compatibleXLua'],
                referenceZLua=cfg['xzlua']['engines'][eng_id]['referenceZLua'],
                plugins=cfg['xzlua']['engines'][eng_id]['plugins'],
            )
            for eng_id, _ in ENGINES
        },
    )
    _put_lf(val_path, val)
    return val


def sync_editor(pkg_dir):
    """Sync upm/Editor/*.cs into an existing multi-platform com.funplus.xzlua without disturbing prebuilt plugins."""
    pkg = Path(pkg_dir)
    check((pkg / 'package.json').is_file(), 'expected com.funplus.xzlua package directory')
    ui_files = sorted(UI_EDITOR_DIR.glob('*.cs'))
    check(len(ui_files) >= 4, 'missing unified Editor UI scripts')
    keep = {p.name for p in ui_files} | {p.name for p in (ROOT / 'runtime/Editor').glob('*.cs')}
    editor_dir = pkg / 'Editor/XZLua'
    if editor_dir.is_dir():
        for existing in list(editor_dir.glob('*.cs')):
            if existing.name not in keep:
                existing.unlink()
                meta = Path(str(existing) + '.meta')
                if meta.is_file():
                    meta.unlink()
        for orphan_meta in list(editor_dir.glob('*.cs.meta')):
            if not orphan_meta.with_suffix('').is_file():
                orphan_meta.unlink()
    for cs in ui_files:
        _put_lf(editor_dir / cs.name, cs.read_bytes())
    _write_package_meta(pkg)
    _cache_plugin_metas(pkg)
    return refresh_validation(pkg, write_tarball=True)


def overlay(pkg_dir, engine_id, target, binary_path, *, update_validation=False, check_binaries=True):
    """Overlay an extra platform binary (ios-arm64 / macos-universal / linux-x86_64 / ps5) into one engine."""
    pkg = Path(pkg_dir)
    check(target in EXTRA_TARGET_REL, 'unsupported overlay target: ' + target)
    check(not (engine_id == 'E2' and target in ('ios-arm64', 'ps5')),
          f'W^X prohibits E2 (JIT) binary on {target}')
    manifest_path = pkg / 'Plugins~/manifest.json'
    manifest = json.loads(manifest_path.read_text('utf8'))
    entry = next((e for e in manifest['engines'] if e['id'] == engine_id), None)
    check(entry is not None, 'unknown engine: ' + engine_id)
    pkg_json_path = pkg / 'package.json'
    pkg_cfg = json.loads(pkg_json_path.read_text('utf8'))

    plat_label, rel_path = EXTRA_TARGET_REL[target]
    src = Path(binary_path)
    if target == 'macos-universal':
        check(src.is_dir() and src.name.endswith('.bundle'), 'macos-universal overlay requires a .bundle directory')
    else:
        check(src.is_file(), 'missing overlay binary file: ' + str(src))

    # Gate BEFORE mutating anything on disk (fail-closed!).
    if check_binaries:
        _check_binary_compliance(src, rel_path, pkg_cfg['version'])

    dst = pkg / 'Plugins~' / entry['tag'] / rel_path
    if src.is_dir():
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns('.DS_Store', 'Thumbs.db', '*.meta'))
        for text_child in dst.rglob('*'):
            if text_child.is_file() and _is_text_path(text_child):
                _put_lf(text_child, text_child.read_bytes())
        _apply_posix_exec_mode(dst)
        digest = upm.digest(upm.manifest(dst))
        size = sum(p.stat().st_size for p in dst.rglob('*') if p.is_file())
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        _apply_posix_exec_mode(dst)
        digest = sha(dst.read_bytes())
        size = dst.stat().st_size

    entry['files'] = [f for f in entry['files'] if f['path'] != rel_path]
    entry['files'].append(dict(path=rel_path, platform=plat_label, bytes=size, sha256=digest))
    _put_lf(manifest_path, manifest)

    # Keep package.json plugin fingerprints synchronized with Plugins~/manifest.json
    pkg_cfg['xzlua']['engines'][engine_id]['plugins'][rel_path] = digest
    _put_lf(pkg_json_path, pkg_cfg)

    # Also update active Runtime/Plugins if overlaying the default engine
    if engine_id == manifest['defaultEngine']:
        active_dst = pkg / 'Runtime/Plugins' / rel_path
        if src.is_dir():
            if active_dst.exists():
                shutil.rmtree(active_dst)
            shutil.copytree(dst, active_dst, ignore=shutil.ignore_patterns('.DS_Store', 'Thumbs.db', '*.meta'))
        else:
            active_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dst, active_dst)
        _apply_posix_exec_mode(active_dst)
        _write_package_meta(pkg)

    # Always cache deterministic .meta.tpl templates even when overlaying a non-default engine!
    _ensure_meta_templates_for_rel(pkg, rel_path)
    if engine_id == manifest['defaultEngine']:
        _cache_plugin_metas(pkg)

    if update_validation:
        refresh_validation(pkg, write_tarball=True, check_binaries=check_binaries)
    return dict(engine=engine_id, target=target, path=rel_path, sha256=digest, bytes=size)


def _check_binary_compliance(path, rel_path, expected_version):
    if rel_path == 'x86_64/xlua.dll':
        binary_gates.verify_win64_dll(path)
    elif rel_path == 'Android/libs/arm64-v8a/libxlua.so':
        binary_gates.verify_android_so(path, 'arm64')
    elif rel_path == 'Android/libs/x86_64/libxlua.so':
        binary_gates.verify_android_so(path, 'x86_64')
    elif rel_path == 'Linux/x86_64/libxlua.so':
        binary_gates.verify_linux_so(path, max_glibc=(2, 28), max_glibcxx=(3, 4, 25), max_cxxabi=(1, 3, 11))
    elif rel_path == 'iOS/libxlua.a':
        binary_gates.verify_ios_archive(path)
    elif rel_path == 'PS5/libxlua.a':
        binary_gates.verify_ps5_archive(path)
    elif rel_path == 'macOS/xlua.bundle':
        binary_gates.verify_macos_bundle(path, expected_version=expected_version)


def _discover_plugin_entries(root):
    """Discover actual plugin entries under a plugins tree (treating *.bundle dirs as atomic entries)."""
    root = Path(root)
    entries = set()
    if not root.is_dir():
        return entries
    bundle_dirs = [p for p in root.rglob('*.bundle') if p.is_dir()]
    for b in bundle_dirs:
        entries.add(b.relative_to(root).as_posix())
    for p in root.rglob('*'):
        if not p.is_file() or p.suffix == '.meta':
            continue
        if any(b in p.parents for b in bundle_dirs):
            continue
        entries.add(p.relative_to(root).as_posix())
    return entries


def verify(pkg_dir, *, tarball=None, check_binaries=True):
    """Verify structural, cryptographic, LF-normal, metadata, and binary compliance of com.funplus.xzlua."""
    pkg = Path(pkg_dir)
    cfg = json.loads((pkg / 'package.json').read_text('utf-8-sig'))
    check(cfg['name'] == NAME, 'unexpected package name: ' + str(cfg.get('name')))
    xz = cfg['xzlua']
    check(xz['protocol'] == upm.PROTOCOL, 'unexpected protocol')
    check(xz['defaultEngine'] == DEFAULT_ENGINE, 'unexpected defaultEngine')
    check(list(xz['engines'].keys()) == ['D+', 'E1', 'E2'], 'expected exact 3 engines D+, E1, E2')
    check(bool(re.fullmatch(r'[0-9a-f]{64}', xz.get('nativeInputs') or '')),
          'missing or invalid 64-hex nativeInputs in package.json')

    # Verify LF-only line endings on all text assets (skipping binary plists/bytecode).
    for p in sorted(pkg.rglob('*')):
        if p.is_file() and _is_text_path(p):
            raw = p.read_bytes()
            if not _is_binary_payload(raw):
                check(b'\r\n' not in raw, f'CRLF found in package text file: {p.relative_to(pkg).as_posix()}')

    # Verify non-orphan .meta files and GUID uniqueness across package.
    guids = set()
    for m in pkg.rglob('*.meta'):
        check(not any(part.endswith('~') for part in m.relative_to(pkg).parts),
              'unexpected .meta inside ~ folder: ' + str(m))
        check(m.with_suffix('').exists(), 'orphaned .meta file: ' + str(m))
        match = re.search(r'^guid: ([0-9a-f]{32})$', m.read_text('utf-8-sig'), re.M)
        check(match and match[1] not in guids, 'duplicate or invalid GUID: ' + str(m))
        guids.add(match[1])

    # Verify upstream version + commit IDs exist on every engine
    for eng_id, tag in ENGINES:
        e = xz['engines'][eng_id]
        check(e['tag'] == tag, f'tag mismatch for {eng_id}')
        check(len(e['compatibleXLua']['commit']) == 40, f'missing xLua commit for {eng_id}')
        check(len(e['referenceZLua']['commit']) == 40, f'missing ZLua commit for {eng_id}')
        if eng_id in ('E1', 'E2'):
            check(len(e['referenceZLua'].get('zluavmCommit', '')) == 40, f'missing ZLuaVM commit for {eng_id}')

    # Verify Plugins~/manifest.json cross-matches package.json
    pm = json.loads((pkg / 'Plugins~/manifest.json').read_text('utf8'))
    check(pm.get('packageName') == cfg['name'], 'manifest packageName mismatch')
    check(pm.get('packageVersion') == cfg['version'], 'manifest packageVersion mismatch')
    check(pm.get('defaultEngine') == xz['defaultEngine'], 'manifest defaultEngine mismatch')
    check(pm.get('nativeInputs') == xz.get('nativeInputs'), 'manifest nativeInputs mismatch')
    check([e['id'] for e in pm['engines']] == ['D+', 'E1', 'E2'], 'manifest engine list mismatch')
    check(not list((pkg / 'Plugins~').rglob('*.meta')), 'Plugins~/ must not contain .meta files')

    # Only 1 Win64 xlua.dll may exist outside Plugins~/
    active_dlls = [p for p in pkg.rglob('*.dll') if 'Plugins~' not in p.parts]
    check(len(active_dlls) == 1 and active_dlls[0] == pkg / upm.PLUGIN, 'expected exactly one active Win64 xlua.dll')

    def entry_hash(p):
        if p.is_dir():
            return upm.digest(upm.manifest(p))
        check(p.is_file(), f'missing plugin {p}')
        return sha(p.read_bytes())

    meta_cache = pkg / 'Plugins~/meta'
    for e in pm['engines']:
        eng_id = e['id']
        pkg_eng = xz['engines'][eng_id]
        check(e['platforms'] == pkg_eng['platforms'], f'platforms mismatch between manifest and package.json for {eng_id}')
        check(e['jit'] == pkg_eng['jit'], f'jit flag mismatch for {eng_id}')
        manifest_map = {pf['path']: pf['sha256'] for pf in e['files']}
        check(manifest_map == pkg_eng['plugins'], f'plugins sha256 mismatch between manifest and package.json for {eng_id}')

        # Exact disk-vs-manifest parity prevents untracked binaries (including W^X bypass on disk!).
        engine_dir = pkg / 'Plugins~' / e['tag']
        disk_entries = _discover_plugin_entries(engine_dir)
        check(disk_entries == set(manifest_map.keys()),
              f'Plugins~/{e["tag"]} disk entries {sorted(disk_entries)} != manifest {sorted(manifest_map.keys())}')

        if e['jit']:
            for rel_path in disk_entries:
                check(not rel_path.startswith(('iOS/', 'PS5/')),
                      f'W^X violation: JIT engine {eng_id} must not bundle {rel_path}')

        for pf in e['files']:
            rel_path = pf['path']
            cached = engine_dir / rel_path
            check(entry_hash(cached) == pf['sha256'], f'hash mismatch {cached}')
            check((meta_cache / (rel_path + '.meta.tpl')).is_file(),
                  f'missing cached meta template for {rel_path}')
            parts = rel_path.split('/')
            for i in range(1, len(parts)):
                parent_tpl = meta_cache / ('/'.join(parts[:i]) + '.meta.tpl')
                check(parent_tpl.is_file(), f'missing parent folder meta template: {parent_tpl}')
            if os.name != 'nt':
                if cached.is_dir():
                    macho = cached / 'Contents/MacOS/xlua'
                    check(bool(macho.stat().st_mode & 0o111), f'missing +x mode on {macho}')
                elif upm.is_executable_member(rel_path):
                    check(bool(cached.stat().st_mode & 0o111), f'missing +x mode on {cached}')
            if check_binaries:
                _check_binary_compliance(cached, rel_path, cfg['version'])
            if eng_id == DEFAULT_ENGINE:
                active = pkg / 'Runtime/Plugins' / rel_path
                check(entry_hash(active) == pf['sha256'],
                      f'active plugin does not match default {DEFAULT_ENGINE}: {active}')
                check(Path(str(active) + '.meta').is_file(), f'missing .meta for {active}')
                check(Path(str(active) + '.meta').read_bytes() == (meta_cache / (rel_path + '.meta.tpl')).read_bytes(),
                      f'active .meta drifted from cached template: {active}.meta')

        if eng_id == DEFAULT_ENGINE:
            active_entries = _discover_plugin_entries(pkg / 'Runtime/Plugins')
            check(active_entries == set(manifest_map.keys()),
                  f'Runtime/Plugins entries {sorted(active_entries)} != default {DEFAULT_ENGINE} {sorted(manifest_map.keys())}')

    # Verify in-DSO IL2CPP exception trampoline source plugin & strict ENABLE_IL2CPP meta
    guard_cpp = pkg / 'Runtime/XZLua/Native/XZLuaIl2CppGuard.cpp'
    guard_meta = pkg / 'Runtime/XZLua/Native/XZLuaIl2CppGuard.cpp.meta'
    check(guard_cpp.is_file(), 'missing Runtime/XZLua/Native/XZLuaIl2CppGuard.cpp')
    check(guard_meta.is_file(), 'missing Runtime/XZLua/Native/XZLuaIl2CppGuard.cpp.meta')
    guard_meta_text = guard_meta.read_text('utf8')
    check('PluginImporter:' in guard_meta_text and 'ENABLE_IL2CPP' in guard_meta_text,
          'XZLuaIl2CppGuard.cpp.meta must use PluginImporter with ENABLE_IL2CPP constraint')
    check('Standalone: Win64\n' in guard_meta_text and 'Standalone: Win\n' not in guard_meta_text and
          'iPhone: iOS\n' in guard_meta_text and 'CPU: ARM64' not in guard_meta_text,
          'XZLuaIl2CppGuard.cpp.meta must enable Win64 (not Win32 x86) and iOS AnyCPU (Simulator-safe)')

    # Verify Editor UI scripts exist
    for name in ('XZLuaSettings.cs', 'XZLuaEngineSwitcher.cs', 'XZLuaSettingsProvider.cs', 'XZLuaLinkScanner.cs'):
        check((pkg / 'Editor/XZLua' / name).is_file(), 'missing Editor UI script: ' + name)
        check((pkg / 'Editor/XZLua' / (name + '.meta')).is_file(), 'missing .meta: ' + name)

    if tarball is not None:
        import tarfile
        tarball = Path(tarball)
        expected = upm.manifest(pkg)
        with tarfile.open(tarball, 'r:gz') as tar:
            for member in tar:
                rel = member.name.removeprefix('package/')
                check(member.name == 'package/' + rel and member.isfile() and rel in expected,
                      'unexpected tarball member: ' + member.name)
                expected_mode = 0o755 if upm.is_executable_member(rel) else 0o644
                check((member.mode & 0o777) == expected_mode,
                      f'tarball permission drift on {rel}: got {oct(member.mode & 0o777)}, expected {oct(expected_mode)}')
                check(sha(tar.extractfile(member).read()) == expected.pop(rel),
                      'tarball content drift: ' + rel)
            check(not expected, 'incomplete tarball')
    return cfg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=ROOT / 'dist' / VERSION)
    parser.add_argument('--version', default=VERSION)
    parser.add_argument('--source-dist', type=Path, default=None)
    parser.add_argument('--plugins-dir', type=Path, default=None,
                        help='build directly from local win64/ + android-arm64/ + android-x86_64/ directory')
    parser.add_argument('--update-validation', action='store_true',
                        help='refresh validation.json and .tgz immediately after --overlay')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--verify', type=Path, default=None, help='verify an existing com.funplus.xzlua directory')
    mode.add_argument('--overlay', nargs=4, metavar=('PKG_DIR', 'ENGINE', 'TARGET', 'BINARY'),
                      help='overlay extra platform plugin into an engine inside com.funplus.xzlua')
    mode.add_argument('--refresh-validation', type=Path, default=None,
                      help='verify and refresh validation.json + tarball for an existing com.funplus.xzlua')
    mode.add_argument('--sync-editor', type=Path, default=None,
                      help='sync upm/Editor/*.cs into an existing multi-platform com.funplus.xzlua')
    mode.add_argument('--sync-managed-sources', type=Path, default=None,
                      help='re-assemble ALL managed Runtime/Editor/Guard/Notice files from HEAD into an existing package')
    mode.add_argument('--verify-managed-sources', type=Path, default=None,
                      help='verify all managed Runtime/Editor/Guard/Notice files in package match current HEAD')
    args = parser.parse_args()
    if args.verify:
        cfg = verify(args.verify)
        print('Verified', cfg['name'], cfg['version'], 'engines=', list(cfg['xzlua']['engines']))
    elif args.overlay:
        res = overlay(*args.overlay, update_validation=args.update_validation)
        print(json.dumps(res, indent=2))
    elif args.sync_editor:
        val = sync_editor(args.sync_editor)
        print(json.dumps(val, indent=2, ensure_ascii=False))
    elif args.sync_managed_sources:
        val = sync_managed_sources(args.sync_managed_sources)
        print(json.dumps(val, indent=2, ensure_ascii=False))
    elif args.verify_managed_sources:
        res = verify_managed_sources_match_head(args.verify_managed_sources)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif args.refresh_validation:
        val = refresh_validation(args.refresh_validation, write_tarball=True)
        print(json.dumps(val, indent=2, ensure_ascii=False))
    else:
        val = build(args.out, version=args.version, source_dist=args.source_dist, plugins_dir=args.plugins_dir)
        print(json.dumps(val, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()

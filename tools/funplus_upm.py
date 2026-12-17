"""Build and verify the unified single-package FunPlus UPM release (com.funplus.xzlua).

Bundles D+ (bridge), E1 (aot, default), and E2 (jit) into one Unity Package at
dist/<version>/com.funplus.xzlua with Project Settings UI switching and full
per-engine upstream xLua / ZLua / ZLuaVM version & Git commit ID metadata.
"""
import argparse
import json
from pathlib import Path
import re
import shutil

from freeze import ROOT, check, sha
import package
import sources
import upm
import upstream
from workdirs import scratch

NAME = 'com.funplus.xzlua'
VERSION = '0.2.14'
DEFAULT_ENGINE = 'E1'
UI_EDITOR_DIR = ROOT / 'upm' / 'Editor'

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
    'ios-arm64': ('iOS ARM64', 'iOS/libxlua.a'),
    'macos-universal': ('macOS Universal2', 'macOS/xlua.bundle'),
    'linux-x86_64': ('Linux x86_64', 'Linux/x86_64/libxlua.so'),
    'ps5': ('PS5 (Prospero)', 'PS5/libxlua.a'),
}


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
            jit=False,
            platforms=['Win64', 'macOS', 'Android', 'iOS', 'PS5'],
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
            summary='ZLuaVM interpreter with bytecode inline caches and inline Vector2/Vector3 values. All-platform W^X safe, 0 B steady-frame alloc, lowest P99 without JIT.',
            inlineVectors=True,
            jit=False,
            platforms=['Win64', 'macOS', 'Android', 'iOS', 'PS5'],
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
            summary='ZLuaVM interpreter + inline caches + native x64/ARM64 JIT compiler for peak numeric Lua throughput. Blocked on iOS / PS5 (W^X).',
            inlineVectors=True,
            jit=True,
            platforms=['Win64', 'macOS', 'Android'],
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
    """Load verified Win64 + Android ARM64/x86_64 binaries for D+/E1/E2 from a verified release dist."""
    source_dist = Path(source_dist)
    upm_val = json.loads((source_dist / 'upm/validation.json').read_text('utf8'))
    cross = json.loads((source_dist / 'cross_abi.json').read_text('utf8'))
    check(upm_val['native']['inputs'] == sources.fingerprint(), 'source dist native inputs drift')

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
        guid = sha((NAME + '/' + rel).encode())[:32]
        pm = upm.plugin_meta(rel, guid)
        if pm is not None:
            upm.put(meta_path, pm)
            continue
        importer = 'folderAsset: yes\nDefaultImporter' if p.is_dir() else {
            '.asmdef': 'AssemblyDefinitionImporter',
            '.cs': 'MonoImporter',
            '.txt': 'TextScriptImporter',
        }.get(p.suffix, 'DefaultImporter')
        upm.put(meta_path, f'fileFormatVersion: 2\nguid: {guid}\n{importer}:\n  externalObjects: {{}}\n')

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


def build(out_dir, *, version=VERSION, source_dist=ROOT / 'dist/0.2.13'):
    """Build dist/<version>/com.funplus.xzlua, tarball, and validation.json."""
    check(re.fullmatch(r'\d+\.\d+\.\d+', version), 'expected semver X.Y.Z')
    out_dir = Path(out_dir)
    pkg = out_dir / NAME
    check(not pkg.exists(), f'destination already exists: {pkg}')

    prov = load_upstream_provenance()
    meta_by_engine = engine_metadata(prov)
    binaries, native_info = resolve_binaries_from_dist(source_dist)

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
            upm.put(pkg / dest, raw)

        # Attach default engine (E1) Android plugins into Runtime/Plugins/
        upm.attach_plugins(pkg, {
            'android-arm64': default_bins['android-arm64'],
            'android-x86_64': default_bins['android-x86_64'],
        })

        # Add unified Editor Settings / Switcher / UI scripts
        check(UI_EDITOR_DIR.is_dir(), 'missing upm/Editor directory')
        ui_files = sorted(UI_EDITOR_DIR.glob('*.cs'))
        check(len(ui_files) >= 3, 'missing unified Editor UI scripts')
        for cs in ui_files:
            upm.put(pkg / 'Editor/XZLua' / cs.name, cs.read_bytes())

        # Assembly definitions
        upm.put(pkg / 'Runtime' / (upm.RUNTIME + '.asmdef'),
                dict(name=upm.RUNTIME, autoReferenced=True))
        upm.put(pkg / 'Runtime/SignatureLoader' / (upm.SIGNATURE_LOADER + '.asmdef'),
                dict(name=upm.SIGNATURE_LOADER, references=[upm.RUNTIME], autoReferenced=True))
        upm.put(pkg / 'Editor' / (upm.EDITOR + '.asmdef'),
                dict(name=upm.EDITOR, includePlatforms=['Editor'], references=[upm.RUNTIME], autoReferenced=True))

        # Licenses & notices
        upm.put(pkg / 'LICENSE.md', (assets / 'XLua/LICENSE.txt').read_bytes())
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
        upm.put(pkg / 'Third Party Notices.md', '\n\n'.join(notices) + '\n')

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
        engines=manifest_engines,
    )
    upm.put(plugins_cache / 'manifest.json', plugins_manifest)

    package_json = dict(
        name=NAME,
        version=version,
        unity='2022.3',
        displayName='XZLua',
        description=(
            'Unified xLua-compatible Lua runtime for Unity with UI-switchable '
            'D+ (Bridge), E1 (ZLuaVM AOT), and E2 (ZLuaVM JIT) engines across '
            'Windows, macOS, Android, iOS, and PS5.'
        ),
        dependencies={'com.unity.modules.jsonserialize': '1.0.0'},
        xzlua=dict(
            protocol=upm.PROTOCOL,
            defaultEngine=DEFAULT_ENGINE,
            upstream=prov,
            engines=pkg_engines,
        ),
    )
    upm.put(pkg / 'package.json', package_json)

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
    upm.put(out_dir / 'validation.json', validation)
    return validation


def _cache_plugin_metas(pkg):
    """Mirror deterministic Runtime/Plugins/**/*.meta into Plugins~/meta/ for clean restore across E2 <-> E1 switches."""
    active_root = pkg / 'Runtime/Plugins'
    meta_cache = pkg / 'Plugins~/meta'
    if meta_cache.exists():
        shutil.rmtree(meta_cache)
    for m in sorted(active_root.rglob('*.meta')):
        rel = m.relative_to(active_root).as_posix() + '.tpl'
        upm.put(meta_cache / rel, m.read_bytes())


def refresh_validation(pkg_dir, *, write_tarball=True):
    """Recompute validation.json (and optional .tgz) next to com.funplus.xzlua after overlays."""
    pkg = Path(pkg_dir)
    out_dir = pkg.parent
    cfg = verify(pkg)
    val_path = out_dir / 'validation.json'
    prev = json.loads(val_path.read_text('utf8')) if val_path.is_file() else {}
    tarball = out_dir / f"{cfg['name']}-{cfg['version']}.tgz"
    if write_tarball:
        if tarball.exists():
            tarball.unlink()
        upm.archive(pkg, tarball)
        verify(pkg, tarball=tarball)
    val = dict(
        format='upm-unified',
        name=cfg['name'],
        version=cfg['version'],
        protocol=cfg['xzlua']['protocol'],
        defaultEngine=cfg['xzlua']['defaultEngine'],
        folder=cfg['name'],
        archive=tarball.name,
        sha256=sha(tarball.read_bytes()) if tarball.is_file() else prev.get('sha256', ''),
        content=upm.digest(upm.manifest(pkg)),
        native=prev.get('native', {}),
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
    upm.put(val_path, val)
    return val


def sync_editor(pkg_dir):
    """Sync upm/Editor/*.cs into an existing multi-platform com.funplus.xzlua without disturbing prebuilt plugins."""
    pkg = Path(pkg_dir)
    check((pkg / 'package.json').is_file(), 'expected com.funplus.xzlua package directory')
    ui_files = sorted(UI_EDITOR_DIR.glob('*.cs'))
    check(len(ui_files) >= 4, 'missing unified Editor UI scripts')
    for cs in ui_files:
        upm.put(pkg / 'Editor/XZLua' / cs.name, cs.read_bytes())
    _write_package_meta(pkg)
    _cache_plugin_metas(pkg)
    return refresh_validation(pkg, write_tarball=True)


def overlay(pkg_dir, engine_id, target, binary_path, *, update_validation=False):
    """Overlay an extra platform binary (ios-arm64 / macos-universal / linux-x86_64 / ps5) into one engine."""
    pkg = Path(pkg_dir)
    check(target in EXTRA_TARGET_REL, 'unsupported overlay target: ' + target)
    check(not (engine_id == 'E2' and target in ('ios-arm64', 'ps5')),
          f'W^X prohibits E2 (JIT) binary on {target}')
    manifest_path = pkg / 'Plugins~/manifest.json'
    manifest = json.loads(manifest_path.read_text('utf8'))
    entry = next((e for e in manifest['engines'] if e['id'] == engine_id), None)
    check(entry is not None, 'unknown engine: ' + engine_id)

    plat_label, rel_path = EXTRA_TARGET_REL[target]
    src = Path(binary_path)
    dst = pkg / 'Plugins~' / entry['tag'] / rel_path
    if src.is_dir():
        check(target == 'macos-universal' and src.name.endswith('.bundle'), 'expected .bundle directory')
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        digest = upm.digest(upm.manifest(dst))
        size = sum(p.stat().st_size for p in dst.rglob('*') if p.is_file())
    else:
        check(src.is_file(), 'missing binary: ' + str(src))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        digest = sha(dst.read_bytes())
        size = dst.stat().st_size

    entry['files'] = [f for f in entry['files'] if f['path'] != rel_path]
    entry['files'].append(dict(path=rel_path, platform=plat_label, bytes=size, sha256=digest))
    upm.put(manifest_path, manifest)

    # Keep package.json plugin fingerprints synchronized with Plugins~/manifest.json
    pkg_json_path = pkg / 'package.json'
    pkg_cfg = json.loads(pkg_json_path.read_text('utf8'))
    pkg_cfg['xzlua']['engines'][engine_id]['plugins'][rel_path] = digest
    upm.put(pkg_json_path, pkg_cfg)

    # Also update active Runtime/Plugins if overlaying the default engine
    if engine_id == manifest['defaultEngine']:
        active_dst = pkg / 'Runtime/Plugins' / rel_path
        if src.is_dir():
            if active_dst.exists():
                shutil.rmtree(active_dst)
            shutil.copytree(src, active_dst)
        else:
            active_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, active_dst)
        _write_package_meta(pkg)
        _cache_plugin_metas(pkg)
    if update_validation:
        refresh_validation(pkg, write_tarball=False)
    return dict(engine=engine_id, target=target, path=rel_path, sha256=digest, bytes=size)


def verify(pkg_dir, *, tarball=None):
    """Verify structural, cryptographic, and metadata integrity of com.funplus.xzlua."""
    pkg = Path(pkg_dir)
    cfg = json.loads((pkg / 'package.json').read_text('utf-8-sig'))
    check(cfg['name'] == NAME, 'unexpected package name: ' + str(cfg.get('name')))
    xz = cfg['xzlua']
    check(xz['protocol'] == upm.PROTOCOL, 'unexpected protocol')
    check(xz['defaultEngine'] == DEFAULT_ENGINE, 'unexpected defaultEngine')
    check(list(xz['engines'].keys()) == ['D+', 'E1', 'E2'], 'expected exact 3 engines D+, E1, E2')

    # Verify upstream version + commit IDs exist on every engine
    for eng_id, tag in ENGINES:
        e = xz['engines'][eng_id]
        check(e['tag'] == tag, f'tag mismatch for {eng_id}')
        check(len(e['compatibleXLua']['commit']) == 40, f'missing xLua commit for {eng_id}')
        check(len(e['referenceZLua']['commit']) == 40, f'missing ZLua commit for {eng_id}')
        if eng_id in ('E1', 'E2'):
            check(len(e['referenceZLua'].get('zluavmCommit', '')) == 40, f'missing ZLuaVM commit for {eng_id}')

    # Verify Plugins~/manifest.json and every cached binary
    pm = json.loads((pkg / 'Plugins~/manifest.json').read_text('utf8'))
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

    for e in pm['engines']:
        for pf in e['files']:
            cached = pkg / 'Plugins~' / e['tag'] / pf['path']
            check(entry_hash(cached) == pf['sha256'], f'hash mismatch {cached}')
            if e['id'] == DEFAULT_ENGINE:
                active = pkg / 'Runtime/Plugins' / pf['path']
                check(entry_hash(active) == pf['sha256'],
                      f'active plugin does not match default {DEFAULT_ENGINE}: {active}')
                check(Path(str(active) + '.meta').is_file(), f'missing .meta for {active}')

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
                check(sha(tar.extractfile(member).read()) == expected.pop(rel),
                      'tarball content drift: ' + rel)
            check(not expected, 'incomplete tarball')
    return cfg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=ROOT / 'dist' / VERSION)
    parser.add_argument('--version', default=VERSION)
    parser.add_argument('--source-dist', type=Path, default=ROOT / 'dist/0.2.13')
    parser.add_argument('--verify', type=Path, default=None, help='verify an existing com.funplus.xzlua directory')
    parser.add_argument('--overlay', nargs=4, metavar=('PKG_DIR', 'ENGINE', 'TARGET', 'BINARY'),
                        help='overlay extra platform plugin into an engine inside com.funplus.xzlua')
    parser.add_argument('--refresh-validation', type=Path, default=None,
                        help='verify and refresh validation.json + tarball for an existing com.funplus.xzlua')
    parser.add_argument('--sync-editor', type=Path, default=None,
                        help='sync upm/Editor/*.cs into an existing multi-platform com.funplus.xzlua')
    args = parser.parse_args()
    if args.verify:
        cfg = verify(args.verify)
        print('Verified', cfg['name'], cfg['version'], 'engines=', list(cfg['xzlua']['engines']))
    elif args.overlay:
        res = overlay(*args.overlay)
        print(json.dumps(res, indent=2))
    elif args.sync_editor:
        val = sync_editor(args.sync_editor)
        print(json.dumps(val, indent=2, ensure_ascii=False))
    elif args.refresh_validation:
        val = refresh_validation(args.refresh_validation, write_tarball=True)
        print(json.dumps(val, indent=2, ensure_ascii=False))
    else:
        val = build(args.out, version=args.version, source_dist=args.source_dist)
        print(json.dumps(val, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()

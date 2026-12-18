"""Export one self-contained xLua-compatible Unity package per engine (multi-platform ready)."""
import argparse
import gzip
import io
import json
from pathlib import Path
import re
import shutil
import tarfile
import patchset

from freeze import ROOT, check, sha
from matrix import CANDIDATES
import package
import upstream
from workdirs import scratch, work_directory

NAME = 'com.xzlua.runtime'
RUNTIME = 'XZLua.Runtime'
SIGNATURE_LOADER = 'XZLua.SignatureLoader'
EDITOR = 'XZLua.Editor'
MODULE = 'Assets/XZLuaGenerated'
PLUGIN = 'Runtime/Plugins/x86_64/xlua.dll'
VERSION = '0.2.27'
PROTOCOL = 2

# Canonical UPM plugin layout and Unity PluginImporter platform filters.
# PS5 binaries are never bundled in public releases (Sony NDA); supply via overlay_plugin.
EXTRA_PLUGINS = {
    'android-arm64': 'Runtime/Plugins/Android/libs/arm64-v8a/libxlua.so',
    'android-x86_64': 'Runtime/Plugins/Android/libs/x86_64/libxlua.so',
    'ios-arm64': 'Runtime/Plugins/iOS/libxlua.a',
    'macos-universal': 'Runtime/Plugins/macOS/xlua.bundle',
    'linux-x86_64': 'Runtime/Plugins/Linux/x86_64/libxlua.so',
    'ps5': 'Runtime/Plugins/PS5/libxlua.a',
}


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, indent=2) + '\n'
    if isinstance(value, str):
        value = value.encode('utf8')
    path.write_bytes(value)


def map_path(asset):
    """One mapping for packaging and independent source verification."""
    if asset.startswith('Plugins/') or asset == 'Plugins.meta':
        return 'Runtime/' + asset
    if asset.startswith('XLua/Resources'):
        return 'Runtime/' + asset[5:]
    if not asset.startswith('XLua/Src/'):
        return None
    key = asset[len('XLua/Src/'):]
    if key in ('SignatureLoader.cs', 'SignatureLoader.cs.meta'):
        return 'Runtime/SignatureLoader/' + key
    if key.startswith('Editor/') or key == 'Editor.meta':
        return key
    if key.startswith('XZLua/Editor/'):
        return 'Editor/XZLua/' + key[len('XZLua/Editor/'):]
    if key == 'XZLua/Editor.meta' or key == 'XZLua/ZLua-License.txt':
        return None
    return 'Runtime/' + key


def plugin_meta(rel, guid):
    """Generate strict per-platform Unity PluginImporter metadata for native plugins."""
    base = (
        f'fileFormatVersion: 2\nguid: {guid}\nPluginImporter:\n'
        '  externalObjects: {}\n'
        '  serializedVersion: 2\n'
        '  iconMap: {}\n'
        '  executionOrder: {}\n'
        '  defineConstraints: []\n'
        '  isPreloaded: 0\n'
        '  isOverridable: 0\n'
        '  isExplicitlyReferenced: 0\n'
        '  validateReferences: 1\n'
        '  platformData:\n'
        '  - first:\n'
        '      Any:\n'
        '    second:\n'
        '      enabled: 0\n'
        '      settings: {}\n'
    )
    if rel == EXTRA_PLUGINS['android-arm64']:
        body = (
            '  - first:\n'
            '      Android: Android\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: ARM64\n'
        )
    elif rel == EXTRA_PLUGINS['android-x86_64']:
        body = (
            '  - first:\n'
            '      Android: Android\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: x86_64\n'
        )
    elif rel == EXTRA_PLUGINS['ios-arm64']:
        body = (
            '  - first:\n'
            '      iPhone: iOS\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        AddToEmbeddedBinaries: false\n'
            '        CPU: ARM64\n'
            '        CompileFlags:\n'
            '        FrameworkDependencies:\n'
        )
    elif rel == EXTRA_PLUGINS['macos-universal']:
        body = (
            '  - first:\n'
            '      Editor: Editor\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: AnyCPU\n'
            '        DefaultValueInitialized: true\n'
            '        OS: OSX\n'
            '  - first:\n'
            '      Standalone: OSXUniversal\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: AnyCPU\n'
        )
    elif rel == EXTRA_PLUGINS['linux-x86_64']:
        body = (
            '  - first:\n'
            '      Editor: Editor\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: x86_64\n'
            '        DefaultValueInitialized: true\n'
            '        OS: Linux\n'
            '  - first:\n'
            '      Standalone: Linux64\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: x86_64\n'
        )
    elif rel == EXTRA_PLUGINS['ps5']:
        body = (
            '  - first:\n'
            '      PS5: PS5\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: AnyCPU\n'
        )
    elif rel == 'Runtime/XZLua/Native/XZLuaIl2CppGuard.cpp':
        guard_base = base.replace(
            '  defineConstraints: []\n',
            '  defineConstraints:\n  - ENABLE_IL2CPP\n',
            1,
        )
        guard_body = (
            '  - first:\n'
            '      Android: Android\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: AnyCPU\n'
            '  - first:\n'
            '      Editor: Editor\n'
            '    second:\n'
            '      enabled: 0\n'
            '      settings:\n'
            '        DefaultValueInitialized: true\n'
            '  - first:\n'
            '      Standalone: Linux64\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: x86_64\n'
            '  - first:\n'
            '      Standalone: OSXUniversal\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: AnyCPU\n'
            '  - first:\n'
            '      Standalone: Win64\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: x86_64\n'
            '  - first:\n'
            '      iPhone: iOS\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        AddToEmbeddedBinaries: false\n'
            '        CPU: AnyCPU\n'
            '        CompileFlags:\n'
            '        FrameworkDependencies:\n'
            '  - first:\n'
            '      PS5: PS5\n'
            '    second:\n'
            '      enabled: 1\n'
            '      settings:\n'
            '        CPU: AnyCPU\n'
        )
        return guard_base + guard_body + '  userData:\n  assetBundleName:\n  assetBundleVariant:\n'
    else:
        return None
    return base + body + '  userData:\n  assetBundleName:\n  assetBundleVariant:\n'


def metadata(folder):
    # Keep upstream .meta (including MonoImporter.defaultReferences). Give
    # additions a stable identity independent of engine, version or absolute path.
    bundle_roots = [p for p in sorted(folder.rglob('*.bundle')) if p.is_dir()]
    for p in sorted(folder.rglob('*')):
        if p.suffix == '.meta':
            continue
        # Unity ignores folders ending in '~' (e.g. Plugins~); never emit .meta inside them.
        if any(part.endswith('~') for part in p.relative_to(folder).parts):
            continue
        # Files inside a macOS .bundle are part of the bundle asset, not separate Unity assets.
        if any(p != b and b in p.parents for b in bundle_roots):
            continue
        path = Path(str(p)+'.meta')
        if path.is_file():
            continue
        rel = p.relative_to(folder).as_posix()
        guid = sha((NAME + '/' + rel).encode())[:32]
        pm = plugin_meta(rel, guid)
        if pm is not None:
            put(path, pm)
            continue
        importer = 'folderAsset: yes\nDefaultImporter' if p.is_dir() else {
            '.asmdef':'AssemblyDefinitionImporter', '.cs':'MonoImporter', '.txt':'TextScriptImporter',
        }.get(p.suffix,'DefaultImporter')
        put(path, f'fileFormatVersion: 2\nguid: {guid}\n{importer}:\n  externalObjects: {{}}\n')
    guids=set()
    for p in folder.rglob('*.meta'):
        check(p.with_suffix('').exists(), 'orphaned metadata '+str(p))
        guid=re.search(r'^guid: ([0-9a-f]{32})$', p.read_text('utf-8-sig'),re.M)
        check(guid and guid[1] not in guids, 'duplicate or invalid GUID '+str(p))
        guids.add(guid[1])
    for p in (folder/'Editor').rglob('*.cs.meta'):
        for guid in re.findall(r'guid: ([0-9a-f]{32})',p.read_text('utf-8-sig')):
            check(guid in guids, 'unresolved template reference '+str(p))


def attach_plugins(folder, extra_plugins):
    """Copy platform native plugins into canonical UPM Runtime/Plugins paths."""
    if not extra_plugins:
        return {}
    attached = {}
    for target, src in sorted(extra_plugins.items()):
        check(target in EXTRA_PLUGINS, 'unknown UPM plugin target: '+target)
        src = Path(src)
        dest = folder/EXTRA_PLUGINS[target]
        if src.is_dir():
            check(target == 'macos-universal' and src.name.endswith('.bundle'),
                  'directory plugin only supported for macOS .bundle')
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(src, dest, ignore=shutil.ignore_patterns('.DS_Store', 'Thumbs.db', '*.meta'))
            attached[target] = dict(
                path=EXTRA_PLUGINS[target],
                sha256=digest(manifest(dest)),
            )
        else:
            check(target != 'macos-universal', 'macos-universal requires a .bundle directory')
            check(src.is_file(), 'missing plugin binary: '+str(src))
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            attached[target] = dict(
                path=EXTRA_PLUGINS[target],
                sha256=sha(dest.read_bytes()),
                bytes=dest.stat().st_size,
            )
    return attached


def overlay_plugin(package_folder, target, binary_path):
    """Overlay an additional platform plugin (e.g. iOS, macOS, or private PS5) into a UPM folder."""
    package_folder = Path(package_folder)
    check((package_folder/'package.json').is_file(), 'expected UPM package directory')
    info = attach_plugins(package_folder, {target: binary_path})
    metadata(package_folder)
    return info[target]


def export(assets, folder, profile, version, *, extra_plugins=None):
    check(not folder.exists(), 'use a new package folder')
    for p in sorted(assets.rglob('*')):
        if not p.is_file():
            continue
        rel=p.relative_to(assets).as_posix()
        dest=map_path(rel)
        if not dest:
            continue
        data=p.read_bytes()
        if dest == PLUGIN+'.meta':
            # The selected binary is a PE x64 DLL.
            data=re.sub(rb'(    (?:Linux64|OSXIntel64):\r?\n      enabled: )1',rb'\g<1>0',data)
        put(folder/dest,data)
    attached = attach_plugins(folder, extra_plugins)
    xzlua_meta = dict(profile=profile,protocol=PROTOCOL,plugin=sha((folder/PLUGIN).read_bytes()))
    if attached:
        xzlua_meta['extraPlugins'] = {k: v['sha256'] for k, v in sorted(attached.items())}
    put(folder/'package.json',dict(name=NAME,version=version,unity='2022.3',
        displayName='XZLua ('+profile+')',
        description='xLua-compatible Lua runtime for Unity (Win64, macOS, Android, iOS, PS5).',
        dependencies={'com.unity.modules.jsonserialize':'1.0.0'},
        xzlua=xzlua_meta))
    put(folder/'Runtime'/(RUNTIME+'.asmdef'),dict(name=RUNTIME,autoReferenced=True))
    put(folder/'Runtime/SignatureLoader'/(SIGNATURE_LOADER+'.asmdef'),
        dict(name=SIGNATURE_LOADER,references=[RUNTIME],autoReferenced=True))
    put(folder/'Editor'/(EDITOR+'.asmdef'),dict(name=EDITOR,includePlatforms=['Editor'],
        references=[RUNTIME],autoReferenced=True))
    put(folder/'LICENSE.md', (assets/'XLua/LICENSE.txt').read_bytes())
    notices = ['# Third party notices','## Tencent xLua','See LICENSE.md.',
               '## Lua', (assets/'XLua/Lua-License.txt').read_text('utf8'),
               '## Code Philosophy ZLua and derived code', (assets/'XLua/Src/XZLua/ZLua-License.txt').read_text('utf8')]
    put(folder/'Third Party Notices.md','\n\n'.join(notices)+'\n')
    metadata(folder)
    check(len(list(folder.rglob('*.dll')))==1, 'invalid plugin count')
    return attached


def manifest(folder):
    # Sort explicitly by POSIX relative string so Windows (case-insensitive WindowsPath)
    # and Linux/macOS (case-sensitive PosixPath) always produce identical archive ordering.
    entries = [(p.relative_to(folder).as_posix(), p) for p in folder.rglob('*') if p.is_file()]
    entries.sort(key=lambda item: item[0])
    return {rel: sha(p.read_bytes()) for rel, p in entries}


def digest(files):
    return sha(json.dumps(files,sort_keys=True,separators=(',',':')).encode())


def is_executable_member(rel_posix):
    if rel_posix.endswith(('.meta', '.tpl', '.plist', '.json')):
        return False
    return rel_posix.endswith(('.so', '.dylib')) or '/Contents/MacOS/' in rel_posix


def archive(folder, target):
    with target.open('xb') as raw, gzip.GzipFile(filename='', mode='wb',fileobj=raw,mtime=0) as compressed:
        with tarfile.open(fileobj=compressed,mode='w',format=tarfile.PAX_FORMAT) as tar:
            for name in sorted(manifest(folder)):
                data=(folder/name).read_bytes()
                member=tarfile.TarInfo('package/'+name)
                member.size=len(data)
                member.mode=0o755 if is_executable_member(name) else 0o644
                tar.addfile(member,io.BytesIO(data))


def bundle(work, version=VERSION, *, plugins=None, vendor=None, patches=patchset.DIR, extra_plugins=None):
    """Build from the same staged sources as the Assets delivery."""
    plugins = plugins or work/'plugins'
    binaries = package.plugins(plugins)
    check(re.fullmatch(r'\d+\.\d+\.\d+',version), 'expected numeric package version')
    output=work/'dist'
    output.mkdir(parents=True,exist_ok=False)
    profiles={}
    for profile,engine in CANDIDATES.items():
        tag=engine or 'standard'
        release=version+'-'+tag+'.1'
        folder=output/tag/NAME
        extras = (extra_plugins or {}).get(tag)
        with scratch() as tmp:
            stage=Path(tmp)
            plugin = plugins/tag/'xlua.dll' if engine else None
            package.assemble(stage/'tree',plugin,vendor=vendor,patches=patches)
            assets=stage/'tree/Assets'
            attached = export(assets,folder,profile,release,extra_plugins=extras)
            scripts={p.relative_to(assets).as_posix():sha(p.read_bytes())
                     for p in sorted((assets/'XLua/Src').rglob('*.cs'))}
        target=output/(NAME+'-'+release+'.tgz')
        archive(folder,target)
        entry = dict(format='upm',folder=folder.relative_to(output).as_posix(),
            archive=target.name,version=release,sha256=sha(target.read_bytes()),
            content=digest(manifest(folder)),plugin=sha((folder/PLUGIN).read_bytes()),scripts=scripts)
        if attached:
            entry['extraPlugins'] = attached
        profiles[profile] = entry
    put(output/'validation.json',dict(profiles=profiles,native=binaries))


def _parse_semver_prefix(version):
    m = re.match(r'^(\d+)\.(\d+)\.(\d+)', str(version or ''))
    return tuple(int(g) for g in m.groups()) if m else (0, 0, 0)


def verify(dist,info,*,retiring=False,check_modes=None):
    folder=dist/info['folder']
    config=json.loads((folder/'package.json').read_text('utf-8-sig'))
    tag=Path(info['folder']).parent.name
    profile=next((g for g,engine in CANDIDATES.items() if (engine or 'standard')==tag),None)
    # Previous projects may own protocol 1 files. Verify those exact package
    # bytes for removal, but never load old generated code into this runtime.
    protocol=config.get('xzlua',{}).get('protocol')
    check(type(protocol) is int and (protocol==PROTOCOL or (retiring and protocol==1)),
          'incompatible XZLua generator protocol')
    expected_xzlua = dict(profile=profile,protocol=protocol,plugin=info['plugin'])
    if info.get('extraPlugins'):
        expected_xzlua['extraPlugins'] = {k: v['sha256'] for k, v in sorted(info['extraPlugins'].items())}
    check(profile and info['folder']==tag+'/'+NAME and config['name']==NAME and
          config['version']==info['version'] and info['archive']==NAME+'-'+info['version']+'.tgz' and
          config['xzlua']==expected_xzlua,
          'incompatible XZLua package identity or protocol')
    check(digest(manifest(folder))==info['content'], 'UPM source drift')
    check(sha((folder/PLUGIN).read_bytes())==info['plugin'], 'UPM plugin drift')
    for target, extra in (info.get('extraPlugins') or {}).items():
        extra_path = folder/extra['path']
        check(extra_path.exists() and Path(str(extra_path)+'.meta').is_file(),
              'missing extra plugin or meta: '+target)
        actual = digest(manifest(extra_path)) if extra_path.is_dir() else sha(extra_path.read_bytes())
        check(actual == extra['sha256'], 'UPM extra plugin drift: '+target)
    tarball=dist/info['archive']
    check(sha(tarball.read_bytes())==info['sha256'], 'UPM archive drift')
    enforce_modes = (_parse_semver_prefix(info.get('version')) >= (0, 2, 15)) if check_modes is None else bool(check_modes)
    with tarfile.open(tarball,'r:gz') as tar:
        expected=manifest(folder)
        for entry in tar:
            name=entry.name.removeprefix('package/')
            check(entry.name=='package/'+name and entry.isfile() and name in expected,
                  'unexpected file in UPM archive')
            if enforce_modes:
                expected_mode = 0o755 if is_executable_member(name) else 0o644
                check((entry.mode & 0o777) == expected_mode,
                      f'UPM archive permission drift on {name}: {oct(entry.mode & 0o777)}')
            check(sha(tar.extractfile(entry).read())==expected.pop(name),'UPM archive content drift')
        check(not expected,'incomplete UPM archive')
    return folder


def dependency(project):
    path=project/'Packages/manifest.json'
    return json.loads(path.read_text('utf-8-sig'))['dependencies'].get(NAME)


def collisions(project, package):
    """Inspect both embedded packages and project assets before writing anything."""
    reserved = {}
    def guid(path):
        match=re.search(rb'^guid:\s*([a-fA-F0-9]{32})\b',path.read_bytes(),re.M)
        return match[1].lower() if match else None
    for meta in package.rglob('*.meta'):
        key=guid(meta)
        check(key and key not in reserved,'invalid package GUID '+str(meta))
        reserved[key]=meta.relative_to(package)
    for base in ('Assets','Packages'):
        for path in (project/base).rglob('*'):
            if not path.is_file():
                continue
            name=path.name.lower()
            rel=path.relative_to(project).as_posix()
            if name.endswith('.meta'):
                key=guid(path)
                if key in reserved:
                    yield rel+' duplicates '+str(reserved[key])
            elif name in ('xlua.dll','libxlua.so','libxlua.a','libxlua.dylib',
                           'xzluail2cppguard.cpp',
                           'xzlua.runtime.dll','xzlua.signatureloader.dll','xzlua.editor.dll',
                           'xzsignatures.g.cs','xluagenautoregister.cs','delegatesgensbridge.cs'):
                yield rel
            elif name.endswith('.cs'):
                if (rel.lower().startswith('assets/xlua/src/') or
                        (name in ('luaenv.cs','objecttranslator.cs','luadll.cs') or name.endswith('wrap.cs'))
                        and re.search(rb'\bnamespace\s+(?:XLua|CSObjectWrap)\b',path.read_bytes())):
                    yield rel
            elif name.endswith('.asmdef') or name=='package.json' and base=='Packages':
                if json.loads(path.read_text('utf-8-sig')).get('name') in (NAME,RUNTIME,SIGNATURE_LOADER,EDITOR):
                    yield rel


def install(project, dist, info, *, packed=False):
    folder=verify(dist,info)
    manifest_file=project/'Packages/manifest.json'
    doc=json.loads(manifest_file.read_text('utf-8-sig'))
    check(NAME not in doc['dependencies'],'existing XZLua dependency')
    conflicts=sorted(collisions(project,folder))
    check(not conflicts,'existing xLua files or GUID conflicts:\n'+'\n'.join(conflicts))
    target=project/(info['archive'] if packed else 'XZLua')
    check(not target.exists(),'occupied destination '+str(target))
    if packed:
        shutil.copyfile(dist/info['archive'],target)
    else:
        shutil.copytree(folder,target)
    doc['dependencies'][NAME]='file:../'+target.name
    put(manifest_file,doc)


def installed(project, dist, info):
    source=verify(dist,info)
    dep=dependency(project)
    lock=json.loads((project/'Packages/packages-lock.json').read_text('utf8'))['dependencies'][NAME]
    local=dep=='file:../XZLua'
    check(lock['depth']==0 and lock['version']==dep and
          lock['source']==('local' if local else 'local-tarball'), 'wrong resolved dependency')
    if local:
        selected=project/'XZLua'
    else:
        check(dep=='file:../'+info['archive'] and
              sha((project/info['archive']).read_bytes())==info['sha256'],'wrong local tarball')
        candidates=[p for p in (project/'Library/PackageCache').glob(NAME+'@*')
                    if (p/'package.json').read_bytes()==(source/'package.json').read_bytes()]
        check(len(candidates)==1,'cannot identify loaded XZLua package')
        selected=candidates[0]
    check(manifest(selected)==manifest(source),'installed package drift')
    for assembly in (RUNTIME,EDITOR):
        check((project/'Library/ScriptAssemblies'/(assembly+'.dll')).is_file(),
              'missing independent assembly '+assembly)
    check(not (project/'Assets/XLua/Src').exists() and not list((project/'Assets').rglob('xlua.dll')),
          'project contains duplicate framework or plugin')
    return lock['source']


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work',type=Path,default=None)
    parser.add_argument('--version',default=VERSION)
    parser.add_argument('--overlay',nargs=3,metavar=('PKG_DIR','TARGET','BINARY'),
                        help='overlay an extra platform binary into an unpacked UPM package directory')
    args=parser.parse_args()
    if args.overlay:
        pkg_dir, target, binary = args.overlay
        print(json.dumps(overlay_plugin(Path(pkg_dir), target, Path(binary)), indent=2))
    else:
        check(args.work is not None, '--work is required when building a UPM bundle')
        bundle(work_directory(args.work),args.version)

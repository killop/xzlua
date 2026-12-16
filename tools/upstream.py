"""Materialize the exact subset used by the two upstream controls."""
import argparse, hashlib, json
from gitinputs import blobs, git
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://github.com/Tencent/xLua.git'
SHA = 'e961a93675468fb402acbe34e42d4f559c89fc46'
VENDOR = ROOT/'vendor/Tencent-xLua'
LOCK = ROOT/'baselines/xlua.json'
PATHS = ['LICENSE.TXT', 'Assets/XLua.meta', 'Assets/XLua/Src', 'Assets/XLua/Src.meta',
         'Assets/XLua/Resources.meta', 'Assets/XLua/Resources/xlua', 'Assets/XLua/Resources/xlua.meta',
         'Assets/Plugins.meta','Assets/Plugins/x86_64.meta','Assets/Plugins/x86_64/xlua.dll',
         'Assets/Plugins/x86_64/xlua.dll.meta']


UPSTREAM_ZLUA = ROOT/'vendor/Code-Philosophy-ZLua'
ZLOCK = ROOT/'baselines/zlua.json'
ZLUA = '53c47d025ab8005140623c429771083234f6bfbb'
ZWRITER = 'Editor/CppCodeGen/CodeWriter.cs'


def verify_zlua():
    pin = json.loads(ZLOCK.read_text('utf8'))
    if pin['commit'] != ZLUA or pin['files'] != manifest(UPSTREAM_ZLUA):
        raise ValueError('Code Philosophy ZLua inputs differ from lock')
    if ((ROOT/'runtime/ZLua-License.txt').read_text('utf8') !=
            (UPSTREAM_ZLUA/pin['license']).read_text('utf8')):
        raise ValueError('ZLua license mismatch')


ZEXTENSION = 'Runtime/Common/ExtensionMethodUtil.cs'
ZPARAMS = 'Runtime/Mono/Emit/ParamsArrayUtil.cs'
ZOBJECTS = 'Runtime/Mono/Marshaling/ObjectRegistry.cs'
ZBINDINGS = (ZWRITER, ZEXTENSION, ZPARAMS, ZOBJECTS)


def object_slots(source):
    """Keep ZLua's allocator and object slots together, without its static Lua host."""
    start = '        private sealed class ObjectSlotRegistry'
    stop = '        internal static void Initialize(IntPtr L)'
    if source.count(start) != 1 or source.count(stop) != 1 or source.index(start) > source.index(stop):
        raise ValueError('review ZLua object registry boundary')
    body = source[source.index(start):source.index(stop)]
    # xLua also supports in-place replacement. Expose the nested type to a
    # partial in ObjectStorage.cs, leaving Register/Get/Unregister unchanged.
    body = body.replace(start, '        private sealed partial class ObjectSlotRegistry')
    notice = source[:source.index('using System;')]
    return notice + '''using System;
using System.Collections.Generic;

namespace XLua
{
    public partial class ObjectPool
    {
''' + body + '    }\n}\n'


def params_declaration(source):
    """Share the declaration rules only. The remaining helpers require ZLua's VM."""
    end = '        internal static bool TryGetParamsParameterIndex('
    if source.count(end) != 1:
        raise ValueError('review ZLua params declaration boundary')
    body = source[:source.index(end)]
    for line in ('using ZLua.Marshaling;\n', 'using ZLua.Utils;\n'):
        body = body.replace(line, '')
    # The generator lives in a separate Unity assembly.
    return (body.replace('internal static class ParamsArrayUtil', 'public static class ParamsArrayUtil')
                .replace('internal static bool IsParamsParameter', 'public static bool IsParamsParameter')
            + '    }\n}\n')


def binding_bytes(root, src):
    """Packaging and upgrade review must use the exact same projection."""
    source = root/src
    if src not in (ZPARAMS, ZOBJECTS):
        return source.read_bytes()
    project = params_declaration if src == ZPARAMS else object_slots
    return project(source.read_text('utf-8-sig')).encode('utf8')


def copy_bindings(destination):
    """Keep upstream files and GUIDs. Project only host-dependent files at packaging."""
    import shutil
    verify_zlua()
    for src in ZBINDINGS:
        target = destination/src
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(binding_bytes(UPSTREAM_ZLUA,src))
        shutil.copyfile(UPSTREAM_ZLUA/(src+'.meta'),target.with_suffix('.cs.meta'))


def manifest(folder=VENDOR):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob('*')) if p.is_file()}

def verify():
    pin = json.loads(LOCK.read_text('utf8'))
    if (pin['commit'] != SHA or pin['url'] != URL or pin['paths'] != PATHS
            or pin['files'] != manifest()):
        raise ValueError('xLua sources or Win64 plugin differ from lock')

def export(checkout):
    if git(checkout,'rev-parse','v2.1.16^{commit}').strip().decode() != SHA:
        raise ValueError('unexpected upstream tag')
    if VENDOR.exists():
        raise FileExistsError(VENDOR)
    entries = [v.decode().split('\t',1) for v in git(checkout,'ls-tree','-rz',SHA,'--',*PATHS).split(b'\0') if v]
    for path,b in blobs(checkout, SHA, (path for meta,path in entries)):
        target = VENDOR/path
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(b)
    files = manifest()
    LOCK.parent.mkdir(exist_ok=True)
    pin = dict(url=URL, tag='v2.1.16', commit=SHA, paths=PATHS, files=files)
    LOCK.write_text(json.dumps(pin, indent=2)+'\n',encoding='utf8',newline='\n')
    verify()
    print('pinned',len(files),SHA)

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--from-checkout', type=Path)
    args = parser.parse_args()
    if args.from_checkout:
        export(args.from_checkout)
    else:
        verify()

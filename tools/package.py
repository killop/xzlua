"""Assemble the standalone Unity Assets tree from versioned sources."""
import argparse
import shutil
import zipfile
from workdirs import scratch, work_directory
from pathlib import Path

import upstream
import patchset

ROOT = Path(__file__).resolve().parents[1]


def patch_order(native):
    return tuple(entry['patch'] for entry in patchset.select(native))



def plugins(work):
    """Compile once for both deliveries or verify the exact previous build."""
    from freeze import check, sha
    import json
    import native
    import sources
    import os
    from matrix import CANDIDATES
    from workdirs import TEST_ROOT
    work = work_directory(work)
    check(work.is_relative_to(TEST_ROOT.resolve()), 'use test/ for native builds')
    inputs = sources.fingerprint()
    stamp = work/'build.json'
    engines = [engine for engine in CANDIDATES.values() if engine]
    if not stamp.exists():
        work.mkdir(parents=True,exist_ok=False)
        scratch_dir = work/'tmp'
        scratch_dir.mkdir()
        saved = dict(os.environ)
        try:
            os.environ.update(TMP=str(scratch_dir),TEMP=str(scratch_dir),TMPDIR=str(scratch_dir))
            info = {}
            for engine in engines:
                dll = native.compile_vm(work/engine,engine=='jit',standard=engine=='bridge')
                info[engine] = sha(dll.read_bytes())
            check(inputs==sources.fingerprint(), 'native inputs changed while building')
            sources.save(stamp,dict(inputs=inputs,dlls=info))
        finally:
            os.environ.clear()
            os.environ.update(saved)
    doc=json.loads(stamp.read_text('utf8'))
    check(doc==dict(inputs=inputs,dlls={k:sha((work/k/'xlua.dll').read_bytes()) for k in engines}),
          'stale native inputs or DLLs, use a new build directory')
    return doc

def assemble(folder, vm=None, *, vendor=None, patches=patchset.DIR):
    if vendor is None:
        upstream.verify()
        vendor = upstream.VENDOR
    folder.mkdir(parents=True,exist_ok=True)
    assets = folder/'Assets'
    # Git skips paths outside the current prefix when invoked in a subdirectory
    # of a repository. Apply in an isolated tree even for in-repo exports.
    with scratch() as temp:
        tree = Path(temp)
        shutil.copytree(vendor/'Assets',tree/'Assets')
        patchset.replay(tree,vm is not None,patches=patches)
        if 'var selected = Select(L,top,out var inputs)' not in (tree/'Assets/XLua/Src/MethodWarpsCache.cs').read_text('utf-8-sig'):
            raise ValueError('binding patch was not applied')
        shutil.copytree(tree/'Assets',assets)
    code = assets/'XLua/Src/XZLua'
    shutil.copytree(ROOT/'runtime',code)
    upstream.copy_bindings(code)
    shutil.copyfile(vendor/'LICENSE.TXT',assets/'XLua/LICENSE.txt')
    if vm:
        shutil.copyfile(vm,assets/'Plugins/x86_64/xlua.dll')
        for name in ('ScalarHost.cs','Layout.cs','VMCalls.cs','XZNativeApi.cs'):
            shutil.copyfile(ROOT/'native'/name,code/name)
        guard_dir = code/'Native'
        guard_dir.mkdir(exist_ok=True)
        shutil.copyfile(ROOT/'native/XZLuaIl2CppGuard.cpp',guard_dir/'XZLuaIl2CppGuard.cpp')
        import upm as _upm
        from freeze import sha as _sha
        folder_guid = _sha((_upm.NAME + '/Runtime/XZLua/Native').encode())[:32]
        (code/'Native.meta').write_text(
            f'fileFormatVersion: 2\nguid: {folder_guid}\nfolderAsset: yes\nDefaultImporter:\n  externalObjects: {{}}\n',
            encoding='utf8', newline='\n',
        )
        guard_guid = _sha((_upm.NAME + '/Runtime/XZLua/Native/XZLuaIl2CppGuard.cpp').encode())[:32]
        (guard_dir/'XZLuaIl2CppGuard.cpp.meta').write_text(
            _upm.plugin_meta('Runtime/XZLua/Native/XZLuaIl2CppGuard.cpp', guard_guid),
            encoding='utf8', newline='\n',
        )
        shutil.copyfile(ROOT/'native/zluavm/LICENSE',assets/'XLua/ZLuaVM-License.txt')
    lua = (ROOT/'native/zluavm/lua.h').read_text('utf8')
    copyright_text = lua[lua.rindex('* Copyright (C)'):].split('****')[0]
    (assets/'XLua/Lua-License.txt').write_text(copyright_text,encoding='utf8',newline='\n')


def archive_assets(stage, manifest, path):
    from freeze import check
    with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        for key in manifest:
            asset='Assets/'+key
            archive.writestr(zipfile.ZipInfo(asset), (stage/asset).read_bytes(),
                             compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(path) as archive:
        check(archive.testzip() is None,'archive integrity')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--engine',choices=['standard','bridge','aot','jit'],default='standard')
    args = parser.parse_args()
    vm = None
    if args.engine != 'standard':
        from native import compile_vm
        vm = compile_vm(args.folder/'build',args.engine=='jit',standard=args.engine=='bridge')
    assemble(args.folder.resolve(),vm)

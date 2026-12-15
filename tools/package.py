"""Assemble the standalone Unity Assets tree from versioned sources."""
import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

import upstream

ROOT = Path(__file__).resolve().parents[1]


def assemble(folder, vm=None):
    upstream.verify()
    folder.mkdir(parents=True,exist_ok=True)
    assets = folder/'Assets'
    # Git skips paths outside the current prefix when invoked in a subdirectory
    # of a repository. Apply in an isolated tree even for in-repo exports.
    with tempfile.TemporaryDirectory(prefix='xzlua-source-') as temp:
        tree = Path(temp)
        shutil.copytree(upstream.VENDOR/'Assets',tree/'Assets')
        patches = ['001-event-caster.patch','002-signature-plans.patch','003-shared-codecs.patch']
        if vm:
            patches.append('004-native-layout.patch')
        patches.extend(['005-demand-binding.patch','006-typed-input.patch'])
        for name in patches:
            subprocess.run(['git','apply','--whitespace=nowarn',ROOT/'patches'/name],
                           cwd=tree,check=True)
        if 'var selected = Select(L)' not in (tree/'Assets/XLua/Src/MethodWarpsCache.cs').read_text('utf-8-sig'):
            raise ValueError('binding patch was not applied')
        shutil.copytree(tree/'Assets',assets)
    code = assets/'XLua/Src/XZLua'
    shutil.copytree(ROOT/'runtime',code)
    shutil.copyfile(upstream.VENDOR/'LICENSE.TXT',assets/'XLua/LICENSE.txt')
    if vm:
        shutil.copyfile(vm,assets/'Plugins/x86_64/xlua.dll')
        for name in ('ScalarHost.cs','Layout.cs','VMCalls.cs'):
            shutil.copyfile(ROOT/'native'/name,code/name)
        shutil.copyfile(ROOT/'native/zluavm/LICENSE',assets/'XLua/ZLuaVM-License.txt')
    lua = (ROOT/'native/zluavm/lua.h').read_text('utf8')
    copyright_text = lua[lua.rindex('* Copyright (C)'):].split('****')[0]
    (assets/'XLua/Lua-License.txt').write_text(copyright_text,encoding='utf8',newline='\n')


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

"""Build the Win64 xLua API against the selected VM. Requires MSVC x64."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT/'native'


def setup_compiler():
    if shutil.which('cl.exe') and os.environ.get('VSCMD_ARG_TGT_ARCH') == 'x64':
        return
    vswhere = Path(os.environ['ProgramFiles(x86)'])/'Microsoft Visual Studio/Installer/vswhere.exe'
    location = subprocess.check_output([
        vswhere, '-latest', '-products', '*', '-requires', 'Microsoft.VisualStudio.Component.VC.Tools.x86.x64',
        '-property', 'installationPath', '-utf8'
    ], encoding='utf-8-sig').strip()
    setup = Path(location)/'VC/Auxiliary/Build/vcvars64.bat'
    if not setup.is_file():
        raise RuntimeError('MSVC x64 tools unavailable')
    data = subprocess.check_output(f'cmd.exe /d /u /s /c ""{setup}" >nul && set"',encoding='utf-16-le')
    os.environ.update(line.split('=',1) for line in data.splitlines() if '=' in line and not line.startswith('='))


def standard_sources(out):
    source = ROOT/'vendor/lua-5.3.5'
    manifest = json.loads((ROOT/'baselines/lua53.json').read_text('utf8'))
    files = sorted(source.iterdir())
    digest = hashlib.sha256(b''.join(p.name.encode()+b'\0'+hashlib.sha256(p.read_bytes()).digest()
                                    for p in files)).hexdigest()
    if digest != manifest['sha256']:
        raise ValueError('standard Lua source mismatch')
    template = (source/'luaconf.h.in').read_text('utf8')
    config = template.replace('#cmakedefine LUA_IDSIZE\t@LUA_IDSIZE@', '#define LUA_IDSIZE 60')
    if config == template:
        raise ValueError('unexpected Lua configuration')
    (out/'luaconf.h').write_text(config,encoding='utf8',newline='\n')
    # Keep the pinned source tree immutable. Share the exact xLua finalizer
    # guard at dequeue, without changing Lua's queue or collection schedule.
    gc = (source/'lgc.c').read_text('utf8')
    anchor = '  tm = luaT_gettmbyobj(L, &v, TM_GC);'
    if gc.count(anchor) != 1:
        raise ValueError('unexpected Lua finalizer')
    gc = gc.replace(anchor, anchor+'\n  if (xzlua_finish_packed(L,tm,&v)) return;')
    sweep = '  luaS_clearcache(g);'
    if gc.count(sweep) != 1:
        raise ValueError('unexpected Lua cache sweep')
    gc = gc.replace(sweep, '  xzlua_sweep_text(g);\n'+sweep)
    hook = '#include "ltm.h"'
    if gc.count(hook) != 1:
        raise ValueError('unexpected Lua collector headers')
    gc = gc.replace(hook, hook+'\n#include "finalizer.h"')
    (out/'lgc.c').write_text(gc,encoding='utf8',newline='\n')
    vm = standard_dispatch((source/'lvm.c').read_text('utf8'))
    (out/'lvm.c').write_text(vm,encoding='utf8',newline='\n')
    return source, [out/p.name if p.name in ('lgc.c','lvm.c') else p for p in sorted(source.glob('*.c'))]


def standard_dispatch(vm):
    """Connect the shared dispatch edges to stock Lua without changing opcodes."""
    def replace_once(text, old, new):
        if text.count(old) != 1:
            raise ValueError('unexpected Lua dispatch: '+old)
        return text.replace(old,new)

    vm = replace_once(vm,'#include "lvm.h"','#include "lvm.h"\n#include "arithmetic.h"')
    vm = replace_once(vm,'    vmfetch();\n    vmdispatch','    vmfetch();\n  xz_dispatch:\n    vmdispatch')
    for op in ('ADD','SUB','CALL','RETURN','FORLOOP'):
        label = 'loop' if op=='FORLOOP' else op.lower()
        case = '      vmcase(OP_'+op+')'
        vm = replace_once(vm,case+' {',case+'\n      xz_'+label+': {')
    for chain, ops in [('TERM',('MUL','DIV','IDIV','MOD')),('SUM',('ADD','SUB'))]:
        for op in ops:
            start = vm.index('      vmcase(OP_'+op+')')
            end = vm.index('      vmcase(',start+1)
            body = replace_once(vm[start:end],'vmbreak;',f'XZ_FINISH_{chain}();')
            vm = vm[:start]+body+vm[end:]
    return vm


def compile_vm(out, jit, *, standard=False):
    if standard and jit:
        raise ValueError('standard Lua has no JIT')
    setup_compiler()
    out = out.resolve()
    out.mkdir(parents=True,exist_ok=True)
    if standard:
        vm, sources = standard_sources(out)
        sources.append(NATIVE/'standard.cpp')
    else:
        vm = NATIVE/'zluavm'
        sources = [*sorted(vm.glob('*.cpp')), *sorted((vm/'jit').glob('*.cpp'))]
    xlua = NATIVE/'xlua'
    # The leak checker reads internal VM tables, whose implementation is
    # C++ in ZLuaVM. Only its four public xLua exports need C linkage.
    memory = xlua/'memory_leak_checker.c'
    if not standard:
        leak = memory.read_text('utf-8-sig')
        if leak.count('LUA_API void') != 4:
            raise RuntimeError('unexpected xLua diagnostic exports')
        memory = out/'memory.cpp'
        memory.write_text(leak.replace('LUA_API void','extern "C" LUA_API void'),encoding='utf8',newline='\n')
    src = [*sources,
           *(p for p in sorted(xlua.rglob('*.c')) if p.name!='memory_leak_checker.c'),
           memory, NATIVE/'host.cpp', NATIVE/'layout.cpp']
    cmd = ['cl.exe','/nologo','/utf-8','/std:c++17','/EHsc','/O2','/MD','/MP5','/bigobj',
           '/D_CRT_SECURE_NO_WARNINGS','/D_WINSOCK_DEPRECATED_NO_WARNINGS','/DLUA_COMPAT_APIINTCASTS',
           '/DLUA_LIB','/DLUA_BUILD_AS_DLL','/DZLUA_FAST_METATABLE=1',
           '/DZLUA_VM_NATIVE_JIT='+str(int(jit)), '/DZLUA_VM_INLINE_VEC='+str(int(not standard)),
           *(['/DXZ_STANDARD','/FI'+str(NATIVE/'standard_hooks.h'),'/I'+str(out),'/I'+str(NATIVE)] if standard else []),
           '/I'+str(vm),'/I'+str(xlua),'/LD','/Fe:xlua.dll']
    with (out/'compile.log').open('wb') as log:
        subprocess.run([*cmd,*src,'/link','ws2_32.lib'],cwd=out,stdout=log,stderr=subprocess.STDOUT,check=True)
    return out/'xlua.dll'


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    parser.add_argument('--jit',action='store_true')
    parser.add_argument('--standard',action='store_true',help='use the stock Lua 5.3.5 interpreter')
    args=parser.parse_args()
    print(compile_vm(args.out,args.jit,standard=args.standard))

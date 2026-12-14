"""Build the Win64 xLua API against the selected VM. Requires MSVC x64."""
import argparse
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


def compile_vm(out, jit):
    setup_compiler()
    out = out.resolve()
    out.mkdir(parents=True,exist_ok=True)
    vm = NATIVE/'zluavm'
    xlua = NATIVE/'xlua'
    # The leak checker reads internal VM tables, whose implementation is
    # C++ in ZLuaVM. Only its four public xLua exports need C linkage.
    leak = (xlua/'memory_leak_checker.c').read_text('utf-8-sig')
    if leak.count('LUA_API void') != 4:
        raise RuntimeError('unexpected xLua diagnostic exports')
    memory = out/'memory.cpp'
    memory.write_text(leak.replace('LUA_API void','extern "C" LUA_API void'),encoding='utf8',newline='\n')
    src = [*sorted(vm.glob('*.cpp')), *sorted((vm/'jit').glob('*.cpp')),
           *(p for p in sorted(xlua.rglob('*.c')) if p.name!='memory_leak_checker.c'),
           memory, NATIVE/'host.cpp', NATIVE/'layout.cpp']
    cmd = ['cl.exe','/nologo','/utf-8','/std:c++17','/EHsc','/O2','/MD','/MP5','/bigobj',
           '/D_CRT_SECURE_NO_WARNINGS','/D_WINSOCK_DEPRECATED_NO_WARNINGS','/DLUA_COMPAT_APIINTCASTS',
           '/DLUA_LIB','/DLUA_BUILD_AS_DLL','/DZLUA_FAST_METATABLE=1',
           '/DZLUA_VM_NATIVE_JIT='+str(int(jit)), '/DZLUA_VM_INLINE_VEC=1',
           '/I'+str(vm),'/I'+str(xlua),'/LD','/Fe:xlua.dll']
    with (out/'compile.log').open('wb') as log:
        subprocess.run([*cmd,*src,'/link','ws2_32.lib'],cwd=out,stdout=log,stderr=subprocess.STDOUT,check=True)
    return out/'xlua.dll'


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    parser.add_argument('--jit',action='store_true')
    args=parser.parse_args()
    print(compile_vm(args.out,args.jit))

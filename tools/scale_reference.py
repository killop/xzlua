"""Original xLua and ZLua controls for the fixed-layout scale workload."""
import argparse
import json
import os
from pathlib import Path
import shutil

import interop
import native
import p0
import report
import scale
from freeze import ROOT, check, sha
from gitinputs import blobs, git
from workdirs import TEST_ROOT, work_directory

from upstream import ZLUA


LUA_HPP = '''extern "C" {
#include "lua.h"
#include "lualib.h"
#include "lauxlib.h"
}
'''


def install_reference(project,checkout):
    target=project.parent/'package'
    names=git(checkout,'ls-tree','-rz','--name-only',ZLUA).decode().strip('\0').split('\0')
    for key,content in blobs(checkout,ZLUA,names):
        check((target/key).resolve().is_relative_to(target.resolve()),'invalid package path')
        (target/key).parent.mkdir(parents=True,exist_ok=True)
        (target/key).write_bytes(content)
    manifest=project/'Packages/manifest.json'
    data=json.loads(manifest.read_text())
    data['dependencies']['com.code-philosophy.zlua']='file:../../package'
    p0.text(manifest,json.dumps(data))
    p0.text(project/'Assets/csc.rsp','-define:XZ_CURRENT\n')
    build=project/'Assets/Editor/ControlBuild.cs'
    p0.text(build,''.join(line for line in build.read_text().splitlines(True)
                          if 'config.enableNativeJit' not in line and 'config.enableInlineMathStructs' not in line))
    # Materialize the pinned Lua configuration only. Do not apply XZLua VM changes.
    source,config=native.standard_lua()
    stage=project/'Library/ZLua/LuaSrcCache/lua-5.3.5/src'
    shutil.copytree(source,stage)
    p0.text(stage/'luaconf.h',config)
    # xLua vendors only C headers. ZLua includes the conventional C++ umbrella.
    p0.text(stage/'lua.hpp',LUA_HPP)


def original_probe():
    # Original ZLua exposes modules, not xLua's LuaEnv or its immediate Dispose.
    # Use one fresh process and stop at the last hot measurement.
    code=scale.PROBE.read_text('utf8').replace('using XLua;', 'using ZLua;')
    code=code.replace('LuaEnv env, int touched','object env, int touched')
    code=code.replace('if (env != null) { env.FullGc(); env.Tick(); }','if (env != null) Collect(0);')
    code=code.replace('if (env != null) env.Tick();','')
    code=code.replace('env?.Memroy ?? 0','(env == null ? 0 : Collect(0))')
    start=code.index('            using (var env = new LuaEnv())')
    end=code.index('                Mark("empty"',start)
    code=code[:start]+'''            LuaAppDomain.Initialize(key => key == "scale" ? Module : null);
            var env = LuaAppDomain.GetFunction<Func<string,int>>("scale","run");
            Collect = LuaAppDomain.GetFunction<Func<int,int>>("scale","heap");
            {
'''+code[end:]
    code=code.replace('env.DoString(', 'env(')
    start=code.index('            Mark("closed"')
    end=code.index('            Debug.Log("XZRESULT',start)
    code=code[:start]+code[end:]
    return code.replace('    static long start;', '''    static Func<int,int> Collect;
    const string Module=@"CS={XZScale=setmetatable({}, {__index=function(_,name)
        return CSharp['Assembly-CSharp']['XZScale.'..name]
    end})}
    return {run=function(code) assert(load(code))() return 0 end,
            heap=function() collectgarbage('collect') return math.floor(collectgarbage('count')) end}";
    static long start;''')


def main(args):
    work=work_directory(args.work)
    check(work.is_relative_to(TEST_ROOT.resolve()) and args.runs>0,'require test/ and positive runs')
    args.work=work
    temp=work/('tmp-'+args.profile)
    temp.mkdir(parents=True,exist_ok=True)
    os.environ.update(TEMP=str(temp),TMP=str(temp),TMPDIR=str(temp))
    zlua=args.profile=='Z'
    src=work/('fixture-'+args.profile)
    src.mkdir(exist_ok=False)
    code=scale.fixture(args.size,False,zlua)
    if zlua:
        code=code.replace('using XLua;','')
    p0.text(src/'Types.cs',code)
    p0.text(src/scale.PROBE.name,original_probe() if zlua else scale.PROBE.read_text('utf8'))

    def setup(base,group,out):
        p0.stage(base,group,out,source=(lambda p:(p/'Assets').mkdir(parents=True)) if zlua else None)
        if zlua:
            install_reference(out/'project',args.checkout)

    args.step='all'
    out=work/args.profile
    peaks=scale.limit_build_memory()
    try:
        p0.run(args,fixture=src,setup=setup,engine='lua-5.3.5' if zlua else 'xlua',
               editor_probe=False,launch=False)
    finally:
        p0.text(work/(args.profile+'-peak.json'),json.dumps(peaks())+'\n')
    data=interop.capture_player(out,'A',None) if not zlua else dict(
        commit=ZLUA,assembly=sha((out/'bin/GameAssembly.dll').read_bytes()),
        editorPlugin=sha((out/'package/Plugins/lua/lua53/lua53.dll').read_bytes()))
    check(report.marker(out/'build.log','XZBUILD').split('|')[1:]==['IL2CPP','Release','Minimal'],'wrong build')
    for name in ('Types.cs',scale.PROBE.name):
        check((src/name).read_bytes()==(out/'project/Assets'/name).read_bytes(),name+' drift')
    data.update(assemblyBytes=(out/'bin/GameAssembly.dll').stat().st_size,
                metadataBytes=(out/'bin/Control_Data/il2cpp_data/Metadata/global-metadata.dat').stat().st_size,
                sources=sha(code.encode()),types=args.size,probe=sha((src/scale.PROBE.name).read_bytes()),
                buildSeconds=float((out/'build.seconds').read_text()),runs={})
    for host in ('player','editor'):
        samples=data['runs'][host]={}
        for n in (0,args.size//20,args.size):
            rows=samples[str(n)]=[]
            for k in range(args.runs):
                scale.sample(args,host,n,k)
                rows.append(scale.parse(out/f'{host}-{n}-{k}.log',host,n,can_reopen=not zlua))
    p0.text(out/'scale.json',json.dumps(data,indent=2)+'\n')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=['A','Z'])
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--checkout',type=Path,default=ROOT.parent/'zxlua')
    parser.add_argument('--size',type=int,choices=scale.SIZES,default=1000)
    parser.add_argument('--runs',type=int,default=2)
    parser.add_argument('--unity',type=Path,required=True)
    main(parser.parse_args())

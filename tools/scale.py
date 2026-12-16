"""Measure one deterministic type population in fresh Unity processes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

import autobuild
import interop
import p0
import report
from freeze import ROOT, check, sha
from matrix import CANDIDATES, probe_flags
from workdirs import TEST_ROOT, work_directory

PROBE = ROOT/'tools/ScaleProbe.cs'
SIZES = (100,1000,5000,10000,20000)


def source(count, mixed=False):
    # Count declared public members. Exclude implicit ctor, event accessors and backing storage.
    yield 'using System;\nusing XLua;\nnamespace XZScale {\n'
    if mixed:
        yield '''[ScaleExport, GCOptimize] public struct Point {
            public float X,Y,Z;
            public Point(float x,float y,float z){ X=x;Y=y;Z=z; }
        }\n'''
    for i in range(count):
        yield f'[ScaleExport] public sealed class Actor{i:05d} {{\n'
        yield 'public int Value;\npublic event Action Changed { add {} remove {} }\n'
        for m in range(7 if mixed else 18):
            yield f'public void Move{m}(float x) {{ Value += (int)x; }}\n'
        if mixed:
            yield '''public string Label;
public float Weight;
public int Score { get; set; }
public Point Offset;
public int Add(int n) => Value+n;
public double Add(double n) => Value+n;
public void Update(ref int n) { n+=Value; }
public int Pair(int n,out int r) { r=n; return Value; }
public Point Translate(Point p) => p;
public string Echo(string name) => name;
'''
            t = ('int','double','string','Point','bool')[i%5]
            yield f'public {t} Custom({t} n) => n;\n'
        yield '}\n'
    yield '}\n'


def fixture(count, mixed, control):
    attr = 'System.Diagnostics.DebuggerNonUserCodeAttribute' if control else 'XLua.LuaCallCSharpAttribute'
    return f'using ScaleExport = {attr};\n'+''.join(source(count,mixed))


def limit_build_memory():
    """Bound the whole Win64 build tree, including children spawned by Unity/Bee."""
    import ctypes as c
    from ctypes import wintypes as w
    check(os.name=='nt' and c.sizeof(c.c_void_p)==8,'scale builds require 64-bit Windows')
    class Limits(c.Structure):
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_=[('processTime',c.c_int64),('jobTime',c.c_int64),('flags',w.DWORD),
                  ('minWS',c.c_size_t),('maxWS',c.c_size_t),('active',w.DWORD),
                  ('affinity',c.c_size_t),('priority',w.DWORD),('schedule',w.DWORD),
                  ('io',c.c_uint64*6),('process',c.c_size_t),('job',c.c_size_t),
                  ('peakProcess',c.c_size_t),('peakJob',c.c_size_t)]
    k=c.WinDLL('kernel32',use_last_error=True)
    k.CreateJobObjectW.restype=w.HANDLE
    job=k.CreateJobObjectW(None,None)
    if not job:
        raise c.WinError(c.get_last_error())
    # Deliberately keep the handle open until this CLI exits.
    handle=w.HANDLE(job)
    limits=Limits(flags=0x100|0x200,process=12<<30,job=20<<30)
    if not k.SetInformationJobObject(handle,9,c.byref(limits),c.sizeof(limits)):
        raise c.WinError(c.get_last_error())
    if not k.AssignProcessToJobObject(handle,w.HANDLE(-1)):
        raise c.WinError(c.get_last_error())

    def peaks():
        if not k.QueryInformationJobObject(handle,9,c.byref(limits),c.sizeof(limits),None):
            raise c.WinError(c.get_last_error())
        return dict(process=limits.peakProcess,job=limits.peakJob)
    return peaks


def stage(args, *, probe=None):
    work, group = args.work, args.profile
    src = work/('fixture-'+group)
    src.mkdir(parents=True,exist_ok=False)
    p0.text(src/'Types.cs',fixture(args.size,args.mixed,args.control))
    (src/PROBE.name).write_bytes((probe or PROBE).read_bytes())

    def setup(base,profile,out):
        interop.stage_package(base,profile,out,args.dist)
        flags = out/'project/Assets/csc.rsp'
        p0.text(flags,flags.read_text()+probe_flags(profile))

    args.step = 'all'
    p0.run(args,fixture=src,setup=setup,engine='xlua',generate=None,editor_probe=False,launch=False)


def sample(args,host,n,repeat):
    out = args.work/args.profile
    path = out/f'{host}-{n}-{repeat}.log'
    player = host == 'player'
    command = [out/'bin/Control.exe'] if player else [
        args.unity.resolve(), '-quit','-job-worker-count','3','-projectPath',out/'project',
        '-buildTarget','Win64','-executeMethod','ScaleProbe.Run']
    env = dict(os.environ,XZ_TOUCH=str(n),XZ_PROFILE=args.profile,ZLUA_LUA_VERSION_ID='xlua')
    print(args.profile,host,n,repeat,flush=True)
    start = time.monotonic()
    subprocess.run([*command,'-batchmode','-nographics','-logFile',path],env=env,cwd=out,timeout=1800,check=True)
    check(report.marker(path,'XZRESULT') == 'scale-ok',str(path))
    p0.text(path.with_suffix('.seconds'),str(time.monotonic()-start))


STATS = ('types','ticks','managed','luaKiB','private','prepared','fields','events','typed','reflected')


def parse(path,host,n,*,can_reopen=True):
    unity,editor,freq,count = report.marker(path,'XZSCALE').split('|')
    check(unity==report.UNITY and editor==str(host=='editor') and int(freq)>0 and int(count)==n,
          f'{path}: wrong host or workload')
    check(report.marker(path,'XZRESULT')=='scale-ok',str(path))
    names=['start','empty']+(['type','one','method','spread','warm','repeat'] if n else [])+['closed','reopen']
    if not can_reopen:
        names=names[:-2]
    stages={}
    for line in path.read_text('utf-8-sig',errors='replace').splitlines():
        if not line.startswith('XZSTAGE|'):
            continue
        _,key,*values=line.split('|')
        check(key not in stages and len(values)==len(STATS),f'{path}: invalid stage {key}')
        row=dict(zip(STATS,map(int,values)))
        touched=n if key in ('spread','warm','repeat') else int(key in ('type','one','method','reopen') and n>0)
        check(row['types']==touched and row['ticks']>=0 and row['private']>0, f'{path}: invalid sample')
        stages[key]=row
    check(list(stages)==names, f'{path}: incomplete execution')
    tables=None
    if n:
        tables=list(map(int,report.marker(path,'XZTABLES').split('|')))
        check(len(tables)==3, 'invalid legacy table counters')
    return dict(frequency=int(freq),stages=stages,tables=tables,seconds=float(path.with_suffix('.seconds').read_text()))


def verify(run,n,indexed,control,native_fields=False):
    s=run['stages']
    if indexed:
        if n:
            check(all(k in (-1,0) for k in run['tables']),'unexpected eager registrations')
        check(s['empty']['fields']==s['empty']['events']==0,'binding during initialization')
    if not n or control:
        return
    check(s['spread']['typed']-s['one']['typed']>=n,'missing typed calls')
    if indexed:
        # Native-hosted profiles (D+, E1, E2) read fields natively from the
        # first access on IL2CPP Player. The parity probe separately verifies
        # both native hits in each environment.
        readers = 0 if native_fields else 1
        check(s['type']['fields']==0 and s['one']['fields']==readers,'unexpected field path')
        check(s['repeat']['fields']==readers*n and s['repeat']['events']==0,'unexpected field/event binding')
        check(s['reopen']['fields']==readers*(n+1),'field accessor shared across environments')


def aot_counts(out):
    """Count IL2CPP output, not final native machine code after link-time folding."""
    import re
    cpp=out/'project/Library/Bee/artifacts/WinPlayerBuildProgram/il2cppOutput/cpp'
    registration=cpp/'Il2CppMetadataRegistration.c'
    if not registration.is_file():
        return None
    meta=registration.read_text('utf8')
    counts={key:int(re.search(r'(\d+),\s*g_Il2Cpp'+key+r',',meta)[1])
            for key in ('GenericInstTable','GenericMethodFunctions','MethodSpecTable')}
    layouts=set()
    procedures=set()
    for file in cpp.glob('Generic*.cpp'):
        raw=file.read_bytes()
        if b'SignatureCalls_' not in raw and b'XZLuaModule_' not in raw:
            continue
        # Definitions end in a body. Discard extern prototypes and call sites.
        for name in re.findall(rb'^IL2CPP_EXTERN_C IL2CPP_METHOD_ATTR \S+ ((?:SignatureCalls|XZLuaModule)_(?:Layout\d+|Procedure)_\w+)\s*\([^\r\n]*\)\s*\{',raw,re.M):
            if b'_Layout' in name:
                layouts.add(name)
            elif b'TisRuntimeObject' in name and b'TisSingle' in name:
                procedures.add(name)
    return dict(counts,layoutDefinitions=len(layouts),objectFloatDefinitions=len(procedures))


def collect(args):
    out=args.work/args.profile
    assets=out/'project/Assets'
    for name,source in [('Types.cs',fixture(args.size,args.mixed,args.control).encode()),
                        (PROBE.name,PROBE.read_bytes())]:
        check((assets/name).read_bytes()==source,name+' drift')
    data=interop.capture_player(out,args.profile,args.dist)
    files,marker=autobuild.compiled_bindings(out)
    gen=assets/('XZLuaGenerated' if 'install' in data else 'XLua/Gen')
    content=(gen/'XZSignatures.g.cs').read_text('utf8')
    indexed='void Find(ref Lookup' in content
    counters=aot_counts(out)
    if counters:
        p0.text(out/'aot.json',json.dumps(dict(assembly=data['assembly'],counts=counters))+'\n')
    elif (out/'aot.json').is_file():
        previous=json.loads((out/'aot.json').read_text('utf8'))
        check(previous['assembly']==data['assembly'],'AOT evidence mismatch')
        counters=previous['counts']
    peak=out.parent/(args.profile+'-peak.json')
    data.update(aot=counters,peakCommit=json.loads(peak.read_text()) if peak.exists() else None,
                marker=marker,types=args.size,mixed=args.mixed,control=args.control,
                sources=sha((assets/'Types.cs').read_bytes()),probe=sha(PROBE.read_bytes()),
                signatureBytes=len(content.encode()),generatedBytes=sum((gen/k).stat().st_size for k in files),
                factories=content.count('q.Factory = ') if indexed else content.count('factory = '),
                owners=content.count('if (q.Owner == typeof(') if indexed else content.count('if (a == '),
                buildSeconds=float((out/'build.seconds').read_text()),
                assemblyBytes=(out/'bin/GameAssembly.dll').stat().st_size,
                metadataBytes=(out/'bin/Control_Data/il2cpp_data/Metadata/global-metadata.dat').stat().st_size,
                indexed=indexed,runs={})
    if not args.control:
        check(data['owners']>=args.size and data['factories']>0,'missing generated owners')
        if indexed and not args.mixed:
            check(data['factories']==1,'receiver count leaked into method layouts')
    for host in args.hosts:
        result=data['runs'][host]={}
        for n in (0,args.size//20,args.size):
            values=[parse(out/f'{host}-{n}-{i}.log',host,n) for i in range(args.runs)]
            for run in values:
                verify(run,n,indexed,args.control,bool(CANDIDATES[args.profile]) and host=='player')
            result[str(n)]=values
    p0.text(out/'scale.json',json.dumps(data,indent=2)+'\n')
    print('scale verified',args.profile,args.size,data['factories'],data['signatureBytes'])
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=CANDIDATES)
    parser.add_argument('--size',type=int,choices=SIZES,required=True)
    parser.add_argument('--mixed',action='store_true')
    parser.add_argument('--control',action='store_true')
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--dist',type=Path,default=ROOT/'dist/auto')
    parser.add_argument('--unity',type=Path,required=True)
    parser.add_argument('--hosts',nargs='+',choices=['editor','player'],default=['player','editor'])
    parser.add_argument('--runs',type=int,default=3)
    parser.add_argument('--step',choices=['all','sample','report'],default='all')
    args=parser.parse_args()
    args.work=work_directory(args.work)
    check(args.work.is_relative_to(TEST_ROOT.resolve()) and args.runs>0,'use test/ and positive runs')
    temp=args.work/('tmp-'+args.profile)
    temp.mkdir(parents=True,exist_ok=True)
    os.environ.update(TMP=str(temp),TEMP=str(temp),TMPDIR=str(temp))
    if args.step=='all':
        peaks=limit_build_memory()
        try:
            stage(args)
        finally:
            p0.text(args.work/(args.profile+'-peak.json'),json.dumps(peaks())+'\n')
    if args.step in ('all','sample'):
        for host in args.hosts:
            for repeat in range(args.runs):
                for n in (0,args.size//20,args.size):
                    sample(args,host,n,repeat)
    collect(args)


if __name__=='__main__':
    main()

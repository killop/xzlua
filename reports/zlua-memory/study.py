"""Same Win64 self-measurement for generated xLua, upstream ZLua and D+."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools'))
import interop
import memory_runs
import p0
import report
import scale
import scale_peak
import scale_reference as ref
from freeze import check, sha
from workdirs import work_directory

PROBE = Path(__file__).with_name('MemoryStudy.cs.txt')
FIELDS = ('working','peakWorking','private','peakCommit','managed','luaKiB','game','plugin','unity')
GROUPS = ('A','Z','D+')


def build(args,g):
    memory_runs.env_for(args.work,g)
    z = g=='Z'
    source = args.work/('fixture-'+g)
    source.mkdir(exist_ok=False)
    text = scale.fixture(1000,False,z)
    if z:
        text = text.replace('using XLua;','')
    p0.text(source/'Types.cs',text)
    (source/'MemoryStudy.cs').write_bytes(PROBE.read_bytes())
    def install(base,group,out):
        if group=='D+':
            interop.stage_package(base,group,out,args.dist)
        else:
            p0.stage(base,group,out,source=(lambda p:(p/'Assets').mkdir(parents=True)) if z else None)
            if z:
                ref.install_reference(out/'project',args.checkout)
    case = argparse.Namespace(work=args.work,profile=g,unity=args.unity,step='all')
    p0.run(case,fixture=source,setup=install,engine='lua-5.3.5' if z else 'xlua',
           generate=None if g=='D+' else 'ControlBuild.Generate',editor_probe=False,launch=False)


def evidence(args,g):
    out=args.work/g
    check(report.marker(out/'build.log','XZBUILD').split('|')[1:]==['IL2CPP','Release','Minimal'],'build mismatch')
    row = dict(commit=ref.ZLUA,assembly=sha((out/'bin/GameAssembly.dll').read_bytes())) if g=='Z' else interop.capture_player(out,g,args.dist)
    assets=out/'project/Assets'
    code=(assets/'Types.cs').read_text('utf8')
    expected=scale.fixture(1000,False,g=='Z')
    if g=='Z':
        expected=expected.replace('using XLua;','')
    check(code==expected and (assets/'MemoryStudy.cs').read_bytes()==PROBE.read_bytes(),'probe drift')
    row.update(declarations=sha(code[code.index('namespace XZScale'):].encode()),probe=sha(PROBE.read_bytes()),
               assemblyBytes=(out/'bin/GameAssembly.dll').stat().st_size,
               metadataBytes=(out/'bin/Control_Data/il2cpp_data/Metadata/global-metadata.dat').stat().st_size)
    return row


def sample(args,g,n,i):
    memory_runs.env_for(args.work,g)
    out=args.work/g
    log=out/f'mem-{n}-{i}.log'
    subprocess.run([out/'bin/Control.exe',*scale_peak.FLAGS,'-logFile',log],cwd=out,
                   env=dict(os.environ,XZ_TOUCH=str(n)),check=True,timeout=120)
    check(report.marker(log,'XZRESULT')=='memory-study-ok',str(log))
    dev=report.marker(log,'XDEV').split('|')
    check(dev[:2]==[report.UNITY,'Direct3D11'] and dev[3:]==['1280','720',str(n)],'device or load')
    stages={}
    for line in log.read_text('utf8',errors='replace').splitlines():
        if line.startswith('XMEM|'):
            _,name,*values=line.split('|')
            check(name not in stages and len(values)==len(FIELDS),'invalid sample')
            stages[name]=dict(zip(FIELDS,map(int,values)))
    keys=['start','empty']+(['table','released'] if n in (16,64) else ['spread','repeat'])
    check(list(stages)==keys,'missing stage')
    if 'table' in stages:
        check(stages['table']['luaKiB']>=n*1024 and stages['released']['luaKiB']<1024,'table not resident or not released')
    print(g,n,i,stages[keys[2]]['working']/2**20,flush=True)
    return dict(log=sha(log.read_bytes()),device=dev[:-1],stages=stages)


def sweep(args):
    builds={g:evidence(args,g) for g in GROUPS}
    check(len({v['declarations'] for v in builds.values()})==1,'different types')
    data=dict(flags=scale_peak.FLAGS,builds=builds,runs={})
    devices=set()
    for n in (1000,50,16,64):
        runs=data['runs'][str(n)]={g:[] for g in GROUPS}
        for i in range(3):
            for g in GROUPS[i:]+GROUPS[:i]:
                row=sample(args,g,n,i)
                devices.add(tuple(row['device']))
                check(len(devices)==1,'device drift')
                runs[g].append(row)
        (args.work/'progress.json').write_text(json.dumps(data,indent=2)+'\n','utf8')
    check(builds=={g:evidence(args,g) for g in GROUPS},'binary drift')
    (args.work/'study.json').write_text(json.dumps(data,indent=2)+'\n','utf8')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('unity','checkout','work'):
        parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--dist',type=Path,default=ROOT/'dist/0.2.5/upm')
    parser.add_argument('--step',choices=['all','sample',*GROUPS],default='all')
    args=parser.parse_args()
    args.work=work_directory(args.work)
    args.dist=args.dist.resolve()
    for g in GROUPS:
        if args.step in ('all',g):
            build(args,g)
    if args.step in ('all','sample'):
        sweep(args)

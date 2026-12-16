"""Equal-work Win64 Release memory measurements. Uses the GC60 implementation of allocation counters."""
import argparse
import json
import os
from pathlib import Path
import subprocess

import autobuild
import interop
import p0
import report
import scale_bench
import upm
from freeze import ROOT, check, sha
from workdirs import work_directory

GROUPS = ('A','D','D+','E1','E2')


def fixture(steps=10000):
    files = scale_bench.fixture()
    source = files['AllocationProbe.cs']
    # Keep the GC60 counters and workloads, replace its entry point only.
    start = source.index('    [RuntimeInitializeOnLoadMethod')
    source = source[:start].replace('static class AllocationProbe','static partial class AllocationProbe')
    files['AllocationProbe.cs'] = source+'''    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    public static void StartMemory()
    {
#if !UNITY_EDITOR
        try { MemoryRun(); Application.Quit(0); }
        catch (Exception e) { Debug.LogError("XZFAIL|"+e); Application.Quit(1); }
#endif
    }
}
'''
    source = (ROOT/'tools/gc/MemoryProbe.cs.txt').read_text('utf8')
    anchor = 'const int Steps = 10000;'
    check(source.count(anchor)==1 and steps in (10000,1000000),'unexpected sample length')
    files['MemoryProbe.cs'] = source.replace(anchor, f'const int Steps = {steps};')
    return files


def build(args,g,steps=10000):
    env_for(args.work,g)
    src = args.work/('fixture-'+g)
    for name,body in fixture(steps).items():
        p0.text(src/name,body)
    def install(base,profile,out):
        interop.stage_package(base,profile,out,args.dist)
    a = argparse.Namespace(work=args.work,unity=args.unity,profile=g,step='all')
    p0.run(a,fixture=src,setup=install,engine='xlua',
           generate='ControlBuild.Generate' if g=='A' else None,editor_probe=False,launch=False)


def evidence(args,g,steps=10000):
    out = args.work/g
    for name,body in fixture(steps).items():
        check((out/'project/Assets'/name).read_text('utf8')==body,'changed workload '+name)
    result = interop.capture_player(out,g,args.dist)
    if g!='A':
        _,result['marker'] = autobuild.compiled_bindings(out)
    return result


def env_for(work,g):
    temp = work_directory(work/('tmp-'+g))
    temp.mkdir(parents=True,exist_ok=True)
    os.environ.update(TEMP=str(temp),TMP=str(temp),TMPDIR=str(temp),XZ_PROFILE=g,ZLUA_LUA_VERSION_ID='xlua')


def launch(args,g,tag,life=False,timeout=360):
    env_for(args.work,g)
    out = work_directory(args.work/g)
    log = out/(tag+'.log')
    check(not log.exists(),f'log already exists: {log}')
    cmd = [out/'bin/Control.exe','-batchmode','-nographics','-logFile',log]
    if life:
        cmd.append('-xzLifetime')
    print(g,tag,flush=True)
    result = subprocess.run(cmd,cwd=work_directory(out/'bin'),timeout=timeout)
    lines = log.read_text('utf8',errors='replace').splitlines()
    failures = [l for l in lines if l.startswith('XZFAIL|')]
    check(not result.returncode and not failures and 'XZRESULT|memory-ok' in lines, str(log)+' '+str(failures))
    return log


CASES = {'plain':256,'mixed':64,'rotate':256,'resident':64}
RUNS = len(GROUPS)


def parse(log,life=False,steps=10000):
    lines = log.read_text('utf8',errors='replace').splitlines()
    check(lines.count('XZRESULT|memory-ok')==1 and not any(l.startswith('XZFAIL|') for l in lines),
          'missing successful run '+str(log))
    _,version,control,positive,empty = next(l for l in lines if l.startswith('XZCONTROL|')).split('|')
    check(version==report.UNITY and int(control)>0 and int(positive)>=64000 and int(empty)>=0, 'invalid controls')
    rec = dict(log=sha(log.read_bytes()),control=int(control),positive=int(positive),empty=int(empty))
    if life:
        points = []
        for l in lines:
            if not l.startswith('XZCLOSE|'):
                continue
            _,index,alive,point = l.split('|')
            lua,managed,private = map(int,point.split(','))
            check(int(index)==len(points) and 0<=int(alive)<=int(index)+1 and
                  lua==0 and min(managed,private)>0,'invalid lifetime point')
            points.append([int(alive),managed,private])
        check(len(points)==33,'incomplete close series')
        checks = [l.split('|')[1] for l in lines if l.startswith('XZPACE|')]
        check(checks in (['ok'], ['upstream']), 'invalid GC configuration test')
        rec['pacing'] = checks[0]
        rec['close'] = points
        return rec
    loads = {}
    for l in lines:
        if not l.startswith('XZLOAD|'):
            continue
        _,case,count,n,interval,alloc,gc,start,peak,end,post,hz,p50,p99,maximum = l.split('|')
        check(case not in loads and int(n)==CASES[case] and int(count)==steps and int(interval)==25,
              'changed loop or repeated workload')
        check(min(int(alloc),int(gc))>=0 and int(hz)>0 and 0<int(p50)<=int(p99)<=int(maximum),'invalid counters')
        points = [list(map(int,k.split(','))) for k in (start,peak,end,post)]
        check(all(len(p)==3 and min(p)>0 for p in points) and
              all(x<=y for x,y in zip(points[0],points[1])),'invalid heap sample')
        loads[case] = dict(steps=int(count),width=int(n),interval=int(interval),allocated=int(alloc),
                           collections=int(gc),start=points[0],peak=points[1],end=points[2],post=points[3],
                           stepUs=[int(k)*1e6/int(hz) for k in (p50,p99,maximum)])
    check(list(loads)==list(CASES),'changed scenario order')
    close = [l for l in lines if l.startswith('XZCLOSED|')]
    check(len(close)==1 and close[0].split('|')[1] in ('True','False'),'missing close observation')
    rec.update(loads=loads,weakAlive=close[0].split('|')[1]=='True')
    return rec


def measure(args):
    builds = {g:evidence(args,g) for g in GROUPS}
    proof = args.work/'timed.json'
    if proof.exists():
        check(json.loads(proof.read_text('utf8'))==builds,'binary changed')
    else:
        check(not list(args.work.glob('*/series-*.log')),'unstamped logs')
        p0.text(proof,json.dumps(builds,indent=2)+'\n')
    for i in range(RUNS):
        for g in GROUPS[i:]+GROUPS[:i]:
            for label,life in [('load',False),('life',True)]:
                tag = f'series-{i}-{label}'
                log = args.work/g/(tag+'.log')
                if not log.exists():
                    launch(args,g,tag,life)
                parse(log,life)
    check(builds=={g:evidence(args,g) for g in GROUPS},'inputs drifted')


def collect(args):
    builds = {g:evidence(args,g) for g in GROUPS}
    check(json.loads((args.work/'timed.json').read_text('utf8'))==builds,'changed player')
    samples = {}
    for g in GROUPS:
        pairs = []
        for i in range(RUNS):
            run = args.work/g
            load = parse(run/f'series-{i}-load.log')
            life = parse(run/f'series-{i}-life.log',True)
            check(life['pacing']==('upstream' if g=='A' else 'ok'),'missing pacing checks '+g)
            pairs.append(dict(load=load,life=life))
        samples[g] = pairs
    doc = dict(unity=report.UNITY,platform='Win64 IL2CPP Release',runs=RUNS,
               fixtures={k:sha(v.encode('utf8')) for k,v in fixture().items()},
               builds=builds,samples=samples)
    p0.text(args.work/'memory.json',json.dumps(doc,indent=2)+'\n')
    p0.text(args.work/'Memory.csv',csv_report(doc))
    verify_pressure(doc)
    return doc


def verify_pressure(doc):
    """Workload budgets, not production limits. Report raw data even if a budget fails."""
    from statistics import median
    for g in GROUPS[1:]:
        for run in doc['samples'][g]:
            for case in ('mixed','resident'):
                row = run['load']['loads'][case]
                check(row['peak'][0]-row['start'][0] < 2048,g+' Lua pressure: '+case)
                check(abs(row['post'][0]-row['start'][0]) < 64,g+' Lua retention: '+case)
    for case in ('mixed','resident'):
        def mid(g,key):
            return median(p['load']['loads'][case][key] for p in doc['samples'][g])
        check(mid('A','collections')>0,'missing allocating control: '+case)
        for g in GROUPS[1:]:
            # D uses the upstream plugin and still allocates at some crossings.
            ratio = 0.10 if g=='D' else 0.01
            check(mid(g,'allocated')<mid('A','allocated')*ratio,g+' allocation regression: '+case)
            check(mid(g,'collections')<mid('A','collections')*ratio,g+' collection regression: '+case)


def summary(doc):
    """Medians of per-process measurements. Keep absolute snapshots separate from cumulative bytes."""
    from statistics import median
    for case in CASES:
        baseline = None
        for g in GROUPS:
            runs = [sample['load']['loads'][case] for sample in doc['samples'][g]]
            def value(field,index=None):
                return median(row[field] if index is None else row[field][index] for row in runs)
            alloc = value('allocated')
            gc = value('collections')
            if g=='A':
                baseline = alloc,gc
            yield dict(case=case,profile=g,steps=value('steps'),managedAllocatedB=alloc,
                       managedSavedVsXLuaB=baseline[0]-alloc,collections=gc,
                       collectionsSavedVsXLua=baseline[1]-gc,
                       luaStartKiB=value('start',0),luaPeakKiB=value('peak',0),
                       luaMaxPeakKiB=max(row['peak'][0] for row in runs),luaPostKiB=value('post',0),
                       managedPeakB=value('peak',1),managedPostB=value('post',1),
                       privateStartB=value('start',2),privatePeakB=value('peak',2),privatePostB=value('post',2),
                       stepP50us=value('stepUs',0),stepP99us=value('stepUs',1),
                       worstStepUs=max(row['stepUs'][2] for row in runs))


def csv_report(doc):
    import io
    import csv
    rows = list(summary(doc))
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream,fieldnames=list(rows[0]),lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


def stress(args,g):
    # Same scripts, stack checks and sampling cadence, with longer intervals between drains.
    steps = 1000000
    build(args,g,steps)
    before = evidence(args,g,steps)
    data = parse(launch(args,g,'stress',timeout=5400),steps=steps)
    check(before==evidence(args,g,steps),'stress player changed')
    doc = dict(unity=report.UNITY,profile=g,build=before,
               fixtures={k:sha(v.encode('utf8')) for k,v in fixture(steps).items()},sample=data)
    p0.text(args.work/'stress.json',json.dumps(doc,indent=2)+'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=['all','measure','collect',*GROUPS])
    parser.add_argument('--work',required=True,type=Path)
    parser.add_argument('--unity',type=Path)
    parser.add_argument('--dist',type=Path,default=ROOT/'dist'/upm.VERSION/'upm')
    parser.add_argument('--stress',action='store_true',help='one dedicated player with one million steps per case')
    args = parser.parse_args()
    args.work = work_directory(args.work)
    args.dist = args.dist.resolve()
    if args.stress:
        if args.profile not in GROUPS or args.unity is None:
            parser.error('--stress requires a single profile and --unity')
        return stress(args,args.profile)
    if args.profile not in ('measure','collect'):
        if args.unity is None:
            parser.error('--unity required to build players')
        for g in (GROUPS if args.profile=='all' else [args.profile]):
            build(args,g)
            print(evidence(args,g))
    if args.profile in ('all','measure'):
        measure(args)
    if args.profile in ('all','measure','collect'):
        collect(args)


if __name__=='__main__':
    main()

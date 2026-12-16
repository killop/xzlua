"""Run the GC60 workloads with the generated bindings on both hosts."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess

import autobuild
import bench60
import gc60
import gc_report
import interop
import p0
import report
from freeze import ROOT, check, sha
from workdirs import TEST_ROOT, work_directory


def fixture():
    files = gc60.sources(False)
    probe = files['AllocationProbe.cs']
    # GC60 also runs against an unmodified xLua source tree. Cross the
    # assembly boundary once, before allocation and retention sampling.
    anchor = 'int top = LuaAPI.lua_gettop(env.L);'
    check(probe.count(anchor)==1,'GC60 stack snapshot changed')
    probe = probe.replace(anchor, '''var state = (IntPtr)typeof(LuaEnv).GetField("rawL",
            System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic).GetValue(env);
        int top = LuaAPI.lua_gettop(state);''').replace('LuaAPI.lua_gettop(env.L)','LuaAPI.lua_gettop(state)')
    tag = 'Sample(id.ToString(), n, body);'
    check(probe.count(tag)==1,'GC60 Row changed')
    # Time identical delegates outside the allocation counter interval.
    files['AllocationProbe.cs'] = probe.replace(tag,tag+'''
        if (Environment.GetEnvironmentVariable("XZ_SCALE_TIMING") != "1") return;
        int steps = id == 38 ? 3 : id == 39 || id == 59 ? 10 : id == 60 ? 256 : 10000;
        var times = new long[Rounds];
        body(steps);
        for (int i=0;i<times.Length;++i)
        {
            long start=System.Diagnostics.Stopwatch.GetTimestamp();
            body(steps);
            times[i]=System.Diagnostics.Stopwatch.GetTimestamp()-start;
        }
        Debug.Log($"XZTIME|{id}|{steps}|{System.Diagnostics.Stopwatch.Frequency}|{string.Join(",",times)}");
''')
    return files


def build(args):
    group=args.profile
    src=args.work/('fixture-'+group)
    for name,text in fixture().items():
        p0.text(src/name,text)
    def setup(base,profile,out):
        interop.stage_package(base,profile,out,args.dist)
    manual=group=='A'
    args.step='all'
    p0.run(args,setup=setup,fixture=src,engine='xlua',generate='ControlBuild.Generate' if manual else None,
           editor_probe=False,launch=False)


def evidence(args,group):
    out=args.work/group
    for name,text in fixture().items():
        check((out/'project/Assets'/name).read_text('utf8')==text, 'changed workload '+name)
    entry=interop.capture_player(out,group,args.dist)
    if group!='A':
        _,entry['marker']=autobuild.compiled_bindings(out)
    return entry


def samples(path,host):
    gc=gc_report.parse(path,'editor' if host=='editor' else 'release')
    values=[]
    for line in path.read_text('utf8',errors='replace').splitlines():
        if not line.startswith('XZTIME|'):
            continue
        _,key,n,freq,times=line.split('|')
        ticks=list(map(int,times.split(',')))
        check(len(ticks)==5 and min(ticks)>0 and int(n)>0 and int(freq)>0 and int(key)==len(values)+1,
              'invalid timing row')
        values.append(median(ticks)*1e9/int(freq)/int(n))
    check(len(values)==60,'missing timing rows')
    channel=gc['events' if host=='editor' else 'bytes']
    return values,[channel[str(i)] for i in range(1,61)]


def parse(path,host):
    values,batches = samples(path,host)
    return values,list(map(max,batches))


def run(args,g,host,k):
    out=args.work/g
    log=out/f'{host}-{k}.log'
    temp=args.work/('tmp-'+g)
    env=dict(os.environ,XZ_SCALE_TIMING='1',XZ_PROFILE=g,TEMP=str(temp),TMPDIR=str(temp),TMP=str(temp))
    command=[out/'bin/Control.exe'] if host=='player' else [
        args.unity.resolve(),'-quit','-job-worker-count','3','-projectPath',out/'project',
        '-buildTarget','Win64','-executeMethod','AllocationProbe.Run']
    print(g,host,k,flush=True)
    if not log.with_suffix('.seconds').exists():
        import time
        start=time.monotonic()
        subprocess.run([*command,'-batchmode','-nographics','-logFile',log],check=True,timeout=600,cwd=out,env=env)
        elapsed=time.monotonic()-start
        result=samples(log,host)
        p0.text(log.with_suffix('.seconds'),str(elapsed))
        return result
    return samples(log,host)


def measure(args):
    groups=gc60.PROFILES
    stamps={g:evidence(args,g) for g in groups}
    # Interrupted sessions can be resumed only with the exact same inputs.
    proof=args.work/'timed-builds.json'
    if proof.exists():
        check(json.loads(proof.read_text('utf8'))==stamps,'timed build changed')
    else:
        check(not any(path for g in groups for host in ('editor','player')
                      for path in (args.work/g).glob(host+'-*.seconds')), 'unknown evidence')
        p0.text(proof,json.dumps(stamps,indent=2)+'\n')
    data=dict(builds=stamps,runs=args.runs)
    batches={}
    for host in ('player','editor'):
        runs={g:[] for g in groups}
        for k in range(args.runs):
            for g in groups if k%2==0 else reversed(groups):
                runs[g].append(run(args,g,host,k))
        result=data[host]={}
        batches[host]={g:[samples for _,samples in runs[g]] for g in groups}
        for g in groups:
            ns=[median(row[0][i] for row in runs[g]) for i in range(60)]
            allocations=[max(map(max,col)) for col in zip(*batches[host][g])]
            speed=[a/b for a,b in zip(result['A']['ns'] if g!='A' else ns,ns)]
            result[g]=dict(ns=ns,speed=speed,gc=allocations,mean=math.exp(sum(map(math.log,speed))/60))
            print(host,g,round(result[g]['mean'],3),allocations.count(0),flush=True)
    check(stamps=={g:evidence(args,g) for g in groups},'build changed during run')
    p0.text(args.work/'timings.json',json.dumps(data,indent=2)+'\n')
    p0.text(args.work/'batches.json',json.dumps(batches,separators=(',',':'))+'\n')
    options=dict(mode='w',encoding='utf-8-sig',newline='')
    with (args.work/'Scale60.csv').open(**options) as times, (args.work/'GC60.csv').open(**options) as gc:
        writer,counts=csv.writer(times),csv.writer(gc)
        labels=['xLua' if g=='A' else g for g in groups]
        writer.writerow(['编号','场景','运行环境',*labels])
        counts.writerow(['编号','场景','运行环境','每批单位',*labels])
        for i,name in enumerate(bench60.TITLES):
            for h in ('editor','player'):
                writer.writerow([i+1,name,h,*[f"{data[h][g]['speed'][i]:.3f}×" for g in groups]])
                counts.writerow([i+1,name,h,'events' if h=='editor' else 'bytes',
                                 *[data[h][g]['gc'][i] for g in groups]])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=[*gc60.PROFILES,'measure'])
    parser.add_argument('--work',required=True,type=Path)
    parser.add_argument('--unity',required=True,type=Path)
    parser.add_argument('--dist',type=Path,default=ROOT/'dist/auto')
    parser.add_argument('--runs',type=int,default=3)
    args=parser.parse_args()
    args.work=work_directory(args.work)
    check(args.work.is_relative_to(TEST_ROOT.resolve()) and args.runs>0,'use test/ and positive runs')
    temp=args.work/('tmp-'+args.profile)
    temp.mkdir(parents=True,exist_ok=True)
    os.environ.update(TEMP=str(temp),TMP=str(temp),TMPDIR=str(temp))
    if args.profile=='measure':
        measure(args)
    else:
        build(args)
        print(evidence(args,args.profile))

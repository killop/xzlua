"""Run isolated Mono binding A/B tests using a verified 60-case project."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import time

import p0
import parity
import scale_bench
import sources
import upm
from freeze import ROOT, check, sha
from workdirs import work_directory

SOURCE=ROOT/'tools/mono'
CASES=('original','entry','emit','both','shared')
ROUNDS=2*len(CASES)


def replace(path,old,new):
    data=path.read_bytes()
    newline=b'\r\n' if b'\r\n' in data else b'\n'
    def encode(s):
        return s.encode('utf8').replace(b'\n',newline)
    check(data.count(encode(old))==1, 'unexpected experiment input '+str(path))
    path.write_bytes(data.replace(encode(old),encode(new)))


def adapt(project,variant):
    runtime=project/'XZLua/Runtime'
    xz=runtime/'XZLua'
    bind=xz/'Binding.cs'
    slot=variant in ('entry','both')
    emit=variant in ('emit','both')
    adapter=(SOURCE/'Adapters.cs.txt').read_text('utf8')
    if not emit:
        adapter=adapter[:adapter.index('    public abstract partial class')] + adapter[adapter.index('    public partial class ObjectTranslator'):]
    if not slot:
        adapter=adapter[:adapter.index('    public partial class ObjectTranslator')]+'}\n'
    (xz/'TrialAdapter.cs').write_text(adapter,encoding='utf8',newline='\n')

    if slot or variant=='shared':
        # Move the original one-candidate check verbatim to one shared helper.
        text=bind.read_text('utf8')
        point=text.index('                if (only.FixedTop')
        tail=text.index('\n            }',point)
        checks=text[point:tail]
        replace(bind,checks,'                return CheckSingle(L,top,only);')
        anchor='        OverloadMethodWrap SelectInputs(IntPtr L, int top)'
        replace(bind,anchor,'        OverloadMethodWrap CheckSingle(IntPtr L, int top, OverloadMethodWrap only)\n        {\n'+
                checks+'\n        }\n\n'+anchor)
    if variant=='shared':
        # The immutable single candidate can itself be the promoted entry.
        replace(bind,'var selected = SelectInputs(L, top);',
                'var selected = single != null ? CheckSingle(L,top,single) : SelectInputs(L,top);')
    if slot:
        replace(bind,'                OnPrepared(state);',
                '                OnPrepared(state);\n                single?.Promote(registeredSlot,this);')
        method=runtime/'MethodWarpsCache.cs'
        replace(method,'internal int Call(RealStatePtr L, int top)',
                'internal int Call(RealStatePtr L, int top, OverloadMethodWrap known = null)')
        replace(method,'var selected = Select(L,top);',
                'var selected = known == null ? Select(L,top) : CheckKnown(L,top,known);')
        replace(runtime/'StaticLuaCallbacks.cs','return callback.Target is MethodWrap method ? method.Call(L,top) : callback(L);',
                'if (callback.Target is PreparedEntry ready) return ready.Call(L,top);\n'
                '                return callback.Target is MethodWrap method ? method.Call(L,top) : callback(L);')
    if emit:
        # Only ordinary typed functions and procedures change. Out pairs,
        # constructors, failed OpenDelegate binds and reflection stay intact.
        path=xz/'SignatureCalls.cs'
        body=path.read_text('utf8')
        found=0
        for item in re.findall(r'protected static Invoke (?:Function|Procedure).*?\n        \}',body,re.S):
            names=re.findall(r'var (\w+) = inputs.Reader',item)
            writer='write' if 'var write =' in item else 'null'
            args=', '.join(['m',writer,*names])
            start=item.index('return s =>')
            replace(path,item,item[:start]+'return Compile('+args+');\n        }')
            found+=1
        check(found==10,'signature factory count changed')


def stage(original,out,variant,suite):
    work_directory(original)
    work_directory(out).mkdir(parents=True,exist_ok=False)
    project=out/'project'
    for name in ('Assets','Packages','ProjectSettings','XZLua'):
        shutil.copytree(original/'project'/name,project/name)
    if suite=='bench':
        shutil.copyfile(SOURCE/'EditorTrial.cs.txt',project/'Assets/Editor/EditorTrial.cs')
    adapt(project,variant)
    sources.save(out/'input.json',dict(variant=variant,content=upm.digest(upm.manifest(project/'XZLua'))))


def invoke(unity,out,suite,tag):
    tmp=work_directory(out/'tmp')
    tmp.mkdir(exist_ok=True)
    env=dict(os.environ,TEMP=str(tmp),TMP=str(tmp),TMPDIR=str(tmp),XZ_PROFILE='E2',
             ZLUA_LUA_VERSION_ID='xlua',XZ_SCALE_TIMING='1')
    log=out/(tag+'.log')
    cmd=[unity,'-quit','-job-worker-count','3','-projectPath',out/'project','-buildTarget','Win64']
    if tag!='import':
        cmd+=['-executeMethod','EditorTrial.Run' if suite=='bench' else 'XZControl.ParityProbe.Run']
    print(out.name,suite,tag,flush=True)
    start=time.monotonic()
    result=subprocess.run([*cmd,'-batchmode','-nographics','-logFile',log],cwd=out,env=env,timeout=600)
    raw=log.read_text('utf8',errors='replace')
    if result.returncode and p0.extractor_failure(raw):
        p0.archive_extractor_log(log)
        result=subprocess.run([*cmd,'-batchmode','-nographics','-logFile',log],cwd=out,env=env,timeout=600)
        raw=log.read_text('utf8',errors='replace')
    check(not result.returncode and 'XZFAIL|' not in raw and 'error CS' not in raw,str(log))
    (out/(tag+'.seconds')).write_text(str(time.monotonic()-start))
    return log


def parse(out,variant,tag):
    log=out/(tag+'.log')
    raw=log.read_text('utf8',errors='replace')
    ns,gc=scale_bench.parse(log,'editor')
    first=[list(map(int,s.split('|')[1:])) for s in raw.splitlines() if s.startswith('XZFIRST|')]
    check(len(first)==9 and all(i==v[0] and min(v[1:])>0 for i,v in enumerate(first)),'cold sample')
    events=[int(s.split('|')[1]) for s in raw.splitlines() if s.startswith('XZBINDGC|')]
    check(len(events)==5 and min(events)>0 and max(events)<16384,'first use GC data')
    counts=[s for s in raw.splitlines() if s.startswith('XZTRIAL|')]
    check(len(counts)==1,'trial counters')
    _,slots,emits=counts[0].split('|')
    check((int(slots)>0)==(variant in ('entry','both')) and (int(emits)>0)==(variant in ('emit','both')),
          'trial did not execute the requested path')
    return dict(ns=ns,gc=gc,firstUs=[1e6*v[2]/v[1] for v in first],firstEvents=events,
                slots=int(slots),compiled=int(emits))


def order(i):
    # Across five rounds, each variant occurs once at each position.
    pos=i%len(CASES)
    cases=CASES[pos:]+CASES[:pos]
    return cases if i<len(CASES) else cases[::-1]


def run_samples(work,unity,first=0):
    samples={case:[] for case in CASES}
    stamps={}
    for case in CASES:
        out=work_directory(work/case)
        data=json.loads((out/'input.json').read_text('utf8'))
        check(data['variant']==case,'variant changed')
        for name,body in scale_bench.fixture().items():
            check((out/'project/Assets'/name).read_text('utf8')==body,'workload changed '+name)
        check((out/'project/Assets/Editor/EditorTrial.cs').read_bytes()==(SOURCE/'EditorTrial.cs.txt').read_bytes(),
              'instrumentation drift')
        stamps[case]=upm.digest(upm.manifest(out/'project/XZLua'))
        installed=upm.manifest(out/'project/XZLua')
        # Unity creates a .meta for the extra test source during import.
        installed.pop('Runtime/XZLua/TrialAdapter.cs.meta',None)
        check(data['content']==upm.digest(installed),'variant changed after staging '+case)
    if first:
        prior=json.loads((work/'samples.json').read_text('utf8'))
        check(stamps==prior['stamps'],'input changed between series')
        samples=prior['samples']
        for name in CASES:
            check(samples[name]==[parse(work/name,name,'round-'+str(i)) for i in range(first)],
                  'earlier round changed')
    for i in range(first,ROUNDS):
        for case in order(i):
            out=work/case
            tag='round-'+str(i)
            invoke(unity,out,'bench',tag)
            samples[case].append(parse(out,case,tag))
    for case in CASES:
        check(stamps[case]==upm.digest(upm.manifest(work/case/'project/XZLua')),'changed during run')
    sources.save(work/'samples.json',dict(stamps=stamps,samples=samples))


def verify_variant(unity,source,out,variant,expected):
    import report
    stage(source,out,variant,'parity')
    log=invoke(unity,out,'parity','editor')
    check(report.marker(log,'XZRESULT')=='parity-ok' and report.marker(log,'XZBINDING')=='2|ok',
          'failed binding checks '+variant)
    stats=parity.check_paths(report.marker(log,'XZPARITY'),'E2','editor')
    rows=parity.read_cases(log.read_text('utf8',errors='replace'))
    check(not parity.differences({'E2/editor':rows,'D/editor':expected}), 'parity drift '+variant)
    check(rows==expected, 'observable results changed '+variant)
    digest=sha('\n'.join(k+'|'+v for k,(v,_) in rows.items()).encode())
    return dict(stats,observations=digest,cases=len(rows))


def controls(work,unity,original,dist):
    from concurrent.futures import ThreadPoolExecutor
    samples={}
    info=parity.capture(original,'E2',dist,samples)
    def run(variant):
        return verify_variant(unity,original,work/variant,variant,samples['E2/editor'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=dict(zip(CASES,pool.map(run,CASES)))
    sources.save(work/'checks.json',dict(reference=info['package'],variants=results))


def aggregate(doc,xlua):
    """Use the same per-process, then cross-process medians as GC60."""
    samples=doc['samples']
    result={}
    for case in CASES:
        runs=samples[case]
        check(len(runs)==ROUNDS and all(len(v['ns'])==len(v['gc'])==60 for v in runs),
              'incomplete matrix')
        ns=[median(v['ns'][i] for v in runs) for i in range(60)]
        base=result['original']['ns'] if result else ns
        speed=[a/b for a,b in zip(base,ns)]
        relative=[a/b for a,b in zip(xlua,ns)]
        paired=[math.exp(sum(math.log(a/b) for a,b in zip(baseline['ns'],r['ns']))/60)
                for baseline,r in zip(samples['original'],runs)]
        result[case]=dict(ns=ns,vsOriginal=speed,vsXlua=relative,
                          gc=[max(v['gc'][i] for v in runs) for i in range(60)],
                          firstUs=median(v['firstUs'][0] for v in runs),
                          rebindUs=median(median(v['firstUs'][1:]) for v in runs),
                          bindEvents=median(median(v['firstEvents']) for v in runs),
                          mean=math.exp(sum(map(math.log,speed))/60),
                          paired=paired,pairedMedian=median(paired))
    return result


def export(work,matrix):
    import bench60
    import csv
    doc=json.loads((work/'samples.json').read_text('utf8'))
    baseline=json.loads((matrix/'timings.json').read_text('utf8'))
    summary=aggregate(doc,baseline['editor']['A']['ns'])
    sources.save(work/'summary.json',summary)
    with (work/'Editor60.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['编号','场景','xLua',*CASES,*[case+' / original' for case in CASES[1:]],
                         *[case+' ns' for case in CASES]])
        for i,name in enumerate(bench60.TITLES):
            writer.writerow([i+1,name,'1.000×',*[f"{summary[k]['vsXlua'][i]:.3f}×" for k in CASES],
                            *[f"{summary[k]['vsOriginal'][i]:.3f}×" for k in CASES[1:]],
                            *[f"{summary[k]['ns'][i]:.3f}" for k in CASES]])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bench',required=True,type=Path,help='scale_bench.py work folder with E2')
    parser.add_argument('--parity',required=True,type=Path,help='parity.py work folder with E2')
    parser.add_argument('--dist',required=True,type=Path)
    parser.add_argument('--work',required=True,type=Path)
    parser.add_argument('--unity',required=True,type=Path)
    args=parser.parse_args()
    args.bench=work_directory(args.bench)
    args.parity=work_directory(args.parity)
    work=work_directory(args.work)
    check(not work.exists(),'use a new directory')
    evidence=scale_bench.evidence(argparse.Namespace(work=args.bench,dist=args.dist),'E2')
    check(evidence['package']==parity.capture(args.parity/'E2','E2',args.dist,{})['package'],
          'different E2 packages')
    unity=args.unity.resolve()
    for variant in CASES:
        out=work/'bench'/variant
        stage(args.bench/'E2',out,variant,'bench')
        invoke(unity,out,'bench','pilot')
        parse(out,variant,'pilot')
    run_samples(work/'bench',unity)
    controls(work/'controls',unity,args.parity/'E2',args.dist)
    export(work/'bench',args.bench)


if __name__=='__main__':
    main()

"""Profile Editor boundary costs and replay one shared type-check experiment."""
import argparse
import csv
import json
from pathlib import Path
import os
import shutil
import subprocess
import time
from statistics import geometric_mean, median

import bench60
from freeze import check, sha, ROOT
from mono_trials import replace
import p0
import parity
import report
import scale_bench
import sources
import upm
from workdirs import work_directory

SOURCE = ROOT/'tools/mono'
GROUPS = ('A','D','D+','E1','E2')
COMMON = 'lua builtin add take cachedAdd cachedTake field prop'.split()
PROBES = 'direct directSink find slot id safe fast receiver numCheck numRead numBody numReadOnly objRecv objTag objType objCheck objRead objBody objReadOnly objOnce'.split()
STEPS = [
    ('slot','direct'),('find','directSink'),('id','slot'),('safe','id'),('safe','fast'),
    ('receiver','safe'),('numCheck','receiver'),('numRead','numCheck'),
    ('numBody','numReadOnly'),('cachedAdd','numBody'),('add','cachedAdd'),
    ('objTag','objRecv'),('objType','objTag'),('objCheck','objType'),
    ('objCheck','objRecv'),('objRead','objCheck'),('objBody','objReadOnly'),
    ('objBody','objOnce'),('cachedTake','objBody'),('take','cachedTake')]


def parse_cost(log,group):
    rows = {}
    check(report.marker(log,'XZRESULT')=='boundary-ok','missing success '+str(log))
    for line in log.read_text('utf8',errors='replace').splitlines():
        if line.startswith('XZCOST|'):
            _,name,count,hz,encoded = line.split('|')
            ticks = list(map(int,encoded.split(',')))
            check(name not in rows and int(count)==40000 and int(hz)>0 and len(ticks)==7 and min(ticks)>0,
                  'invalid cost sample '+line)
            rows[name] = [1e9*x/int(count)/int(hz) for x in ticks]
    check(list(rows)==COMMON+([] if group=='A' else PROBES),'missing or reordered rows '+str(log))
    return rows


def series(samples):
    # Take one median per process. Subtract within each process first.
    values = {k:[median(row[k]) for row in samples] for k in samples[0]}
    for a,b in STEPS:
        if a in values and b in values:
            values[a+'-'+b] = [x-y for x,y in zip(values[a],values[b])]
    return values


def costs(work):
    return {g:[parse_cost(work/g/('cost%d.log'%i),g) for i in range(5)] for g in GROUPS}


def single_tag(project):
    target = project/'XZLua/Runtime/ObjectCasters.cs'
    check(sha(target.read_bytes()) == 'c315bb1342fa33e146ecf2bcf759d9ed4248eb1471e1183057fbb3b2503f031f',
          'experiment requires the original 0.2.1 checker')
    text = target.read_text('utf8')
    start = text.index('        private ObjectCheck genChecker(')
    stop = text.index('        public ObjectCheck genNullableChecker',start)
    replace(target, text[start:stop], (SOURCE/'SingleTag.cs.txt').read_text('utf8')+'\n')


def outer(group):
    define = '' if group=='A' else '#define XZ_BOUNDARY\n'
    return (define+(SOURCE/'BoundaryRun.cs.txt').read_text('utf8')).encode('utf8')


def copy_project(original,out):
    work_directory(original)
    work_directory(out).mkdir(parents=True,exist_ok=False)
    project=out/'project'
    for name in ('Assets','Packages','ProjectSettings','XZLua'):
        src=original/'project'/name
        if name!='XZLua' or src.exists():
            shutil.copytree(src,project/name)
    return project


def invoke_editor(unity,out,profile,tag,method=None):
    tmp=work_directory(out/'tmp')
    tmp.mkdir(exist_ok=True)
    env=dict(os.environ,TEMP=str(tmp),TMP=str(tmp),TMPDIR=str(tmp),XZ_PROFILE=profile,
             ZLUA_LUA_VERSION_ID='xlua',XZ_SCALE_TIMING='1')
    log=out/(tag+'.log')
    cmd=[unity,'-quit','-job-worker-count','3','-projectPath',out/'project','-buildTarget','Win64']
    if method:
        cmd+=['-executeMethod',method]
    print(out.name,method or 'import',tag,flush=True)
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


def within_process(args):
    # Switch only when building a new environment's checker. No branch per invocation.
    out = args.work/'paired'
    project = copy_project(args.bench/'E1',out)
    target = project/'XZLua/Runtime/ObjectCasters.cs'
    declaration = '        private ObjectCheck genChecker(Type type)'
    trial = (SOURCE/'SingleTag.cs.txt').read_text('utf8').replace('genChecker(', 'Trial(')
    replace(target,declaration,trial+'''
        public static bool UseTrial;
        private ObjectCheck genChecker(Type type) => UseTrial ? Trial(type) : Reference(type);
        private ObjectCheck Reference(Type type)''')
    (project/'Assets/Editor/Within.cs').write_text('''public static class Within
{
    public static void Run()
    {
        for (int i=0; i<16; ++i)
        {
            bool use = i%4 == 1 || i%4 == 2;
            XLua.ObjectCheckers.UseTrial = use;
            UnityEngine.Debug.Log($"XZPAIR|{i}|{use}");
            AllocationProbe.Run();
        }
    }
}
''',encoding='utf8')
    invoke_editor(args.unity,out,'E1','paired','Within.Run')


def pairs(work):
    out = work/'paired'
    raw = (out/'paired.log').read_text('utf8',errors='replace')
    blocks = raw.split('\nXZPAIR|')[1:]
    check(len(blocks)==16,'missing same-process trials')
    runs = {'reference':[], 'tag':[]}
    for i,block in enumerate(blocks):
        use = i%4 in (1,2)
        check(block.splitlines()[0]==f'{i}|{use}','unexpected trial order')
        log = out/f'section-{i}.log'
        log.write_text(block,encoding='utf8')
        runs['tag' if use else 'reference'].append(scale_bench.parse(log,'editor'))
    return runs


def prepare(args):
    for g in GROUPS:
        project = copy_project(args.bench/g,args.work/g)
        (project/'Assets/Editor/BoundaryRun.cs').write_bytes(outer(g))
        if g!='A':
            shutil.copyfile(SOURCE/'BoundaryProbe.cs.txt',project/'XZLua/Runtime/XZLua/BoundaryProbe.cs')
            single_tag(copy_project(args.bench/g,args.work/'matrix'/g))
            single_tag(copy_project(args.parity/g,args.work/'parity'/g))
        copy_project(args.bench/g,args.work/'reference'/g)


def verify(args):
    builds = json.loads((args.bench/'timings.json').read_text('utf8'))['builds']
    controls = {}
    for g in GROUPS:
        package = scale_bench.evidence(argparse.Namespace(work=args.bench,dist=args.dist),g)
        check(package==builds[g],'reference changed '+g)
        if g!='A':
            info = parity.capture(args.parity/g,g,args.dist,controls)
            check(info['package']==package['package'],'parity package changed '+g)
        for arm in (['','reference'] if g=='A' else ['','reference','matrix','parity']):
            src = (args.parity if arm=='parity' else args.bench)/g/'project'
            dst = args.work/arm/g/'project'
            for folder in (['Assets'] if g=='A' else ['Assets','XZLua']):
                expected = upm.manifest(src/folder)
                actual = upm.manifest(dst/folder)
                if not arm:
                    filename,body = (('Editor/BoundaryRun.cs',outer(g)) if folder=='Assets' else
                        ('Runtime/XZLua/BoundaryProbe.cs',(SOURCE/'BoundaryProbe.cs.txt').read_bytes()))
                    expected[filename] = sha(body)
                    actual.pop(filename+'.meta',None)
                elif arm in ('matrix','parity') and folder=='XZLua':
                    expected['Runtime/ObjectCasters.cs'] = TAG_HASH
                check(expected==actual,f'changed inputs {g}/{arm}/{folder}')
    return builds,controls


def run(args):
    def launch(g,arm,tag='import',method=None):
        invoke_editor(args.unity,args.work/arm/g,g,tag,method)
    for g in GROUPS:
        launch(g,'')
    for i in range(5):
        for g in GROUPS[i:]+GROUPS[:i]:
            launch(g,'',f'cost{i}','BoundaryRun.Run')
    for g in GROUPS[1:]:
        launch(g,'parity','check','XZControl.ParityProbe.Run')
    for g in GROUPS:
        for arm in arms(g):
            launch(g,arm)
    measure(args)
    within_process(args)


def measure(args,first=0):
    for i in range(first,ROUNDS):
        start = i % len(GROUPS)
        for g in GROUPS[start:]+GROUPS[:start]:
            for arm in arms(g)[::(-1 if i%2 else 1)]:
                invoke_editor(args.unity,args.work/arm/g,g,f'bench{i}','AllocationProbe.Run')


TAG_HASH = '72a34714a3dd909cfe4097903481795ef9200e164507e5d8d6de6ba2fc030a37'
ROUNDS = 6


def arms(g):
    return ('reference',) if g=='A' else ('reference','matrix')


def behavior(work,controls):
    result = {}
    for g in GROUPS[1:]:
        log = work/'parity'/g/'check.log'
        check(report.marker(log,'XZRESULT')=='parity-ok' and report.marker(log,'XZBINDING')=='2|ok',str(log))
        stats = parity.check_paths(report.marker(log,'XZPARITY'),g,'editor')
        rows = parity.read_cases(log.read_text('utf8',errors='replace'))
        check(rows==controls[g+'/editor'],'observable results changed '+g)
        digest = sha('\n'.join(k+'|'+v for k,(v,_) in rows.items()).encode())
        result[g] = dict(**stats,observations=digest,cases=len(rows))
    return result


def aggregate(runs):
    expected = [g+('-tag' if arm=='matrix' else '') for g in GROUPS for arm in arms(g)]
    check(set(runs)==set(expected),'missing groups')
    output = {}
    for key in expected:
        rows = runs[key]
        check(len(rows)==ROUNDS and all(len(n)==len(gc)==60 and min(n)>0 for n,gc in rows),
              'incomplete benchmark '+key)
        ns = [median(col) for col in zip(*(row[0] for row in rows))]
        gc = [max(col) for col in zip(*(row[1] for row in rows))]
        x = [a/b for a,b in zip(output['A']['ns'] if key!='A' else ns,ns)]
        data = output[key] = dict(ns=ns,events=gc,speed=x,mean=geometric_mean(x),wins=sum(v>1 for v in x))
        if key.endswith('-tag'):
            paired = [[a/b for a,b in zip(before[0],after[0])] for before,after in zip(runs[key[:-4]],rows)]
            data.update(paired=[geometric_mean(v) for v in paired],casePairs=list(map(list,zip(*paired))))
    return output


def export(args):
    work = args.work
    builds,controls = verify(args)
    raw = costs(work)
    runs = {g+('-tag' if arm=='matrix' else ''):[
            scale_bench.parse(work/arm/g/f'bench{i}.log','editor') for i in range(ROUNDS)]
            for g in GROUPS for arm in arms(g)}
    evidence = dict(builds=builds,tag=TAG_HASH,behavior=behavior(work,controls),boundary=raw,bench=runs,pairedE1=pairs(work))
    sources.save(work/'samples.json',evidence)
    stats = aggregate(runs)
    ns = {g:series(rows) for g,rows in raw.items()}
    with (work/'Boundary.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['每次调用 ns','xLua',*GROUPS[1:]])
        for name in ns['E2']:
            writer.writerow([name,*[f'{median(rows[name]):.2f}' if name in rows else '' for rows in ns.values()]])
    with (work/'Editor60.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['编号','场景','xLua',*list(stats)[1:],
                         *[key+' ns' for key in stats],*[key+' GC.Alloc' for key in stats]])
        for i,name in enumerate(bench60.TITLES):
            writer.writerow([i+1,name,*[f"{v['speed'][i]:.4f}×" for v in stats.values()],
                             *[f"{v['ns'][i]:.3f}" for v in stats.values()],
                             *[v['events'][i] for v in stats.values()]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('bench','parity','work','unity','dist'):
        parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--export-only',action='store_true')
    args = parser.parse_args()
    args.work = work_directory(args.work)
    args.bench = work_directory(args.bench)
    args.parity = work_directory(args.parity)
    args.unity = args.unity.resolve()
    args.dist = args.dist.resolve()
    if not args.export_only:
        check(not args.work.exists(),'use a new test directory')
        prepare(args)
        verify(args)
        run(args)
    export(args)


if __name__=='__main__':
    main()

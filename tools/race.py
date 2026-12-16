"""Serial Win64 controls. Always report every row, including losses and ties."""
import argparse
import json
import math
import statistics
import subprocess
import time
from pathlib import Path

import report
from freeze import ROOT, check, sha, verify_snapshot
from matrix import CANDIDATES
import upstream

TEST = ROOT/'bench'
PREFLIGHT = dict(event='EVENT|hits=30000|after_remove=0',
                 verify='positions=1000/1000 last_x=99.910003662109 hp=10000->6600 total_hp=164600')
CONTROLS = ('A', 'C0', 'C1', 'C2')
GROUPS = (*CONTROLS, *CANDIDATES)
MATCHED = [('D','C0'), ('D+','C0'), ('E1','C1'), ('E2','C2')]
PAIRS = [(name, 'A') for name in CANDIDATES] + MATCHED
ORDER = []
for offset in range(0, len(GROUPS), 2):
    row = GROUPS[offset:] + GROUPS[:offset]
    ORDER.extend([row, row[::-1]])

def parse(data):
    lines = data.splitlines()
    check(len(lines)==44 and lines[0]=='ENGINE=Win64-IL2CPP LUA=Lua 5.3'
          and lines[1].startswith('METRIC|StartupMs|') and lines[2]=='CHECK|OK|proxyOk=True'
          and lines[-1]=='DONE_OK','missing result or invalid proxy: '+data[:300])
    startup = float(lines[1].split('|')[-1])
    check(startup > 0 and math.isfinite(startup), 'startup time')
    labels, ns, heap = [], [], []
    for idx,line in enumerate(lines[3:-1],1):
        tag,label,value,delta=line.split('|')
        value,delta=float(value),float(delta)
        check(tag=='ROW' and label.startswith(f'{idx:02}. ') and math.isfinite(value) and
              value>0 and math.isfinite(delta) and delta>=0, line)
        labels.append(label)
        ns.append(value)
        heap.append(delta)
    return labels,dict(startupMs=startup,ns=ns,netBytes=heap)

def compare(samples):
    check(len(samples)==len(ORDER),'incomplete schedule')
    medians={}
    for group in GROUPS:
        data=[s[group]['ns'] for s in samples]
        check(all(len(row)==40 and all(math.isfinite(value) and value>0 for value in row)
                  for row in data), group+' missing or invalid row')
        medians[group]=[statistics.median(col) for col in zip(*data)]
    results={}
    for candidate,control in PAIRS:
        ratios=[x/y for x,y in zip(medians[candidate],medians[control])]
        slower=[i for i,r in enumerate(ratios,1) if r>1]
        tied=[i for i,r in enumerate(ratios,1) if r==1]
        results[candidate+'/'+control]=dict(timeRatio=statistics.geometric_mean(ratios),
            wins=40-len(slower)-len(tied), ties=tied, slower=slower, ratios=ratios)
    return medians,results

def generated_signatures(source):
    rows = [line.strip() for line in source.splitlines()]
    factories = sum(line.startswith(('factory = Function', 'factory = Procedure', 'factory = ResultPair',
                                   'q.Factory = Function','q.Factory = Procedure','q.Factory = ResultPair'))
                    for line in rows)
    check(factories > 0, 'missing generated method factories')
    return factories + sum(line.startswith(('Construct<', 'Event<','q.Constructor = Create<','q.Event = BindEvent<')) for line in rows)

def stamp(out,group,source):
    project=out/'project'
    assets=project/'Assets'
    check(report.marker(out/'build.log','XZBUILD').split('|')[1:]==['IL2CPP','Release','Minimal'],group)
    check(report.marker(out/'install.log','XZINSTALL')==report.UNITY,group)
    for name,digest in report.files(TEST).items():
        # Build scripts are not timed. All players must use identical workloads.
        if name.startswith('Editor/'): continue
        check(sha((assets/name).read_bytes())==digest,group+' '+name)
    info=dict(engine=group,buildSeconds=float((out/'build.seconds').read_text()),
              assembly=sha((out/'bin/GameAssembly.dll').read_bytes()),
              player=sha((out/'bin/Control.exe').read_bytes()),
              defines=(assets/'csc.rsp').read_text().splitlines())
    if group.startswith('C'):
        info['runtime']=report.current_evidence(group,out,source)
    else:
        plugin=out/'bin/Control_Data/Plugins/x86_64/xlua.dll'
        info['dll']=sha(plugin.read_bytes())
        check(info['dll']==sha((assets/'Plugins/x86_64/xlua.dll').read_bytes()), 'wrong plugin')
        gen=assets/'XLua/Gen'
        info['generated']={k:d for k,d in report.files(gen).items() if k.endswith('.cs')}
        info['wraps']=[k for k in info['generated'] if k.endswith('Wrap.cs') and k!='EnumWrap.cs']
        check(bool(info['wraps'])==(group=='A'),group+' wrap count')
        if group in CANDIDATES:
            for name,digest in report.files(ROOT/'runtime').items():
                check(sha((assets/'XLua/Src/XZLua'/name).read_bytes())==digest, group+' '+name)
            info['signatures']=generated_signatures((gen/'XZSignatures.g.cs').read_text('utf8'))
            info['source']={str(p.relative_to(assets).as_posix()):sha(p.read_bytes())
                            for p in sorted((assets/'XLua/Src').rglob('*.cs'))}
    return info

def invoke(out,target,preflight=None):
    # The player runs from bin/, but callers can pass test/ paths from the repo.
    out, target = out.resolve(), target.resolve()
    data=target.with_suffix('.txt')
    log=target.with_suffix('.log')
    check(not data.exists() and not log.exists(),'results already exist')
    args=[out/'bin/Control.exe','-batchmode','-nographics','-logFile',log,'-benchOut',data]
    if preflight:
        source = preflight if isinstance(preflight, Path) else TEST/(preflight+'.lua')
        data.with_suffix('.txt.lua').write_bytes(source.read_bytes())
        args.append('-verifyWorkloads')
    subprocess.run(args,cwd=out/'bin',check=True,timeout=240)
    check('Exception:' not in log.read_text('utf8',errors='replace'), str(log))
    return data.read_text('utf-8-sig').strip()

def verify_hosts(stamps):
    check(stamps['D']['dll']==stamps['A']['dll'] and
          len({stamps[g]['dll'] for g in CANDIDATES})==len(CANDIDATES), 'plugin controls')
    shared = [g for g, engine in CANDIDATES.items() if engine]
    source = stamps[shared[0]]['source']
    check(bool(source) and all(stamps[g]['source'] == source for g in shared),
          'native hosts must share managed sources')


def players(base,product):
    upstream.verify()
    source=verify_snapshot(base/'baseline/restored')
    outputs={g:(base if g in CONTROLS else product)/g for g in GROUPS}
    stamps={g:stamp(o,g,source) for g,o in outputs.items()}
    verify_hosts(stamps)
    return outputs,stamps,source


def race(base,product,results):
    results.mkdir(parents=True,exist_ok=False)
    outputs,stamps,source=players(base,product)
    pre={}
    for group,out in outputs.items():
        pre[group]={t:invoke(out,results/(group+'-'+t),t) for t in PREFLIGHT}
        check(pre[group]==PREFLIGHT, 'incorrect workload: '+group)
    print('workloads verified',flush=True)
    labels=None
    runs=[]
    for index,order in enumerate(ORDER,1):
        run={}
        print('round',index,*order,flush=True)
        for group in order:
            cases,sample=parse(invoke(outputs[group],results/f'run{index}-{group}'))
            if labels is None: labels=cases
            check(labels==cases,'different workloads')
            run[group]=sample
            time.sleep(.35)
        runs.append(run)
    for group,out in outputs.items():
        check(stamps[group]==stamp(out,group,source),'input changed during measurements')
    medians,pairs=compare(runs)
    status=all(v['wins']==40 for v in pairs.values())
    doc=dict(unity=report.UNITY,build='Win64 IL2CPP Release Minimal',workload=report.files(TEST),
             stamps=stamps,checks=pre,labels=labels,order=ORDER,runs=runs,medians=medians,
             comparisons=pairs,allFaster=status)
    (results/'bench.json').write_text(json.dumps(doc,indent=2)+'\n',encoding='utf8',newline='\n')
    for pair,row in pairs.items():
        print(pair, row['wins'], '/40, time ratio',round(row['timeRatio'],3))
    print('ALL FASTER' if status else 'PERFORMANCE GATE FAILED')
    return status

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base',type=Path)
    parser.add_argument('product',type=Path)
    parser.add_argument('results',type=Path)
    a=parser.parse_args()
    if not race(a.base.resolve(),a.product.resolve(),a.results.resolve()):
        raise SystemExit(2)

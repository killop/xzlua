"""Summarize per-process measurements. Metrics overlap and must not be added."""
import argparse
from pathlib import Path
import json
from statistics import median

from freeze import check,sha
from workdirs import TEST_ROOT, work_directory
from p0 import text


def distribution(values):
    values=list(values)
    return [round(v,4) for v in (min(values),median(values),max(values))]


def summarize(path):
    doc=json.loads(path.read_text('utf8'))
    check(doc['assembly']==sha((path.parent/'bin/GameAssembly.dll').read_bytes()),str(path))
    data={k:v for k,v in doc.items() if k!='runs'}
    size=doc['types']
    check(0 < len(doc['runs']) and set(doc['runs']) <= {'editor','player'},'missing/invalid host')
    for host,groups in doc['runs'].items():
        check(set(groups)=={'0',str(size//20),str(size)},'missing/invalid workload')
        check(len({len(runs) for runs in groups.values()})==1 and groups['0'],'inconsistent repeats')
        samples=data[host]={}
        for n,runs in groups.items():
            row=dict(runs=len(runs),processSeconds=distribution(r['seconds'] for r in runs))
            if int(n):
                row['oneManagedDelta']=distribution(r['stages']['one']['managed']-r['stages']['empty']['managed'] for r in runs)
                row['tables']=runs[0]['tables']
                check(all(r['tables']==row['tables'] for r in runs),'inconsistent binding tables')
            for stage in runs[0]['stages']:
                readings=[r['stages'][stage] for r in runs]
                values={k:distribution(s[k] for s in readings) for k in ('managed','private','luaKiB')}
                values['ms']=distribution(v['ticks']*1000/r['frequency'] for v,r in zip(readings,runs,strict=True))
                for k in ('prepared','fields','events','typed','reflected'):
                    values[k]=[min(r[k] for r in readings),max(r[k] for r in readings)]
                row[stage]=values
            samples[n]=row
    return data


def collect(before,after,references=(),additional=()):
    result={'order':['min','median','max'],'counterOrder':['min','max']}
    for label,folder in [('before',before),('after',after),*(('after',p) for p in additional)]:
        docs=result.setdefault(label,{})
        for f in sorted(folder.glob('*/*/scale.json')):
            name=f.parent.relative_to(folder).as_posix()
            check(name not in docs,'duplicate results for '+name)
            doc=docs[name]=summarize(f)
            if label=='after' and name in result['before']:
                baseline=result['before'][name]
                for k in ('sources','probe','types','control','mixed','plugin'):
                    check(doc[k]==baseline[k],name+' different '+k)
        check(docs,'no samples in '+str(folder))
    for path in references:
        key=path.parent.name
        controls=result.setdefault('controls',{})
        check(key in ('A','Z') and key not in controls,'invalid or duplicate reference')
        controls[key]=summarize(path)
    return result


def compare_players(before,after,folder,rounds):
    """Alternate the order for each pair. Never write into an old result log."""
    import os
    import subprocess
    import time
    import scale
    check(rounds>=2 and rounds%2==0,'select an even number of trials')
    paired={}
    for key in ('A1000','A5000'):
        entries={}
        results={}
        for label,base in [('before',before),('after',after)]:
            out=base/key/'E2'
            doc=json.loads((out/'scale.json').read_text('utf8'))
            check(sha((out/'bin/GameAssembly.dll').read_bytes())==doc['assembly'],'assembly drift')
            check(sha((out/'bin/Control_Data/Plugins/x86_64/xlua.dll').read_bytes())==doc['plugin'],'plugin drift')
            entries[label]=out,doc
            results[label]=[]
        n=entries['before'][1]['types']
        temp=folder/'tmp'
        temp.mkdir(parents=True,exist_ok=True)
        env=dict(os.environ,TEMP=str(temp),TMP=str(temp),TMPDIR=str(temp),XZ_TOUCH=str(n),XZ_PROFILE='E2')
        for k in range(rounds):
            for label in list(entries)[::1 if k%2==0 else -1]:
                out,doc=entries[label]
                log=folder/f'{key}-{label}-{k}.log'
                check(not log.exists(),'use a fresh folder for the interleaved trials')
                start=time.monotonic()
                subprocess.run([(out/'bin/Control.exe').resolve(),'-batchmode','-nographics','-logFile',log],
                               cwd=out,env=env,check=True,timeout=240)
                text(log.with_suffix('.seconds'),str(time.monotonic()-start))
                run=scale.parse(log,'player',n)
                scale.verify(run,n,doc['indexed'],False)
                s=run['stages']
                ms=1000/run['frequency']
                results[label].append(dict(firstTypeMs=s['type']['ticks']*ms,firstGetterMs=s['one']['ticks']*ms,
                    warmNs=s['repeat']['ticks']*ms*100,allMs=s['spread']['ticks']*ms,
                    managed=s['spread']['managed'],managedFirst=s['one']['managed']-s['empty']['managed']))
        paired[str(n)]=results
        text(folder/f'{n}.json',json.dumps(results,indent=2)+'\n')
    return paired


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--before',type=Path,required=True)
    parser.add_argument('--after',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--additional',type=Path,nargs='+',default=())
    parser.add_argument('--reference',type=Path,nargs='+',default=())
    parser.add_argument('--interleave',type=int,default=0)
    args=parser.parse_args()
    folder=work_directory(args.out)
    check(folder.is_relative_to(TEST_ROOT.resolve()),'use a test/ subdirectory')
    data=collect(args.before,args.after,args.reference,args.additional)
    if args.interleave:
        data['interleaved']=compare_players(args.before,args.after,folder,args.interleave)
    text(folder/'scale-summary.json',json.dumps(data,ensure_ascii=False,separators=(',',':'))+'\n')

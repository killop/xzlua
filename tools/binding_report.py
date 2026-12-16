"""Join measured controls and package identities without changing prior release evidence."""
import argparse
import csv
from pathlib import Path
import shutil
from statistics import median

import acceptance
import binding_bench
import parity
import sources
import upstream
import upm
from freeze import ROOT, check, sha
from matrix import CANDIDATES
from workdirs import work_directory


def compare(ops):
    check(ops['Z']['build']['commit']==upstream.ZLUA, 'wrong upstream ZLua')
    for host in parity.HOSTS:
        for name in binding_bench.NAMES:
            def ns(key):
                runs=ops[key][host]
                check(len(runs)>=3 and all(row[name]>0 for row in runs),'short or invalid run')
                return median(row[name] for row in runs)
            yield [host,name,*[f'{ns("A")/ns(key):.3f}×' for key in ops],
                   *[f'{ns(key):.3f}' for key in ops]]


def gc_rows(timing):
    import bench60
    for i,title in enumerate(bench60.TITLES):
        for host,unit in (('editor','events'),('player','bytes')):
            yield [i+1,title,host,unit,*[timing[host][g]['gc'][i] for g in ('A',*CANDIDATES)]]


def write_gc(out,timing):
    with (out/'GC60.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['编号','场景','环境','每批单位','xLua',*CANDIDATES])
        writer.writerows(gc_rows(timing))


def builds(dist, actual, timing, ops, previous=None):
    proof=acceptance.read(dist/'validation.json')
    upstream.verify_zlua()
    upstream.verify()
    check(proof['native']['inputs']==sources.fingerprint(),'stale native plugins')
    stamps=acceptance.read(ROOT/'reports/bench.json')['stamps']
    release=acceptance.read(ROOT/'reports/automatic.json')['profiles']
    records={}
    for group in CANDIDATES:
        info=proof['profiles'][group]
        package=upm.verify(dist,info)
        key=dict(package=info['sha256'],plugin=info['plugin'],content=info['content'])
        acceptance.same_build(key,actual['profiles'][group],timing['builds'][group])
        if group in ops:
            acceptance.same_build(key,ops[group]['build'])
        scripts=info['scripts']
        base=dict(stamps[group]['source'])
        base.update(release[group]['changes'])
        if previous:
            base.update(previous[group]['changes'])
        check(base.keys()<=scripts.keys(),'release scripts missing')
        check({upm.map_path(k):v for k,v in scripts.items()}==
              {p.relative_to(package).as_posix():sha(p.read_bytes()) for p in package.rglob('*.cs')},
              'package scripts differ from source')
        records[group]=dict(key,version=info['version'],changes={k:v for k,v in scripts.items() if base.get(k)!=v})
    return records


def write_report(out, records, timing, current, bench):
    out.mkdir(parents=True,exist_ok=False)
    write_gc(out,timing)
    sources.save(out/'builds.json',dict(profiles=records,protocol=upm.PROTOCOL,
                                      zluaLock=sha(upstream.ZLOCK.read_bytes())))
    shutil.copyfile(current/'parity.json',out/'parity.json')
    shutil.copyfile(bench/'timings.json',out/'scale60.json')
    shutil.copyfile(bench/'Scale60.csv',out/'Scale60.csv')


def inputs(dist, current, bench, assets, out):
    import zipfile
    import interop
    import scale_bench

    actual=parity.collect(current,dist)
    previous=acceptance.read(ROOT/'reports/binding/builds.json')['profiles']
    reference=acceptance.read(ROOT/'reports/binding/parity.json')['profiles']
    timing=acceptance.read(bench/'timings.json')
    check(timing['runs']>=3 and parity.fixtures(dist) is parity.FILES,'missing input coverage')
    args=argparse.Namespace(work=bench,dist=dist)
    for group in ('A',*CANDIDATES):
        check(scale_bench.evidence(args,group)==timing['builds'][group],'changed timing input '+group)
    records=builds(dist,actual,timing,{},previous)
    for group,entry in records.items():
        for host in parity.HOSTS:
            counts=actual['profiles'][group][host]
            check(counts['reusedInputs']==32 and counts['observations']==reference[group][host]['observations'],
                  'input contract drift '+group+'/'+host)
        archive,info=interop.package(assets,group)
        with zipfile.ZipFile(archive) as z:
            scripts={name[len('Assets/'):]:sha(z.read(name)) for name in z.namelist() if name.endswith('.cs')}
            check(scripts==interop.distribution(dist,group)['scripts'] and
                  sha(z.read('Assets/Plugins/x86_64/xlua.dll'))==entry['plugin']==info['plugin'],
                  'Assets and UPM differ '+group)
        entry['assets']=info['sha256']
    write_report(out,records,timing,current,bench)


def collect(dist, current, control, bench, calls, out):
    for work in (current,control):
        parity.collect(work,dist)
    actual=acceptance.read(current/'parity.json')
    linear=acceptance.read(control/'parity.json')
    acceptance.verify_control(actual,linear)
    timing=acceptance.read(bench/'timings.json')
    check(timing['runs']>=3, 'short timing run')
    ops=acceptance.read(calls/'ops.json')
    records=builds(dist,actual,timing,ops)
    write_report(out,records,timing,current,bench)
    shutil.copyfile(control/'parity.json',out/'linear.json')
    shutil.copyfile(calls/'ops.json',out/'ops.json')
    with (out/'Operations.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['环境','操作',*[('xLua' if k=='A' else 'ZLua' if k=='Z' else k) for k in ops],
                         *[k+' ns' for k in ops]])
        writer.writerows(compare(ops))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('dist','current','bench','out'):
        parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--control',type=Path)
    parser.add_argument('--calls',type=Path)
    parser.add_argument('--assets',type=Path,help='verify the shared input candidate and Assets archives')
    args=parser.parse_args()
    current,bench,out=map(work_directory,(args.current,args.bench,args.out))
    if args.assets and not (args.control or args.calls):
        inputs(args.dist,current,bench,args.assets,out)
    elif args.control and args.calls and not args.assets:
        collect(args.dist,current,work_directory(args.control),bench,work_directory(args.calls),out)
    else:
        parser.error('choose --assets or supply both --control and --calls')

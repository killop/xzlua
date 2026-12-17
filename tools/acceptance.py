"""Check the same binaries, automatic bindings and observable results across runs."""
import argparse
import json
from pathlib import Path
from statistics import median

import lifetime
import parity
import sources
import upm
from freeze import check, sha
from matrix import CANDIDATES


def read(path):
    return json.loads(path.read_text('utf8'))


RELEASES = (
    'automatic.json', 'binding/builds.json', 'inputs/builds.json',
    'memory/builds.json', 'slots/builds.json', 'compact/builds.json',
    'direct/builds.json', 'lean/builds.json', 'shared/builds.json', 'demand/builds.json',
    'native/builds.json', 'portable/builds.json', 'platforms/builds.json',
    'aligned/builds.json', 'hardened/builds.json', 'hardened2/builds.json', 'hardened3/builds.json',
)


def current_build():
    return read(Path(__file__).resolve().parents[1]/'reports'/RELEASES[-1])


LEDGER_RELEASE_VERSION = '0.2.20'


def ledger_native_inputs():
    """Return the native fingerprint of the immutable release anchored by RELEASES[-1] (hardened3 -> 0.2.20)."""
    val = Path(__file__).resolve().parents[1] / 'dist' / LEDGER_RELEASE_VERSION / 'validation.json'
    return read(val)['native']['inputs']


def ledger_runtime_sha(rel_under_xzlua: str):
    """Return SHA-256 of a Runtime/XZLua or Editor/XZLua file inside the anchored ledger release (0.2.20)."""
    pkg = Path(__file__).resolve().parents[1] / 'dist' / LEDGER_RELEASE_VERSION / 'com.funplus.xzlua'
    if rel_under_xzlua.startswith('Editor/'):
        p = pkg / 'Editor/XZLua' / rel_under_xzlua[len('Editor/'):]
    else:
        p = pkg / 'Runtime/XZLua' / rel_under_xzlua
    return sha(p.read_bytes())


def source_stamps(through=None):
    """Replay managed source digests in release order, preserving timed packages."""
    root = Path(__file__).resolve().parents[1]/'reports'
    initial = read(root/'bench.json')['stamps']
    stamps = {g:initial[g]['source'] for g in CANDIDATES}
    for path in RELEASES:
        for group,row in read(root/path)['profiles'].items():
            scripts = stamps[group]
            for key,digest in row['changes'].items():
                check(scripts.get(key)!=digest,'redundant change in '+path+': '+key)
                scripts[key] = digest
        if path == through:
            return stamps
    check(through is None,'unknown release source boundary')
    return stamps


def same_build(expected, *others):
    for row in others:
        for key in ('package','plugin','content'):
            check(row[key] == expected[key], 'mixed builds: '+key)


def summarize(row):
    # Editor allocations are event counts. Player allocations are byte counts.
    # Retention samples deliberately preserve nonzero weak-reference counts.
    hz = row['hz']
    aliases = row['aliases']
    check(len(aliases)==16 and len(row['closed'])==17, 'short lifetime run')
    sample = row['stores'][-1]
    return dict(weak=row['weak'], index=row['index'], native=sample[1:],
                outstanding=max(r[1] for r in row['released']),
                wrappers=row['opened'][-1][6], entries=row['closed'][-1][-1],
                attempts=sum(a[1] for a in aliases), analyses=sum(a[2] for a in aliases),
                metadataHits=sum(a[3] for a in aliases), aliasHits=sum(a[7] for a in aliases),
                initUs=round(median(r[1] for r in row['opened'])*1e6/hz,2),
                aliasUs=round(median(a[4] for a in aliases)*1e6/hz,2),
                bytes=median(a[5] for a in aliases), events=median(a[6] for a in aliases),
                closeManaged=[r[1] for r in row['closed']],
                closePrivate=[r[2] for r in row['closed']])


def verify_control(current, control):
    for key in ('schema','cases','hosts','warmPairs','expectations','fixtures','unity'):
        check(current[key]==control[key], 'mismatched suite '+key)
    check(not current['differences'] and not control['differences'], 'backend mismatch')
    check(current['schema']==parity.SCHEMA and current['hosts']==len(CANDIDATES)*len(parity.HOSTS),
          'wrong contract matrix')
    for g in CANDIDATES:
        a,b=current['profiles'][g],control['profiles'][g]
        same_build(a,b)
        check(not a['control'] and b['control'] and a['marker']==b['marker'], 'wrong control '+g)
        for h in parity.HOSTS:
            check(a[h]['observations']==b[h]['observations'], 'optimization changed '+g+'/'+h)


def collect(dist, automatic, current, control, life, timing):
    verify_control(current,control)
    doc=read(dist/'validation.json')
    check(doc['native']['inputs']==sources.fingerprint(),'native source drift')
    check(timing['runs']>=3, 'insufficient timer runs')
    result=dict(native=doc['native'],profiles={})
    for g in CANDIDATES:
        info=doc['profiles'][g]
        upm.verify(dist,info)
        auto=automatic['profiles'][g]
        record=read(life/g/'lifetime.json')
        same_build(auto,dict(info,package=info['sha256']),current['profiles'][g],
                   record,timing['builds'][g])
        check(not record['baseline'] and not record['linear'] and
              record['fixture']==sha(lifetime.fixture().encode()), 'wrong lifetime probe')
        check(all(auto[phase]==dict(main=273,coroutine=273)
                  for phase in ('editor','play','repeat','player')), 'official suite')
        result['profiles'][g]=dict(version=info['version'],package=info['sha256'],
            plugin=info['plugin'],content=info['content'],control=control['profiles'][g],
            lifetime=dict(fixture=record['fixture'],assembly=record['assembly'],
                **{h:{k:summarize(record[h][k]) for k in ('fixed','grow')} for h in lifetime.HOSTS}))
    return result


def compare(folder, linear, dist, unity, target, groups, runs):
    """Alternate two compiled probes, measuring only after warm-up."""
    import os
    from workdirs import work_directory
    folder, linear = work_directory(folder), work_directory(linear)
    destination = work_directory(target)
    check(not destination.exists() and runs>0, 'choose a new output directory and positive runs')
    destination.mkdir(parents=True)
    results={}
    for host in ('player','editor'):
        for group in groups:
            variants = (linear,folder)
            for i in range(runs):
                for source in variants if i%2==0 else reversed(variants):
                    out = source/group
                    proof = read(out/'lifetime.json')
                    control = source==linear
                    check(proof['linear']==control and not proof['baseline'] and
                          proof['assembly']==sha((out/'bin/GameAssembly.dll').read_bytes()) and
                          proof['fixture']==sha(lifetime.fixture().encode()), 'changed lifetime build')
                    same_build(proof,lifetime.interop.capture_player(out,group,dist))
                    tmp = str(source/('tmp-'+group))
                    os.environ.update(TEMP=tmp,TMP=tmp,TMPDIR=tmp)
                    mode = 'linear' if control else 'indexed'
                    log = lifetime.again(out,host,unity,str(destination/(group+'-'+host+'-'+mode+'-'+str(i))))
                    row = lifetime.parse(log,host,True,CANDIDATES[group],control,False)
                    costs = {k:median(c[1] for c in row['cost'] if c[0]==k)*1e9/row['hz']/30000
                             for k in ('single','small','large','late')}
                    record = dict(ns=costs,weak=row['weak'],index=row['index'],assembly=proof['assembly'])
                    results.setdefault('/'.join((group,host,mode)),[]).append(record)
    sources.save(destination/'arity.json',results)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('dist','automatic','parity','control','life','timing','out'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--linear',type=Path)
    parser.add_argument('--unity',type=Path)
    parser.add_argument('--runs',type=int,default=3)
    a=parser.parse_args()
    if a.linear:
        from workdirs import TEST_ROOT
        check(a.unity and a.out.resolve().is_relative_to(TEST_ROOT.resolve()), 'use --unity and test/ for timings')
        compare(a.life,a.linear,a.dist,a.unity,a.out.parent/'compare',('D','E2'),a.runs)
    result=collect(a.dist,read(a.automatic),read(a.parity),read(a.control),a.life,read(a.timing))
    sources.save(a.out,result)

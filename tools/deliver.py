"""Export the exact shipping scripts + plugin tested in both projects."""
import argparse
import json
from pathlib import Path
import tempfile
import zipfile

from freeze import check, sha, ROOT
from matrix import CANDIDATES, VM_PROFILES
from report import files, marker, observations
from package import assemble

COUNTERS=['typed','reflected','sideEffects','jitEnabled','cachedCalls',
          'machineEntries','compiledCalls','fieldPlans','indexPlans',
          'vectorWrites','constructorPlans','methodPlans',
          'packedReads','packedCollections','textHits','frameCalls','recordCalls','packedBuffers','eventCalls','compiledEvents']


def validate_demand(data):
    check(len(data)==6 and all(type(x) is int for x in data) and
          data[:3]==[0,1,1] and min(data[3:])>0,'invalid deferred binding evidence')


def read_demand(log):
    data=[int(x) for x in marker(log,'XZDEMAND').split('|')]
    validate_demand(data)
    return data


def read_counters(log):
    return [int(field) for name in ('XZPLAN','XZLAYOUT') for field in marker(log,name).split('|')]


def validate(profile, host, raw, counters, *, profiled=False, boxed=False):
    # Reuse the upstream P0 oracle except for the one explicit compatibility
    # decision. ZXLua reset is tested via separate scoped detach assertions.
    numeric = dict(integerResult=5.0, fractionalResult=3.75, coldTypes='Int64/Double',
                   warmTypes='Int64/Double', warmMatchesCold=True, coldOverloads='12', warmOverloads='12',
                   integerSignature=1, fractionalSignature=1)
    for key, expected in numeric.items():
        check(raw[key]==expected, 'number selection: '+key)
    observations(profile, host, raw, numeric=numeric)
    check(len(counters)==len(COUNTERS) and all(type(n) is int and n>=0 for n in counters), 'invalid counters')
    typed, reflected, effects, jit, cached, entries, compiled = counters[:7]
    fields, indices, vectors, constructors, methods, reads, collections, texts, frames, records, buffers, events, compiled_events = counters[7:]
    check(all((value>0)==(profile!='D') for value in (reads,collections,buffers)), 'unexpected packed paths')
    native = host=='player' and profile!='D'
    check(all((value>0)==native for value in (fields,indices,methods,texts,frames,records)), 'unexpected native bindings')
    check((events>0)==native and (compiled_events>0)==(native and profile=='E2') and
          compiled_events<=events, 'unexpected event path')
    inline=profile in VM_PROFILES and not boxed
    check(all((value>0)==inline for value in (vectors,constructors)), 'unexpected vector path')
    check(typed>0 and reflected>0 and effects==18192 and jit==int(profile=='E2'),
          'bad calls or engine')
    if profile=='D':
        check(cached==0, 'unexpected VM host')
    else:
        check(cached>0, 'no cached calls')
    if jit:
        check(entries>0 and compiled>0, 'no compiled calls')
    else:
        check(entries==compiled==0, 'unexpected machine code execution')
    if host=='editor' or profiled:
        check(raw['allocationEvents'], 'invalid allocation samples')
        for m in raw['measures']:
            if m['name']=='dynamic':
                check(m['gcSamples']>0, 'expected allocations from dynamic calls')
            if m['name'] in ('typed','scalar','vector'):
                check(m['gcSamples']==0,m['name']+' allocated')

def capture(product, profile):
    d=product/'probe'/profile
    runs={}
    for host in ('editor','player'):
        log=d/(host+'.log')
        raw=json.loads(marker(log,'XZRESULT'))
        counts=read_counters(log)
        validate(profile,host,raw,counts)
        runs[host]=dict(raw=raw,counters=counts,demand=read_demand(log))
    for directory in (ROOT/'fixture',ROOT/'validation'):
        for name,digest in files(directory).items():
            check(sha((d/'project/Assets'/name).read_bytes())==digest, name)
    check(marker(d/'build.log','XZBUILD').split('|')[1:]==['IL2CPP','Release','Minimal'],profile)
    return dict(runs=runs,assembly=sha((d/'bin/GameAssembly.dll').read_bytes()))

def export(product, destination):
    destination.mkdir(exist_ok=True,parents=True)
    evidence=dict(counters=COUNTERS,profiles={})
    for name,vm in CANDIDATES.items():
        data=capture(product,name)
        folder=product/name
        plugin=folder/'bin/Control_Data/Plugins/x86_64/xlua.dll'
        data['plugin']=sha(plugin.read_bytes())
        data['benchmarkAssembly']=sha((folder/'bin/GameAssembly.dll').read_bytes())
        check(sha((product/'probe'/name/'bin/Control_Data/Plugins/x86_64/xlua.dll').read_bytes())
              ==data['plugin'],name+' mismatched binaries')
        with tempfile.TemporaryDirectory() as temp:
            stage=Path(temp)
            assemble(stage,plugin if vm else None)
            manifest=files(stage/'Assets')
            for rel,digest in manifest.items():
                if not rel.endswith(('.cs','.dll','.lua.txt','.lua','.bytes','.tpl.txt')): continue
                for candidate in [folder,product/'probe'/name]:
                    check(sha((candidate/'project/Assets'/rel).read_bytes())==digest,rel)
            path=destination/f'XZLua-Win64-{vm or "standard"}.zip'
            with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as archive:
                for key in manifest:
                    asset='Assets/'+key
                    archive.writestr(zipfile.ZipInfo(asset), (stage/asset).read_bytes(),
                                     compress_type=zipfile.ZIP_DEFLATED)
            with zipfile.ZipFile(path) as archive:
                check(archive.testzip() is None,'archive integrity')
            data.update(zip=path.name,sha256=sha(path.read_bytes()))
            print(name,path.name,data['sha256'])
        evidence['profiles'][name]=data
    (destination/'validation.json').write_text(json.dumps(evidence,indent=2)+'\n',
                                                encoding='utf8',newline='\n')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('product',type=Path)
    parser.add_argument('destination',type=Path)
    args=parser.parse_args()
    export(args.product.resolve(),args.destination.resolve())

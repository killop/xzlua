"""Replay independently built, pinned xLua, ZLua and XZLua scale Players, serially."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools'))
from freeze import check, sha
import report
import scale
import scale_peak
import scale_reference
from workdirs import work_directory


def inputs(folder,group):
    doc = json.loads((folder/'scale.json').read_text('utf8'))
    original = group=='Z'
    code = scale.fixture(1000,False,original)
    if original:
        code = code.replace('using XLua;','')
        check(doc['commit']==scale_reference.ZLUA,'unrecognized original')
    else:
        scale_peak.player(folder)
    probe = scale_reference.original_probe() if original else scale.PROBE.read_text('utf8')
    for name,key,expected in [('Types.cs','sources',code),('ScaleProbe.cs','probe',probe)]:
        source = folder/'project/Assets'/name
        check(source.read_text('utf8')==expected and sha(source.read_bytes())==doc[key],'fixture drift')
    check(report.marker(folder/'build.log','XZBUILD').split('|')[1:]==['IL2CPP','Release','Minimal'],'build mismatch')
    assembly = folder/'bin/GameAssembly.dll'
    metadata = folder/'bin/Control_Data/il2cpp_data/Metadata/global-metadata.dat'
    check(sha(assembly.read_bytes())==doc['assembly'],'wrong assembly')
    row = {k:doc[k] for k in ('commit','assembly','content','package','plugin','sources','probe') if k in doc}
    row.update(assemblyBytes=assembly.stat().st_size,metadataBytes=metadata.stat().st_size,
               declarations=sha(code[code.index('namespace XZScale'):].encode()))
    return row


def compare(work,players):
    work = work_directory(work)
    work.mkdir(parents=True,exist_ok=False)
    players = {k:work_directory(v) for k,v in players.items()}
    builds = {g:inputs(p,g) for g,p in players.items()}
    check(len({v['declarations'] for v in builds.values()})==1,'declarations differ')
    doc = dict(builds=builds,flags=scale_peak.FLAGS,unity=report.UNITY,runs={})
    groups = list(players)
    devices = set()
    for touch in (0,50,1000):
        runs = doc['runs'][str(touch)] = {g:[] for g in groups}
        for i in range(3):
            for g in groups[i:]+groups[:i]:
                log = work/f'{g}-{touch}-{i}.log'
                row = scale_peak.measure(work,players[g],g,log,touch)
                stages = scale.parse(log,'player',touch,can_reopen=g!='Z')['stages']
                row.pop('private')
                row['stages'] = {k:{f:v[f] for f in ('private','managed','luaKiB','types')} for k,v in stages.items()}
                runs[g].append(row)
                devices.add(row['device'])
                check(len(devices)==1,'device drift')
                print(g,touch,i,round(row['peakWorking']/2**20,2),round(row['peakCommit']/2**20,2),flush=True)
        (work/'progress.json').write_text(json.dumps(doc,indent=2)+'\n','utf8')
    check(builds=={g:inputs(p,g) for g,p in players.items()},'binary drift')
    (work/'comparison.json').write_text(json.dumps(doc,indent=2)+'\n','utf8')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('work','xlua','zlua','dplus'):
        parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--e1',type=Path,default=None)
    args=parser.parse_args()
    players = {'A':args.xlua,'Z':args.zlua,'D+':args.dplus}
    if args.e1:
        players['E1'] = args.e1
    compare(args.work,players)

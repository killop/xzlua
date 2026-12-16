"""Compare post-collection residency under the same thousand-type workload."""
import argparse
import json
from pathlib import Path
import shutil

import interop
import memory_runs
import p0
import report
import scale
import scale_reference
from freeze import ROOT, check, sha
from workdirs import TEST_ROOT, work_directory

FIXTURES = ROOT/'tools/retention'


def stages(path):
    check(report.marker(path,'XZRESULT')=='scale-ok', str(path))
    rows = {}
    for line in path.read_text('utf-8-sig',errors='replace').splitlines():
        if line.startswith('XZSTAGE|'):
            _,name,*values = line.split('|')
            check(len(values)==len(scale.STATS) and name not in rows, 'duplicate or invalid measurement')
            rows[name] = dict(zip(scale.STATS,map(int,values)))
        elif line.startswith('XZUSED|'):
            _,name,raw,live,heap = line.split('|')
            check(rows[name]['managed']==int(live) and 'before' not in rows[name], 'heap sample mismatch')
            rows[name].update(before=int(raw),heap=int(heap))
    for name in ('registered','temporary','retained','released','many','releasedMany','settled'):
        check(rows[name]['types']==1000 and 'heap' in rows[name], 'incomplete phase '+name)
    return rows


def run(args):
    args.work = work_directory(args.work)
    check(args.work.is_relative_to(TEST_ROOT.resolve()),'use test/')
    original = args.profile=='Z'
    memory_runs.env_for(args.work,args.profile)
    loc = args.work/args.profile
    fixture = FIXTURES/('ZLua.cs.txt' if original else 'XZLua.cs.txt')
    code = scale.fixture(1000,False,original)
    args.step,args.size,args.mixed,args.control = 'all',1000,False,False
    if original:
        code = code.replace('using XLua;','')
        src = args.work/'fixture-Z'
        src.mkdir(exist_ok=False)
        p0.text(src/'Types.cs',code)
        shutil.copyfile(fixture,src/'ScaleProbe.cs')

        def setup(base,group,out):
            p0.stage(base,group,out,source=lambda p:(p/'Assets').mkdir(parents=True))
            scale_reference.install_reference(out/'project',args.checkout)

        p0.run(args,fixture=src,setup=setup,engine='lua-5.3.5',editor_probe=False,launch=False)
        doc = dict(commit=scale_reference.ZLUA,assembly=sha((loc/'bin/GameAssembly.dll').read_bytes()))
    else:
        scale.stage(args,probe=fixture)
        doc = interop.capture_player(loc,args.profile,args.dist)
    assets = loc/'project/Assets'
    check((assets/'Types.cs').read_text('utf8')==code and
          (assets/'ScaleProbe.cs').read_bytes()==fixture.read_bytes(), 'workload drift')
    check(report.marker(loc/'build.log','XZBUILD').split('|')[1:]==['IL2CPP','Release','Minimal'],'build mismatch')
    doc.update(types=sha((assets/'Types.cs').read_bytes()),probe=sha(fixture.read_bytes()))
    # XZ_TOUCH=50 selects pre-reflection in this probe. Both modes use 1,000 types.
    for key,mode in ([('runs',1000)] if original else [('normal',1000),('prereflect',50)]):
        doc[key]=[]
        for i in range(3):
            scale.sample(args,'player',mode,i)
            doc[key].append(stages(loc/f'player-{mode}-{i}.log'))
    (args.work/'diagnosis.json').write_text(json.dumps(doc,indent=2)+'\n','utf8')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=('D','D+','E1','E2','Z'))
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--unity',type=Path,required=True)
    parser.add_argument('--dist',type=Path,default=ROOT/'dist/0.2.9/upm')
    parser.add_argument('--checkout',type=Path,default=ROOT.parent/'zxlua')
    run(parser.parse_args())

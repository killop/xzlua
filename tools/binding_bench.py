"""Direct stock ZLua vs xLua and XZLua on a shared, checked call workload."""
import argparse
import csv
import math
import json
import os
from pathlib import Path
from statistics import median
import subprocess

import interop
import p0
import scale_reference
import upstream
from freeze import ROOT, check, sha
from workdirs import work_directory

NAMES = 'field property setField setProperty method cached overload packed optional ranked params'.split()


def fixture():
    return {Path(name).name:(ROOT/'tools'/name).read_text('utf8')
            for name in ('BindingBench.cs','parity/MixedOverloads.cs')}


def build(args, *, files=None):
    group = args.profile
    original = group == 'Z'
    src = args.work/('fixture-'+group)
    for name,source in (fixture() if files is None else files).items():
        p0.text(src/name,source)

    def setup(base, profile, out):
        if original:
            p0.stage(base,profile,out,source=lambda p:(p/'Assets').mkdir(parents=True))
            scale_reference.install_reference(out/'project',args.checkout)
        else:
            interop.stage_package(base,profile,out,args.dist)

    args.step = 'all'
    p0.run(args, fixture=src, setup=setup, engine='lua-5.3.5' if original else 'xlua',
           generate='ControlBuild.Generate' if group in ('A','Z') else None,
           editor_probe=False, launch=False)


def sample(out, group, unity, host, k):
    log = out/f'{host}-{k}.log'
    cmd = [out/'bin/Control.exe'] if host=='player' else [
        unity.resolve(), '-quit','-job-worker-count','3','-projectPath',out/'project',
        '-buildTarget','Win64','-executeMethod','XZControl.BindingBench.Run']
    env = dict(os.environ,XZ_PROFILE=group,ZLUA_LUA_VERSION_ID='lua-5.3.5' if group=='Z' else 'xlua')
    subprocess.run([*cmd,'-batchmode','-nographics','-logFile',log],check=True,timeout=600,cwd=out,env=env)
    raw = log.read_text('utf8',errors='replace')
    check('XZRESULT|binding-ok' in raw and 'XZFAIL|' not in raw, str(log))
    values = {}
    for line in raw.splitlines():
        if line.startswith('XZOP|'):
            _,name,n,hz,seq = line.split('|')
            ticks = list(map(int,seq.split(',')))
            check(len(ticks)==5 and min(ticks)>0 and int(n)==20000 and name not in values,'invalid sample')
            values[name] = median(ticks)*1e9/int(hz)/int(n)
    check(list(values)==NAMES,'missing operations')
    return values


def replay(out, stamp):
    """A previously verified package may belong to an older generator protocol.
    Rerun its own binaries without installing it into a current project."""
    import upm
    check(stamp['assembly']==sha((out/'bin/GameAssembly.dll').read_bytes()),'old Player changed')
    check(stamp['plugin']==sha((out/'bin/Control_Data/Plugins/x86_64/xlua.dll').read_bytes()),'old plugin changed')
    check(stamp['content']==upm.digest(upm.manifest(out/'project/XZLua')),'old Editor package changed')
    return stamp


def measure(unity, profiles, runs, editor_runs=None, *, files=None):
    if files is None:
        files = fixture()
    proof = {}
    for key,(work,g,dist) in profiles.items():
        out = work_directory(work/g)
        if g=='Z':
            upstream.verify_zlua()
            for name,digest in json.loads(upstream.ZLOCK.read_text('utf8'))['files'].items():
                check(sha((out/'package'/name).read_bytes())==digest,'ZLua control changed '+name)
            stamps = dict(commit=upstream.ZLUA,assembly=sha((out/'bin/GameAssembly.dll').read_bytes()),
                          editorPlugin=sha((out/'package/Plugins/lua/lua53/lua53.dll').read_bytes()))
        elif isinstance(dist,dict):
            stamps = replay(out,dist)
        else:
            stamps = interop.capture_player(out,g,dist)
        for name,source in files.items():
            check((out/'project/Assets'/name).read_text('utf8')==source,'fixture changed: '+name)
        proof[key] = dict(build=stamps,player=[],editor=[])
    for host in ('player','editor'):
        count = editor_runs if host=='editor' and editor_runs is not None else runs
        names = list(profiles)
        for k in range(count):
            offset = k%len(names)
            for key in names[offset:]+names[:offset]:
                work,g,_ = profiles[key]
                print(host,k,key,flush=True)
                proof[key][host].append(sample(work/g,g,unity,host,k))
    return proof


def comparison(proof, reference='Z'):
    """Return per-operation median speedups. Keep the stock DLL control visible."""
    rows = {}
    for host in ('player','editor'):
        times = {}
        for g,data in proof.items():
            samples = data[host]
            check(samples and len(samples)==len(proof[reference][host]), 'missing rounds: '+g+'/'+host)
            for row in samples:
                check(set(row)==set(NAMES) and all(math.isfinite(v) and v>0 for v in row.values()),
                      'invalid sample: '+g+'/'+host)
            times[g] = {op:median(row[op] for row in samples) for op in NAMES}
        rows[host] = {g:{op:times[reference][op]/values[op] for op in NAMES}
                      for g,values in times.items()}
    return rows


def require_zlua(proof, groups):
    """Check individual medians on both hosts, never a geometric mean."""
    ratios = comparison(proof)
    misses = []
    for host, rows in ratios.items():
        for group in groups:
            check(group in rows, f'missing {group} measurements for {host}')
            for name, ratio in rows[group].items():
                if ratio < 1:
                    misses.append(f'{host}/{group}/{name} {ratio:.6f}x')
    check(not misses, 'below ZLua: '+', '.join(misses))


def write_comparison(proof, folder):
    for reference in ('Z','A'):
        data = comparison(proof,reference)
        with (folder/f'vs-{reference}.csv').open('w',encoding='utf-8-sig',newline='') as stream:
            writer = csv.writer(stream)
            groups = [g for g in ('A','Z','D','D+','E1','E2') if g in proof]
            writer.writerow(['host','operation',*groups])
            for host,rows in data.items():
                for name in NAMES:
                    writer.writerow([host,name,*[f'{rows[g][name]:.4f}×' for g in groups]])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=['A','Z','D','D+','E1','E2','measure'])
    parser.add_argument('--unity',required=True,type=Path)
    parser.add_argument('--work',required=True,type=Path)
    parser.add_argument('--checkout',type=Path,default=ROOT.parent/'zxlua')
    parser.add_argument('--dist',required=True,type=Path)
    parser.add_argument('--baseline',type=Path,help='previous distribution, E2 built in work/previous')
    parser.add_argument('--replay',type=Path,help='verified controls and previous binaries from an earlier ops.json')
    parser.add_argument('--all-profiles',action='store_true',help='include D and E1 in the comparison')
    parser.add_argument('--require-zlua',nargs='+',choices=['D','D+','E1','E2'],
                        help='fail if any operation median is slower than stock ZLua on either host')
    parser.add_argument('--player-runs',type=int,default=3)
    parser.add_argument('--editor-runs',type=int,default=3)
    args=parser.parse_args()
    if args.require_zlua:
        check(args.profile=='measure','--require-zlua is for measure')
        check(args.all_profiles or not {'D','E1'}.intersection(args.require_zlua),
              'use --all-profiles to include D and E1')
    args.work=work_directory(args.work)
    if args.profile=='measure':
        cases={g:(args.work,g,args.dist) for g in ('A','Z','D+','E2')}
        if args.all_profiles:
            cases={g:(args.work,g,args.dist) for g in ('Z','D+','E1','E2','D','A')}
        if args.replay:
            base=work_directory(args.replay)
            old=json.loads((base/'ops.json').read_text('utf8'))
            for group in ('Z','A'):
                cases[group]=(base,group,args.dist)
            cases['previous']=(base/'previous','E2',old['previous']['build'])
            cases['index']=(base,'E2',old['E2']['build'])
        elif args.baseline:
            cases['previous']=(args.work/'previous','E2',args.baseline)
        check(min(args.player_runs,args.editor_runs)>0,'expected positive round counts')
        proof=measure(args.unity,cases,args.player_runs,args.editor_runs)
        p0.text(args.work/'ops.json',json.dumps(proof,indent=2)+'\n')
        write_comparison(proof,args.work)
        if args.require_zlua:
            require_zlua(proof,args.require_zlua)
    else:
        build(args)

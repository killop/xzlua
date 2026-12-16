"""Rebuild the exported Assets with high stripping, optionally recording GC.Alloc."""
import argparse
import json
from pathlib import Path
import shutil
import zipfile
import p0
from matrix import CANDIDATES, VM_PROFILES, probe_flags
from deliver import read_counters, read_demand, validate
from freeze import ROOT, sha, check
from report import marker
from workdirs import TEST_ROOT, work_directory

def qualify(args):
    archive=args.dist/('XZLua-Win64-'+(CANDIDATES[args.profile] or 'standard')+'.zip')
    manifest=json.loads((args.dist/'validation.json').read_text('utf8'))['profiles'][args.profile]
    check(sha(archive.read_bytes())==manifest['sha256'], 'unmatched package')
    check(not args.boxed or (args.profile in VM_PROFILES and not args.gc), 'boxed mode requires a VM Release build')
    args.work=work_directory(args.work)/('boxed' if args.boxed else 'profiled' if args.gc else 'high')
    args.step='all'
    fixture=args.work/(args.profile+'-fixture')
    shutil.copytree(p0.FIXTURE,fixture)
    shutil.copytree(ROOT/'validation',fixture,dirs_exist_ok=True)
    if args.boxed:
        shutil.copy2(ROOT/'tools/BoxedProbe.cs',fixture)
    build=fixture/'Editor/ControlBuild.cs'
    cs=build.read_text('utf8').replace('ManagedStrippingLevel.Minimal','ManagedStrippingLevel.High')
    if args.gc:
        cs=cs.replace('development = false','development = true').replace('BuildOptions.None','BuildOptions.Development')
    p0.text(build,cs)

    def setup(base,profile,out):
        def unpack(project):
            with zipfile.ZipFile(archive) as source:
                source.extractall(project)
        p0.stage(base,profile,out,source=unpack)
        assets=out/'project/Assets'
        shutil.copy2(build,assets/'Editor')
        flags=assets/'csc.rsp'
        if args.boxed:
            p0.text(flags,flags.read_text()+'-define:XZLUA_BOXED_VECTORS\n')
        p0.text(flags,flags.read_text()+probe_flags(profile))

    p0.run(args,setup=setup,engine='xlua',fixture=fixture,editor_probe=False)
    out=args.work/args.profile
    target=marker(out/'build.log','XZBUILD').split('|')[1:]
    check(target==['IL2CPP','Release','High'],str(target))
    raw=json.loads(marker(out/'player.log','XZRESULT'))
    counters=read_counters(out/'player.log')
    validate(args.profile,'player',raw,counters,profiled=args.gc,boxed=args.boxed)
    plugin=out/'bin/Control_Data/Plugins/x86_64/xlua.dll'
    check(sha(plugin.read_bytes())==manifest['plugin'],'unexpected plugin in player')
    evidence=dict(profile=args.profile,development=args.gc,settings=target,raw=raw,counters=counters,
                  demand=read_demand(out/'player.log'),
                  summary=manifest['sha256'],plugin=manifest['plugin'],binary=sha((out/'bin/GameAssembly.dll').read_bytes()))
    if args.boxed:
        check(marker(out/'player.log','XZBOXED')=='alias', 'missing boxed alias proof')
        evidence['boxed']=True
    p0.text(out/'result.json',json.dumps(evidence,indent=2)+'\n')
    print(target,[(m['name'],m['gcSamples']) for m in raw['measures']])

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('profile',choices=list(CANDIDATES))
    p.add_argument('--unity',required=True,type=Path)
    p.add_argument('--work',type=Path,default=TEST_ROOT/'verify')
    p.add_argument('--dist',type=Path,default=ROOT/'dist')
    p.add_argument('--gc',action='store_true')
    p.add_argument('--boxed',action='store_true')
    qualify(p.parse_args())

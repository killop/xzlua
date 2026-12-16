"""Create isolated, matched player builds with the production xLua sources."""
import argparse
from pathlib import Path
import shutil

import package
import p0
from workdirs import TEST_ROOT, work_directory

CANDIDATES = {'D':None,'D+':'bridge','E1':'aot','E2':'jit'}
VM_PROFILES = tuple(p for p, engine in CANDIDATES.items() if engine in ('aot','jit'))

def probe_flags(profile):
    flags = '-define:XZLUA_TRACE\n'
    if CANDIDATES[profile]:
        flags += '-define:XZLUA_VM\n'
    if profile == 'D+':
        flags += '-define:XZLUA_STANDARD_HOST\n'
    return flags

def setup(base,profile,out):
    if profile not in CANDIDATES:
        return p0.stage(base,profile,out)
    engine = CANDIDATES[profile]
    plugin = (base.parent if base.name=='probe' else base)/engine/'xlua.dll' if engine else None
    p0.stage(base,profile,out,source=lambda folder:package.assemble(folder,plugin))
    if base.name=='probe':
        assets=out/'project/Assets'
        shutil.copytree(p0.ROOT/'validation',assets,dirs_exist_ok=True)
        flags=assets/'csc.rsp'
        p0.text(flags,flags.read_text()+probe_flags(profile))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=['A','C0','C1','C2',*CANDIDATES])
    parser.add_argument('--work',type=Path)
    parser.add_argument('--unity',type=Path,required=True)
    parser.add_argument('--step',choices=['all','finish'],default='all')
    parser.add_argument('--probe', action='store_true')
    args=parser.parse_args()
    candidate=args.profile in CANDIDATES
    args.work=work_directory(args.work or TEST_ROOT/('candidate' if candidate else 'controls'))
    if args.probe:
        args.work=args.work/'probe'
    if candidate and args.probe and args.step=='finish':
        shutil.copytree(p0.ROOT/'validation',args.work/args.profile/'project/Assets',dirs_exist_ok=True)
    p0.run(args,probe_method='XZControl.Verify.Editor' if candidate else 'ControlProbe.Run',fixture=p0.FIXTURE if args.probe else p0.ROOT/'bench',
           setup=setup,engine='xlua' if candidate else None,editor_probe=args.probe,
           launch=args.probe,generate='ControlBuild.Generate' if args.probe else 'BenchBuild.Generate')

if __name__ == '__main__':
    main()

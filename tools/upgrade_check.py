"""Exercise unchanged official business scripts through migration, upgrade and rollback."""
import argparse
import json
import os
from pathlib import Path

import autobuild
import deploy
import interop
import p0
import sources
import upm
from freeze import check, sha
from matrix import CANDIDATES
from workdirs import TEST_ROOT, work_directory


def run(args):
    work=work_directory(args.work)
    check(work.is_relative_to(TEST_ROOT.resolve()),'use test/')
    project=args.stock.resolve()
    def inputs(p):
        return {name:sha((p/'Assets'/name).read_bytes()) for name,_ in interop.fixture_files(args.upstream)
                if name.endswith(('.cs','.lua'))}
    expected=inputs(project)
    results={}
    previous=None
    for name,dist,packed in (('migrate',args.dist,False),('upgrade',args.candidate,True),
                             ('rollback',args.dist,False)):
        base=work/name
        temp=base/'tmp'
        temp.mkdir(parents=True,exist_ok=True)
        os.environ.update(TEMP=str(temp),TMP=str(temp),TMPDIR=str(temp))
        out=base/args.profile
        next_project=out/'project'
        spec={}
        def setup(_base,profile,dest):
            spec.update(deploy.stage(project,dest/'project',dist,profile,old_dist=previous,
                        stock=previous is None,packed=packed,
                        regenerated=args.regenerated if previous is None else None))
            check(inputs(next_project)==expected,'changed game scripts')
        args.work=base
        args.step='all'
        empty=base/'empty'
        empty.mkdir()
        p0.run(args,setup=setup,fixture=empty,engine='xlua',generate=None,editor_after_build=True,
               editor_probe=True,probe_method='UpstreamTests.Run')
        row=interop.capture(out,args.profile,dist,args.upstream)
        _,row['marker']=autobuild.compiled_bindings(out)
        check(inputs(next_project)==expected,'game inputs changed during build')
        check(row['install']==('local-tarball' if packed else 'local'),'wrong install mode')
        row['retired']=len(spec['retired'])
        row['dependency']=upm.dependency(next_project)
        results[name]=row
        sources.save(base/'transition.json',spec)
        previous,project=dist,next_project
    for k in ('marker','package','plugin','content','dependency'):
        check(results['migrate'][k]==results['rollback'][k],'rollback mismatch '+k)
    check(results['upgrade']['content']!=results['rollback']['content'],'no actual upgrade')
    check(inputs(args.stock)==expected,'source project changed')
    sources.save(work/'transitions.json',dict(profile=args.profile,scripts=upm.digest(expected),results=results))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=CANDIDATES)
    for key in ('work','unity','dist','candidate','stock','regenerated'):
        parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--upstream',type=Path,default=TEST_ROOT/'xzlua-p0/upstream')
    run(parser.parse_args())

"""Build a game with a local or tarball UPM dependency. No Assets framework copy."""
import argparse
import json
import os
from pathlib import Path
import shutil

import autobuild
import interop
import p0
import report
import upm
from freeze import ROOT, check, sha
from matrix import CANDIDATES
from workdirs import TEST_ROOT, work_directory

GAMES = ROOT/'tools/upm'
MODES = ['default','asmdef','mixed','custom']


def asmdef(name, *references, auto=True):
    return dict(name=name,references=list(references),autoReferenced=auto)


def ownership(args):
    out=work_directory(args.work)/args.profile
    check(out.is_relative_to(TEST_ROOT.resolve()) and not out.exists(),'use a new test/ directory')
    temp=out.parent/('tmp-'+args.profile)
    temp.mkdir(parents=True,exist_ok=True)
    interop.stage_package(out.parent,args.profile,out,args.dist)
    assets=out/'project/Assets'
    shutil.copy2(ROOT/'tools/BindingOwnership.cs',assets/'Editor')
    shutil.copy2(GAMES/'Actor.cs',assets)
    log=out/'ownership.log'
    import subprocess
    subprocess.run([args.unity.resolve(),'-quit','-job-worker-count','3','-projectPath',out/'project',
                    '-buildTarget','Win64','-executeMethod','BindingOwnership.Run','-batchmode','-nographics',
                    '-logFile',log],cwd=out,env=dict(os.environ,TMP=str(temp),TEMP=str(temp),TMPDIR=str(temp)),
                   timeout=300,check=True)
    check(report.marker(log,'XZOWNED')=='ok','ownership checks')
    print(args.profile,'ownership checks passed')


def build(args):
    args.work=work_directory(args.work)
    check(args.work.is_relative_to(TEST_ROOT.resolve()),'use test/')
    temp=args.work/('tmp-'+args.profile)
    temp.mkdir(parents=True,exist_ok=True)
    os.environ.update(TEMP=str(temp),TMP=str(temp),TMPDIR=str(temp))
    info=interop.distribution(args.dist,args.profile)
    src=args.work/('fixture-'+args.profile)
    src.mkdir(exist_ok=False)
    game=src/'Game'
    game.mkdir()
    shutil.copy2(GAMES/'Actor.cs',game)
    separate=args.mode=='asmdef'
    named=separate or args.mode=='mixed'
    if named:
        upm.put(game/'Game.asmdef',asmdef('Game',upm.RUNTIME))
    shutil.copy2(GAMES/'PackageSmoke.cs',game if separate else src)
    if separate:
        upm.put(src/'XZLuaGenerated/Game.Generated.asmdef',
                asmdef('Game.Generated',upm.RUNTIME,'Game',auto=False))
    if args.mode=='custom':
        p0.text(src/'Editor/GenPath.cs','''using CSObjectWrapEditor;
public static class CustomGen
{
    [GenPath] public static string Path => "Assets/Bindings/Game/";
}
''')
    if args.mode=='mixed':
        p0.text(src/'Other.cs','''[XLua.LuaCallCSharp] public sealed class Other
{
    public Example.Actor Actor;
    public int Score() => Actor.Count;
}
''')
    # No preserve-all shortcut. Only the project's generated link.xml and
    # real Unity/IL2CPP reachability should retain these bindings.
    def setup(base,group,out):
        p0.stage(base,group,out,source=lambda p:(p/'Assets').mkdir(parents=True))
        project=out/'project'
        upm.install(project,args.dist,info,packed=args.packed)
        p0.text(project/'Assets/link.xml','<linker/>\n')
        if args.high:
            control=project/'Assets/Editor/ControlBuild.cs'
            p0.text(control,control.read_text().replace('ManagedStrippingLevel.Minimal','ManagedStrippingLevel.High'))

    args.step='all'
    p0.run(args,setup=setup,fixture=src,engine='xlua',generate=None,editor_probe=True,
           editor_after_build=True,probe_method='PackageSmoke.Run')
    out=args.work/args.profile
    project=out/'project'
    strip='High' if args.high else 'Minimal'
    check(report.marker(out/'build.log','XZBUILD').split('|')[1:]==['IL2CPP','Release',strip],
          'incorrect player configuration')
    sub='Bindings/Game' if args.mode=='custom' else 'XZLuaGenerated'
    _,marker=autobuild.compiled_bindings(out,sub)
    owner='Game.Generated' if separate else 'Assembly-CSharp'
    for host in ('editor','player'):
        log=out/(host+'.log')
        check(report.marker(log,'XZMODULE')=='|'.join([owner,'Game' if named else 'Assembly-CSharp',marker]),
              'project assembly mismatch')
        check(report.marker(log,'XZRESULT')=='upm-ok','incomplete exercise')
    signatures=(project/'Assets'/sub/'XZSignatures.g.cs').read_text('utf8')
    check('global::Example.Actor' in signatures and
          ('global::Other' in signatures)==(args.mode=='mixed'),'missing game signatures')
    bridge=(project/'Assets'/sub/'DelegatesGensBridge.cs').read_text('utf8')
    check('XZLuaValues.For(translator).PushExamplePoint(' in bridge and
          'XZLuaValues.For(translator).Get(' in bridge,'missing typed delegate codecs')
    result=interop.capture_player(out,args.profile,args.dist,stripping=strip)
    result.update(owner=owner,mode=args.mode,marker=marker,stripping=strip,
                  fixture={p.name:sha(p.read_bytes()) for p in GAMES.glob('*.cs')})
    upm.put(out/'game.json',result)
    print('package verified',result)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=CANDIDATES)
    parser.add_argument('--mode',choices=MODES,default='default')
    parser.add_argument('--packed',action='store_true')
    parser.add_argument('--high',action='store_true')
    parser.add_argument('--dist',type=Path,required=True)
    parser.add_argument('--unity',type=Path,required=True)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--ownership',action='store_true')
    args=parser.parse_args()
    if args.ownership:
        ownership(args)
    else:
        build(args)

"""Build one isolated control. Never share Unity assets, Library or plugin paths."""
from pathlib import Path
import argparse, json, os, re, shutil, subprocess, sys, time
sys.dont_write_bytecode = True
import upstream
from freeze import ROOT, EXPECTED, check, verify_snapshot
FIXTURE = ROOT / 'fixture'
ENGINES = {'A':'xlua','B':'xlua','B1':'xlua','C0':'lua-5.3.5','C1':'zluavm','C2':'zluavm'}

EDITOR_PROFILES = {'A','B','B1','C0'}

def extractor_failure(log):
    # Unity occasionally exits in the per-assembly extractor or its merge step.
    return 'error CS' not in log and any(
        '## Script Compilation Error for: ' + step + ' ' in log
        for step in ('MovedFromExtractor', 'MovedFromExtractorCombine'))


def archive_extractor_log(path):
    # Windows can keep Unity's output file open briefly after the process exits.
    # Keep the failed attempt as evidence without masking other file errors.
    for attempt in range(21):
        try:
            path.replace(path.with_suffix('.extractor.log'))
            return
        except PermissionError as error:
            if getattr(error, 'winerror', None) != 32 or attempt == 20:
                raise
            time.sleep(0.25)


def text(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(data,encoding='utf8',newline='\n')

def stage(base, profile, out, source=None):
    project = out/'project'
    assets = project/'Assets'
    if source:
        source(project)
    else:
        assets.mkdir(parents=True)
    deps = {'com.unity.modules.jsonserialize':'1.0.0'}
    if profile.startswith('C'):
        snapshot = base/'baseline/restored'
        production = verify_snapshot(snapshot)
        check(production.fingerprint(package=out/'package') == EXPECTED, 'package input drift')
        deps['com.code-philosophy.zlua'] = 'file:../../package'
        flags = ['XZ_CURRENT']
    else:
        if not source:
            upstream.verify()
            shutil.copytree(upstream.VENDOR/'Assets', assets, dirs_exist_ok=True)
        if profile == 'B1':
            subprocess.run(['git','apply',ROOT/'patches/001-event-caster.patch'], cwd=project, check=True)
        flags = ['XZ_UPSTREAM'] + (['XZ_WRAP'] if profile == 'A' or source else [])
    text(assets/'csc.rsp', ''.join('-define:'+flag+'\n' for flag in flags))
    text(assets/'link.xml', '<linker><assembly fullname="Assembly-CSharp" preserve="all"/></linker>\n')
    text(project/'ProjectSettings/ProjectVersion.txt','m_EditorVersion: 2022.3.62f2\n')
    text(project/'Packages/manifest.json',json.dumps(dict(dependencies=deps)))
    (assets/'Editor').mkdir(exist_ok=True)
    shutil.copy2(FIXTURE/'Editor/ControlBuild.cs',assets/'Editor')

def run(args, *, fixture=FIXTURE, setup=stage, engine=None, editor_probe=None, launch=True, generate="ControlBuild.Generate", probe_method="ControlProbe.Run"):
    base, profile = args.work.resolve(), args.profile
    out = base/profile
    check(not base.is_relative_to(ROOT), 'use a separate work directory')
    project = out/'project'
    player = out/'bin/Control.exe'
    env = dict(os.environ, XZ_PROFILE=profile, XZ_OUTPUT=str(player), ZLUA_LUA_VERSION_ID=engine or ENGINES[profile])
    def invoke(name, command, marker):
        print(profile,name,flush=True)
        path = out/(name+'.log')
        # A failed rerun must not inherit a success marker from a prior invocation.
        (out/(name+'.seconds')).unlink(missing_ok=True)
        start = time.monotonic()
        code = subprocess.run([*command,'-batchmode','-nographics','-logFile',path],
                              env=env,cwd=out,timeout=1800).returncode
        s = path.read_text('utf-8-sig',errors='replace')
        if code or marker not in s or 'XZFAIL|' in s:
            messages = [l for l in s.splitlines() if re.search(r'error CS|[Ee]xception:|XZFAIL|[Ee]rror:|failed with',l)]
            raise RuntimeError(f'{path} exit={code}, expected {marker}\n'+'\n'.join(messages[:10]))
        text(out/(name+'.seconds'),str(round(time.monotonic()-start,3)))
    def editor(name,method,marker):
        command = [args.unity.resolve(),'-quit','-job-worker-count','3','-projectPath',project,
                   '-buildTarget','Win64','-executeMethod',method]
        try:
            invoke(name,command,marker)
        except RuntimeError:
            log = out/(name+'.log')
            data = log.read_text('utf8',errors='replace')
            if not extractor_failure(data):
                raise
            archive_extractor_log(log)
            invoke(name,command,marker)
    if args.step in ('all','install'):
        check(not out.exists(), f'choose a fresh directory, already exists: {out}')
        setup(base,profile,out)
        editor('install','ControlBuild.Install','XZINSTALL|2022.3.62f2')
    if args.step in ('all','finish'):
        check('XZINSTALL|2022.3.62f2' in (out/'install.log').read_text('utf8',errors='replace'),'installation incomplete')
        if profile == 'C0':
            # Lua 5.3.5 supplies V3 but lacks the prepared call required by
            # the generated bridge. Use the reference's standard dispatch configuration.
            lib = project/'Library/ZLua/LocalIl2CppData-WindowsEditor/il2cpp/libil2cpp'
            conf = lib/'lua/luaconf.h'
            data = conf.read_bytes()
            on, off = b'#define ZLUA_FAST_METATABLE 1', b'#define ZLUA_FAST_METATABLE 0'
            check(data.count(on)+data.count(off)==1, 'unexpected Lua configuration')
            conf.write_bytes(data.replace(on,off))
        shutil.copytree(fixture,project/'Assets',dirs_exist_ok=True)
        editor('generate',generate,'XZGENERATE|done')
        if (profile in EDITOR_PROFILES if editor_probe is None else editor_probe):
            editor('editor',probe_method,'XZRESULT|')
        player.parent.mkdir(exist_ok=True)
        editor('build','ControlBuild.Build','XZBUILD|')
    if launch and args.step in ('all','finish','player'):
        invoke('player',[player],'XZRESULT|')

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=ENGINES)
    parser.add_argument('--unity',required=True,type=Path)
    parser.add_argument('--work',required=True,type=Path)
    parser.add_argument('--step',choices=['all','install','finish','player'],default='all')
    run(parser.parse_args())

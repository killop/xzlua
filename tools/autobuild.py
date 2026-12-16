"""Build auto-generation packages from the verified plugins and test a clean Unity import."""
import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
import zipfile

import interop
import package
import p0
import report
import upstream
from freeze import ROOT, check, sha
from matrix import CANDIDATES
from workdirs import TEST_ROOT, scratch, work_directory


def bundle(work, *, plugins=None, vendor=None, patches=None):
    plugins = plugins or work/'plugins'
    binaries = package.plugins(plugins)
    output = work/'dist'
    output.mkdir(parents=True,exist_ok=False)
    profiles = {}
    for group,engine in CANDIDATES.items():
        with scratch() as tmp:
            plugin = plugins/engine/'xlua.dll' if engine else None
            stage = Path(tmp)/'project'
            options = dict(vendor=vendor)
            if patches is not None:
                options['patches'] = patches
            package.assemble(stage,plugin,**options)
            manifest = report.files(stage/'Assets')
            digest = manifest['Plugins/x86_64/xlua.dll']
            expected = binaries['dlls'][engine] if engine else sha(((vendor or upstream.VENDOR)/'Assets/Plugins/x86_64/xlua.dll').read_bytes())
            check(digest==expected,'wrong packaged plugin')
            dest = output/('XZLua-'+(engine or 'standard')+'.zip')
            package.archive_assets(stage,manifest,dest)
            profiles[group] = dict(zip=dest.name,sha256=sha(dest.read_bytes()),plugin=digest)
    p0.text(output/'validation.json',json.dumps(dict(profiles=profiles,native=binaries),indent=2)+'\n')


def capture(work, group, checkout):
    out = work/group
    entry = interop.capture(out, group, work/'dist', checkout)
    files, marker = compiled_bindings(out)
    entry.update(generated=files,marker=marker)
    if 'install' in entry:
        scripts=interop.distribution(work/'dist',group)['scripts']
    else:
        with zipfile.ZipFile(interop.package(work/'dist',group)[0]) as z:
            check(not any(p.startswith('Assets/XLua/Gen/') for p in z.namelist()), 'pre-generated assets')
            scripts = {p[len('Assets/'):]:sha(z.read(p)) for p in z.namelist()
                       if p.startswith('Assets/XLua/Src/') and p.endswith('.cs')}
    # Record the exact source changes relative to the historical timed packages.
    prior = json.loads((ROOT/'reports/bench.json').read_text('utf8'))['stamps'][group]
    proof = json.loads((work/'dist/validation.json').read_text('utf8')).get('native')
    expected = proof['dlls'][CANDIDATES[group]] if proof and CANDIDATES[group] else prior['dll']
    check(expected == entry['plugin'] and prior['source'].keys() <= scripts.keys(), 'baseline drift')
    entry['changes'] = {p:h for p,h in scripts.items() if prior['source'].get(p) != h}
    return entry


def compiled_bindings(out, sub=None):
    check(not (out/'generate.log').exists(), 'unexpected manual generation')
    log = out/'build.log'
    # p0 can retry a Unity extractor failure after generation already ran.
    # Require the complete original generation and a byte-identical no-op
    # on retry. A zero-write log on its own must still fail.
    archived = log.with_suffix('.extractor.log')
    first = archived.read_text('utf-8-sig',errors='replace') if archived.is_file() else ''
    if any(line.startswith('XZAUTO|') for line in first.splitlines()):
        check(p0.extractor_failure(first),'unexpected generation before retry')
        files, marker = generated(out, archived, sub)
        check(report.marker(log,'XZAUTO') == f'{len(files)}|0|0|{marker}',
              'bindings changed on extractor retry')
    else:
        files, marker = generated(out, log, sub)
    check(report.marker(log,'XZCOMPILED') == marker, 'missing Player assembly marker')
    return files, marker


def generated(out, log, sub=None):
    size, writes, obsolete, marker = report.marker(log,'XZAUTO').split('|')
    gen = out/'project/Assets'/(sub or 'XZLuaGenerated')
    if not sub and not gen.exists():
        gen = out/'project/Assets/XLua/Gen'
    files = {p.name for p in gen.iterdir() if p.suffix in ('.cs','.xml')}
    check(marker.startswith('XZLuaBindings_') and int(size) == int(writes) == len(files)
          and obsolete == '0', 'expected one fresh generation')
    check({'link.xml','XZSignatures.g.cs','DelegatesGensBridge.cs','XLuaGenAutoRegister.cs'} <= files,
          'missing shared support')
    check(not [f for f in files if f.endswith('Wrap.cs') and f != 'EnumWrap.cs'], 'unexpected type wrap')
    # Validate the ownership hashes and recompute the compilation marker independently.
    plan = ''
    for name in sorted(files):
        header, body = (gen/name).read_bytes().split(b'\n', 1)
        digest = sha(body).upper()
        if name.endswith('.cs'):
            check(header.decode() == '// XZLua bindings ' + digest
                  and not body.startswith(b'#if !UNITY_EDITOR'), 'invalid shared output ' + name)
            if name == 'XZSignatures.g.cs':
                stamp = ('\ninternal static class ' + marker + ' {}\n').encode()
                if b'class XZLuaModule' in body:
                    stamp = ('\nnamespace XLua { internal sealed partial class XZLuaModule { ' +
                             'protected override string ContentId => nameof(' + marker + '); } }').encode() + stamp
                check(body.endswith(stamp), 'missing generated marker')
                body = body[:-len(stamp)]
        else:
            check(header.decode() == '<!-- XZLua Player bindings ' + digest + ' -->', 'invalid link.xml')
        plan += name + ':' + sha(body).upper() + '\n'
    check(marker == 'XZLuaBindings_' + sha(plan.encode()).upper(), 'binding content mismatch')
    return sorted(files), marker


def play(args):
    mode = 'collision' if args.collision else ('rename' if args.rename else 'play')
    out = args.work/mode/args.profile
    check(not out.exists(), f'use an empty project for Play verification: {out}')
    project = out/'project'
    assets = project/'Assets'
    interop.stage_package(args.work,args.profile,out,args.dist)
    if args.collision:
        shutil.copy2(ROOT/'tools/TextCollision.cs',assets)
        method = 'TextCollision.Run'
    elif args.rename:
        # Intentionally induce a compiler error in the generated accessor.
        shutil.copy2(ROOT/'tools/BindingLifecycle.cs', assets/'Editor')
        p0.text(assets/'BoundCounter.cs', '[XLua.LuaCallCSharp] public class BoundCounter { public int Before; }\n')
        method = 'BindingLifecycle.Enter'
    else:
        for name, data in interop.fixture_files(args.upstream):
            path = assets/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(data)
        shutil.copy2(ROOT/'tools/AutoPlay.cs',assets)
        method = 'AutoPlay.Enter'
    log = out/'play.log'
    flags = ['-quit'] if args.collision else []
    subprocess.run([args.unity.resolve(),*flags,'-batchmode','-nographics','-job-worker-count','3',
                    '-projectPath',project,'-buildTarget','Win64','-executeMethod',method,
                    '-logFile',log],cwd=out,timeout=240,check=True)
    if args.collision:
        lines = log.read_text('utf8', errors='replace').splitlines()
        rows = [l for l in lines if l.startswith('XZCOLLIDE|')]
        check(len(rows) == 3 and rows[1:] == ['XZCOLLIDE|1|0','XZCOLLIDE|2|0'] and
              int(rows[0].split('|')[2]) >= 4, 'invalid text cache allocation counts')
        print(rows)
    elif args.rename:
        text = log.read_text('utf8', errors='replace')
        check([l for l in text.splitlines() if l.startswith('XZRENAME|')] ==
              ['XZRENAME|1|True', 'XZRENAME|3|True'], 'failed to refresh renamed field')
        check(text.count('\nXZLua deferred stale generated bindings') == 1 and
              text.count('\nXZAUTO|') == 2, 'expected one recovery and two generations')
        print('Renamed field bound after automatic recovery')
    else:
        print(play_results(out))


def play_results(out):
    log = out/'play.log'
    files, marker = generated(out, log)
    text = '\n' + log.read_text('utf-8-sig', errors='replace')
    sessions = text.split('\nXZPLAY|')
    check(len(sessions) == 3 and text.count('\nfinished! use ') == 1,
          'expected two Play entries and only one generation')
    results = {}
    for key, part in zip(('play','repeat'), sessions[1:]):
        check(part.splitlines()[0] == 'True|True|' + marker, 'incorrect binding in ' + key)
        check([l for l in part.splitlines() if l.startswith('XZRESULT|')] ==
              ['XZRESULT|3|273|0|suspended'], 'incomplete ' + key)
        results[key] = interop.verify_runs(part,out/'project/Assets/xLuaTest')
    return dict(results, generated=files, marker=marker)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=['bundle',*CANDIDATES,'report'])
    parser.add_argument('--work',type=Path,default=TEST_ROOT/'autobuild')
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument('--play',action='store_true')
    selector.add_argument('--rename',action='store_true')
    selector.add_argument('--collision',action='store_true')
    parser.add_argument('--unity',type=Path)
    parser.add_argument('--upstream',type=Path,default=TEST_ROOT/'xzlua-p0/upstream')
    args = parser.parse_args()
    args.work = work_directory(args.work)
    check(args.work.is_relative_to(TEST_ROOT.resolve()), 'use test/ for automatic build verification')
    args.dist = args.work/'dist'
    if args.profile == 'bundle':
        bundle(args.work)
    elif args.profile == 'report':
        profiles = {g:capture(args.work,g,args.upstream) for g in CANDIDATES}
        for g in profiles:
            run = play_results(args.work/'play'/g)
            for key in ('generated','marker'):
                check(profiles[g][key] == run[key], g + ' Editor/Player binding mismatch')
            profiles[g].update(run)
        doc = dict(unity=report.UNITY,upstream=upstream.SHA,cases=interop.CASES,profiles=profiles)
        (args.work/'automatic.json').write_text(json.dumps(doc,indent=2)+'\n',encoding='utf8',newline='\n')
    else:
        if not args.unity:
            parser.error('--unity required')
        temp = args.work/('tmp-'+args.profile)
        temp.mkdir(parents=True,exist_ok=True)
        os.environ.update(TEMP=str(temp),TMP=str(temp),TMPDIR=str(temp))
        if args.play or args.rename or args.collision:
            return play(args)
        interop.run(args,automatic=True)
        print(capture(args.work,args.profile,args.upstream))


if __name__ == '__main__':
    main()

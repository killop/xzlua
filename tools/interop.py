"""Run Tencent's pinned Unity UnitTest against xLua and exported Win64 packages."""
import argparse
import json
from pathlib import Path
import re
import zipfile

import p0
import upstream
from freeze import ROOT, check, sha
from gitinputs import blobs, git
from matrix import CANDIDATES
from report import marker
from workdirs import TEST_ROOT, work_directory

PROFILES = ('A', *CANDIDATES)
SUITE = 'Test/UnitTest/'
# Hash the sorted case names from the unmodified v2.1.16 control, not just its count.
CASES = '64cba303abb5f24b9d8ccb0df41c40100d76585d97b17cd69a89e9abbd669be9'
HOST = ROOT/'tools/UpstreamTests.cs'


def fixture_files(checkout):
    names = git(checkout, 'ls-tree', '-rz', '--name-only', upstream.SHA, '--', SUITE)
    names = [n.decode() for n in names.split(b'\0') if n]
    for path, data in blobs(checkout, upstream.SHA, names):
        name = path[len(SUITE):]
        if name == 'xLuaTest/LuaTestCommon.cs':
            branch = b'#elif   UNITY_EDITOR || UNITY_WSA'
            check(data.count(branch) == 1, 'unexpected xLua test platform selector')
            data = data.replace(branch, branch + b' || UNITY_STANDALONE_WIN')
        yield name, data
    yield HOST.name, HOST.read_bytes()


def distribution(dist, profile):
    return json.loads((dist/'validation.json').read_text('utf8'))['profiles'][profile]


def package(dist, profile):
    info = distribution(dist,profile)
    archive = dist/info['zip']
    check(sha(archive.read_bytes()) == info['sha256'], f'{profile} archive mismatch')
    return archive, info


def stage_package(base, profile, out, dist):
    def unpack(project):
        archive, _ = package(dist, profile)
        with zipfile.ZipFile(archive) as src:
            src.extractall(project)
    if profile != 'A' and distribution(dist,profile).get('format') == 'upm':
        import upm
        p0.stage(base,profile,out,source=lambda p:(p/'Assets').mkdir(parents=True))
        info = distribution(dist,profile)
        upm.install(out/'project',dist,info,packed=info.get('install')=='tarball')
    else:
        p0.stage(base, profile, out, source=None if profile == 'A' else unpack)


def run(args, *, automatic=False, control=None):
    args.work = work_directory(args.work)
    fixture = args.work/('test-' + args.profile)
    fixture.mkdir(parents=True, exist_ok=False)
    for name, data in fixture_files(args.upstream):
        target = fixture/name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def setup(base, profile, out):
        if control is not None:
            import shutil
            check(profile=='A' and not automatic, 'original xLua control only')
            p0.stage(base,profile,out,source=lambda project:shutil.copytree(control/'Assets',project/'Assets'))
        else:
            stage_package(base, profile, out, args.dist)

    args.step = 'all'
    p0.run(args, setup=setup, fixture=fixture, engine='xlua',
           editor_probe=True, probe_method='UpstreamTests.Run',
           generate=None if automatic else 'ControlBuild.Generate')


def verify_runs(log, directory):
    # main.lua prints the result of coroutine.resume, so the main thread
    # can finish normally even if the first suite failed.
    runs = log.split('Running 273 tests from 3 test cases')[1:]
    check(len(runs) == 2, f'{directory} expected coroutine and main runs')
    counts = {}
    for run, phase, suffix in zip(runs, ('coroutine', 'main'), ('_co', '')):
        cases = (directory/f'ltest_case_list{suffix}.txt').read_text('utf-8-sig').splitlines()
        failed = (directory/f'ltest_case_failed{suffix}.txt').read_text('utf-8-sig').strip()
        passed = re.findall(r'^LUA: \[\s+OK\s*\] (\S+) \(', run, re.M)
        check(not failed and '[  FAILED  ]' not in run, f'{directory} {phase}\n{failed}')
        check(sha('\n'.join(sorted(cases)).encode()) == CASES and
              sorted(passed) == sorted(cases) and '[  PASSED  ] 273 tests.' in run,
              f'{directory} incomplete or changed {phase} case list')
        counts[phase] = len(passed)
    return counts


def capture_player(out, profile, dist, *, stripping='Minimal'):
    project = out/'project'
    assets = project/'Assets'
    data = out/'bin/Control_Data'
    plugin = 'Plugins/x86_64/xlua.dll'
    digest = sha((data/plugin).read_bytes())
    check(list(data.rglob('xlua.dll'))==[data/plugin], 'expected exactly one Player plugin')
    entry = dict(plugin=digest, assembly=sha((out/'bin/GameAssembly.dll').read_bytes()))
    info = distribution(dist,profile) if profile!='A' else {}
    if info.get('format') == 'upm':
        import upm
        entry['install'] = upm.installed(project,dist,info)
        check(info['plugin']==digest,'wrong UPM plugin')
        entry.update(package=info['sha256'],content=info['content'])
    else:
        check(digest == sha((assets/plugin).read_bytes()), f'{profile} player DLL mismatch')
    if profile == 'A':
        upstream.verify()
        check(digest == sha((upstream.VENDOR/'Assets'/plugin).read_bytes()), 'control DLL')
    elif info.get('format') != 'upm':
        archive, info = package(dist, profile)
        check(digest == info['plugin'], f'{profile} distribution DLL mismatch')
        with zipfile.ZipFile(archive) as src:
            for path in src.namelist():
                if path.endswith(('.cs', '.dll', '.lua', '.txt', '.bytes')):
                    check(src.read(path) == (project/path).read_bytes(), f'{profile} package drift {path}')
        entry['package'] = info['sha256']
    check(marker(out/'build.log', 'XZBUILD').split('|')[1:] == ['IL2CPP','Release',stripping], profile)
    return entry


def capture(out, profile, dist, checkout):
    project = out/'project'
    assets = project/'Assets'
    data = out/'bin/Control_Data'
    for name, expected in fixture_files(checkout):
        if not name.endswith(('.lua', '.cs')):
            continue
        actual = (assets/name).read_bytes()
        check(actual.replace(b'\r\n', b'\n') == expected.replace(b'\r\n', b'\n'), name)
        if name.startswith('StreamingAssets/') and name.endswith('.lua'):
            check((data/name).read_bytes() == actual, f'player test drift {name}')
    entry = capture_player(out, profile, dist)
    for engine, folder in [('editor',assets), ('player',data)]:
        log = out/(engine+'.log')
        entry[engine] = verify_runs(log.read_text('utf8', errors='replace'), folder/'xLuaTest')
        check(marker(log,'XZRESULT') == '3|273|0|suspended', f'{profile} {engine} did not finish')
    return entry


def collect(work, dist, checkout):
    profiles = {g:capture(work/g, g, dist, checkout) for g in PROFILES}
    result = dict(upstream=upstream.SHA, cases=CASES, profiles=profiles)
    (work/'interop.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8',newline='\n')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=(*PROFILES, 'report'))
    parser.add_argument('--work', type=Path, default=TEST_ROOT/'interop')
    parser.add_argument('--dist', type=Path, default=ROOT/'dist')
    parser.add_argument('--upstream', type=Path, default=TEST_ROOT/'xzlua-p0/upstream')
    parser.add_argument('--unity', type=Path)
    args = parser.parse_args()
    if args.profile == 'report':
        print(json.dumps(collect(args.work, args.dist, args.upstream), indent=2))
    else:
        if not args.unity:
            parser.error('--unity is required to build a player')
        run(args)
        print(capture(args.work/args.profile, args.profile, args.dist, args.upstream))

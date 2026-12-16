"""Win64 allocation and retention tests using the actual Bench60 bodies and exported packages."""
import argparse
import os
from pathlib import Path
import zipfile

import extended
import interop
import p0
import race
from freeze import ROOT, check
from matrix import CANDIDATES
from workdirs import TEST_ROOT, work_directory

PROFILES = ('A', *CANDIDATES)
MODES = ('release', 'dev')
FIXTURE = ROOT/'tools/gc'


def between(source, start, end):
    check(source.count(start) == source.count(end) == 1 and source.index(start) < source.index(end),
          'benchmark layout changed, check GC adapter')
    return source[source.index(start):source.index(end)]


def core():
    # Only the timing sink changes. Keep the original calls, using blocks and delegates.
    runner = (race.TEST/'BenchRunner.cs').read_text('utf8')
    body = between(runner, '            void RunLua(', '            foreach (var r in results)')
    return '''using System;
using System.Collections.Generic;
using UnityEngine;
using XLua;
using Bench;

public static class GcWorkloads
{
    public static void Core(LuaEnv env)
    {
            var results = new List<BenchResult>();
''' + body.replace('BenchSuite.Measure(', 'AllocationProbe.Measure(') + '    }\n}\n'


def extra():
    # Suspend setup while C# measures each closure; verify its original full-size
    # checksum before resuming (including listener cleanup and mutations).
    script = extended.SCRIPT.read_text('utf8')
    body = between(script, '    other.IntField = 19', '    rows[#rows+1] = "DONE_OK"')
    check(body.count('    measure(') == len(extended.cases()), 'GC extension coverage')
    return '''local task = coroutine.create(function()
    local function measure(id,n,expected,fn)
        gc_body = fn
        coroutine.yield(tostring(id))
        gc_body = nil
        assert(fn(n)==expected, "extended checksum " .. id)
    end
''' + body + '''end)
function gc_advance()
    local ok, id = coroutine.resume(task)
    assert(ok, id)
    return id or "done"
end
function original_bench_check()
'''


def sources(dev):
    build = (p0.FIXTURE/'Editor/ControlBuild.cs').read_text('utf8')
    if dev:
        check(build.count('BuildOptions.None') == 1, 'build options')
        build = build.replace('BuildOptions.None', 'BuildOptions.Development')
    return {
        'Editor/ControlBuild.cs': build,
        'BenchTypes.cs': (race.TEST/'BenchTypes.cs').read_text('utf8'),
        'XLuaBenchConfig.cs': (race.TEST/'XLuaBenchConfig.cs').read_text('utf8'),
        'GcWorkloads.cs': core(),
        'AllocationProbe.cs': (FIXTURE/'AllocationProbe.cs').read_text('utf8'),
        'Resources/GcExtra.txt': extra(),
        'Resources/GcSoak.txt': (FIXTURE/'soak.lua').read_text('utf8'),
    }


def build(args):
    args.work = (work_directory(args.work)/args.mode).resolve()
    check(args.work.is_relative_to(TEST_ROOT.resolve()), 'GC projects must live under test/')
    temp = args.work/('tmp-'+args.profile)
    temp.mkdir(parents=True, exist_ok=True)
    os.environ.update(TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp))
    fixture = args.work/('fixture-'+args.profile)
    for name, text in sources(args.mode == 'dev').items():
        p0.text(fixture/name, text)

    def setup(base, profile, out):
        def unpack(project):
            archive, _ = interop.package(ROOT/'dist', profile)
            with zipfile.ZipFile(archive) as src:
                src.extractall(project)
        p0.stage(base, profile, out, source=None if profile == 'A' else unpack)

    p0.run(args, setup=setup, fixture=fixture, engine='xlua',
           editor_probe=args.mode == 'dev', probe_method='AllocationProbe.Run')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=PROFILES)
    parser.add_argument('mode', choices=MODES)
    parser.add_argument('--unity', required=True, type=Path)
    parser.add_argument('--work', type=Path, default=TEST_ROOT/'gc60')
    parser.add_argument('--step', choices=('all','finish','player'), default='all')
    build(parser.parse_args())


if __name__ == '__main__':
    main()

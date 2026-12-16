"""Measure allocation of the existing 11 binding operations on Win64 IL2CPP."""
import argparse
import json
import os
from pathlib import Path

import binding_bench as bench
import p0
from freeze import ROOT, check, sha
from workdirs import TEST_ROOT, work_directory

GROUPS = ('Z', 'A', 'D', 'D+', 'E1', 'E2')
STEPS = (0, 20000, 40000)


def fixture():
    # Keep the original performance workload and its archived builds intact.
    files = bench.fixture()
    source = files['BindingBench.cs']
    point = '                Debug.Log($"XZOP|'
    check(source.count(point) == 1, 'binding benchmark changed')
    files['BindingBench.cs'] = source.replace(point,
        '                BindingCounters.Sample(run,name,expected,N);\n' + point)
    files['BindingCounters.cs'] = (ROOT/'tools/BindingCounters.cs').read_text('utf8')
    return files


def parse(log):
    controls = []
    rows = {}
    for line in log.read_text('utf8', errors='replace').splitlines():
        if line.startswith('XZCONTROL|'):
            _, empty, positive = line.split('|')
            controls.append([int(empty), int(positive)])
        if line.startswith('XZALLOC|'):
            _, name, count, sizes, cycles = line.split('|')
            series = rows.setdefault(name, {})
            check(count not in series, 'duplicate sample')
            data = dict(bytes=list(map(int, sizes.split(','))), gc=list(map(int, cycles.split(','))))
            check(all(len(v) == 5 and min(v) >= 0 for v in data.values()), 'counter data')
            series[count] = data
    check(len(controls) == 1 and controls[0][1] >= 1024 and 0 <= controls[0][0] < controls[0][1],
          'failed allocation controls')
    check(list(rows) == bench.NAMES and all(list(map(int, v)) == list(STEPS) for v in rows.values()),
          'missing allocation sample')
    return dict(control=controls[0], rows=rows)


def measure(args):
    args.work = work_directory(args.work)
    check(args.work.is_relative_to(TEST_ROOT.resolve()), 'use test/ for allocation builds')
    files = fixture()
    groups = {g:(args.work, g, args.dist) for g in GROUPS}
    for group in groups:
        args.profile = group
        if not (args.work/group/'bin/GameAssembly.dll').exists():
            bench.build(args, files=files)

    def stamps():
        records = bench.measure(args.unity, groups, 0, files=files)
        return {g:row['build'] for g,row in records.items()}

    proof = dict(builds=stamps(), fixtures={k:sha(v.encode()) for k,v in files.items()},
                 samples={g:[] for g in groups})
    for k in range(3):
        for group in GROUPS[k:]+GROUPS[:k]:
            out = args.work/group
            temp = work_directory(args.work/('tmp-'+group))
            temp.mkdir(parents=True, exist_ok=True)
            os.environ.update(TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp))
            bench.sample(out, group, args.unity, 'player', 'alloc-'+str(k))
            proof['samples'][group].append(parse(out/f'player-alloc-{k}.log'))
    check(proof['builds'] == stamps(), 'benchmark inputs changed')
    p0.text(args.work/'allocations.json', json.dumps(proof, indent=2)+'\n')
    return proof


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('work','dist','checkout','unity'):
        parser.add_argument('--'+name, type=Path, required=True)
    measure(parser.parse_args())

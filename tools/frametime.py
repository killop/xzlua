"""Long-run P50/P95/P99/P99.9 frame-time and GC-pause regression suite (Player IL2CPP)."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess

from freeze import ROOT, check, sha
import interop
import p0
import scale_reference
import upstream
from workdirs import TEST_ROOT, work_directory

PROBE = ROOT/'tools/gc/FrameTimeProbe.cs'
GROUPS = ('A', 'Z', 'D+', 'E1', 'E2')


def build(args):
    group = args.profile
    original = group == 'Z'
    src = args.work/('fixture-'+group)
    p0.text(src/'FrameTimeProbe.cs', PROBE.read_text('utf8'))

    def setup(base, profile, out):
        if original:
            p0.stage(base, profile, out, source=lambda p: (p/'Assets').mkdir(parents=True))
            scale_reference.install_reference(out/'project', args.checkout)
        else:
            interop.stage_package(base, profile, out, args.dist)

    args.step = 'all'
    p0.run(args, fixture=src, setup=setup, engine='lua-5.3.5' if original else 'xlua',
           generate='ControlBuild.Generate' if group in ('A', 'Z') else None,
           editor_probe=False, launch=False)


def parse_summary(raw, log_path):
    check('XZRESULT|frametime-ok' in raw and 'XZFAIL|' not in raw, str(log_path))
    for line in raw.splitlines():
        if line.startswith('XZFT|summary|'):
            parts = line.split('|')
            check(len(parts) == 22, f'malformed XZFT line: {line}')
            return dict(
                frames=int(parts[2]),
                p50Ms=float(parts[3]),
                p90Ms=float(parts[4]),
                p95Ms=float(parts[5]),
                p99Ms=float(parts[6]),
                p999Ms=float(parts[7]),
                maxMs=float(parts[8]),
                meanMs=float(parts[9]),
                steadyP50Ms=float(parts[10]),
                steadyP99Ms=float(parts[11]),
                steadyAllocMaxBytes=int(parts[12]),
                steadyAllocTotalBytes=int(parts[13]),
                burstAllocTotalBytes=int(parts[14]),
                gcCollections=int(parts[15]),
                gcMaxPauseMs=float(parts[16]),
                luaKbMin=int(parts[17]),
                luaKbMax=int(parts[18]),
                checksum=int(parts[19]),
                waves=int(parts[20]),
                abiMask=int(parts[21]),
            )
    raise AssertionError('missing XZFT|summary line in ' + str(log_path))


def sample(out, group, k):
    log = out/f'player-{k}.log'
    cmd = [out/'bin/Control.exe', '-batchmode', '-nographics', '-logFile', log]
    env = dict(os.environ, XZ_PROFILE=group, ZLUA_LUA_VERSION_ID='lua-5.3.5' if group == 'Z' else 'xlua')
    subprocess.run(cmd, check=True, timeout=600, cwd=out, env=env)
    return parse_summary(log.read_text('utf8', errors='replace'), log)


def summarize_runs(runs):
    keys = ('p50Ms', 'p90Ms', 'p95Ms', 'p99Ms', 'p999Ms', 'maxMs', 'meanMs',
            'steadyP50Ms', 'steadyP99Ms', 'gcMaxPauseMs')
    out = {k: round(median(r[k] for r in runs), 4) for k in keys}
    out['steadyAllocMaxBytes'] = max(r['steadyAllocMaxBytes'] for r in runs)
    out['steadyAllocTotalBytes'] = max(r['steadyAllocTotalBytes'] for r in runs)
    out['burstAllocTotalBytes'] = int(median(r['burstAllocTotalBytes'] for r in runs))
    out['gcCollections'] = int(median(r['gcCollections'] for r in runs))
    out['luaKbMin'] = int(median(r['luaKbMin'] for r in runs))
    out['luaKbMax'] = int(median(r['luaKbMax'] for r in runs))
    out['jitterP99OverP50'] = round(out['p99Ms'] / out['p50Ms'], 3) if out['p50Ms'] > 0 else 0.0
    out['checksum'] = runs[0]['checksum']
    out['waves'] = runs[0]['waves']
    out['abiMask'] = runs[0]['abiMask']
    return out


def measure(work, groups, dist, runs):
    work = work_directory(work)
    probe_hash = sha(PROBE.read_bytes())
    proof = dict(probe=probe_hash, frames=1200, rounds=runs, profiles={})
    for g in groups:
        out = work/g
        check((out/'bin/Control.exe').is_file(), f'missing player for {g}: {out}')
        if g == 'Z':
            upstream.verify_zlua()
            build_info = dict(commit=upstream.ZLUA, assembly=sha((out/'bin/GameAssembly.dll').read_bytes()))
        else:
            build_info = interop.capture_player(out, g, dist)
        proof['profiles'][g] = dict(build=build_info, runs=[])

    # Interleave rounds across candidates to cancel thermal/OS drift.
    for k in range(runs):
        offset = k % len(groups)
        for g in list(groups[offset:]) + list(groups[:offset]):
            print(f'frametime round {k} {g}', flush=True)
            proof['profiles'][g]['runs'].append(sample(work/g, g, k))

    checksums = set()
    for g, entry in proof['profiles'].items():
        summary = summarize_runs(entry['runs'])
        entry['summary'] = summary
        checksums.add((summary['checksum'], summary['waves']))
        check(all(r['checksum'] == summary['checksum'] and r['waves'] == summary['waves'] for r in entry['runs']),
              f'checksum drift in {g}')
    check(len(checksums) == 1, f'cross-engine checksum mismatch: {checksums}')
    return proof


def write_csv(proof, path):
    cols = ('profile', 'p50Ms', 'p90Ms', 'p95Ms', 'p99Ms', 'p999Ms', 'maxMs', 'meanMs',
            'steadyP50Ms', 'steadyP99Ms', 'jitterP99OverP50', 'steadyAllocMaxBytes',
            'burstAllocTotalBytes', 'gcCollections', 'gcMaxPauseMs', 'luaKbMin', 'luaKbMax', 'abiMask')
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for g, entry in proof['profiles'].items():
            s = entry['summary']
            w.writerow([g, *(s[c] for c in cols[1:])])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=(*GROUPS, 'measure'))
    parser.add_argument('--unity', type=Path, default=None)
    parser.add_argument('--work', type=Path, default=TEST_ROOT/'frametime')
    parser.add_argument('--dist', type=Path, default=ROOT/'dist/0.2.11/upm')
    parser.add_argument('--checkout', type=Path, default=ROOT.parent/'zxlua')
    parser.add_argument('--groups', nargs='+', default=list(GROUPS))
    parser.add_argument('--runs', type=int, default=3)
    parser.add_argument('--out', type=Path, default=None)
    args = parser.parse_args()
    if args.profile == 'measure':
        doc = measure(args.work, args.groups, args.dist, args.runs)
        out = args.out or (work_directory(args.work)/'frametime.json')
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(doc, indent=2)+'\n', encoding='utf8', newline='\n')
        write_csv(doc, out.with_suffix('.csv'))
        print(json.dumps({g: e['summary'] for g, e in doc['profiles'].items()}, indent=2))
    else:
        check(args.unity is not None, '--unity required when building a player')
        build(args)


if __name__ == '__main__':
    main()

"""Run 20 additional workloads on exactly the eight players from tools/race.py."""
import argparse
import json
import math
import re
import statistics
import time
from pathlib import Path

import race
from freeze import check, sha, ROOT
from report import UNITY, files

SCRIPT = ROOT/'extras/extended.lua'
VERIFY_INPUTS = ROOT/'extras/verify_inputs.lua'
EXPECTED_INPUTS = 'INPUTS|keys=8192|gc=128|alias=ok'


def verify_inputs(product, results):
    # Keep correctness stress outside the measured processes. Require the
    # actual measured binaries and the identical script for all four hosts.
    stamps = json.loads((results/'bench.json').read_text('utf8'))['stamps']
    digest = sha(VERIFY_INPUTS.read_bytes())
    for group in race.CANDIDATES:
        player = product/group
        check(race.stamp(player,group,None)==stamps[group], 'input check player '+group)
        target = results/('inputs-'+group)
        check(race.invoke(player,target,VERIFY_INPUTS)==EXPECTED_INPUTS, 'input checks '+group)
        check(sha(target.with_suffix('.txt.lua').read_bytes())==digest, 'input check script changed')
    print('Verified input lifetime, mixed calls and packed writes on all four candidates')


def cases():
    specs = [tuple(map(int, row)) for row in re.findall(
        r'^\s*measure\((\d+), (\d+), (\d+), function\(n\)', SCRIPT.read_text('utf8'), re.M)]
    check([v[0] for v in specs] == list(range(41,61)), 'extra case list')
    return specs


def parse(raw):
    lines = raw.splitlines()
    check(len(lines)==22 and lines[-1]=='DONE_OK' and lines[0].startswith('EXT|'),
          'incomplete extended trial: '+raw[:120])
    frequency = int(lines[0].split('|',1)[1])
    check(frequency > 0, 'invalid Stopwatch frequency')
    samples = []
    for line, spec in zip(lines[1:-1], cases(), strict=True):
        i, n, result, times = line.split('|')
        check((int(i),int(n),int(result))==spec, 'wrong workload or checksum: '+line)
        ticks = list(map(int, times.split(',')))
        check(len(ticks)==5 and min(ticks)>0, 'invalid elapsed time')
        samples.append(ticks)
    return frequency, samples


def verify_core(core):
    check(core['unity']==UNITY and core['build']=='Win64 IL2CPP Release Minimal', 'platform')
    check(core['workload']==files(race.TEST), 'core benchmark input')
    check(set(core['stamps'])==set(race.GROUPS), 'incomplete binary list')
    race.verify_hosts(core['stamps'])
    check(core['stamps']['A']['wraps'] and all(core['stamps'][g]['engine']==g for g in race.GROUPS),
          'generated xLua control required')
    check([tuple(row) for row in core['order']]==race.ORDER, 'schedule')
    check(core['checks']=={g:race.PREFLIGHT for g in race.GROUPS}, 'preflight')
    check(len(core['labels'])==40 and all(label.startswith(f'{i:02}. ')
          for i,label in enumerate(core['labels'],1)), 'core labels')
    for order, trial in zip(race.ORDER,core['runs'],strict=True):
        check(tuple(trial)==order, 'core run order')
        check(all(math.isfinite(row['startupMs']) and row['startupMs']>0 for row in trial.values()),
              'invalid startup timing')
    medians, pairs = race.compare(core['runs'])
    check(medians==core['medians'] and pairs==core['comparisons'], 'core medians')
    check(core['allFaster'] is all(pair['wins']==40 for pair in pairs.values()), 'core verdict')


def trials(doc):
    """Return the two separately timed suites, in ns per operation."""
    core = doc['core']
    verify_core(core)
    check(doc['script']==sha(SCRIPT.read_bytes()), 'extra benchmark input')
    specs = cases()
    check(doc['cases']==[list(spec) for spec in specs], 'case metadata')
    freq = doc['frequency']
    check(type(freq) is int and freq>0, 'invalid frequency')
    data = []
    for order, first, extra in zip(race.ORDER,core['runs'],doc['ticks'],strict=True):
        check(tuple(extra)==order, 'extension run order')
        row = {}
        for g in order:
            values = first[g]['ns'].copy()
            for (_,n,_), ticks in zip(specs,extra[g],strict=True):
                check(len(ticks)==5 and all(type(x) is int and x>0 for x in ticks), 'invalid sample')
                values.append(statistics.median(ticks)*1e9/(freq*n))
            row[g] = values
        data.append(row)
    return data


def run(base, product, results):
    core = json.loads((results/'bench.json').read_text('utf8'))
    verify_core(core)
    outputs, stamps, source = race.players(base, product)
    check(stamps==core['stamps'], 'must use the same players for both suites')
    for g in race.GROUPS:
        for key, expected in race.PREFLIGHT.items():
            check((results/f'{g}-{key}.txt').read_text('utf-8-sig').strip()==expected, 'preflight '+g)
    for idx,row in enumerate(core['runs'],1):
        for g, sample in row.items():
            raw = (results/f'run{idx}-{g}.txt').read_text('utf-8-sig').strip()
            check(race.parse(raw)==(core['labels'],sample), 'core trial '+g)
    folder = results/'extra'
    folder.mkdir(exist_ok=False)
    script = sha(SCRIPT.read_bytes())
    ticks, frequency = [], None
    for idx,order in enumerate(race.ORDER,1):
        print('extended round',idx,*order,flush=True)
        trial = {}
        for g in order:
            target = folder/f'run{idx}-{g}'
            clock, trial[g] = parse(race.invoke(outputs[g],target,SCRIPT))
            check(sha(target.with_suffix('.txt.lua').read_bytes())==script, 'script changed')
            if frequency is None:
                frequency = clock
            check(clock==frequency, 'inconsistent timer')
            time.sleep(.35)
        ticks.append(trial)
    for g, out in outputs.items():
        check(stamps[g]==race.stamp(out,g,source), 'player changed: '+g)
    doc = dict(core=core,script=script,cases=[list(row) for row in cases()],
               frequency=frequency,ticks=ticks)
    trials(doc)
    (results/'bench60.json').write_text(json.dumps(doc,separators=(',',':'))+'\n',encoding='utf8',newline='\n')
    print('Verified 8 players, 8 rounds, 40 core cases and 20 additional cases')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('base','product','results'):
        parser.add_argument(name,type=Path)
    args = parser.parse_args()
    run(**vars(args))
    verify_inputs(args.product,args.results)

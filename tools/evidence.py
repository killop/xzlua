"""Cross-check the exports, raw trials and rebuilds before writing a report."""
import argparse
import json
from pathlib import Path

from deliver import COUNTERS, validate, validate_demand
from freeze import check, sha
from p0 import text
from matrix import VM_PROFILES
from race import CANDIDATES, ORDER, GROUPS, PREFLIGHT, TEST, compare, parse, verify_hosts
from report import files, UNITY
from summary import render


MODES={'high':tuple(CANDIDATES), 'profiled':tuple(CANDIDATES),
       'boxed':VM_PROFILES}


def verify(bench, manifest, high):
    check(bench['unity'] == UNITY and bench['build'] == 'Win64 IL2CPP Release Minimal', 'build')
    check(bench['workload'] == files(TEST), 'benchmark source mismatch')
    check([tuple(order) for order in bench['order']] == ORDER, 'benchmark schedule')
    check(bench['checks']=={g:PREFLIGHT for g in GROUPS}, 'incorrect preflight results')
    check(manifest['counters']==COUNTERS, 'counter schema mismatch')
    check(set(bench['stamps']) == set(GROUPS), 'incomplete binaries')
    verify_hosts(bench['stamps'])
    for order, row in zip(ORDER, bench['runs'], strict=True):
        check(tuple(row) == order, 'wrong run order')
    medians, results = compare(bench['runs'])
    check(medians == bench['medians'] and results == bench['comparisons'], 'incorrect medians or ratios')
    check(bench['allFaster'] is all(row['wins'] == 40 for row in results.values()), 'incorrect verdict')
    products = manifest['profiles']
    check(set(products) == set(CANDIDATES), 'missing export')
    check(set(high) == set(MODES), 'missing High mode')
    for mode, expected in MODES.items():
        check(set(high[mode]) == set(expected), 'missing High player')
    # Identical workloads and binding inputs must resolve through the same
    # generated methods, even when the backend-specific codecs differ.
    reference = bench['stamps']['D']
    signature = reference['generated'].get('XZSignatures.g.cs')
    check(bool(signature), 'missing signature source')
    for profile, product in products.items():
        build = bench['stamps'][profile]
        check(build['generated'].get('XZSignatures.g.cs') == signature and
              build['signatures'] == reference['signatures'], profile + ' signature mismatch')
        check(not build['wraps'] and build['signatures'] > 0, profile + ' generated code')
        check(build['assembly'] == product['benchmarkAssembly'] and build['dll'] == product['plugin'],
              profile + ' unmatched benchmark')
        check(set(product['runs']) == {'editor','player'}, 'missing validation run')
        for host, sample in product['runs'].items():
            validate_demand(sample['demand'])
            validate(profile, host, sample['raw'], sample['counters'])
        binaries = {product['assembly']}
        for mode, versions in high.items():
            if profile not in MODES[mode]:
                continue
            sample = versions[profile]
            check(sample.get('boxed',False) is (mode=='boxed'), 'wrong vector mode')
            check(sample['profile'] == profile and sample['development'] is (mode == 'profiled')
                  and sample['settings'] == ['IL2CPP','Release','High'], 'wrong High player')
            check(sample['summary'] == product['sha256'] and sample['plugin'] == product['plugin'],
                  profile + ' wrong package')
            check(sample['binary'] not in binaries, profile + ' repeated build')
            binaries.add(sample['binary'])
            validate_demand(sample['demand'])
            validate(profile, 'player', sample['raw'], sample['counters'], profiled=sample['development'],
                     boxed=mode=='boxed')


def load(path):
    return json.loads(path.read_text('utf8'))


def collect(results, dist, rebuilds, destination):
    bench = load(results/'bench.json')
    manifest = load(dist/'validation.json')
    high = {mode:{p:load(rebuilds/mode/p/'result.json') for p in names}
            for mode,names in MODES.items()}
    verify(bench, manifest, high)
    for profile, product in manifest['profiles'].items():
        check(sha((dist/product['zip']).read_bytes()) == product['sha256'], 'package ' + profile)
        for mode in high:
            if profile not in MODES[mode]:
                continue
            dll = rebuilds/mode/profile/'bin/GameAssembly.dll'
            check(sha(dll.read_bytes()) == high[mode][profile]['binary'], str(dll))
    for profile in GROUPS:
        for name, expected in PREFLIGHT.items():
            preflight=results/f'{profile}-{name}.txt'
            check(preflight.read_text('utf-8-sig').strip()==expected,str(preflight))
    for index, row in enumerate(bench['runs'],1):
        for profile, sample in row.items():
            source = results/f'run{index}-{profile}.txt'
            labels, values = parse(source.read_text('utf-8-sig').strip())
            check(labels == bench['labels'] and values == sample, str(source))
    destination.mkdir(parents=True, exist_ok=True)
    for name, data in [('validation',manifest),('bench',bench),('high',high)]:
        text(destination/(name + '.json'), json.dumps(data,indent=2) + '\n')
    text(destination/'Win64.md', render(bench))
    print('Benchmark, exports and High builds match')
    return bench['allFaster']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('results','dist','rebuilds','destination'):
        parser.add_argument(arg,type=Path)
    if not collect(**vars(parser.parse_args())):
        print('PERFORMANCE GATE FAILED')
        raise SystemExit(2)

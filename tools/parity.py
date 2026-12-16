"""Compare a single Lua contract on all XZLua Editor and Win64 Player hosts."""
import argparse
import csv
import json
import os
from pathlib import Path
import re
import shutil

import autobuild
import interop
import p0
import report
import upm
from freeze import ROOT, check, sha
from matrix import CANDIDATES, probe_flags
from workdirs import TEST_ROOT, work_directory

FIXTURE = ROOT/'tools/parity'
FILES = {'ParityProbe.cs': FIXTURE/'ParityProbe.cs', 'Resources/Parity.txt': FIXTURE/'Parity.lua',
         'MixedOverloads.cs': FIXTURE/'MixedOverloads.cs',
         'BindingChecks.cs': FIXTURE/'BindingChecks.cs', 'Actor.cs': p0.FIXTURE/'Actor.cs'}
# Preserve the fixtures of previously timed packages.
ACTION_FILES = dict(FILES, **{'BindingChecks.cs': ROOT/'reports/shared/BindingChecks.v7.cs.txt'})
ROUTE_FILES = dict(FILES, **{'BindingChecks.cs': ROOT/'reports/lean/BindingChecks.v6.cs.txt'})
INPUT_FILES = dict(FILES, **{'BindingChecks.cs': ROOT/'reports/direct/BindingChecks.v5.cs.txt'})
PREVIOUS_FILES = dict(FILES, **{'BindingChecks.cs': ROOT/'reports/binding/BindingChecks.v2.cs.txt'})


def fixtures(dist):
    info = interop.distribution(dist,'D')
    if 'scripts' in info:
        current = 'XLua/Src/XZLua/Inputs.cs' in info['scripts']
    else:
        import zipfile
        with zipfile.ZipFile(dist/info['zip']) as archive:
            current = any(name.endswith('XLua/Src/XZLua/Inputs.cs') for name in archive.namelist())
    if not current:
        return PREVIOUS_FILES
    # Match the bridge capability even for Assets archives and local
    # builds with a custom version number.
    bridge = interop.distribution(dist,'D+')
    key = 'XLua/Src/XZLua/Layout.cs'
    if 'scripts' in bridge:
        layout = dist/'bridge/com.xzlua.runtime'/upm.map_path(key)
        check(sha(layout.read_bytes())==bridge['scripts'][key], 'bridge layout changed')
        body = layout.read_bytes()
    else:
        import zipfile
        with zipfile.ZipFile(dist/bridge['zip']) as archive:
            body = archive.read('Assets/'+key)
    if b'DeclareField(' in body:
        return FILES
    if b'xzlua_try_action' in body:
        return ACTION_FILES
    return ROUTE_FILES if b'xzlua_learn_route' in body else INPUT_FILES


HOSTS = ('editor','player')
# Ordered IDs and the presence of an oracle. Do not silently lose the same case on all hosts.
SCHEMA = '8cc0c0f4083b9ba8d4008a8df484626523d4decaf5a8307d73b5e79e8d8ca8d5'


def build(args, group):
    args = argparse.Namespace(**vars(args))
    args.profile = group
    out = args.work/group
    check(not out.exists(), f'use a fresh directory: {out}')
    temp = args.work/('tmp-'+group)
    temp.mkdir(parents=True, exist_ok=True)
    fixture = args.work/('fixture-'+group)
    fixture.mkdir(exist_ok=False)
    os.environ.update(TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp))
    for name, source in fixtures(args.dist).items():
        dest = fixture/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,dest)

    def setup(base,profile,work):
        interop.stage_package(base,profile,work,args.dist)
        flags = work/'project/Assets/csc.rsp'
        control='-define:XZLUA_LINEAR_BINDING\n-define:XZLUA_LEGACY_SLOTS\n' if args.control else ''
        p0.text(flags,flags.read_text()+control+probe_flags(profile))

    args.step = 'all'
    p0.run(args,setup=setup,fixture=fixture,engine='xlua',generate=None,
           editor_probe=True,editor_after_build=True,probe_method='XZControl.ParityProbe.Run')


def read_cases(text):
    rows = {}
    for line in text.splitlines():
        if not line.startswith('XZCASE|'):
            continue
        parts = line.split('|')
        check(len(parts) == 4 and all(parts) and re.fullmatch('[A-Za-z0-9.-]+',parts[1]),
              'malformed observation: ' + line)
        _, key, value, expected = parts
        check(key not in rows, 'duplicate case ' + key)
        rows[key] = value, expected
    schema = '\n'.join(f"{key}|{expected != '-'}" for key, (_, expected) in rows.items())
    digest = sha(schema.encode())
    check(digest == SCHEMA, f'incomplete or changed case inventory ({len(rows)}, {digest})')
    return rows


def check_paths(marker, group, host):
    unity, editor, generated, jit, *counts = marker.split('|')
    check(unity == report.UNITY and editor == str(host == 'editor') and generated == 'True',
          'wrong Unity host or missing bindings')
    check(jit == str(int(CANDIDATES[group] == 'jit')), 'wrong JIT configuration')
    entries, compiled, cached, typed, reflected = map(int,counts)
    check(typed > 0 and reflected > 0, 'missing typed or reflection calls')
    if jit == '1':
        check(entries > 0 and compiled > 0, 'missing JIT execution')
    else:
        check(entries == compiled == 0, 'unexpected JIT execution')
    if CANDIDATES[group]:
        check(cached > 0, 'no cached calls')
    else:
        check(cached == 0, 'unexpected cached calls')
    return dict(jitEntries=entries,compiledCalls=compiled,cachedCalls=cached,
                typedCalls=typed,reflectedCalls=reflected)


def differences(samples):
    """D/Editor is a comparator, not the specification. Also check each local contract."""
    reference = samples['D/editor']
    issues = []
    def compare(host, key, reason, actual, wanted):
        if actual != wanted:
            issues.append(dict(host=host,case=key,reason=reason,actual=actual,expected=wanted))

    for host, rows in samples.items():
        for key, (value, expected) in rows.items():
            if expected != '-':
                compare(host,key,'contract',value,expected)
            if key.startswith('hot.'):
                compare(host,key,'before warmup',value,rows['initial.'+key[4:]][0])
            if host != 'D/editor':
                compare(host,key,'D/editor',value,reference[key][0])
                compare(host,key,'D/editor oracle',expected,reference[key][1])
    return issues


def capture(out, group, dist, samples):
    for stage in ('install','build',*HOSTS):
        check((out/(stage+'.seconds')).is_file(), f'unfinished {group} {stage}')
    assets = out/'project/Assets'
    files = fixtures(dist)
    for name, source in files.items():
        check((assets/name).read_bytes() == source.read_bytes(), f'{group} fixture drift: {name}')
    check((assets/'csc.rsp').read_text().endswith(probe_flags(group)), 'probe flags drift ' + group)
    entry = interop.capture_player(out,group,dist)
    entry['control']='XZLUA_LINEAR_BINDING' in (assets/'csc.rsp').read_text()
    _, entry['marker'] = autobuild.compiled_bindings(out)
    for host in HOSTS:
        log = out/(host+'.log')
        check(report.marker(log,'XZRESULT') == 'parity-ok' and
              report.marker(log,'XZBINDING') == '2|ok', str(log))
        try:
            stats = check_paths(report.marker(log,'XZPARITY'),group,host)
            if files is FILES:
                check(report.marker(log,'XZSTORAGE')=='2|ok', 'missing storage checks')
                stats['storageEnvironments']=2
            if files is FILES or files is ACTION_FILES:
                check(report.marker(log,'XZACTIONS')=='2|ok', 'missing typed action checks')
                stats['actionEnvironments']=2
            if files is FILES or files is ACTION_FILES or files is ROUTE_FILES:
                check(report.marker(log,'XZROUTES')=='2|ok', 'missing route checks')
                stats['routeEnvironments']=2
            if files is not PREVIOUS_FILES:
                check(report.marker(log,'XZINPUTS')=='2|32', 'missing checked inputs')
                stats['reusedInputs']=32
            rows = read_cases(log.read_text('utf-8-sig',errors='replace'))
        except ValueError as e:
            raise ValueError(f'{log}: {e}') from e
        samples[group+'/'+host] = rows
        digest = sha('\n'.join(k+'|'+v for k,(v,_) in rows.items()).encode())
        entry[host] = dict(**stats,observations=digest)
    return entry


def collect(work, dist):
    result = work/'parity.json'
    result.unlink(missing_ok=True)
    samples = {}
    profiles = {g:capture(work/g,g,dist,samples) for g in CANDIDATES}
    check(len({profiles[g]['marker'] for g,engine in CANDIDATES.items() if engine}) == 1,
          'different bindings in bridge, AOT and JIT builds')
    check(len({r['control'] for r in profiles.values()})==1,'mixed control flags')
    issues = differences(samples)
    reference = samples['D/editor']
    with (work/'cases.csv').open('w',encoding='utf8',newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['case','D/editor expectation',*samples])
        for key, (_,expected) in reference.items():
            writer.writerow([key,expected,*(rows[key][0] for rows in samples.values())])
    data = dict(unity=report.UNITY, bindingEnvironments=2, schema=SCHEMA, cases=len(reference), hosts=len(samples),
                expectations=sum(e != '-' for _,e in reference.values()),
                warmPairs=sum(k.startswith('hot.') for k in reference),
                fixtures={k:sha(p.read_bytes()) for k,p in fixtures(dist).items()}, profiles=profiles,
                differences=issues)
    p0.text(result,json.dumps(data,indent=2)+'\n')
    if issues:
        raise ValueError(f'{len(issues)} differences, first {issues[0]}, see {result}')
    print(f'{len(samples)} hosts x {len(reference)} observations, no differences. {result}')
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=[*CANDIDATES,'all','report'])
    parser.add_argument('--work',type=Path,default=TEST_ROOT/'parity')
    parser.add_argument('--dist',type=Path,default=ROOT/'dist/auto')
    parser.add_argument('--control',action='store_true',help='linear lookup and original xLua callback ABI')
    parser.add_argument('--unity',type=Path)
    args = parser.parse_args()
    args.work = work_directory(args.work)
    check(args.work.is_relative_to(TEST_ROOT.resolve()), 'use test/ for parity verification')
    if args.profile == 'report':
        collect(args.work,args.dist)
    else:
        if not args.unity:
            parser.error('--unity is required')
        if args.profile == 'all':
            for group in CANDIDATES:
                build(args,group)
            collect(args.work,args.dist)
        else:
            build(args,args.profile)


if __name__ == '__main__':
    main()

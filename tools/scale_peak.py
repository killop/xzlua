"""Compare Win64 process high-water marks using already validated ScaleProbe Players."""
import argparse
import ctypes as c
import json
import os
from pathlib import Path
import subprocess
import time

import interop
import memory_runs
import p0
import scale
from freeze import check, sha
from workdirs import work_directory


FLAGS = ['-batchmode','-force-d3d11','-screen-width','1280','-screen-height','720','-screen-fullscreen','0']


class Counters(c.Structure):
    _fields_ = [('size',c.c_uint32),('faults',c.c_uint32)] + [
        (name,c.c_size_t) for name in ('peakWorking','working','peakPaged','paged',
                                       'peakNonPaged','nonPaged','commit','peakCommit','private')]


def build_xlua(work,unity):
    """Create the original generated control with scale.py's exact C# sources."""
    work = work_directory(work)
    memory_runs.env_for(work,'A')
    args = argparse.Namespace(work=work,profile='A',unity=unity,step='all')
    fixture = work/'fixture-A'
    p0.text(fixture/'Types.cs',scale.fixture(1000,False,False))
    p0.text(fixture/scale.PROBE.name,scale.PROBE.read_text('utf8'))
    p0.run(args,fixture=fixture,engine='xlua',editor_probe=False,launch=False)
    folder = work/'A'
    doc = interop.capture_player(folder,'A',None)
    assets = folder/'project/Assets'
    doc.update(sources=sha((assets/'Types.cs').read_bytes()),
               probe=sha((assets/scale.PROBE.name).read_bytes()))
    p0.text(folder/'scale.json',json.dumps(doc,indent=2)+'\n')
    return folder


def player(folder):
    doc = json.loads((folder/'scale.json').read_text('utf8'))
    binaries = {'plugin':'Control_Data/Plugins/x86_64/xlua.dll','assembly':'GameAssembly.dll'}
    for key,path in binaries.items():
        check(sha((folder/'bin'/path).read_bytes())==doc[key],f'{folder} {key} drift')
    check(doc['sources']==sha(scale.fixture(1000,False,False).encode()),'unexpected declarations')
    check(doc['probe']==sha(scale.PROBE.read_bytes()),'unexpected probe')
    return {key:doc[key] for key in ('sources','probe','assembly','plugin','package','content') if key in doc}


def measure(work,folder,profile,log,touch):
    memory_runs.env_for(work,profile)
    get = c.WinDLL('kernel32',use_last_error=True).K32GetProcessMemoryInfo
    get.argtypes = (c.c_void_p,c.POINTER(Counters),c.c_uint32)
    get.restype = c.c_int
    counters = Counters(c.sizeof(Counters))
    working = commit = 0
    start = time.monotonic()
    # Keep the probe unchanged. Read Windows' cumulative peaks through shutdown,
    # rather than taking the maximum of a few instantaneous working sets.
    with subprocess.Popen([folder/'bin/Control.exe',*FLAGS,'-logFile',log],cwd=folder,
                          env=dict(os.environ,XZ_TOUCH=str(touch))) as proc:
        while proc.poll() is None:
            if get(int(proc._handle),c.byref(counters),counters.size):
                working = max(working,counters.peakWorking)
                commit = max(commit,counters.peakCommit)
            if time.monotonic()-start > 180:
                proc.kill()
                raise TimeoutError(log)
            time.sleep(0.005)
        check(proc.returncode==0 and min(working,commit)>0,str(log))
    log.with_suffix('.seconds').write_text(str(time.monotonic()-start),'ascii')
    run = scale.parse(log,'player',touch,can_reopen=profile!='Z')
    scale.verify(run,touch,profile=='D+',profile in ('A','Z'),native_fields=True)
    lines = log.read_text('utf8',errors='replace').splitlines()
    check(any(s.strip().startswith('Version:  Direct3D 11') for s in lines),'expected D3D11')
    device = next(s.strip() for s in lines if s.strip().startswith('Renderer:'))
    return dict(log=sha(log.read_bytes()),device=device,peakWorking=working,peakCommit=commit,
                private={k:v['private'] for k,v in run['stages'].items()})


def sweep(work,folders,touch=1000):
    check(touch in (50,1000),'unsupported reach')
    work = work_directory(work)
    work.mkdir(parents=True,exist_ok=True)
    folders = {key:work_directory(folder) for key,folder in folders.items()}
    builds = {k:player(v) for k,v in folders.items()}
    for key in ('sources','probe'):
        check(len({b[key] for b in builds.values()})==1,'different fixture '+key)
    samples = {k:[] for k in folders}
    labels = list(folders)
    for i in range(len(labels)):
        for key in labels[i:]+labels[:i]:
            row = measure(work,folders[key],'A' if key=='A' else 'D+',work/f'{key}-{i}.log',touch)
            samples[key].append(row)
            print(i,key,row['peakWorking']/2**20,row['peakCommit']/2**20,flush=True)
    check(len({r['device'] for runs in samples.values() for r in runs})==1,'device drift')
    check(builds=={k:player(v) for k,v in folders.items()},'binary drift')
    evidence = dict(flags=FLAGS,touch=touch,builds=builds,samples=samples)
    (work/'peaks.json').write_text(json.dumps(evidence,indent=2)+'\n','utf8')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--touch',type=int,choices=(50,1000),default=1000)
    control = parser.add_mutually_exclusive_group(required=True)
    control.add_argument('--xlua',type=Path,help='Existing control Player directory')
    control.add_argument('--unity',type=Path,help='Unity executable to build a fresh xLua control')
    for key in ('work','previous','candidate'):
        parser.add_argument('--'+key,type=Path,required=True)
    args = parser.parse_args()
    original = args.xlua or build_xlua(args.work,args.unity)
    sweep(args.work,{'A':original,'old':args.previous,'D+':args.candidate},args.touch)

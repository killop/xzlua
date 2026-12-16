"""Reproduce the 0.2.3 D3D11 process measurement with a clean test workspace."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'tools'))
import memory_runs as m
original = m.fixture

def case_files(steps=10000):
    data = original(steps)
    original_probe = data['AllocationProbe.cs']
    anchor = '    static ulong PrivateBytes()'
    assert original_probe.count(anchor)==1
    data['AllocationProbe.cs'] = original_probe.replace(anchor,'''    static ProcessMemory ReadProcess()
    {
        var memory = new ProcessMemory { size = (uint)Marshal.SizeOf<ProcessMemory>() };
        Require(K32GetProcessMemoryInfo(GetCurrentProcess(), ref memory, memory.size), "process counters");
        return memory;
    }

'''+anchor)
    s = data['MemoryProbe.cs']
    for a,b in [
        ('{"plain", "mixed", "rotate", "resident"}','{"mixed", "resident", "large"}'),
        ('memory_resident = memory_mixed','memory_resident = memory_mixed\nmemory_large = memory_mixed'),
        ('internal long Managed, Private;', 'internal long Managed, Private, Working, PeakWorking, PeakCommit;'),
        ('Private = checked((long)PrivateBytes());','''var process = ReadProcess();
            Private = checked((long)process.privateUsage.ToUInt64());
            Working = checked((long)process.workingSet.ToUInt64());
            PeakWorking = checked((long)process.peakWorkingSet.ToUInt64());
            PeakCommit = checked((long)process.peakPagefile.ToUInt64());'''),
        ('Private = Math.Max(Private,p.Private);','''Private = Math.Max(Private,p.Private);
            Working = Math.Max(Working,p.Working);
            PeakWorking = Math.Max(PeakWorking,p.PeakWorking);
            PeakCommit = Math.Max(PeakCommit,p.PeakCommit);'''),
        ('{Lua},{Managed},{Private}', '{Lua},{Managed},{Private},{Working},{PeakWorking},{PeakCommit}'),
        ('int n = name=="mixed" || name=="resident" ? 64 : 256;', '''int n = 64;
        if (name=="large")
            env.DoString("permanent = {}; for i=1,4194304 do permanent[i]=i end");'''),
        ('peak.Lua-start.Lua < 131072, "Lua heap grew by 128 MiB"', 'peak.Lua-start.Lua < 262144, "Lua heap grew by 256 MiB"'),
        ('var retained = new Point(env);','''var retained = new Point(env);
        if (name=="large")
            env.DoString("assert(permanent[4194304]==4194304); permanent=nil");'''),
        ('BenchTarget.EnsureAotInstantiations();','''BenchTarget.EnsureAotInstantiations();
        Debug.Log($"XZDEVICE|{SystemInfo.graphicsDeviceType}|{SystemInfo.graphicsDeviceName}|{Screen.width}|{Screen.height}");''')
    ]:
        assert s.count(a)==1, a
        s=s.replace(a,b)
    data['MemoryProbe.cs']=s
    return data


def sweep(args, groups=('A','D+')):
    import json,subprocess
    from freeze import check,sha
    from pathlib import Path
    import report
    order=('mixed','resident','large')
    builds={g:m.evidence(args,g) for g in groups}
    flags=['-batchmode','-force-d3d11','-screen-width','1280','-screen-height','720','-screen-fullscreen','0']
    doc=dict(builds=builds,flags=flags,samples={g:[]for g in groups},
             fixtures={k:sha(v.encode()) for k,v in case_files().items()})
    for i in range(3):
        for g in groups[::(-1)**i]:
            m.env_for(args.work,g)
            folder=args.work/g
            log=folder/f'full-{i}.log'
            print(i,g,flush=True)
            check(not log.exists(),'use a new work directory')
            result=subprocess.run([folder/'bin/Control.exe',*flags,'-logFile',log],cwd=folder/'bin',timeout=240)
            lines=log.read_text('utf8',errors='replace').splitlines()
            check(not result.returncode and lines.count('XZRESULT|memory-ok')==1 and
                  not any(l.startswith('XZFAIL|')for l in lines),str(log))
            device=next(l for l in lines if l.startswith('XZDEVICE|'))
            print(device,flush=True)
            c=next(l for l in lines if l.startswith('XZCONTROL|')).split('|')
            check(c[1]==report.UNITY and int(c[2])>0 and int(c[3])>=64000,'controls')
            data={}
            for l in lines:
                if not l.startswith('XZLOAD|'): continue
                _,key,steps,width,interval,alloc,collections,*tail=l.split('|')
                check((steps,width,interval)==('10000','64','25'),'loop mismatch')
                points=[list(map(int,p.split(','))) for p in tail[:4]]
                check(all(len(p)==6 and min(p)>0 for p in points),'invalid sample')
                row=dict(zip(('start','peak','end','post'),points))
                row.update(allocated=int(alloc),gc=int(collections))
                check(row['post'][0]>={'mixed':0,'resident':16384,'large':65536}[key],'missing permanent array')
                data[key]=row
                print(key,[round(x/1048576,2)for x in points[1][2:]],flush=True)
            check(tuple(data)==order,'incomplete workloads')
            doc['samples'][g].append(dict(log=sha(log.read_bytes()),device=device,controls=c[1:],loads=data))
            (args.work/'sweep.json').write_text(json.dumps(doc,indent=2)+'\n','utf8')
    check(len({row['device'] for runs in doc['samples'].values()for row in runs})==1,'device drift')
    check(builds=={g:m.evidence(args,g)for g in groups},'binary drift')
    return doc

if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--unity',type=Path,required=True)
    parser.add_argument('--dist',type=Path,default=ROOT/'dist/0.2.3/upm')
    parser.add_argument('--groups',nargs='+',choices=m.GROUPS,default=['A','D+'])
    args=parser.parse_args()
    if len(set(args.groups))!=len(args.groups):
        parser.error('each group must occur once')
    args.work=m.work_directory(args.work)
    args.dist=args.dist.resolve()
    try:
        m.fixture=case_files
        for profile in reversed(args.groups):
            m.build(args,profile)
        sweep(args,args.groups)
    finally:
        m.fixture=original

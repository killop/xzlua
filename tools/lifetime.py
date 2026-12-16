"""Exercise repeated method binding and shutdown in clean Editor/Player processes."""
import argparse
import json
import os
from pathlib import Path
import subprocess as sp

import autobuild
import interop
import p0
import report
from freeze import ROOT, check, sha
from matrix import CANDIDATES, probe_flags
from workdirs import TEST_ROOT, work_directory

SOURCE = ROOT/'tools/LifetimeProbe.cs'
HOSTS = ('editor','player')


def fixture(owners=False):
    overloads = []
    for arity in range(1,13):
        params = ', '.join('int a'+str(i) for i in range(arity))
        overloads.append('public int Many('+params+') => a0+'+str(arity)+';')
    types = ['[XLua.LuaCallCSharp] public sealed class T'+str(i)+' { public int Identify() => '+str(i)+'; }'
             for i in range(128)]
    source = (SOURCE.read_text().replace('// OVERLOADS','\n        '.join(overloads))
            + 'namespace Lifetime {\n'+'\n'.join(types)+'\n}\n')
    if owners:
        marker = '                Debug.Log("XZRESULT|life-ok");'
        check(source.count(marker)==1,'lifetime audit anchor')
        source = source.replace(marker,marker+"""
#if !UNITY_EDITOR
                OwnerAudit.Observe(owners,bindings);
                return;
#endif""")
        source += (SOURCE.parent/'OwnerAudit.cs').read_text('utf8')
    return source


def parse(path, host, growing, native, linear, baseline):
    check(report.marker(path,'XZRESULT')=='life-ok','lifetime')
    version,editor,hz,grow=report.marker(path,'XZLIFE').split('|')
    check(editor==str(host=='editor') and grow==str(growing),'incorrect lifetime configuration')
    lines=path.read_text('utf8',errors='replace').splitlines()
    def rows(key, count, fields, skip=0):
        result=[line.split('|')[1:] for line in lines if line.startswith('XZ'+key+'|')]
        check(len(result)==count and all(len(r)==fields for r in result), key)
        return [r[:skip]+list(map(int,r[skip:])) for r in result]
    aliases=rows('ALIAS',16,8)
    stores=rows('STORE',16,6)
    released=rows('RELEASE',18,2)
    index=rows('INDEX',1,3)[0]
    if baseline:
        check(index==[-1]*3,'unexpected index')
    elif linear:
        check(index==[0]*3,'linear lookup control')
    else:
        check(0<index[0]<=index[2] and 0<index[1]<=64*index[0],'arity index not exercised')
    if native and not baseline and (host=='player' or native=='bridge'):
        check(all(row[:4]==[i,i+3,1,2] and 0<row[4]<=row[5] for i,row in enumerate(stores)),
              'native live or reserved bytes')
        counts=[1]+[0]*17
    elif native and not baseline:
        # This fixture uses no Mono native layouts. An available query
        # reporting zero stores is distinct from the stock DLL (-1).
        check(stores==[[i]+[0]*5 for i in range(16)],'unexpected editor layout allocation')
        counts=[0]*18
    else:
        check(stores==[[i]+[-1]*5 for i in range(16)],'unexpected storage trace')
        counts=[-1]*18
    check(released==[[n,0] for n in counts],'release balance')
    opened=rows('OPEN',16,13)
    closed=rows('CLOSE',17,10)
    cost=rows('COST',20,4,1)
    for first,table in ((0,aliases),(0,opened),(-1,closed)):
        check([r[0] for r in table]==list(range(first,16)),'lifetime order')
    check(all((a[1],a[7])==((9,-1) if baseline else (2,7)) and
              a[2]+max(0,a[3])==a[1] for a in aliases),'analyses')
    check(all(r[6]>0 and r[7]>0 and r[8]>0 and r[9]>0 and r[11]>0 and r[12]>0 for r in opened),'trace')
    check(all(r[3]==(6 if r[0]==-1 else 3) and r[5]>0 for r in closed),'weak probes')
    check([r[0] for r in cost]==sum(([label]*5 for label in ('single','small','large','late')),[]),'cost')
    weak=rows('WEAK',1,4)[0]
    check(weak[0]==54 and weak[2]==sum(r[5] for r in closed),'owner tracking')
    return dict(weak=weak,version=version,hz=int(hz),aliases=aliases,opened=opened,closed=closed,
                cost=cost,index=index,stores=stores,released=released)


def again(out, host, unity, name):
    path=out/(name+'.log')
    exe=[out/'bin/Control.exe'] if host=='player' else [
        unity.resolve(),'-quit','-job-worker-count','3','-projectPath',out/'project','-buildTarget','Win64',
        '-executeMethod','Lifetime.Probe.Run']
    sp.run([*exe,'-batchmode','-nographics','-logFile',path],cwd=out,
           env=dict(os.environ,XZ_CASE='grow',XZ_PROFILE=out.name),check=True,timeout=300)
    return path


def build(args):
    args.work=work_directory(args.work)
    check(args.work.is_relative_to(TEST_ROOT.resolve()),'use test/')
    out=args.work/args.profile
    temp=args.work/('tmp-'+args.profile)
    temp.mkdir(parents=True,exist_ok=True)
    os.environ.update(TEMP=str(temp),TMP=str(temp),TMPDIR=str(temp),XZ_CASE='fixed')
    src=args.work/('fixture-'+args.profile)
    p0.text(src/'LifetimeProbe.cs',fixture(getattr(args,'owners',False)))
    def setup(base,profile,work):
        interop.stage_package(base,profile,work,args.dist)
        flags=work/'project/Assets/csc.rsp'
        extra='-define:XZLUA_LINEAR_BINDING\n' if args.linear else '-define:XZ_LEGACY_PROBE\n' if args.baseline else ''
        p0.text(flags,flags.read_text()+extra+probe_flags(profile))
    args.step='all'
    p0.run(args,setup=setup,fixture=src,engine='xlua',generate=None,editor_probe=True,
           editor_after_build=True,probe_method='Lifetime.Probe.Run')
    collect(args,out,src)


def read_owners(path):
    observations = {}
    for line in path.read_text('utf8',errors='replace').splitlines():
        if not line.startswith('XZOWNERS|'):
            continue
        _,phase,frame,plans,alive = line.split('|')
        check(phase not in observations,'duplicate ownership snapshot')
        observations[phase] = dict(frame=int(frame),plans=int(plans),
                                   owners=alive.split(',') if alive else [])
    check(list(observations)==['inline','post1','post2'],'missing ownership snapshot')
    check(observations['post2']['frame']>observations['inline']['frame'],'frame did not advance')
    return observations


def collect(args,out,src):
    result=interop.capture_player(out,args.profile,args.dist)
    _,result['marker']=autobuild.compiled_bindings(out)
    result['fixture']=sha((src/'LifetimeProbe.cs').read_bytes())
    result['linear']=args.linear
    result['baseline']=args.baseline
    options=(CANDIDATES[args.profile],args.linear,args.baseline)
    for host in HOSTS:
        result[host]={'fixed':parse(out/(host+'.log'),host,False,*options),
                      'grow':parse(again(out,host,args.unity,host+'-grow'),host,True,*options)}
    if getattr(args,'owners',False):
        for mode,log in [('fixed','player.log'),('grow','player-grow.log')]:
            result['player'][mode]['audit'] = read_owners(out/log)
    p0.text(out/'lifetime.json',json.dumps(result,indent=2)+'\n')
    print(args.profile,'lifetime captured')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=CANDIDATES)
    parser.add_argument('--dist',type=Path,required=True)
    parser.add_argument('--unity',type=Path,required=True)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--owners',action='store_true',help='resample after the Player startup stack has returned')
    control=parser.add_mutually_exclusive_group()
    control.add_argument('--linear',action='store_true')
    control.add_argument('--baseline',action='store_true')
    build(parser.parse_args())

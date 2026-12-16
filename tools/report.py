"""Validate the control matrix and export observations, including known divergences."""
import argparse
import json
import re
from pathlib import Path

import upstream
from freeze import ROOT, PIN, EXPECTED, sha, check, verify_snapshot
from p0 import EDITOR_PROFILES, ENGINES, FIXTURE
from workdirs import TEST_ROOT

UNITY = '2022.3.62f2'
PATCH = ROOT/'patches/001-event-caster.patch'
PATCHED = '8ce23d42bf9d044d2067e29cd7897aa956ae44931a700e98ce4a1a7bf3a93837'
CONTROL = {
    'scene.position': dict(population=1000, coldSum=519500, warmSum=519500, written=1000, identity=True),
    'call.ref-out': dict(returnValue=13, refValue=7, outValue=14),
    'call.reentry': dict(recursive=22),
    'call.fault': dict(faults=True, setterError='string', methodError='string', setCalls=1,
                       throwCalls=1, afterError=9),
    'call.callback': dict(typedCall=42, dynamicCall=42),
    'reference.receipt': dict(referenceHeld=1, referenceDelta=0),
    'event.single': dict(events=1),
    'event.pair': dict(habRemaining=1, ahbRemaining=3, habRemoves=1, ahbRemoves=1),
    'environment.close': dict(close='ok'),
}
RESET = dict(resetHabRemoves=1, resetAhbRemoves=3, hostCalls=2, oldInvalid=True)
MEASURES = {'empty':(1000,42000), 'allocation':(1000,42000), 'typed':(1000,42000),
            'dynamic':(1000,42000), 'pure':(32,16048000), 'scalar':(32,16048000),
            'vector':(32,32064)}

def marker(path, name):
    lines = path.read_text('utf-8-sig', errors='replace').splitlines()
    entries = [line for line in lines if line.startswith(name+'|')]
    check(len(entries)==1 and not any(line.startswith('XZFAIL|') for line in lines),
          f'{path}: expected one successful {name}')
    return entries[0].split('|',1)[1]

def observations(profile, host, r, *, numeric=None):
    current = profile.startswith('C')
    editor = host == 'editor'
    check(r['unity']==UNITY and r['lua']=='Lua 5.3', 'wrong runtime')
    check(r['runtime']==('Editor Mono' if editor else 'Win64 IL2CPP'), 'wrong host')
    check(r['frequency']>0 and r['coldTicks']>0, 'missing timing')
    cases = {}
    def record(key, expected, status='matched'):
        values = {name:r[name] for name in expected}
        check(values==expected and all(type(values[k]) is type(v) for k,v in expected.items()),
              f'{profile}/{host} {key}: {values}, expected {expected}')
        cases[key] = dict(status=status, values=values)

    for key, expected in CONTROL.items():
        if key=='event.pair' and profile=='B':
            record(key,dict(expected,habRemaining=3),'known-difference')
        elif key=='environment.close' and editor and profile=='B' and r['close']!='ok':
            record(key,dict(close='InvalidOperationException try to dispose a LuaEnv with C# callback!'),
                   'known-failure')
        else:
            record(key,expected)
    types, selected = ('Int64/Double','12') if current else ('Int64/Int64','11')
    record('call.numeric', numeric or dict(coldTypes=types, warmTypes=types, coldOverloads=selected,
           warmOverloads=selected, warmMatchesCold=True, integerResult=5.0,
           fractionalResult=3.75 if current else 0.0, integerSignature=1 if current else 2,
           fractionalSignature=1 if current else 0), 'matched' if numeric else 'decision-pending')
    if current:
        record('event.reset',RESET)
        record('call.stack',dict(topBefore=-1,topAfter=-1),'unmeasured')
    else:
        record('event.reset',dict(resetHabRemoves=-1,resetAhbRemoves=-1,hostCalls=-1,
                                  oldInvalid=False),'not-applicable')
        record('call.stack',dict(topBefore=0,topAfter=0))

    check([m['name'] for m in r['measures']]==list(MEASURES), 'incomplete probes')
    for m in r['measures']:
        check((m['runs'],m['answer'])==MEASURES[m['name']] and m['ticks']>0, m['name'])
    for field, flag, suffix, minimum in [('gcSamples','allocationEvents','Events',1000),
                                         ('bytes','allocationCounter','Bytes',64000)]:
        empty, positive = r['empty'+suffix], r['positive'+suffix]
        valid = empty==0 and positive>=minimum
        check(r[flag] is valid, f'{field} control failed')
        counts = [m[field] for m in r['measures']]
        check((counts[:2]==[empty,positive] and min(counts)>=0) if valid
              else all(n==-1 for n in counts), f'{field} incorrect sample')
        cases['allocation.'+field] = dict(status='observed' if valid else 'unmeasured',
                                          empty=empty, positive=positive)
    return dict(cases=cases, raw=r)

def files(folder):
    return {p.relative_to(folder).as_posix():sha(p.read_bytes()) for p in sorted(folder.rglob('*'))
            if p.is_file()}

def verify_flags(profile, stamp, conf, vm):
    check(stamp['unityVersion']==UNITY and stamp['luaVersionId']==ENGINES[profile]
          and stamp['defines']=='ZLUA_LUA_5_3' and not stamp['hybridclrMode'], 'ZLua version')
    fast = profile!='C0'
    jit = profile=='C2'
    check(stamp['enableInlineMathStructs'] is fast and stamp['enableNativeJit'] is jit,
          'ZLua settings')
    def define(source, name, value):
        match = re.search(r'^#define\s+'+name+r'\s+(\d+)\b',source,re.M)
        check(match and int(match[1])==int(value), name)
    define(conf,'ZLUA_FAST_METATABLE',fast)
    if fast:
        define(vm,'ZLUA_VM_INLINE_VEC',True)
        define(vm,'ZLUA_VM_NATIVE_JIT',jit)
    return dict(fastMetatable=fast,inlineVectorRequested=fast,jitRequested=jit,
                icHits=None,jitEntries=None)

def current_evidence(profile, out, production):
    production.verify_package(out/'package')
    folder = out/'project/Library/ZLua'
    lib = folder/'LocalIl2CppData-WindowsEditor/il2cpp/libil2cpp'
    lua = lib/'lua'
    stamp = json.loads((folder/'install_fingerprint.json').read_text('utf-8-sig'))
    vm = (lua/'zlua_vm_config.h').read_text('utf8') if profile!='C0' else ''
    options = verify_flags(profile, stamp, (lua/'luaconf.h').read_text('utf8'), vm)
    header = (lua/'lua.h').read_text('utf8')
    for key,value in zip(('MAJOR','MINOR','RELEASE'),'535'):
        check(re.search(r'^#define\s+LUA_VERSION_'+key+r'\s+"'+value+'"',header,re.M), key)
    generated = files(lib/'zlua/generated')
    for name in ('MethodBridgeStub','DelegateBridgeStub','PropertyBridgeStub'):
        check(name+'.cpp' in generated, name)
    headers = ['lua.h','luaconf.h'] + (['zlua_vm_config.h','zlua_ic.h'] if vm else [])
    meta = dict(install=stamp, options=options, generated=generated, luaPlayer='5.3.5',
                headers={k:sha((lua/k).read_bytes()) for k in headers})
    if profile=='C0':
        plugin = (out/'package/Plugins/lua/lua53/lua53.dll').read_bytes()
        check(b'Lua 5.3.6' in plugin, 'unexpected Editor plugin')
        meta.update(luaEditorPlugin='5.3.6', editorPluginHash=sha(plugin))
    return meta

def upstream_evidence(profile, out, pin):
    project = out/'project'
    for key, digest in pin['files'].items():
        if not key.startswith('Assets/'):
            continue
        if profile=='B1' and key=='Assets/XLua/Src/MethodWarpsCache.cs':
            digest = PATCHED
        check(sha((project/key).read_bytes())==digest, key)
    dll = 'Plugins/x86_64/xlua.dll'
    plugin = (out/'bin/Control_Data'/dll).read_bytes()
    check(sha(plugin)==pin['files']['Assets/'+dll] and b'Lua 5.3.5' in plugin,'plugin')
    gen = project/'Assets/XLua/Gen'
    support = {'DelegatesGensBridge.cs','EnumWrap.cs','PackUnpack.cs','WrapPusher.cs','XLuaGenAutoRegister.cs'}
    wraps = ['UnityEngine_Vector3Wrap.cs','XZControl_ActorWrap.cs'] if profile=='A' else []
    cs = {k:v for k,v in files(gen).items() if k.endswith('.cs')}
    check(set(cs)==support|set(wraps),'unexpected xLua output')
    return dict(luaPlayer='5.3.5',luaEditorPlugin='5.3.5', pluginHash=sha(plugin), generated=cs,
                typeWraps=wraps, patches={PATCH.name:sha(PATCH.read_bytes())} if profile=='B1' else {})

def collect(base, profile, pin, production):
    out = base/profile
    assets = out/'project/Assets'
    for key, digest in files(FIXTURE).items():
        check(sha((assets/key).read_bytes())==digest, 'fixture mismatch '+key)
    current = profile.startswith('C')
    flags = (assets/'csc.rsp').read_text('utf8').splitlines()
    expected = ['-define:XZ_CURRENT'] if current else ['-define:XZ_UPSTREAM']
    if profile=='A':
        expected.append('-define:XZ_WRAP')
    check(flags==expected, 'wrong defines')
    check(marker(out/'install.log','XZINSTALL')==UNITY,'install')
    check(marker(out/'generate.log','XZGENERATE')=='done','generate')
    size, *settings = marker(out/'build.log','XZBUILD').split('|')
    check(int(size)>0 and settings==['IL2CPP','Release','Minimal'], 'build')
    hosts = ['editor','player'] if profile in EDITOR_PROFILES else ['player']
    timings = {k:float((out/(k+'.seconds')).read_text('utf8'))
               for k in ['install','generate','build',*hosts]}
    check(min(timings.values())>0, 'incomplete step')
    samples = {h:observations(profile,h,json.loads(marker(out/(h+'.log'),'XZRESULT'))) for h in hosts}
    meta = current_evidence(profile,out,production) if current else upstream_evidence(profile,out,pin)
    binary = out/'bin'
    artifacts = {}
    for name in ('GameAssembly.dll','Control.exe','UnityPlayer.dll','Control_Data/il2cpp_data/Metadata/global-metadata.dat'):
        path = binary/name
        artifacts[name] = dict(bytes=path.stat().st_size,sha256=sha(path.read_bytes()))
    payload = sum(p.stat().st_size for p in binary.rglob('*') if p.is_file()
                  and 'BackUpThisFolder' not in str(p) and p.suffix.lower()!='.pdb')
    return dict(backend=ENGINES[profile], defines=flags, settings=settings, stepSeconds=timings,
                buildReportBytes=int(size), payloadBytes=payload, artifacts=artifacts,
                evidence=meta, runs=samples)

def report(base):
    upstream.verify()
    pin = json.loads(upstream.LOCK.read_text('utf8'))
    production = verify_snapshot(base/'baseline/restored')
    rows = {p:collect(base,p,pin,production) for p in ENGINES}
    check(len({rows[p]['evidence']['install']['packageContentStamp'] for p in ('C0','C1','C2')})==1,
          'different reference installs')
    return dict(schema=1, upstream=pin['commit'], reference=EXPECTED, inputs=files(FIXTURE),
                locks={p.name:sha(p.read_bytes()) for p in (PIN, upstream.LOCK)},
                profiles=rows)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work',type=Path,default=TEST_ROOT/'p0')
    parser.add_argument('--out',required=True,type=Path)
    args = parser.parse_args()
    output = report(args.work.resolve())
    args.out.parent.mkdir(exist_ok=True,parents=True)
    args.out.write_text(json.dumps(output,indent=2)+'\n',encoding='utf8',newline='\n')
    for p,row in output['profiles'].items():
        for host,sample in row['runs'].items():
            print(p,host,', '.join(k+' '+v['status'] for k,v in sample['cases'].items()
                                  if v['status'] not in ('matched','observed')))

"""Measure actual on-disk bytes for the benchmark builds. No Unity launch."""
import argparse
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0,str(ROOT/'tools'))
from freeze import check, sha
from workdirs import work_directory
import interop
import upm


def load(path):
    return json.loads(path.read_text('utf8'))


def text_bytes(image):
    pe, = struct.unpack_from('<I',image,0x3c)
    check(image[pe:pe+4]==b'PE\x00\x00','invalid PE image')
    count, = struct.unpack_from('<H',image,pe+6)
    header, = struct.unpack_from('<H',image,pe+20)
    for i in range(count):
        pos = pe+24+header+i*40
        if image[pos:pos+8].rstrip(b'\0')==b'.text':
            return struct.unpack_from('<I',image,pos+16)[0]
    raise ValueError('no .text section')


def measure(path, profile, evidence):
    path = work_directory(path)
    binary = path/'bin'
    image = (binary/'GameAssembly.dll').read_bytes()
    check(sha(image)==evidence['assembly'],'assembly drift: '+str(path))
    metadata = binary/'Control_Data/il2cpp_data/Metadata/global-metadata.dat'
    shipped = [p for p in binary.rglob('*') if p.is_file() and
               not any('DontShipItWithYourGame' in part for part in p.relative_to(binary).parts)]
    size = dict(assembly=evidence['assembly'],gameAssembly=len(image),gameText=text_bytes(image),
                metadata=metadata.stat().st_size,player=sum(p.stat().st_size for p in shipped))
    if profile=='Z':
        return size
    native = (binary/'Control_Data/Plugins/x86_64/xlua.dll').read_bytes()
    check(sha(native)==evidence['plugin'],'plugin drift: '+str(path))
    gen = path/'project/Assets'/('XLua/Gen' if profile=='A' else 'XZLuaGenerated')
    files = sorted(gen.rglob('*.cs'))
    check(files and (gen/'link.xml').exists(), 'no generator output: '+str(gen))
    size.update(plugin=evidence['plugin'],pluginBytes=len(native),pluginText=text_bytes(native),
                csFiles=len(files),csBytes=sum(p.stat().st_size for p in files),
                linkXml=(gen/'link.xml').stat().st_size,
                genHash=sha('\n'.join(f.name+' '+sha(f.read_bytes()) for f in files).encode()))
    return size


def collect(args):
    builds = load(HERE.parent/'scale60.json')['builds']
    suite = {g:measure(args.bench/g,g,row) for g,row in builds.items()}
    refs = load(HERE/'comparison.json')['builds']
    large = {g:measure(path,g,refs[g]) for g,path in
             [('A',args.xlua),('Z',args.zlua),('D+',args.dplus)]}
    old = load(HERE.parent.parent/'compact/scale.json')
    large['D+ 0.2.5'] = measure(args.previous,'D+',old)
    check(large['D+']['csBytes']+large['D+']['linkXml']==load(HERE/'scale.json')['generatedBytes'],
          'scale generator size drift')
    for g in ('D','D+','E1','E2'):
        info = interop.distribution(args.dist,g)
        upm.verify(args.dist,info)
        archive = (args.dist/info['archive']).read_bytes()
        check(sha(archive)==builds[g]['package']==info['sha256'],'UPM drift')
        suite[g]['tgzBytes'] = len(archive)
    return dict(suite60=suite,types1000=large)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('bench','xlua','zlua','dplus','previous','dist'):
        parser.add_argument('--'+name,type=Path,required=True)
    print(json.dumps(collect(parser.parse_args()),indent=2))

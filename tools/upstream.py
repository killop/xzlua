"""Materialize the exact subset used by the two upstream controls."""
import argparse, hashlib, json
from gitinputs import blobs, git
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://github.com/Tencent/xLua.git'
SHA = 'e961a93675468fb402acbe34e42d4f559c89fc46'
VENDOR = ROOT/'vendor/Tencent-xLua'
LOCK = ROOT/'baselines/xlua.json'
PATHS = ['LICENSE.TXT', 'Assets/XLua.meta', 'Assets/XLua/Src', 'Assets/XLua/Src.meta',
         'Assets/XLua/Resources.meta', 'Assets/XLua/Resources/xlua', 'Assets/XLua/Resources/xlua.meta',
         'Assets/Plugins.meta','Assets/Plugins/x86_64.meta','Assets/Plugins/x86_64/xlua.dll',
         'Assets/Plugins/x86_64/xlua.dll.meta']

def manifest():
    return {p.relative_to(VENDOR).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(VENDOR.rglob('*')) if p.is_file()}

def verify():
    pin = json.loads(LOCK.read_text('utf8'))
    if pin['commit'] != SHA or pin['files'] != manifest():
        raise ValueError('xLua sources or Win64 plugin differ from lock')

def export(checkout):
    if git(checkout,'rev-parse','v2.1.16^{commit}').strip().decode() != SHA:
        raise ValueError('unexpected upstream tag')
    if VENDOR.exists():
        raise FileExistsError(VENDOR)
    entries = [v.decode().split('\t',1) for v in git(checkout,'ls-tree','-rz',SHA,'--',*PATHS).split(b'\0') if v]
    for path,b in blobs(checkout, SHA, (path for meta,path in entries)):
        target = VENDOR/path
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(b)
    files = manifest()
    LOCK.parent.mkdir(exist_ok=True)
    pin = dict(url=URL, tag='v2.1.16', commit=SHA, paths=PATHS, files=files)
    LOCK.write_text(json.dumps(pin, indent=2)+'\n',encoding='utf8',newline='\n')
    verify()
    print('pinned',len(files),SHA)

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--from-checkout', type=Path)
    args = parser.parse_args()
    if args.from_checkout:
        export(args.from_checkout)
    else:
        verify()

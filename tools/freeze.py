"""Freeze the reviewed source, never the reference repo's build folders or Git index."""
from pathlib import Path
import argparse, hashlib, importlib.util, json, zipfile
from gitinputs import blobs, git as read_git
import sys
sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / 'baselines' / 'zxlua.json'
HEAD = '36385f975020b0196109441da81f17b7ab2ac6e4'
EXPECTED = 'c809ff8b3db7ba43aa42b673bff6089874e2c2581078c37892432f96719ae7cb'

def sha(b):
    return hashlib.sha256(b).hexdigest()

def check(condition, message):
    if not condition:
        raise ValueError(message)

def freeze(src, dest):
    check(not dest.is_relative_to(src) and not dest.is_relative_to(ROOT), 'use a separate output folder')
    def git(*args):
        return read_git(src,*args)
    check(git('rev-parse','HEAD').decode().strip() == HEAD, 'unexpected reference HEAD')
    dest.mkdir(parents=True, exist_ok=False)
    archive = dest / 'reference.zip'
    test = src / 'ZLua~/tests'
    spec = importlib.util.spec_from_file_location('production', test/'production.py')
    prod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prod)
    patch = git('diff','--no-ext-diff','--no-textconv','--binary','--full-index','HEAD','--')
    (dest/'changes.patch').write_bytes(patch)
    changed = git('diff','--name-only','-z','HEAD','--').decode().rstrip('\0').split('\0')
    extra = git('ls-files','-o','--exclude-standard','-z','--','ZLua~/tests','ZLua~/review/36385f9').decode().strip('\0').split('\0')
    files = {}
    with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=3) as store:
        def save(name, data):
            key = Path(name).as_posix()
            if key in files:
                return
            files[key] = sha(data)
            store.writestr(key, data)
        for name, data in prod.package_inputs(src):
            save(name, data)
        inputs = len(files)
        for path in [*prod.FIXTURE.glob('*.cs'), test/'production.py']:
            save(path.relative_to(src), prod.source_bytes(path))
        for name in sorted(set(changed + extra)):
            if name and (src/name).is_file():
                save(name, (src/name).read_bytes())
    restored = dest/'restored'
    with zipfile.ZipFile(archive) as store:
        store.extractall(restored)
    for name, digest in files.items():
        check(sha((restored/name).read_bytes()) == digest, name)
    actual = prod.fingerprint(restored)
    check(actual == EXPECTED == prod.fingerprint(src), 'source fingerprint mismatch')
    evidence = restored/'ZLua~/review/36385f9'
    check(actual in (evidence/'verification.md').read_text('utf8'), 'acceptance mismatch')
    check(patch == git('diff','--no-ext-diff','--no-textconv','--binary','--full-index','HEAD','--'), 'workspace changed during capture')
    doc = dict(head=HEAD, fingerprint=actual, package_inputs=inputs, patch_sha256=sha(patch),
               changed=changed, untracked=extra, files=dict(sorted(files.items())))
    if PIN.exists():
        check(doc == json.loads(PIN.read_text('utf8')), 'capture differs from pin')
    else:
        PIN.parent.mkdir(exist_ok=True)
        PIN.write_text(json.dumps(doc, indent=2)+'\n',encoding='utf8',newline='\n')
    if not OVERLAY.exists():
        overlay(dest,doc)
    print('verified',actual,inputs,len(changed),len(extra), flush=True)


OVERLAY = PIN.with_name('zxlua-overlay.zip')

def overlay(dest, doc):
    # Keep both the binary diff for review and the exact bytes that went into
    # the build. This avoids relying on the checkout's line-ending filters.
    with zipfile.ZipFile(OVERLAY, 'x') as archive:
        def save(name, data):
            info = zipfile.ZipInfo(name)
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        save('changes.patch', (dest/'changes.patch').read_bytes())
        for name in sorted(doc['changed']+doc['untracked']):
            save(name, (dest/'restored'/name).read_bytes())

def verify_snapshot(snapshot):
    doc = json.loads(PIN.read_text('utf8'))
    check(doc['head'] == HEAD and doc['fingerprint'] == EXPECTED, 'wrong reference')
    names = {p.relative_to(snapshot).as_posix() for p in snapshot.rglob('*') if p.is_file()}
    check(names == set(doc['files']), 'unexpected or missing snapshot files')
    for name, digest in doc['files'].items():
        check(sha((snapshot/name).read_bytes()) == digest, name)
    spec = importlib.util.spec_from_file_location('production', snapshot/'ZLua~/tests/production.py')
    prod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prod)
    check(prod.fingerprint(snapshot) == EXPECTED, 'restored input mismatch')
    return prod

def restore(src, dest):
    doc = json.loads(PIN.read_text('utf8'))
    check(not dest.is_relative_to(src) and not dest.is_relative_to(ROOT), 'use a separate output folder')
    snapshot = dest/'restored'
    snapshot.mkdir(parents=True,exist_ok=False)
    delta = set(doc['changed']+doc['untracked'])
    def put(name, data):
        path = snapshot/name
        check(path.resolve().is_relative_to(snapshot) and sha(data)==doc['files'][name], name)
        path.parent.mkdir(exist_ok=True,parents=True)
        path.write_bytes(data)
    with zipfile.ZipFile(OVERLAY) as archive:
        check(set(archive.namelist()) == delta | {'changes.patch'}, 'overlay mismatch')
        patch = archive.read('changes.patch')
        check(sha(patch)==doc['patch_sha256'], 'patch differs from lock')
        (dest/'changes.patch').write_bytes(patch)
        for name in delta:
            put(name,archive.read(name))
    for name, data in blobs(src, HEAD, sorted(set(doc['files'])-delta)):
        put(name,data)
    verify_snapshot(snapshot)
    print('restored',EXPECTED,len(doc['files']))

if __name__ == '__main__':
    args=argparse.ArgumentParser()
    args.add_argument('source',type=Path)
    args.add_argument('out',type=Path)
    args.add_argument("--restore",action="store_true",help="use only the pinned Git commit and overlay")
    a=args.parse_args()
    (restore if a.restore else freeze)(a.source.resolve(), a.out.resolve())

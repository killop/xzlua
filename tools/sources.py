"""Prove which native files are stock, which are adapted, and what went into a DLL."""
import argparse
import json
from pathlib import Path

from freeze import ROOT, check, sha
from gitinputs import blobs
import native
import patchset
import upstream
from workdirs import TEST_ROOT, work_directory

LOCK = ROOT/'baselines/native.json'
OVERLAY = ROOT/'baselines/zxlua-overlay.zip'
ZXLUA = ROOT/'baselines/zxlua.json'


def save(path, doc):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(doc,indent=2,ensure_ascii=False)+'\n',encoding='utf8',newline='\n')


def collect(xlua,zxlua):
    """Read immutable Git objects, even in a checkout with local changes."""
    upstream.verify()
    upstream.verify_zlua()
    ref=json.loads(ZXLUA.read_text('utf8'))
    inputs={}
    for name,checkout,url,commit,base in (
            ('xlua',xlua,upstream.URL,upstream.SHA,'build/'),
            ('zluavm',zxlua,'https://github.com/killop/zxlua.git',ref['head'],'ZLua~/zlua-vm/')):
        folder=ROOT/'native'/name
        paths={p.name if p.name.startswith('LICENSE') else base+p.relative_to(folder).as_posix():p
               for p in sorted(folder.rglob('*')) if p.is_file()}
        source=dict(url=url,commit=commit,files={})
        for key,original in blobs(checkout,commit,paths):
            path=paths[key]
            # A separate ZXLua dirty snapshot exists. No VM source may silently
            # use an overlay or a file from the live reference checkout.
            if name=='zluavm' and key.startswith(base):
                check(sha(original)==ref['files'][key], 'ZXLua overlay affects '+key)
            data=path.read_bytes()
            role='verbatim' if original==data else (
                'line-endings' if original.replace(b'\r\n',b'\n')==data.replace(b'\r\n',b'\n') else 'adapted')
            source['files'][path.relative_to(folder).as_posix()]=dict(
                origin=key,original=sha(original),local=sha(data),role=role)
        source['license']=next(k for k in source['files'] if k.startswith('LICENSE'))
        inputs[name]=source
    return dict(inputs=inputs,zxlua=dict(fingerprint=ref['fingerprint'],overlay=sha(OVERLAY.read_bytes())),
                lua=json.loads((ROOT/'baselines/lua53.json').read_text('utf8')))


def verify():
    upstream.verify()
    upstream.verify_zlua()
    patchset.validate()
    native.standard_lua()
    doc=json.loads(LOCK.read_text('utf8'))
    pin=json.loads(ZXLUA.read_text('utf8'))
    check(doc['inputs']['xlua']['commit']==upstream.SHA and
          doc['inputs']['zluavm']['commit']==pin['head'] and doc['zxlua']['overlay']==sha(OVERLAY.read_bytes()) and
          doc['zxlua']['fingerprint']==pin['fingerprint'] and
          doc['lua']==json.loads((ROOT/'baselines/lua53.json').read_text('utf8')), 'changed dependency')
    for name,source in doc['inputs'].items():
        check({k:v['local'] for k,v in source['files'].items()}==upstream.manifest(ROOT/'native'/name),
              'unreviewed native input '+name)


def build_inputs():
    verify()
    # The native commands, standard Lua adapter and VM implementations are
    # versioned together. C# files have their own assembled-source manifest.
    files=[p for p in sorted((ROOT/'native').rglob('*')) if p.is_file() and p.suffix!='.cs']
    files.extend([LOCK, ROOT/'tools/native.py', ROOT/'tools/build_linux.py'])
    return {p.relative_to(ROOT).as_posix():sha(p.read_bytes()) for p in files}


def fingerprint():
    return sha(json.dumps(build_inputs(),sort_keys=True,separators=(',',':')).encode())


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--xlua',type=Path)
    parser.add_argument('--zxlua',type=Path)
    parser.add_argument('--work',type=Path)
    args=parser.parse_args()
    if args.xlua or args.zxlua or args.work:
        check(args.xlua and args.zxlua and args.work,'supply both checkouts and a new test directory')
        out=work_directory(args.work)
        check(out.is_relative_to(TEST_ROOT.resolve()),'use test/')
        out.mkdir(parents=True,exist_ok=False)
        generated=collect(args.xlua,args.zxlua)
        save(out/'native.json',generated)
        check(generated==json.loads(LOCK.read_text('utf8')),'native input change requires review')
    print(fingerprint())

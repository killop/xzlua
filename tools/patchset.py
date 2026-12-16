"""The locked source-to-assembly adaptation boundary. No editor or VM forks."""
import difflib
import json
import os
from pathlib import Path
import subprocess

import upstream

DIR = upstream.ROOT/'patches'
REGISTRY = DIR/'rules.json'
PREFIX = 'Assets/XLua/Src/'
NATIVE = ('D+','E1','E2')
ALL = ('D',*NATIVE)


def rules():
    entries = json.loads(REGISTRY.read_text('utf8'))
    if entries['upstream'] != upstream.SHA:
        raise ValueError('patches target a different upstream revision')
    return entries['rules']


def select(native, entries=None):
    return [item for item in entries or rules()
            if item['profiles']==list(ALL) or native and item['profiles']==list(NATIVE)]


def affected(path):
    keys = [line.split(b'/',1)[1].decode('utf8') for line in path.read_bytes().splitlines()
            if line.startswith(b'+++ b/')]
    if not keys or len(set(keys)) != len(keys) or not all(k.startswith(PREFIX) for k in keys):
        raise ValueError('empty, invalid or duplicate patch target in '+path.name)
    return [k[len(PREFIX):] for k in keys]


def validate():
    entries = rules()
    if sorted(r['patch'] for r in entries)!=sorted(p.name for p in DIR.glob('*.patch')):
        raise ValueError('unregistered or missing patch')
    for item in entries:
        if (item['profiles'] not in [list(ALL), list(NATIVE), ['B1']] or
            not all(item.get(k) for k in ('purpose','tests','retire','files')) or
            sorted(affected(DIR/item['patch'])) != sorted(item['files'])):
            raise ValueError('invalid patch contract '+item['patch'])
    for native in (False,True):
        files = [f for i in entries if i['profiles']==list(NATIVE if native else ALL)
                 for f in i['files']]
        if len(files)!=len(set(files)):
            raise ValueError('multiple owners in a patch layer')
    return entries


def replay(tree, native, *, patches=DIR):
    # tree is a disposable directory. Never rely on an outer Git index.
    for item in select(native,validate()):
        name = item['patch']
        proc = subprocess.run(['git','apply','--whitespace=nowarn',(patches/name).resolve()],
                              cwd=tree, stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                              env=dict(os.environ,GIT_CEILING_DIRECTORIES=str(tree.resolve().parent)))
        if proc.returncode:
            raise ValueError(name+' failed\n'+proc.stdout.decode('utf8',errors='replace'))


def diff(key, before, after):
    """Keep xLua's original encodings, BOMs, CRLF and final-newline policy."""
    pieces=[]
    for line in difflib.diff_bytes(difflib.unified_diff,before.splitlines(True),after.splitlines(True),
                                   ('a/'+key).encode(),('b/'+key).encode(),n=3):
        pieces.append(line if line.endswith(b'\n') else line+b'\n\\ No newline at end of file\n')
    return b''.join(pieces)


def render(dst, base, common, native, entries=None):
    """Produce reviewable patches in a fresh candidate directory only."""
    dst.mkdir(parents=True,exist_ok=False)
    for rule in select(True,entries):
        old,new=(common,native) if rule['profiles']==list(NATIVE) else (base,common)
        result=b''
        for name in sorted(rule['files']):
            key=PREFIX+name
            result+=diff(key,(old/key).read_bytes(),(new/key).read_bytes())
        (dst/rule['patch']).write_bytes(result)

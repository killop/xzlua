"""Reconstruct or trial an upstream update in a new test directory, never in place."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import patchset
import sources
import upstream
import upm
from freeze import ROOT,check,sha
from gitinputs import blobs,git
from workdirs import TEST_ROOT,work_directory


def revision(repo,ref):
    result=git(repo,'rev-parse','--verify','--end-of-options',ref+'^{commit}').strip().decode()
    check(len(result)==40 and all(c in '0123456789abcdef' for c in result),'invalid candidate')
    return result


def export(repo,commit,paths,folder):
    names=git(repo,'ls-tree','-rz','--name-only',commit,'--',*paths).decode('utf8').split('\0')
    folder.mkdir(parents=True,exist_ok=False)
    seen=set()
    for name,content in blobs(repo,commit,filter(None,names)):
        target=folder/name
        check(target.resolve().is_relative_to(folder.resolve()) and name.casefold() not in seen,
              'invalid or ambiguous input path '+name)
        seen.add(name.casefold())
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(content)
    return upstream.manifest(folder)


def changes(a,b):
    return {k:dict(old=a.get(k),candidate=b.get(k)) for k in sorted(a.keys()|b.keys()) if a.get(k)!=b.get(k)}


def three_way(old,local,incoming,target,key):
    """Retain both edits and make every conflict visible, including the merge base."""
    files=[root/key for root in (old,local,incoming)]
    target=target/key
    if not files[2].is_file():
        return 'deleted'
    if files[0].read_bytes()==files[2].read_bytes():
        target.write_bytes(files[1].read_bytes())
        return 'local'
    if files[1].read_bytes()==files[2].read_bytes():
        return 'absorbed'
    proc=subprocess.run(['git','merge-file','--diff3','-p','-L','XZLua','-L','locked','-L','candidate',
                         files[1],files[0],files[2]],capture_output=True)
    check(0<=proc.returncode<=127,'cannot merge '+key+': '+proc.stderr.decode('utf8','replace'))
    target.write_bytes(proc.stdout)
    return 'conflict' if proc.returncode else 'merged'


def reconcile(stage,base,incoming,info,resolution=None):
    local=stage/'installed'
    common=local/'common'
    native=local/'native'
    for dst,is_native in ((common,False),(native,True)):
        shutil.copytree(base,dst)
        patchset.replay(dst,is_native)
    direct=stage/'replay'
    shutil.copytree(incoming,direct)
    try:
        patchset.replay(direct,True)
        info['directReplay']=True
    except ValueError as error:
        info.update(directReplay=False,firstError=str(error))
    layers=info['layers']={}
    info['conflicts']=[]
    info['resolutions']=[]
    info['removable']=[]
    resolved=json.loads(resolution.read_text('utf8')) if resolution else {}
    merged=stage/'candidate'
    for mode,original,patched,updated,native_only in (
        ('common',base,common,incoming,False),('native',common,native,merged/'common',True)):
        result=merged/mode
        shutil.copytree(updated,result)
        files=layers[mode]={}
        for item in patchset.rules():
            if item['profiles']!=list(patchset.NATIVE if native_only else patchset.ALL):
                continue
            for name in item['files']:
                key=patchset.PREFIX+name
                status=three_way(original,patched,updated,result,key)
                files[name]=status
                label=mode+'/'+name
                if status=='absorbed':
                    info['removable'].append(label)
                if status in ('conflict','deleted'):
                    if status=='conflict' and label in resolved:
                        spec=resolved[label]
                        path=result/key
                        check(spec['conflict']==sha(path.read_bytes()),'resolution input changed '+label)
                        patch=resolution.parent/spec['diff']
                        check(patch.resolve().is_relative_to(resolution.parent.resolve()) and
                              sha(patch.read_bytes())==spec['sha256'],'resolution file changed')
                        # Apply only the reviewed single-file edit, never arbitrary checkout changes.
                        check(patchset.affected(patch)==[name],'unrelated resolution')
                        subprocess.run(['git','apply','--whitespace=nowarn',patch.resolve()],cwd=result,
                                       env=dict(os.environ,GIT_CEILING_DIRECTORIES=str(result.parent)),check=True)
                        check(sha(path.read_bytes())==spec['result'],'unexpected resolution result')
                        info['resolutions'].append(dict(file=label,reason=spec['reason'],result=spec['result']))
                        files[name]='resolved'
                    else:
                        info['conflicts'].append(label)
        if info['conflicts']:
            return
    check(sorted(resolved)==sorted(x['file'] for x in info['resolutions']),'unused resolution')
    patches=stage/'patches'
    patchset.render(patches,incoming,merged/'common',merged/'native')
    for mode in ('common','native'):
        check_dir=stage/'reconstructed'/mode
        shutil.copytree(incoming,check_dir)
        patchset.replay(check_dir,mode=='native',patches=patches)
        target=upstream.manifest(merged/mode)
        check(target==upstream.manifest(check_dir),'candidate replay drift '+mode)
        info[mode]=upm.digest(target)
    info['patches']=upstream.manifest(patches)


def run(stage,repo,ref,*,kind='xlua',resolution=None,build=False,plugins=None):
    stage=work_directory(stage)
    check(stage.is_relative_to(TEST_ROOT.resolve()),'use test/')
    stage.mkdir(parents=True,exist_ok=False)
    started=time.monotonic()
    sources.verify()
    stamp=sources.fingerprint()
    lock=upstream.LOCK if kind=='xlua' else upstream.ZLOCK
    pin=json.loads(lock.read_text('utf8'))
    commit=revision(repo,ref)
    paths=pin['paths'] if kind=='xlua' else list(pin['files'])
    old=upstream.VENDOR if kind=='xlua' else upstream.UPSTREAM_ZLUA
    incoming=stage/'upstream'
    info=dict(source=kind,url=pin['url'],locked=pin['commit'],candidate=commit,
              nativeInputs=stamp,status='review')
    try:
        files=export(repo,commit,paths,incoming)
        sources.save(stage/'files.json',files)
        delta=changes(pin['files'],files)
        info['upstreamChanges']=delta
        for name,item in delta.items():
            if name.endswith(('.cs','.txt','.meta')):
                a=(old/name).read_bytes() if item['old'] else b''
                b=(incoming/name).read_bytes() if item['candidate'] else b''
                dest=stage/'diff'/(name+'.diff')
                dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_bytes(patchset.diff(name,a,b))
        info['missing']=sorted(pin['files'].keys()-files.keys())
        check(not info['missing'],'missing upstream files')
        if kind=='zlua':
            check(not build,'review and lock changed generator inputs before building')
            # Compare actual compiled subsets as well as the untouched files.
            # An upstream refactor that moves a projection boundary must block.
            projected = info['bindingInputs'] = {}
            for path in upstream.ZBINDINGS:
                before = upstream.binding_bytes(old,path)
                after = upstream.binding_bytes(incoming,path)
                projected[path] = dict(old=sha(before),candidate=sha(after))
                if before != after:
                    dest=stage/'binding-diff'/(path+'.diff')
                    dest.parent.mkdir(parents=True,exist_ok=True)
                    dest.write_bytes(patchset.diff(path,before,after))
            info['status']='reconstructed' if not delta else 'review'
            return info
        reconcile(stage,old,incoming,info,resolution)
        if info['conflicts'] or info['removable']:
            info['status']='conflict'
            return info
        info['status']='reconstructed' if not delta else 'merged'
        # A changed binary, license or new editor initializer requires separate review.
        if build:
            check(not [k for k in delta if not delta[k]['old'] or k.endswith(('.dll','LICENSE.TXT'))],
                  'review new files, license and native binaries before running this candidate')
            upm.bundle(stage,plugins=plugins,vendor=incoming,patches=stage/'patches')
            info['distribution']=sha((stage/'dist/validation.json').read_bytes())
            info['status']='packaged'
        return info
    except Exception as error:
        info.update(status='blocked',error=str(error))
        raise
    finally:
        info['seconds']=round(time.monotonic()-started,3)
        sources.save(stage/'review.json',info)
        check(stamp==sources.fingerprint() and pin==json.loads(lock.read_text('utf8')),
              'locked inputs changed during review')


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source',choices=['xlua','zlua'])
    cli.add_argument('--checkout',type=Path,required=True)
    cli.add_argument('--ref',required=True)
    cli.add_argument('--work',type=Path,required=True)
    cli.add_argument('--resolution',type=Path)
    cli.add_argument('--build',action='store_true')
    cli.add_argument('--plugins',type=Path)
    args=cli.parse_args()
    result=run(args.work,args.checkout,args.ref,kind=args.source,resolution=args.resolution,
               build=args.build,plugins=args.plugins)
    print(result['status'],result['candidate'],args.work/'review.json')
    if result['status'] in ('conflict','blocked','review'):
        raise SystemExit(1)

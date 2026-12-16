"""Migrate a copy of a closed Unity project. Keep the original as the rollback point."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import zipfile

import interop
import upm
import upstream
from freeze import check, sha
from matrix import CANDIDATES

CACHES = {'.git','.vs','Library','Logs','obj','Temp'}
HEADER = re.compile(rb'(?:// XZLua (?:Player )?bindings ([0-9A-F]{64})|<!-- XZLua Player bindings ([0-9A-F]{64}) -->)')


def generated(path):
    if path.suffix!='.cs' and path.name!='link.xml':
        return False
    with path.open('rb') as stream:
        first=stream.readline(160).rstrip(b'\n')
        match=HEADER.fullmatch(first)
        if not match:
            check(not first.startswith((b'// XZLua bindings ',b'// XZLua Player bindings ',
                                        b'<!-- XZLua Player bindings ')), 'invalid binding header '+str(path))
            return False
        digest=match[1] or match[2]
        check(digest.decode()==sha(stream.read()).upper(),'edited binding '+str(path))
        return True


def files(root):
    for base,dirs,names in os.walk(root):
        folder=Path(base)
        if folder==root:
            dirs[:]=[d for d in dirs if d not in CACHES]
        for name in dirs+names:
            p=folder/name
            check(not p.is_symlink() and
                  not getattr(p.lstat(),'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT,
                  'linked project path requires review '+str(p))
        for name in names:
            yield (folder/name).relative_to(root).as_posix()


def previous(project, dist, profile, stock, regenerated):
    dep=upm.dependency(project)
    if stock:
        check(not dep and dist is None,'expected an unmodified xLua Assets installation')
        upstream.verify()
        old={'Assets/'+k:v for k,v in upstream.manifest(upstream.VENDOR/'Assets').items()}
        if regenerated:
            regenerated=regenerated.resolve()
            check(regenerated.is_dir() and not regenerated.is_relative_to(project),
                  'regenerate stock bindings independently')
            for path in regenerated.iterdir():
                if path.suffix=='.cs' or path.name=='link.xml':
                    old['Assets/XLua/Gen/'+path.name]=sha(path.read_bytes())
        return old
    if not dist:
        check(not dep,'specify the previous distribution for an upgrade')
        return {}
    info=interop.distribution(dist,profile)
    if info.get('format')!='upm':
        check(not dep,'both Assets and UPM installations')
        with zipfile.ZipFile(interop.package(dist,profile)[0]) as archive:
            return {k:sha(archive.read(k)) for k in archive.namelist() if not k.endswith('/')}
    folder=upm.verify(dist,info,retiring=True)
    if dep=='file:../XZLua':
        check(upm.manifest(project/'XZLua')==upm.manifest(folder),'modified XZLua directory')
        return {'XZLua/'+k:v for k,v in upm.manifest(folder).items()}
    check(dep=='file:../'+info['archive'],'unexpected existing XZLua dependency')
    return {info['archive']:info['sha256']}


def stage(project, output, dist, profile, *, old_dist=None, old_profile=None, stock=False, regenerated=None, packed=False):
    project,output=project.resolve(),output.resolve()
    check(not output.exists() and not output.is_relative_to(project),'choose a fresh sibling destination')
    check((project/'Assets').is_dir() and (project/'ProjectSettings').is_dir() and
          not (project/'Temp/UnityLockfile').exists(),'expected a closed Unity project')
    info=interop.distribution(dist,profile)
    upm.verify(dist,info)
    inventory=set(files(project))
    check(stock or not regenerated,'--regenerated requires --stock')
    known=previous(project,old_dist,old_profile or profile,stock,regenerated)
    if stock:
        unknown=[k for k in sorted(inventory) if k.startswith('Assets/XLua/Gen/')
                 and not k.endswith('.meta') and k not in known]
        check(not unknown,'unverified stock generated files: '+', '.join(unknown))
    for name,digest in known.items():
        check(name in inventory and sha((project/name).read_bytes())==digest,
              'missing or modified framework file '+name)
    skip=set(known)
    for key in inventory:
        if key.startswith('Assets/') and key not in known and generated(project/key):
            skip.add(key)
    # Unity creates .meta for imported files missing them. Transfer no orphaned
    # sidecars. Manual scripts, asmdefs and configuration remain in the copy.
    skip.update(k+'.meta' for k in tuple(skip) if k+'.meta' in inventory)
    parents={p.as_posix() for k in skip for p in Path(k).parents}
    keep={p.as_posix() for k in inventory-skip if not k.endswith('.meta') for p in Path(k).parents}
    skip.update(k+'.meta' for k in parents-keep if k+'.meta' in inventory)
    manifest=Path('Packages/manifest.json')
    doc=json.loads((project/manifest).read_text('utf-8-sig'))
    old=doc['dependencies'].pop(upm.NAME,None)
    for name,dep in doc['dependencies'].items():
        if dep.startswith('file:') and not Path(dep[5:]).is_absolute():
            path=(project/'Packages'/dep[5:]).resolve()
            check(path.is_relative_to(project) and path.exists(),
                  'external relative package requires review '+name)
    output.mkdir(parents=True)
    (output/'Assets').mkdir()
    for key in sorted(inventory-skip):
        path=output/key
        path.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(project/key,path)
    upm.put(output/manifest,doc)
    lock=output/'Packages/packages-lock.json'
    if old and lock.exists():
        state=json.loads(lock.read_text('utf-8-sig'))
        state['dependencies'].pop(upm.NAME,None)
        upm.put(lock,state)
    upm.install(output,dist,info,packed=packed)
    return dict(previous=old,dependency=upm.dependency(output),package=info['sha256'],
                protocol=upm.PROTOCOL,retired=sorted(skip))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',choices=CANDIDATES)
    for key in ('project','out','dist'):
        parser.add_argument('--'+key,type=Path,required=True)
    prior=parser.add_mutually_exclusive_group()
    prior.add_argument('--stock',action='store_true')
    prior.add_argument('--from-dist',type=Path)
    parser.add_argument('--from-profile',choices=CANDIDATES)
    parser.add_argument('--regenerated',type=Path,help='clean stock Gen tree for the same game')
    parser.add_argument('--packed',action='store_true')
    args=parser.parse_args()
    print(json.dumps(stage(args.project,args.out,args.dist,args.profile,old_dist=args.from_dist,
          old_profile=args.from_profile,stock=args.stock,regenerated=args.regenerated,packed=args.packed),indent=2))

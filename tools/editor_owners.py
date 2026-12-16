"""Observe shutdown after returning to the Editor loop, using the same owner probe."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

import interop
import lifetime
import upm
from freeze import check, sha
from workdirs import work_directory


def fixture():
    # The regular batch-mode invocation exits immediately after -executeMethod.
    # In this separate Editor project let the two callbacks finish first.
    source = lifetime.fixture(True)
    for before, after in (
        ('#if !UNITY_EDITOR\n                OwnerAudit.Observe', '#if UNITY_EDITOR\n                OwnerAudit.Observe'),
        ('                    Application.Quit();','                    UnityEditor.EditorApplication.Exit(0);'),
        ('catch (Exception error) { Debug.LogError("XZFAIL|"+error); }',
         'catch (Exception error) { Debug.LogError("XZFAIL|"+error); UnityEditor.EditorApplication.Exit(1); }'),
    ):
        check(source.count(before)==1,'owner audit fixture changed')
        source = source.replace(before,after)
    return source


def run(work, reference, dist, unity, group):
    source = work_directory(reference/group/'project')
    out = work_directory(work/group)
    project = out/'project'
    stamp = interop.distribution(dist,group)
    upm.installed(source,dist,stamp)
    code = fixture()
    if not project.exists():
        for folder in ('Assets','ProjectSettings','Packages','XZLua'):
            shutil.copytree(source/folder,project/folder)
        (project/'Assets/LifetimeProbe.cs').write_text(code,'utf8',newline='\n')
    temp = out/'tmp'
    temp.mkdir(parents=True,exist_ok=True)
    doc = {k:stamp[k] for k in ('plugin','content')}
    doc.update(package=stamp['sha256'], fixture=sha(code.encode()), editor={})
    for mode in ('fixed','grow'):
        print('Editor owner audit',group,mode,flush=True)
        log = out/(mode+'.log')
        env = dict(os.environ,XZ_CASE=mode,XZ_PROFILE=group,TMP=str(temp),TEMP=str(temp),TMPDIR=str(temp))
        subprocess.run([unity,'-batchmode','-nographics','-job-worker-count','3',
                        '-projectPath',project,'-buildTarget','Win64',
                        '-executeMethod','Lifetime.Probe.Run','-logFile',log],
                       cwd=out,env=env,check=True,timeout=150)
        row = lifetime.parse(log,'editor',mode=='grow',lifetime.CANDIDATES[group],False,False)
        row['audit'] = lifetime.read_owners(log)
        print(row['audit'],flush=True)
        doc['editor'][mode]=row
    upm.installed(project,dist,stamp)
    check((project/'Assets/LifetimeProbe.cs').read_text('utf8')==code,'owner probe changed')
    (out/'owners.json').write_text(json.dumps(doc,indent=2)+'\n','utf8')
    return doc


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('work','reference','dist','unity'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('profile',choices=lifetime.CANDIDATES)
    args=parser.parse_args()
    run(args.work,args.reference,args.dist,args.unity,args.profile)

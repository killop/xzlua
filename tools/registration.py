"""Run the type-name and registration contract against an installed package."""
import argparse
import json
from pathlib import Path

import interop
import memory_runs
import p0
import report
from freeze import ROOT, check, sha
from workdirs import work_directory

PROBE = ROOT/'tools/RegistrationProbe.cs'


def verify(work, dist, unity, group):
    work = work_directory(work)
    memory_runs.env_for(work,group)
    fixture = work/('fixture-'+group)
    fixture.mkdir(parents=True,exist_ok=False)
    (fixture/PROBE.name).write_bytes(PROBE.read_bytes())
    def setup(base,profile,folder):
        interop.stage_package(base,profile,folder,dist)
        if profile=='A':
            flags = folder/'project/Assets/csc.rsp'
            p0.text(flags,flags.read_text()+'\n-define:XZ_UPSTREAM_REFLECTION\n')

    args = argparse.Namespace(work=work,profile=group,step='all',unity=unity)
    p0.run(args,fixture=fixture,setup=setup,engine='xlua',
           generate='ControlBuild.Generate' if group=='A' else None,
           editor_probe=True,editor_after_build=True,probe_method='Check.RegistrationProbe.Run')
    folder = work/group
    doc = interop.capture_player(folder,group,dist)
    doc['probe'] = sha(PROBE.read_bytes())
    check(doc['probe']==sha((folder/'project/Assets'/PROBE.name).read_bytes()),'registration fixture changed')
    for host in ('editor','player'):
        marker = report.marker(folder/(host+'.log'),'XZRESULT')
        check(marker in ('registration-ok|12|19','registration-ok|12|20'),host+' registration contract failed')
        doc[host] = marker
    check(doc['editor']==doc['player'],'registration differs between hosts')
    (folder/'registration.json').write_text(json.dumps(doc,indent=2)+'\n','utf8')
    return doc


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('profile',choices=['A','D','D+','E1','E2'])
    cli.add_argument('--work',type=Path,required=True)
    cli.add_argument('--unity',type=Path,required=True)
    cli.add_argument('--dist',type=Path,required=True)
    args = cli.parse_args()
    verify(args.work,args.dist,args.unity,args.profile)

import json
from pathlib import Path
import unittest

import deploy
import patchset
import sources
import sync
import upm
import upstream
from freeze import sha
from workdirs import scratch


def release(root,version,protocol=upm.PROTOCOL):
    dist=root/version
    base=dist/'standard'/upm.NAME
    plugin=b'plugin'+version.encode()
    upm.put(base/upm.PLUGIN,plugin)
    upm.put(base/'Runtime/LuaEnv.cs','namespace XLua {}')
    upm.put(base/'package.json',dict(name=upm.NAME,version=version,
             xzlua=dict(profile='D',plugin=sha(plugin),protocol=protocol)))
    upm.metadata(base)
    archive=dist/(upm.NAME+'-'+version+'.tgz')
    upm.archive(base,archive)
    spec=dict(format='upm',folder='standard/'+upm.NAME,version=version,archive=archive.name,
              content=upm.digest(upm.manifest(base)),plugin=sha(plugin),sha256=sha(archive.read_bytes()))
    upm.put(dist/'validation.json',dict(profiles=dict(D=spec)))
    return dist,spec


class PackageTests(unittest.TestCase):
    def setUp(self):
        temp=scratch()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.dist,self.spec=release(self.root,'1.0.0')
        self.project=self.root/'project'
        self.manifest=self.project/'Packages/manifest.json'
        upm.put(self.manifest,dict(dependencies={'game.tools':'1.0.0'}))
        upm.put(self.project/'Assets/MyScript.cs','// custom')
        upm.put(self.project/'ProjectSettings/ProjectVersion.txt','test')

    def test_conflict_does_not_modify_project(self):
        guid=(self.dist/self.spec['folder']/'Runtime/LuaEnv.cs.meta').read_bytes()
        for name,data in [('Assets/Plugins/xlua.dll',b'other'),('Assets/X.cs.meta',guid),
                ('Assets/Game/FooWrap.cs',b'namespace CSObjectWrap {}'),
                ('Packages/embedded/runtime.asmdef',b'{"name":"XZLua.Runtime"}')]:
            with self.subTest(name=name):
                path=self.project/name
                upm.put(path,data)
                snapshot=upm.manifest(self.project)
                with self.assertRaisesRegex(ValueError,'conflicts'):
                    upm.install(self.project,self.dist,self.spec)
                self.assertEqual(upm.manifest(self.project),snapshot)
                path.unlink()

    def test_tamper(self):
        with self.assertRaises(ValueError):
            upm.verify(self.dist,dict(self.spec,version='9.9.9'))
        upm.put(self.dist/self.spec['archive'],b'changed')
        with self.assertRaisesRegex(ValueError,'archive'):
            upm.install(self.project,self.dist,self.spec)
        upm.put(self.dist/self.spec['folder']/upm.PLUGIN,b'changed')
        with self.assertRaisesRegex(ValueError,'source'):
            upm.install(self.project,self.dist,self.spec)
        self.assertIsNone(upm.dependency(self.project))

    def test_upgrade_prior_protocol_only_as_source(self):
        prior,spec=release(self.root,'0.2.0',protocol=1)
        with self.assertRaisesRegex(ValueError,'protocol'):
            upm.install(self.project,prior,spec)
        import shutil
        shutil.copytree(prior/spec['folder'],self.project/'XZLua')
        upm.put(self.manifest,dict(dependencies={upm.NAME:'file:../XZLua'}))
        dest=self.root/'upgraded'
        deploy.stage(self.project,dest,self.dist,'D',old_dist=prior)
        self.assertEqual(upm.manifest(dest/'XZLua'),upm.manifest(self.dist/self.spec['folder']))
        unknown,future=release(self.root,'8.0.0',protocol=99)
        with self.assertRaisesRegex(ValueError,'protocol'):
            upm.verify(unknown,future,retiring=True)

    def test_upgrade_and_rollback(self):
        old=self.project
        upm.install(old,self.dist,self.spec)
        generated='Assets/OtherOutput/XZSignatures.g.cs'
        body=b'// fixture\n'
        upm.put(old/generated,b'// XZLua bindings '+sha(body).upper().encode()+b'\n'+body)
        upm.put(old/(generated+'.meta'),'meta')
        upm.put(old/'Assets/OtherOutput/Manual.cs','// keep')
        before=upm.manifest(old)
        candidate,_=release(self.root,'1.0.1')
        new=self.root/'new'
        deploy.stage(old,new,candidate,'D',old_dist=self.dist,packed=True)
        self.assertEqual(before,upm.manifest(old))
        self.assertFalse((new/generated).exists())
        self.assertFalse((new/(generated+'.meta')).exists())
        self.assertTrue(upm.dependency(new).endswith('.tgz'))
        rollback=self.root/'rollback'
        deploy.stage(new,rollback,self.dist,'D',old_dist=candidate)
        self.assertEqual(upm.manifest(rollback/'XZLua'),upm.manifest(old/'XZLua'))
        self.assertEqual((rollback/'Assets/OtherOutput/Manual.cs').read_text(),'// keep')
        self.assertEqual(json.loads((rollback/'Packages/manifest.json').read_text()),
                         json.loads(self.manifest.read_text()))
        upm.put(old/generated,(old/generated).read_bytes()+b'a')
        with self.assertRaisesRegex(ValueError,'edited binding'):
            deploy.stage(old,self.root/'bad',candidate,'D',old_dist=self.dist)
        self.assertFalse((self.root/'bad').exists())

    def test_locked_inputs_and_three_way(self):
        sources.verify()
        upstream.verify_zlua()
        patchset.validate()
        dirs=[self.root/n for n in ('base','local','incoming','out')]
        for p in dirs:
            p.mkdir()
        def trial(a,b,c):
            for p,s in zip(dirs,(a,b,c)):
                upm.put(p/'file',s)
            return sync.three_way(*dirs,'file')
        self.assertEqual(trial('base\n','edit\n','edit\n'),'absorbed')
        self.assertEqual(trial('base\n','edit\n','other\n'),'conflict')
        self.assertIn('<<<<<<< XZLua',(dirs[3]/'file').read_text())
        self.assertEqual(trial('old\n','local\n','old\n'),'local')
        self.assertEqual((dirs[3]/'file').read_text(),'local\n')

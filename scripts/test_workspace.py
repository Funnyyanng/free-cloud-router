import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import workspace
from cloud import Failed
import router

class Workspaces(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.code=workspace.BUILTIN.read_text()
        self.job=dict(router.read(router.ASSETS/'job.json'),project='test-lab',local_only=False)
    def cli(self,action,*args,rc=0):
        p=subprocess.run([sys.executable,str(Path(router.__file__)),action,str(self.root),*args],
                         text=True,capture_output=True)
        self.assertEqual(p.returncode,rc,(p.stdout,p.stderr))
        return [json.loads(x) for x in p.stdout.splitlines()]
    def test_auto(self):
        self.cli("init","--project","batch-a")
        self.assertEqual(self.cli("auto")[0]["target"],"local")
        self.assertEqual(self.cli("status")[-1]["completed"],0)
        self.cli("auto","--execute","--max-shards","1",rc=4)
        self.assertEqual(self.cli("status")[-1]["completed"],1)
        res=self.cli("auto","--execute")
        self.assertEqual([x["shard"] for x in res if x["event"]=="submit"],[1,2])
        self.assertEqual(self.cli("status")[-1]["completed"],3)
        self.assertFalse([x for x in self.cli("auto","--execute") if x["event"]=="submit"])
    def test_policy(self):
        self.assertEqual(workspace.placement(self.job,True)[0],"local")
        heavy=dict(self.job,estimated_seconds=600)
        self.assertEqual(workspace.placement(heavy,True)[0],"cloud")
        self.assertEqual(workspace.placement(dict(heavy,local_only=True),True)[0],"local")
        self.assertEqual(workspace.placement(dict(heavy,device="gpu"))[0],"pause")
        self.assertEqual(workspace.placement(dict(heavy,device="gpu"),True)[0],"cloud")
    def test_local_privacy(self):
        self.cli("init")
        router.write(self.root/"job.json",dict(self.job,local_only=True))
        self.cli("run","--execute",rc=1)
        self.cli("package",rc=1)
        self.cli("auto","--execute")
    def test_names(self):
        for bad in ('../x','a/b','A','a\\b','',None,'-','foo\n','a'*49):
            with self.assertRaises(Failed):workspace.project_name(bad)
    def test_locked_payload(self):
        with self.assertRaises(Failed):workspace.portable(self.job,'print(1)')
        with self.assertRaises(ValueError):workspace.portable(dict(self.job,shards=[{"op":"run","text":"abc"}]),self.code)
        with self.assertRaises(Failed):workspace.portable(dict(self.job,shards=[{"op":"text","text":"x"*2000000}]),self.code)
    def test_handoff(self):
        p,k,data,want=workspace.portable(self.job,self.code)
        self.assertEqual(hashlib.sha256(data).hexdigest(),k)
        self.assertNotIn(b"local_only",data)
        self.assertNotEqual(workspace.portable(dict(self.job,project='batch-b'),self.code)[1],k)
        report=dict(project=p,id=k,schema=1,results=want)
        for wrong in (dict(project='else'),dict(id='other'),dict(results=want[1:]),dict(results=[{},*want[1:]])):
            with self.assertRaises(Failed):workspace.verify(dict(report,**wrong),p,k,want)
        self.cli('init')
        router.write(self.root/'job.json',self.job)
        f=Path(self.cli('package')[-1]['file'])
        self.assertEqual(f.read_bytes(),data)
        self.assertEqual(self.cli('package')[-1]['file'],str(f))
        out=self.root/'receipt.json'
        router.write(out,report)
        self.assertEqual(self.cli('receive','--receipt',str(out))[-1]['event'],'verified')
    def test_cloud_contract(self):
        raw=(router.ASSETS/"CloudJobs.gs").read_text().split("const DEMO='",1)[1].split("'",1)[0]
        self.assertEqual(workspace.portable(dict(self.job,project="general-demo"),self.code)[2],raw.encode())
    def test_mounted_drive(self):
        self.cli("init")
        router.write(self.root/"job.json",self.job)
        mount=self.root/"CloudJobs"
        for d in ("projects","failed","inbox"):
            (mount/d).mkdir(parents=True)
        args=("drive","--drive-root",str(mount))
        self.assertEqual(self.cli(*args)[-1]["event"],"ready_to_stage")
        self.assertFalse(list((mount/"inbox").iterdir()))
        self.assertEqual(self.cli(*args,"--execute",rc=2)[-1]["event"],"staged_for_sync")
        self.assertEqual(self.cli(*args,"--execute",rc=2)[-1]["event"],"queued")
        p,k,data,want=workspace.portable(self.job,self.code)
        self.assertEqual((mount/"inbox"/(k+".job.json")).read_bytes(),data)
        out=mount/"projects"/p/"outputs"
        out.mkdir(parents=True)
        receipt=out/(k+".result.json")
        router.write(receipt,dict(schema=1,project="other",id=k,results=want))
        self.cli(*args,rc=1)
        router.write(receipt,dict(schema=1,project=p,id=k,results=want))
        self.assertEqual(self.cli(*args)[-1]["event"],"verified")

    def test_refuse_symlink(self):
        mount=self.root/"CloudJobs"
        mount.mkdir()
        (mount/"inbox").symlink_to(self.root)
        with self.assertRaises(Failed):
            workspace.drive(self.root,self.job,self.code,mount,True)
        self.assertFalse(list(self.root.glob("*.job.json")))

    def test_unicode(self):
        parts=[dict(op='text',text='雪\n☀'),dict(op='text',text=''),dict(op='stats',values=[1,1,1])]
        self.assertEqual(workspace.portable(dict(self.job,shards=parts),self.code)[-1][0],dict(bytes=7,characters=3,lines=2))

if __name__=="__main__":unittest.main()

"""Offline exercises. No cloud requests or account credentials."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import cloud
import gpu_select
import router as r

class Routing(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.job=r.read(r.ASSETS/"job.json")
        self.code=(r.ASSETS/"task.py").read_text()
        self.pool=r.read(r.ASSETS/"pool.json")["providers"]
        self.k,self.colab,self.ms,self.s=self.pool
        self.alt=dict(self.s,name="second-vm",host="second-host")
        self.pool.insert(-1,self.alt)
        self.events=[]
        self.values={}
        for p in (self.alt,self.s):
            p.update(enabled=True,free_only_confirmed=True,until="2099-01-01T00:00:00Z",seconds_cap=300)
        for patcher in (patch.object(cloud,"preflight",return_value={"owner":"test"}),
                        patch.object(cloud,"submit",side_effect=self.submit),
                        patch.object(cloud,"collect",side_effect=self.collect)):
            patcher.start()
            self.addCleanup(patcher.stop)
    def submit(self,p,j,rec,src,save):
        self.events.append((p["name"],j["device"],rec["index"]))
        out=subprocess.check_output([sys.executable,"-c",src],text=True,cwd=self.root)
        file=p["kind"]=="kaggle"
        if file:
            out=(self.root/"router-result.json").read_text()
        self.values[rec["key"]]=cloud.parse_result(out,rec["key"],file)
    def collect(self,p,rec):
        return True,self.values[rec["key"]]
    def go(self,limit=10):
        with redirect_stdout(io.StringIO()):
            return r.dispatch(self.root,self.job,self.code,self.pool,5,limit,0.01)
    def test_cap_switch_and_restart(self):
        self.pool=[self.alt,self.s,self.k]
        self.assertEqual(self.go(1),4)
        self.assertEqual(self.go(),0)
        self.assertEqual(self.go(),0)
        self.assertEqual([e[0] for e in self.events],["second-vm","free-vm","kaggle"])
        self.assertEqual(list(self.values.values()), [
            dict(count=3, minimum=2, maximum=6, mean=4.0),
            dict(characters=11, bytes=11, lines=1),
            dict(sha256="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")])
    def test_retired_provider_never_selected(self):
        legacy=dict(kind="modal",name="old",enabled=True,devices=["cpu"])
        pool=r.read(r.ASSETS/"pool.json")["providers"]
        self.assertEqual([x["kind"] for x in pool],["kaggle","colab","modelscope","ssh"])
        self.assertEqual(r.current_providers([legacy,*pool]),pool)
        with self.assertRaises(ValueError): r.validate(self.job,[legacy])

    def test_removed_provider_keeps_pending_job(self):
        with patch.object(cloud,"submit",side_effect=cloud.Pending("uncertain")):
            with self.assertRaises(cloud.Pending): self.go()
        state=self.root/".router/state.json"
        before=state.read_bytes()
        self.pool=[self.colab]
        with self.assertRaises(cloud.Pending): self.go()
        self.assertEqual(state.read_bytes(),before)
        self.assertFalse(self.events)

    def test_uncertain_submit_never_duplicate(self):
        with patch.object(cloud,"submit",side_effect=cloud.Pending("uncertain")) as push:
            with self.assertRaises(cloud.Pending): self.go()
            with patch.object(cloud,"collect",return_value=(True,1)):
                self.job["seconds"]+=1
                with self.assertRaises(cloud.Pending): self.go()
                self.job["seconds"]-=1
                with patch.object(cloud,"submit",side_effect=self.submit):
                    self.go()
            self.assertEqual(push.call_count,1)
            self.assertEqual([e[2] for e in self.events],[1,2])
    def test_only_safe_rejection_switches(self):
        def submit(p,*a):
            if p==self.k: raise cloud.Skip("quota")
            self.submit(p,*a)
        with patch.object(cloud,"submit",side_effect=submit):
            self.assertEqual(self.go(),3)
            self.assertEqual(len(self.events),2)
    def test_gpu_opt_in(self):
        self.job["device"]="gpu"
        self.pool=[self.k]
        def check(p,j):
            if j["device"]=="gpu": raise cloud.Skip("no GPU")
            return {"owner":"test"}
        with patch.object(cloud,"preflight",side_effect=check):
            self.assertEqual(self.go(),3)
            self.job["allow_cpu_fallback"]=True
            self.assertEqual(self.go(),0)
            self.assertTrue(all(x[1]=="cpu" for x in self.events))
    def test_unknown_or_expired(self):
        self.pool=[self.s,self.alt]
        self.s["free_only_confirmed"]=False
        self.alt["until"]="2000-01-01T00:00:00Z"
        self.assertEqual(self.go(),3)
        self.assertFalse(self.events)
    def test_error_stops(self):
        with patch.object(cloud,"collect",side_effect=cloud.Failed("bug")):
            with self.assertRaises(cloud.Failed): self.go()
        self.assertEqual(len(self.events),1)
    def test_notebook(self):
        self.ms.update(enabled=True,free_only_confirmed=True,until=self.alt["until"],seconds_cap=300,_attended=True)
        self.pool=[self.ms,self.k]
        with self.assertRaises(cloud.Pending): self.go()
        rec=r.read(self.root/".router/state.json")["active"]
        fp=Path(rec["ref"])
        doc=r.read(fp)
        cell=doc["cells"][1]["source"][0]
        cell=cell.replace("from IPython.display import display, FileLink","display=FileLink=str")
        subprocess.check_call([sys.executable,"-c",cell],cwd=fp.parent)
        self.assertEqual(self.go(),0)
        self.assertEqual([e[2] for e in self.events],[1,2])
    def test_kaggle_to_colab_on_gpu(self):
        self.job.update(device="gpu",allow_cpu_fallback=False)
        self.colab["enabled"]=True
        self.pool=[self.k,self.colab]
        def eligible(p,j):
            if p["kind"]=="kaggle":
                raise cloud.Skip("no GPU quota")
            return {"remaining_cu":200,"active":0,"reserve_cu":5,"candidates":gpu_select.rank(j,195)}
        with patch.object(cloud,"preflight",side_effect=eligible):
            self.assertEqual(self.go(),0)
            self.assertEqual(self.go(),0)
        self.assertEqual(self.events,[("colab","gpu",i) for i in range(3)])

    def test_gpu_sku_switch_and_resume(self):
        self.job.update(device="gpu",min_vram_gib=16,allowed_gpus=["L4","A100"])
        self.pool=[self.k,self.colab]
        self.colab["enabled"]=True
        cards=[]
        def submit(p,j,rec,src,save):
            cards.append(rec["gpu"])
            if rec["gpu"]=="L4":
                raise cloud.Skip("rejected before assignment")
            self.submit(p,j,rec,src,save)
        def check(p,j):
            return {"candidates":gpu_select.rank(j,195)}
        with patch.object(cloud,"preflight",side_effect=check) as checks,patch.object(cloud,"submit",side_effect=submit):
            self.assertEqual(self.go(),0)
            self.assertEqual(self.go(),0)
            self.assertEqual(cards,["L4","A100","A100","A100"])
            self.assertEqual(checks.call_count,4)
            self.assertEqual(r.read(next((self.root/".router").glob("*/0.json")))["gpu"],"A100")

    def test_recheck_after_rejected_card(self):
        self.job.update(device="gpu",min_vram_gib=16)
        self.colab["enabled"]=True
        self.pool=[self.colab]
        with patch.object(cloud,"preflight",side_effect=[{"candidates":gpu_select.rank(self.job,195)},cloud.Skip("busy")]), \
             patch.object(cloud,"submit",side_effect=cloud.Skip("rejected")) as sub:
            self.assertEqual(self.go(),3)
            self.assertEqual(sub.call_count,1)

    def test_gpu_uncertain(self):
        self.job.update(device="gpu")
        self.colab["enabled"]=True
        self.pool=[self.colab]
        with patch.object(cloud,"preflight",return_value={"candidates":gpu_select.rank(self.job,195)}), \
             patch.object(cloud,"submit",side_effect=cloud.Pending("response lost")) as sub:
            with self.assertRaises(cloud.Pending): self.go()
            self.assertEqual(sub.call_count,1)
            self.assertEqual(r.read(self.root/".router/state.json")["active"]["gpu"],"T4")

    def test_invalid_output(self):
        with self.assertRaises(cloud.Pending):
            cloud.parse_result('{"key":"wrong","value":1}',"right",True)
    def test_kaggle_units(self):
        self.assertEqual(cloud.seconds("29.74h"),107064)
        with self.assertRaises(cloud.Skip): cloud.seconds("??")

class ColabTests(unittest.TestCase):
    def setUp(self):
        self.p = dict(kind="colab",name="colab",devices=["cpu","gpu"],enabled=True,reserve_cu=5)
        self.job = dict(seconds=60,device="gpu")
        self.rec = dict(name="fcr-test",key="shard-test",gpu="T4")

    def test_selection(self):
        def cards(**kw):
            return [c["gpu"] for c in gpu_select.rank(dict(self.job,**kw),195)]
        self.assertEqual(cards()[0],"T4")
        self.assertEqual(cards(min_vram_gib=16)[0],"L4")
        self.assertEqual(cards(min_vram_gib=50),["G4"])
        self.assertEqual(cards(min_vram_gib=90),[])
        self.assertEqual(cards(max_gpu_cu=0.60),["T4"])
        self.assertEqual(cards(max_gpu_cu=0),[])
        self.assertEqual(cards(gpu_seconds={"T4":50,"L4":25},gpu_policy="fast")[0],"L4")
        self.assertEqual(cards(gpu_seconds={"T4":50,"L4":25})[0],"T4")
        self.assertEqual(cards(gpu_seconds={"T4":61})[0],"L4")
        self.assertEqual(cards(gpu_seconds={"T4":1700,"L4":300},seconds=1800)[0],"L4")
        self.assertEqual(cards(allowed_gpus=["A100"]),["A100"])

    def test_project_profile(self):
        def profile(units):
            return {"units":units,"ms_per_unit":{"T4":35,"L4":25}}
        job=dict(self.job,gpu_profile=profile(1000))
        self.assertEqual([c["gpu"] for c in gpu_select.rank(job,195)],["T4","L4"])
        self.assertEqual(gpu_select.rank(dict(job,gpu_policy="fast"),195)[0]["gpu"],"L4")
        self.assertEqual(gpu_select.rank(dict(job,seconds=30),195)[0]["gpu"],"L4")
        self.assertEqual(gpu_select.rank(dict(job,gpu_profile=profile(3000)),195),[])
        self.assertEqual(gpu_select.rank(dict(job,gpu_profile=profile(3000),gpu_seconds={"A100":40}),195)[0]["gpu"],"A100")
        with self.assertRaises(ValueError):
            gpu_select.rank(dict(job,gpu_profile=profile(0)),195)

    def test_invalid_options(self):
        for options in [dict(allowed_gpus=["H100"]),dict(allowed_gpus=[]),dict(gpu_seconds={"T4":-1}),
                        dict(gpu_policy="random"),dict(max_gpu_cu=float("nan")),dict(min_vram_gib=True)]:
            with self.assertRaises(ValueError):
                r.validate(dict(self.job,**options),[self.p])

    def test_cli_rejection(self):
        for err in ["[colab] Backend rejected accelerator 'L4'.","[colab] Allocation refused (precondition failed)."]:
            with patch.object(cloud.subprocess,"run",return_value=subprocess.CompletedProcess([],1,"",err)) as run:
                with self.assertRaises(cloud.Skip):
                    cloud.submit(self.p,dict(self.job,min_vram_gib=16),dict(self.rec,gpu="L4"),"pass",lambda:None)
                self.assertEqual(run.call_args.args[0][6:8],["--gpu","L4"])

    def test_memory_guard(self):
        run = subprocess.run
        def cli(args,**kwargs):
            stub=Path(args[-1]).with_name("nvidia-smi")
            stub.write_text('#!/bin/sh\necho "$TEST_MIB"\n')
            stub.chmod(0o700)
            for mib,success in [(1024,False),(21000,True)]:
                env=dict(os.environ,TEST_MIB=str(mib),PATH=str(stub.parent)+os.pathsep+os.environ["PATH"])
                result=run([sys.executable,args[-1]],text=True,capture_output=True,env=env)
                self.assertEqual(result.returncode==0,success,result.stderr)
                self.assertEqual("task executed" in result.stdout,success)
            return subprocess.CompletedProcess(args,0,"","[colab] Session terminated.")
        with patch.object(cloud.subprocess,"run",side_effect=cli),redirect_stdout(io.StringIO()):
            cloud.submit(self.p,dict(self.job,min_vram_gib=16),dict(self.rec,gpu="L4"),"print('task executed')",lambda:None)

    def test_usage(self):
        for amount, active, allowed in [(200,0,True),(5,0,False),(200,1,False),("?",0,False)]:
            txt=f"Current balance: {amount} compute units\nUsage rate: 0.00/hr\nActive assignments: {active}\n"
            with patch.object(cloud.subprocess,"run",return_value=subprocess.CompletedProcess([],0,txt,"")):
                if allowed:
                    self.assertEqual(cloud.preflight(self.p,self.job)["remaining_cu"],200)
                else:
                    with self.assertRaises(cloud.Skip):
                        cloud.preflight(self.p,self.job)

    def test_ephemeral(self):
        run = subprocess.run
        def cli(args,**kwargs):
            self.assertEqual(args[:6],["colab","run","-s","fcr-test","--timeout","80"])
            self.assertEqual(args[6:-1],["--gpu","T4"])
            script = Path(args[-1]).read_text()
            self.assertIn("stdout=subprocess.PIPE",script)
            result = run([sys.executable,args[-1]],text=True,capture_output=True,check=True)
            return subprocess.CompletedProcess(args,0,result.stdout,"[colab] Session terminated.")
        src=cloud.program("def run(shard): return [CLOUD_DEVICE,shard]",42,"shard-test",False,"gpu")
        with patch.object(cloud.subprocess,"run",side_effect=cli),redirect_stdout(io.StringIO()):
            cloud.submit(self.p,self.job,self.rec,src,lambda:None)
        self.assertEqual(cloud.collect(self.p,self.rec),(True,["gpu",42]))

    def test_no_duplicate_after_unknown_cleanup(self):
        response=subprocess.CompletedProcess([],1,"","[colab] Session READY (fcr-test). Network timeout")
        with patch.object(cloud.subprocess,"run",return_value=response) as run,redirect_stdout(io.StringIO()):
            cloud.submit(self.p,self.job,self.rec,"pass",lambda:None)
            self.assertEqual(run.call_args.args[0],["colab","stop","-s","fcr-test"])
            with self.assertRaises(cloud.Pending):
                cloud.collect(self.p,self.rec)

    def test_reject_quota_only_before_allocation(self):
        with patch.object(cloud.subprocess,"run",return_value=subprocess.CompletedProcess([],1,"","RESOURCE_EXHAUSTED")):
            with self.assertRaises(cloud.Skip):
                cloud.submit(self.p,self.job,self.rec,"pass",lambda:None)
        response=subprocess.CompletedProcess([],1,"","[colab] Session READY (fcr-test). RESOURCE_EXHAUSTED [colab] Session terminated.")
        with patch.object(cloud.subprocess,"run",return_value=response),redirect_stdout(io.StringIO()):
            cloud.submit(self.p,self.job,self.rec,"pass",lambda:None)
            with self.assertRaises(cloud.Failed):
                cloud.collect(self.p,self.rec)

    def test_stopped_missing_result(self):
        with self.assertRaises(cloud.Failed):
            cloud.collect(self.p,dict(self.rec,colab_stopped=True))

if __name__=="__main__":
    unittest.main(verbosity=2)

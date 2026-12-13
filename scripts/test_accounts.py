"""Offline only. All identities and homes are synthetic."""
import io
import os
from pathlib import Path
from contextlib import redirect_stdout
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import fcr


class Accounts(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        output=redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__,None,None,None)

    def user(self, label):
        with patch.object(Path,"home",return_value=self.base/label):
            return fcr.User()

    def bind(self,user,p,name,answer="y"):
        with patch("sys.stdin.isatty",return_value=True),patch("sys.stdout.isatty",return_value=True), \
             patch("builtins.input",return_value=answer),patch.object(user,"exe",return_value="mock-cli"), \
             patch.object(fcr,"run",return_value=SimpleNamespace(returncode=0)), \
             patch.object(user,"identity",return_value=name):
            user.login(p)

    def test_separate_homes_same_project(self):
        a,b=self.user("first"),self.user("second")
        self.bind(a,"kaggle","exampleuser")
        self.assertFalse(b.db.exists())
        with self.assertRaises(fcr.Stop): b.init("demo",["kaggle"])
        self.bind(b,"kaggle","anotheruser")
        for u in (a,b):
            u.init("demo",["kaggle"])
        self.assertNotEqual(a.folder("demo"),b.folder("demo"))
        self.assertNotEqual(a.env()["KAGGLE_CONFIG_DIR"],b.env()["KAGGLE_CONFIG_DIR"])
        self.assertNotEqual(a.env()["XDG_CONFIG_HOME"],b.env()["XDG_CONFIG_HOME"])
        self.assertNotEqual(fcr.load(a.db),fcr.load(b.db))
        self.assertNotIn("exampleuser",a.db.read_text())
        self.assertNotIn("exampleuser",(a.folder("demo")/"pool.json").read_text())
        self.assertNotIn("exampleuser",(a.folder("demo")/"links.json").read_text())

    def test_available_clients(self):
        self.assertEqual(set(fcr.TOOLS),{"kaggle","colab"})

    def test_clean_env(self):
        with patch.dict(os.environ,dict(KAGGLE_KEY="sample",GOOGLE_APPLICATION_CREDENTIALS="example",
                        GOOGLE_CLOUD_PROJECT="example",PYTHONPATH="ignored",
                        KAGGLE_USERNAME="ignored",FCR_ENABLE_COLAB_ON_INIT="1")):
            u=self.user("one")
            cfg=u.env()
            for k in ("KAGGLE_KEY","GOOGLE_APPLICATION_CREDENTIALS","GOOGLE_CLOUD_PROJECT",
                      "PYTHONPATH","KAGGLE_USERNAME","FCR_ENABLE_COLAB_ON_INIT"):
                self.assertNotIn(k,cfg)
            u.init("offline",[])
            self.assertFalse(any(p["enabled"] for p in fcr.load(u.folder("offline")/"pool.json")["providers"]))

    def test_mismatch_before_submit(self):
        u=self.user("one")
        self.bind(u,"colab","first@example.invalid")
        u.init("test",["colab"])
        with patch.object(u,"identity",return_value="second@example.invalid"),patch.object(fcr,"run") as submit:
            with self.assertRaises(fcr.Stop):u.dispatch("run","test",["--execute"])
            submit.assert_not_called()

    def test_disconnect_and_rebind(self):
        u=self.user("one")
        self.bind(u,"colab","user@example.invalid")
        old=fcr.load(u.db)["colab"]["link"]
        fcr.save(u.db,{})
        with self.assertRaises(fcr.Stop): u.check("colab",old)
        self.bind(u,"colab","user@example.invalid")
        with self.assertRaises(fcr.Stop): u.check("colab",old)

    def test_invalid_target(self):
        u=self.user("one")
        for n in ("../shared","/home","abc/b","A","x.y",""):
            with self.assertRaises(fcr.Stop): u.folder(n)
        with self.assertRaises(fcr.Stop):self.bind(u,"kaggle","alice","n")
        self.assertFalse(u.db.exists())

    def test_probe_format_and_failure(self):
        u=self.user("one")
        for name,out,want in [
           ("kaggle","Configuration values\n- username: demo\n- auth_method: oauth","demo"),
           ("colab","Auth provider: oauth2\nEmail:  demo@example.invalid\n","demo@example.invalid")]:
            with patch.object(u,"probe",return_value=out):
                self.assertEqual(u.identity(name),want)
        with patch.object(u,"probe",return_value="Email: <unavailable>"):
            with self.assertRaises(fcr.Stop):u.identity("colab")
        with patch.object(u,"exe",return_value="client"),patch.object(fcr,"run",
             return_value=SimpleNamespace(returncode=1,stderr="sensitive diagnostic",stdout="private")):
            with self.assertRaises(fcr.Stop) as error:u.probe("colab",["whoami"])
            self.assertNotIn("sensitive",str(error.exception))

    def test_managed_job_requires_launcher(self):
        import router
        u=self.user("first")
        u.init("local",[])
        with self.assertRaisesRegex(router.Failed,"fcr.py"):
            router.main(["run",str(u.folder("local")),"--execute"])

    def test_remote_working_directory(self):
        u=self.user("first")
        self.bind(u,"kaggle","sample")
        u.init("demo",["kaggle"])
        with patch.object(u,"identity",return_value="sample"),patch.object(u,"exe",return_value="mock"), \
             patch.object(fcr,"run",return_value=SimpleNamespace(returncode=0)) as cmd:
            self.assertEqual(u.dispatch("plan","demo",[]),0)
            self.assertEqual(cmd.call_args.kwargs["cwd"],u.auth)
            self.assertEqual(cmd.call_args.kwargs["env"]["KAGGLE_USERNAME"],"sample")

    def test_legacy_pool_checks_only_supported_accounts(self):
        u=self.user("first")
        self.bind(u,"kaggle","sample")
        u.init("demo",["kaggle"])
        d=u.folder("demo")
        pool=fcr.load(d/"pool.json")
        pool["providers"].append(dict(kind="modal",name="old",enabled=True,devices=["cpu"]))
        fcr.save(d/"pool.json",pool)
        with patch.object(u,"identity",return_value="sample") as verify,patch.object(u,"exe",return_value="mock"), \
             patch.object(fcr,"run",return_value=SimpleNamespace(returncode=0)) as cmd:
            self.assertEqual(u.dispatch("plan","demo",[]),0)
            verify.assert_called_once_with("kaggle")
            (d/".router").mkdir()
            fcr.save(d/".router"/"state.json",{"active":{"provider":"old"}})
            with self.assertRaises(fcr.Stop): u.dispatch("run","demo",["--execute"])
            self.assertEqual(cmd.call_count,1)
        self.assertEqual(fcr.load(d/"pool.json"),pool)

    def test_unexpected_provider_disabled(self):
        u=self.user("one")
        u.init("demo",[])
        with self.assertRaises(fcr.Stop):u.dispatch("run","demo",["--execute"])
        self.assertFalse((u.folder("demo")/".router").exists())

if __name__=="__main__":
    unittest.main()

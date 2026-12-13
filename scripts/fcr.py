#!/usr/bin/env python3
"""Per-OS-user launcher. Credentials stay with the official provider clients."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PACKAGES = {"kaggle":"kaggle==2.2.5", "colab":"google-colab-cli==0.8.1", "modal":"modal==1.7.0"}
TOOLS = tuple(PACKAGES)
ACTIONS = ("auto","run","plan","doctor","status","package","drive","receive","resolve")
WIN = os.name == "nt"


class Stop(Exception):
    pass


def private(p):
    if p.is_symlink():
        raise Stop("Unexpected link in private state")
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not WIN and (p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o077):
        raise Stop("Use a private directory owned by the current user (mode 700)")
    return p


def save(path, obj):
    tmp=path.with_name(secrets.token_hex(12)+".tmp")
    with tmp.open("x",encoding="utf-8") as f:
        json.dump(obj,f,indent=2)
    os.replace(tmp,path)


def load(path):
    if path.is_symlink():
        raise Stop("Unexpected configuration link")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def run(args, **kwargs):
    try:
        return subprocess.run([str(v) for v in args],**kwargs)
    except (OSError,subprocess.TimeoutExpired):
        raise Stop("Client missing or timed out. Check setup and network.") from None


class User:
    def __init__(self):
        self.root=private(Path.home()/".free-cloud-router")
        self.auth=private(self.root/"auth")
        self.jobs=private(self.root/"jobs")
        private(self.auth/".kaggle")
        self.venv=self.root/"venv"
        if self.venv.is_symlink():
            raise Stop("Unexpected environment link")
        self.bin=self.venv/("Scripts" if WIN else "bin")
        self.db=self.root/"accounts.json"

    def exe(self, name):
        path=self.bin/(name+(".exe" if WIN else ""))
        if not path.is_file():
            raise Stop("Missing private client. Run setup "+name)
        return path

    def env(self):
        # Do not inherit global provider credentials, custom servers or wrappers.
        names=("SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","TEMP","TMP","TMPDIR",
               "DISPLAY","WAYLAND_DISPLAY","XAUTHORITY","DBUS_SESSION_BUS_ADDRESS",
               "XDG_RUNTIME_DIR","LANG","LC_ALL","TERM","LOCALAPPDATA","APPDATA")
        env={k:os.environ[k] for k in names if k in os.environ}
        env.update(HOME=str(self.auth),USERPROFILE=str(self.auth),
                   XDG_CONFIG_HOME=str(self.auth/".config"),
                   KAGGLE_CONFIG_DIR=str(self.auth/".kaggle"),
                   MODAL_CONFIG_PATH=str(self.auth/"modal.toml"),
                   PYTHONUTF8="1",PYTHONNOUSERSITE="1",PYTHONDONTWRITEBYTECODE="1",
                   PATH=str(self.bin)+os.pathsep+os.defpath)
        return env

    def setup(self, providers):
        if not (3,12)<=sys.version_info[:2]<(3,15):
            raise Stop("Run setup with Python 3.12–3.14")
        packages=[PACKAGES[p] for p in providers]
        if "kaggle" in providers:
            # The 2.2.5 uploader imports six without declaring it.
            packages.append("six==1.17.0")
        uv=shutil.which("uv")
        if not (self.venv/"pyvenv.cfg").exists():
            cmd=([uv,"--no-config","venv","--python",sys.executable,self.venv] if uv else
                 [sys.executable,"-I","-m","venv",self.venv])
            if run(cmd).returncode:
                raise Stop("Could not create the per-user virtual environment")
        py=self.exe("python")
        # The package list is fixed. No dependency commands come from jobs.
        cmd=([uv,"--no-config","pip","install","--python",py] if uv else
             [py,"-I","-m","pip","--isolated","install"])
        if run(cmd+packages).returncode:
            raise Stop("Package installation failed. Check Python and the package index.")
        for p in providers:
            help_args={"kaggle":["auth","login","--help"],"colab":["--help"],"modal":["token","new","--help"]}
            probe=run([self.exe(p),*help_args[p]],env=self.env(),cwd=self.auth,timeout=90,
                      stdin=subprocess.DEVNULL,capture_output=True)
            if probe.returncode:
                raise Stop(p+": CLI failed its offline startup test")
        print("Installed clients:",", ".join(providers),"(no login or compute started)")

    def probe(self, provider, args):
        p=run([self.exe(provider),*args],env=self.env(),cwd=self.auth,timeout=90,
              stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding="utf-8",errors="replace")
        if p.returncode:
            raise Stop(provider+": account check failed. Sign in again or verify connectivity.")
        return p.stdout

    def identity(self, p):
        if p=="kaggle":
            txt=self.probe(p,["-W","config","view"])
            m=re.search(r"(?im)^\s*-\s*username:\s*([a-z0-9_-]+)\s*$",txt)
            if m and m[1].lower() not in ("none","null"):
                return m[1].lower()
        if p=="colab":
            txt=self.probe(p,["whoami"])
            m=re.search(r"(?im)^Email:\s*([^\s<>]+@[^\s<>]+)\s*$",txt)
            if m:
                return m[1].lower()
        if p=="modal":
            profiles=json.loads(self.probe(p,["profile","list","--json"]))
            active=[x.get("workspace") for x in profiles if str(x.get("active")).lower()=="true"]
            if len(active)==1 and re.fullmatch(r"[A-Za-z0-9_.-]+",active[0] or ""):
                return active[0]
        raise Stop(p+": identity could not be verified. No job submitted.")

    def login(self,p):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise Stop("Run login in your own interactive terminal. Never send codes through chat.")
        if p in load(self.db):
            raise Stop("Already connected. Use check or disconnect before changing accounts.")
        cmd={"kaggle":["auth","login","--force"],"colab":["usage"],"modal":["token","new","--activate"]}[p]
        if run([self.exe(p),*cmd],env=self.env(),cwd=self.auth).returncode:
            raise Stop(p+": sign-in was not completed")
        name=self.identity(p)
        if input("Bind this "+p+" account/workspace locally: "+name+"? [y/N] ").strip().lower()!="y":
            raise Stop("Not linked. The provider may retain its own session.")
        db=load(self.db)
        db[p]={"identity":fingerprint(p,name),"link":secrets.token_hex(16)}
        save(self.db,db)
        print("Connected:",p)

    def check(self,p,link=None):
        item=load(self.db).get(p)
        if not item or (link is not None and item["link"]!=link):
            raise Stop(p+": disconnected or a different login. Use a new job after changing accounts.")
        name=self.identity(p)
        if fingerprint(p,name)!=item["identity"]:
            raise Stop(p+": wrong account. No job submitted.")
        return name

    def folder(self,name):
        if not re.fullmatch("[a-z][a-z0-9-]{0,47}",name):
            raise Stop("Use a lowercase project slug, not a path")
        d=self.jobs/name
        if d.is_symlink():
            raise Stop("Unexpected job link")
        return d

    def init(self,name,providers):
        import router
        d=self.folder(name)
        if d.exists():
            raise Stop("Job directory already exists")
        db=load(self.db)
        if any(p not in db for p in providers):
            raise Stop("Connect each requested provider before init")
        private(d)
        router.main(["init",str(d),"--project",name])
        pool=load(d/"pool.json")
        for item in pool["providers"]:
            item["enabled"]=item["kind"] in providers and item["kind"]!="modal"
        save(d/"pool.json",pool)
        save(d/"links.json",{p:db[p]["link"] for p in providers})
        if "modal" in providers:
            print("Modal stays disabled until you verify a zero-spend limit and configure pool.json.")

    def dispatch(self,action,name,args):
        import router
        d=self.folder(name)
        if not d.is_dir() or not (d/"links.json").is_file():
            raise Stop("Unknown managed job. Use init first.")
        private(d)
        if any((d/k).is_symlink() for k in ("job.json","task.py","pool.json",".router",".handoff")):
            raise Stop("Unexpected link inside job")
        opts=router.arguments([action,str(d),*args])
        # CLI arguments referencing user files are relative to the caller.
        if opts.folder.resolve()!=d.resolve() or opts.action!=action:
            raise Stop("Unexpected task selector")
        job=load(d/"job.json")
        if job.get("project")!=name:
            raise Stop("Project name differs from job directory")
        env=self.env()
        remote=action in ("doctor","plan","run") or (
            action=="auto" and router.workspace.placement(job,opts.allow_cloud)[0]=="cloud")
        if remote:
            if job.get("local_only"):
                raise Stop("This job is local only")
            links=load(d/"links.json")
            pool=load(d/"pool.json")["providers"]
            enabled={p["kind"] for p in pool if p.get("enabled") is True}
            state=load(d/".router"/"state.json")
            if state.get("active"):
                enabled.update(p["kind"] for p in pool if p["name"]==state["active"]["provider"])
            if not enabled or not enabled.issubset(TOOLS) or not enabled.issubset(links):
                raise Stop("No authorized remote provider for this job. Check init --providers.")
            for p in sorted(enabled):
                account=self.check(p,links[p])
                if p=="kaggle":
                    env["KAGGLE_USERNAME"]=account
            # SDK and CLI clients must belong to the same private environment.
            python=self.exe("python")
        else:
            python=sys.executable
        if opts.import_result or opts.notebook:
            raise Stop("Manual notebook handoff is available only in legacy projects")
        # Keep remote clients away from the caller's project dotenv files.
        env["FCR_MANAGED_JOB"]=str(d.resolve())
        return run([python,"-B",HERE/"router.py",action,d,*args],env=env,
                   cwd=self.auth if remote else None).returncode


def fingerprint(p,name):
    return hashlib.sha256((p+"\0"+name).encode()).hexdigest()


def main(argv=None):
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    sub=parser.add_subparsers(dest="action",required=True)
    sub.add_parser("setup").add_argument("providers",nargs="+",choices=TOOLS)
    for cmd in ("login","disconnect"):
        sub.add_parser(cmd).add_argument("provider",choices=TOOLS)
    sub.add_parser("check").add_argument("provider",nargs="?",choices=TOOLS)
    init=sub.add_parser("init")
    init.add_argument("name")
    init.add_argument("--providers",nargs="+",choices=TOOLS,default=[])
    for cmd in ACTIONS:
        s=sub.add_parser(cmd,add_help=False)
        s.add_argument("name")
        s.add_argument("args",nargs=argparse.REMAINDER)
    opt=parser.parse_args(argv)
    user=User()
    if opt.action=="setup":
        user.setup(opt.providers)
    elif opt.action=="login":
        user.login(opt.provider)
    elif opt.action=="check":
        for p in ([opt.provider] if opt.provider else TOOLS):
            if p not in load(user.db):
                print(p,"not connected")
                if opt.provider:
                    return 1
            else:
                user.check(p)
                print(p,"identity verified")
    elif opt.action=="disconnect":
        db=load(user.db)
        db.pop(opt.provider,None)
        save(user.db,db)
        print("Disconnected locally. Provider credentials are NOT revoked.")
    elif opt.action=="init":
        user.init(opt.name,opt.providers)
    else:
        return user.dispatch(opt.action,opt.name,opt.args)
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except Stop as e:
        print(str(e),file=sys.stderr)
        sys.exit(1)
    except (OSError,ValueError,TypeError,KeyError,EOFError,AttributeError) as e:
        print("Check local settings and client installation:",type(e).__name__,file=sys.stderr)
        sys.exit(1)

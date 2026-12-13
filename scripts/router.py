#!/usr/bin/env python3
"""Serial, restartable, free-tier batch dispatcher. Python 3.9+ on macOS/Linux."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import time
import cloud
import gpu_select
import workspace
from cloud import Failed, Pending, Skip

ASSETS = Path(__file__).resolve().parent.parent / "assets"
def encode(value):
    return json.dumps(value,sort_keys=True,allow_nan=False,ensure_ascii=False)
def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()
def log(event, **kw):
    print(encode(dict(event=event,**kw)), flush=True)
def write(path, data):
    with tempfile.NamedTemporaryFile("w",dir=path.parent,delete=False) as f:
        f.write(encode(data)+"\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,path)
def read(path, default=None):
    if default is not None and not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))

def current_providers(providers):
    # v0.1.0 pools may still contain this retired entry, even when enabled.
    # Do not rewrite users' pools or touch existing checkpoints.
    return [p for p in providers if p["kind"] != "modal"]

def validate(job, providers):
    if job.get("device") not in ("cpu","gpu","tpu") or type(job.get("seconds"))!=int or not 30<=job["seconds"]<=43200:
        raise ValueError("set device cpu/gpu/tpu and seconds 30..43200")
    if not isinstance(job.get("shards"),list) or not job["shards"]:
        raise ValueError("no shards")
    if "project" in job:
        workspace.project_name(job["project"])
    workspace.placement(job)
    gpu_select.validate(job)
    names=set()
    for p in providers:
        name=p["name"]
        if not re.fullmatch("[a-zA-Z0-9_-]{1,48}",name) or name in names:
            raise ValueError("invalid or duplicate provider")
        names.add(name)
        if p["kind"] not in ("kaggle","colab","modelscope","ssh") or not isinstance(p["devices"],list):
            raise ValueError("invalid provider type or devices")
        if p.get("enabled") is True and p["kind"]=="ssh":
            cloud.ssh_args(p)

def budget(p, job, used):
    if p.get("enabled") is not True:
        raise Skip("disabled")
    if p["kind"]=="modelscope" and not p.get("_attended"):
        raise Skip("requires attended free Notebook and --notebook")
    if job["device"] not in p["devices"]:
        raise Skip("device mismatch")
    if job["device"]=="gpu" and p["kind"]!="colab" and (job.get("min_vram_gib") or "allowed_gpus" in job):
        raise Skip("GPU model or VRAM cannot be guaranteed on this backend")
    if p["kind"] in ("kaggle","colab","local"):
        return None
    if p.get("free_only_confirmed") is not True:
        raise Skip("no confirmed free-only boundary")
    try:
        expires=dt.datetime.fromisoformat(p["until"].replace("Z","+00:00"))
        if not expires.tzinfo or expires.timestamp()-time.time()<job["seconds"]+120:
            raise Skip("free window expired or too short")
    except (KeyError,AttributeError,TypeError,ValueError):
        raise Skip("missing timezone-aware expiry")
    token=p["name"]+"@"+p["until"]
    cap=p.get("seconds_cap")
    if type(cap)!=int or cap-used.get(token,0)<job["seconds"]:
        raise Skip("confirmed seconds exhausted")
    return token

def identity(p):
    return digest([p["kind"],p["name"],p.get("host"),p.get("app")])

def choose(providers,job,used,blocked):
    yield from same_device(providers,job,used,blocked)
    if job["device"]=="gpu" and job.get("allow_cpu_fallback") is True:
        yield from same_device(providers,dict(job,device="cpu"),used,blocked)

def same_device(providers,job,used,blocked):
    for p in providers:
        name=p["name"]
        if (name,job["device"]) in blocked:
            continue
        try:
            token=budget(p,job,used)
            while True:
                info=cloud.preflight(p,job)
                if token:
                    budget(p,job,used)
                if p["kind"]=="colab":
                    log("colab_quota",provider=name,**info)
                if p["kind"]!="colab" or job["device"]!="gpu":
                    yield p, token, info, job
                    break
                model=next((c["gpu"] for c in info["candidates"] if (name,"gpu",c["gpu"]) not in blocked),None)
                if model is None:
                    raise Skip("all fitting GPU models rejected")
                yield p, token, dict(info,gpu=model), job
                if (name,"gpu",model) not in blocked:
                    break
                # A definitive rejection is the only reason to try another card.
                if all((name,"gpu",c["gpu"]) in blocked for c in info["candidates"]):
                    break
        except Skip as e:
            log("skip",provider=name,device=job["device"],reason=str(e))
        except Exception as e:
            log("skip",provider=name,device=job["device"],reason=type(e).__name__)

def lock_exclusive(lock):
    if os.name=="nt":
        import msvcrt
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as e:
            raise BlockingIOError from e
    else:
        import fcntl
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)


def dispatch(root, job, code, providers, wait, limit, poll, plan=False, tracker=None):
    base=root/".router"
    base.mkdir(mode=0o700,exist_ok=True)
    lock=(base/"lock").open("a")
    try:
        lock_exclusive(lock)
    except BlockingIOError:
        lock.close()
        raise Pending("another dispatcher holds this pool")
    with lock:
        statefile=base/"state.json"
        state=read(statefile,{"used":{},"active":None})
        def save():
            write(statefile,state)
        runid=digest([job,code])
        results=base/runid
        results.mkdir(exist_ok=True)
        active=state["active"]
        if active and active["run"]!=runid:
            raise Pending("restore original task.py/job.json before reconciling "+active["name"])
        if active and not any(identity(p)==active["identity"] for p in providers):
            raise Pending("previous provider unavailable, verify outstanding job before resuming")
        deadline=time.monotonic()+wait
        if tracker is None:
            tracker=[0]
        blocked=set()
        total=len(job["shards"])
        log("job",id=runid,shards=total,results=str(results))
        if plan:
            if active:
                log("active",provider=active["provider"],ref=active["ref"],name=active["name"])
            ready=[p["name"]+"/"+j["device"]+("/"+info["gpu"] if "gpu" in info else "") for p,_,info,j in choose(providers,job,state["used"],blocked)]
            finished=sum((results/f"{i}.json").exists() for i in range(total))
            log("plan",eligible=ready,completed=finished)
            return 0 if ready or finished==total else 3
        for i,shard in enumerate(job["shards"]):
            dest=results/f"{i}.json"
            key=digest([runid,i])
            rec=state["active"]
            if dest.exists():
                if read(dest)["key"]!=key:
                    raise Failed("invalid checkpoint")
                if rec and rec["key"]==key:
                    state["active"]=None
                    save()
                continue
            if rec:
                if key!=rec["key"]:
                    raise Pending("earlier checkpoint missing; inspect active job")
                matches=[p for p in providers if identity(p)==rec["identity"]]
                if not matches:
                    raise Pending("restore original provider to collect output")
                p=matches[0]
            else:
                if tracker[0]>=limit or (tracker[0]>0 and time.monotonic()>=deadline):
                    log("batch_limit",next_shard=i)
                    return 4
                for p,token,info,selected in choose(providers,job,state["used"],blocked):
                    name="fcr-"+secrets.token_hex(10)
                    ref=info["owner"]+"/"+name if "owner" in info else (name if p["kind"] in ("ssh","colab") else "")
                    rec=dict(name=name,ref=ref,run=runid,key=key,index=i,provider=p["name"],
                             identity=identity(p),device=selected["device"],started_at=time.time())
                    if "gpu" in info:
                        rec["gpu"]=info["gpu"]
                    src=cloud.program(code,shard,key,p["kind"]=="kaggle",selected["device"])
                    if p["kind"]=="modelscope":
                        handoff=base/"notebooks"
                        handoff.mkdir(exist_ok=True)
                        notebook=handoff/(name+".ipynb")
                        write(notebook,cloud.notebook(src,name,selected["seconds"],selected["device"]))
                        rec["ref"]=str(notebook)
                    if token:
                        state["used"][token]=state["used"].get(token,0)+job["seconds"]
                    state["active"]=rec
                    save()
                    log("submit",shard=i,provider=p["name"],device=selected["device"],name=name,gpu=rec.get("gpu"))
                    try:
                        if p["kind"]=="modelscope":
                            log("open_free_notebook",file=rec["ref"],output=name+".json")
                            raise Pending("run once in a verified free ModelScope Notebook, then import its JSON")
                        cloud.submit(p,selected,rec,src,save)
                    except Skip as e:
                        state["active"]=None
                        if token:
                            state["used"][token]-=job["seconds"]
                        save()
                        reject=(p["name"],selected["device"])
                        blocked.add(reject+(rec["gpu"],) if "gpu" in rec else reject)
                        log("switch",provider=p["name"],gpu=rec.get("gpu"),reason=str(e))
                        continue
                    tracker[0]+=1
                    break
                else:
                    log("paused",next_shard=i,reason="no eligible free provider")
                    return 3
            while True:
                try:
                    if p["kind"]=="modelscope":
                        result=Path(rec["ref"]).with_suffix(".json")
                        if not result.exists():
                            log("waiting_for_notebook",file=rec["ref"],result=str(result))
                            return 2
                        done,value=True,cloud.parse_result(result.read_text(),key,True)
                    else:
                        done,value=cloud.collect(p,rec)
                except Pending:
                    if time.monotonic()>=deadline:
                        raise
                    done=False
                except Failed:
                    state["active"]=None
                    state["failed"]=rec
                    save()
                    raise
                if done:
                    write(dest,dict(key=key,provider=p["name"],ref=rec["ref"],device=rec.get("device",job["device"]),gpu=rec.get("gpu"),value=value))
                    state["active"]=None
                    save()
                    log("completed",provider=p["name"],shard=i,gpu=rec.get("gpu"))
                    break
                if time.monotonic()>=deadline:
                    raise Pending("still pending; resume with the same run command")
                time.sleep(min(poll,max(0,deadline-time.monotonic())))
        write(results/"results.json",[read(results/f"{i}.json")["value"] for i in range(total)])
        log("done",file=str(results/"results.json"))
        return 0

def arguments(argv=None):
    ap=argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("action",choices=["init","doctor","plan","run","auto","status","resolve","package","receive","drive"])
    ap.add_argument("folder",type=Path)
    ap.add_argument("--project", help="project slug for init")
    ap.add_argument("--allow-cloud", action="store_true", help="allow auto to use authorized remote providers")
    ap.add_argument("--drive-root",type=Path,help="absolute path to a private synced CloudJobs folder")
    ap.add_argument("--receipt",type=Path, help="Drive output JSON for receive")
    ap.add_argument("--execute",action="store_true")
    ap.add_argument("--wait",type=int,default=3600,help="local polling budget in seconds")
    ap.add_argument("--max-shards",type=int,default=100)
    ap.add_argument("--retry-window",type=int,default=0,help="bounded seconds to wait for free capacity")
    ap.add_argument("--notebook",action="store_true",help="allow attended ModelScope file handoff")
    ap.add_argument("--import-result",type=Path,help="admit a completed ModelScope JSON for the active shard")
    ap.add_argument("--confirmed-inactive",metavar="ATTEMPT_NAME")
    return ap.parse_args(argv)

def main(argv=None):
    opt=arguments(argv)
    root=opt.folder.resolve()
    if (root/"links.json").is_file() and opt.action in ("doctor","plan","run","auto"):
        if os.environ.get("FCR_MANAGED_JOB")!=str(root):
            raise Failed("Use fcr.py for managed jobs so account checks run first")
    if opt.drive_root is not None and opt.action!="drive":
        raise Failed("--drive-root applies only to drive")
    if opt.receipt is not None and opt.action!="receive":
        raise Failed("--receipt applies only to receive")
    if opt.project is not None:
        if opt.action!="init":
            raise Failed("--project applies to init only")
        workspace.project_name(opt.project)
    if opt.action=="init":
        root.mkdir(parents=True,exist_ok=True)
        names=("task.py","pool.json","job.json")
        if any((root/name).exists() for name in names):
            raise Failed("target folder already contains task files")
        for name in names:
            data=(ASSETS/name).read_bytes()
            if name=="job.json" and opt.project:
                data=(json.dumps(dict(json.loads(data),project=opt.project),indent=2)+"\n").encode()
            if name=="pool.json" and os.getenv("FCR_ENABLE_COLAB_ON_INIT")=="1":
                pool=json.loads(data)
                for provider in pool["providers"]:
                    if provider["kind"]=="colab":
                        provider["enabled"]=True
                data=(json.dumps(pool,indent=2)+"\n").encode()
            with (root/name).open("xb") as f:
                f.write(data)
        log("initialized",folder=str(root))
        return 0
    statefile=root/".router/state.json"
    if opt.action=="status":
        state=read(statefile,{})
        runid=digest([read(root/"job.json"),(root/"task.py").read_text(encoding="utf-8")])
        total=len(read(root/"job.json")["shards"])
        finished=sum((statefile.parent/runid/f"{i}.json").exists() for i in range(total))
        for rec in (state.get("active"),state.get("failed"),state.get("abandoned")):
            if rec:
                rec.pop("local_output",None)
                rec.pop("colab_output",None)
        log("status",state=state,completed=finished,shards=total,remaining=total-finished)
        return 0
    if opt.action=="resolve":
        with (root/".router/lock").open("a") as lock:
            lock_exclusive(lock)
            state=read(statefile)
            rec=state.get("active")
            if not rec or rec["name"]!=opt.confirmed_inactive:
                raise Failed("requires exact attempt name after confirming terminal status")
            state["abandoned"]=rec
            state["active"]=None
            write(statefile,state)
            log("released",name=rec["name"])
            return 0
    job=read(root/"job.json")
    providers=current_providers(read(root/"pool.json")["providers"])
    validate(job,providers)
    if opt.action=="drive":
        result=workspace.drive(root,job,(root/"task.py").read_text(encoding="utf-8"),opt.drive_root,opt.execute)
        print(encode(result))
        return 0 if result["event"] in ("ready_to_stage","verified") else 2
    if opt.action in ("package","receive"):
        if (opt.action=="receive") != bool(opt.receipt):
            raise Failed("use --receipt with receive only")
        result=workspace.handoff(root,job,(root/"task.py").read_text(encoding="utf-8"),opt.receipt)
        print(encode(result))
        return 0
    if opt.action=="auto":
        target,reason=workspace.placement(job,opt.allow_cloud)
        log("placement",target=target,reason=reason)
        if target=="pause":
            return 3
        if target=="local":
            providers=[workspace.local_provider()]
    elif job.get("local_only"):
        raise Failed("local_only job, use auto")
    for provider in providers:
        if provider["kind"]=="modelscope":
            provider["_attended"]=opt.notebook
    if opt.import_result:
        if opt.action!="run" or not opt.execute:
            raise Failed("import requires run --execute")
        with (root/".router/lock").open("a") as lock:
            lock_exclusive(lock)
            rec=read(statefile).get("active")
            if not rec or not any(p["kind"]=="modelscope" and identity(p)==rec["identity"] for p in providers):
                raise Failed("no active ModelScope job")
            raw=opt.import_result.read_text(encoding="utf-8")
            cloud.parse_result(raw,rec["key"],True)
            dest=statefile.parent/"notebooks"/(rec["name"]+".json")
            if dest!=Path(rec["ref"]).with_suffix(".json"):
                raise Failed("unexpected output location")
            write(dest,json.loads(raw))
    code=(root/"task.py").read_text(encoding="utf-8")
    compile(code,"task.py","exec")
    if opt.action=="doctor" and any(p["kind"]=="kaggle" and p.get("enabled") is True for p in providers):
        try:
            log("kaggle_quota",quota=cloud.kinfo())
        except Skip as e:
            log("unavailable",reason=str(e))
    plan=opt.action not in ("run","auto") or not opt.execute
    if opt.wait<0 or opt.max_shards<1:
        raise ValueError("invalid wait or max-shards")
    until=time.monotonic()+opt.retry_window
    end=time.monotonic()+opt.wait
    tracker=[0]
    while True:
        result=dispatch(root,job,code,providers,max(0,end-time.monotonic()),opt.max_shards,20,plan,tracker)
        delay=min(until,end)-time.monotonic()
        if plan or result!=3 or delay<=0:
            return result
        log("waiting_for_capacity",seconds=min(900,int(delay)))
        time.sleep(min(900,delay))

if __name__=="__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except Pending as e:
        log("pending",reason=str(e))
        sys.exit(2)
    except (Failed,Skip,SyntaxError,ValueError,KeyError,OSError) as e:
        log("stopped",reason=str(e) if isinstance(e,(Failed,Skip,ValueError)) else type(e).__name__)
        sys.exit(1)
    except Exception as e:
        log("paused",reason=type(e).__name__,action="check status before resuming")
        sys.exit(2)

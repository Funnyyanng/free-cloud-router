"""Backend adapters. A Skip is safe only before acceptance or after explicit rejection."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zlib
import gpu_select

class Skip(Exception):
    pass

class Pending(Exception):
    pass

class Failed(Exception):
    pass

def call(argv, timeout=45, source=None):
    try:
        p = subprocess.run(argv, input=source, text=True, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=timeout, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        raise Pending("command unavailable or timed out") from None
    return p.returncode, p.stdout.strip()

def kaggle(*args):
    return call(["kaggle", "-W", *args])

def kg_json(*args):
    try:
        rc, out = kaggle(*args, "--format", "json")
        if not rc:
            return json.loads(out)
    except (ValueError, Pending):
        pass
    raise Skip("Kaggle CLI login, quota or network unavailable")

def kinfo():
    return {x["resource"].lower(): x for x in kg_json("quota")}

def owner():
    name = os.getenv("KAGGLE_USERNAME")
    if not name:
        items = kg_json("kernels", "list", "--mine", "--page-size", "1")
        name = items[0]["ref"].split("/")[0] if items else ""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise Skip("set KAGGLE_USERNAME to your own Kaggle handle")
    return name

def seconds(value):
    if not re.fullmatch(r"\d+(?:\.\d+)?h", str(value)):
        raise Skip("unrecognized quota unit")
    return int(float(value[:-1]) * 3600)

def ssh_args(p):
    host = p["host"]
    if not re.fullmatch(r"[\w][\w.-]*", host):
        raise Skip("invalid SSH alias")
    return ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
            "-oClearAllForwardings=yes", "-oForwardAgent=no", "-oConnectTimeout=8", host]

def preflight(p, job):
    device, n = job["device"], job["seconds"]
    if device not in p["devices"]:
        raise Skip("device mismatch")
    kind = p["kind"]
    if kind == "local":
        return {}
    if kind == "colab":
        return colab_check(p, job)
    if kind == "kaggle":
        q = kinfo()
        if device != "cpu":
            left = seconds(q.get(device, {}).get("remaining"))
            if left < n + 300:
                raise Skip("insufficient accelerator time including 300s reserve")
        return {"owner": owner()}
    if kind == "modelscope":
        if device not in ("cpu","gpu"):
            raise Skip("unsupported notebook device")
        return {}
    if kind == "ssh":
        if device == "tpu":
            raise Skip("TPU unsupported")
        cmd = "command -v python3 && command -v timeout"
        if device == "gpu":
            cmd += " && nvidia-smi -L"
        try:
            rc, out = call(ssh_args(p) + [cmd], 15)
        except Pending:
            raise Skip("host unreachable")
        if rc or (device == "gpu" and "GPU " not in out):
            raise Skip("SSH, python3, timeout or accelerator unavailable")
        return {}
    if kind == "modal":
        if device == "tpu":
            raise Skip("TPU unsupported")
        try:
            import modal
            modal.App.lookup(p["app"], create_if_missing=False)
        except Exception:
            raise Skip("Modal SDK, profile or pre-existing app unavailable")
        return {}
    raise Skip("unknown provider")

def program(code, shard, key, file_output=False, device="cpu"):
    # Pass only one reviewed module and a single shard, never local environment variables.
    blob = base64.b64encode(zlib.compress(json.dumps([code, shard], allow_nan=False).encode())).decode()
    if len(blob) > 90000:
        raise Failed("shard too large; mount a dataset and pass indices")
    return f"""import json,base64,zlib
_src,_shard=json.loads(zlib.decompress(base64.b64decode({blob!r})))
_scope={{"__name__":"cloud_task","CLOUD_DEVICE":{device!r}}}
exec(compile(_src,"task.py","exec"),_scope)
_raw=json.dumps({{"key":{key!r},"value":_scope["run"](_shard)}},allow_nan=False)
if len(_raw)>1000000: raise ValueError("return a smaller JSON summary")
if {file_output!r}:
    with open("router-result.json","w") as _f: _f.write(_raw)
else:
    print("ROUTER_RESULT:"+_raw,flush=True)
"""

def parse_result(raw, key, file_output=False):
    try:
        if not file_output:
            raw = next(line[14:] for line in reversed(raw.splitlines()) if line.startswith("ROUTER_RESULT:"))
        item = json.loads(raw)
        if item["key"] == key:
            return item["value"]
    except (ValueError, KeyError, StopIteration, TypeError):
        pass
    raise Pending("missing or unmatched result; inspect the accepted job")

def submit(p, job, rec, src, save):
    kind = p["kind"]
    n, device = job["seconds"], job["device"]
    if kind == "local":
        # Only reviewed local task.py, never a script supplied by a Drive queue.
        with tempfile.TemporaryDirectory() as tmp:
            script=Path(tmp,"task.py")
            script.write_text(src,encoding="utf-8")
            try:
                proc=subprocess.run([sys.executable,"-I",str(script)],cwd=tmp,
                    env={"PATH":os.defpath,"HOME":tmp,"TMPDIR":tmp},timeout=n,
                    stdin=subprocess.DEVNULL,capture_output=True,text=True,errors="replace")
            except subprocess.TimeoutExpired:
                rec["local_failed"]="timeout"
            else:
                if proc.returncode:
                    rec["local_failed"]="exit "+str(proc.returncode)
                else:
                    rec["local_output"]=next((line for line in reversed(proc.stdout.splitlines())
                        if line.startswith("ROUTER_RESULT:") and len(line)<=1000050),"")
            save()
        return
    if kind == "colab":
        return colab_run(job, rec, src, save)
    if kind == "kaggle":
        meta = dict(id=rec["ref"], title=rec["name"], code_file="task.py",
                    language="python", kernel_type="script", is_private=True,
                    enable_gpu=device=="gpu", enable_tpu=device=="tpu", enable_internet=False,
                    dataset_sources=p.get("datasets", []), competition_sources=[], kernel_sources=[])
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "task.py").write_text(src)
            Path(tmp, "kernel-metadata.json").write_text(json.dumps(meta))
            rc, out = kaggle("kernels","push","-p",tmp,"--timeout",str(n))
        if re.search(r"(?i)(kernel push error:|403|429|400 bad request).*?(exceed.*quota|quota.*(?:exceed|insufficient|exhaust|limit)|no available capacity|too many concurrent|maximum weekly|insufficient quota)",out,re.S):
            raise Skip("Kaggle rejected submission for quota or capacity")
        if rc or "successfully pushed" not in out or rec["ref"] not in out:
            raise Pending("Kaggle submission uncertain; recheck kernel by ID")
        return
    if kind == "modal":
        import modal
        app = modal.App.lookup(p["app"], create_if_missing=False)
        try:
            sb = modal.Sandbox.create("python","-c",src, app=app, name=rec["name"],
                    image=modal.Image.debian_slim(python_version="3.12"),
                    timeout=n, block_network=True, cpu=1.0, memory=2048,
                    gpu="T4" if device=="gpu" else None)
        except modal.exception.ResourceExhaustedError:
            raise Skip("Modal rejected job: resources exhausted")
        rec["ref"] = sb.object_id
        save()
        return
    # Start a bounded remote process only on a pre-existing, authorized host.
    path = ".free-cloud-router/"+rec["name"]
    cmd = ("umask 077; mkdir -p .free-cloud-router && mkdir "+path+" && cd "+path+
           " && cat > task.py && { nohup sh -c 'timeout -k 10 "+str(n)+
           " python3 task.py >out 2>err; echo $? >rc.tmp; mv rc.tmp rc' </dev/null >/dev/null 2>&1 & echo started; }")
    rc, out = call(ssh_args(p)+[cmd], 30, src)
    if rc or "started" not in out:
        raise Pending("SSH submission uncertain")

def collect(p, rec):
    kind = p["kind"]
    if kind == "local":
        if "local_failed" in rec:
            raise Failed("local task "+rec["local_failed"])
        if "local_output" not in rec:
            raise Pending("interrupted local attempt, verify before resolving")
        try:
            return True,parse_result(rec["local_output"],rec["key"])
        except Pending:
            raise Failed("invalid local result") from None
    if kind == "colab":
        if not rec.get("colab_stopped"):
            raise Pending("inspect Colab session " + rec["name"] + " before retrying; execution or cleanup unconfirmed")
        if rec.get("colab_failed"):
            raise Failed("Colab execution failed; session released. Check colab log -s " + rec["name"])
        try:
            return True, parse_result(rec.get("colab_output",""), rec["key"])
        except Pending:
            raise Failed("Colab session ended without a matching result. Inspect colab log -s " + rec["name"]) from None
    if kind == "kaggle":
        rc, out = kaggle("kernels","status",rec["ref"])
        if rc:
            raise Pending("Kaggle status unavailable")
        m = re.search(r'has status ["\x27]?(?:KernelWorkerStatus\.)?(\w+)',out,re.I)
        status = m.group(1).upper() if m else ""
        if status in ("ERROR","CANCELLED","CANCELED","FAILED"):
            raise Failed("Kaggle "+status+"; inspect kernel logs")
        if status in ("QUEUED","PENDING","RUNNING","INITIALIZING","STARTING"):
            return False, None
        if status != "COMPLETE":
            raise Pending("unrecognized Kaggle status")
        with tempfile.TemporaryDirectory() as tmp:
            rc, _ = kaggle("kernels","output",rec["ref"],"-p",tmp,"--file-pattern",r"^router-result\.json$")
            output = Path(tmp,"router-result.json")
            if rc or not output.is_file():
                raise Pending("Kaggle result not ready")
            return True, parse_result(output.read_text(), rec["key"], True)
    if kind == "modal":
        import modal
        sb = (modal.Sandbox.from_id(rec["ref"]) if rec["ref"] else
              modal.Sandbox.from_name(p["app"], rec["name"], include_terminated=True))
        rc = sb.poll()
        if rc is None:
            return False, None
        if rc:
            raise Failed("Modal task exited "+str(rc))
        return True, parse_result(sb.stdout.read(), rec["key"])
    path = ".free-cloud-router/"+rec["name"]
    rc, out = call(ssh_args(p)+["cd "+path+" && { if test -f rc; then cat rc; cat out; else echo running; fi; }"])
    if rc:
        raise Pending("SSH status unavailable")
    if out=="running":
        return False, None
    status, _, text = out.partition("\n")
    if not status.isdigit():
        raise Pending("unknown SSH status")
    if int(status):
        raise Failed("SSH task exited "+status+"; inspect remote err file")
    return True, parse_result(text, rec["key"])

def notebook(src, name, seconds_limit, device):
    """Offline, one-shot handoff. The user launches only the official free instance."""
    code = f"""import json, subprocess, sys
from pathlib import Path
from IPython.display import display, FileLink
_target=Path({name!r}+'.json')
if _target.exists():
    print('已有结果，跳过重复执行')
else:
    _job=subprocess.run([sys.executable,'-c',{src!r}],capture_output=True,text=True,timeout={seconds_limit},check=True)
    _line=next(s[14:] for s in reversed(_job.stdout.splitlines()) if s.startswith('ROUTER_RESULT:'))
    _target.write_text(json.dumps(json.loads(_line),allow_nan=False))
display(FileLink(str(_target)))
"""
    title = f"### ModelScope · {device.upper()} · {name}\n仅在已确认的免费实例中执行一次。下载下方 JSON 结果文件。"
    return {"nbformat":4,"nbformat_minor":5,
            "metadata":{"kernelspec":{"display_name":"Python 3","language":"python","name":"python3"}},
            "cells":[{"cell_type":"markdown","metadata":{},"source":[title],"id":"intro"},
                     {"cell_type":"code","execution_count":None,"metadata":{},"outputs":[],"source":[code],"id":"run"}]}

# The official CLI owns OAuth, session credentials and VM teardown. Never
# forward a local environment, mount Drive or request pay-as-you-go units.
def colab_check(p, job):
    device = job["device"]
    if device not in ("cpu", "gpu"):
        raise Skip("Colab supports CPU or GPU in this pool")
    reserve = p.get("reserve_cu", 5)
    if type(reserve) is not int or reserve < 1:
        raise Skip("invalid Colab CU reserve")
    try:
        response = subprocess.run(["colab", "usage"], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=35)
    except (OSError, subprocess.TimeoutExpired):
        raise Skip("Colab CLI unavailable or timed out") from None
    balance = re.search(r"(?m)^Current balance: (\d+(?:\.\d+)?) compute units\s*$", response.stdout)
    active = re.search(r"(?m)^Active assignments: (\d+)\s*$", response.stdout)
    if response.returncode or not balance or not active:
        raise Skip("cannot verify Colab balance; check colab usage")
    left, sessions = float(balance[1]), int(active[1])
    if sessions:
        raise Skip("Colab session already active, leaving it untouched")
    info = dict(remaining_cu=left, reserve_cu=reserve, active=sessions)
    if device == "gpu":
        info.update(policy=job.get("gpu_policy", "economy"), candidates=gpu_select.rank(job, left-reserve))
        if not info["candidates"]:
            raise Skip("no Colab GPU fits memory, model, time and CU constraints")
    elif left < reserve + (job["seconds"] + 180) / 3600 * 2:
        raise Skip(f"Colab balance {left:g} CU too low including {reserve} CU reserve")
    return info

def colab_run(job, rec, src, save):
    name = rec["name"]
    seconds = job["seconds"]
    args = ["colab", "run", "-s", name, "--timeout", str(seconds + 20)]
    if job["device"] == "gpu":
        model = rec["gpu"]
        if model not in gpu_select.CARDS:
            raise Failed("unrecognized GPU")
        args += ["--gpu", model]
        required = job.get("min_vram_gib", 0)
        if required:
            src = ("import subprocess as _sp\n"
                   "_free=int(_sp.check_output(['nvidia-smi','--query-gpu=memory.free',"
                   "'--format=csv,noheader,nounits'],text=True).splitlines()[0])\n"
                   f"if _free < {required * 1024!r}: raise RuntimeError('Insufficient free GPU memory')\n" + src)
    # Enforce wall time even if the user's task keeps printing.
    payload = ("import subprocess, sys\n"
               f"_job = subprocess.run([sys.executable,'-c',{src!r}],timeout={seconds},stdout=subprocess.PIPE,text=True,check=True)\n"
               "print(_job.stdout, end='', flush=True)\n")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "shard.py")
        path.write_text(payload, encoding="utf-8")
        try:
            done = subprocess.run([*args, str(path)], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, errors="replace",
                                  timeout=seconds + 240)
        except (subprocess.TimeoutExpired, KeyboardInterrupt, OSError):
            _colab_stop(name)
            raise Pending("Colab interrupted; check session " + name) from None
    # Only an explicit pre-allocation refusal is safe to reroute.
    if done.returncode and "Session READY" not in done.stderr and not done.stdout.strip():
        refusal = (r"(?im)^(?:\[colab\] )?(?:quota exceeded|resource_exhausted|no available (?:gpu|runtime)|"
                   r"insufficient compute units|Allocation refused \(precondition failed\)|Backend rejected accelerator ')")
        if re.search(refusal, done.stderr):
            raise Skip("Colab rejected allocation for quota or capacity")
    line = next((s for s in reversed(done.stdout.splitlines()) if s.startswith("ROUTER_RESULT:")), "")
    if line and len(line) <= 1000050:
        rec["colab_output"] = line
    rec["colab_failed"] = bool(done.returncode)
    rec["colab_stopped"] = "[colab] Session terminated." in done.stderr
    save()
    if not rec["colab_stopped"]:
        rec["colab_stopped"] = _colab_stop(name)
        save()
    print(json.dumps(dict(event="colab_exit", name=name, code=done.returncode,
                          stopped=rec["colab_stopped"])), flush=True)

def _colab_stop(name):
    try:
        stopped = subprocess.run(["colab", "stop", "-s", name], capture_output=True,
                                 stdin=subprocess.DEVNULL, text=True, timeout=60)
        return stopped.returncode == 0 and "Session terminated." in stopped.stdout
    except (OSError, subprocess.TimeoutExpired):
        return False

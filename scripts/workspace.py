"""Project-scoped compute placement and optional Drive folder handoff."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile

from cloud import Failed

BUILTIN = Path(__file__).resolve().parent.parent / "assets/task.py"


def project_name(value):
    if not isinstance(value,str) or not re.fullmatch("[a-z][a-z0-9-]{0,47}",value):
        raise Failed("project must be a lowercase slug, 1..48 characters")
    return value


def placement(job, allow_cloud=False):
    """Choose a destination without inspecting data or contacting vendors."""
    device = job["device"]
    estimate = job.get("estimated_seconds")
    if estimate is not None and (type(estimate) not in (int,float) or not 0 < estimate <= 10**9):
        raise Failed("estimated_seconds must be a positive per-shard estimate")
    if type(job.get("local_only",False)) is not bool:
        raise Failed("local_only must be a boolean")
    local_only = job.get("local_only",False)
    if device != "cpu":
        return ("cloud","accelerator") if allow_cloud and not local_only else ("pause","accelerator requires cloud permission")
    if local_only or not allow_cloud:
        return "local","local only"
    if estimate is not None and estimate * len(job["shards"]) > 600:
        return "cloud","estimated CPU time exceeds 600 seconds"
    return "local","small CPU workload or estimate unknown"


def local_provider():
    return {"name":"local-cpu","kind":"local","enabled":True,"devices":["cpu"]}


def portable(job, code):
    if job.get("local_only") is not False:
        raise Failed("Drive handoff requires explicit local_only=false in job.json")
    if code != BUILTIN.read_text(encoding="utf-8") or job["device"]!="cpu":
        raise Failed("Drive supports only the unmodified CPU builtin template")
    project = project_name(job.get("project"))
    version = job.get("version","1")
    if type(version) is not str or not version.strip() or len(version.encode())>100:
        raise Failed("version must be a nonempty string of at most 100 bytes")
    shards = job["shards"]
    if not isinstance(shards,list) or not 1 <= len(shards) <= 256:
        raise Failed("Drive accepts 1..256 shards")
    # Execute only the immutable bundled template, never supplied Python.
    scope={}
    exec(compile(BUILTIN.read_text(encoding="utf-8"),"template","exec"),scope)
    request=dict(schema=1,project=project,version=version,shards=shards)
    raw=json.dumps(request,ensure_ascii=False,allow_nan=False,separators=(",",":"),sort_keys=True).encode()
    if len(raw)>2_000_000:
        raise Failed("Drive request exceeds 2 MB")
    expected=[scope["run"](part) for part in shards]
    return project,hashlib.sha256(raw).hexdigest(),raw,expected


def publish(path, data):
    if path.is_symlink():
        raise Failed("unexpected symlink")
    if path.exists():
        if path.read_bytes()!=data:
            raise Failed("existing file differs")
        return
    if not path.parent.is_dir():
        raise Failed("missing destination directory")
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        # Single atomic publish. Never replace an existing job.
        os.link(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def verify(packet, project, key, expected):
    if not isinstance(packet,dict) or type(packet.get("schema")) is not int or packet.get("schema")!=1 or packet.get("project")!=project or packet.get("id")!=key:
        raise Failed("wrong project, schema or request id")
    rows=packet.get("results")
    if not isinstance(rows,list) or len(rows)!=len(expected):
        raise Failed("incomplete output")
    for actual, want in zip(rows,expected):
        if not isinstance(actual,dict) or set(actual)!=set(want):
            raise Failed("unexpected result structure")
        for field, value in want.items():
            a=actual[field]
            if field=="mean":
                if type(a) not in (int,float) or not math.isclose(a,value,rel_tol=1e-12,abs_tol=1e-12):
                    raise Failed("mean mismatch")
            elif isinstance(a,bool) or a!=value:
                raise Failed("result mismatch")
    return rows


def handoff(root, job, code, receipt=None):
    project,key,raw,expected=portable(job,code)
    folder=root/".handoff"/project
    if (root/".handoff").is_symlink() or folder.is_symlink() or not folder.resolve().is_relative_to(root.resolve()):
        raise Failed("invalid handoff folder")
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    if receipt is None:
        file=folder/(key+".job.json")
        publish(file,raw)
        return dict(event="prepared",file=str(file),destination="CloudJobs/inbox",id=key,project=project)
    if receipt.stat().st_size>2_000_000:
        raise Failed("oversized receipt")
    data=receipt.read_bytes()
    verify(json.loads(data),project,key,expected)
    file=folder/(key+".result.json")
    publish(file,data)
    return dict(event="verified",file=str(file),project=project,id=key,shards=len(expected))


def drive(root, job, code, mounted, execute):
    """Poll/retrieve or submit one portable job via a user-selected synced folder."""
    if not mounted or not mounted.is_absolute() or mounted.name!="CloudJobs" or mounted.is_symlink():
        raise Failed("select the absolute path of the private CloudJobs mount via --drive-root")
    def path(*parts):
        p=mounted
        for part in parts:
            p=p/part
            if p.is_symlink():
                raise Failed("unexpected shortcut in workspace")
        return p
    if not all(path(d).is_dir() for d in ("inbox","projects","failed")):
        raise Failed("CloudJobs mount is unavailable or incomplete")
    project,key,raw,_=portable(job,code)
    output=path("projects",project,"outputs",key+".result.json")
    item=key+".job.json"
    queue=path("inbox",item)
    if output.is_file():
        return handoff(root,job,code,output)
    info=dict(project=project,id=key)
    if path("failed",item).exists():
        raise Failed("rejected request, inspect failed before retrying")
    if path("projects",project,"done",item).exists():
        return dict(info,event="awaiting_output_sync")
    if queue.exists():
        if queue.stat().st_size!=len(raw) or queue.read_bytes()!=raw:
            raise Failed("different content at request path")
        return dict(info,event="queued")
    if not execute:
        return dict(info,event="ready_to_stage")
    # Keep a local receipt before handing off. Renaming in one directory also
    # works on sync filesystems without hard link support.
    handoff(root,job,code)
    with tempfile.NamedTemporaryFile(dir=queue.parent,suffix=".partial",delete=False) as f:
        tmp=Path(f.name)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    try:
        if queue.exists():
            raise Failed("inbox changed, recheck before staging")
        tmp.rename(queue)
    finally:
        tmp.unlink(missing_ok=True)
    return dict(info,event="staged_for_sync")

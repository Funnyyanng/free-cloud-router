"""Offline Colab GPU planning. Estimates are local policy, never billing limits."""
import math

# Model -> planning capacity (GiB), estimated CU/h, conservative admission CU/h.
# Recheck actual free memory on the allocated runtime before loading the task.
CARDS = {"T4": (14, 1.32, 8), "L4": (21, 2.73, 10),
         "A100": (37, 12, 24), "G4": (88, 9, 24)}
STARTUP = 180


def number(x):
    return type(x) in (float, int) and 0 <= x <= 1e9 and math.isfinite(x)


def validate(job):
    keys = {"min_vram_gib", "allowed_gpus", "gpu_policy", "gpu_seconds", "max_gpu_cu", "gpu_profile"}
    if not keys.intersection(job):
        return
    if job["device"] != "gpu":
        raise ValueError("GPU options require device=gpu")
    if job.get("gpu_policy", "economy") not in ("economy", "fast"):
        raise ValueError("gpu_policy must be economy or fast")
    if not number(job.get("min_vram_gib", 0)) or not number(job.get("max_gpu_cu", 1)):
        raise ValueError("min_vram_gib and max_gpu_cu must be finite nonnegative numbers")
    models = job.get("allowed_gpus", list(CARDS))
    if not isinstance(models, list) or not models or any(type(m) != str or m not in CARDS for m in models):
        raise ValueError("allowed_gpus must be a nonempty subset of T4/L4/A100/G4")
    if "gpu_profile" in job:
        profile = job["gpu_profile"]
        if not isinstance(profile,dict) or set(profile)!={"units","ms_per_unit"}:
            raise ValueError("gpu_profile expects units and ms_per_unit")
        units, rates = profile["units"], profile["ms_per_unit"]
        if type(units) is not int or not 1 <= units <= 10**9:
            raise ValueError("units must be a positive integer up to 1e9")
        if not isinstance(rates,dict) or not rates or any(m not in CARDS or not number(v) or not v for m,v in rates.items()):
            raise ValueError("ms_per_unit requires positive per-card measurements")
    times = job.get("gpu_seconds", {})
    if not isinstance(times, dict) or any(m not in CARDS or not number(t) or not t for m,t in times.items()):
        raise ValueError("gpu_seconds requires positive per-card runtime estimates")


def rank(job, available):
    validate(job)
    times = {}
    if "gpu_profile" in job:
        profile = job["gpu_profile"]
        times = {m: ms * profile["units"] / 1000 for m,ms in profile["ms_per_unit"].items()}
    times.update(job.get("gpu_seconds", {}))
    fast = job.get("gpu_policy") == "fast"
    rows = []
    for model, (capacity, rate, ceiling) in CARDS.items():
        if model not in job.get("allowed_gpus", CARDS) or capacity < job.get("min_vram_gib", 0):
            continue
        if "gpu_profile" in job and model not in times:
            continue
        seconds = times.get(model, job["seconds"])
        admission = ceiling * (job["seconds"] + STARTUP) / 3600
        if seconds > job["seconds"] or admission > min(available, job.get("max_gpu_cu", available)):
            continue
        rows.append(dict(gpu=model, seconds=seconds, timed=model in times,
                         estimated_cu=round(rate * (seconds + STARTUP) / 3600, 6),
                         admission_cu=round(admission, 6)))
    # Without comparable timings, never assume high-end cards are faster.
    return sorted(rows, key=lambda r: (r["seconds"] if fast else r["estimated_cu"],
                                       r["estimated_cu"], r["seconds"]))

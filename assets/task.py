def run(shard):
    """Portable, dependency-free builtins. Replace this file for custom Python."""
    import hashlib
    import math
    if not isinstance(shard, dict):
        raise ValueError("expected an object")
    op = shard.get("op")
    if op == "stats" and set(shard) == {"op","values"}:
        values = shard["values"]
        if (not isinstance(values, list) or not 1 <= len(values) <= 10000 or
                any(type(v) not in (int, float) or not abs(v) <= 2**53-1 for v in values)):
            raise ValueError("expected 1..10000 finite numbers in portable range")
        return dict(count=len(values), minimum=min(values), maximum=max(values),
                    mean=math.fsum(values)/len(values))
    if op in ("text","sha256") and set(shard) == {"op","text"} and isinstance(shard["text"], str):
        text = shard["text"]
        raw = text.encode("utf-8")
        if op == "sha256":
            return dict(sha256=hashlib.sha256(raw).hexdigest())
        return dict(characters=len(text), bytes=len(raw), lines=text.count("\n")+1 if text else 0)
    raise ValueError("unknown operation or unexpected fields")

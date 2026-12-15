"""Add every optional config section (with field defaults) to config.toml via Jarvis's own editor."""
import copy

from jarvis import config_editor


def _get(d, parts):
    for p in parts:
        if not isinstance(d, dict) or p not in d:
            return None
        d = d[p]
    return d


def _set(d, parts, value):
    for p in parts[:-1]:
        d = d.setdefault(p, {})
    d[parts[-1]] = value


snap = config_editor.snapshot()
data = copy.deepcopy(snap["data"])
schema = snap["schema"]["sections"]
added, skipped = [], []
for sec in schema:
    parts = sec["parts"]
    cur = _get(data, parts)
    fields = sec.get("fields") or []
    if sec.get("array"):
        # array-of-tables section: ADD ONE equivalent — one element with defaults
        if isinstance(cur, list) and len(cur) > 0:
            skipped.append(sec["path"])
            continue
        el = {f["key"]: f.get("default", "") for f in fields}
        _set(data, parts, [el])
        added.append(sec["path"])
    else:
        if isinstance(cur, dict):
            skipped.append(sec["path"])
            continue
        _set(data, parts, {f["key"]: f.get("default", "") for f in fields})
        added.append(sec["path"])

res = config_editor.save(data)
print("added:", len(added), added)
print("skipped (already present):", len(skipped))
print("save:", res if not isinstance(res, dict) else {k: res[k] for k in list(res)[:4]})
#!/usr/bin/env python3
"""Compare the base and head repo maps.

Produces structure-diff.json with:
  - symbols added / removed / changed (functions, classes)
  - impact.internal: changed symbols, their callers, affected tests
  - impact.external: HTTP routes, env vars, runtime dependencies, external calls
  - mermaid_before / mermaid_after: flowchart of client -> routes -> handlers -> env/external
"""
import argparse
import json
import re
import sys


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def index(m):
    funcs, routes, envs, ext = {}, {}, set(), set()
    for f in m["files"]:
        if f.get("error"):
            continue
        envs |= set(f.get("env_vars", []))
        for fn in f["functions"]:
            key = f"{f['file']}::{fn['name']}"
            funcs[key] = dict(fn, file=f["file"], is_test=f.get("is_test", False))
            envs |= set(fn["env_vars"])
            ext |= set(fn["external_calls"]) if not f.get("is_test") else set()
            for r in fn["routes"]:
                for method in r["methods"]:
                    routes[f"{method} {r['path']}"] = key
    return funcs, routes, envs, ext


def nid(text):
    return re.sub(r"[^A-Za-z0-9]", "_", text)


def mermaid(funcs, routes, status):
    """status maps entity id -> added|removed|changed (absent = unchanged)."""
    lines = ["flowchart LR", "  client([Client])"]
    classes = {"added": [], "removed": [], "changed": []}
    shown_env, shown_ext = set(), set()

    def mark(node_id, ent):
        st = status.get(ent)
        if st:
            classes[st].append(node_id)

    for route, fkey in sorted(routes.items()):
        rid, fid = "r_" + nid(route), "f_" + nid(fkey)
        lines.append(f'  {rid}["{route}"]')
        lines.append(f"  client --> {rid}")
        mark(rid, "route:" + route)
    for fkey, fn in sorted(funcs.items()):
        if fn["is_test"]:
            continue
        fid = "f_" + nid(fkey)
        lines.append(f'  {fid}["{fn["file"]}: {fn["name"]}()"]')
        mark(fid, "func:" + fkey)
        for route, rkey in routes.items():
            if rkey == fkey:
                lines.append(f"  r_{nid(route)} --> {fid}")
        for env in fn["env_vars"]:
            eid = "e_" + nid(env)
            if eid not in shown_env:
                lines.append(f'  {eid}[("env {env}")]')
                mark(eid, "env:" + env)
                shown_env.add(eid)
            lines.append(f"  {fid} -.reads.-> {eid}")
        for call in fn["external_calls"]:
            xid = "x_" + nid(call)
            if xid not in shown_ext:
                lines.append(f'  {xid}{{{{"{call}"}}}}')
                mark(xid, "ext:" + call)
                shown_ext.add(xid)
            lines.append(f"  {fid} --> {xid}")
    lines += [
        "  classDef added fill:#d9f7d9,stroke:#2e7d32,stroke-width:2px",
        "  classDef removed fill:#fbdcdc,stroke:#c62828,stroke-dasharray:5 3",
        "  classDef changed fill:#fff1cc,stroke:#b26a00,stroke-width:2px",
    ]
    for cls, ids in classes.items():
        if ids:
            lines.append(f"  class {','.join(sorted(set(ids)))} {cls}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--head", required=True)
    ap.add_argument("--changed-files", required=True, help="file with one changed path per line")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    base, head = load(args.base), load(args.head)
    bf, br, be, bx = index(base)
    hf, hr, he, hx = index(head)
    with open(args.changed_files, encoding="utf-8") as fh:
        changed_files = [l.strip() for l in fh if l.strip()]

    added = sorted(set(hf) - set(bf))
    removed = sorted(set(bf) - set(hf))
    changed = sorted(k for k in set(hf) & set(bf) if hf[k]["body_hash"] != bf[k]["body_hash"])

    status = {}
    for k in added:
        status["func:" + k] = "added"
    for k in removed:
        status["func:" + k] = "removed"
    for k in changed:
        status["func:" + k] = "changed"
    for r in set(hr) - set(br):
        status["route:" + r] = "added"
    for r in set(br) - set(hr):
        status["route:" + r] = "removed"
    for e in he - be:
        status["env:" + e] = "added"
    for e in be - he:
        status["env:" + e] = "removed"
    for x in hx - bx:
        status["ext:" + x] = "added"
    for x in bx - hx:
        status["ext:" + x] = "removed"

    # internal impact: callers of touched functions (by name) and tests touching them
    touched_names = {k.split("::")[1] for k in added + removed + changed}
    callers = sorted({k for k, fn in hf.items() if touched_names & {c.split(".")[-1] for c in fn["calls"]} and k not in touched_names})
    tests = sorted({fn["file"] for fn in hf.values() if fn["is_test"]} & set(changed_files))

    internal = [f"Added function {k}" for k in added] + [f"Removed function {k}" for k in removed] + \
               [f"Changed function body {k}" for k in changed] + \
               [f"Caller of a touched symbol: {k}" for k in callers if not hf[k]["is_test"]] + \
               [f"Test file changed: {t}" for t in tests]
    external = [f"New HTTP endpoint: {r}" for r in sorted(set(hr) - set(br))] + \
               [f"Removed HTTP endpoint: {r}" for r in sorted(set(br) - set(hr))] + \
               [f"Changed handler behind {r}" for r in sorted(hr) if hr[r] in changed] + \
               [f"New environment variable read: {e}" for e in sorted(he - be)] + \
               [f"Environment variable no longer read: {e}" for e in sorted(be - he)] + \
               [f"New external call: {x}" for x in sorted(hx - bx)] + \
               [f"Removed external call: {x}" for x in sorted(bx - hx)] + \
               [f"Dependency added: {d}" for d in sorted(set(head["dependencies"]) - set(base["dependencies"]))] + \
               [f"Dependency removed: {d}" for d in sorted(set(base["dependencies"]) - set(head["dependencies"]))]

    result = {
        "symbols": {"added": added, "removed": removed, "changed": changed},
        "routes": {"before": sorted(br), "after": sorted(hr)},
        "impact": {"internal": internal, "external": external},
        "mermaid_before": mermaid(bf, br, {k: v for k, v in status.items() if v in ("removed", "changed")}),
        "mermaid_after": mermaid(hf, hr, {k: v for k, v in status.items() if v in ("added", "changed")}),
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    print(f"structure diff: +{len(added)} -{len(removed)} ~{len(changed)} functions; "
          f"{len(internal)} internal / {len(external)} external impacts")
    return 0


if __name__ == "__main__":
    sys.exit(main())

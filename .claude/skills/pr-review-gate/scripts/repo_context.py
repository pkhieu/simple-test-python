#!/usr/bin/env python3
"""Build the repo-understanding layer with up to three backends and compare them.

  ast       : repo_map.py output (signatures, routes, env vars) + structure-diff impact
  repomix   : `repomix --compress` packed source (tree-sitter: signatures kept, bodies removed);
              impact stays the AST one, because Repomix builds no graph
  codegraph : CodeGraph index (tree-sitter + SQLite). Context = `codegraph explore <changed symbols>`;
              impact = `codegraph impact` (transitive callers, routes) + `codegraph affected` (tests)

For each backend that is installed it writes:
  context-<backend>.md   the repo section the LLM reads
  impact-<backend>.json  {"internal": [...], "external": [...]}
and repo-context.json with size, rough token estimate, wall time and impact counts per backend.
A backend that is not installed is reported as unavailable; nothing fails.
"""
import argparse
import json
import os
import shutil
import subprocess  # nosec B404 - runs local CLIs with fixed argument lists
import sys
import time

CG_ENV = {"CODEGRAPH_TELEMETRY": "0", "CODEGRAPH_NO_WATCH": "1", "CODEGRAPH_NO_DAEMON": "1",
          "CODEGRAPH_NO_UPDATE_CHECK": "1"}


def tool(name):
    """Find a CLI on PATH or in REPO_TOOLS_BIN (e.g. a local node_modules/.bin)."""
    extra = os.environ.get("REPO_TOOLS_BIN")
    if extra and os.path.exists(os.path.join(extra, name)):
        return os.path.join(extra, name)
    return shutil.which(name)


def run(cmd, cwd, env_extra=None, timeout=300):
    env = dict(os.environ, **(env_extra or {}))
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env, timeout=timeout)  # nosec B603
    return proc.returncode, proc.stdout, proc.stderr


def load(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def backend_ast(args, sdiff):
    with open(os.path.join(args.out, "repo-map.md"), encoding="utf-8") as fh:
        return fh.read(), sdiff.get("impact", {"internal": [], "external": []}), "repo_map.py (python ast)"


def backend_repomix(args, sdiff):
    exe = tool("repomix")
    if not exe:
        return None
    target = os.path.join(args.out, "repomix.md")
    code, _, err = run([exe, "--compress", "--style", "markdown", "--quiet",
                        "--include", "**/*.py,requirements*.txt",
                        "--ignore", ".claude/**,.pr-review/**,.github/**,.codegraph/**",
                        "-o", target, "."], cwd=args.root)
    if code != 0 or not os.path.exists(target):
        raise RuntimeError(f"repomix failed: {err[-300:]}")
    with open(target, encoding="utf-8") as fh:
        return fh.read(), sdiff.get("impact", {"internal": [], "external": []}), "repomix --compress"


def cg_index(exe, root):
    code, _, err = run([exe, "init", "-y", "--local-only", "."], cwd=root, env_extra=CG_ENV)
    if code != 0:
        code, _, err = run([exe, "index", "."], cwd=root, env_extra=CG_ENV)
    if code != 0:
        raise RuntimeError(f"codegraph index failed in {root}: {err[-300:]}")


def cg_impact(exe, root, name, file_path, depth):
    code, out, _ = run([exe, "impact", name, "-f", file_path, "-d", str(depth), "--json"], cwd=root, env_extra=CG_ENV)
    if code != 0 or not out.strip():
        return []
    data = json.loads(out)
    affected = []
    for d in data.get("definitions", []):
        affected += [a for a in d.get("affected", []) if a.get("name") != name]
    return affected


def backend_codegraph(args, sdiff, ticket):
    exe = tool("codegraph")
    if not exe:
        return None
    cg_index(exe, args.root)
    syms = sdiff.get("symbols", {})
    touched_head = [s for s in syms.get("added", []) + syms.get("changed", []) if not s.startswith("tests/")]
    touched_base = [s for s in syms.get("removed", []) if not s.startswith("tests/")]
    if touched_base and os.path.isdir(args.base_dir):
        cg_index(exe, args.base_dir)

    internal, external, seen = list(sdiff.get("impact", {}).get("internal", [])), [], set()
    routes_hit, funcs_hit, tests_hit = {}, {}, set()
    for root, symbols in ((args.root, touched_head), (args.base_dir, touched_base)):
        for key in symbols:
            file_path, name = key.split("::")
            for a in cg_impact(exe, root, name, file_path, args.depth):
                kind, aname, apath = a.get("kind"), a.get("name"), a.get("filePath", "")
                if kind == "route":
                    routes_hit.setdefault(aname, set()).add(name)
                elif kind in ("function", "method") and (apath.startswith("tests/") or aname.startswith("test_")):
                    tests_hit.add(f"{apath}::{aname}")
                elif kind in ("function", "method", "class"):
                    k = f"{apath}::{aname}"
                    if k not in symbols:
                        funcs_hit.setdefault(k, set()).add(name)
    for k, via in sorted(funcs_hit.items()):
        internal.append(f"Indirectly affected (graph, depth <= {args.depth}): {k} via {', '.join(sorted(via))}")
    changed_src = [p for p in sdiff.get("changed_files", []) if p.endswith(".py") and not p.startswith(("tests/", ".claude/", ".pr-review/"))]
    if changed_src:
        code, out, _ = run([exe, "affected", *changed_src, "--json", "-f", "/tests/**/*.py"], cwd=args.root, env_extra=CG_ENV)
        if code == 0 and out.strip():
            tests_hit |= set(json.loads(out).get("affectedTests", []))
    for t in sorted(tests_hit):
        internal.append(f"Test that depends on the change (graph): {t}")
    external = list(sdiff.get("impact", {}).get("external", []))
    for route, via in sorted(routes_hit.items()):
        line = f"Behaviour behind {route} can change (graph: reached from {', '.join(sorted(via))})"
        if line not in seen:
            external.append(line)
            seen.add(line)

    # Context for the LLM: the changed symbols' blast radius + source (codegraph explore).
    # With no changed source symbol, fall back to a task query on the ticket summary.
    names = sorted({k.split("::")[1] for k in touched_head})
    if names:
        cmd = [exe, "explore", *names, "--max-files", str(args.max_files)]
    else:
        cmd = [exe, "context", ticket.get("summary") or "pull request change", "--format", "markdown", "-n", str(args.max_nodes)]
    code, out, err = run(cmd, cwd=args.root, env_extra=CG_ENV)
    if code != 0:
        raise RuntimeError(f"codegraph {cmd[1]} failed: {err[-300:]}")
    return out, {"internal": internal, "external": external}, f"codegraph {cmd[1]} + impact + affected"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--base-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--backends", default="ast,repomix,codegraph")
    ap.add_argument("--depth", type=int, default=3)
    ap.add_argument("--max-files", type=int, default=8)
    ap.add_argument("--max-nodes", type=int, default=30)
    args = ap.parse_args()
    args.out = os.path.abspath(args.out)

    sdiff = load(os.path.join(args.out, "structure-diff.json"), {})
    with open(os.path.join(args.out, "changed-files.txt"), encoding="utf-8") as fh:
        sdiff["changed_files"] = [l.strip() for l in fh if l.strip()]
    ticket = load(os.path.join(args.out, "ticket.json"), {})

    metrics = {}
    for name in [b.strip() for b in args.backends.split(",") if b.strip()]:
        start = time.monotonic()
        try:
            res = {"ast": lambda: backend_ast(args, sdiff),
                   "repomix": lambda: backend_repomix(args, sdiff),
                   "codegraph": lambda: backend_codegraph(args, sdiff, ticket)}[name]()
        except Exception as exc:  # noqa: BLE001 - report, never break the gate
            metrics[name] = {"available": False, "error": str(exc)[:300]}
            continue
        if res is None:
            metrics[name] = {"available": False, "error": "not installed"}
            continue
        text, impact, how = res
        write(os.path.join(args.out, f"context-{name}.md"), text)
        with open(os.path.join(args.out, f"impact-{name}.json"), "w", encoding="utf-8") as fh:
            json.dump(impact, fh, indent=2)
        metrics[name] = {"available": True, "how": how, "seconds": round(time.monotonic() - start, 2),
                         "chars": len(text), "approx_tokens": round(len(text) / 4),
                         "impact_internal": len(impact["internal"]), "impact_external": len(impact["external"])}
    with open(os.path.join(args.out, "repo-context.json"), "w", encoding="utf-8") as fh:
        json.dump(metrics, fh, indent=2)
    for k, v in metrics.items():
        print(f"repo context {k}: " + (f"{v['chars']} chars (~{v['approx_tokens']} tokens), {v['seconds']}s, "
                                       f"impact {v['impact_internal']} internal / {v['impact_external']} external"
                                       if v["available"] else f"unavailable ({v['error']})"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

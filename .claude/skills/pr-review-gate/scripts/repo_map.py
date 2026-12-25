#!/usr/bin/env python3
"""Build a compact repo map (a light code graph) for Python repositories.

For each .py file: imports, classes, functions with signatures, Flask/FastAPI-style
routes, environment variables read, external calls (subprocess, socket, requests...)
and which module-level names each function references.

Outputs JSON (machine use: structure diff, impact) and Markdown (LLM context).
For non-Python repos use `repomix --compress` or an aider-style tree-sitter map instead.
"""
import argparse
import ast
import fnmatch
import hashlib
import json
import os
import sys

SKIP_DIRS = {".git", ".codegraph", ".venv", "venv", "node_modules", "__pycache__", ".pr-review", ".claude"}
EXTERNAL_MODULES = {"subprocess", "socket", "requests", "urllib", "os.system", "httpx", "boto3", "psycopg2"}


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return None


def env_key(call):
    """Return the env var name for os.environ.get('X') / os.getenv('X') / os.environ['X']."""
    if isinstance(call, ast.Call):
        name = dotted(call.func)
        if name in ("os.environ.get", "os.getenv", "environ.get", "getenv") and call.args:
            arg = call.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                return arg.value
    if isinstance(call, ast.Subscript) and dotted(call.value) in ("os.environ", "environ"):
        sl = call.slice
        if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
            return sl.value
    return None


def signature(fn):
    args = [a.arg for a in fn.args.args]
    if fn.args.vararg:
        args.append("*" + fn.args.vararg.arg)
    if fn.args.kwarg:
        args.append("**" + fn.args.kwarg.arg)
    return f"{fn.name}({', '.join(args)})"


def analyse_function(fn, module_names):
    calls, refs, envs = set(), set(), set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            name = dotted(node.func)
            if name:
                calls.add(name)
        if isinstance(node, ast.Name) and node.id in module_names:
            refs.add(node.id)
        key = env_key(node)
        if key:
            envs.add(key)
    external = sorted(c for c in calls if c.split(".")[0] in {m.split(".")[0] for m in EXTERNAL_MODULES})
    routes = []
    for dec in fn.decorator_list:
        if isinstance(dec, ast.Call) and dotted(dec.func) and dotted(dec.func).endswith((".route", ".get", ".post", ".put", ".delete")):
            path = dec.args[0].value if dec.args and isinstance(dec.args[0], ast.Constant) else "?"
            method = dotted(dec.func).rsplit(".", 1)[1].upper()
            methods = ["GET"] if method == "ROUTE" else [method]
            for kw in dec.keywords:
                if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                    methods = [e.value for e in kw.value.elts if isinstance(e, ast.Constant)]
            routes.append({"path": path, "methods": methods})
    return {
        "name": fn.name,
        "signature": signature(fn),
        "line": fn.lineno,
        "routes": routes,
        "calls": sorted(calls),
        "external_calls": external,
        "module_refs": sorted(refs),
        "env_vars": sorted(envs),
        "body_hash": hashlib.sha1(ast.dump(fn).encode(), usedforsecurity=False).hexdigest()[:12],
    }


def analyse_file(path, rel):
    with open(path, encoding="utf-8") as fh:
        source = fh.read()
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {"file": rel, "error": f"SyntaxError: {exc}"}
    imports, constants, env_by_const, classes, functions = [], [], {}, [], []
    module_names = set()
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name):
                    module_names.add(t.id)
                    constants.append(t.id)
                    for sub in ast.walk(node.value):
                        key = env_key(sub)
                        if key:
                            env_by_const[t.id] = key
    for node in tree.body:
        if isinstance(node, ast.Import):
            imports += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imports += [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.ClassDef):
            methods = [signature(n) for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            classes.append({"name": node.name, "line": node.lineno, "methods": methods})
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            info = analyse_function(node, module_names)
            # env vars reached through module constants (HOST = os.environ.get(...))
            info["env_vars"] = sorted(set(info["env_vars"]) | {env_by_const[r] for r in info["module_refs"] if r in env_by_const})
            functions.append(info)
    return {
        "file": rel,
        "is_test": rel.startswith("tests/") or os.path.basename(rel).startswith("test_"),
        "imports": sorted(set(imports)),
        "constants": constants,
        "env_vars": sorted(set(env_by_const.values())),
        "classes": classes,
        "functions": functions,
    }


def build(root):
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if fnmatch.fnmatch(name, "*.py"):
                path = os.path.join(dirpath, name)
                files.append(analyse_file(path, os.path.relpath(path, root)))
    deps = []
    req = os.path.join(root, "requirements.txt")
    if os.path.exists(req):
        with open(req, encoding="utf-8") as fh:
            deps = [l.strip() for l in fh if l.strip() and not l.startswith("#")]
    return {"root": os.path.abspath(root), "files": files, "dependencies": deps}


def to_markdown(m):
    out = ["# Repo map", "", f"Dependencies: {', '.join(m['dependencies']) or 'none'}", ""]
    for f in m["files"]:
        out.append(f"## {f['file']}{' (test)' if f.get('is_test') else ''}")
        if f.get("error"):
            out.append(f"- parse error: {f['error']}")
            continue
        if f["imports"]:
            out.append(f"- imports: {', '.join(f['imports'])}")
        if f["env_vars"]:
            out.append(f"- env vars: {', '.join(f['env_vars'])}")
        for c in f["classes"]:
            out.append(f"- class {c['name']}: {', '.join(c['methods'])}")
        for fn in f["functions"]:
            route = "; ".join(f"{'/'.join(r['methods'])} {r['path']}" for r in fn["routes"])
            extra = []
            if route:
                extra.append(f"route {route}")
            if fn["env_vars"]:
                extra.append(f"env {', '.join(fn['env_vars'])}")
            if fn["external_calls"]:
                extra.append(f"external {', '.join(fn['external_calls'])}")
            out.append(f"- def {fn['signature']} (L{fn['line']}){' -> ' + ' | '.join(extra) if extra else ''}")
        out.append("")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--json", required=True)
    ap.add_argument("--md")
    args = ap.parse_args()
    m = build(args.root)
    with open(args.json, "w", encoding="utf-8") as fh:
        json.dump(m, fh, indent=2)
    if args.md:
        with open(args.md, "w", encoding="utf-8") as fh:
            fh.write(to_markdown(m))
    print(f"repo map: {len(m['files'])} python files")
    return 0


if __name__ == "__main__":
    sys.exit(main())

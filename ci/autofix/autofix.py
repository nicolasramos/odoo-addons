#!/usr/bin/env python3
"""Apply fixes until the deterministic gate passes.

Phase 1 is deterministic: `pre-commit run --files` on the files in the change, when the
repository has a pre-commit config. Formatters and linters fix what they can.
Phase 2 asks an OpenAI-compatible model for whole-file rewrites of files that are already
in the change, applies them, and keeps a rewrite only when the blocker count goes down.

The script never stages, commits or pushes. The workflow decides that.

Protected paths are never rewritten: the workflow, the gate, the pre-commit config and the
review rules. A fix that weakens a gate is not a fix.

Exit codes:
    0  gate clean after the fixes
    1  gate still failing
    2  environment error
"""
from __future__ import print_function

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

PROTECTED = (
    ".github/", ".ci/", ".pre-commit-config.yaml", ".gga", ".gga-rules.md",
    "gate/", "review/", "autofix/", "ci/gate/", "ci/review/", "ci/autofix/",
)
MAX_FILE_BYTES = 200000


def run(cmd, cwd, timeout=600):
    proc = subprocess.run(cmd, cwd=str(cwd), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=timeout, check=False)
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def gate(root, base_ref, odoo_version, strict_depends=False):
    script = Path(__file__).resolve().parents[1] / "gate" / "odoo_gate.py"
    json_out = root / ".ci-gate.json"
    cmd = [sys.executable, str(script), "--root", str(root), "--odoo-version", str(odoo_version),
           "--json", str(json_out)]
    if base_ref:
        cmd.extend(["--base-ref", base_ref])
    if strict_depends:
        cmd.append("--strict-depends")
    code, out = run(cmd, root)
    data = {}
    if json_out.exists():
        try:
            data = json.loads(json_out.read_text(encoding="utf-8"))
        finally:
            json_out.unlink()
    return code, out, data


def changed_files(root, base_ref):
    cmd = ["git", "-C", str(root), "diff", "--name-only", "--diff-filter=ACMR"]
    if base_ref:
        cmd.append("{0}...HEAD".format(base_ref))
    code, out = run(cmd, root)
    if code == 0 and not out.strip() and base_ref:
        # Working tree changes (local use) when the branch has no new commit.
        code, out = run(["git", "-C", str(root), "diff", "--name-only", "--diff-filter=ACMR", base_ref], root)
    if code != 0:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def is_protected(rel):
    return any(rel == item or rel.startswith(item) for item in PROTECTED)


def run_pre_commit(root, files):
    if not (root / ".pre-commit-config.yaml").exists():
        return False, "no .pre-commit-config.yaml"
    executable = shutil.which("pre-commit")
    if not executable:
        return False, "pre-commit not installed"
    targets = [rel for rel in files if (root / rel).exists() and not is_protected(rel)]
    if not targets:
        return False, "no eligible files"
    code, out = run([executable, "run", "--files"] + targets, root, timeout=900)
    return True, out.strip().splitlines()[-5:] if out.strip() else ""


def ask_model(base_url, api_key, model, findings, files, root, timeout=240):
    payload_files = []
    budget = 120000
    for rel in files[:20]:
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(text) > 40000:
            text = text[:40000] + "\n... truncated ..."
        if budget - len(text) < 0:
            break
        budget -= len(text)
        payload_files.append({"path": rel, "content": text})
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 6000,
        "reasoning_effort": os.environ.get("AUTOFIX_REASONING", "none"),
        "messages": [
            {"role": "system", "content": (
                "You fix findings in an Odoo addon repository. Return ONLY a JSON object: "
                '{"edits":[{"path":"relative/path.py","content":"<complete file content>"}]}. '
                "Rewrite only the files in the user payload, keeping their full content. Do not "
                "add comments, do not weaken checks, do not touch tests to hide a failure. Keep "
                "the public behaviour intact except for the finding you fix. If you cannot fix "
                "it safely, return {\"edits\":[]}."
            )},
            {"role": "user", "content": json.dumps({
                "findings": findings,
                "files": payload_files,
            }, ensure_ascii=False)},
        ],
    }
    request = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer {0}".format(api_key)},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8", "replace"))
    message = data["choices"][0].get("message") or {}
    text = message.get("content") or message.get("reasoning_content") or ""
    text = text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("model did not return JSON")
    return json.loads(text[start:end + 1]).get("edits") or []


def apply_edits(root, edits, allowed):
    root = Path(root).resolve()
    applied = []
    for edit in edits:
        rel = str(edit.get("path") or "").strip()
        content = edit.get("content")
        if rel not in allowed or not isinstance(content, str):
            continue
        if is_protected(rel):
            continue
        target = (root / rel).resolve()
        if root not in target.parents:
            continue
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        applied.append(rel)
    return applied


def main():
    parser = argparse.ArgumentParser(description="Fix until the gate passes")
    parser.add_argument("--root", default=".")
    parser.add_argument("--base-ref", default="")
    parser.add_argument("--odoo-version", type=int, required=True)
    parser.add_argument("--base-url", default=os.environ.get("AUTOFIX_BASE_URL", ""))
    parser.add_argument("--model", default=os.environ.get("AUTOFIX_MODEL", "deepseek-v4.1-flash"))
    parser.add_argument("--api-key-env", default="AUTOFIX_API_KEY")
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--no-pre-commit", action="store_true")
    parser.add_argument("--strict-depends", action="store_true")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    files = changed_files(root, args.base_ref)
    if not files:
        print("autofix: no files in the change")
        return 0

    code, _, data = gate(root, args.base_ref, args.odoo_version, args.strict_depends)
    blocking = [f for f in data.get("findings", []) if f.get("severity") == "BLOCKER"]
    if code == 0:
        print("autofix: gate clean, nothing to do")
        return 0

    if not args.no_pre_commit:
        ran, detail = run_pre_commit(root, files)
        print("autofix: pre-commit {0}: {1}".format("ran" if ran else "skipped", detail))
        code, _, data = gate(root, args.base_ref, args.odoo_version, args.strict_depends)
        blocking = [f for f in data.get("findings", []) if f.get("severity") == "BLOCKER"]
        if code == 0:
            print("autofix: gate clean after pre-commit")
            return 0

    api_key = os.environ.get(args.api_key_env, "")
    if not args.base_url or not api_key:
        print("autofix: no model configured ({0}); deterministic fixes only".format(args.api_key_env))
    else:
        for round_number in range(1, args.rounds + 1):
            if not blocking:
                break
            print("autofix: round {0}, {1} blockers".format(round_number, len(blocking)))
            # A fix may need a file that is not in the diff: the manifest version bump and
            # the CHANGELOG entry are reported against files the change did not touch.
            candidates = list(files)
            for finding in blocking:
                if finding["path"] not in candidates:
                    candidates.append(finding["path"])
            allowed = {rel for rel in candidates if not is_protected(rel)}
            try:
                edits = ask_model(args.base_url, api_key, args.model, blocking[:40], sorted(allowed), root)
            except Exception as exc:
                print("autofix: model error: {0}".format(exc))
                break
            applied = apply_edits(root, edits, allowed)
            print("autofix: applied {0} file(s): {1}".format(len(applied), ", ".join(applied) or "none"))
            if not applied:
                break
            new_code, _, new_data = gate(root, args.base_ref, args.odoo_version, args.strict_depends)
            new_blocking = [f for f in new_data.get("findings", []) if f.get("severity") == "BLOCKER"]
            if len(new_blocking) >= len(blocking):
                print("autofix: the rewrite did not reduce blockers, stopping")
                break
            code, blocking = new_code, new_blocking
            if code == 0:
                print("autofix: gate clean after round {0}".format(round_number))
                return 0

    if code == 0:
        print("autofix: gate clean")
        return 0
    print("autofix: gate still failing with {0} blockers".format(len(blocking)))
    for finding in blocking[:20]:
        print("  {0}:{1} {2} {3}".format(finding["path"], finding["line"], finding["rule"],
                                         finding["message"]))
    return 1


if __name__ == "__main__":
    sys.exit(main())

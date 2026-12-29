#!/usr/bin/env python3
"""Blocking diff review with a GGA-style contract.

The reviewer is an OpenAI-compatible chat endpoint. It returns STATUS: PASSED or
STATUS: FAILED with one finding per line. Anything else is an environment failure:
a review that did not run is never a pass.

Exit codes:
    0  STATUS: PASSED
    1  STATUS: FAILED
    2  ENV-FAIL (no endpoint, no key, API error or unparsable answer)
"""
from __future__ import print_function

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SKIP_SUFFIXES = (".po", ".pot", ".mo", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf",
                 ".woff", ".woff2", ".ttf", ".eot", ".ico", ".zip", ".gz")
MAX_FILE_CHARS = 20000


def run_git(root, args):
    proc = subprocess.run(["git", "-C", str(root)] + args, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace")


def changed_files(root, base_ref):
    out = run_git(root, ["diff", "--name-only", "--diff-filter=ACMR", "{0}...HEAD".format(base_ref)])
    if out is None:
        out = run_git(root, ["diff", "--name-only", "--diff-filter=ACMR", base_ref, "HEAD"])
    if out is None:
        raise SystemExit("review: cannot diff against {0}".format(base_ref))
    return [line.strip() for line in out.splitlines() if line.strip()]


def diff_for(root, base_ref):
    out = run_git(root, ["diff", "--no-color", "--unified=8", "{0}...HEAD".format(base_ref)])
    if out is None:
        out = run_git(root, ["diff", "--no-color", "--unified=8", base_ref, "HEAD"])
    return out or ""


def split_diff(text):
    """Yield (path, chunk) per file, skipping binary and generated content."""
    chunks = []
    current_path = None
    current = []
    for line in text.splitlines(True):
        if line.startswith("diff --git "):
            if current_path and current:
                chunks.append((current_path, "".join(current)))
            current_path = None
            current = [line]
        elif line.startswith("+++ b/"):
            current_path = line[6:].strip()
            current.append(line)
        else:
            current.append(line)
    if current_path and current:
        chunks.append((current_path, "".join(current)))
    return [(path, chunk) for path, chunk in chunks if not path.lower().endswith(SKIP_SUFFIXES)]


def build_prompt(root, base_ref, odoo_version, rules_dir, head_sha):
    rules = []
    base_rules = Path(rules_dir) / "base.md"
    # Not every major has its own rules file (there is no 12, 13 or 15). Use the
    # nearest lower major so a review on those versions does not fail closed for
    # a missing file; the shared rules still apply.
    wanted = odoo_version
    version_rules = Path(rules_dir) / "odoo{0}.md".format(wanted)
    while not version_rules.exists() and wanted > 11:
        wanted -= 1
        version_rules = Path(rules_dir) / "odoo{0}.md".format(wanted)
    for path in (base_rules, version_rules):
        if not path.exists():
            raise SystemExit("review: rules file not found: {0}".format(path))
        rules.append(path.read_text(encoding="utf-8"))
    system = "\n\n".join(rules)

    chunks = split_diff(diff_for(root, base_ref))
    body = []
    total = 0
    for path, chunk in chunks:
        if total >= 60000:
            body.append("... diff truncated, {0} files left out ...".format(len(chunks)))
            break
        if len(chunk) > MAX_FILE_CHARS:
            chunk = chunk[:MAX_FILE_CHARS] + "\n... file diff truncated ...\n"
        body.append(chunk)
        total += len(chunk)

    user = (
        "Repository: {repo}\n"
        "Base: {base}\n"
        "Head SHA: {sha}\n"
        "Odoo major: {version}\n"
        "Changed files: {count}\n\n"
        "Review this diff and answer with the exact STATUS contract.\n\n"
        "<diff>\n{diff}\n</diff>\n"
    ).format(
        repo=os.path.basename(str(root)),
        base=base_ref,
        sha=head_sha,
        version=odoo_version,
        count=len(chunks),
        diff="\n".join(body),
    )
    return system, user


def call_model(base_url, api_key, model, system, user, timeout, retries=2,
               reasoning_effort="none", max_tokens=4000):
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if reasoning_effort and reasoning_effort != "default":
        payload["reasoning_effort"] = reasoning_effort
    payload = json.dumps(payload).encode("utf-8")
    url = base_url.rstrip("/") + "/chat/completions"
    last = None
    for attempt in range(retries):
        request = urllib.request.Request(url, data=payload, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer {0}".format(api_key),
        })
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read().decode("utf-8", "replace"))
            choice = data["choices"][0]
            message = choice.get("message") or {}
            content = message.get("content") or ""
            if not content.strip():
                # Reasoning models can spend the whole budget before writing the answer.
                content = message.get("reasoning_content") or ""
                print("gga: empty content, finish_reason={0}, usage={1}".format(
                    choice.get("finish_reason"), data.get("usage")), flush=True)
            return content
        except urllib.error.HTTPError as exc:
            last = "HTTP {0}: {1}".format(exc.code, exc.read().decode("utf-8", "replace")[:400])
            if exc.code in (429, 500, 502, 503, 504):
                time.sleep(3 * (attempt + 1))
                continue
            raise RuntimeError(last)
        except Exception as exc:  # network, timeout, shape
            last = str(exc)
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(last or "unknown error")


def parse_answer(text):
    clean = text.replace("\r", "")
    match = re.search(r"^STATUS:\s*(PASSED|FAILED)\s*$", clean, re.MULTILINE)
    status = match.group(1) if match else ""
    findings = [line for line in clean.splitlines()
                if re.match(r"^\S+:\d+\s+-\s+\S+", line)]
    return status, findings


def main():
    parser = argparse.ArgumentParser(description="GGA-style blocking diff review")
    parser.add_argument("--root", default=".")
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--odoo-version", type=int, required=True)
    parser.add_argument("--rules-dir", default=str(Path(__file__).resolve().parent / "rules"))
    parser.add_argument("--model", default=os.environ.get("GGA_MODEL", "local-coding"))
    parser.add_argument("--base-url", default=os.environ.get("GGA_BASE_URL", ""))
    parser.add_argument("--api-key-env", default="GGA_API_KEY")
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--reasoning-effort", default=os.environ.get("GGA_REASONING", "none"),
                        help="none, low, medium, high or default")
    parser.add_argument("--max-tokens", type=int, default=int(os.environ.get("GGA_MAX_TOKENS", "4000")))
    parser.add_argument("--report", default="gga-report.md")
    parser.add_argument("--print-prompt", action="store_true")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    head_sha = (run_git(root, ["rev-parse", "HEAD"]) or "").strip()
    system, user = build_prompt(root, args.base_ref, args.odoo_version, args.rules_dir, head_sha)

    if args.print_prompt:
        print("system chars: {0}".format(len(system)))
        print("user chars: {0}".format(len(user)))
        return 0

    api_key = os.environ.get(args.api_key_env, "")
    if not args.base_url or not api_key:
        print("gga: ENV-FAIL, endpoint or {0} missing: the review did not run".format(args.api_key_env))
        print("ENV-FAIL: review could not run")
        return 2

    try:
        answer = call_model(args.base_url, api_key, args.model, system, user, args.timeout,
                            reasoning_effort=args.reasoning_effort, max_tokens=args.max_tokens)
    except Exception as exc:
        print("gga: ENV-FAIL, {0}".format(exc))
        print("ENV-FAIL: review could not run")
        return 2

    status, findings = parse_answer(answer)
    report = Path(args.report)
    report.write_text("# GGA review\n\nSHA: {0}\nModel: {1}\n\n{2}\n".format(
        head_sha, args.model, answer), encoding="utf-8")

    print("gga: model={0} sha={1} status={2}".format(args.model, head_sha[:12], status or "MISSING"))
    for line in findings:
        print(line)

    if status == "PASSED":
        return 0
    if status == "FAILED":
        return 1
    print("gga: ENV-FAIL, the answer has no valid STATUS line")
    print("ENV-FAIL: review answer unparsable")
    return 2


if __name__ == "__main__":
    sys.exit(main())

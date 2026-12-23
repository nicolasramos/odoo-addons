#!/usr/bin/env python3
"""Deterministic gate for Odoo addon repositories.

Checks are version aware: the same repository may be validated against a
different Odoo major by passing --odoo-version.

Exit codes:
    0  no blocking findings
    1  blocking findings
    2  usage or environment error (never a pass)
"""
from __future__ import print_function

import argparse
import ast
import csv
import fnmatch
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SKIP_DIRS = {
    ".git", ".ci", "ci", "node_modules", ".venv", "venv", "__pycache__", "dist",
    "build", ".mypy_cache", ".pytest_cache", "static/description", ".idea",
}

FUNCTIONAL_EXCLUDES = ("tests/", "readme.rst", "changelog.md", "static/description/", "i18n/")

WRITE_SQL = re.compile(r"\b(INSERT|UPDATE|DELETE|ALTER|DROP|TRUNCATE)\b", re.IGNORECASE)

# Modules shipped by Odoo core. A dependency on one of these does not need a
# declaration in the manifest. The list is deliberately broad: DEP001 is a
# heuristic and must not block on a core module that is simply not listed.
CORE_MODULES = {
    "base", "base_setup", "base_import", "bus", "web", "web_tour", "web_editor",
    "mail", "mail_bot", "mail_group", "contacts", "calendar", "resource", "digest",
    "product", "uom", "product_expiry", "sale", "sale_management", "sale_stock",
    "sale_margin", "sale_crm", "sale_project", "sale_timesheet", "sale_purchase",
    "purchase", "purchase_stock", "purchase_requisition",
    "stock", "stock_account", "stock_landed_costs", "stock_picking_batch", "mrp",
    "mrp_byproduct", "mrp_subcontracting", "delivery", "delivery_mrp",
    "account", "account_payment", "account_check_printing", "account_analytic",
    "analytic", "account_asset", "account_budget", "account_consolidation",
    "hr", "hr_contract", "hr_holidays", "hr_expense", "hr_timesheet", "hr_attendance",
    "hr_recruitment", "hr_skills", "hr_org_chart", "hr_maintenance",
    "crm", "crm_iap_enrich", "project", "project_todo", "project_timesheet",
    "portal", "website", "website_sale", "website_form", "website_slides",
    "payment", "payment_transfer", "payment_stripe", "payment_paypal",
    "auth_signup", "auth_ldap", "auth_oauth", "auth_totp", "base_geolocalize",
    "l10n_es", "l10n_generic_coa", "l10n_eu_service", "l10n_multilang",
    "iap", "sms", "google_calendar", "microsoft_calendar", "fetchmail",
    "event", "event_sale", "survey", "fleet", "maintenance", "repair",
    "pos", "point_of_sale", "pos_sale", "pos_restaurant", "lunch",
    "mrp_workorder", "quality", "quality_control", "stock_barcode",
    "test_new_api", "decimal_precision", "date_range", "web_timeline",
}


class Finding(object):
    def __init__(self, path, line, rule, severity, message):
        self.path = path
        self.line = int(line or 0)
        self.rule = rule
        self.severity = severity
        self.message = message

    def as_dict(self):
        return {
            "path": self.path,
            "line": self.line,
            "rule": self.rule,
            "severity": self.severity,
            "message": self.message,
        }

    def render(self):
        return "{0}:{1}: {2} {3} {4}".format(
            self.path, self.line, self.severity, self.rule, self.message
        )


def run_git(root, args):
    try:
        out = subprocess.run(
            ["git", "-C", str(root)] + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if out.returncode != 0:
            return None
        return out.stdout.decode("utf-8", "replace")
    except OSError:
        return None


def changed_files(root, base_ref):
    if not base_ref:
        return None
    out = run_git(root, ["diff", "--name-only", "--diff-filter=ACMR", "{0}...HEAD".format(base_ref)])
    if out is not None and not out.strip():
        # Working tree changes (local use, pre-commit) when the branch has no new commit.
        out = run_git(root, ["diff", "--name-only", "--diff-filter=ACMR", base_ref])
    if out is None:
        out = run_git(root, ["diff", "--name-only", "--diff-filter=ACMR", base_ref, "HEAD"])
    if out is None:
        raise SystemExit("odoo-gate: cannot diff against {0}".format(base_ref))
    return [line.strip() for line in out.splitlines() if line.strip()]


def added_lines(root, base_ref):
    """Map of path -> added line numbers in base...HEAD (unified diff, zero context)."""
    out = run_git(root, ["diff", "-U0", "--no-color", "{0}...HEAD".format(base_ref)])
    if out is None:
        out = run_git(root, ["diff", "-U0", "--no-color", base_ref])
    if out is None:
        return {}
    current = None
    mapping = {}
    hunk = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
    for line in out.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:].strip()
            mapping.setdefault(current, set())
        elif line.startswith("+++ ") and line.strip() == "+++ /dev/null":
            current = None
        elif current and line.startswith("@@"):
            match = hunk.match(line)
            if match:
                start = int(match.group(1))
                count = int(match.group(2) or "1")
                mapping[current].update(range(start, start + count))
    return mapping


def file_is_added(root, base_ref, rel):
    out = run_git(root, ["diff", "--name-status", "{0}...HEAD".format(base_ref)])
    if out is None:
        out = run_git(root, ["diff", "--name-status", base_ref])
    if not out:
        return False
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip() == rel and parts[0].startswith("A"):
            return True
    return False


def base_content(root, base_ref, rel):
    if not base_ref:
        return None
    return run_git(root, ["show", "{0}:{1}".format(base_ref, rel)])


def is_skipped(rel):
    parts = Path(rel).parts
    return any(part in SKIP_DIRS for part in parts)


def module_of(rel):
    parts = Path(rel).parts
    if len(parts) < 2:
        return None
    return parts[0]


def is_functional(rel):
    low = rel.lower()
    return not any(token in low for token in FUNCTIONAL_EXCLUDES)


def load_allowlist(root):
    path = root / ".ci" / "allowlist.txt"
    patterns = []
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                patterns.append(line)
    return patterns


def allowed(rel, patterns):
    return any(fnmatch.fnmatch(rel, pattern) for pattern in patterns)


def call_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def has_interpolation(sql):
    stripped = re.sub(r"%\([^)]+\)s|%s|%%", "", sql)
    return "%" in stripped


def literal_sql(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, has_interpolation(node.value)
    if isinstance(node, ast.BinOp) and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
        return node.left.value, True
    if isinstance(node, ast.JoinedStr):
        text = "".join(
            v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
        )
        return text, True
    return "", False


SECRET_NAME = re.compile(r"(password|passwd|secret|token|api[_-]?key|private[_-]?key)", re.IGNORECASE)


def scan_python(rel, text, odoo_version, allow_patterns):
    findings = []
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [Finding(rel, getattr(exc, "lineno", 0), "PY000", "BLOCKER", "cannot parse Python file")]

    is_test = "/tests/" in "/" + rel or rel.endswith("_test.py")
    is_migration = "/migrations/" in "/" + rel

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                if isinstance(target, ast.Attribute) and call_name(target.value) == "api":
                    if target.attr in ("one", "multi") and odoo_version >= 13:
                        findings.append(
                            Finding(rel, target.lineno, "PY007", "BLOCKER",
                                    "@api.{0} removed since Odoo 13".format(target.attr))
                        )
        if isinstance(node, ast.Call):
            name = call_name(node.func)
            if name in ("eval", "exec"):
                findings.append(Finding(rel, node.lineno, "PY004", "BLOCKER", "{0}() on runtime input".format(name)))
            if name == "system" and isinstance(node.func, ast.Attribute) and call_name(node.func.value) == "os":
                findings.append(Finding(rel, node.lineno, "PY004", "BLOCKER", "os.system() with a shell"))
            if name == "loads" and isinstance(node.func, ast.Attribute) and call_name(node.func.value) == "pickle":
                findings.append(Finding(rel, node.lineno, "PY004", "BLOCKER", "pickle.loads() on untrusted data"))
            if name == "subprocess" or (isinstance(node.func, ast.Attribute) and call_name(node.func.value) == "subprocess"):
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        findings.append(Finding(rel, node.lineno, "PY004", "BLOCKER", "subprocess(shell=True)"))
            if name == "sudo" and not allowed(rel, allow_patterns):
                findings.append(
                    Finding(rel, node.lineno, "PY001", "BLOCKER", "sudo() outside .ci/allowlist.txt")
                )
            if name == "commit" and isinstance(node.func, ast.Attribute) and call_name(node.func.value) in (
                "cr", "_cr", "cursor", "new_cr"
            ):
                findings.append(Finding(rel, node.lineno, "PY002", "BLOCKER", "cursor commit in business code"))
            if name == "execute" and node.args:
                sql, interpolated = literal_sql(node.args[0])
                if sql:
                    upper = sql.upper()
                    if WRITE_SQL.search(upper) and not is_migration:
                        detail = "raw SQL write; use the ORM or a parameterised query with a test"
                        if interpolated:
                            detail += "; string interpolation detected"
                        findings.append(Finding(rel, node.lineno, "PY003", "BLOCKER", detail))
                    elif "SELECT" in upper and interpolated:
                        findings.append(Finding(rel, node.lineno, "PY003", "WARNING", "SQL string interpolation"))
            if name in ("set_trace", "breakpoint") and not is_test:
                findings.append(Finding(rel, node.lineno, "HYG001", "BLOCKER", "debugger left in code"))
            if name == "print" and not is_test:
                findings.append(Finding(rel, node.lineno, "PY006", "WARNING", "print() outside tests; use a logger"))
            if name in ("one", "multi") and isinstance(node.func, ast.Attribute) and call_name(node.func.value) == "api":
                if odoo_version >= 13:
                    findings.append(
                        Finding(rel, node.lineno, "PY007", "BLOCKER", "@api.{0} removed since Odoo 13".format(name))
                    )
            if name == "name_get" and odoo_version >= 18:
                findings.append(
                    Finding(rel, node.lineno, "PY008", "BLOCKER", "name_get() removed; use _compute_display_name")
                )
            elif name == "name_get" and odoo_version == 17:
                findings.append(
                    Finding(rel, node.lineno, "PY008", "WARNING", "name_get() deprecated in Odoo 17")
                )

        if isinstance(node, ast.Assign) and not is_test:
            for target in node.targets:
                if isinstance(target, ast.Name) and SECRET_NAME.search(target.id):
                    value = node.value
                    if isinstance(value, ast.Constant) and isinstance(value.value, str) and len(value.value) >= 8:
                        findings.append(
                            Finding(rel, node.lineno, "PY005", "BLOCKER", "hardcoded credential value")
                        )
    return findings


def scan_xml(rel, text, odoo_version):
    findings = []
    try:
        ET.fromstring(text)
    except ET.ParseError as exc:
        line = getattr(exc, "position", (0, 0))[0]
        return [Finding(rel, line, "XML001", "BLOCKER", "XML is not well formed")]

    if odoo_version >= 17:
        for match in re.finditer(r"\b(attrs|states)\s*=", text):
            line = text.count("\n", 0, match.start()) + 1
            findings.append(
                Finding(rel, line, "XML002", "BLOCKER", "attrs/states removed in Odoo 17; use the field attributes")
            )
    if odoo_version >= 15:
        for match in re.finditer(r"t-raw\s*=", text):
            line = text.count("\n", 0, match.start()) + 1
            findings.append(Finding(rel, line, "XML003", "BLOCKER", "t-raw removed in Odoo 15; use t-out"))
    return findings


def manifest_from_text(text):
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    for node in tree.body:
        value = None
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__manifest__" for t in node.targets
        ):
            value = node.value
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Dict):
            value = node.value
        if value is None:
            continue
        try:
            return ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return None
    return None


def manifest_data(path):
    try:
        return manifest_from_text(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def version_tuple(value):
    parts = []
    for chunk in str(value).split("."):
        try:
            parts.append(int(re.sub(r"\D", "", chunk) or 0))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def check_manifest(root, rel, base_ref, findings):
    module = module_of(rel)
    if not module:
        return None
    manifest = root / module / "__manifest__.py"
    data = manifest_data(manifest) if manifest.exists() else None
    if data is None:
        findings.append(Finding(rel, 0, "MAN005", "BLOCKER", "manifest cannot be parsed"))
        return None

    for key in ("name", "version", "depends", "license"):
        if key not in data:
            findings.append(Finding("{0}/__manifest__.py".format(module), 0, "MAN003", "BLOCKER",
                                    "manifest missing '{0}'".format(key)))

    version = str(data.get("version", ""))
    if not version or "." not in version:
        findings.append(Finding("{0}/__manifest__.py".format(module), 0, "MAN004", "BLOCKER",
                                "invalid manifest version"))
    return data


def check_version_bump(root, module, version, base_ref, findings):
    if not base_ref:
        return
    old_raw = base_content(root, base_ref, "{0}/__manifest__.py".format(module))
    if not old_raw:
        return
    old_data = manifest_from_text(old_raw)
    if not old_data:
        return
    old_version = str(old_data.get("version", ""))
    if version_tuple(version) <= version_tuple(old_version):
        findings.append(
            Finding(
                "{0}/__manifest__.py".format(module), 0, "MAN001", "BLOCKER",
                "functional change without a version bump ({0} -> {1})".format(old_version, version),
            )
        )


def check_changelog(root, module, version, findings):
    changelog = root / module / "CHANGELOG.md"
    if not changelog.exists():
        findings.append(Finding("{0}/CHANGELOG.md".format(module), 0, "MAN002", "WARNING",
                                "module without CHANGELOG.md"))
        return
    text = changelog.read_text(encoding="utf-8", errors="replace")
    major = ".".join(version.split(".")[:3])
    if major and major not in text:
        findings.append(Finding("{0}/CHANGELOG.md".format(module), 0, "MAN002", "BLOCKER",
                                "no CHANGELOG entry for version {0}".format(version)))


def new_models(text):
    models = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return models
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        bases = [call_name(base) for base in node.bases]
        if not any(name in ("Model", "TransientModel", "AbstractModel") for name in bases):
            continue
        values = {}
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                    values[stmt.targets[0].id] = stmt.value.value
        if "_name" in values and "AbstractModel" not in bases:
            models.append((values["_name"], node.lineno))
    return models


def acl_models(module_path):
    found = set()
    for csv_path in module_path.rglob("ir.model.access.csv"):
        try:
            with csv_path.open(encoding="utf-8", errors="replace", newline="") as handle:
                for row in csv.reader(handle):
                    if row and row[0].strip().startswith("access_"):
                        found.add(row[0].strip())
        except OSError:
            continue
    return found


def check_acl(root, rel, text, findings):
    module = module_of(rel)
    if not module:
        return
    for model, line in new_models(text):
        acl_id = "access_" + model.replace(".", "_")
        model_id = "model_" + model.replace(".", "_")
        known = acl_models(root / module)
        if acl_id not in known and not any(model_id in entry for entry in known):
            findings.append(
                Finding(rel, line, "ACL001", "BLOCKER", "new model '{0}' without ir.model.access.csv row".format(model))
            )


def check_depends(root, rel, text, data, strict, findings):
    module = module_of(rel)
    if not module or not data or rel.endswith("__manifest__.py"):
        return
    depends = set(data.get("depends") or [])
    refs = set(re.findall(r"""['"]([a-z][a-z0-9_]*)\.[a-zA-Z0-9_.]+['"]""", text))
    for prefix in refs:
        if prefix == module or prefix in depends or prefix in CORE_MODULES:
            continue
        if re.match(r"^(self|env|model|record|records|object|res|ir|base)$", prefix):
            continue
        severity = "BLOCKER" if strict else "WARNING"
        findings.append(
            Finding(rel, 0, "DEP001", severity,
                    "reference to '{0}' not declared in depends".format(prefix))
        )


def check_migrations(root, module, version, files, base_ref, findings):
    migrations = root / module / "migrations"
    if not migrations.exists():
        return
    expected = ".".join(version.split(".")[:4])
    touched = set()
    for rel in files:
        parts = Path(rel).parts
        if len(parts) >= 3 and parts[0] == module and parts[1] == "migrations":
            if base_ref and not file_is_added(root, base_ref, rel):
                continue
            touched.add(parts[2])
    for name in sorted(touched):
        child = migrations / name
        if not child.is_dir():
            continue
        if expected and not (expected.startswith(name) or name.startswith(expected)):
            findings.append(
                Finding(
                    str(child.relative_to(root)), 0, "MIG001", "BLOCKER",
                    "new migration folder does not match manifest version {0}".format(version),
                )
            )


def main():
    parser = argparse.ArgumentParser(description="Deterministic Odoo addon gate")
    parser.add_argument("--root", default=".")
    parser.add_argument("--odoo-version", type=int, required=True, choices=[11, 12, 13, 14, 15, 16, 17, 18, 19])
    parser.add_argument("--base-ref", default="")
    parser.add_argument("--json", default="")
    parser.add_argument("--strict", action="store_true", help="warnings fail the gate")
    parser.add_argument("--strict-depends", action="store_true", help="undeclared references block")
    parser.add_argument("--all-lines", action="store_true", help="report pre-existing lines too")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    if not root.exists():
        print("odoo-gate: root does not exist: {0}".format(root), file=sys.stderr)
        return 2

    files = changed_files(root, args.base_ref) if args.base_ref else None
    if files is None:
        files = [
            str(path.relative_to(root))
            for path in root.rglob("*")
            if path.is_file() and not is_skipped(str(path.relative_to(root)))
        ]

    allow_patterns = load_allowlist(root)
    findings = []
    manifests = {}

    modules = sorted({module for module in (module_of(rel) for rel in files) if module})
    for module in modules:
        manifest = root / module / "__manifest__.py"
        if not manifest.exists():
            continue
        data = check_manifest(root, "{0}/__manifest__.py".format(module), args.base_ref, findings)
        if not data:
            continue
        version = str(data.get("version", ""))
        manifests[module] = version
        if any(module_of(rel) == module and is_functional(rel) for rel in files):
            check_version_bump(root, module, version, args.base_ref, findings)

    for rel in files:
        if is_skipped(rel):
            continue
        path = root / rel
        if not path.is_file():
            continue
        suffix = path.suffix.lower()

        if suffix == ".py":
            text = path.read_text(encoding="utf-8", errors="replace")
            findings.extend(scan_python(rel, text, args.odoo_version, allow_patterns))
            check_acl(root, rel, text, findings)
            module = module_of(rel)
            data = manifest_data(root / module / "__manifest__.py") if module else None
            check_depends(root, rel, text, data, args.strict_depends, findings)

        elif suffix == ".xml":
            text = path.read_text(encoding="utf-8", errors="replace")
            findings.extend(scan_xml(rel, text, args.odoo_version))
            module = module_of(rel)
            data = manifest_data(root / module / "__manifest__.py") if module else None
            check_depends(root, rel, text, data, args.strict_depends, findings)

        elif suffix in (".bak", ".orig") or path.name.endswith("~"):
            findings.append(Finding(rel, 0, "HYG001", "BLOCKER", "backup file in the change"))

    for module, version in manifests.items():
        if version and is_functional_any(files, module):
            check_changelog(root, module, version, findings)
            check_migrations(root, module, version, files, args.base_ref, findings)

    if args.base_ref and not args.all_lines:
        changed = added_lines(root, args.base_ref)
        findings = [f for f in findings if f.line == 0 or f.line in changed.get(f.path, set())]

    blocking = [f for f in findings if f.severity == "BLOCKER"]
    warnings = [f for f in findings if f.severity != "BLOCKER"]

    for finding in sorted(findings, key=lambda f: (f.path, f.line, f.rule)):
        print(finding.render())

    payload = {
        "odoo_version": args.odoo_version,
        "base_ref": args.base_ref,
        "files": len(files),
        "blocking": len(blocking),
        "warnings": len(warnings),
        "findings": [f.as_dict() for f in findings],
    }
    if args.json:
        Path(args.json).write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print("odoo-gate: {0} blocking, {1} warnings, {2} files".format(len(blocking), len(warnings), len(files)))

    failed = bool(blocking) or (args.strict and bool(warnings))
    return 1 if failed else 0


def is_functional_any(files, module):
    return any(module_of(rel) == module and is_functional(rel) for rel in files)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Wyznacza pliki testowe Pythona (tests/test_*.py) dotknięte zmianami po grafie AST importów."""
from __future__ import annotations

import ast
import os
import re
import sys
from collections import defaultdict, deque
from pathlib import Path

DOCS_RE = re.compile(r"^((docs|\.claude)/.*|.*\.md)$")
GLOBAL_RE = re.compile(r"^(pyproject\.toml|setup\.(py|cfg)|requirements.*\.txt|tests/fake\.py|\.github/workflows/tests\.yml|scripts/affected_tests\.py)$")
RENDER_MODULES = {"piwnica_dashboard.draw", "piwnica_dashboard.scene", "piwnica_dashboard.layout", "piwnica_dashboard.app", "piwnica_dashboard.__main__", "piwnica_dashboard.config", "piwnica_dashboard.mascot"}


def is_full_release_ref(ref: str) -> bool:
    m = re.match(r"^refs/tags/v(\d+)\.(\d+)\.(\d+)$", ref or "")
    if not m:
        return False
    minor, patch = int(m.group(2)), int(m.group(3))
    if patch == 0:
        return minor == 0 or minor % 5 == 0
    return patch % 5 == 0


def mod_name(rel: str) -> str | None:
    if not rel.endswith(".py"):
        return None
    stem = rel[:-3].replace("/", ".")
    if stem.endswith(".__init__"):
        stem = stem[: -len(".__init__")]
    return stem


def extract_imports(src: str, current_mod: str) -> set[str]:
    out: set[str] = set()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return out
    pkg_parts = current_mod.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level > 0:
                prefix = pkg_parts[: max(0, len(pkg_parts) - (node.level - 1))]
                full_base = ".".join(prefix + ([base] if base else []))
            else:
                full_base = base
            if full_base:
                out.add(full_base)
            for alias in node.names:
                if alias.name != "*" and full_base:
                    out.add(f"{full_base}.{alias.name}")
    return out


def analyze(root: Path, changed: list[str], ref: str = "", force_full: bool = False) -> dict:
    changed = sorted({c.strip().lstrip("./") for c in changed if c.strip()})
    if force_full or is_full_release_ref(ref):
        reason = f"pełny test wydania ({ref})" if is_full_release_ref(ref) else "wymuszony pełny przebieg"
        return {"kod": True, "full": True, "render": True, "tests": [], "reason": reason}
    if not changed:
        return {"kod": True, "full": True, "render": True, "tests": [], "reason": "brak listy zmienionych plików"}
    if all(DOCS_RE.match(c) for c in changed):
        return {"kod": False, "full": False, "render": False, "tests": [], "reason": "sama dokumentacja"}

    for c in changed:
        if GLOBAL_RE.match(c):
            return {"kod": True, "full": True, "render": True, "tests": [], "reason": f"zmiana pliku globalnego: {c}"}

    mod_to_file: dict[str, str] = {}
    file_to_mod: dict[str, str] = {}
    for folder in ("piwnica_dashboard", "tests"):
        p = root / folder
        if not p.exists():
            continue
        for f in sorted(p.rglob("*.py")):
            rel = f.relative_to(root).as_posix()
            m = mod_name(rel)
            if m:
                mod_to_file[m] = rel
                file_to_mod[rel] = m

    rev: dict[str, set[str]] = defaultdict(set)
    for rel, m in file_to_mod.items():
        try:
            src = (root / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for imp in extract_imports(src, m):
            parts = imp.split(".")
            for i in range(len(parts), 0, -1):
                cand = ".".join(parts[:i])
                if cand in mod_to_file and mod_to_file[cand] != rel:
                    rev[mod_to_file[cand]].add(rel)
                    break

    affected: set[str] = set()
    q: deque[str] = deque()
    for c in changed:
        if c not in affected:
            affected.add(c)
            q.append(c)
        # Zmiana zasobu w piwnica_dashboard/ (np. mascot.html) -> powiąż z mascot.py lub renderem
        if c == "piwnica_dashboard/mascot.html" and "piwnica_dashboard/mascot.py" in file_to_mod:
            affected.add("piwnica_dashboard/mascot.py")
            q.append("piwnica_dashboard/mascot.py")

    while q:
        cur = q.popleft()
        for parent in rev.get(cur, ()):
            if parent not in affected:
                affected.add(parent)
                q.append(parent)

    all_tests = sorted(f for f in file_to_mod if f.startswith("tests/test_") and f.endswith(".py"))
    selected = [f for f in all_tests if f in affected]
    affected_mods = {file_to_mod[f] for f in affected if f in file_to_mod}
    render = bool(affected_mods & RENDER_MODULES) or any(c.startswith("examples/") for c in changed)

    # Jeśli zmieniono nieznany plik poza dokumentacją i nic nie wybrano -> pełny bieg
    if not selected and not render:
        return {"kod": True, "full": True, "render": True, "tests": [], "reason": "nieprzypisana zmiana -> pełny bieg"}

    return {
        "kod": True,
        "full": False,
        "render": render,
        "tests": selected,
        "reason": f"selektywnie: {len(selected)}/{len(all_tests)} plików testów, render={render}",
    }


def main() -> None:
    args = sys.argv[1:]
    root = Path.cwd()
    env_mode = False
    force_full = False
    ref = os.environ.get("REF", "")
    files: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--root" and i + 1 < len(args):
            root = Path(args[i + 1]).resolve()
            i += 2
        elif args[i] == "--ref" and i + 1 < len(args):
            ref = args[i + 1]
            i += 2
        elif args[i] == "--full":
            force_full = True
            i += 1
        elif args[i] == "--env":
            env_mode = True
            i += 1
        else:
            files.append(args[i])
            i += 1
    if not files and not sys.stdin.isatty():
        files = [line.strip() for line in sys.stdin if line.strip()]

    res = analyze(root, files, ref=ref, force_full=force_full)
    if env_mode:
        print(f"affected_tests: {res['reason']}", file=sys.stderr)
        print(f"kod={'true' if res['kod'] else 'false'}")
        print(f"full={'true' if res['full'] else 'false'}")
        print(f"render={'true' if res['render'] else 'false'}")
        print(f"test_count={len(res['tests'])}")
        print(f"test_files={' '.join(res['tests'])}")
    else:
        import json
        print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

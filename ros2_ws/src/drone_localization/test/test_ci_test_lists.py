# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Pallab Sarkar

"""Fail if a first-party unit test is missing from the CI or harness lists.

Headless tests (no rclpy / px4_msgs / OpenCV, including via a first-party
import) must appear in .github/workflows/ci.yml. Every first-party unit test
must appear in the explicit pytest list in scripts/run-regression.sh.
Ament linter stubs (copyright / flake8 / pep257) are colcon hooks and are
not part of either list.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SRC = REPO / 'ros2_ws' / 'src'
CI_YML = REPO / '.github' / 'workflows' / 'ci.yml'
REG_SH = REPO / 'scripts' / 'run-regression.sh'

AMENT_LINT = frozenset({'test_copyright.py', 'test_flake8.py', 'test_pep257.py'})
IMAGE_ROOTS = frozenset({'rclpy', 'px4_msgs', 'cv2'})
_FILE_RE = re.compile(r'ros2_ws/src/\S+/test/test_\S+\.py')


def _listed(path: Path) -> set[str]:
    return set(_FILE_RE.findall(path.read_text()))


def _discover() -> list[Path]:
    return sorted(
        p for p in SRC.glob('*/test/test_*.py')
        if p.name not in AMENT_LINT
    )


def _rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def _package_root(mod: str) -> Path | None:
    top = mod.split('.')[0]
    for pkg in SRC.iterdir():
        if not pkg.is_dir():
            continue
        inner = pkg / top
        if inner.is_dir() or inner.with_suffix('.py').is_file():
            return pkg
    return None


def _module_file(mod: str, start: Path) -> Path | None:
    if mod in ('__future__',):
        return None
    root = _package_root(mod)
    if root is None:
        # scripts/<name>.py imported after sys.path insert
        candidate = REPO / 'scripts' / (mod.replace('.', '/') + '.py')
        return candidate if candidate.is_file() else None
    parts = mod.split('.')
    base = root
    for i, part in enumerate(parts):
        file = base / part / '__init__.py' if i < len(parts) - 1 else base / (part + '.py')
        pkg = base / part
        if file.is_file():
            if i == len(parts) - 1:
                return file
            base = pkg
            continue
        if pkg.is_dir():
            init = pkg / '__init__.py'
            if i == len(parts) - 1:
                return init if init.is_file() else None
            base = pkg
            continue
        return None
    return None


def _optional_import_try(node: ast.Try) -> bool:
    """True if this try is catching ImportError / ModuleNotFoundError."""
    for handler in node.handlers:
        typ = handler.type
        if typ is None:
            return True
        ids = []
        if isinstance(typ, ast.Name):
            ids = [typ.id]
        elif isinstance(typ, ast.Tuple):
            ids = [e.id for e in typ.elts if isinstance(e, ast.Name)]
        if set(ids) & {'ImportError', 'ModuleNotFoundError', 'Exception', 'BaseException'}:
            return True
    return False


def _add_import(names: set[str], node: ast.AST) -> None:
    if isinstance(node, ast.Import):
        for alias in node.names:
            names.add(alias.name)
    elif isinstance(node, ast.ImportFrom):
        base = node.module or ''
        if not base and node.level:
            return
        # The module listed in "from X import Y" is executed; Y may also be
        # a submodule (from pkg import sub).
        if base:
            names.add(base)
        if node.names and any(a.name == '*' for a in node.names):
            return
        for alias in node.names:
            names.add(f'{base}.{alias.name}' if base else alias.name)


def _imported_modules(path: Path) -> set[str]:
    """Module-level imports only; optional try/ImportError deps are skipped.

    localization_metrics (and similar) import rclpy inside a try/except
    ImportError so unit tests can use the pure-numpy helpers in CI. Nested
    function imports are also ignored: they are not executed at collection.
    """
    tree = ast.parse(path.read_text(), filename=str(path))
    names: set[str] = set()

    def visit(body: list[ast.stmt], skip_optional: bool = False) -> None:
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if not skip_optional:
                    _add_import(names, node)
            elif isinstance(node, ast.Try):
                optional = _optional_import_try(node)
                visit(node.body, skip_optional=skip_optional or optional)
                for handler in node.handlers:
                    visit(handler.body, skip_optional)
                visit(node.orelse, skip_optional)
                visit(node.finalbody, skip_optional)
            elif isinstance(node, ast.If):
                visit(node.body, skip_optional)
                visit(node.orelse, skip_optional)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                visit(node.body, skip_optional)
            elif isinstance(node, ast.ClassDef):
                # Class-body imports still run at import time; methods do not.
                for item in node.body:
                    if isinstance(item, (ast.Import, ast.ImportFrom)):
                        if not skip_optional:
                            _add_import(names, item)
                    elif isinstance(item, ast.Try):
                        visit([item], skip_optional)

    visit(tree.body)
    return names


def needs_dev_image(path: Path) -> bool:
    """True if collecting this test would import rclpy, px4_msgs or cv2."""
    seen: set[Path] = set()
    stack = [path.resolve()]
    while stack:
        cur = stack.pop()
        if cur in seen or not cur.is_file():
            continue
        seen.add(cur)
        try:
            mods = _imported_modules(cur)
        except SyntaxError:
            continue
        roots = {m.split('.')[0] for m in mods}
        if roots & IMAGE_ROOTS:
            return True
        for mod in mods:
            if mod.split('.')[0] in IMAGE_ROOTS:
                continue
            target = _module_file(mod, cur)
            if target is not None:
                stack.append(target.resolve())
    return False


def test_headless_tests_are_in_ci_and_all_tests_are_in_regression():
    ci = _listed(CI_YML)
    reg = _listed(REG_SH)
    discovered = _discover()
    missing_reg = []
    missing_ci = []
    ci_should_be_headless = []
    for path in discovered:
        rel = _rel(path)
        if rel not in reg:
            missing_reg.append(rel)
        headless = not needs_dev_image(path)
        if headless and rel not in ci:
            missing_ci.append(rel)
        if rel in ci and not headless:
            ci_should_be_headless.append(rel)
    missing_files = [p for p in sorted(ci | reg) if not (REPO / p).is_file()]
    assert not missing_files, f'listed test file missing on disk: {missing_files}'
    assert not ci_should_be_headless, (
        'ci.yml lists tests that import rclpy/px4_msgs/cv2 (or a module that '
        f'does): {ci_should_be_headless}'
    )
    assert not missing_ci, (
        'headless test missing from the explicit list in ci.yml: '
        f'{missing_ci}'
    )
    assert not missing_reg, (
        'unit test missing from the explicit list in scripts/run-regression.sh: '
        f'{missing_reg}'
    )

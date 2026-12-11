# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Pallab Sarkar

"""build-workspace.sh px4_msgs stamp must stay fail-closed across reruns.

After a checkout to the pin with a stamp-less install, a second
PX4_MSGS_VERIFY_ONLY run must not record the pin stamp for an install
built from the previous commit (MAS-18 / ODL-124 follow-up).
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / 'scripts' / 'build-workspace.sh'
PIN = '86d8239e962f6939e05c3737784f60c02fa884db'


def _script_with_local_pin(tmp_path: Path, pin_head: str) -> Path:
    """Copy build-workspace.sh with pin swapped and fetch stubbed (local git)."""
    text = SCRIPT.read_text()
    assert PIN in text
    text = text.replace(PIN, pin_head)
    text, n = re.subn(
        r'git -C "\$\{PX4_MSGS_SRC\}" fetch --depth 1 origin "\$\{PX4_MSGS_COMMIT\}"'
        r'\s*\\\s*\n\s*\|\| git -C "\$\{PX4_MSGS_SRC\}" fetch origin "\$\{PX4_MSGS_BRANCH\}"',
        'true  # test: pin commit is local',
        text,
        count=1,
    )
    assert n == 1, 'fetch lines not found for stubbing'
    out = tmp_path / 'build-workspace.sh'
    out.write_text(text)
    out.chmod(out.stat().st_mode | stat.S_IEXEC)
    return out


def _init_repo(src: Path) -> None:
    src.mkdir(parents=True)
    (src / 'README').write_text('init\n')
    subprocess.run(['git', 'init', '-q'], cwd=src, check=True)
    subprocess.run(['git', 'config', 'user.email', 'test@example.com'], cwd=src, check=True)
    subprocess.run(['git', 'config', 'user.name', 'test'], cwd=src, check=True)
    subprocess.run(['git', 'add', 'README'], cwd=src, check=True)
    subprocess.run(['git', 'commit', '-q', '-m', 'init'], cwd=src, check=True)


def _head(src: Path) -> str:
    return subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], cwd=src, text=True).strip()


def _run(script: Path, deps: Path) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.update({
        'ODL_PX4_MSGS_ROOT': str(deps),
        'ODL_PX4_MSGS_HOST_CHECK': '1',
        'PX4_MSGS_VERIFY_ONLY': '1',
    })
    return subprocess.run(
        ['bash', str(script)], env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )


def test_stampless_at_pin_records_stamp(tmp_path):
    """Source already at the pin, stamp-less install: record the stamp (OK)."""
    deps = tmp_path / 'deps'
    src = deps / 'src' / 'px4_msgs'
    _init_repo(src)
    pin_head = _head(src)
    script = _script_with_local_pin(tmp_path, pin_head)

    install = deps / 'install'
    install.mkdir(parents=True)
    (install / 'setup.bash').write_text('# fake\n')

    r = _run(script, deps)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (install / '.px4_msgs_commit').read_text().strip() == pin_head
    assert not (install / '.px4_msgs_needs_rebuild').exists()


def test_checkout_stampless_rerun_keeps_failing(tmp_path):
    """Checkout to pin with stamp-less install: rerun must not stamp (BUG fix)."""
    deps = tmp_path / 'deps'
    src = deps / 'src' / 'px4_msgs'
    _init_repo(src)
    old_head = _head(src)

    (src / 'README').write_text('pin\n')
    subprocess.run(['git', 'add', 'README'], cwd=src, check=True)
    subprocess.run(['git', 'commit', '-q', '-m', 'pin'], cwd=src, check=True)
    pin_head = _head(src)
    subprocess.run(['git', 'checkout', '-q', old_head], cwd=src, check=True)

    script = _script_with_local_pin(tmp_path, pin_head)

    install = deps / 'install'
    install.mkdir(parents=True)
    (install / 'setup.bash').write_text('# fake install built from old commit\n')

    r1 = _run(script, deps)
    assert r1.returncode == 1, (r1.stdout, r1.stderr)
    assert 'Not recording the pin stamp' in r1.stderr
    assert not (install / '.px4_msgs_commit').exists()
    assert (install / '.px4_msgs_needs_rebuild').exists()
    assert _head(src) == pin_head

    # Second run: source already at pin (MOVED=0), marker keeps fail-closed.
    r2 = _run(script, deps)
    assert r2.returncode == 1, (r2.stdout, r2.stderr)
    assert not (install / '.px4_msgs_commit').exists()
    assert (install / '.px4_msgs_needs_rebuild').exists()

#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Pallab Sarkar
"""Check that Docker/dependency pins still resolve upstream (no image build).

Parses pins from docker/Dockerfile.dev, docker/constraints.txt,
requirements-ci.txt, requirements-docs.txt, and (optionally)
scripts/build-workspace.sh. Does not hardcode version strings: values are
always read from those files.

Usage:
  python3 scripts/check_docker_pins.py --list
  python3 scripts/check_docker_pins.py --only images,apt,pip,sources
  python3 scripts/check_docker_pins.py
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

REPO = Path(__file__).resolve().parents[1]
DOCKERFILE = REPO / 'docker' / 'Dockerfile.dev'
CONSTRAINTS = REPO / 'docker' / 'constraints.txt'
REQ_CI = REPO / 'requirements-ci.txt'
REQ_DOCS = REPO / 'requirements-docs.txt'
BUILD_WS = REPO / 'scripts' / 'build-workspace.sh'

CATEGORIES = ('images', 'apt', 'pip', 'sources')
DEFAULT_RETRIES = 3
RETRY_BACKOFF_S = (1.0, 2.0, 4.0)

# Transient / infrastructure failures (retry). Pin-missing is not transient.
_TRANSIENT_HINTS = (
    'timeout',
    'timed out',
    'temporarily unavailable',
    'connection reset',
    'connection refused',
    'network is unreachable',
    'temporary failure',
    'tls handshake',
    'eof',
    'i/o timeout',
    '503',
    '502',
    '504',
    '429',
    'rate limit',
    'could not resolve host',
    'name resolution',
    'no route to host',
    'server misbehaving',
)


@dataclass(frozen=True)
class Pin:
    """One pin discovered by parsing repo files."""

    category: str
    name: str
    value: str
    source: str
    detail: str = ''

    @property
    def label(self) -> str:
        if self.detail:
            return f'{self.name} ({self.detail})'
        return self.name


@dataclass
class CheckResult:
    pin: Pin
    status: str  # OK | FAIL | SKIP
    message: str = ''


@dataclass
class PinSet:
    """All pins parsed from the repo (or fixtures)."""

    images: list[Pin] = field(default_factory=list)
    apt: list[Pin] = field(default_factory=list)
    pip: list[Pin] = field(default_factory=list)
    sources: list[Pin] = field(default_factory=list)
    # Combined resolution checks (requirements + constraints).
    pip_sets: list[Pin] = field(default_factory=list)

    def all_pins(self) -> list[Pin]:
        return [
            *self.images,
            *self.apt,
            *self.pip,
            *self.pip_sets,
            *self.sources,
        ]

    def for_categories(self, cats: Sequence[str]) -> 'PinSet':
        out = PinSet()
        if 'images' in cats:
            out.images = list(self.images)
        if 'apt' in cats:
            out.apt = list(self.apt)
        if 'pip' in cats:
            out.pip = list(self.pip)
            out.pip_sets = list(self.pip_sets)
        if 'sources' in cats:
            out.sources = list(self.sources)
        return out


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


# ---------------------------------------------------------------------------
# Parsing (stdlib only; no network)
# ---------------------------------------------------------------------------

_FROM_RE = re.compile(
    r'^FROM\s+(\S+)',
    re.MULTILINE,
)
_SYNTAX_RE = re.compile(
    r'^#\s*syntax=(\S+)',
    re.MULTILINE,
)
# apt package with exact version pin: name=version (skip unpinned names)
_APT_PIN_RE = re.compile(
    r'(?m)^\s*([a-z0-9][a-z0-9+.~_-]*)=([^\s\\]+)\s*(?:\\)?\s*$',
)
_PIP_QUOTED_RE = re.compile(
    r'''(?x)
    ["']
    ([A-Za-z0-9_.-]+          # distribution name
     (?:\[[^\]]+\])?          # optional extras
     ==
     [^"'\s]+)
    ["']
    ''',
)
_GIT_CLONE_BRANCH_RE = re.compile(
    r'git\s+clone\s+-b\s+(\S+)\s+.*?https://github\.com/(\S+?)(?:\.git)?(?:\s|$)',
)
_MCAP_VERSION_RE = re.compile(r'^ARG\s+MCAP_VERSION=(\S+)\s*$', re.MULTILINE)
_MCAP_SHA_RE = re.compile(r'^ARG\s+MCAP_SHA256=([0-9a-fA-F]+)\s*$', re.MULTILINE)
_PX4_REQ_RE = re.compile(
    r'https://raw\.githubusercontent\.com/PX4/PX4-Autopilot/(\S+?)/Tools/setup/requirements\.txt',
)
_PIP_REQ_LINE_RE = re.compile(
    r'^\s*([A-Za-z0-9_.-]+(?:\[[^\]]+\])?)\s*==\s*([^\s#]+)',
)
_PX4_MSGS_COMMIT_RE = re.compile(
    r'^PX4_MSGS_COMMIT="([0-9a-fA-F]{40})"\s*$',
    re.MULTILINE,
)
_PX4_MSGS_BRANCH_RE = re.compile(
    r'^PX4_MSGS_BRANCH="([^"]+)"\s*$',
    re.MULTILINE,
)


def parse_pip_requirement_file(text: str, source: str, category: str = 'pip') -> list[Pin]:
    """Parse name==version pins from a requirements or constraints file."""
    pins: list[Pin] = []
    for i, line in enumerate(text.splitlines(), start=1):
        raw = line.split('#', 1)[0].strip()
        if not raw or raw.startswith('-'):
            continue
        m = _PIP_REQ_LINE_RE.match(raw)
        if not m:
            continue
        name, ver = m.group(1), m.group(2)
        pins.append(Pin(
            category=category,
            name=f'{name}=={ver}',
            value=f'{name}=={ver}',
            source=f'{source}:{i}',
        ))
    return pins


def parse_dockerfile(text: str, source: str = 'docker/Dockerfile.dev') -> PinSet:
    """Extract image, apt, pip, and source pins from Dockerfile.dev text."""
    ps = PinSet()

    m = _SYNTAX_RE.search(text)
    if m:
        frontend = m.group(1)
        # BuildKit syntax directive is an image reference (e.g. docker/dockerfile:1).
        ps.images.append(Pin(
            category='images',
            name='dockerfile-frontend',
            value=frontend,
            source=source,
            detail='syntax directive',
        ))

    m = _FROM_RE.search(text)
    if m:
        ref = m.group(1)
        ps.images.append(Pin(
            category='images',
            name='base-image',
            value=ref,
            source=source,
            detail='FROM',
        ))

    for m in _APT_PIN_RE.finditer(text):
        pkg, ver = m.group(1), m.group(2)
        # Skip false positives from ENV/ARG-like lines and pip == pins.
        if pkg.upper() == pkg and '_' in pkg:
            continue
        if '==' in ver or ver.startswith('http'):
            continue
        # Only treat as apt when it appears in an apt-get install context:
        # require a nearby apt-get in the preceding 15 lines.
        line_start = text.rfind('\n', 0, m.start()) + 1
        preceding = text[max(0, line_start - 800):line_start]
        if 'apt-get' not in preceding and 'apt-get' not in text[m.start():m.start() + 200]:
            # Look back for apt-get install block
            block = text[max(0, m.start() - 1200):m.start()]
            if 'apt-get install' not in block:
                continue
        ps.apt.append(Pin(
            category='apt',
            name=pkg,
            value=f'{pkg}={ver}',
            source=source,
            detail=ver,
        ))

    seen_pip: set[str] = set()
    for m in _PIP_QUOTED_RE.finditer(text):
        spec = m.group(1)
        if spec in seen_pip:
            continue
        seen_pip.add(spec)
        ps.pip.append(Pin(
            category='pip',
            name=spec,
            value=spec,
            source=source,
            detail='Dockerfile explicit',
        ))

    m = _PX4_REQ_RE.search(text)
    if m:
        tag = m.group(1)
        url = (
            f'https://raw.githubusercontent.com/PX4/PX4-Autopilot/'
            f'{tag}/Tools/setup/requirements.txt'
        )
        ps.sources.append(Pin(
            category='sources',
            name='px4-requirements',
            value=url,
            source=source,
            detail=f'PX4 {tag}',
        ))

    m = _GIT_CLONE_BRANCH_RE.search(text)
    if m:
        tag, repo = m.group(1), m.group(2).rstrip('/')
        ps.sources.append(Pin(
            category='sources',
            name='micro-xrce-dds-agent',
            value=f'https://github.com/{repo}',
            source=source,
            detail=f'tag {tag}',
        ))

    ver_m = _MCAP_VERSION_RE.search(text)
    sha_m = _MCAP_SHA_RE.search(text)
    if ver_m and sha_m:
        version = ver_m.group(1)
        sha = sha_m.group(1).lower()
        url = (
            'https://github.com/foxglove/mcap/releases/download/'
            f'releases%2Fmcap-cli%2Fv{version}/mcap-linux-amd64'
        )
        ps.sources.append(Pin(
            category='sources',
            name='mcap-cli',
            value=url,
            source=source,
            detail=f'v{version} sha256={sha}',
        ))

    return ps


def parse_build_workspace(text: str, source: str = 'scripts/build-workspace.sh') -> list[Pin]:
    """Optional px4_msgs commit pin."""
    commit_m = _PX4_MSGS_COMMIT_RE.search(text)
    branch_m = _PX4_MSGS_BRANCH_RE.search(text)
    if not commit_m:
        return []
    commit = commit_m.group(1)
    branch = branch_m.group(1) if branch_m else 'unknown'
    return [Pin(
        category='sources',
        name='px4_msgs',
        value=commit,
        source=source,
        detail=f'branch {branch}',
    )]


def parse_repo(
    *,
    dockerfile: str | None = None,
    constraints: str | None = None,
    requirements_ci: str | None = None,
    requirements_docs: str | None = None,
    build_workspace: str | None = None,
    include_px4_msgs: bool = True,
) -> PinSet:
    """Parse pins from file contents (or the live repo files when None)."""
    df_text = DOCKERFILE.read_text() if dockerfile is None else dockerfile
    c_text = CONSTRAINTS.read_text() if constraints is None else constraints
    ci_text = REQ_CI.read_text() if requirements_ci is None else requirements_ci
    docs_text = REQ_DOCS.read_text() if requirements_docs is None else requirements_docs

    ps = parse_dockerfile(df_text, _rel(DOCKERFILE) if dockerfile is None else 'Dockerfile')

    for pin in parse_pip_requirement_file(
        c_text, _rel(CONSTRAINTS) if constraints is None else 'constraints.txt',
    ):
        # Prefer Dockerfile explicit form when it already lists the same dist.
        dist = pin.value.split('==', 1)[0].split('[', 1)[0].lower()
        already = any(
            p.value.split('==', 1)[0].split('[', 1)[0].lower() == dist
            and 'Dockerfile' in p.detail
            for p in ps.pip
        )
        if already:
            # Keep constraints pin too when extras differ; skip exact dupes.
            if any(p.value == pin.value for p in ps.pip):
                continue
        ps.pip.append(Pin(
            category='pip',
            name=pin.name,
            value=pin.value,
            source=pin.source,
            detail='constraints',
        ))

    for pin in parse_pip_requirement_file(
        ci_text, _rel(REQ_CI) if requirements_ci is None else 'requirements-ci.txt',
    ):
        ps.pip.append(Pin(
            category='pip',
            name=pin.name,
            value=pin.value,
            source=pin.source,
            detail='requirements-ci',
        ))

    for pin in parse_pip_requirement_file(
        docs_text, _rel(REQ_DOCS) if requirements_docs is None else 'requirements-docs.txt',
    ):
        ps.pip.append(Pin(
            category='pip',
            name=pin.name,
            value=pin.value,
            source=pin.source,
            detail='requirements-docs',
        ))

    # Combined resolution sets (requirements / constraints resolved together).
    ps.pip_sets.append(Pin(
        category='pip',
        name='constraints-together',
        value='constraints-together',
        source=_rel(CONSTRAINTS) if constraints is None else 'constraints.txt',
        detail='combined dry-run',
    ))
    ps.pip_sets.append(Pin(
        category='pip',
        name='requirements-ci+constraints',
        value='requirements-ci+constraints',
        source=_rel(REQ_CI) if requirements_ci is None else 'requirements-ci.txt',
        detail='combined dry-run',
    ))
    ps.pip_sets.append(Pin(
        category='pip',
        name='requirements-docs+constraints',
        value='requirements-docs+constraints',
        source=_rel(REQ_DOCS) if requirements_docs is None else 'requirements-docs.txt',
        detail='combined dry-run',
    ))
    ps.pip_sets.append(Pin(
        category='pip',
        name='px4-requirements+constraints',
        value='px4-requirements+constraints',
        source=_rel(DOCKERFILE) if dockerfile is None else 'Dockerfile',
        detail='combined dry-run',
    ))

    if include_px4_msgs:
        bw = BUILD_WS.read_text() if build_workspace is None else build_workspace
        ps.sources.extend(parse_build_workspace(
            bw, _rel(BUILD_WS) if build_workspace is None else 'build-workspace.sh',
        ))

    return ps


# ---------------------------------------------------------------------------
# Network / docker helpers
# ---------------------------------------------------------------------------

class TransientError(RuntimeError):
    """Network or infrastructure failure worth retrying."""


class PinMissingError(RuntimeError):
    """The pin itself is gone or does not resolve."""


def _looks_transient(text: str) -> bool:
    low = text.lower()
    return any(h in low for h in _TRANSIENT_HINTS)


def retry_call(
    fn: Callable[[], None],
    *,
    retries: int = DEFAULT_RETRIES,
    label: str = 'check',
) -> None:
    """Run fn; retry TransientError; never retry PinMissingError."""
    last: BaseException | None = None
    attempts = max(1, retries)
    for i in range(attempts):
        try:
            fn()
            return
        except PinMissingError:
            raise
        except TransientError as exc:
            last = exc
            if i + 1 >= attempts:
                break
            delay = RETRY_BACKOFF_S[min(i, len(RETRY_BACKOFF_S) - 1)]
            print(f'  retry {i + 1}/{attempts - 1} for {label} after transient error: {exc}',
                  file=sys.stderr)
            time.sleep(delay)
        except subprocess.CalledProcessError as exc:
            out = ((exc.stdout or '') + (exc.stderr or '')).strip()
            if _looks_transient(out) or _looks_transient(str(exc)):
                last = TransientError(out or str(exc))
                if i + 1 >= attempts:
                    break
                delay = RETRY_BACKOFF_S[min(i, len(RETRY_BACKOFF_S) - 1)]
                print(f'  retry {i + 1}/{attempts - 1} for {label} after transient error',
                      file=sys.stderr)
                time.sleep(delay)
                continue
            raise PinMissingError(out or str(exc)) from exc
    raise TransientError(f'{label}: still failing after {attempts} attempts: {last}')


def _run(
    cmd: Sequence[str],
    *,
    input_bytes: bytes | None = None,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(cmd),
            input=input_bytes.decode() if input_bytes is not None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TransientError(f'timed out after {timeout}s: {" ".join(cmd[:6])}...') from exc


def _docker_available() -> bool:
    try:
        r = _run(['docker', 'version'], timeout=30)
        return r.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def check_image(pin: Pin) -> None:
    ref = pin.value
    # Prefer buildx imagetools; fall back to manifest inspect.
    cmds = [
        ['docker', 'buildx', 'imagetools', 'inspect', ref],
        ['docker', 'manifest', 'inspect', ref],
    ]
    errors: list[str] = []

    def attempt() -> None:
        nonlocal errors
        errors = []
        for cmd in cmds:
            r = _run(cmd, timeout=120)
            if r.returncode == 0:
                return
            err = (r.stderr or r.stdout or '').strip()
            errors.append(f'{" ".join(cmd)}: {err}')
            if _looks_transient(err):
                raise TransientError(err)
        joined = ' | '.join(errors)
        low = joined.lower()
        if any(s in low for s in ('not found', 'no such', 'manifest unknown', '404')):
            raise PinMissingError(joined)
        if _looks_transient(joined):
            raise TransientError(joined)
        raise PinMissingError(joined)

    retry_call(attempt, label=pin.label)


def _base_image_ref(pins: PinSet) -> str:
    for p in pins.images:
        if p.name == 'base-image':
            return p.value
    raise PinMissingError('no FROM base image pin found in Dockerfile')


def check_apt_pins(pins: list[Pin], base_image: str) -> dict[str, Exception | None]:
    """Check all apt pins in one container run. Returns spec -> error or None."""
    if not pins:
        return {}

    pkgs = ' '.join(shlex.quote(p.value) for p in pins)
    # Same Gazebo OSRF + ROS 2 apt sources as docker/Dockerfile.dev (no bind mounts).
    script = f"""
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates curl gnupg lsb-release >/dev/null
curl -sSL https://packages.osrfoundation.org/gazebo.gpg \\
  -o /usr/share/keyrings/pkgs-osrf-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/pkgs-osrf-archive-keyring.gpg] \\
http://packages.osrfoundation.org/gazebo/ubuntu-stable $(lsb_release -cs) main" \\
  > /etc/apt/sources.list.d/gazebo-stable.list
curl -sSL https://raw.githubusercontent.com/ros/rosdistro/master/ros.key \\
  -o /usr/share/keyrings/ros-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/ros-archive-keyring.gpg] \\
http://packages.ros.org/ros2/ubuntu $(lsb_release -cs) main" \\
  > /etc/apt/sources.list.d/ros2.list
apt-get update -qq
ec=0
for spec in {pkgs}; do
  pkg="${{spec%%=*}}"
  if ! apt-cache policy "$pkg" | grep -F "Candidate:" >/dev/null; then
    echo "APT_FAIL $spec no candidate"
    ec=1
    continue
  fi
  if apt-get install --dry-run -y --no-install-recommends "$spec" >/tmp/apt-dry.txt 2>/tmp/apt-dry.err; then
    echo "APT_OK $spec"
  else
    echo "APT_FAIL $spec $(tr '\\n' ' ' < /tmp/apt-dry.err | head -c 400)"
    ec=1
  fi
done
exit "$ec"
"""

    results: dict[str, Exception | None] = {}

    def attempt() -> None:
        r = _run(
            ['docker', 'run', '--rm', base_image, 'bash', '-c', script],
            timeout=600,
        )
        out = (r.stdout or '') + (r.stderr or '')
        if _looks_transient(out) and 'APT_OK' not in out and 'APT_FAIL' not in out:
            raise TransientError(out.strip() or f'exit {r.returncode}')
        seen: set[str] = set()
        for line in out.splitlines():
            if line.startswith('APT_OK '):
                spec = line[len('APT_OK '):].strip()
                results[spec] = None
                seen.add(spec)
            elif line.startswith('APT_FAIL '):
                rest = line[len('APT_FAIL '):].strip()
                spec, _, msg = rest.partition(' ')
                results[spec] = PinMissingError(msg or 'apt pin not installable')
                seen.add(spec)
        missing = [p.value for p in pins if p.value not in seen]
        if missing:
            if _looks_transient(out):
                raise TransientError(out.strip() or f'exit {r.returncode}')
            for spec in missing:
                results[spec] = PinMissingError(out.strip() or f'exit {r.returncode}')

    retry_call(attempt, label='apt')
    return results


def _pip_image() -> str:
    # Python 3.12 matches Ubuntu 24.04. Using the official slim image keeps the
    # pip check independent of apt-repo setup and avoids installing pip tooling
    # into the heavy base image solely for resolution probes.
    return os.environ.get('ODL_PIP_CHECK_IMAGE', 'python:3.12-bookworm')


def _b64_file(name: str, text: str) -> str:
    """Emit bash that writes base64-decoded text to /tmp/pins/<name>."""
    b64 = base64.b64encode(text.encode()).decode('ascii')
    return f'echo "{b64}" | base64 -d > /tmp/pins/{shlex.quote(name)}\n'


def check_pip_pins(
    pins: list[Pin],
    set_pins: list[Pin],
    *,
    constraints_text: str,
    requirements_ci_text: str,
    requirements_docs_text: str,
    px4_requirements_url: str | None = None,
) -> dict[str, Exception | None]:
    """Resolve pip pins inside a Python 3.12 container (no repo bind mounts)."""
    results: dict[str, Exception | None] = {}
    if not pins and not set_pins:
        return results

    specs: list[str] = []
    seen: set[str] = set()
    for p in pins:
        if p.value in seen:
            continue
        seen.add(p.value)
        specs.append(p.value)

    set_pins_run = list(set_pins)
    want_px4 = any(p.name == 'px4-requirements+constraints' for p in set_pins_run)
    px4_text = ''
    if want_px4:
        if not px4_requirements_url:
            results['px4-requirements+constraints'] = PinMissingError(
                'no PX4 requirements URL parsed from Dockerfile',
            )
            set_pins_run = [
                p for p in set_pins_run if p.name != 'px4-requirements+constraints'
            ]
        else:
            try:
                def _download_px4() -> None:
                    nonlocal px4_text
                    data = _http_get(px4_requirements_url)
                    if not data.strip():
                        raise PinMissingError('empty PX4 requirements.txt')
                    px4_text = data.decode()

                retry_call(_download_px4, label='px4-requirements download')
            except (PinMissingError, TransientError) as exc:
                results['px4-requirements+constraints'] = exc
                set_pins_run = [
                    p for p in set_pins_run if p.name != 'px4-requirements+constraints'
                ]

    write_files = (
        'mkdir -p /tmp/pins /tmp/dl\n'
        + _b64_file('constraints.txt', constraints_text)
        + _b64_file('requirements-ci.txt', requirements_ci_text)
        + _b64_file('requirements-docs.txt', requirements_docs_text)
    )
    if px4_text:
        write_files += _b64_file('px4-requirements.txt', px4_text)

    if not pins and not set_pins_run:
        # Only the PX4 combined set was requested and its download failed.
        return results

    spec_lines = '\n'.join(specs)
    check_sets = ' '.join(shlex.quote(p.name) for p in set_pins_run)

    script = write_files + """
set -euo pipefail
export PIP_DISABLE_PIP_VERSION_CHECK=1
python -m pip install -q --upgrade pip
ec=0
while IFS= read -r spec; do
  [ -z "$spec" ] && continue
  echo "PIP_TRY $spec" >&2
  # dry-run --no-deps: metadata only (avoids multi-hundred-MB nvidia wheels).
  if python -m pip install --dry-run --no-deps --ignore-installed \\
        "$spec" >/tmp/pip.out 2>/tmp/pip.err; then
    echo "PIP_OK $spec"
  else
    echo "PIP_FAIL $spec $(tr '\\n' ' ' < /tmp/pip.err | head -c 400)"
    ec=1
  fi
done <<'SPECS'
""" + spec_lines + """
SPECS

for setname in """ + check_sets + """; do
  echo "PIP_TRY $setname" >&2
  case "$setname" in
    constraints-together)
      if python -m pip install --dry-run --ignore-installed \\
            -c /tmp/pins/constraints.txt -r /tmp/pins/constraints.txt \\
            >/tmp/pip.out 2>/tmp/pip.err; then
        echo "PIP_OK $setname"
      else
        echo "PIP_FAIL $setname $(tr '\\n' ' ' < /tmp/pip.err | head -c 400)"
        ec=1
      fi
      continue
      ;;
    requirements-ci+constraints)
      req=/tmp/pins/requirements-ci.txt
      ;;
    requirements-docs+constraints)
      req=/tmp/pins/requirements-docs.txt
      ;;
    px4-requirements+constraints)
      req=/tmp/pins/px4-requirements.txt
      ;;
    *)
      echo "PIP_FAIL $setname unknown set"
      ec=1
      continue
      ;;
  esac
  if python -m pip install --dry-run --ignore-installed \
        -c /tmp/pins/constraints.txt -r "$req" >/tmp/pip.out 2>/tmp/pip.err; then
    echo "PIP_OK $setname"
  else
    echo "PIP_FAIL $setname $(tr '\\n' ' ' < /tmp/pip.err | head -c 400)"
    ec=1
  fi
done
exit "$ec"
"""

    keys = list(specs) + [p.name for p in set_pins_run]

    def attempt() -> None:
        name = f'odl-pincheck-pip-{os.getpid()}-{int(time.time())}'
        try:
            r = _run(
                [
                    'docker', 'run', '--name', name, '--rm',
                    _pip_image(), 'bash', '-c', script,
                ],
                timeout=600,
            )
        except TransientError:
            subprocess.run(
                ['docker', 'rm', '-f', name],
                capture_output=True, check=False,
            )
            raise
        out = (r.stdout or '') + (r.stderr or '')
        if _looks_transient(out) and 'PIP_OK' not in out and 'PIP_FAIL' not in out:
            raise TransientError(out.strip() or f'exit {r.returncode}')
        found: set[str] = set()
        for line in out.splitlines():
            if line.startswith('PIP_OK '):
                key = line[len('PIP_OK '):].strip()
                results[key] = None
                found.add(key)
            elif line.startswith('PIP_FAIL '):
                rest = line[len('PIP_FAIL '):].strip()
                key, _, msg = rest.partition(' ')
                results[key] = PinMissingError(msg or 'pip pin not resolvable')
                found.add(key)
        missing = [k for k in keys if k not in found]
        if missing:
            if _looks_transient(out):
                raise TransientError(out.strip() or f'exit {r.returncode}')
            for k in missing:
                results[k] = PinMissingError(out.strip() or f'exit {r.returncode}')

    retry_call(attempt, label='pip')
    return results


def _http_get(url: str, *, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, method='GET', headers={'User-Agent': 'opendronelab-pin-check'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, 'status', 200) and resp.status >= 400:
                raise PinMissingError(f'HTTP {resp.status} for {url}')
            return resp.read()
    except PinMissingError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            raise PinMissingError(f'HTTP {exc.code} for {url}') from exc
        if exc.code in (429, 500, 502, 503, 504) or _looks_transient(str(exc)):
            raise TransientError(f'HTTP {exc.code} for {url}') from exc
        raise PinMissingError(f'HTTP {exc.code} for {url}') from exc
    except urllib.error.URLError as exc:
        if _looks_transient(str(exc.reason) if exc.reason else str(exc)):
            raise TransientError(str(exc)) from exc
        raise TransientError(str(exc)) from exc


def check_source(pin: Pin) -> None:
    if pin.name == 'px4-requirements':
        def attempt() -> None:
            data = _http_get(pin.value)
            if not data.strip():
                raise PinMissingError('empty PX4 requirements.txt')
        retry_call(attempt, label=pin.label)
        return

    if pin.name == 'mcap-cli':
        # detail: v0.4.0 sha256=deadbeef...
        m = re.search(r'sha256=([0-9a-fA-F]+)', pin.detail)
        if not m:
            raise PinMissingError('mcap pin missing sha256 in detail')
        expected = m.group(1).lower()

        def attempt() -> None:
            data = _http_get(pin.value)
            got = hashlib.sha256(data).hexdigest()
            if got != expected:
                raise PinMissingError(
                    f'sha256 mismatch: expected {expected}, got {got}'
                )
        retry_call(attempt, label=pin.label)
        return

    if pin.name == 'micro-xrce-dds-agent':
        tag_m = re.search(r'tag\s+(\S+)', pin.detail)
        if not tag_m:
            raise PinMissingError('missing tag in micro-xrce pin detail')
        tag = tag_m.group(1)
        url = pin.value

        def attempt() -> None:
            r = _run(
                ['git', 'ls-remote', '--tags', url, f'refs/tags/{tag}'],
                timeout=120,
            )
            if r.returncode != 0:
                err = (r.stderr or r.stdout or '').strip()
                if _looks_transient(err):
                    raise TransientError(err)
                raise PinMissingError(err or f'git ls-remote failed for {tag}')
            if tag not in (r.stdout or ''):
                # Some repos only show peeled tags; try without refs/tags filter noise
                if not (r.stdout or '').strip():
                    raise PinMissingError(f'tag {tag} not found at {url}')
        retry_call(attempt, label=pin.label)
        return

    if pin.name == 'px4_msgs':
        commit = pin.value
        repo = 'https://github.com/PX4/px4_msgs.git'

        def attempt() -> None:
            r = _run(['git', 'ls-remote', repo, commit], timeout=120)
            if r.returncode != 0:
                err = (r.stderr or r.stdout or '').strip()
                if _looks_transient(err):
                    raise TransientError(err)
                raise PinMissingError(err or 'git ls-remote failed')
            if commit not in (r.stdout or ''):
                # Commit may not be advertised as a ref tip; fall back to GitHub API.
                api = f'https://api.github.com/repos/PX4/px4_msgs/commits/{commit}'
                try:
                    _http_get(api)
                except PinMissingError:
                    raise PinMissingError(
                        f'commit {commit} not found in PX4/px4_msgs'
                    ) from None
        retry_call(attempt, label=pin.label)
        return

    raise PinMissingError(f'unknown source pin {pin.name}')


# ---------------------------------------------------------------------------
# Runner / CLI
# ---------------------------------------------------------------------------

def list_pins(ps: PinSet) -> None:
    rows = ps.all_pins()
    if not rows:
        print('No pins parsed.')
        return
    name_w = max(len(p.label) for p in rows)
    cat_w = max(len(p.category) for p in rows)
    print(f'{"CATEGORY":<{cat_w}}  {"PIN":<{name_w}}  VALUE  (source)')
    print(f'{("-" * cat_w)}  {("-" * name_w)}  -----')
    for p in rows:
        print(f'{p.category:<{cat_w}}  {p.label:<{name_w}}  {p.value}  ({p.source})')
    print(f'\n{len(rows)} pin(s) parsed.')


def run_checks(ps: PinSet, *, categories: Sequence[str]) -> list[CheckResult]:
    results: list[CheckResult] = []
    need_docker = any(c in categories for c in ('images', 'apt', 'pip'))
    docker_ok = _docker_available() if need_docker else True
    if need_docker and not docker_ok:
        for p in ps.all_pins():
            if p.category in ('images', 'apt', 'pip') or (
                p.category == 'pip'  # pip_sets share category
            ):
                results.append(CheckResult(p, 'FAIL', 'docker not available'))
        # Still try sources without docker.
        if 'sources' in categories:
            for p in ps.sources:
                try:
                    check_source(p)
                    results.append(CheckResult(p, 'OK'))
                except (PinMissingError, TransientError) as exc:
                    results.append(CheckResult(p, 'FAIL', str(exc)))
        return results

    if 'images' in categories:
        for p in ps.images:
            try:
                check_image(p)
                results.append(CheckResult(p, 'OK'))
            except (PinMissingError, TransientError) as exc:
                results.append(CheckResult(p, 'FAIL', str(exc)))

    if 'apt' in categories and ps.apt:
        try:
            base = _base_image_ref(ps if ps.images else parse_repo())
            apt_results = check_apt_pins(ps.apt, base)
            for p in ps.apt:
                err = apt_results.get(p.value)
                if err is None:
                    results.append(CheckResult(p, 'OK'))
                else:
                    results.append(CheckResult(p, 'FAIL', str(err)))
        except (PinMissingError, TransientError) as exc:
            for p in ps.apt:
                results.append(CheckResult(p, 'FAIL', str(exc)))

    if 'pip' in categories:
        try:
            px4_url = next(
                (p.value for p in ps.sources if p.name == 'px4-requirements'),
                None,
            )
            if px4_url is None and any(
                p.name == 'px4-requirements+constraints' for p in ps.pip_sets
            ):
                # Sources may have been filtered out by --only pip; re-parse URL.
                px4_url = next(
                    (
                        p.value
                        for p in parse_repo(include_px4_msgs=False).sources
                        if p.name == 'px4-requirements'
                    ),
                    None,
                )
            pip_results = check_pip_pins(
                ps.pip,
                ps.pip_sets,
                constraints_text=CONSTRAINTS.read_text(),
                requirements_ci_text=REQ_CI.read_text(),
                requirements_docs_text=REQ_DOCS.read_text(),
                px4_requirements_url=px4_url,
            )
            for p in ps.pip:
                err = pip_results.get(p.value)
                results.append(CheckResult(p, 'OK' if err is None else 'FAIL',
                                           '' if err is None else str(err)))
            for p in ps.pip_sets:
                err = pip_results.get(p.name)
                results.append(CheckResult(p, 'OK' if err is None else 'FAIL',
                                           '' if err is None else str(err)))
        except (PinMissingError, TransientError) as exc:
            for p in [*ps.pip, *ps.pip_sets]:
                results.append(CheckResult(p, 'FAIL', str(exc)))

    if 'sources' in categories:
        for p in ps.sources:
            try:
                check_source(p)
                results.append(CheckResult(p, 'OK'))
            except (PinMissingError, TransientError) as exc:
                kind = 'transient' if isinstance(exc, TransientError) else 'missing'
                results.append(CheckResult(p, 'FAIL', f'{kind}: {exc}'))

    return results


def print_summary(results: list[CheckResult]) -> int:
    if not results:
        print('No checks run.')
        return 0
    name_w = max(len(r.pin.label) for r in results)
    cat_w = max(len(r.pin.category) for r in results)
    print()
    print(f'{"CATEGORY":<{cat_w}}  {"PIN":<{name_w}}  STATUS  DETAIL')
    print(f'{("-" * cat_w)}  {("-" * name_w)}  ------  ------')
    fails = 0
    for r in results:
        detail = (r.message or '').replace('\n', ' ')
        if len(detail) > 120:
            detail = detail[:117] + '...'
        print(f'{r.pin.category:<{cat_w}}  {r.pin.label:<{name_w}}  {r.status:<6}  {detail}')
        if r.status == 'FAIL':
            fails += 1
    print()
    ok = sum(1 for r in results if r.status == 'OK')
    print(f'Summary: {ok} OK, {fails} FAIL, {len(results)} total')
    return 1 if fails else 0


def parse_only(value: str) -> list[str]:
    parts = [p.strip() for p in value.split(',') if p.strip()]
    unknown = [p for p in parts if p not in CATEGORIES]
    if unknown:
        raise argparse.ArgumentTypeError(
            f'unknown categories {unknown}; choose from {", ".join(CATEGORIES)}'
        )
    return parts


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--list',
        action='store_true',
        help='Print parsed pins and exit (no network)',
    )
    parser.add_argument(
        '--only',
        type=parse_only,
        default=list(CATEGORIES),
        help=f'Comma-separated subset of: {",".join(CATEGORIES)}',
    )
    parser.add_argument(
        '--no-px4-msgs',
        action='store_true',
        help='Skip the optional px4_msgs commit check',
    )
    args = parser.parse_args(argv)

    ps = parse_repo(include_px4_msgs=not args.no_px4_msgs)
    # When --only apt without images, still need base image for docker run.
    selected = ps.for_categories(args.only)
    if 'apt' in args.only and not selected.images:
        selected.images = list(ps.images) if ps.images else parse_repo().images

    if args.list:
        list_pins(selected)
        return 0

    results = run_checks(selected, categories=args.only)
    return print_summary(results)


if __name__ == '__main__':
    sys.exit(main())

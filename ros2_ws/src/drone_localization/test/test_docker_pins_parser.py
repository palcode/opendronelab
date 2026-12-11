# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Pallab Sarkar

"""Offline tests for scripts/check_docker_pins.py parsing (no network)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / 'scripts' / 'check_docker_pins.py'


def _load():
    name = 'check_docker_pins'
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclasses need the module present in sys.modules during exec.
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_parse_repo_reads_live_pins_without_hardcoded_versions():
    mod = _load()
    ps = mod.parse_repo()

    assert any(p.name == 'base-image' and '@sha256:' in p.value for p in ps.images)
    assert any(p.name == 'dockerfile-frontend' for p in ps.images)
    assert any(p.name == 'gz-harmonic' and '=' in p.value for p in ps.apt)
    assert any('numpy==' in p.value for p in ps.pip)
    assert any('onnxruntime-gpu[cuda,cudnn]==' in p.value for p in ps.pip)
    assert any(p.name == 'mcap-cli' and 'sha256=' in p.detail for p in ps.sources)
    assert any(p.name == 'micro-xrce-dds-agent' for p in ps.sources)
    assert any(p.name == 'px4-requirements' for p in ps.sources)
    assert any(p.name == 'px4_msgs' and len(p.value) == 40 for p in ps.sources)
    assert [p.name for p in ps.pip_sets] == [
        'constraints-together',
        'requirements-ci+constraints',
        'requirements-docs+constraints',
        'px4-requirements+constraints',
    ]

    # Versions must come from the files, not from literals in the checker.
    df = (REPO / 'docker' / 'Dockerfile.dev').read_text()
    base = next(p for p in ps.images if p.name == 'base-image')
    assert base.value in df
    apt = next(p for p in ps.apt if p.name == 'gz-harmonic')
    assert apt.value in df
    mcap = next(p for p in ps.sources if p.name == 'mcap-cli')
    assert 'MCAP_VERSION=' in df
    assert mcap.detail.split()[0].lstrip('v') in df


def test_parse_dockerfile_fixture():
    mod = _load()
    fixture = '''# syntax=docker/dockerfile:1.7
FROM ubuntu:22.04@sha256:abc123def456
RUN apt-get update && apt-get install -y --no-install-recommends \\
    gz-harmonic=9.9.9-1~jammy \\
    curl
RUN pip3 install "demo-pkg[extra]==1.2.3"
RUN curl -fsSL https://raw.githubusercontent.com/PX4/PX4-Autopilot/v9.9.9/Tools/setup/requirements.txt -o /tmp/x
RUN git clone -b v9.9.9 --depth 1 https://github.com/eProsima/Micro-XRCE-DDS-Agent.git
ARG MCAP_VERSION=9.9.9
ARG MCAP_SHA256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
'''
    ps = mod.parse_dockerfile(fixture, source='fixture')
    assert ps.images[0].value == 'docker/dockerfile:1.7'
    assert ps.images[1].value == 'ubuntu:22.04@sha256:abc123def456'
    assert ps.apt[0].value == 'gz-harmonic=9.9.9-1~jammy'
    assert any(p.value == 'demo-pkg[extra]==1.2.3' for p in ps.pip)
    assert any(p.name == 'px4-requirements' and 'v9.9.9' in p.value for p in ps.sources)
    assert any(p.name == 'micro-xrce-dds-agent' and 'v9.9.9' in p.detail for p in ps.sources)
    assert any(p.name == 'mcap-cli' and 'sha256=aaa' in p.detail for p in ps.sources)


def test_parse_pip_requirement_file_skips_comments():
    mod = _load()
    text = '''# comment
numpy==1.26.4
# another
matplotlib==3.11.2

-e ignored
'''
    pins = mod.parse_pip_requirement_file(text, 't.txt')
    assert [p.value for p in pins] == ['numpy==1.26.4', 'matplotlib==3.11.2']


def test_parse_build_workspace_commit():
    mod = _load()
    text = 'PX4_MSGS_BRANCH="release/1.17"\nPX4_MSGS_COMMIT="0123456789abcdef0123456789abcdef01234567"\n'
    pins = mod.parse_build_workspace(text, 'bw.sh')
    assert len(pins) == 1
    assert pins[0].value == '0123456789abcdef0123456789abcdef01234567'
    assert 'release/1.17' in pins[0].detail


def test_for_categories_filters():
    mod = _load()
    ps = mod.parse_repo()
    only = ps.for_categories(['images', 'sources'])
    assert only.images and only.sources
    assert not only.apt and not only.pip and not only.pip_sets


def test_script_list_exits_zero(tmp_path):
    mod = _load()
    # --list must not touch the network; run via main().
    assert mod.main(['--list']) == 0
    assert mod.main(['--list', '--only', 'images']) == 0

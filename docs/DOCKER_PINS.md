# Docker / dependency pin check

`scripts/check_docker_pins.py` verifies that pins used by the development image
and CI still resolve upstream. It does **not** build `opendronelab-dev`, run
SITL, or check runtime behaviour.

## What it covers

| Category | Sources | Probe |
|----------|---------|-------|
| Images | `docker/Dockerfile.dev` (`# syntax=…`, `FROM …@sha256:…`) | `docker buildx imagetools inspect` (or `docker manifest inspect`) |
| Apt | Exact `pkg=ver` pins in the Dockerfile (today: `gz-harmonic=…`), after adding the same Gazebo OSRF and ROS 2 apt sources | `apt-get install --dry-run` inside the pinned base image |
| Pip | Explicit Dockerfile installs, `docker/constraints.txt`, `requirements-ci.txt`, `requirements-docs.txt`, plus combined dry-runs: all constraints together, each requirements file with constraints, and the Dockerfile's PX4 `requirements.txt` URL with constraints | `pip install --dry-run --no-deps` (metadata only) for each pin; combined `pip install --dry-run` for `constraints-together`, `requirements-ci+constraints`, `requirements-docs+constraints`, and `px4-requirements+constraints`, in a Python 3.12 container |
| Sources | PX4 `requirements.txt` URL, Micro-XRCE-DDS-Agent git tag, mcap CLI release asset + `MCAP_SHA256`, optional `PX4_MSGS_COMMIT` in `scripts/build-workspace.sh` | HTTP GET / `git ls-remote` / sha256 |

Versions are always read from those files; the checker does not keep a second copy of pin strings.

## Local usage

```bash
python3 scripts/check_docker_pins.py --list                 # parse only, no network
python3 scripts/check_docker_pins.py --only images,sources  # subset
python3 scripts/check_docker_pins.py                        # full resolve (needs Docker for images/apt/pip)
```

Containers are `--rm`, use public base images only when needed, and do not bind-mount the repo or touch local `opendronelab-dev` tags. Transient network errors are retried a few times and reported distinctly from “pin not found”.

## CI

`.github/workflows/docker-pins.yml` runs on:

- pull requests that touch `docker/**`, `requirements*.txt`, the checker script, `scripts/build-workspace.sh`, or the workflow itself
- a weekly schedule
- `workflow_dispatch`

## What it does not cover

- Building or smoke-testing the full development image
- Unpinned apt packages (ROS / Gazebo metapackages without `=version`)
- Host NVIDIA driver / CUDA compatibility
- Runtime imports, SITL flights, or RMSE gates

See also [compatibility-matrix.md](compatibility-matrix.md) for the human-readable version table.

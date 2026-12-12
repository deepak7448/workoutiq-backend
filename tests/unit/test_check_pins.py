"""scripts/check_pins.py, CI's gate on unpinned actions, images, downloads and tools (security reviews M1 and
M-2)."""

from pathlib import Path

import pytest

from scripts import check_pins
from scripts.check_pins import unpinned_dockerfile, unpinned_workflow

pytestmark = pytest.mark.unit

SHA = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "ab" * 32
BUILDX = "docker/setup-buildx-action without driver-opts: image=…@sha256:…"
UV = "astral-sh/setup-uv without an exact version: x.y.z"


def test_actions_need_a_full_commit_sha() -> None:
    workflow = f"""
jobs:
  call: {{uses: ./.github/workflows/ci.yml}}
  build:
    steps:
      - uses: actions/checkout@v5
      - uses: actions/checkout@{SHA} # v5
      - {{uses: actions/upload-artifact@v4, with: {{name: x}}}}
      - {{name: pinned, uses: "actions/cache@{SHA}"}}
      - "uses": actions/cache@latest
      - uses:
          actions/setup-node@v4
      - uses: 'docker://alpine:3.20'
      - uses: docker://alpine:3.20@{DIGEST}
"""

    assert unpinned_workflow(workflow) == [
        "actions/checkout@v5",
        "actions/upload-artifact@v4",
        "actions/cache@latest",
        "actions/setup-node@v4",
        "docker://alpine:3.20",
    ]


def test_job_and_service_containers_need_a_digest() -> None:
    workflow = f"""
jobs:
  one:
    container: node:22
    services:
      postgres:
        image: postgres:16-alpine@{DIGEST}
      redis: {{image: redis:7-alpine, ports: ["6379:6379"]}}
      "cache":
        image:
          valkey/valkey:8
  two:
    "container":
      image: "python:3.12"
"""

    assert unpinned_workflow(workflow) == ["node:22", "redis:7-alpine", "valkey/valkey:8", "python:3.12"]


def test_buildx_needs_a_buildkit_image_at_a_digest() -> None:
    workflow = f"""
steps:
  - uses: docker/setup-buildx-action@{SHA}
  - uses: docker/setup-buildx-action@{SHA}
    with:
      driver-opts: image=moby/buildkit:v0.25.0
  - uses: docker/setup-buildx-action@{SHA}
    with:
      driver-opts: |
        network=host
        image=moby/buildkit:v0.25.0@{DIGEST}
"""

    assert unpinned_workflow(workflow) == [BUILDX, BUILDX]


def test_uv_needs_an_exact_version_and_nothing_is_latest() -> None:
    workflow = f"""
steps:
  - uses: astral-sh/setup-uv@{SHA}
    with:
      python-version: "3.12.8"
  - uses: astral-sh/setup-uv@{SHA}
    with: {{version: latest}}
  - uses: astral-sh/setup-uv@{SHA}
    with: {{version: "0.13"}}
  - uses: astral-sh/setup-uv@{SHA}
    with:
      version:
        "0.13.5"
  - uses: actions/setup-node@{SHA}
    with: {{version: latest}}
  - uses: actions/setup-python@{SHA}
    with: {{python-version: "3.12"}}
"""

    assert unpinned_workflow(workflow) == [UV, UV, UV, f"actions/setup-node@{SHA} with version: latest"]


def test_uvx_tools_need_a_version() -> None:
    workflow = """
steps:
  - run: uvx pip-audit --strict
  - run: |
      uvx pip-audit@2.9.0 -r req.txt && uvx --quiet ruff check
      uvx ruff@latest format
"""

    assert unpinned_workflow(workflow) == ["uvx pip-audit", "uvx ruff", "uvx ruff@latest"]


def test_dockerfile_images_need_a_digest_and_downloads_a_checksum() -> None:
    dockerfile = f"""
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
from --platform=$BUILDPLATFORM debian:12 as tools
FROM scratch AS rds-ca
ADD --chmod=644 https://example.com/ca.pem /ca.pem
add --checksum=sha256:{"cd" * 32} https://example.com/pinned.pem /pinned.pem
FROM python:3.12-slim@{DIGEST} AS runtime
RUN --mount=type=bind,from=busybox:1.37,source=/bin/sh,target=/sh true
RUN --mount=from=Tools,source=/x,target=/x --mount=type=cache,target=/root/.cache true
COPY --from=build /srv /srv
copy --from=seed . /srv/seed-data
COPY --from=0 /a /a
FROM runtime AS api
"""

    assert unpinned_dockerfile(dockerfile) == [
        "python:3.12-slim",
        "ghcr.io/astral-sh/uv:0.13",
        "debian:12",
        "https://example.com/ca.pem",
        "busybox:1.37",
    ]


def test_a_stage_name_counts_only_after_its_line() -> None:
    """Otherwise `FROM later` (an outside image) would pass because a stage `later` comes after it."""
    dockerfile = f"""FROM later AS early
COPY --from=late /a /a
FROM python:3.12-slim@{DIGEST} AS later
FROM python:3.12-slim@{DIGEST} AS late
COPY --from=later /a /a
"""

    assert unpinned_dockerfile(dockerfile) == ["later", "late"]


def test_the_syntax_directive_needs_a_digest() -> None:
    pinned = f"FROM python:3.12-slim@{DIGEST}\n"

    assert unpinned_dockerfile("# syntax=docker/dockerfile:1\n" + pinned) == ["docker/dockerfile:1"]
    assert (
        unpinned_dockerfile(f"# check=error=true\n# Syntax = docker/dockerfile:1.10@{DIGEST}\n" + pinned)
        == []
    )
    # Only at the very top: after a comment, a blank line or an instruction it is a plain comment.
    assert unpinned_dockerfile("# a comment\n# syntax=docker/dockerfile:1\n" + pinned) == []


def test_yaml_workflows_are_read_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "release.yaml").write_text(
        "steps:\n  - uses: actions/checkout@v5\n"
    )
    (tmp_path / "docker").mkdir()
    (tmp_path / "docker" / "Dockerfile").write_text(f"FROM python:3.12-slim@{DIGEST}\n")
    monkeypatch.setattr(check_pins, "ROOT", tmp_path)

    with pytest.raises(SystemExit):
        check_pins.main()

    assert capsys.readouterr().out == "not pinned: release.yaml: actions/checkout@v5\n"

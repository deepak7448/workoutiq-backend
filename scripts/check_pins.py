"""CI's pin check (docs/DEPLOY.md "Pins", security reviews M1 and M-2): every GitHub Action is used at a full
commit SHA, every outside image (job and service containers, buildx's BuildKit, the Dockerfile's `# syntax=`
frontend, bases and `--from`s) at a digest, every downloaded file with a checksum, and every tool CI fetches
(uv, `uvx` tools) at an exact version, never `latest`. A tag can be moved to other code; a SHA or digest
can't. Prints each one not pinned yet and exits 1 while there is any.

Workflows are read as YAML (block and flow style, quoted keys and next-line values alike); the Dockerfile is
read line by line.

    uv run python -m scripts.check_pins
"""

import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
SHA = re.compile(r"@[0-9a-f]{40}$")
DIGEST = "@sha256:"
EXACT_VERSION = re.compile(r"\d+\.\d+\.\d+")


def mappings(node: Any) -> Iterator[dict[str, Any]]:
    """Every mapping in a parsed YAML document, at any depth."""
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from mappings(item)


def unpinned_action(ref: str) -> bool:
    """A `uses:` ref not at a full commit SHA (a `docker://` one needs a digest, a local `./` one nothing)."""
    if ref.startswith("./"):
        return False
    if ref.startswith("docker://"):
        return DIGEST not in ref
    return not SHA.search(ref)


def unpinned_images(mapping: dict[str, Any]) -> list[str]:
    """`container: <image>`, and the `image:` of a `container:` or `services:` entry (any `image:` counts)."""
    images = [mapping.get("image"), mapping.get("container")]
    return [image for image in images if isinstance(image, str) and DIGEST not in image]


def unpinned_step_tools(step: dict[str, Any]) -> list[str]:
    """buildx without a pinned BuildKit image, setup-uv without an exact uv version, any `version: latest`,
    and `uvx <tool>` without a version."""
    uses, inputs = str(step.get("uses", "")), step.get("with") or {}
    found = []
    if uses.startswith("docker/setup-buildx-action@"):
        buildkit = re.search(r"\bimage=([^\s,\"']+)", str(inputs.get("driver-opts", "")))
        if not buildkit or DIGEST not in buildkit.group(1):
            found.append("docker/setup-buildx-action without driver-opts: image=…@sha256:…")
    if uses.startswith("astral-sh/setup-uv@") and not EXACT_VERSION.fullmatch(str(inputs.get("version", ""))):
        found.append("astral-sh/setup-uv without an exact version: x.y.z")
    elif str(inputs.get("version", "")).strip() == "latest":
        found.append(f"{uses or 'a step'} with version: latest")
    for tool in re.findall(r"\buvx\s+(?:-\S+\s+)*(\S+)", str(step.get("run", ""))):
        if not re.search(r"@\d", tool):
            found.append(f"uvx {tool}")
    return found


def unpinned_workflow(text: str) -> list[str]:
    """Everything in one workflow file that isn't pinned."""
    found = []
    for mapping in mappings(yaml.safe_load(text)):
        uses = mapping.get("uses")
        if isinstance(uses, str) and unpinned_action(uses):
            found.append(uses)
        found += unpinned_images(mapping)
        if "uses" in mapping or "run" in mapping:  # a step
            found += unpinned_step_tools(mapping)
    return found


def unpinned_syntax(lines: list[str]) -> list[str]:
    """A `# syntax=` frontend without a digest. Parser directives count only at the very top: the first line
    that isn't one (a comment, a blank line, an instruction) ends them."""
    for line in lines:
        directive = re.match(r"#\s*(\w+)\s*=\s*(\S+)\s*$", line)
        if not directive:
            return []
        if directive.group(1).lower() == "syntax" and DIGEST not in directive.group(2):
            return [directive.group(2)]
    return []


def unpinned_dockerfile(text: str) -> list[str]:
    """`# syntax=`, `FROM`, `COPY --from=` and `RUN --mount=…from=` images without a digest (any case; a stage
    defined on an earlier line, `scratch` and the `seed` build context need none), and `ADD <url>` without
    `--checksum`."""
    lines = text.splitlines()
    found = unpinned_syntax(lines)
    own = {"scratch", "seed"}
    for line in lines:
        stage = re.match(r"\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", line, re.IGNORECASE)
        images = [stage.group(1)] if stage else []
        images += re.findall(r"(?:--|,|--mount=)from=([^\s,]+)", line, re.IGNORECASE)
        found += [i for i in images if i.lower() not in own and not i.isdigit() and DIGEST not in i]
        if stage and stage.group(2):
            own.add(stage.group(2).lower())  # usable from the next line on
        if re.match(r"\s*ADD\b.*\bhttps?://", line, re.IGNORECASE) and "--checksum=" not in line.lower():
            found.append(next(word for word in line.split() if "://" in word))
    return found


def main() -> None:
    missing = []
    folder = ROOT / ".github" / "workflows"
    for workflow in sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")]):
        missing += [f"{workflow.name}: {ref}" for ref in unpinned_workflow(workflow.read_text())]
    missing += [
        f"Dockerfile: {ref}" for ref in unpinned_dockerfile((ROOT / "docker" / "Dockerfile").read_text())
    ]
    missing = list(dict.fromkeys(missing))  # each once
    for item in missing:
        print(f"not pinned: {item}")
    if missing:
        sys.exit(f'{len(missing)} not pinned (docs/DEPLOY.md "Pins")')
    print("check_pins: everything pinned")


if __name__ == "__main__":
    main()

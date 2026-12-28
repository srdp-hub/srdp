"""Tests for `scripts/tag-release-images.sh` against a fake regctl and a fake registry."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "tag-release-images.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "images.yml"
REGISTRY = "registry.test/srdp"
SIGNED = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64

# Each tag is a file in $FAKE_REGISTRY named after the reference with "/" as "_".
# FAKE_ERROR makes every read fail, FAKE_BAD_COPY makes a copy write another digest.
FAKE_REGCTL = r"""#!/usr/bin/env bash
set -eu
key() { echo "${1//\//_}"; }
echo "$*" >> "$FAKE_REGISTRY/calls"
if [ "$1 $2" = "image digest" ]; then
  if [ -n "${FAKE_ERROR:-}" ]; then echo "failed to request manifest head $3: unauthorized"; exit 1; fi
  if [ -f "$FAKE_REGISTRY/$(key "$3")" ]; then cat "$FAKE_REGISTRY/$(key "$3")"; exit 0; fi
  echo "failed to request manifest head $3: request failed: not found [http 404]: "; exit 1
fi
if [ "$1 $2 $3" = "image copy --referrers" ]; then
  digest="${4#*@}"
  [ -n "${FAKE_BAD_COPY:-}" ] && digest="sha256:$(printf 'c%.0s' {1..64})"
  echo "$digest" > "$FAKE_REGISTRY/$(key "$5")"
  exit 0
fi
exit 99
"""


@pytest.fixture
def registry(tmp_path):
    """A fake registry folder and a regctl on PATH that uses it."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    regctl = bin_dir / "regctl"
    regctl.write_text(FAKE_REGCTL)
    regctl.chmod(0o755)
    store = tmp_path / "registry"
    store.mkdir()
    (store / "calls").touch()
    digests = tmp_path / "digests"
    digests.mkdir()
    for name in ("api", "hub"):
        (digests / name).write_text(SIGNED + "\n")
    return tmp_path


def tag(root: Path, version: str = "1.0.0", *, stable: str = "false", **env: str) -> subprocess.CompletedProcess[str]:
    """Run the tag script with the fake regctl first on PATH."""
    bash = shutil.which("bash")
    assert bash is not None
    run_env = {
        "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "FAKE_REGISTRY": str(root / "registry"),
        "DIGESTS_DIR": str(root / "digests"),
        "REGISTRY": REGISTRY,
        "VERSION": version,
        "STABLE": stable,
        **env,
    }
    return subprocess.run([bash, str(SCRIPT)], env=run_env, capture_output=True, text=True, check=False)  # noqa: S603


def stored(root: Path, name: str, tag_name: str) -> str | None:
    """Return the digest a fake tag points at, or None."""
    path = root / "registry" / f"{REGISTRY}/{name}:{tag_name}".replace("/", "_")
    return path.read_text().strip() if path.exists() else None


def copies(root: Path) -> list[str]:
    """Return the copy calls the fake regctl received."""
    return [line for line in (root / "registry" / "calls").read_text().splitlines() if line.startswith("image copy")]


def test_missing_tags_point_at_the_signed_digest(registry) -> None:
    """A new version tags every image at its signed digest."""
    result = tag(registry)
    assert result.returncode == 0, result.stderr
    assert stored(registry, "api", "1.0.0") == SIGNED
    assert stored(registry, "hub", "1.0.0") == SIGNED
    assert stored(registry, "api", "latest") is None


def test_rerun_skips_correct_tags(registry) -> None:
    """A re-run after success copies nothing."""
    tag(registry)
    before = len(copies(registry))
    result = tag(registry)
    assert result.returncode == 0, result.stderr
    assert len(copies(registry)) == before
    assert "already points at" in result.stdout


def test_stable_release_moves_latest_after_versions(registry) -> None:
    """Latest is written only after every version tag."""
    result = tag(registry, stable="true")
    assert result.returncode == 0, result.stderr
    targets = [call.split()[-1] for call in copies(registry)]
    assert targets == [
        f"{REGISTRY}/api:1.0.0",
        f"{REGISTRY}/hub:1.0.0",
        f"{REGISTRY}/api:latest",
        f"{REGISTRY}/hub:latest",
    ]


def test_version_tag_at_another_digest_stops_all(registry) -> None:
    """An existing version tag never moves, and no other image is tagged."""
    (registry / "registry" / f"{REGISTRY}/hub:1.0.0".replace("/", "_")).write_text(OTHER + "\n")
    result = tag(registry)
    assert result.returncode == 1
    assert "refusing to move a version tag" in result.stderr
    assert copies(registry) == []


def test_registry_error_stops_before_any_copy(registry) -> None:
    """Only a 404 counts as a missing tag."""
    result = tag(registry, FAKE_ERROR="1")
    assert result.returncode == 1
    assert "Cannot read" in result.stderr
    assert copies(registry) == []


def test_copy_to_wrong_digest_fails(registry) -> None:
    """The job fails when a tag does not end at the signed digest."""
    result = tag(registry, FAKE_BAD_COPY="1")
    assert result.returncode == 1
    assert "not at" in result.stderr


@pytest.mark.parametrize("content", ["latest\n", f"{SIGNED}\n{OTHER}\n", ""])
def test_bad_digest_file_stops_all(registry, content) -> None:
    """A digest file must hold exactly one sha256 digest."""
    (registry / "digests" / "hub").write_text(content)
    result = tag(registry)
    assert result.returncode == 1
    assert copies(registry) == []


def test_no_digests_stops(registry) -> None:
    """An empty artifact download tags nothing and fails."""
    for path in (registry / "digests").iterdir():
        path.unlink()
    result = tag(registry)
    assert result.returncode == 1
    assert "holds no digests" in result.stderr


@pytest.mark.parametrize(("version", "stable"), [("1.0.0", "true"), ("1.0.0-rc.1", "false")])
def test_workflow_always_sets_stable(tmp_path, version, stable) -> None:
    """The version job outputs an explicit value, because the tag script rejects an empty STABLE."""
    bash = shutil.which("bash")
    assert bash is not None
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["version"]["steps"]
    script = next(step["run"] for step in steps if step.get("id") == "version")
    (tmp_path / "pyproject.toml").write_text(f'version = "{version}"\n')
    output = tmp_path / "output"
    env = {"PATH": os.environ["PATH"], "TAG_NAME": f"v{version}", "GITHUB_OUTPUT": str(output)}
    subprocess.run([bash, "-e", "-c", script], env=env, cwd=tmp_path, check=True)  # noqa: S603
    assert output.read_text().splitlines() == [f"version={version}", f"stable={stable}"]

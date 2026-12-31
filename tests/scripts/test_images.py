"""Tests for `scripts/images.py`, the reader of `deploy/images.toml`."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "images.py"

_spec = importlib.util.spec_from_file_location("images_script", SCRIPT)
assert _spec is not None
assert _spec.loader is not None
images = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(images)

VALID = 'name = "x"\ncontext = "."\ndockerfile = "Dockerfile"\nregistry = "platform"\npublish = true\n'


def write_list(tmp_path: Path, *tables: str) -> Path:
    """Write an images file with the given ``[[image]]`` bodies."""
    path = tmp_path / "images.toml"
    path.write_text("".join(f"[[image]]\n{table}\n" for table in tables))
    return path


def run(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the script as a workflow does."""
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False)  # noqa: S603


def test_every_listed_dockerfile_exists() -> None:
    """Each image points at a build context and Dockerfile in the repo."""
    for image in images.load_images():
        assert (REPO_ROOT / image["context"]).is_dir(), image
        assert (REPO_ROOT / image["dockerfile"]).is_file(), image


def test_publish_matrix_is_part_of_check_matrix() -> None:
    """A release publishes only images that a pull request builds and scans."""
    checked = json.loads(run("check").stdout)
    published = json.loads(run("publish").stdout)
    assert published
    assert all(entry in checked for entry in published)
    assert {entry["name"] for entry in checked} - {entry["name"] for entry in published} == {"quarto"}


def test_local_lines_hold_registry_and_build_args() -> None:
    """Kind gets each published image with its registry and build arguments."""
    lines = [line.split("\t") for line in run("local").stdout.splitlines()]
    by_name = {fields[0]: fields for fields in lines}
    assert by_name["duckdb-ui"][3:] == ["platform", "DUCKDB_EXTENSIONS"]
    assert by_name["cbs-example"][3:] == ["project", ""]
    assert "quarto" not in by_name


def test_unknown_command_fails() -> None:
    """A typo in a workflow fails the job."""
    result = run("bogus")
    assert result.returncode == 2
    assert not result.stdout


def test_workflow_matrices_come_from_the_list() -> None:
    """images.yml keeps no copy of the list."""
    jobs = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "images.yml").read_text())["jobs"]
    assert jobs["check"]["strategy"]["matrix"]["include"] == "${{ fromJSON(needs.list.outputs.check) }}"
    assert jobs["build"]["strategy"]["matrix"]["include"] == "${{ fromJSON(needs.list.outputs.publish) }}"


@pytest.mark.parametrize(
    ("table", "message"),
    [
        (VALID.replace('registry = "platform"', 'registry = "other"'), "registry"),
        (VALID.replace('name = "x"\n', ""), "name"),
        (VALID + "extra = 1\n", "Unknown"),
        (VALID + "build_args = [1]\n", "build_args"),
    ],
)
def test_invalid_image_is_refused(tmp_path, table, message) -> None:
    """A wrong field stops the list before any build."""
    with pytest.raises(ValueError, match=message):
        images.load_images(write_list(tmp_path, table))


def test_publish_must_be_a_boolean(tmp_path) -> None:
    """A quoted "yes" is not a publish flag."""
    with pytest.raises(TypeError, match="publish"):
        images.load_images(write_list(tmp_path, VALID.replace("publish = true", 'publish = "yes"')))


def test_repeated_name_is_refused(tmp_path) -> None:
    """Two images cannot publish to one name."""
    with pytest.raises(ValueError, match="repeats"):
        images.load_images(write_list(tmp_path, VALID, VALID))


def test_empty_list_is_refused(tmp_path) -> None:
    """An empty list would publish nothing without an error."""
    path = tmp_path / "images.toml"
    path.write_text("")
    with pytest.raises(ValueError, match="no"):
        images.load_images(path)

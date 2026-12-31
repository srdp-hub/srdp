"""Run the live recipe with offline substitutes for Helm, kind, kubectl and Docker."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not (shutil.which("just") and shutil.which("jq")), reason="needs just and jq")


@pytest.fixture
def run_scan(tmp_path):
    """Run the recipe with test commands that record every cluster operation."""
    for name in ("Justfile", "srdp.toml"):
        shutil.copy(ROOT / name, tmp_path)
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/cis_scan.sh", tmp_path / "scripts")
    scripts = {
        "helm": """printf '{"info":{"status":"%s"}}' "$RELEASE_STATUS" """,
        "kind": "echo '{}'",
        "kubectl": """
echo "$*" >> calls
case "$*" in
  *"config view --minify"*) echo "$CONTEXT_CA" ;;
  *"config view"*) cat >/dev/null; echo '{"server":"test","certificate-authority-data":"test"}' ;;
  *"create -f -"*) cat >/dev/null; echo srdp-cis-test ;;
  *"create token"*) echo synthetic ;;
esac
""",
        "docker": "cat > input.json; exit 42",
    }
    for name, body in scripts.items():
        path = tmp_path / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o700)

    def run(status, ca="test"):
        env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "RELEASE_STATUS": status, "CONTEXT_CA": ca}
        # Only the local recipe and the test doubles above run.
        return subprocess.run(["just", "cis-bench"], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)  # noqa: S607

    return run


@pytest.mark.parametrize("status", ["failed", "pending-upgrade", "uninstalled"])
def test_not_deployed_stops_before_writes(run_scan, tmp_path, status):
    """A successful Helm lookup can still describe a release that is not deployed."""
    result = run_scan(status)
    assert result.returncode != 0
    assert "local-deploy" in result.stderr
    assert not (tmp_path / "cis-results").exists()
    assert not (tmp_path / "calls").exists()


def test_failed_scan_revokes_scanner(run_scan, tmp_path):
    """Docker receives a temporary token and failure removes the scanner grants."""
    result = run_scan("deployed")
    assert result.returncode != 0
    config = json.loads((tmp_path / "input.json").read_text())
    assert config["users"] == [{"name": "scanner", "user": {"token": "synthetic"}}]
    calls = (tmp_path / "calls").read_text()
    assert "create token srdp-cis-test --duration=10m" in calls
    assert "secrets" not in calls
    assert "--verb=list" in calls
    for kind in ("role", "rolebinding", "clusterrole", "clusterrolebinding", "serviceaccount"):
        assert f"{kind}/srdp-cis-test" in calls


def test_other_cluster_stops_before_grants(run_scan, tmp_path):
    """A context that points elsewhere must not receive the temporary RBAC grants."""
    result = run_scan("deployed", "different")
    assert result.returncode != 0
    assert "create" not in (tmp_path / "calls").read_text()
    assert not (tmp_path / "input.json").exists()

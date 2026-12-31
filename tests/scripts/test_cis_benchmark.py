"""Tests for the summary and the chart check of the CIS benchmark results."""

import importlib.util
import json
import sys
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cis_benchmark.py"
_spec = importlib.util.spec_from_file_location("cis_benchmark", SCRIPT)
assert _spec
assert _spec.loader
cis_benchmark = importlib.util.module_from_spec(_spec)
sys.modules["cis_benchmark"] = cis_benchmark
_spec.loader.exec_module(cis_benchmark)


CONTROL = "CIS-5.1.6 Ensure that Service Account Tokens are only mounted where necessary"


def _kubescape(resource_id: str, resource: Mapping[str, object]) -> str:
    """A kubescape report in which one control fails for one resource."""
    return json.dumps(
        {
            "summaryDetails": {
                "frameworks": [{"name": "cis-v1.12.0"}],
                "controls": {
                    "C-0190": {
                        "controlID": "C-0190",
                        "name": CONTROL,
                        "status": "failed",
                        "ResourceCounters": {"failedResources": 1, "passedResources": 0},
                    },
                    "C-0041": {
                        "controlID": "C-0041",
                        "name": "CIS-5.2.5 Host network",
                        "status": "passed",
                        "ResourceCounters": {"failedResources": 0, "passedResources": 1},
                    },
                    "C-0207": {
                        "controlID": "C-0207",
                        "name": "CIS-5.4.1 Secrets as files",
                        "ResourceCounters": {"failedResources": 0, "passedResources": 0},
                        "status": "passed",
                    },
                    "C-0100": {
                        "controlID": "C-0100",
                        "name": "CIS-5.7.1 Manual check",
                        "ResourceCounters": {"failedResources": 0, "passedResources": 0},
                        "status": "skipped",
                    },
                    "C-0113": {
                        "controlID": "C-0113",
                        "name": "CIS-1.2.1 Anonymous auth",
                        "ResourceCounters": {"failedResources": 0, "passedResources": 0},
                        "status": "passed",
                    },
                },
            },
            "results": [
                {
                    "resourceID": resource_id,
                    "controls": [
                        {"controlID": "C-0190", "name": CONTROL, "status": {"status": "failed"}},
                        {"controlID": "C-0041", "name": "CIS-5.2.5 Host network", "status": {"status": "passed"}},
                    ],
                }
            ],
            "resources": [{"resourceID": resource_id, "object": resource}],
        }
    )


def _failed(report: str) -> dict[str, dict[str, list[str]]]:
    failed = cis_benchmark.group_failures_by_owner(cis_benchmark.parse_kubescape(report), "srdp")
    return {owner.value: controls for owner, controls in failed.items()}


def test_counts_only_section_5_controls() -> None:
    """Each Section 5 control counts once by its overall status, and other sections do not count."""
    report = cis_benchmark.parse_kubescape(_kubescape("apps/v1/srdp/Deployment/api", {"kind": "Deployment"}))

    counts = cis_benchmark.count_kubescape(report)

    assert (counts.framework, counts.passed, counts.failed, counts.skipped) == ("cis-v1.12.0", 2, 1, 1)


def test_resource_in_srdp_namespace_is_core() -> None:
    """A namespaced resource in the srdp namespace belongs to the SRDP core."""
    deployment = {"kind": "Deployment", "metadata": {"name": "api", "namespace": "srdp"}}

    assert _failed(_kubescape("apps/v1/srdp/Deployment/api", deployment)) == {
        "SRDP core": {CONTROL: ["Deployment srdp/api"]},
    }


def test_srdp_namespace_object_is_core() -> None:
    """The srdp Namespace itself belongs to the SRDP core, for example for missing Pod Security labels."""
    namespace = {"kind": "Namespace", "metadata": {"name": "srdp"}}

    assert _failed(_kubescape("/v1//Namespace/srdp", namespace)) == {
        "SRDP core": {CONTROL: ["Namespace srdp"]},
    }


def test_helm_owned_cluster_binding_is_core() -> None:
    """A subject bound to a ClusterRole of the srdp Helm release belongs to the SRDP core."""
    helm = {"annotations": {"meta.helm.sh/release-name": "srdp"}}
    subject = {
        "kind": "Group",
        "name": "srdp-admins",
        "relatedObjects": [
            {"kind": "ClusterRoleBinding", "metadata": {"name": "srdp-admins", **helm}},
            {"kind": "ClusterRole", "metadata": {"name": "srdp-admin", **helm}},
        ],
    }

    assert _failed(_kubescape("rbac/Group/srdp-admins", subject)) == {
        "SRDP core": {CONTROL: ["Group srdp-admins (ClusterRoleBinding srdp-admins, ClusterRole srdp-admin)"]},
    }


def test_system_cluster_binding_is_cluster() -> None:
    """A subject bound to a ClusterRole outside the srdp release belongs to the cluster operator."""
    subject = {
        "kind": "Group",
        "name": "system:masters",
        "relatedObjects": [
            {"kind": "ClusterRoleBinding", "metadata": {"name": "cluster-admin"}},
            {"kind": "ClusterRole", "metadata": {"name": "cluster-admin"}},
        ],
    }

    assert _failed(_kubescape("rbac/Group/system:masters", subject)) == {
        "cluster (operator)": {
            CONTROL: ["Group system:masters (ClusterRoleBinding cluster-admin, ClusterRole cluster-admin)"],
        },
    }


def test_empty_annotations_parse() -> None:
    """An empty `annotations:` key in a rendered manifest reaches kubescape as null."""
    deployment = {"kind": "Deployment", "metadata": {"name": "api", "annotations": None}}

    assert _failed(_kubescape("apps/v1//Deployment/api", deployment)) == {
        "cluster (operator)": {CONTROL: ["Deployment api"]},
    }


TODAY = date(2026, 12, 15)


@pytest.fixture
def unaccepted() -> Callable[[str], list[str]]:
    """Check a chart scan in which CIS-5.1.6 fails for Deployment/srdp/api against an accepted findings file."""
    chart = _kubescape("path=1/api=apps/v1//Deployment/api", {"kind": "Deployment", "metadata": {"name": "api"}})
    report = cis_benchmark.parse_kubescape(chart)

    def check(accepted: str) -> list[str]:
        findings = cis_benchmark.find_unaccepted_findings(report, cis_benchmark.parse_accepted(accepted), TODAY)
        return [str(finding) for finding in findings]

    return check


def _accepted(expires: str, reason: str = "Tracked in #1") -> str:
    return f'[[accepted]]\ncontrol = "CIS-5.1.6"\nresources = ["Deployment/srdp/api"]\nreason = "{reason}"\nexpires = {expires}\n'


def test_new_finding_fails_check(unaccepted: Callable[[str], list[str]]) -> None:
    """A failed Section 5 control without an accepted finding fails the chart check."""
    assert unaccepted("") == ["CIS-5.1.6 Deployment/srdp/api"]


def test_accepted_finding_passes_check(unaccepted: Callable[[str], list[str]]) -> None:
    """A failed control that an unexpired entry accepts for that resource passes the chart check."""
    assert unaccepted(_accepted("2027-03-15")) == []


def test_expired_acceptance_fails_check(unaccepted: Callable[[str], list[str]]) -> None:
    """An entry stops accepting a finding on its expiry date."""
    assert unaccepted(_accepted("2026-12-15")) == ["CIS-5.1.6 Deployment/srdp/api"]


def test_acceptance_needs_a_reason() -> None:
    """An accepted finding without a reason stops the check at the boundary."""
    with pytest.raises(ValidationError, match="reason"):
        cis_benchmark.parse_accepted(_accepted("2027-03-15", reason=""))


def _forbidden(resource: str) -> str:
    """A kubescape log line about a resource type that the scanner may not list."""
    return json.dumps({"level": "warn", "error": f'{resource} is forbidden: User "scanner" cannot list resource'})


@pytest.fixture
def live_scan(tmp_path: Path) -> Path:
    """A results folder with a valid live scan and only the expected access warnings."""
    (tmp_path / "kubescape.json").write_text(_kubescape("srdp", {"kind": "Namespace", "metadata": {"name": "srdp"}}))
    expected = ["nodes", "securityexceptions.kubescape.io", "ControlPlaneInfo.hostdata.kubescape.cloud"]
    (tmp_path / "kubescape.log").write_text("\n".join(map(_forbidden, expected)))
    return tmp_path


def test_expected_access_warnings_pass(live_scan: Path) -> None:
    """The scanner does not need nodes, host data or security exceptions."""
    cis_benchmark.summarize(live_scan, "srdp")

    assert (live_scan / "summary.md").exists()


def test_missing_permission_fails_summary(live_scan: Path) -> None:
    """A resource type that the scanner may not list stops the summary, because kubescape leaves it out."""
    with (live_scan / "kubescape.log").open("a") as log:
        log.write("\n" + _forbidden("deployments.apps"))

    with pytest.raises(ValueError, match=r"deployments\.apps"):
        cis_benchmark.summarize(live_scan, "srdp")

    assert not (live_scan / "summary.md").exists()


def test_other_namespace_needs_its_own_acceptance() -> None:
    """A same-named workload in another namespace needs its own exception."""
    deployment = {"kind": "Deployment", "metadata": {"name": "api", "namespace": "other"}}
    report = cis_benchmark.parse_kubescape(_kubescape("other/api", deployment))
    accepted = cis_benchmark.parse_accepted(_accepted("2027-03-15"))

    findings = cis_benchmark.find_unaccepted_findings(report, accepted, TODAY)

    assert [str(finding) for finding in findings] == ["CIS-5.1.6 Deployment/other/api"]


@pytest.mark.parametrize(
    ("binding", "role", "count"), [("read", "reader", 0), ("second", "reader", 1), ("read", "other", 1)]
)
def test_binding_and_role_are_part_of_finding(binding: str, role: str, count: int) -> None:
    """Each binding and role pair needs its own acceptance even for the same subject."""
    subject = {
        "kind": "ServiceAccount",
        "name": "proxy",
        "namespace": "srdp",
        "relatedObjects": [
            {"kind": "RoleBinding", "metadata": {"name": binding}},
            {"kind": "ClusterRole", "metadata": {"name": role}},
        ],
    }
    accepted = cis_benchmark.parse_accepted(
        _accepted("2027-03-15").replace(
            "Deployment/srdp/api", "ServiceAccount/srdp/proxy via ClusterRole/reader + RoleBinding/srdp/read"
        )
    )
    report = cis_benchmark.parse_kubescape(_kubescape("rbac", subject))

    assert len(cis_benchmark.find_unaccepted_findings(report, accepted, TODAY)) == count


def test_chart_framework_matches_validator() -> None:
    """The recipe runs the framework that the validator expects."""
    justfile = (SCRIPT.parents[1] / "Justfile").read_text()
    assert f'kubescape_framework := "{cis_benchmark.EXPECTED_FRAMEWORK}"' in justfile.splitlines()


def test_check_accepts_complete_scan(tmp_path: Path) -> None:
    """The gate accepts a complete report with an unexpired matching exception."""
    scan = tmp_path / "scan.json"
    scan.write_text(_kubescape("api", {"kind": "Deployment", "metadata": {"name": "api"}}))
    accepted = tmp_path / "accepted.toml"
    accepted.write_text(_accepted("9999-12-31"))

    assert cis_benchmark.check(scan, accepted) == 0


@pytest.mark.parametrize(
    "problem", ["wrong framework", "no controls", "no results", "partial results", "no evaluation"]
)
def test_check_rejects_bad_scan(tmp_path: Path, problem: str) -> None:
    """The check fails closed even when all visible findings are accepted."""
    data = json.loads(_kubescape("api", {"kind": "Deployment", "metadata": {"name": "api"}}))
    summary = data["summaryDetails"]
    if problem == "wrong framework":
        summary["frameworks"][0]["name"] = "NSA"
    elif problem == "no controls":
        summary["controls"] = {}
        data["results"] = []
    elif problem == "no results":
        data["results"] = []
    elif problem == "partial results":
        summary["controls"]["C-0190"]["ResourceCounters"]["failedResources"] = 2
    else:
        summary["controls"] = {"C-0100": summary["controls"]["C-0100"]}
        data["results"][0]["controls"] = []

    scan = tmp_path / "scan.json"
    scan.write_text(json.dumps(data))
    accepted = tmp_path / "accepted.toml"
    accepted.write_text(_accepted("9999-12-31"))

    assert cis_benchmark.check(scan, accepted) == 1

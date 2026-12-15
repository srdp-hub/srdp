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
                    "C-0190": {"controlID": "C-0190", "name": CONTROL, "status": "failed"},
                    "C-0041": {"controlID": "C-0041", "name": "CIS-5.2.5 Host network", "status": "passed"},
                    "C-0207": {"controlID": "C-0207", "name": "CIS-5.4.1 Secrets as files", "status": "passed"},
                    "C-0100": {"controlID": "C-0100", "name": "CIS-5.7.1 Manual check", "status": "skipped"},
                    "C-0113": {"controlID": "C-0113", "name": "CIS-1.2.1 Anonymous auth", "status": "passed"},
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
    """Check a chart scan in which CIS-5.1.6 fails for Deployment/api against an accepted findings file."""
    chart = _kubescape("path=1/api=apps/v1//Deployment/api", {"kind": "Deployment", "metadata": {"name": "api"}})
    report = cis_benchmark.parse_kubescape(chart)

    def check(accepted: str) -> list[str]:
        findings = cis_benchmark.find_unaccepted_findings(report, cis_benchmark.parse_accepted(accepted), TODAY)
        return [str(finding) for finding in findings]

    return check


def _accepted(expires: str, reason: str = "Tracked in #1") -> str:
    return f'[[accepted]]\ncontrol = "CIS-5.1.6"\nresources = ["Deployment/api"]\nreason = "{reason}"\nexpires = {expires}\n'


def test_new_finding_fails_check(unaccepted: Callable[[str], list[str]]) -> None:
    """A failed Section 5 control without an accepted finding fails the chart check."""
    assert unaccepted("") == ["CIS-5.1.6 Deployment/api"]


def test_accepted_finding_passes_check(unaccepted: Callable[[str], list[str]]) -> None:
    """A failed control that an unexpired entry accepts for that resource passes the chart check."""
    assert unaccepted(_accepted("2027-03-15")) == []


def test_expired_acceptance_fails_check(unaccepted: Callable[[str], list[str]]) -> None:
    """An entry stops accepting a finding on its expiry date."""
    assert unaccepted(_accepted("2026-12-15")) == ["CIS-5.1.6 Deployment/api"]


def test_acceptance_needs_a_reason() -> None:
    """An accepted finding without a reason stops the check at the boundary."""
    with pytest.raises(ValidationError, match="reason"):
        cis_benchmark.parse_accepted(_accepted("2027-03-15", reason=""))

"""Summarize and check the CIS Kubernetes Benchmark Section 5 results of kubescape.

`summary` writes `summary.md` next to the results of a live scan (`just cis-bench`).
`check` fails on each failed control of a chart scan (`just cis-chart`) that no
entry in the accepted findings file covers.
"""

import argparse
import logging
import re
import tomllib
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)

KUBESCAPE_FILE = "kubescape.json"
SUMMARY_FILE = "summary.md"
SECTION_PREFIX = "CIS-5."
SRDP_RELEASE = "srdp"
HELM_RELEASE_ANNOTATION = "meta.helm.sh/release-name"

type KubescapeStatus = Literal["passed", "failed", "skipped"]


class Owner(StrEnum):
    """Who can act on a finding."""

    CORE = "SRDP core"
    CLUSTER = "cluster (operator)"


class ObjectMetadata(BaseModel):
    """The metadata of a Kubernetes object, as far as the summary needs it."""

    name: str | None = None
    namespace: str | None = None
    annotations: dict[str, str] = Field(default_factory=dict)

    @field_validator("annotations", mode="before")
    @classmethod
    def empty_annotations(cls, value: dict[str, str] | None) -> dict[str, str]:
        """Read the null of an empty `annotations:` key in a manifest as no annotations.

        Args:
            value: The annotations, or None.

        Returns:
            The annotations.
        """
        return value or {}


class KubernetesObject(BaseModel):
    """A resource that kubescape scanned.

    An RBAC finding is a subject (ServiceAccount, Group or User) with its
    binding and role as related objects. Such a subject has its name and
    namespace at the top level instead of in the metadata.
    """

    kind: str
    name: str | None = None
    namespace: str | None = None
    metadata: ObjectMetadata = Field(default_factory=ObjectMetadata)
    related_objects: list["KubernetesObject"] = Field(default_factory=list, alias="relatedObjects")

    @property
    def object_name(self) -> str | None:
        """The name, from the metadata or from the top level of an RBAC subject."""
        return self.metadata.name or self.name

    @property
    def object_namespace(self) -> str | None:
        """The namespace, from the metadata or from the top level of an RBAC subject."""
        return self.metadata.namespace or self.namespace

    @property
    def key(self) -> str:
        """The resource as `Kind/name`, the form of the accepted findings file."""
        return f"{self.kind}/{self.object_name}"


class KubescapeFramework(BaseModel):
    """A framework that kubescape ran."""

    name: str


class KubescapeSummaryControl(BaseModel):
    """The overall status of one control."""

    name: str
    status: KubescapeStatus


class KubescapeSummary(BaseModel):
    """The summary of a kubescape scan."""

    frameworks: list[KubescapeFramework]
    controls: dict[str, KubescapeSummaryControl]


class KubescapeResultStatus(BaseModel):
    """The status of one control for one resource."""

    status: KubescapeStatus


class KubescapeResultControl(BaseModel):
    """One control evaluated for one resource."""

    name: str
    status: KubescapeResultStatus


class KubescapeResult(BaseModel):
    """The controls evaluated for one resource."""

    resource_id: str = Field(alias="resourceID")
    controls: list[KubescapeResultControl]


class KubescapeResource(BaseModel):
    """A scanned resource and its ID."""

    resource_id: str = Field(alias="resourceID")
    kubernetes_object: KubernetesObject = Field(alias="object")


class KubescapeReport(BaseModel):
    """The JSON that `kubescape scan --format json` prints."""

    summary: KubescapeSummary = Field(alias="summaryDetails")
    results: list[KubescapeResult]
    resources: list[KubescapeResource]


class ControlCounts(BaseModel):
    """The Section 5 control counts of a kubescape framework."""

    framework: str
    passed: int
    failed: int
    skipped: int


class Finding(BaseModel, frozen=True):
    """A failed control for one resource, as the accepted findings file names it."""

    control: str
    resource: str

    def __str__(self) -> str:
        """Return the finding as `CIS-ID Kind/name`."""
        return f"{self.control} {self.resource}"


class Failure(BaseModel):
    """A Section 5 control that failed for one resource."""

    control: str
    resource: KubernetesObject

    def to_finding(self) -> Finding:
        """Return the failure with the CIS ID of its control and the key of its resource."""
        return Finding(control=self.control.split(" ", 1)[0], resource=self.resource.key)


class AcceptedFinding(BaseModel):
    """A failed control that the chart check accepts for some resources until a date."""

    control: str = Field(pattern=r"^CIS-5\.[\d.]+$")
    resources: list[str] = Field(min_length=1)
    reason: str = Field(min_length=1)
    expires: date


class AcceptedFindings(BaseModel):
    """The accepted findings file."""

    accepted: list[AcceptedFinding] = Field(default_factory=list)


def parse_kubescape(text: str) -> KubescapeReport:
    """Parse the kubescape JSON output.

    Args:
        text: The JSON that kubescape printed.

    Returns:
        The parsed report.

    Raises:
        ValidationError: If the JSON does not match the kubescape format.
    """
    return KubescapeReport.model_validate_json(text)


def parse_accepted(text: str) -> list[AcceptedFinding]:
    """Parse the accepted findings file.

    Args:
        text: The TOML of the file.

    Returns:
        The accepted findings.

    Raises:
        TOMLDecodeError: If the text is not valid TOML.
        ValidationError: If an entry misses a field or has a bad value.
    """
    return AcceptedFindings.model_validate(tomllib.loads(text)).accepted


def is_section_5(control_name: str) -> bool:
    """Tell whether a kubescape control belongs to CIS Section 5.

    Args:
        control_name: A kubescape control name, such as `CIS-5.1.2 Minimize access to secrets`.

    Returns:
        True for a Section 5 control.
    """
    return control_name.startswith(SECTION_PREFIX)


def parse_cis_numbers(control_name: str) -> list[int]:
    """Parse the numbers of a CIS ID, as a sort key that puts CIS-5.1.2 before CIS-5.1.10.

    Args:
        control_name: A kubescape control name or a text that starts with a CIS ID.

    Returns:
        The numbers of the CIS ID.
    """
    match = re.match(r"CIS-([\d.]+)", control_name)
    return [int(part) for part in match[1].split(".") if part] if match else []


def count_kubescape(report: KubescapeReport) -> ControlCounts:
    """Count the Section 5 controls of the framework by their overall status.

    Args:
        report: The parsed kubescape report.

    Returns:
        The control counts.
    """
    statuses = Counter(control.status for control in report.summary.controls.values() if is_section_5(control.name))
    return ControlCounts(
        framework=", ".join(framework.name for framework in report.summary.frameworks),
        passed=statuses["passed"],
        failed=statuses["failed"],
        skipped=statuses["skipped"],
    )


def list_failures(report: KubescapeReport) -> list[Failure]:
    """List every Section 5 control that failed, with its resource.

    Args:
        report: The parsed kubescape report.

    Returns:
        The failures, in report order.

    Raises:
        ValueError: If a result names a resource that the report does not contain.
    """
    resources = {resource.resource_id: resource.kubernetes_object for resource in report.resources}
    found = []
    for result in report.results:
        if result.resource_id not in resources:
            msg = f"kubescape result for unknown resource {result.resource_id!r}"
            raise ValueError(msg)
        found += [
            Failure(control=control.name, resource=resources[result.resource_id])
            for control in result.controls
            if control.status.status == "failed" and is_section_5(control.name)
        ]
    return found


def classify_owner(resource: KubernetesObject, namespace: str) -> Owner:
    """Decide who can act on a finding for a resource.

    Args:
        resource: The scanned resource.
        namespace: The namespace of the SRDP deployment.

    Returns:
        The SRDP core when the resource or one of its related objects is in
        that namespace, is that namespace, or belongs to the srdp Helm
        release. Otherwise the operator of the cluster.
    """
    for candidate in (resource, *resource.related_objects):
        if (
            candidate.object_namespace == namespace
            or (candidate.kind == "Namespace" and candidate.object_name == namespace)
            or candidate.metadata.annotations.get(HELM_RELEASE_ANNOTATION) == SRDP_RELEASE
        ):
            return Owner.CORE
    return Owner.CLUSTER


def describe_resource(resource: KubernetesObject) -> str:
    """Name a resource as `Kind namespace/name`, with its related objects.

    Args:
        resource: The scanned resource.

    Returns:
        A short label for the summary.
    """
    name, namespace = resource.object_name, resource.object_namespace
    label = f"{resource.kind} {namespace}/{name}" if namespace else f"{resource.kind} {name}"
    if resource.related_objects:
        label += " (" + ", ".join(describe_resource(related) for related in resource.related_objects) + ")"
    return label


def group_failures_by_owner(report: KubescapeReport, namespace: str) -> dict[Owner, dict[str, list[str]]]:
    """Group the failed resources by owner and control.

    Args:
        report: The parsed kubescape report.
        namespace: The namespace of the SRDP deployment.

    Returns:
        For each owner with a failure, the failed resources per control name.
    """
    failed: defaultdict[Owner, defaultdict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for failure in list_failures(report):
        owner = classify_owner(failure.resource, namespace)
        failed[owner][failure.control].append(describe_resource(failure.resource))
    return {owner: dict(controls) for owner, controls in failed.items()}


def find_unaccepted_findings(report: KubescapeReport, accepted: list[AcceptedFinding], today: date) -> list[Finding]:
    """List the failures that no unexpired accepted finding covers.

    Args:
        report: The parsed kubescape report of the chart.
        accepted: The accepted findings.
        today: The date of the check. An entry accepts nothing from its expiry date on.

    Returns:
        Each uncovered failure, in CIS order.
    """
    covered = {
        Finding(control=entry.control, resource=resource)
        for entry in accepted
        if entry.expires > today
        for resource in entry.resources
    }
    found = {failure.to_finding() for failure in list_failures(report)} - covered
    return sorted(found, key=lambda finding: (parse_cis_numbers(finding.control), finding.resource))


def render_summary(report: KubescapeReport, counts: ControlCounts, namespace: str) -> str:
    """Render the Section 5 counts and the failed controls per owner as Markdown.

    Args:
        report: The parsed kubescape report.
        counts: The Section 5 control counts of the report.
        namespace: The namespace of the SRDP deployment.

    Returns:
        The Markdown summary.
    """
    lines = [
        "# CIS Kubernetes Benchmark, Section 5",
        "",
        "| Framework | Controls passed | Controls failed | Controls skipped |",
        "|:---|---:|---:|---:|",
        f"| {counts.framework} | {counts.passed} | {counts.failed} | {counts.skipped} |",
    ]
    failed = group_failures_by_owner(report, namespace)
    for owner in Owner:
        lines += ["", f"## Failed: {owner.value}", ""]
        controls = failed.get(owner, {})
        for name in sorted(controls, key=parse_cis_numbers):
            lines.append(f"- {name}")
            lines += [f"    - {resource}" for resource in controls[name]]
    return "\n".join(lines) + "\n"


def log_counts(counts: ControlCounts) -> None:
    """Log the Section 5 control counts of a report.

    Args:
        counts: The Section 5 control counts.
    """
    logger.info(
        "kubescape %s, Section 5: %d controls passed, %d failed, %d skipped",
        counts.framework,
        counts.passed,
        counts.failed,
        counts.skipped,
    )


def summarize(results: Path, namespace: str) -> None:
    """Write `summary.md` in a results folder of `just cis-bench`.

    Args:
        results: The results folder.
        namespace: The namespace of the SRDP deployment.
    """
    report = parse_kubescape((results / KUBESCAPE_FILE).read_text())
    counts = count_kubescape(report)
    (results / SUMMARY_FILE).write_text(render_summary(report, counts, namespace))
    log_counts(counts)
    logger.info("Summary written to %s", results / SUMMARY_FILE)


def check(report_file: Path, accepted_file: Path) -> int:
    """Check a chart scan against the accepted findings file.

    Args:
        report_file: The kubescape JSON of the chart scan.
        accepted_file: The accepted findings file.

    Returns:
        0 when every failure is accepted, 1 otherwise.
    """
    report = parse_kubescape(report_file.read_text())
    log_counts(count_kubescape(report))
    today = datetime.now(UTC).date()
    unaccepted = find_unaccepted_findings(report, parse_accepted(accepted_file.read_text()), today)
    for finding in unaccepted:
        logger.error("Not accepted: %s", finding)
    if unaccepted:
        logger.error(
            "%d findings are new or their acceptance expired. Fix them, or add them to %s with a reason and an expiry date.",
            len(unaccepted),
            accepted_file,
        )
        return 1
    logger.info("Every failed Section 5 control is accepted in %s.", accepted_file)
    return 0


def main() -> int:
    """Run the `summary` or the `check` command.

    Returns:
        The exit code of the command.
    """
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    summary_parser = commands.add_parser("summary", help="write summary.md for a live scan")
    summary_parser.add_argument("results", type=Path, help="the results folder of just cis-bench")
    summary_parser.add_argument("namespace", help="the namespace of the SRDP deployment")
    check_parser = commands.add_parser("check", help="check a chart scan against the accepted findings")
    check_parser.add_argument("report", type=Path, help="the kubescape JSON of the chart scan")
    check_parser.add_argument("accepted", type=Path, help="the accepted findings file")
    args = parser.parse_args()
    if args.command == "summary":
        summarize(args.results, args.namespace)
        return 0
    return check(args.report, args.accepted)


if __name__ == "__main__":
    raise SystemExit(main())

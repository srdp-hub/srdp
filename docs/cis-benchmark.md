---
title: CIS Kubernetes Benchmark
icon: lucide/clipboard-check
---

# CIS Kubernetes Benchmark

The [CIS Kubernetes Benchmark](https://www.cisecurity.org/benchmark/kubernetes) is a set of configuration checks for a Kubernetes cluster and the workloads on it.
SRDP checks its core against Section 5 of the benchmark, so that we know the core is safe on any cluster.
This page explains the checks, records the result and says who can act on each finding.
It is a measurement, so SRDP makes no claim of compliance with the benchmark.

## Scope

The benchmark has five sections.

| Section | What it checks | Owner |
|:---|:---|:---|
| 1. Control plane | The API server, the controller manager and the scheduler | The operator of the cluster |
| 2. etcd | The database of the cluster | The operator of the cluster |
| 3. Control plane configuration | Authentication and audit logging | The operator of the cluster |
| 4. Worker nodes | The kubelet and the files on each node | The operator of the cluster |
| 5. Policies | RBAC, pod security, service account tokens, Secrets and NetworkPolicies | The SRDP core |

The core boundary that [PR #196](https://github.com/srdp-hub/srdp/pull/196) proposes in ADR-0017 gives the cluster to the operator.
A managed Kubernetes service runs and checks sections 1 to 4 for its customers.
The Helm chart ships everything that Section 5 checks, so SRDP checks that section itself.

## The Two Checks

| Check | Command | Where it runs | What it scans | Result |
|:---|:---|:---|:---|:---|
| Chart check | `just cis-chart` | In CI on every pull request that changes the chart, and on your machine | The chart, rendered with its default values | Fails on a finding that is not accepted |
| Live scan | `just cis-bench` | On your machine, against the kind stack | The deployed stack, through the Kubernetes API | Report only |

The chart check needs no cluster, and it shows what SRDP ships.
The live scan also shows the objects that exist only in a running cluster, such as the `srdp` namespace and its `default` service account.

Both checks use the kubescape image and the CIS framework that the `Justfile` pins.
The framework is built into the image.
kubescape downloads no controls, does not check for updates and reports nothing to a backend.
Its container has no capabilities and a read-only root filesystem.
A test enforces the digest of the kubescape image, and Renovate proposes its updates.

### Run the Chart Check

Prerequisites:

- Docker and Helm are installed, as [Prerequisites](01-prerequisites.md) describes.
- The subcharts are fetched with `just chart-deps`.

Procedure:

1. Run `just cis-chart`.
2. Read the findings in the output.

The results are in `cis-results/chart/`.
CI uploads the findings to the Security tab of GitHub for each pull request from this repository, for `main` and for the daily schedule.
The locations of these findings point into the rendered chart, which is not in the repository.

### Accept a Finding

The chart check fails on each failed control that `deploy/kubernetes/cis-accepted-findings.toml` does not accept.

Procedure:

1. Fix the finding in the chart if you can.
2. If you cannot fix it now, add the control and the resource to the file.
3. Write a reason that names the issue that fixes the finding.
4. Set an expiry date that is at most three months ahead.

```toml
[[accepted]]
control = "CIS-5.1.2"
resources = ["ServiceAccount/srdp-traefik"]
reason = "Traefik reads Secrets through a ClusterRole that covers every namespace."
expires = 2027-03-15
```

From its expiry date on, the entry accepts nothing, and the check fails again.

### Run the Live Scan

Prerequisites:

- Docker runs on your machine, as [Prerequisites](01-prerequisites.md) describes.
- The kind stack is deployed with `just local-deploy`.

Procedure:

1. Run `just cis-bench`.
2. Open `summary.md` in the newest folder in `cis-results/`.

The command stops before it changes anything when the `srdp` release is not deployed.
The command does not fail on findings.
It fails only when kubescape cannot run.

The results folder holds `kubescape.json`, `versions.txt` and `summary.md`.
Git ignores the folder.
kubescape replaces Secret values with a mask, but its output still names every Secret, so keep the folder on your machine.
The kubeconfig reaches the container through standard input and is never written to the host.

The summary gives each finding an owner.
A finding belongs to the SRDP core when the resource or a related object meets one of these conditions.

- It is in the `srdp` namespace.
- It is the `srdp` namespace.
- It belongs to the `srdp` Helm release.

Every other finding belongs to the operator of the cluster.

## Baseline of 2026-12-15

The baseline uses the chart of commit `246c751`.
The live scan ran on a fresh install on kind v0.33.0 with Kubernetes v1.37.0.
No CIS benchmark covers Kubernetes 1.37 yet, so kubescape runs the newest benchmark that it ships.

| Check | Controls passed | Controls failed | Controls skipped |
|:---|---:|---:|---:|
| Chart check | 23 | 4 | 2 |
| Live scan | 6 | 24 | 4 |

The rendered chart has no Namespace object, so the chart check passes the Pod Security controls (5.2) and the NetworkPolicy control (5.3.2) without a real test.
The live scan checks the `srdp` namespace itself, and it also sees the RBAC defaults that kubeadm creates.
kubescape skips a control when it needs host data or a manual review.

## Findings That the SRDP Core Owns

| Theme | CIS controls | Affected resources | Chart check | Action |
|:---|:---|:---|:---|:---|
| Pod Security Admission | 5.2.1, 5.2.2, 5.2.6 to 5.2.12 | The `srdp` namespace | Live scan only | A follow-up issue adds the labels. The namespace has no `pod-security.kubernetes.io` labels, so no admission control enforces a Pod Security profile. The chart does not create the namespace, so the issue also decides who sets the labels. |
| Service account tokens | 5.1.5, 5.1.6 | 20 workloads and the `default` service account | Accepted | A follow-up issue turns off the token where a workload does not need it. Apps such as `api`, `hub` and `streamlit` never call the Kubernetes API. Dagster and Traefik need their tokens. |
| Secrets as environment variables | 5.4.1 | 14 workloads in the chart, 16 in the live scan | Accepted | Issue #165 delivers the secrets as files. |
| Traefik access to Secrets | 5.1.2 | The `srdp-traefik-srdp` ClusterRole | Accepted | A follow-up issue limits the ClusterRole to the `srdp` namespace. Traefik can read Secrets in every namespace now. |
| Security context settings | 5.6.3 | 22 workloads | Accepted | A follow-up issue reviews which settings apply. kubescape fails a workload when any of 15 settings is unset, such as `seLinuxOptions` or `supplementalGroups`. CIS marks 5.6.3 as a manual check. |
| Namespace boundaries | 5.6.1 | The `srdp` namespace | Live scan only | No action is necessary. kubescape lists every namespace for a manual review. SRDP keeps a deployment in its own namespace by design. |

## Gaps That the Benchmark Does Not Show

- CIS-5.3.2 passes in the live scan because the Bitnami PostgreSQL chart adds a NetworkPolicy to the namespace.
  The check only needs one policy in each namespace, so it does not show that the other workloads have none.
  ADR-0013 in PR #196 proposes NetworkPolicies between the SRDP workloads.
- CIS has no control for resource limits.
  Only the PostgreSQL containers have limits.
- The PostgreSQL subchart runs a root init container to set volume permissions.
  Issue #123 tracks the replacement of that subchart.
- The chart check uses the default values.
  The values of a deployment can change what the chart renders.

## Findings of the Cluster Operator

The live scan finds the cluster-admin bindings of kubeadm (`system:masters`, `kubeadm:cluster-admins`) and the system roles of the controller manager and the API server.
They fail CIS-5.1.1 to 5.1.4 and 5.1.8 to 5.1.13.
The operator of the cluster owns them, and a managed Kubernetes service sets them for its customers.

SRDP does not scan sections 1 to 4.
The operator or the managed service runs those checks, for example with kube-bench.

## Scope and Limits

- This page covers the Kubernetes target only.
  The CIS Docker Benchmark for the Docker Compose stack is a separate topic.
- kubescape runs without its node agent, so it has no host data.
- kubescape runs a benchmark for an older Kubernetes version than the pinned kind node image uses.
- The checks show what the manifests request.
  Tests that show enforcement, such as a privileged pod that the `restricted` profile rejects, are follow-ups of #202.

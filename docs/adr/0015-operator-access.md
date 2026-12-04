---
status: proposed
date: 2026-12-02
decision-makers: Thomas Start
---

# Operator access in the core

## Context and Problem Statement

Operators repair the platform, run backfills and change data with the read-write Dagster.
[ADR-0014](./0014-ingress-and-login.md) gives the read-write Dagster no route, so operators need another way in.

Zitadel runs inside the platform.
If operator access depended on Zitadel, a broken platform would also lock the operators out of the tools they need to repair it.

The CI of the core builds and publishes releases from a public repository, and a pull request can run code in CI.

How operators reach the Kubernetes API or the Compose host is a choice of the deployment, as [ADR-0017](./0017-core-platform-and-reference-deployments.md) decides.
This ADR records what the core requires from every operator path.

## Considered Options

1. Operator access through the Kubernetes API or the host, without Zitadel.
2. Operator access through the login of the apps.
3. An operator VPN in the core.

## Decision Outcome

Chosen option: "Operator access through the Kubernetes API or the host, without Zitadel", because it keeps working when the login fails, and every deployment already has that access.

### How operators get in

- On Kubernetes, an operator uses `kubectl` with the kubeconfig of the deployment. `kubectl port-forward` opens the read-write Dagster and the other operator tools.
- On Compose, an operator uses a shell on the host and the Dagster CLI in the containers.
- No operator path depends on Zitadel. The login only protects browser routes.
- A reference deployment can add a browser route for operators, such as the private Traefik in [ADR-0019](./0019-scaleway-reference-deployment.md). `kubectl port-forward` must keep working next to it.
- How operators reach the Kubernetes API is a choice of the deployment, such as a mesh, a VPN or an IP allowlist.

### CI of the core

- The CI of the core holds no cloud or cluster credentials, and it gets no cloud identity.
- It builds, tests and publishes the releases of [ADR-0016](./0016-releases-and-delivery.md). Its write access is limited to the release artifacts on ghcr.io and PyPI.

### Pipelines that change infrastructure

- No long-lived cloud credential lives in GitHub.
- A pipeline that can change the infrastructure of an operator belongs to a reference deployment. It acts only on the folder of that reference deployment under `reference-deployments/`, as [ADR-0017](./0017-core-platform-and-reference-deployments.md) decides.
- Such a pipeline needs the approval of the owners of that folder in `CODEOWNERS`. The approval of a core maintainer alone does not let it plan or apply.
- The cloud decides where the pipeline runs. Scaleway IAM cannot trust the OIDC token that GitHub gives each job, so the Scaleway reference deployment keeps its keys on its own Atlantis VM.
- On a cloud that trusts that token, such as Azure, a GitHub workflow can get a short-lived identity instead. It gets that identity only through a protected GitHub environment that the code owners of the folder approve.

### Consequences

- Good, because operators can repair the platform when Zitadel or the login is broken.
- Good, because the core needs no extra component for operator access.
- Good, because a compromised workflow in the core repository cannot change an environment without the approval of the owners of a reference folder.
- Good, because one rule covers a cloud with long-lived keys and a cloud with OIDC federation, so the rule does not name a cloud.
- Bad, because a pull request can change the workflow file that runs for it, so the reviewer of a protected environment must read that file before the approval.
- Bad, because a port-forward skips the login and the role check, so the Kubernetes RBAC of the deployment is the only control.
- Bad, because every operator needs `kubectl` access or a shell on the Compose host.
- Bad, because the audit of operator actions depends on the audit logs of the Kubernetes API or of the host.

## Pros and Cons of the Options

### Operator access through the login of the apps

- Good, because operators use the same identity as in the apps.
- Bad, because a broken Zitadel locks the operators out of the tools they need to repair it.

### An operator VPN in the core

- Good, because every deployment gets the same operator path.
- Bad, because the operator network differs per deployment, such as Headscale on Scaleway or a VPN of the customer.
- Bad, because Compose on a single host gains nothing from it.

## Related

#40 (access model), [ADR-0002](./0002-api-and-access-strategy.md) (zero trust), [ADR-0014](./0014-ingress-and-login.md) (ingress and login), [ADR-0016](./0016-releases-and-delivery.md) (releases and delivery), [ADR-0017](./0017-core-platform-and-reference-deployments.md) (core and reference deployments), [ADR-0019](./0019-scaleway-reference-deployment.md) (Scaleway reference deployment).

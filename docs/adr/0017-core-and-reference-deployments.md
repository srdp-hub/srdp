---
status: proposed
date: 2026-11-20
decision-makers: Yannick Vinkesteijn, Thomas Start
---

# Core platform and reference deployments

## Context and Problem Statement

SRDP runs on Docker Compose and Kubernetes, and the goal is that one command deploys it with the settings in `srdp.toml`.
Every real deployment also depends on things around SRDP, such as a host or a cluster, a network, DNS, PostgreSQL, storage, credentials and a way to roll out new versions.
[ADR-0001](./0001-platform-architecture-and-distribution.md) calls OpenTofu provisioning tooling and leaves it out of scope.
[ADR-0006](./0006-deployment-and-project-isolation-model.md) makes the deployment the isolation unit, but it does not say where the deployment ends.

The repository shows that gap today.
One repository holds the Python package, the platform images, the Compose stack, the chart and the infrastructure code.
The OpenTofu modules for Scaleway sit in `deploy/opentofu/scaleway/`, next to a GCP tree in `deploy/opentofu/gcp/`.
The `scaleway`, `prod-*` and `build-and-push` recipes in the `Justfile` target one cloud.
The Scaleway runbook is part of the core documentation.
So a change for one environment looks like a change to the platform, and there is no rule to decide whether a provider choice may change a chart template or a default.

Deployment code in core makes SRDP responsible for every cloud provider it contains.
Each provider then needs tests, updates and support on every release, and each new provider adds to that work.
If every cloud service, secret manager and maintenance tool becomes a core dependency, the maintainers must test each combination.
That work competes with project onboarding, pipeline execution and the API.

Deployment code in core also makes a strict boundary between the platform and cloud-specific code hard to keep.
Provider choices drift into chart templates, defaults and recipes, as the `build-and-push` recipe with its Scaleway paths shows.
Other operators then inherit choices that were made for one cloud.

A team that deploys SRDP for the first time still needs a working example of how the parts fit together.

## Considered Options

1. A written boundary at the edge, with reference deployments under `reference-deployments/<provider>/` in this repository.
2. A written boundary at the edge, with reference deployments in their own repository.
3. No written boundary, so each pull request decides for itself.
4. Supported cloud providers inside the core, with provider modules in the chart and the Justfile.

## Decision Outcome

Chosen option: "A written boundary at the edge, with reference deployments under `reference-deployments/<provider>/` in this repository", because the boundary keeps the core cloud-independent, and one repository keeps a core change and its reference update in one review while the team is small.

### What core is

Core is the software every SRDP deployment gets.
It is the library in `src/srdp/`, the services in `services/`, the platform images, the Compose stack, the Helm chart, `srdp-setup` and the credential names and keys in `deploy/secrets.toml`.
Core meets these requirements.

- Core depends on no specific cloud provider.
- Operators deploy the same versioned SRDP release in every environment, and only the deployment configuration changes between environments.
- Core connects to services in the operator's environment through standard interfaces, such as the PostgreSQL protocol, the S3 API and credentials with fixed names.
- Core manages its own workloads inside the SRDP namespace or the Compose stack.

### SRDP at the edge

The edge is where SRDP connects to services that the operator manages.
At each point of the edge, core defines a contract and the operator chooses how to meet it.

| Area | Core contract | Operator choice and duty |
|:---|:---|:---|
| Secrets | Which credentials each workload needs, by fixed name, and how setup validates them | How to supply them, with or without a secret manager, and how to rotate them |
| PostgreSQL | The connection, the TLS trust and the privileges that setup needs | In-cluster or managed, and the backups and restores of the platform state |
| Storage | Local storage or the S3 API, with separate read and write access per workload | The storage backend, and the recovery of the data files together with the catalog |
| Monitoring | The signals and owners of [ADR-0003](./0003-data-catalog-lineage-and-observability.md), and which logs and metrics core exposes | How to collect them and who receives alerts |
| Upgrades | Versioned artifacts and migration instructions | When to deploy a release, and whether to use GitOps |
| Maintenance access | User and admin operations stay separate, and no standing vendor or developer account exists | Who gets access, through which path, and how each grant is approved, logged and revoked |

The figure shows a Kubernetes deployment.
The inner box holds the SRDP workloads and the Secrets they read inside the namespace.
The outer box holds the environment that the operator maintains, including the services it buys from a provider.

```mermaid
flowchart TB
  subgraph operator["Operator environment"]
    deploy["Deployment via Helm"]
    gitops["GitOps controller (optional)"]
    vault["External secret manager (optional)"]
    entry["DNS and load balancer"]
    pg[("Managed PostgreSQL")]
    s3[("S3-compatible storage")]

    subgraph core["SRDP core in the Kubernetes namespace"]
      edge["Traefik, OAuth2-Proxy and Zitadel"]
      setup["SRDP setup Job"]
      runs["Dagster runs"]
      api["Query API"]
      secrets["Named Kubernetes Secrets"]
    end

    gitops -. reconciles .-> deploy
    deploy -->|installs or updates| core
    vault -. supplies credentials .-> secrets
    secrets -->|bootstrap credentials| setup
    entry -->|HTTPS| edge
    edge -->|authenticated requests| api
    setup -->|provisions databases and roles| pg
    runs -->|writes catalog metadata| pg
    runs -->|writes data files| s3
    api -->|reads catalog metadata| pg
    api -->|reads data files| s3
  end
```

In this example the operator supplies PostgreSQL and S3 storage, and core defines which workloads may read or write each service.
An operator can also install the chart directly and create the Secrets by hand, without a GitOps controller or a secret manager.

### Reference deployments

A reference deployment shows one way to meet the core contracts in one concrete environment.
It is an example with its own owners, outside the support promise of the core.
SRDP supports the core contracts on Compose and Kubernetes, and it does not support each cloud provider.
It sets chart values and adds its own components next to the chart.
It never changes a chart template or a default of the core.
When a reference deployment needs something new from the core, that need becomes a core issue, and the result is cloud-neutral.
An optional integration starts disabled.
A protection that every installation needs applies by default.
The Scaleway deployment is the first reference deployment.

Three rules decide where a choice belongs.

- A choice that every deployment needs to be secure by default belongs to the core.
- A choice that must work the same on Compose and Kubernetes belongs to the core.
- A choice that names a cloud, a network outside SRDP, a load balancer, a mesh, a CI system, a secret store or a promotion flow belongs to a reference deployment.

### What a reference deployment depends on

A reference deployment depends only on a pinned SRDP release.

- Published today: the platform images on ghcr.io and the Python package on PyPI.
- Available in the tagged source of the release: the Helm chart, the Compose stack and the credential names and keys in `deploy/secrets.toml`.
- Proposed: the Helm chart as an OCI artifact on ghcr.io, with the same version as the images. Publishing it is a core issue.
- Stable interfaces: the chart values, the IngressClass `srdp-traefik` and the Service names of the chart.

A core change that a reference needs is checked against that reference before the release, for example with a release candidate.
After the release, a reviewed pull request moves the pin of the reference.

### Where reference deployments live

Reference deployments live under `reference-deployments/<provider>/` in this repository, such as `reference-deployments/scaleway/`.

- Each folder holds the code, the documentation, the ADRs and the tests of one reference deployment, outside the core chart, its defaults and the core documentation.
- A reference deployment pins an SRDP release and has no version, tag or release cycle of its own.
- Changes that touch only a reference need no SRDP release, and SRDP core has no dependency on any reference.
- Pushes, tags and pull requests in this repository never deploy an SRDP environment. Operators deploy reviewed release pins from their own environment configuration.
- No workflow in this repository holds credentials or identities for an operator's infrastructure.
- Environment values, such as tfvars, project IDs and IP allowlists, stay out of Git, and secrets stay in the secret store of the environment.
- `CODEOWNERS` routes the review of each reference folder to its owners, and the core maintainers review every core path.

These parts move to `reference-deployments/scaleway/`.

- The folders `deploy/scaleway/` and `deploy/opentofu/scaleway/`.
- The Scaleway overlays in `deploy/gitops/`. The shared GitOps base moves to `reference-deployments/` next to the provider folders.
- The `scaleway` and `prod-*` recipes in the `Justfile`, with their variables.
- The Scaleway runbook `docs/06-deployment.md`, its ADRs and its diagrams.

The `build-and-push` recipe uses Scaleway paths today, and core replaces it with a recipe that pushes to the registry in `srdp.toml`.
The GCP tree in `deploy/opentofu/gcp/` moves to `reference-deployments/gcp/`, and it becomes a reference deployment only when it has an owner and a working deployment.
Live environment values are separated from sample inputs before the move.

New reference work goes to `reference-deployments/<provider>/` from the start, and no reference ADR enters the core documentation.
A separate repository can follow when a reference deployment gets its own maintainers or its own release cadence.
The boundary and the release contract stay the same after such a move.

### Consequences

- Good, because a review can test each change against the contracts in the edge table.
- Good, because the operator duties are written down, so a new deployment does not reopen the boundary.
- Good, because SRDP supports the core contracts and does not take responsibility for each cloud provider.
- Good, because a reference deployment uses SRDP through a pinned release, the same way any adopter does.
- Good, because one pull request can change a core contract and the reference that uses it.
- Good, because the move needs no new repository and does not wait for the chart to be published.
- Bad, because the core repository still holds cloud names, so the boundary depends on review.
- Bad, because a reference deployment can depend on files outside the release contract without the build noticing it.

## Pros and Cons of the Options

### Reference deployments in their own repository

- Good, because the repository split enforces the boundary, and a reference can only use what a release publishes.
- Good, because the core repository holds no cloud names.
- Bad, because a change to a core contract needs a coordinated change in another repository.
- Bad, because the documentation is spread over two repositories.
- Bad, because the reference needs the chart from a published artifact or from a tagged checkout of another repository.

### No written boundary

- Good, because it needs no ADR.
- Good, because it keeps flexibility while the requirements emerge.
- Bad, because every provider change reopens the discussion about the boundary.

### Supported cloud providers inside the core

- Good, because an operator on a supported cloud gets a complete setup from one repository.
- Bad, because SRDP becomes responsible for every provider, and the maintainers must test each one on every release.
- Bad, because provider code in the core makes a strict boundary between the platform and cloud-specific choices hard to keep.
- Bad, because operators on other clouds or on-premises get a weaker product than the supported ones.

## Not verified

- The edge contracts describe the intended state.
- ADR-0003 sets the signals and their owners, and the list of metrics that core exposes is not specified yet.
- The chart configures `verify-full` with a CA for one database client. A general trust contract for an external PostgreSQL waits for #123.
- Whether Renovate updates an exact chart version in a Flux `HelmRelease` that reads an OCI repository on ghcr.io.

## Related

#60 (OIDC bootstrap), #69 (generate the platform secrets), #86 (plugin structure for deployment providers), #123 (PostgreSQL without Bitnami), #165 (credentials as files), [ADR-0001](./0001-platform-architecture-and-distribution.md) (platform architecture), [ADR-0003](./0003-data-catalog-lineage-and-observability.md) (observability), [ADR-0006](./0006-deployment-and-project-isolation-model.md) (deployment as the isolation unit), [ADR-0018](./0018-deployment-target-support.md) (support for Compose and Kubernetes).

---
status: proposed
date: 2026-12-03
decision-makers: Thomas Start, Yannick Vinkesteijn
---

# Core platform and reference deployments

## Context and Problem Statement

SRDP runs on two targets, Docker Compose and Kubernetes, and one command deploys it with the settings in `srdp.toml`.
Every real deployment also makes choices that SRDP does not make for it.
Examples are the cloud, the network, the load balancers, the way operators get in and the way a new version reaches an environment.

The first versions of ADR-0013 to ADR-0016 described these choices for Scaleway.
The review of PR #150 showed that some of them also changed the core, so every deployment would get them.
The examples were a second Traefik inside the chart, new `srdp-setup` behaviour for the admin role, and a promotion flow that used the tags of the SRDP repository.
No ADR states where the core ends, so each of these points turned into a discussion about the boundary itself.
[ADR-0001](./0001-platform-architecture-and-distribution.md) calls OpenTofu provisioning tooling and leaves it out of scope.
[ADR-0006](./0006-deployment-and-project-isolation-model.md) makes the deployment the isolation unit, and it does not say where the deployment ends.

Deployment code in the core makes SRDP responsible for every cloud provider in it.
Each provider then needs tests, updates and support on every release, and that work competes with project onboarding, pipeline execution and the API.
Provider choices also drift into the core.
An example is the `kubeconfig` path at the top of the `Justfile`, which points into `deploy/opentofu/scaleway/`.
Other operators then inherit choices that were made for one cloud.
A team that deploys SRDP for the first time still needs a working example of how the parts fit together.

PR #194 proposed the same boundary with the reference deployments in this repository.
It also wrote down what SRDP expects from the operator.
This ADR combines PR #150 and PR #194.
It draws the boundary, states the duties of the operator and decides where the reference deployments live.
[ADR-0013](./0013-platform-state-and-network-needs.md) to [ADR-0016](./0016-releases-and-delivery.md) now record the core side of those topics.
[ADR-0018](./0018-deployment-target-support.md) decides how the core supports Compose and Kubernetes.
[ADR-0019](./0019-scaleway-reference-deployment.md) holds every decision of the Scaleway reference deployment.

## Considered Options

1. A written boundary, with the reference deployments in their own repository.
2. A written boundary, with the reference deployments under `reference-deployments/<provider>/` in this repository.
3. No written boundary, and each pull request decides for itself.
4. Supported cloud providers inside the core, with provider modules in the chart and the `Justfile`.

## Decision Outcome

Chosen option: "A written boundary, with the reference deployments under `reference-deployments/<provider>/` in this repository", because the boundary keeps the core cloud-independent, and one repository keeps the core and its reference deployments in one place while the team is small.

### Definitions

The core is everything that every SRDP deployment gets.
It consists of the library in `src/srdp/`, the services in `services/`, the Helm chart, the Compose stack, `srdp-setup` and the list of Secrets in `deploy/secrets.toml`.
The core meets four requirements.

- The core depends on no specific cloud provider.
- Every environment runs the same versioned SRDP release, and only the deployment configuration changes between environments.
- The core connects to the services of the operator through standard interfaces, such as the Postgres protocol, the S3 API and credentials with fixed names.
- The core manages its own workloads inside the SRDP namespace or the Compose stack.

The operator is the team that runs a deployment and maintains its environment.

A reference deployment runs the core in one concrete environment.
It holds what that environment chooses on top of the core.
That covers the cloud resources, the network, the load balancers, the operator access, the managed services, the secret store, GitOps, CI and the promotion of versions.
A reference deployment is an example with its own owners, outside the support promise of the core.
SRDP supports the core contracts on Compose and Kubernetes, and it does not support each cloud provider.

### The rule

- A reference deployment sets chart values and adds its own components next to the chart.
- A reference deployment never changes a chart template or a default of the core.
- When a reference deployment needs something new from the core, that need becomes a core issue, and the result is cloud-neutral.
- An optional integration starts disabled, so other deployments do not change.
- A protection that every installation needs applies by default, such as the NetworkPolicies between SRDP workloads in ADR-0013.
- A choice that every deployment needs to be secure by default belongs to the core.
- A choice that must work the same on Compose and Kubernetes belongs to the core.
- A choice that names a cloud, a network, a load balancer, a mesh, a CI system, a secret store or a promotion flow belongs to a reference deployment.

### The release contract

A reference deployment depends only on what an SRDP release publishes.

- The chart as an OCI artifact on ghcr.io, with the same version as the images.
- The platform images on ghcr.io.
- The chart values.
- The Secrets with fixed names from `deploy/secrets.toml`.
- The IngressClass `srdp-traefik` and the Service names `srdp-<component>`.

Today a release publishes the Python package and the images, while publishing the chart is a core issue that ADR-0016 decides.
Until then a reference deployment reads the chart from this repository at a release tag.

### SRDP at the edge

The edge is where SRDP connects to the services that the operator manages.
At each point of the edge, the core defines a contract, and the operator chooses how to meet it.
These duties apply to every operator, with or without a reference deployment.

| Area | Core contract | Operator duty |
|:---|:---|:---|
| Secrets | The core names every credential that a workload needs, and setup validates them. | The operator supplies the credentials, with or without a secret manager, and rotates them. |
| Postgres | The core defines the connection, the TLS trust and the privileges that setup needs. | The operator chooses an in-cluster or a managed Postgres, and backs up and restores the platform state. |
| Storage | The core uses local storage or the S3 API, with separate read and write access per workload. | The operator chooses the storage backend, and recovers the data files together with the catalog. |
| Monitoring | The core exposes the signals of [ADR-0003](./0003-data-catalog-lineage-and-observability.md) as logs and metrics. | The operator collects them and decides who receives the alerts. |
| Upgrades | The core publishes versioned artifacts and migration instructions, as ADR-0016 decides. | The operator decides when to deploy a release, and whether to use GitOps. |
| Maintenance access | The core keeps user and admin operations apart, and no standing vendor or developer account exists. Operator access does not depend on Zitadel (ADR-0014, ADR-0015). | The operator decides who gets access and through which path, and approves, logs and revokes each grant. |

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

In this example the operator supplies Postgres and S3 storage, and the core defines which workloads may read or write each service.
An operator can also install the chart directly and create the Secrets by hand, without a GitOps controller or a secret manager.

### What goes where

| Topic | Core | Reference deployment |
|:---|:---|:---|
| Ingress | One Traefik with the IngressClass `srdp-traefik` for the routes behind the login | Optional extra entries, such as a private Traefik for operator tools |
| Read-write Dagster | No route, so operators use `kubectl port-forward` or the Dagster CLI | A browser route for operators, if the deployment wants one |
| NetworkPolicy | Policies that allow only the connections between SRDP workloads, on by default (ADR-0013) | Policies for its own components and for the traffic to external services |
| Internal secrets | Generated once by SRDP (#69) and delivered as files (#165) | A backup in the secret manager of the deployment |
| External secrets | The fixed names in `deploy/secrets.toml` | The values, for example from OpenTofu through External Secrets |
| Secret manager | The core reads only Secrets with fixed names, so every secret manager works. | The deployment chooses the secret manager and syncs it into the cluster. |
| Login fallback | Operator access does not depend on Zitadel, and two admins use MFA (ADR-0014). | The deployment adds a fallback and a runbook for each kind of login failure. |
| Login | One redirect URI on `auth.<domain>` and the admin role (#60, #69) | The domain and the hostnames |
| Postgres | In the cluster by default (#123), or an external Postgres | The choice of a managed database |
| GitOps | None, because the chart installs with `helm` or any GitOps tool | Flux, External Secrets and the cluster leaves |
| Versions | Releases with a version number | The exact version that each environment pins |
| Infrastructure | None | Infrastructure provisioning, the network, the egress IP, operator access and infrastructure automation |

### A second Traefik next to the core

A reference deployment that adds a second Traefik must keep the two apart with chart values only.
[ADR-0014](./0014-ingress-and-login.md) names the two values that it sets, because Traefik v3.6 has no class filter by default.
Both are values, so they follow the rule.

### Where the reference deployments live

- The reference deployments live under `reference-deployments/<provider>/` in this repository, such as `reference-deployments/scaleway/`.
- Each folder holds the code, the documentation (including its ADRs, deployment guide and architecture views), the tests and the GitOps leaves of one reference deployment, outside the core chart, its defaults and the core documentation.
- The shared GitOps base and its root documentation live in `reference-deployments/`, so the shared layer that #38 proposed lives in one place.
- The folders also hold the SRDP demo environments. Environment values, such as tfvars, Project IDs and IP allowlists, stay out of Git, and secrets stay in the secret store of the cloud.
- `CODEOWNERS` routes the review of each reference folder to its owners, and the core maintainers review every core path.

A reference deployment uses SRDP as an adopter does.

- Every environment, dev included, pins an exact SRDP version, like a dependency that the deployment imports. The pin changes only through a reviewed pull request, which Renovate can open.
- The reference copies no code from the core. It refers to the chart and the images by their exact version, and it holds only its values and its own components.
- A reference deployment has no version, tag or release cycle of its own, because the tags of this repository are SRDP releases. It promotes an environment with a pull request that changes the leaf of that environment.
- The owners of each reference deployment test every SRDP release candidate on their stage environment. A failure there does not block an SRDP release by itself, as ADR-0016 describes.

Two rules keep deploys and cloud keys apart from the core.

- SRDP release tags and changes to the core never deploy an environment. Only a reviewed change to a leaf under `reference-deployments/` deploys the environment of that leaf.
- No long-lived cloud credential lives in GitHub. A pipeline that can change the infrastructure of an operator acts only on the folder of its reference deployment, and it needs the approval of the owners of that folder, as ADR-0015 decides.
- Such a pipeline keeps its credentials on a self-hosted runner in the operator's infrastructure, or it gets a short-lived identity through OIDC federation.
  A GitHub workflow gets that identity only through a protected GitHub environment that the code owners of the folder approve.

The goal is to move the reference deployments into their own repository as soon as a deployment works strictly from published SRDP releases without cloning this repository.
The boundary and the release contract stay the same after that split.

Because each reference deployment is meant to split out, its own ADRs, deployment guide and architecture views belong inside `reference-deployments/<provider>/docs/` instead of core `docs/adr/` or `architecture/src/`.
Core ADRs stay cloud-independent and never link outward to provider ADRs, while reference-deployment ADRs link inward to core ADRs.
Whether the Scaleway ADR and networking views move in this pull request or in the follow-up move pull request is open for discussion.

These parts move to `reference-deployments/`.

- `deploy/scaleway/` and `deploy/opentofu/scaleway/` move to `reference-deployments/scaleway/`.
- The Scaleway leaves of `deploy/gitops/` move to `reference-deployments/scaleway/`, and the shared GitOps base and `deploy/gitops/README.md` move to `reference-deployments/`.
- `deploy/opentofu/gcp/` moves to `reference-deployments/gcp/`. It gets no reference status until it has an owner.
- The `scaleway` and `prod-*` recipes in the `Justfile`, and the `kubeconfig` path that points into `deploy/opentofu/scaleway/`.
- The Scaleway deployment guide in `docs/06-deployment.md`, the Scaleway ADR (currently `ADR-0019`) and the Scaleway networking views in `architecture/src/networking*.c4`.

The move happens in this order.

1. This ADR merges together with ADR-0013 to ADR-0016, ADR-0018 and ADR-0019, all with the status proposed.
2. A follow-up pull request moves the folders, recipes, deployment guide, provider ADRs and networking views to `reference-deployments/`, and adds `CODEOWNERS` for each folder.
   Flux reads the chart from this repository at a release tag until the OCI chart is published.
3. SRDP publishes the chart as OCI on ghcr.io and the remaining release artifacts with every release, as ADR-0016 decides.
   The reference deployments then switch to the published releases.
4. Once deploying from published SRDP releases works without cloning this repository, the reference deployments move into their own repository.

### Consequences

- Good, because a review can test each change against one written rule and the contracts in the edge table.
- Good, because the duties of the operator are written down, so a new deployment does not reopen the boundary.
- Good, because SRDP supports the core contracts and does not take responsibility for each cloud provider.
- Good, because a reference deployment uses SRDP through a pinned release, the same way any adopter does.
- Good, because the core, its reference deployments and their documentation stay in one repository while the team is small.
- Good, because the move needs no new repository and does not wait for the chart to be published.
- Good, because an SRDP release and a deploy to an environment each have their own review.
- Bad, because the core repository still holds cloud names, so the boundary depends on review and `CODEOWNERS`.
- Bad, because a reference deployment can use files outside the release contract without the build noticing it.
- Bad, because a pipeline that can change the infrastructure, such as Atlantis or a GitHub workflow with a federated identity, reacts to pull requests in a public repository that also holds the core.
- Bad, because a core change reaches a cloud environment only after a release or a release candidate.
- Bad, because a change to a core contract reaches a reference deployment only through a second pull request that changes its pin after the release.
- Bad, because a reference deployment cannot use the tags of this repository, so it promotes an environment with a pull request per leaf.
- Bad, because until the chart is published, a reference deployment reads it from a release tag of this repository and depends on its layout.
- Bad, because a deployment with a second Traefik must set two core values, and a missing value exposes its routes. The CI for the reference folder has to check both values.

## Pros and Cons of the Options

### Reference deployments in their own repository

- Good, because the repository split enforces the boundary, and a reference can only use what a release publishes.
- Good, because the core repository holds no cloud names and no pipeline with cloud keys.
- Good, because a reference deployment can use its own tags to promote an environment.
- Bad, because a change to a core contract needs a coordinated change in another repository.
- Bad, because the documentation is spread over two repositories.
- Bad, because the reference needs the chart from a published artifact or from a tagged checkout of another repository, so the move waits for the chart to be published.
- Bad, because a second repository adds its own CI, rules and reviews for a small team.

### No written boundary

- Good, because it needs no extra ADR.
- Good, because it keeps flexibility while the requirements emerge.
- Bad, because every cloud ADR repeats the discussion of PR #150.

### Supported cloud providers inside the core

- Good, because an operator on a supported cloud gets a complete setup from one repository.
- Bad, because SRDP becomes responsible for every provider, and the maintainers must test each one on every release.
- Bad, because provider code in the core makes a strict boundary between the platform and cloud-specific choices hard to keep.
- Bad, because operators on other clouds or on-premises get a weaker product than the operators on a supported cloud.

## Not verified

- Whether Traefik's CRD provider filters `IngressRoute` objects by `spec.ingressClassName`, or only by the `kubernetes.io/ingress.class` annotation. The v3.6.2 code loads `Middleware` objects without a class check.
- Whether Renovate updates an exact chart version in a Flux `HelmRelease` that reads an OCI repository on ghcr.io.
- Whether Flux builds the chart from a `GitRepository` at a release tag. This repository does not commit the subcharts, so Flux must fetch them from their five Helm repositories.
- The edge contracts describe the intended state.
- ADR-0003 sets the signals and their owners, and the list of metrics that the core exposes is not specified yet.
- The TLS trust for an external Postgres waits for #123.

## Related

#38 (shared deployment layer), #60 (OIDC bootstrap), #69 (generate the platform secrets), #86 (plugin structure for deployment providers), #123 (Postgres in the cluster), #150 and #194 (the two proposals that this ADR combines), #165 (credentials as files), [ADR-0001](./0001-platform-architecture-and-distribution.md) (platform architecture), [ADR-0003](./0003-data-catalog-lineage-and-observability.md) (observability), [ADR-0005](./0005-authorization-and-data-access.md) (read-only Dagster), [ADR-0006](./0006-deployment-and-project-isolation-model.md) (deployment as the isolation unit), [ADR-0013](./0013-platform-state-and-network-needs.md) (platform state and network needs), [ADR-0014](./0014-ingress-and-login.md) (ingress and login), [ADR-0015](./0015-operator-access.md) (operator access), [ADR-0016](./0016-releases-and-delivery.md) (releases and delivery), [ADR-0018](./0018-deployment-target-support.md) (support for Compose and Kubernetes), [ADR-0019](./0019-scaleway-reference-deployment.md) (Scaleway reference deployment).

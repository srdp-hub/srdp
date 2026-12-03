---
status: proposed
date: 2026-12-02
decision-makers: Thomas Start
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

This ADR draws that boundary and decides where the reference deployments live.
[ADR-0013](./0013-platform-state-and-network-needs.md) to [ADR-0016](./0016-releases-and-delivery.md) now record the core side of those topics.
[ADR-0018](./0018-scaleway-reference-deployment.md) holds every decision of the Scaleway reference deployment.

## Considered Options

1. The reference deployments live in their own repository and consume only published SRDP releases.
2. The reference deployments stay in this repository under `deploy/`, with CI isolation per cloud.
3. No written boundary, and each pull request decides for itself.

## Decision Outcome

Chosen option: "Own repository", because the repository split enforces the boundary, keeps cloud keys away from the core repository, and lets each environment pin an SRDP release.

### Definitions

The core is everything that every SRDP deployment gets.
It consists of the library in `src/srdp/`, the services in `services/`, the Helm chart, the Compose stack, `srdp-setup` and the list of Secrets in `deploy/secrets.toml`.

A reference deployment runs the core in one concrete environment.
It holds what that environment chooses on top of the core.
That covers the cloud resources, the network, the load balancers, the operator access, the managed services, the secret store, GitOps, CI and the promotion of versions.

### The rule

- A reference deployment sets chart values and adds its own components next to the chart.
- A reference deployment never changes a chart template or a default of the core.
- When a reference deployment needs something new from the core, that need becomes a core issue. The result is cloud-neutral and off by default, so other deployments do not change.
- A choice that every deployment needs to be secure by default belongs to the core.
- A choice that must work the same on Compose and Kubernetes belongs to the core.
- A choice that names a cloud, a network, a load balancer, a mesh, a CI system, a secret store or a promotion flow belongs to a reference deployment.

### The contract

A reference deployment depends only on what an SRDP release publishes.

- The chart as an OCI artifact on ghcr.io, with the same version as the images.
- The platform images on ghcr.io.
- The chart values.
- The Secrets with fixed names from `deploy/secrets.toml`.
- The IngressClass `srdp-traefik` and the Service names `srdp-<component>`.

Today a release only publishes the images.
Publishing the chart is a core issue that ADR-0016 decides, and the move of the reference deployments waits for it.

### What goes where

| Topic | Core | Reference deployment |
|:---|:---|:---|
| Ingress | One Traefik with the IngressClass `srdp-traefik` for the routes behind the login | Optional extra entries, such as a private Traefik for operator tools |
| Read-write Dagster | No route, so operators use `kubectl port-forward` or the Dagster CLI | A browser route for operators, if the deployment wants one |
| NetworkPolicy | None | A default deny in the namespace, with the allow rules that the deployment needs |
| Internal secrets | Generated once by SRDP (#69) and delivered as files (#165) | A backup in the secret manager of the deployment |
| External secrets | The fixed names in `deploy/secrets.toml` | The values, for example from OpenTofu through External Secrets |
| Secret manager | The core reads only Secrets with fixed names, so every secret manager works. | The deployment chooses the secret manager and syncs it into the cluster. |
| Login fallback | Operator access does not depend on Zitadel, and two admins use MFA (ADR-0014). | The deployment adds a fallback and a runbook for each kind of login failure. |
| Login | One redirect URI on `auth.<domain>` and the admin role (#60, #69) | The domain and the hostnames |
| Postgres | In the cluster by default (#123), or an external Postgres | The choice of a managed database |
| GitOps | None, because the chart installs with `helm` or any GitOps tool | Flux, External Secrets and the cluster leaves |
| Versions | Releases with a version number | The exact version that each environment pins |
| Infrastructure | None | OpenTofu, the network, the egress IP, the mesh and Atlantis |

### A second Traefik next to the core

A reference deployment that adds a second Traefik must keep the two apart with chart values only.
[ADR-0014](./0014-ingress-and-login.md) names the two values that it sets, because Traefik v3.6 has no class filter by default.
Both are values, so they follow the rule.

### Where the reference deployments live

- The reference deployments move to the repository `srdp-hub/srdp-reference`.
- The repository is public, so adopters can read and copy a working setup.
- It also holds the SRDP demo environments. Environment values, such as tfvars, Project IDs and IP allowlists, stay out of Git, and secrets stay in the secret store of the cloud.
- Each cloud is a folder, such as `scaleway/` and `gcp/`, next to a shared GitOps base. The shared layer that #38 proposed then lives in one place.
- Every environment, dev included, pins an exact SRDP version, like a dependency that the deployment imports. The pin changes only through a reviewed pull request in that repository, which Renovate can open.
- The branches and tags of the SRDP repository never trigger a deploy.
- The deployment repository uses its own branches and tags for its environments, such as `main` for dev and release tags for prod.

These parts move from this repository.

- The folders `deploy/scaleway/`, `deploy/opentofu/` and `deploy/gitops/`.
- The `prod-*` recipes in the `Justfile`.
- ADR-0018, which holds every decision of the Scaleway reference deployment.

The move happens in this order.

1. This ADR merges together with ADR-0013 to ADR-0016 and ADR-0018, all with the status proposed.
2. SRDP publishes the chart as OCI on ghcr.io with every release, as ADR-0016 decides.
3. The repository `srdp-hub/srdp-reference` is created, and the folders, the recipes and ADR-0018 move there.
4. The SRDP documentation links to the new repository.

### Consequences

- Good, because a review can test each change against one written rule.
- Good, because the core repository holds no cloud names and no pipeline with cloud keys.
- Good, because a reference deployment can only use what a release publishes, so it uses SRDP the way any adopter does.
- Good, because an SRDP release and a deploy to an environment each have their own version and their own review.
- Bad, because a core change reaches a cloud environment only after a release or a release candidate.
- Bad, because the documentation is spread over two repositories, and the diagrams already live in a third one, `srdp-hub/architecture`.
- Bad, because the chart must be published before the move, which adds work to every release.
- Bad, because a deployment with a second Traefik must set two core values, and a missing value exposes its routes. The CI of the deployment repository has to check both values.

## Pros and Cons of the Options

### Reference deployments in this repository

- Good, because one pull request can change the core and a cloud together.
- Good, because the documentation stays in one place.
- Bad, because nothing stops a cloud change from editing a chart template.
- Bad, because a pipeline with cloud keys reacts to pull requests in the core repository.
- Bad, because the tags of this repository would also act as deploys of environments.

### No written boundary

- Good, because it needs no extra ADR.
- Bad, because every cloud ADR repeats the discussion of PR #150.

## Not verified

- Whether Traefik's CRD provider filters `IngressRoute` objects by `spec.ingressClassName`, or only by the `kubernetes.io/ingress.class` annotation. The v3.6.2 code loads `Middleware` objects without a class check.
- Whether Renovate updates an exact chart version in a Flux `HelmRelease` that reads an OCI repository on ghcr.io.

## Related

#38 (shared deployment layer), #60 (OIDC bootstrap), #69 (generate the platform secrets), #86 (plugin structure for deployment providers), #123 (Postgres in the cluster), #165 (credentials as files), [ADR-0001](./0001-platform-architecture-and-distribution.md) (platform architecture), [ADR-0005](./0005-authorization-and-data-access.md) (read-only Dagster), [ADR-0006](./0006-deployment-and-project-isolation-model.md) (deployment as the isolation unit), [ADR-0013](./0013-platform-state-and-network-needs.md) (platform state and network needs), [ADR-0014](./0014-ingress-and-login.md) (ingress and login), [ADR-0015](./0015-operator-access.md) (operator access), [ADR-0016](./0016-releases-and-delivery.md) (releases and delivery), [ADR-0018](./0018-scaleway-reference-deployment.md) (Scaleway reference deployment).

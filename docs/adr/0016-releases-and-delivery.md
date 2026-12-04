---
status: proposed
date: 2026-12-02
decision-makers: Thomas Start
---

# Releases and delivery of the core

## Context and Problem Statement

A deployment needs a fixed set of artifacts to install, and it must know which version runs.
Today a release publishes the Python package to PyPI and the platform images and the example project images to ghcr.io.
The chart is not published anywhere, so a deployment needs a checkout of this repository to install it.
[ADR-0017](./0017-core-platform-and-reference-deployments.md) lets a reference deployment depend only on what a release publishes.

The secrets also follow different paths today, and Compose and Kubernetes handle them differently, as #69 describes.

## Considered Options

1. Every release publishes the chart as OCI on ghcr.io, with the same version as the images.
2. Deployments read the chart from this repository at a release tag.
3. A Helm repository on GitHub Pages next to the documentation.

## Decision Outcome

Chosen option: "The chart as OCI on ghcr.io", because one release then gives one version for the chart and the images in one registry, and a deployment does not depend on the layout of this repository.

### What a release publishes

- The chart as an OCI artifact on ghcr.io.
- The platform images and the example project images on ghcr.io.
- The Python package on PyPI.
- The chart and the images carry the same version.
- A published release never changes. A fix is a new version.
- A release candidate, such as `v0.4.0-rc.1`, publishes the same artifacts, so a deployment can test it before the release.

### Delivery

- The core does not choose the delivery tool. A deployment installs the chart with `helm`, Flux, Argo CD or another tool.
- A deployment pins an exact version.
- SRDP release tags and changes to the core are never a deploy trigger. A reference deployment in this repository deploys only through a reviewed change to its own leaves, as ADR-0017 decides.
- kind installs the chart from the working tree with `just local-deploy`, so the chart stays testable without a registry.
- Compose runs the working tree with `just docker-up`, or the images of a release with `just docker-up-release <version>`.

### A release and the deployments

The release contract of ADR-0017 joins the public surface that [ADR-0001](./0001-platform-architecture-and-distribution.md) puts under semantic versioning.
That contract is the chart values, the Secrets with fixed names, the IngressClass `srdp-traefik` and the Service names `srdp-<component>`.
A change that breaks the contract is a breaking change.
While SRDP is below version 1.0, a breaking change bumps the minor version, and the release notes describe the migration.

A contract test in the core renders the chart on every pull request.
It fails when a name of the contract changes, so the core catches most breaks before a release candidate exists.

The owners of a deployment test each release candidate before the release, for example on a stage environment.
A failure there does not block the release by itself.
The cause of the failure decides what happens.

- A bug in the core gets a fix and a new release candidate, and the release waits.
- A deliberate change of the contract ships as a breaking version with a migration note.
- A deployment that uses something outside the contract fixes its own setup, and the release goes on.

The CI of the core never deploys to a cloud environment, as [ADR-0015](./0015-operator-access.md) decides.
A cloud outage or a fault in one deployment therefore cannot stop a release.

### Secrets

The handling of secrets is partly core and partly deployment.

The core owns the contract and the generation.

- `deploy/secrets.toml` lists every Secret and key with a fixed name, and gives each secret a kind, as #69 proposes.
- The core generates the internal secrets once, such as the role passwords, the cookie secret and the Zitadel master key. It never overwrites an existing secret.
- A deploy stops with an error that names a missing secret.
- Every credential reaches its service as a file, as #165 proposes.
- No secret lives in `srdp.toml`, in the chart values or in a release artifact.

A deployment owns the secret manager.

- It chooses the secret manager and the tool that syncs it into the cluster, such as External Secrets.
- It fills the external secrets, such as the credentials of an external Postgres or of S3.
- It backs up the internal secrets that the core generated, so a rebuilt cluster keeps them.

The core only reads Secrets with the fixed names, so it works with every secret manager.

### Consequences

- Good, because a deployment needs no checkout of this repository.
- Good, because one version identifies the chart and the images together.
- Good, because the core works with any delivery tool.
- Good, because a deployment only fills the external secrets.
- Good, because a cloud outage or a fault in one deployment cannot stop an SRDP release.
- Good, because the contract test catches most breaks of the contract before a release candidate exists.
- Bad, because every release has one more artifact to build and publish.
- Bad, because a release can ship while a reference deployment still fails, until its owners fix it.
- Bad, because a deployment must change its pin for every new version, so a security fix only arrives when someone merges that change.
- Bad, because the internal secrets live in the cluster or on the Compose host, so a deployment must back them up together with Postgres.

## Pros and Cons of the Options

### The chart from this repository at a release tag

- Good, because nothing new has to be published.
- Bad, because a deployment depends on the layout of this repository.
- Bad, because a GitOps tool reads the whole repository to install one chart.

### A Helm repository on GitHub Pages

- Good, because older tools can read it.
- Bad, because it is one more thing to host next to the documentation.
- Bad, because the chart and the images then live in two places.

## Not verified

- Whether the release workflow can push the chart to ghcr.io with the same token that it uses for the images.

## Related

#69 (generate the platform secrets), #86 (plugin structure for deployment providers), #165 (credentials as files), [ADR-0001](./0001-platform-architecture-and-distribution.md) (platform architecture and distribution), [ADR-0015](./0015-operator-access.md) (CI of the core), [ADR-0017](./0017-core-platform-and-reference-deployments.md) (core and reference deployments), [ADR-0019](./0019-scaleway-reference-deployment.md) (Scaleway reference deployment).

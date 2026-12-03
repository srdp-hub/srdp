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
- The branches and tags of this repository are never a deploy trigger.
- kind installs the chart from the working tree with `just local-deploy`, so the chart stays testable without a registry.
- Compose runs the working tree with `just docker-up`, or the images of a release with `just docker-up-release <version>`.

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
- Bad, because every release has one more artifact to build and publish.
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

#69 (generate the platform secrets), #86 (plugin structure for deployment providers), #165 (credentials as files), [ADR-0001](./0001-platform-architecture-and-distribution.md) (platform architecture and distribution), [ADR-0015](./0015-operator-access.md) (CI of the core), [ADR-0017](./0017-core-platform-and-reference-deployments.md) (core and reference deployments), [ADR-0018](./0018-scaleway-reference-deployment.md) (Scaleway reference deployment).

---
status: proposed
date: 2026-12-02
decision-makers: Thomas Start
---

# Platform state and network needs of the core

## Context and Problem Statement

Zitadel, Dagster, Marquez and the DuckLake catalog keep their state in Postgres.
That state includes the users, the run history and the table metadata, and the platform cannot rebuild it from Git.
The core must deploy with one command on Compose and on Kubernetes, also where no managed database exists.

Issue #65 showed the risk of an in-cluster Postgres.
On a fresh install the subchart's default memory limit of 192 MiB stopped Postgres during startup, and Zitadel and both Dagster webservers failed with it.
#65 proposed to move Postgres out of the cluster, and #123 replaced that proposal.

[ADR-0006](./0006-deployment-and-project-isolation-model.md) makes the deployment the isolation unit.
The core runs inside one unit, which is the Compose host or the SRDP namespace.
A reference deployment puts a network boundary around that unit and controls the way in and out, as [ADR-0017](./0017-core-platform-and-reference-deployments.md) decides.
To do that, it must know what the core needs from the network.

## Considered Options

1. Postgres in the cluster by default, with an external Postgres as an option.
2. An external Postgres in every deployment.
3. Postgres in the cluster only.

## Decision Outcome

Chosen option: "Postgres in the cluster by default, with an external Postgres as an option", because the core then deploys with one command everywhere, and a deployment with a managed database can still use it.

### Postgres

- Compose runs Postgres as a container, and the chart runs it in the cluster by default.
- #123 replaces the Bitnami subchart with an SRDP template that runs the same Postgres image as Compose.
- The chart also accepts an external Postgres. A deployment turns the in-cluster Postgres off and points `global.postgresqlHost` at its own server.
- The setup service creates one role per app, so no workload gets the admin credentials (#132).
- Each app connects with its own role. A connection to an external Postgres uses TLS.

With the in-cluster Postgres, the operators of a deployment own the backups and restores of the platform state.
A reference deployment that wants managed backups uses the external option, as [ADR-0018](./0018-scaleway-reference-deployment.md) shows for Scaleway.

### What the core needs from the network

The core needs one way in.
That is the chart's Traefik on Kubernetes, as [ADR-0014](./0014-ingress-and-login.md) decides, and the Traefik container on Compose.

The core needs these ways out.

- The platform images and the project images from ghcr.io, or from the registry of the deployment.
- A few third-party images from Docker Hub, such as `postgres` and `busybox`.
- Let's Encrypt, when the deployment uses the ACME resolver.
- The S3 endpoint, when DuckLake stores its data on S3.
- The source systems that the pipelines of a project read.

A reference deployment can build an egress allowlist from this list, as #180 proposes.
SRDP mirrors the third-party images from Docker Hub to ghcr.io, as the review of PR #150 proposed.
A deployment then pulls every image of the core from one registry, and the anonymous rate limit of Docker Hub no longer applies.

### Consequences

- Good, because Compose, kind and a cloud without a managed database deploy the core with one command.
- Good, because a deployment with a managed database uses it through chart values only.
- Good, because no workload gets the admin credentials of Postgres.
- Good, because a reference deployment knows what to allow in and out.
- Bad, because the in-cluster Postgres shares nodes and memory with the apps that it serves.
- Bad, because with the in-cluster Postgres the operators own the backups and restores of the platform state.
- Bad, because an external Postgres differs from the container in Compose and kind, so a problem with TLS or roles can show up only in that deployment.
- Bad, because the mirror of the third-party images is one more job in the release workflow.

## Pros and Cons of the Options

### An external Postgres in every deployment

- Good, because the platform state never shares a cluster with the apps.
- Bad, because Compose and kind have no managed database, so they would need a second setup.
- Bad, because one command would no longer deploy the core.

### Postgres in the cluster only

- Good, because there is one way to run Postgres.
- Bad, because a deployment cannot use a managed database with backups and high availability.

## Related

#65 and #123 (where Postgres runs), #132 (a role per app), #180 (egress filtering), [ADR-0006](./0006-deployment-and-project-isolation-model.md) (deployment as the isolation unit), [ADR-0014](./0014-ingress-and-login.md) (ingress and login), [ADR-0017](./0017-core-platform-and-reference-deployments.md) (core and reference deployments), [ADR-0018](./0018-scaleway-reference-deployment.md) (Scaleway reference deployment).

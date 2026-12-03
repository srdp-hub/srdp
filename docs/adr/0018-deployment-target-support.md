---
status: proposed
date: 2026-11-20
decision-makers: Yannick Vinkesteijn, Thomas Start
---

# Support for Docker Compose and Kubernetes

## Context and Problem Statement

SRDP runs on two targets, Docker Compose and Kubernetes.
[ADR-0001](./0001-platform-architecture-and-distribution.md) lists local development and single-node production VMs as the use cases for Compose, and Kubernetes clusters for the chart.
Teams use Compose to develop and test a project on one host without a cluster.
They must be able to deploy the same project on Kubernetes without changing its code or giving it broader access to data.
Kubernetes offers controls that one Compose host cannot give, such as network policies between pods, RBAC per workload, admission control and recovery from the loss of a node.

The project rule is that the two targets must not diverge.
That rule does not say what "not diverge" means.
Read as "the same implementation on both targets", it pushes both targets to the weakest common solution.
A Kubernetes security control without a Compose equivalent could then never land.
Compose would also have to copy cluster mechanisms that do not fit one host, where a simpler Docker mechanism is safer.

Some insecure defaults are shared by both targets today.

- The Compose and Helm base configurations let OAuth2-Proxy skip the issuer check and the upstream TLS certificate check.
- Both base configurations waive the change of the first admin password, and the production chart example repeats that setting.

Other differences come from the profiles of one target.

- The Compose dev override publishes the Traefik dashboard on port 8080.
- Local Compose runs the public Dagster webserver read-write, while kind and `docker-compose.prod.yml` run it read-only as [ADR-0005](./0005-authorization-and-data-access.md) requires.

Without a written support boundary, every request to add a control to one target, or to skip it on the other, is decided from scratch.

## Considered Options

1. Full parity, so every control exists on both targets with the same mechanism.
2. Align where possible, and use the safest implementation on each target.
3. Compose for development only, with no security guarantees.

## Decision Outcome

Chosen option: "Align where possible, and use the safest implementation on each target", because a project then keeps the same behavior and access rules on both targets, and neither target is held back by the other.

The two targets align where the same implementation is safe on both, such as the credential names, the database roles and the login flow.
They diverge where each target has a safer way to enforce the same rule.
Divergence is a choice for the safest implementation, and it never weakens a rule on either target.

### The shared baseline

A project uses the same sign-in flow, API permissions, Dagster code locations and DuckLake access rules on both targets.
Both targets enforce the same rules for what a user can do and which data an application can access.
For example, a query app can never write to DuckLake, also when it runs on a developer's laptop.

| Requirement | Shared baseline | Extra Kubernetes control |
|:---|:---|:---|
| Service access | Every route to a protected operation enforces the same authorization. | Network policies restrict connections between pods when the cluster network enforces them. |
| Secrets | Each workload receives only its own read-only credentials. Bootstrap credentials stay with setup. | ServiceAccounts and RBAC control access to Secrets through the Kubernetes API. |
| Data access | Database roles and storage permissions prevent a query app from writing to the catalog or its data files. | The same permissions apply to run pods that Dagster creates. |
| Container permissions | Services and runs receive only the capabilities and writable paths they need. | Admission checks can reject workloads that request privileges outside policy. |

Both targets use the same credential names from `deploy/secrets.toml`.
Today they deliver them in different ways, as environment variables on Compose and as Secret references in the chart.
Delivery as files on both targets is the proposed state of #165.

Development can use local image builds, source mounts and a local CA, and it keeps the same authorization and certificate checks.

### What each target promises

SRDP recommends and guides, and it does not restrict where an operator deploys.

Compose runs development, evaluation and production on one trusted host.
SRDP recommends Kubernetes for production, because Compose lacks the isolation controls of a cluster, resource management across nodes and recovery from the loss of a host.
A developer can deploy a code location, sign in, start a run through an authorized API trigger of the project and read its output.
Data and credentials persist across ordinary container restarts.
Health checks, explicit networks, restricted mounts and container permissions belong in Compose, because they protect that workflow on one host.
The operator and anyone who controls the Docker daemon are trusted administrators.
Loss of the host stops the stack, and the operator owns the backups and the recovery.
SRDP gives no Compose guarantee for availability, untrusted workloads, automatic failover or uninterrupted upgrades.

Kubernetes is the recommended target for production, and kind tests the chart locally.
SRDP supplies the workload manifests and scoped RBAC rules.
Core will also ship the network policies for connections between SRDP workloads.
The chart does not implement that part of the baseline yet.
The operator supplies a cluster with an enforcing network plugin, the policies for flows to external services, admission control, and durable storage and backups.
Installing the chart alone does not make a deployment production-ready.
Production needs evidence that a denied operation fails, that an upgrade keeps the data and that a restore recovers it.

### The rule for new requests

If leaving out a control changes who can use a project or which data they can access, the rule holds on both targets, each with its safest implementation.
If the requirement isolates workloads through cluster policy, spreads resources over nodes or recovers from host loss, it goes on Kubernetes only.
For example, Dagster queue priorities work on both targets, and Compose needs no Kubernetes-style scheduler or pod identity per run.

A security control never waits for the other target.

- Required protections apply by default, and optional integrations start disabled.
- A target may gain a protection before the other target.
- The gap on the other target becomes an issue with a test that is marked as an expected failure until the gap is closed.
- A change never removes an existing protection.
- A change never enables a new operation on a target that cannot enforce its access rule.

### Every divergence is deliberate

The platform security page and the other docs describe how each target implements its controls.
A pull request that adds a divergence says so in its description, with the reason, and updates those docs.
A divergence that changes a core capability needs an ADR.

### Consequences

- Good, because a project keeps the same access rules when it moves from Compose to Kubernetes.
- Good, because a request for a new control can be placed with one rule.
- Good, because Compose stays small enough to run on a laptop, and an operator can still choose it for production on one VM.
- Good, because each target uses its safest implementation, and a security control never waits for the other target.
- Bad, because the shared insecure defaults in the context must be fixed before the baseline holds.
- Bad, because a production deployment on one Compose host gets no availability guarantee, so its limits must be written down for its operator.
- Bad, because Kubernetes production support depends on cluster controls that the operator supplies and SRDP cannot test in every cluster.
- Bad, because the core network policies still have to be built.
- Bad, because a baseline gap can stay open on one target for a while, so each gap needs an issue and an expected-failure test.
- Bad, because the docs must be kept current for every divergence.

## Pros and Cons of the Options

### Full parity

- Good, because both targets qualify against one set of controls, so a result on one target predicts the result on the other.
- Bad, because Compose cannot enforce network policies, RBAC per workload or admission control the way a cluster does.
- Bad, because a Kubernetes security control without a Compose equivalent could never land.
- Bad, because Compose would copy cluster mechanisms where a Docker mechanism is simpler and safer.

### Compose for development only

- Good, because maintainers would qualify fewer controls on Compose.
- Bad, because projects could no longer use Compose to validate the access rules of production.
- Bad, because it would drop the single-node production use case of ADR-0001 for existing VM users.

## Not verified

- The shared baseline is the intended state.
- We have not verified that both targets deny the same operations.
- The core network policies need a test on kind with a network plugin that enforces them.

## Related

#60 (OIDC bootstrap), #164 (readiness gate), #165 (credentials as files), [ADR-0001](./0001-platform-architecture-and-distribution.md) (deployment targets), [ADR-0005](./0005-authorization-and-data-access.md) (read-only Dagster), [ADR-0006](./0006-deployment-and-project-isolation-model.md) (deployment as the isolation unit), [ADR-0017](./0017-core-and-reference-deployments.md) (core and reference deployments), [platform security by deployment target](../security.md#security-by-deployment-target).

---
status: proposed
date: 2026-10-28
decision-makers: Thomas Start
---

# Scaleway reference deployment

## Context and Problem Statement

SRDP had two Scaleway setups.
The old single-file OpenTofu stack in `deploy/opentofu/scaleway` put every environment in one Scaleway Project and gave the nodes public IPs.
The hub-and-spoke blueprint in `deploy/scaleway` separates shared parts from environments and keeps the nodes private.
This ADR decides which setup stays and what to keep from the other one.

[ADR-0017](./0017-core-platform-and-reference-deployments.md) puts every choice that names a cloud in a reference deployment.
This ADR holds all choices of the Scaleway reference deployment, in four parts.

1. The network topology.
2. A private entry for operators.
3. The operator access to the cluster.
4. GitOps with Flux.

It builds on the core decisions in [ADR-0013](./0013-platform-state-and-network-needs.md) (platform state and network needs), [ADR-0014](./0014-ingress-and-login.md) (ingress and login), [ADR-0015](./0015-operator-access.md) (operator access) and [ADR-0016](./0016-releases-and-delivery.md) (releases and delivery).
It only sets chart values and adds components next to the chart, as ADR-0017 requires.
Its code moves to `reference-deployments/scaleway/` in this repository, as ADR-0017 decides.

[ADR-0006](./0006-deployment-and-project-isolation-model.md) makes the deployment the isolation unit.
On a cloud provider, that needs a network boundary per deployment that the provider enforces.
Each environment also needs a controlled way out to the internet, because the nodes pull images, request certificates and call Scaleway APIs.

The first environment is dev.
Dev is identical to the stage design, so one environment proves every concept before stage and prod copy it.

## Considered Options

### Network topology

1. Hub and spokes, with one Scaleway Project per environment, private nodes and one Public Gateway per environment.
2. One Project for all environments with public nodes, as the old stack did.
3. One Project per environment without a hub, so each environment runs its own registry and its own mesh server.

### A private entry for operators

1. One Traefik with three entrypoints, a public load balancer and a private load balancer.
2. A second Traefik for the operator routes, next to the chart.
3. Everything on the public load balancer behind the login.
4. Operator tools only through `kubectl port-forward`, as in the core.

### Operator access to the cluster

1. A Headscale mesh for operators, with an API ACL that allows the gateway IP and one break-glass `/32`.
2. An API ACL with the operators' own IPs, and no mesh.
3. The SSH bastion on the Public Gateway.
4. Scaleway Site-to-Site VPN.
5. Pangolin.
6. The Headscale mesh with login through Zitadel.

### Delivery of the chart

1. Flux in each cluster, which pulls the environment's leaf from Git and installs the chart as OCI with a pinned version.
2. `helm upgrade` from an operator's machine through `just` recipes, as the old stack did.
3. A CI pipeline that runs `helm upgrade` after each merge.
4. Argo CD in each cluster.

## Decision Outcome

### Part 1: Network topology

Chosen option: "Hub and spokes", because a Project per environment gives a boundary that Scaleway enforces for networks, IAM and billing, and the hub keeps the shared parts in one place.

#### The hub

The hub is one Scaleway Project with the parts that every environment shares.

- The Container Registry holds the project images. Flux installs the SRDP chart as OCI from ghcr.io, as part 4 describes.
- Headscale runs on one small VM and coordinates the operator mesh, as part 3 describes.

VPC peering connects two VPCs, so that resources on their private networks can reach each other without the internet.
The hub and the spokes are not peered, because the hub runs no private service that a spoke needs, and peering would make the hub a network path into every spoke, which weakens the isolation boundary of ADR-0006.
The blueprint can turn on peering later for each spoke with `enable_hub_peering`, because the address ranges of the hub and the spokes do not overlap.
A spoke reaches the registry and Headscale on their public endpoints, through its Public Gateway.
A second customer gets its own hub, so no hub is shared across the isolation boundary of ADR-0006.

#### A spoke for each environment

Each environment is one Scaleway Project with its own OpenTofu state bucket and its own API key.

- A private network holds the Kapsule nodes, the mesh router, the private load balancer and the managed database.
- No node has a public IP.
- The managed database has no public endpoint, and each app connects with its own role over TLS.
- The Public Gateway gives the private network NAT and one fixed outbound IP.
- The public load balancer is the only inbound path for end users, as part 2 describes.
- Object Storage, Secret Manager, the DNS zone and Cockpit are managed services in the same Project.

#### Outbound traffic

All outbound traffic leaves through the Public Gateway.
That covers the outbound needs of the core from ADR-0013, the hub registry, Secret Manager and the Kapsule API.
One fixed IP makes three other controls possible.
The Kapsule API ACL allows that IP instead of every node, and an egress allowlist can later restrict where the traffic goes.
A customer can also allow that one IP in its own firewall, so that Dagster can read from a source system behind that firewall.

The fixed IP has one cost.
Registries count anonymous pulls per source IP, so all nodes of an environment share one Docker Hub rate limit.
We also considered a public IP per node behind a security group, which spreads the pulls over the nodes and needs no mirror.
We keep the fixed IP, because a per-node IP would make the API ACL allow every Scaleway range, so a leaked kubeconfig token would work from any Scaleway VM.
The rate limit has a small effect.
The project images come from the hub registry, and the platform images come from ghcr.io.
Only a few third-party images come from Docker Hub, such as `postgres` and `busybox`.
Until the core mirrors those images to ghcr.io, as ADR-0013 describes, an authenticated Docker Hub pull secret raises the limit.

Object Storage private access would keep lakehouse traffic on the private network.
It is in private beta in `fr-par` only, so the buckets use the public endpoint until it reaches `nl-ams`.

#### Postgres as a managed database

The core runs Postgres in the cluster by default and accepts an external Postgres, as ADR-0013 decides.
Each spoke uses the external option with Scaleway's managed database on the spoke's private network.
The platform state then does not depend on the cluster.

On a fresh install the Bitnami Postgres subchart's default memory limit of 192 MiB stopped Postgres during startup, and Zitadel and both Dagster webservers failed with it.
A larger limit fixes that one failure, but the database still shares nodes, memory and node pool changes with the apps that it serves.
The managed database also takes backups, restores and storage off the operators.

The blueprint's `postgres` module gives the managed database these properties.

- It has only a private endpoint on the spoke's private network, so no database traffic passes the Public Gateway.
- Scaleway makes automatic backups and encrypts the volume at rest.
- One setting turns on high availability for production.
- The managed database only creates an admin user, so the setup Job creates one role per app, and no workload gets the admin credentials.
- Each app connects with its own role over TLS.

The values of the Scaleway deployment turn the in-cluster Postgres off and point `global.postgresqlHost` at the private hostname of the managed database (once the chart wires `global.postgresqlHost` and external TLS trust through its subcharts).
Dev also uses the managed database, because dev is identical to the stage design.
The private connection, TLS and the roles are then proven in dev before stage and prod copy them.

The managed database costs about €12 to €15 per month with storage, and it keeps running when the node pools are at zero.
The in-cluster option costs nothing extra, but the platform state would then share the cluster with the apps, and the operators would own its backups.

#### Figures

The views are in the LikeC4 model, in the folder "3. Deployment / Scaleway networking (draft)".
Red marks a single point of failure.

- [Overview](/architecture-viewer/#/view/scaleway-overview/) shows the hub Project, the dev Project with its private network, the end user, the operator laptop and the internet.
  It shows which parts have a public address.
  These are the public load balancer, the Kapsule API, the Public Gateway and Headscale.
- [Outbound traffic](/architecture-viewer/#/view/scaleway-outbound/) shows that every outbound path from the cluster passes the Public Gateway.
  It also shows why the gateway is a single point of failure.
  When it stops, the nodes lose their images, their certificates, their data and their path to the control plane.

### Part 2: A private entry for operators

Chosen option: "A second Traefik for the operator routes", because a route stays private unless it asks to be public, and the chart's Traefik does not know the operator routes at all.

The core gives the read-write Dagster no route, so without a second Traefik an operator opens it with `kubectl port-forward`, as ADR-0014 decides.
The second Traefik is for the operators.
It serves the read-write Dagster, and later other operator tools, in the browser behind the same login as the apps.
The second Traefik is an option for a reference deployment, and the core does not require it.
The Scaleway reference deployment chooses this option, and another reference deployment can keep `kubectl port-forward` as the only operator path.

Today no Ingress in the chart sets a Traefik entrypoint, so Traefik attaches every route to every entrypoint.
DNS alone does not hide a route.
A request to the public load balancer IP with the `Host` header of an operator hostname would still match the operator route.
A second Traefik keeps the operator routes out of the public Traefik completely.

#### Two Traefik releases

The chart's Traefik is the public one, with the name `srdp-traefik` and the IngressClass `srdp-traefik`.
The Scaleway deployment adds the private Traefik as its own HelmRelease of the upstream Traefik chart.
It pins the same chart version and image digest as the SRDP chart.

- The private Traefik gets the name `srdp-traefik-private` and the IngressClass `srdp-traefik-private`. This IngressClass is the default of the cluster.
- The private Traefik sets `providers.kubernetesIngress.ingressClass` and `providers.kubernetesCRD.ingressClass` to `srdp-traefik-private`, so it ignores the routes of the chart.
- The deployment sets the three values of the SRDP chart that ADR-0014 names for a second Traefik (`providers.kubernetesIngress.ingressClass`, `providers.kubernetesCRD.ingressClass`, and `ingressClass.isDefaultClass: false`). The chart's Traefik then serves only `srdp-traefik` for both `Ingress` and `IngressRoute` objects, and it is no longer the default class.
- The deployment adds the Ingress for `dagster.ops.<domain>`, which points at the Service `srdp-dagster-webserver` of the chart.

Each release has one Kubernetes Service.
The public Service becomes the public load balancer, with the entrypoints `web` and `websecure`.
`web` takes port 80 and only redirects to https.
The private Service carries the Scaleway annotations for a private load balancer on the environment's private network.
It exposes only `websecure`.

#### Rules that keep the two sides apart

- A route without an IngressClass gets the private class, so a forgotten setting hides a route instead of exposing it.
- Every route of the chart already sets `ingressClassName: srdp-traefik`.
- Each Traefik reads only the routes of its own class for both `Ingress` objects and Traefik's `IngressRoute` CRDs. The Zitadel `IngressRoute` of the chart must carry the `kubernetes.io/ingress.class: srdp-traefik` annotation so only the public Traefik reads it and no unannotated `IngressRoute` can leak to the public Traefik.
- Zitadel and the `/oauth2` routes of the public hostnames sit on the public Traefik, because the login must work from the internet.
- The `/oauth2` routes of the operator hostnames sit on the private Traefik, because those hostnames resolve only on the mesh.
- The NetworkPolicies of the core allow only the connections between SRDP workloads, as ADR-0013 decides. The public Traefik therefore reaches only the backends that the chart routes to.
- The deployment adds one allow rule from the private Traefik to the read-write Dagster. Only the private Traefik can reach the operator backends.
- The deployment also adds a NetworkPolicy that denies all other incoming traffic in the namespace, which covers its own components.
- The operator hostnames sit under `ops.<domain>`, such as `dagster.ops.<domain>`.
- Public DNS has explicit records for the public hostnames only, and no wildcard record.
- Headscale's DNS serves the operator hostnames to the mesh, as part 3 describes.

#### Tests

Two tests prove that routes are private by default.

1. CI for `reference-deployments/scaleway/` renders the environment and fails when a route for an `ops.<domain>` hostname does not use the class `srdp-traefik-private`. The same test fails when one of the two values for the SRDP chart is missing.
2. `curl --resolve dagster.ops.<domain>:443:<public LB IP> https://dagster.ops.<domain>/` must return 404.

The first test runs on every pull request without a cluster.
The second test runs against a deployed environment and shows that the public Traefik does not know the route.

#### What sits where

| Side | Routes | Role |
|:---|:---|:---|
| Public | The routes of ADR-0014 | `user` and `demo` |
| Private | Read-write Dagster at `dagster.ops.<domain>`, and later operator tools | `admin` |

The DuckDB UI stays on the public side for demos on sample data.
Before any customer data arrives, it gets scoped credentials as ADR-0014 describes, or it moves to the private Traefik.

#### Certificates

ADR-0014 lets each deployment choose how it proves that it owns its domain.
The owner of the parent zone delegates the subdomain to Scaleway Domains and DNS in the deployment's Project, and OpenTofu manages that zone.
Let's Encrypt checks the DNS-01 challenge in the delegated zone, so each deployment gets certificates for its own names without access to the parent zone.

Each Traefik has its own ACME resolver and gets its own wildcard certificate from Let's Encrypt over DNS-01.

- The public Traefik gets `<domain>` and `*.<domain>`.
- The private Traefik gets `*.ops.<domain>`.

A wildcard covers one level of names, so the public certificate does not cover the operator hostnames.
DNS-01 is needed because the operator hostnames resolve only on the mesh, and Let's Encrypt cannot reach a private load balancer over HTTP-01.
Each Traefik proves ownership of the zone with a DNS key that can only change this zone.
The keys reach the cluster from Secret Manager through External Secrets.
cert-manager could issue one shared certificate instead, but SRDP does not run cert-manager today.

#### Login on the operator hostnames

The login rules of ADR-0014 apply to both Traefiks.
One oauth2-proxy checks the requests from both, and the cookie domain `.<domain>` also covers the hostnames under `ops.<domain>`.

#### When the login fails

Every browser path goes through Zitadel, also on the private Traefik.
ADR-0014 keeps operator access independent of Zitadel, and this deployment adds a fallback for each kind of failure.

- oauth2-proxy or its OIDC client is misconfigured. The routes on `auth.<domain>` bypass oauth2-proxy, so an admin still signs in to the Zitadel console and repairs the client.
- An admin loses the admin role or cannot sign in. A break-glass machine user in Zitadel can grant the role again. Its key lives in Secret Manager, and only the IAM group of the operators can read it. An operator reaches the Zitadel API over the mesh with `kubectl port-forward` and restores the role with that key.
- Zitadel itself is down. Operators reach the read-write Dagster and the other tools with `kubectl port-forward` over the mesh, which skips the login. Zitadel recovers from the backups of the managed database, as part 1 describes, and from the backup of its master key, as part 4 describes.
- Headscale or the mesh router is down. The break-glass `/32` in the API ACL gives one operator `kubectl` access, as part 3 describes.

A runbook in `reference-deployments/scaleway/` describes each fallback.
Dev tests every fallback before stage and prod exist.

#### Figure

[Ingress and login](/architecture-viewer/#/view/scaleway-ingress/) shows the two entry paths and the two Traefiks.
The end user comes in through the public load balancer to the public Traefik.
The operator comes in through the mesh router and the private load balancer to the private Traefik.
Inside the namespace, both Traefiks ask oauth2-proxy to check each app request, and oauth2-proxy checks the issuer through the public Traefik's ClusterIP.
The read-write and the read-only Dagster are two instances of the same webserver, and only the private Traefik routes to the read-write one.

### Part 3: Operator access to the cluster

Chosen option: "A Headscale mesh for operators", because it gives operators one controlled path to the API and to the private load balancer, it keeps working when the cluster is broken, and end users never need it.

Kapsule has no private API endpoint.
The API always has a public address, and Scaleway's default ACL allows `0.0.0.0/0`.
So the network controls for the API are an ACL and a controlled source IP.
ADR-0015 requires that operator access does not depend on Zitadel, because Zitadel runs inside the cluster.

#### Headscale in the hub

- Headscale runs on one VM in the hub with a public IP, a Let's Encrypt certificate, a built-in DERP relay with STUN on UDP port 3478, and a SQLite database.
- The ACL policy denies everything by default.
  It lets operators reach the environment's network range and the API `/32` on port 443, and nothing else.
- `tagOwners` and `autoApprovers.routes` map `tag:router-<env>` to the network range and the API `/32`, so a recreated router approves its own routes.
- A tagged router is not a member, so it cannot start connections into the network itself.
- MagicDNS stays on with the base domain `mesh.srdp.internal`, and `extra_records` point the operator hostnames under `ops.<domain>` at the private load balancer.
- Operators and routers join with pre-auth keys from Secret Manager.
  Each operator gets a key of their own that expires.
  Zitadel is not involved.

#### A mesh router in each spoke

- The router is a small VM on the private network without a public IP.
- It forwards IP traffic and advertises the network range and the Kapsule API `/32`.
- Tailscale's SNAT stays on, so the private network needs no route back to the mesh range.
- It uses the private network's own resolver and does not accept mesh DNS.

Operators run `tailscale set --accept-routes --accept-dns` after they join.
`tailscale up` resets the preferences it does not name, so the runbook uses `tailscale set`.

#### The Kapsule API ACL

- The ACL replaces Scaleway's default rule.
- The Public Gateway's fixed IP covers the nodes and every operator on the mesh, because the router sends API traffic through the gateway.
- One operator `/32` is the break-glass entry for the first apply and for when Headscale or the router is down.
- A validation rejects `0.0.0.0/0` and any prefix shorter than `/24`.
- In dev the break-glass `/32` stays in the ACL.
  In production it is added only while it is in use.
- Every request still needs the kubeconfig token.
  OpenTofu exposes it as a sensitive output, and it never goes into Git.
- Kapsule's audit logs in Cockpit record who used the API.

#### Infrastructure changes and Atlantis

The CI of the core holds no cloud or cluster credentials, as ADR-0015 decides.
The CI for `reference-deployments/scaleway/` follows the same rule.
It only runs checks that need no cloud access, such as `tofu fmt`, `tofu validate` and the linters.
The CI runner module in the blueprint stays unused.
Changes inside the cluster reach it through Flux, which pulls from Git, as part 4 describes.

In dev an operator runs `tofu plan` and `tofu apply` from their own machine, with the API key of that environment.
The S3 backend uses `use_lockfile`, so a second apply waits until the first one releases the lock in the state bucket.
This needs OpenTofu 1.10 or later, and the blueprint does not set it yet.
Locking stops two applies at the same time, but local applies keep two other problems as the team grows.
A plan is not visible in the pull request.
An operator can also apply a branch that never merges, and then the environment drifts from `main`.

Atlantis is the planned next step, and it must run before stage and production exist.
It runs `tofu plan` for every approved pull request that changes the OpenTofu code, posts the plan as a comment, and applies it before the merge.
Atlantis belongs to the Scaleway reference deployment, as ADR-0017 decides.
It receives the webhooks of this repository, and it acts only on `reference-deployments/scaleway/`.
The Atlantis config lists only the projects in that folder, so a pull request that only changes the core triggers no plan.
Atlantis can move to the core later, when more reference deployments need the same setup.

The common pattern runs plan and apply in GitHub Actions with short-lived credentials.
The cloud issues them in exchange for the OIDC token that GitHub gives each job.
Scaleway IAM documents no way to trust that token, and its identity federation only covers single sign-on for people.
So the pipeline needs long-lived API keys, and those keys must stay on a machine that we control.
If Scaleway adds OIDC federation for workloads, we reconsider GitHub Actions with environment approvals.

This repository is public, and a plan runs code from the pull request, such as an external data source or a provider.
These rules keep the cloud keys away from GitHub and from code that nobody has reviewed.

- `CODEOWNERS` names the owners of `reference-deployments/scaleway/`, and branch protection on `main` requires their review. The approval of a core maintainer alone does not let Atlantis plan or apply.

- Atlantis runs on a VM in the hub. GitHub only sends it webhooks, signed with a shared secret, and holds no Scaleway key.
- The Atlantis VM has its own public IP, because GitHub must reach the webhook and the hub has no Public Gateway.
- A security group on that IP allows incoming traffic only on port 443, and only from the webhook address ranges that GitHub publishes.
- A reverse proxy on the VM passes only the webhook path from the public IP. The Atlantis UI shows the locks and the logs of every job, so operators reach it only over the mesh.
- Atlantis avoids posting full `tofu plan` output to public pull request comments (operators inspect detailed plans in the mesh-only Atlantis UI, or comments are minimized) so IP addresses, project IDs and internal topology are not exposed publicly.
- Atlantis ignores pull requests from forks, and only the members of one GitHub team can run Atlantis commands.
- Atlantis requires both `approved` and `mergeable` in `plan_requirements`, paired with GitHub branch protection requiring `CODEOWNERS` review, because `approved` alone accepts any review and does not enforce `CODEOWNERS`.
- Atlantis applies only pull requests that are approved, mergeable and undiverged. Undiverged means that `main` has not changed since the plan.
- The server config does not let a pull request change the workflow or these requirements.
- Each environment has a plan key and an apply key, and both keys only reach the Project of that environment.
- The plan key can read resources and write the lock file in the state bucket. The apply key can change resources.
- The plan key can still read the state, which holds the kubeconfig token, so the approval before the plan is the main control.
- Prod gets its own Atlantis VM in the hub, so a compromised dev pipeline cannot reach the prod keys.
- Atlantis reaches the Kapsule API over the mesh as a tagged node, so the API ACL does not change.

We also considered Flux's Tofu Controller, because it fits part 4.
It runs inside the cluster, so it cannot repair or recreate the cluster that it runs in.
Atlantis runs in the hub, outside every spoke.

#### Figure

[Operator access](/architecture-viewer/#/view/scaleway-operators/) shows the two operator paths.
On the mesh path, the laptop joins Headscale in the hub and sends traffic over WireGuard to the mesh router.
The router forwards API traffic through the Public Gateway, whose IP is in the ACL.
It forwards browser traffic for the operator tools to the private load balancer and the private Traefik.
On the break-glass path, the laptop calls the Kapsule API directly from the one `/32` in the ACL.
Red marks Headscale, the router and the gateway as single points of failure.

### Part 4: GitOps with Flux

Chosen option: "Flux in each cluster", because Git then shows what runs in every environment, a deploy needs no credentials outside the cluster, and a change only reaches prod through a reviewed pull request that changes the prod leaf.

The SRDP chart must reach the Kapsule cluster of every cloud environment.
Later, stage and prod must run a chart version that dev has already proven.
The old Scaleway stack ran `helm upgrade` from an operator's machine through the `prod-*` recipes.
With that approach, Git does not show which chart version and which values run in an environment.
ADR-0016 publishes the chart and leaves the delivery tool to the deployment.
Andrea's blueprint already installs Flux from OpenTofu, using the `deploy/gitops/` layout.

#### Flux comes with the cluster

OpenTofu installs Flux in each spoke through `spoke_k8s` and the `flux` module.
Flux reconciles exactly one path, which is the environment's leaf `deploy/gitops/clusters/<cloud>/<env>`.
A `tofu apply` therefore leaves a cluster that already deploys from Git, without a separate `flux bootstrap`.
The `spoke` module creates the cluster and `spoke_k8s` installs Flux, so the Kubernetes providers only plan against a cluster that already exists.

#### The GitOps tree

The tree uses three layers.

- `platform/base` holds the cloud-agnostic controllers, such as External Secrets.
- `srdp/base` holds the HelmRelease for the SRDP chart and the values that all environments share.
- `clusters/<cloud>/<env>` is the leaf of one cluster. It holds the ClusterSecretStore, the ExternalSecrets, the values of that environment and its chart version pin.

No leaf refers to another leaf, so each environment upgrades on its own.
The paths change when the tree moves to `reference-deployments/`, and the structure stays the same.

#### The chart and the images

- Flux installs the SRDP chart as OCI from ghcr.io, where every release publishes it, as ADR-0016 decides.
- Each leaf pins one exact SRDP version, which sets the chart version and the tags of the platform images together.
- The four project images go to the hub registry with the commit hash as their tag.
- The platform images come from ghcr.io.
- An ExternalSecret builds the registry pull secret from the registry key in Secret Manager.

#### Secrets

ADR-0016 splits the secrets between the core and the deployment.
The core owns the contract and generates the internal secrets.
This deployment owns the secret manager, which is Scaleway Secret Manager.

Git holds only the names of Secrets and the references into Secret Manager.
External Secrets reads Secret Manager with the key that OpenTofu puts in the cluster.
It creates the Secrets with the fixed names that the chart reads.

- OpenTofu writes the external secrets into Secret Manager, such as the admin of the managed database, the S3 keys, the DNS keys and the registry key.
- The core generates its internal secrets in the cluster, as ADR-0016 describes.
- A `PushSecret` of External Secrets with `updatePolicy: IfNotExists` copies those internal secrets into Secret Manager as a backup. On a cluster rebuild, existing internal secrets are restored from Secret Manager before bootstrap runs, so a newly generated Zitadel master key can never overwrite the backup.
- The key of the break-glass machine user from part 2 lives in Secret Manager, outside the cluster.

#### OpenTofu outputs

Some chart values come from OpenTofu outputs, such as the database host and the bucket names.
OpenTofu writes these outputs into Secret Manager through the `secrets` module, next to the external secrets that it creates.
An ExternalSecret in the leaf turns them into one Secret, and the HelmRelease reads that Secret through `valuesFrom`.
Each key maps to one chart value through `targetPath`.
So the outputs reach the chart on the same path as the external secrets, and nobody copies them by hand.

An earlier alternative used a ConfigMap that OpenTofu writes into the cluster.
That needs the Kubernetes provider to write into the cluster on every apply, and it adds a second path next to External Secrets.
Some outputs are not secret, such as the bucket names.
They go to Secret Manager anyway, because one path for all values is simpler than two.

#### Which version each environment runs

Each leaf pins one exact SRDP version, like a dependency that the deployment imports.
The pin sets the chart and the platform images together.
A new SRDP release reaches a leaf only through a reviewed pull request that changes the pin, and Renovate can open these pull requests.
SRDP release tags and changes to the core never trigger a deploy, as ADR-0017 decides.

Flux in every environment follows `main` of this repository and reconciles only the leaf of its environment.
A merged change to a leaf is a deploy to that environment, and a change to another leaf leaves it alone.
This deployment has no tags of its own, because the tags of this repository are SRDP releases.

- Dev gets every change first, and it is the staging environment for every change.
- A promotion to stage is a pull request that copies the proven pin and values from the dev leaf to the stage leaf.
- A promotion to prod is a pull request that copies them from the stage leaf to the prod leaf.
- Dev and stage can pin a release candidate, such as `v0.4.0-rc.1`, so the owners test it before the SRDP release, as ADR-0016 describes. Prod pins only releases.

`CODEOWNERS` names the owners of the prod leaf, and branch protection on `main` requires their review for every change to it.
That review takes the role that a tag ruleset would have.
A change to a shared base reaches every environment at once, so the bases get the same owners as the prod leaf.
An operator tests such a change on dev first, by pointing dev's Flux at the PR branch with the `git_branch` variable, and points it back after the check.
A pull request that changes a leaf says how to roll back, which is a revert of the pull request.
The `flux` module already sets `ref.branch`, so every environment uses it with `main`.

### Consequences

#### Network topology

- Good, because Scaleway enforces the boundary between environments for networks, IAM and billing.
- Good, because the nodes accept no inbound traffic from the internet.
- Good, because one fixed outbound IP makes the API ACL small and makes an egress allowlist possible later.
- Good, because a separate state bucket and API key per environment means a mistake in dev cannot change prod.
- Good, because dev is identical to stage, so every concept is proven before it reaches customer data.
- Good, because Postgres runs outside the cluster, so a node failure or a memory limit in the cluster cannot stop the platform state.
- Bad, because the Public Gateway is a single point of failure for all outbound traffic, for the API path and for the lakehouse data.
- Bad, because all nodes share one Docker Hub rate limit, until the third-party images are mirrored to ghcr.io.
- Bad, because the gateway, the load balancers and the database keep running when the node pools are at zero, so switching dev off saves only about €20 to €40 per month.
- Bad, because the lakehouse traffic leaves the private network until Object Storage private access is available in `nl-ams`.
- Bad, because a compromise of the hub registry reaches every environment that pulls from it.
- Bad, because the cloud database differs from the Postgres container in Compose and kind, so a problem with TLS or roles can show up only in the cloud.
- Bad, because OpenTofu writes the generated passwords and the kubeconfig into the state, so each state bucket is as sensitive as Secret Manager and must stay private and versioned.
- Bad, because Kapsule runs several nodes, so the rule in [ADR-0002](./0002-api-and-access-strategy.md) applies, and internal service-to-service calls must authenticate with Zitadel service accounts. This is a follow-up after dev proves every concept.

#### A private entry for operators

- Good, because a route without an explicit class lands on the private side, so a mistake hides a route instead of exposing it.
- Good, because the public Traefik has no configuration for the operator routes, so a forged `Host` header returns 404.
- Good, because the NetworkPolicies of the core block the public Traefik from the operator backends, even if a route is misconfigured or the public Traefik is compromised.
- Good, because the public certificate does not cover the operator hostnames.
- Good, because the CI test catches an exposed route before it is deployed.
- Good, because end users need no mesh client, and the demo works from any browser.
- Good, because the operator tools work in the browser with the same login as the apps.
- Good, because the SRDP chart, Compose and kind do not change, so the two targets of the core stay the same.
- Bad, because the deployment must pin, configure and upgrade a second Traefik release with its own IngressClass and ACME resolver.
- Bad, because the deployment must set three values of the SRDP chart, and without them the public Traefik also serves the operator routes.
- Bad, because the private load balancer costs about €17 per month.
- Bad, because each DNS key can get certificates for every name in the zone, so the keys must stay scoped to that zone and live only in Secret Manager.
- Good, because every kind of login failure has a fallback, and dev tests each fallback before stage and prod exist.
- Bad, because operators also log in at the public `auth.<domain>`, so a broken Zitadel locks them out of the operator tools. `kubectl port-forward` is the way in until the login works again.
- Bad, because the break-glass machine user can grant every role, so its key is as sensitive as the Zitadel master key.

#### Operator access to the cluster

- Good, because only the gateway IP and one `/32` reach the Kubernetes API.
- Good, because operator access survives a broken cluster, since Headscale and the router are VMs outside it.
- Good, because end users never need a mesh client.
- Good, because one mesh serves `kubectl` and the operator tools in the browser.
- Good, because CI holds no cloud or cluster credentials, so a compromised workflow cannot change an environment.
- Bad, because the API endpoint stays public, and only the ACL and the token protect it.
- Bad, because Headscale, the mesh router and the Public Gateway are single instances. The break-glass `/32` with `kubectl port-forward` covers their failure in dev.
- Bad, because pre-auth keys are created and handed out by hand, and an operator who leaves needs their node removed in Headscale.
- Bad, because the Headscale VM costs about €10 per month and the router VM adds a small amount on top.
- Bad, because until Atlantis runs, every infrastructure change waits for an operator with the key, and a `tofu plan` only reaches a PR when the operator pastes it.
- Bad, because Atlantis will hold long-lived API keys, so an attacker on an Atlantis VM can change every environment that the VM serves.
- Bad, because the plan only runs after an approval, so a reviewer reads the code before they see its plan.
- Bad, because Atlantis receives the webhooks of every pull request in a public repository that also holds the core, so its config must ignore everything outside its folder.
- Bad, because the plan comments in a public repository show the resource names, the IP addresses and the layout of each environment, even with the sensitive values masked.

#### GitOps with Flux

- Good, because Git shows the chart version and the values of every environment.
- Good, because a deploy needs no cloud or cluster credentials outside the cluster, which matches the CI rule of part 3.
- Good, because a rollback is a revert in Git, and the prod leaf on `main` records exactly what runs in prod.
- Good, because a promotion is a normal pull request with a diff between two leaves, so a reviewer sees exactly what changes in stage or prod.
- Good, because the SRDP pin works like an import, so a new SRDP release never reaches an environment by itself.
- Good, because the OpenTofu outputs reach the chart through External Secrets, without a manual copy.
- Good, because Flux restores drift, so a manual change in the cluster does not last unnoticed.
- Bad, because a merge to `main` deploys to dev at once, so a broken change breaks dev until someone reverts it.
- Bad, because a failed reconcile only shows up in the cluster, so the author must check `flux get` after the merge.
- Bad, because Flux reverts a manual hotfix in the cluster, unless the operator suspends the Kustomization first.
- Bad, because Flux, its controllers and External Secrets are more components to pin and upgrade.
- Bad, because a merge that changes the prod leaf is a deploy to prod, so `CODEOWNERS` and the branch protection on `main` are part of the security of prod.
- Bad, because a change to a shared base reaches every environment at once, so the bases need the review of the prod owners and a test on dev from the PR branch.
- Bad, because the leaves of dev, stage and prod hold copies of the same pin and values, so a promotion can miss a value that changed in dev.
- Bad, because every new SRDP version needs a pull request for each leaf, so a security fix only reaches an environment when someone merges the pull request for its leaf.
- Bad, because the backup of the internal secrets in Secret Manager makes Secret Manager as sensitive as the cluster itself.
- Neutral, because kind and the cloud install the same chart through different paths, so a problem in the Flux layer can show up only in the cloud.

### Production hardening

Production adds these items on top of the dev design.

- A dedicated Kapsule control plane with an SLA.
- The managed database in high-availability mode, with a tested restore.
- At least two nodes in the system pool.
- Monitoring and a recreate runbook for the Public Gateway that keeps its IP.
- The egress allowlist for outbound traffic.
- Object Storage private access once it is available in `nl-ams`.
- VPC peering between the hub and each spoke, when the hub gets a private service that the spokes need. The trade-off is that the hub becomes a network path into every spoke, which weakens the ADR-0006 boundary.
- Two mesh routers per spoke that advertise the same routes, if the Headscale version supports route failover.
- Headscale data on a separate volume, with backups, monitoring and a rebuild runbook.
- Expiry and rotation for every pre-auth key.
- A break-glass `/32` that is only present while it is in use.
- Atlantis in the hub plans and applies every infrastructure change. A local `tofu apply` is then only for break-glass.
- The Atlantis API keys are rotated on a schedule. This stops when Scaleway supports OIDC federation for workloads.

### Customer data

No environment gets customer data before seven conditions are met.
Until then, dev and the demo run on CBS sample data only.

1. The mesh runs in that environment.
2. The managed database runs in that environment.
3. Every hop validates the JWT, as [ADR-0008](./0008-identity-propagation-and-data-contracts.md) requires.
4. The project-scoped RBAC from [ADR-0005](./0005-authorization-and-data-access.md) exists.
5. No data-plane credential outlives a capability token, as [ADR-0009](./0009-data-plane-credential-materialization.md) requires. Today the static reader key in the DuckDB UI breaks this rule.
6. The baseline audit passes.
7. Egress filtering works.

## Pros and Cons of the Options

### One Project for all environments with public nodes

- Good, because it is one OpenTofu root and the cheapest setup.
- Good, because each node has its own Docker Hub rate limit.
- Bad, because environments share IAM, so a dev key can change prod.
- Bad, because every node has a public IP and accepts inbound traffic that only a security group filters.
- Bad, because the outbound IPs change with the nodes, so the API ACL cannot name them.

### One Project per environment without a hub

- Good, because each environment stands completely on its own.
- Bad, because each environment pays for its own registry and its own Headscale VM.
- Bad, because an image or an operator key must be copied to every environment.

### One Traefik with three entrypoints

- Good, because one Traefik, one certificate and one set of middlewares serve both sides.
- Good, because one `curl` test can check the separation.
- Bad, because a missing entrypoint annotation exposes an operator route on the public side.
- Bad, because the public Traefik knows the operator routes, so only the entrypoint annotation keeps them apart.
- Bad, because a Traefik vulnerability or a configuration mistake affects both sides.

### Everything on the public load balancer behind the login

- Good, because it is the simplest setup and costs no extra load balancer.
- Bad, because the read-write Dagster is reachable from the internet, and only the login protects it.
- Bad, because ADR-0005 makes the exposed Dagster UI read-only.

### Operator tools only through `kubectl port-forward`

- Good, because it is the default of the core, so it needs no extra component.
- Good, because it needs no private load balancer.
- Bad, because every operator needs `kubectl` access to use a browser tool.
- Bad, because a port-forward skips the login and the role check.

### An API ACL with the operators' own IPs, and no mesh

- Good, because it needs no VMs.
- Bad, because home and mobile IPs change, so the ACL needs edits all the time.
- Bad, because the operator tools behind the private load balancer stay unreachable.

### The SSH bastion on the Public Gateway

- Good, because Scaleway runs it, so it needs no VM.
- Bad, because it accepts SSH from any IP until `allowed_ip_ranges` is set.
- Bad, because it imports the Project's SSH keys only once, so later keys need a manual reimport.
- Bad, because forwarding to the private load balancer is not verified.

### Scaleway Site-to-Site VPN

- Good, because Scaleway manages it.
- Bad, because it connects networks, so it does not serve a laptop.
- Bad, because it costs about €59 per month.

### Pangolin

- Neutral, because the access model is still under discussion and this ADR follows that outcome.

### The Headscale mesh with login through Zitadel

- Good, because operators use the same identity as in the apps.
- Bad, because a broken cluster takes Zitadel down and locks the operators out of the mesh.

### `helm upgrade` from an operator's machine

- Good, because it needs no extra components in the cluster, and kind already works this way.
- Bad, because Git does not show what runs in an environment.
- Bad, because two operators can overwrite each other's deploys.
- Bad, because every deploy needs cluster credentials on a laptop.

### A CI pipeline that runs `helm upgrade`

- Good, because every deploy follows a merge and leaves a log.
- Bad, because CI then holds cluster credentials, which part 3 rules out.
- Bad, because the CI runner needs a path to the Kubernetes API, so the API ACL must allow it.

### Argo CD

- Good, because its web UI shows the sync state of every app.
- Bad, because that UI is one more operator tool that needs a login and a place behind the private load balancer.
- Bad, because the blueprint already installs Flux from OpenTofu, and the Azure design that the blueprint was ported from also uses Flux.

## Not verified

### Network topology

- Whether a replaced Public Gateway keeps its IP. The `egress-gateway` module creates the IP as a separate resource, so only an apply that replaces the gateway is left to test.
- Whether Scaleway offers a highly available Public Gateway type.
- When Object Storage private access comes to `nl-ams`, and what it costs.
- Whether the Container Registry has a private-network endpoint. The Scaleway documentation describes none.
- Whether VPC peering works between Projects. The blueprint records an `invalid argument(s)` error from the API for a connector between Projects.

### A private entry for operators

- Whether Scaleway's private load balancer accepts the annotations above with Kapsule's cloud controller in `nl-ams`.
- Whether Kapsule's default CNI, Cilium, enforces NetworkPolicy without extra settings.
- Whether the HelmRelease of the private Traefik installs cleanly next to the SRDP chart, because both Traefik charts ship the same CRDs.
- Whether the private Traefik can use the forward-auth middleware of the chart. The v3.6.2 code loads `Middleware` objects without a class check, but no test has confirmed it.
- Whether a Scaleway DNS key can be limited to `ops.<domain>`, so the private Traefik cannot change the public records.
- Whether a Scaleway IAM policy can limit the read access to one secret in Secret Manager to the IAM group of the operators.
- Whether the break-glass machine user can restore the admin role of a human admin through the Zitadel API alone.

### Operator access to the cluster

- Whether the API ACL needs `scaleway_ranges` for Kapsule's own components.
- Whether the Headscale version in the blueprint supports failover between two subnet routers.
- How long existing mesh connections keep working while Headscale is down.
- Whether Scaleway Object Storage supports the conditional writes that `use_lockfile` needs.
- Whether Scaleway IAM supports OIDC federation for workloads. We found no documentation of it.
- Whether a bucket policy can limit the plan key to the lock file in the state bucket.
- Whether the undiverged requirement works with the checkout strategy that the Atlantis config uses.
- Whether Atlantis can require the review of the code owners before a plan, through its `mergeable` requirement and the branch protection on `main`.
- Whether Atlantis can post a short summary of the plan on the pull request and keep the full plan in its UI on the mesh.
- How the security group follows changes to the webhook address ranges that GitHub publishes.

### GitOps with Flux

- Whether Flux reads the SRDP chart as OCI from ghcr.io without credentials.
- Whether Renovate updates an exact chart version in a `HelmRelease` that reads an OCI repository.
- In which order Flux and External Secrets come up on a fresh cluster, and whether the HelmRelease waits for its Secrets, including the Secret with the OpenTofu outputs.
- Whether the HelmRelease reconciles at once when the Secret with the OpenTofu outputs changes.
- Whether Renovate can propose release candidates for the dev and stage leaves and only releases for the prod leaf.
- Whether External Secrets restores the internal secrets on a rebuilt cluster before the core secret-generation init step runs, so that the init step finds them and generates no new ones.

## Related

[ADR-0002](./0002-api-and-access-strategy.md) (zero trust), [ADR-0006](./0006-deployment-and-project-isolation-model.md) (deployment as the isolation unit), [ADR-0013](./0013-platform-state-and-network-needs.md) (platform state and network needs), [ADR-0014](./0014-ingress-and-login.md) (ingress and login), [ADR-0015](./0015-operator-access.md) (operator access), [ADR-0016](./0016-releases-and-delivery.md) (releases and delivery), [ADR-0017](./0017-core-platform-and-reference-deployments.md) (core and reference deployments), [Kubernetes primer](../10-kubernetes-primer.md).

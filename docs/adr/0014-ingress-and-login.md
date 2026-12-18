---
status: proposed
date: 2026-12-02
decision-makers: Thomas Start
---

# Ingress and login in the core

## Context and Problem Statement

[ADR-0002](./0002-api-and-access-strategy.md) puts Traefik, Zitadel and oauth2-proxy at the edge.
[ADR-0005](./0005-authorization-and-data-access.md) checks a role per route and makes the exposed Dagster UI read-only.
The read-write Dagster webserver can start runs and wipe assets.
It is an operator tool, and the core must not expose it.

The demo environment exposes the read-only Dagster and the DuckDB UI to people outside the team, so these two stay reachable behind the login.
Every browser path goes through Zitadel, so a login loop or a broken Zitadel locks everybody out, the operators included.

[ADR-0017](./0017-core-platform-and-reference-deployments.md) lets a reference deployment add its own entries next to the chart, such as a private Traefik for operators.
The core must stay safe when a deployment does that.

This ADR records how the core handles ingress and login on both targets.
[ADR-0019](./0019-scaleway-reference-deployment.md) records the private entry that the Scaleway reference deployment adds.

## Considered Options

1. One Traefik and no route to the read-write Dagster.
2. One Traefik with an operator route to the read-write Dagster, behind a flag.
3. Two Traefik releases in the chart, one public and one private.

## Decision Outcome

Chosen option: "One Traefik and no route to the read-write Dagster", because every deployment gets the same safe default, and a reference deployment can still add a private entry next to the chart.

### One Traefik

- Compose and the chart each run one Traefik. In Kubernetes it has the name `srdp-traefik` and the IngressClass `srdp-traefik`.
- Every route of the chart sets `ingressClassName: srdp-traefik` explicitly.
- The read-write Dagster has no route. On Kubernetes an operator opens it with `kubectl port-forward`.
- On a Compose host the exposed webserver runs read-only through `docker-compose.prod.yml`, and operators use the Dagster CLI in the containers.
- A browser route for operators is an option of a reference deployment, as ADR-0019 shows for Scaleway.

### What sits where

| Routes | Role |
|:---|:---|
| Hub page, marimo, Streamlit, Marquez, the API | `user` |
| Read-only Dagster, DuckDB UI | `demo` |
| Zitadel (`auth.<domain>`) | Own login (bypasses forward-auth) |
| Read-write Dagster | No route |

The DuckDB UI is a SQL console behind the login.
It connects to the DuckLake catalog as `ducklake_reader` (`READ_ONLY`) and reads lakehouse files with the S3 reader key, so it cannot mutate the catalog or data files.
That credential is still deployment-wide across every table in the catalog.
It stays reachable for demos on sample data only.
Before any customer data arrives, it gets scoped credentials as [ADR-0009](./0009-data-plane-credential-materialization.md) requires.
A reference deployment with a private entry can also move it there.

### A second Traefik next to the chart

Traefik v3.6 has no class filter by default.
Without `providers.kubernetesIngress.ingressClass`, it serves every Ingress whose IngressClass belongs to the Traefik controller.
The chart sets no class filter today, and it makes `srdp-traefik` the default IngressClass of the cluster.
A second Traefik in the same cluster would therefore leak its routes to the chart's Traefik.

A reference deployment with a second Traefik sets three values of the chart.

- `traefik.providers.kubernetesIngress.ingressClass: srdp-traefik`, so the chart's Traefik serves only its own Ingress class.
- `traefik.providers.kubernetesCRD.ingressClass: srdp-traefik`, so the chart's Traefik also filters `IngressRoute` CRDs strictly instead of matching every unannotated CRD in the cluster.
- `traefik.ingressClass.isDefaultClass: false`, so the deployment can make its own class the default.

The chart's Zitadel `IngressRoute` (`zitadel-ingressroute.yaml`) must carry the `kubernetes.io/ingress.class: srdp-traefik` annotation so the public Traefik serves it while a second Traefik ignores it.
A core change can make both class filters the default of the chart, because every route of the chart names its class.

### Domain and certificates

Each deployment sets its own domain in `global.domain`.
SRDP's own dev and demo environments use subdomains of `srdp.dev`, such as `dev.srdp.dev`.
A customer deployment uses a subdomain of the customer's own domain, such as `data.customer.example`.
The chart gets its certificates through the ACME resolver in `traefik.certResolver`, or it uses a certificate that the deployment provides.
How a deployment proves that it owns the domain is a choice of the deployment.

### Login without loops

The forward-auth middleware only sits on app routes.
One oauth2-proxy checks the requests of every Traefik, including a second Traefik that a reference deployment adds.
Three groups of routes bypass it, so the login can never send a request back into itself.

- `/oauth2/*` on every hostname, with the sign-in page, the callback and the sign-out.
- Everything on `auth.<domain>`, which is Zitadel and its login UI.
- oauth2-proxy's own error page.

Three more rules prevent login failures.

- The `oauth-errors` middleware must only catch 401 so a signed-in user without the role gets a 403 page instead of looping back to sign-in.
  Today both Compose (`config/traefik/dynamic/srdp.yml`) and the chart (`templates/ingress-auth.yaml`) still catch 403 and need a core fix.
- The login uses one redirect URI on `auth.<domain>`. The cookie domain `.<domain>` makes one login valid on every hostname under the domain.
- On local kind clusters, oauth2-proxy resolves `auth.<domain>` to the ClusterIP of the chart's Traefik with `hostAliases` so the issuer check stays inside the cluster with TLS and issuer verification on.
  Cloud and GitOps deployments clear `hostAliases` (`[]`) and resolve `auth.<domain>` through DNS instead, because ClusterIPs are dynamic.

### When the login fails

Every browser path goes through Zitadel, also for operators.
A broken or misconfigured Zitadel therefore locks the operators out of every browser tool.
`kubectl` and the operator network of a deployment do not depend on Zitadel.
When the login fails, an operator reaches a tool with `kubectl port-forward`, which skips Traefik and the login.
On Compose, the operator uses a shell on the host.

Two rules keep Zitadel itself recoverable.

- At least two human admins exist, and both use MFA.
- The password lockout stays off, because the login page is reachable for everyone and anyone could lock an admin account.
  MFA and a planned rate-limit middleware on the login paths in Traefik protect against password guessing.

OIDC bootstrap and platform secret generation decide how SRDP creates and restores the admin role.
Recovery of Zitadel itself, such as a changed master key or a restore from backup, is covered separately.
A reference deployment adds its own fallback for each kind of login failure, as ADR-0019 shows for Scaleway.

### Tests

A new test in `tests/deploy/test_chart.py` renders the chart and fails when a route has no `ingressClassName: srdp-traefik`.
The same test fails when a route points at the read-write Dagster webserver.

### Consequences

- Good, because every deployment gets the same safe default, and no route of the core reaches the read-write Dagster.
- Good, because Compose and Kubernetes each run one Traefik, so the two targets stay the same.
- Good, because a reference deployment can add a private entry with two chart values and its own components.
- Good, because the login has fixed bypass routes, so it cannot send a request back into itself.
- Bad, because an operator needs `kubectl` access, or a shell on the Compose host, to use the read-write Dagster.
- Bad, because a port-forward skips the login and the role check.
- Bad, because operators also log in at `auth.<domain>`, so a broken Zitadel locks them out of every browser tool until they use a port-forward.
- Bad, because the DuckDB UI still uses a deployment-wide reader credential until ADR-0009 scoped credentials are implemented.
- Bad, because the chart's Traefik also serves the routes of a second Traefik when the deployment does not set the class filter.

## Pros and Cons of the Options

### One Traefik with an operator route behind a flag

- Good, because a deployment can switch on a browser route for operators without its own Ingress.
- Bad, because the core would need an operator IngressClass and a private entry, and those differ per deployment.
- Bad, because a flag set by mistake puts the read-write Dagster on the only Traefik, which faces the internet in most deployments.

### Two Traefik releases in the chart

- Good, because the public Traefik does not know the operator routes.
- Bad, because every deployment gets a second Traefik and a second load balancer, also Compose and kind, where a local machine is one trust zone.
- Bad, because two aliases of the Traefik subchart in one release ship the same CRDs.
- Bad, because the operator setup differs per deployment, so the core would fix a choice that belongs to a reference deployment.

## Not verified

- Whether Zitadel ships with the password lockout off.
- Whether Traefik's CRD provider filters `IngressRoute` objects by `spec.ingressClassName`, or only by the `kubernetes.io/ingress.class` annotation.

## Related

[ADR-0002](./0002-api-and-access-strategy.md) (Traefik and Zitadel at the edge), [ADR-0005](./0005-authorization-and-data-access.md) (role per route, read-only Dagster), [ADR-0008](./0008-identity-propagation-and-data-contracts.md) (the identity headers are hints), [ADR-0009](./0009-data-plane-credential-materialization.md) (scoped credentials), [ADR-0017](./0017-core-platform-and-reference-deployments.md) (core and reference deployments), [ADR-0019](./0019-scaleway-reference-deployment.md) (Scaleway reference deployment).

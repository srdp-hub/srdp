---
title: Architecture & Conventions
icon: lucide/blocks
---

# Architecture & Conventions

## Architecture model

This page is the full reference.
For a first introduction, read the [platform overview](02-platform-overview.md).

The architecture model shows how SRDP is built, who uses it and where it runs.
Use the view list in the viewer to move between the context, component, deployment and sequence views.
Dashed items are planned.
Dotted amber items are still open for discussion.
Each element links to the ADRs that relate to it.

<iframe src="/architecture-viewer/#/view/index/" title="SRDP architecture model" style="width: 100%; height: 80vh; min-height: 600px; border: 0;" loading="lazy"></iframe>

The [architecture viewer](/architecture-viewer/#/view/index/) opens the same model in its own browser tab.
The model lives in the `architecture/` folder of the repository.

## Service topology

Both deployment targets (Docker Compose and Helm) run the same logical services.
Compose runs 17 containers (15 long-running, 2 that run once) and 1 optional container.
Quarto is a Helm chart service that is off by default.
Compose does not run it.

| Container | Role | Image | Notes |
|:---|:---|:---|:---|
| `srdp-postgres` | Shared platform database | `postgres:18-alpine` | Hosts databases for Zitadel, Dagster, Marquez and DuckLake |
| `srdp-setup` | Creates databases, roles and the Garage bucket | Built from `deploy/docker/srdp-setup.Dockerfile` | Runs on every deploy, then exits |
| `srdp-traefik` | Reverse proxy, TLS termination | `traefik:v3.7.23` | |
| `srdp-zitadel-init` | Database schema bootstrap | `ghcr.io/zitadel/zitadel:v4.23.2` | Runs once then exits |
| `srdp-zitadel` | Identity provider (OIDC) | `ghcr.io/zitadel/zitadel:v4.23.2` | API, console, OIDC endpoints |
| `srdp-zitadel-login` | Hosted login UI | `ghcr.io/zitadel/zitadel-login:v4.23.2` | Separate Next.js app since Zitadel v4 |
| `srdp-oauth2-proxy` | Forward-auth middleware | `quay.io/oauth2-proxy/oauth2-proxy:v7.15.6` | |
| `srdp-dagster-code` | User pipeline code (gRPC) | Built from `projects/cbs-example/Dockerfile` | Separate so pipeline code can update independently |
| `srdp-dagster-webserver` | Orchestration UI | Built from `deploy/docker/dagster-webserver.Dockerfile` | No source code, connects to code server over gRPC |
| `srdp-dagster-daemon` | Schedule & sensor execution | Same image as webserver | Must be a separate process per Dagster's architecture |
| `srdp-api` | Catalog and Dagster status API | Built from `projects/cbs-example/api/Dockerfile` | FastAPI |
| `srdp-marimo` | Reactive notebook app | Built from `projects/cbs-example/notebooks/` | App content is tenant-owned |
| `srdp-streamlit` | Dashboard app | Built from `projects/cbs-example/streamlit/` | App content is tenant-owned |
| `srdp-duckdb-ui` | SQL console on DuckLake | Built from `services/duckdb-ui/` | |
| `srdp-hub` | Landing page with links to the apps | Built from `services/hub/` | |
| `srdp-marquez` | Lineage API | `marquezproject/marquez:0.51.1` | |
| `srdp-marquez-web` | Lineage UI | `marquezproject/marquez-web:0.51.1` | |
| `srdp-garage` | S3 server for testing DuckLake on S3 | `dxflrs/garage:v2.4.1` | Optional, Compose profile `s3` |

**Why so many containers?** Zitadel requires a one-time init container and ships its login UI as a separate app since v4. Dagster requires three processes by design: the code server (isolates user code), the webserver (UI), and the daemon (runs schedules/sensors/backfills). These cannot be merged without breaking the tools' architecture.

## Background: edge routing & authentication

Three components cooperate at the edge (Traefik, OAuth2-Proxy, and Zitadel), and the relationship between them is a recurring source of confusion. This section is the shared mental model; the mechanical config lives under [Component configuration](#component-configuration).

### Roles at the front door

They are not competing proxies. Each plays a distinct role:

| | Traefik | OAuth2-Proxy (our mode) | Zitadel |
|:---|:---|:---|:---|
| Category | Reverse proxy / router | Authentication checker | Identity provider (OIDC issuer) |
| Moves application traffic? | **Yes**, every request | **No**, only the `/oauth2/auth` yes/no check | No |
| Routes by hostname | Yes (`dagster`/`marimo`/`streamlit`/`api` and others) | No | No |
| TLS termination | Yes | No | Terminates its own |
| Load balancing | Yes | No | No |
| Runs the OIDC login flow | No | Yes | Yes (is the issuer) |
| Issues the session cookie | No | Yes | No |

Despite its name, **OAuth2-Proxy is not a general-purpose reverse proxy in this setup.** It *can* run as one (see "standalone" below), but we run it in **forward-auth mode**, where it carries no application traffic and only answers one question (*is this request authenticated?*), running the login redirect if not.
> Keeper sentence: *Traefik routes and load-balances all traffic; OAuth2-Proxy only decides whether a request is authenticated. The reverse proxy cannot be replaced by the auth checker.*

### Why SRDP uses forward-auth

OAuth2-Proxy supports two deployment models. We deliberately use the second.

**Standalone (rejected).** OAuth2-Proxy is the edge server and carries every byte to a single upstream:

```mermaid
flowchart LR
    C[Client] -->|TLS| O["OAuth2-Proxy<br/>(edge, in the data path)"]
    O --> A[one upstream app]
```

**Forward-auth (what SRDP runs).** Traefik is the edge and the data path; OAuth2-Proxy sits to the side as an auth oracle:

```mermaid
flowchart LR
    C[Client] -->|TLS| T["Traefik<br/>(router + TLS + LB)"]
    T -. "subrequest /oauth2/auth" .-> O["OAuth2-Proxy<br/>(auth checker)"]
    O -. OIDC .-> Z["Zitadel<br/>(issuer)"]
    O -. "202 + X-Auth-* headers" .-> T
    T -->|dagster.domain| D[dagster-webserver]
    T -->|marimo.domain| M[marimo]
```

Per request, as a sequence:

```mermaid
sequenceDiagram
    participant C as Client (browser)
    participant T as Traefik
    participant O as OAuth2-Proxy
    participant Z as Zitadel
    participant B as Backend
    C->>T: HTTPS request (TLS terminated)
    T->>O: forward-auth subrequest /oauth2/auth
    alt no valid session
        O-->>T: 401
        T-->>C: 302 redirect to login
        C->>O: /oauth2/sign_in
        O->>Z: OIDC handshake
        Z-->>O: identity + tokens
        O-->>C: set session cookie
    else valid session
        O-->>T: 202 + X-Auth-Request-* headers
        T->>B: forward original request + headers
        B-->>C: response
    end
```

Standalone is rejected because SRDP fronts several apps on separate hostnames behind one Zitadel. Standalone fronts essentially **one** app per instance and lacks host-based routing, multi-domain TLS/ACME, load balancing (algorithms, health checks, failover), and middleware chaining. The reverse proxy is mandatory; the auth checker plugs into it. Traefik could be swapped for nginx/Envoy/a cloud load balancer, but it cannot be deleted in favour of OAuth2-Proxy.

### Traefik is the north-south edge only

Traefik handles **external** traffic (client → platform). It is **not** in the path for **east-west** service-to-service calls, which run directly on the internal network. Traefik is only on `srdp-app` and cannot even reach PostgreSQL on `srdp-db`.

This is why edge authentication is not sufficient on its own:

```mermaid
flowchart LR
    X["Any process on<br/>the internal network"] -->|"direct call, forged X-Auth-Request-* headers<br/>(skips Traefik + the auth check)"| B[Backend service]
    T[Traefik edge check] -.->|bypassed| B
```

Any process on the internal network can call a backend directly with forged `X-Auth-Request-*` headers, bypassing the edge check entirely. "It's behind Traefik" is **not** a security guarantee for internal callers. The resolution is that every service making an authorization decision must validate the forwarded Zitadel JWT itself (signature/issuer/audience/expiry) and never trust plain headers (see [ADR-0008](adr/0008-identity-propagation-and-data-contracts.md)).

### What Zitadel authorizes (and what it does not)

This section and the access model below describe the target design.
Today the platform has edge authentication with Traefik, OAuth2-Proxy and Zitadel.
The policy enforcement point, capability tokens, data contracts and project roles are not built yet ([ADR-0005](adr/0005-authorization-and-data-access.md), [ADR-0008](adr/0008-identity-propagation-and-data-contracts.md), [ADR-0009](adr/0009-data-plane-credential-materialization.md)).

Zitadel is the single OIDC issuer: **one user = one login** (one username/password), with SSO across all apps via the shared OAuth2-Proxy session cookie on the base domain (`srdp.localhost` locally). Zitadel covers **authentication** and **coarse authorization** only. Fine-grained data and compute scope live one layer down:

```mermaid
flowchart TD
    U["WHO you are<br/>Zitadel: one login (SSO via OAuth2-Proxy)"] -->|identity JWT + coarse claims| PEP
    R["COARSE authz<br/>Zitadel roles: reader/writer/admin per project;<br/>which edge services you may open"] -.-> PEP
    PEP["PEP / API (ADR-0008)<br/>validates JWT, looks up grants,<br/>mints capability token<br/>(principal · project · contract@version · actions · TTL)"]
    PEP -->|"read: columns/rows"| DC["FINE data authz<br/>data contract → which tables/columns/rows"]
    PEP -->|"action: trigger-job"| CMP["COMPUTE authz<br/>Dagster job"]
```

So a data contract is **not** attached inside Zitadel; it is a separate artifact the PEP joins to your Zitadel identity at request time. See [ADR-0008](adr/0008-identity-propagation-and-data-contracts.md) for the capability-token and data-contract model, and the access model below for how subjects and scopes relate.

### Access model: tenants, projects, and grants

The access model uses a small, fixed vocabulary; keeping the terms separate is what keeps it simple.

- **Deployment**: the broadest scope and the strongest isolation boundary. One SRDP instance with its own Zitadel, storage, and PostgreSQL. Nothing crosses a deployment (no tenant, project, grant, or contract); separate deployments are independent islands.
- **Tenant**: an organization (a Zitadel Organization), and the single subject-org term. Each tenant has **principals**: users (people) and service keys (machine-to-machine). One tenant is the **deployment owner**: it owns the deployment and decides single vs multi tenancy and the project landscape; other tenants are admitted as participants. A deployment hosts one or many tenants at the owner's choice. Single-tenant is the recommended default for hard isolation; co-hosted tenants are separated by catalog/project plus RBAC, which is softer than separate deployments.
- **Project**: a bundle of Dagster code locations, services and endpoints (see [ADR-0011](adr/0011-project-onboarding-and-extension.md)). Owned by a tenant; the data and pipeline unit. It shares its tenant's DuckLake catalog by default and can be split into its own. A deployment may also attach non-project catalogs (shared reference data), so not every catalog is a project.

A *consumer* is not a separate entity: it is a participant tenant whose access is contract-scoped read (the shared-BI mode).

```mermaid
erDiagram
    DEPLOYMENT ||--|| TENANT : "owned by (1 owner tenant)"
    DEPLOYMENT ||--o{ TENANT : "hosts (owner sets single/multi)"
    TENANT ||--o{ PRINCIPAL : "has users + service keys"
    TENANT ||--o{ PROJECT : owns
    TENANT }o--o{ PROJECT : "participates in"

    PRINCIPAL ||--o{ RBAC_GRANT : holds
    PROJECT ||--o{ RBAC_GRANT : "scoped to"

    PROJECT ||--o{ DATA_CONTRACT : exposes
    DATA_CONTRACT ||--o{ CONTRACT_GRANT : "exposed via"
    PRINCIPAL ||--o{ CONTRACT_GRANT : grantee

    TENANT {
        string zitadel_org
    }
    PRINCIPAL {
        enum kind "user | service_key"
    }
    PROJECT {
        string ducklake_catalog
        string code_location
    }
    RBAC_GRANT {
        enum role "reader | writer | admin | service"
    }
    DATA_CONTRACT {
        string version
    }
    CONTRACT_GRANT {
        string scope "columns / rows / consent / purpose"
    }
```

**Two tiers of access.** Project access is granted at two grains:

- **Tenant ↔ project (membership, coarse).** Every project has an owner tenant (normally its creator, the deployment owner by default) that controls its grants and lifecycle. Other tenants can *participate* in a project they don't own (the cross-tenant, shared case). Membership gates which organizations may touch a project at all.
- **Principal ↔ project (RBAC, fine).** Within a project the tenant can reach, each principal (user or service key) holds its own role (reader, writer, admin, or a service role). Not everyone in a tenant has the same access.

A principal's grant on a project is valid only if its tenant owns or participates in that project: tenant membership is the outer gate, the principal grant is the actual permission.

**Resource types**, granted through the roles above:

- **Service** (Dagster UI, marimo, the API and the other services): a service role, enforced at the Traefik edge.
- **Compute** (jobs, asset materializations): the writer role's trigger-job capability.
- **Data** (catalog and table, down to columns and rows): project RBAC for coarse access, data contracts for fine scope.

**Tiered by design.** The mandatory core is deployment, tenant, project, principals, and project-scoped RBAC ([ADR-0005](adr/0005-authorization-and-data-access.md)); this is a complete access model on its own. Data contracts, fine column/row/consent scope, contract-scoped consumer access, and finer compute management ([ADR-0008](adr/0008-identity-propagation-and-data-contracts.md), [ADR-0009](adr/0009-data-plane-credential-materialization.md)) are an opt-in layer enabled only when a deployment needs shared BI, regulated data, or per-consumer scope. The core never depends on the optional layer. Fine-grained or shared access does require the contract layer; without it, access is coarse (whole-project).

### What a data contract enforces on reads and writes

A data contract is one artifact doing different jobs depending on direction:

| Direction | Contract's role | What authorizes the principal |
|:---|:---|:---|
| **Read / consume** | enforces fine-grained access (which columns/rows you may see) via the evaluator on mediated tiers | the contract grant itself |
| **Write / ingest** | validates incoming data (schema + quality) | the coarse project writer grant (RBAC) |

```mermaid
flowchart LR
    subgraph Read [Read path]
        RU[Consumer] -->|capability token| EV["Evaluator (mediated tier)"]
        EV -->|contract: allowed columns/rows| RD[(Project data)]
    end
    subgraph Write [Write path]
        WU[Writer] -->|"action: trigger-job (RBAC)"| DAG[Dagster pipeline]
        DAG -->|"platform-held writer credential"| GATE{"Quality + integrity gate<br/>(schema checks, reject replace on raw)"}
        GATE -->|conforms| RD
        GATE -.->|rejects| QZ[Quarantine]
    end
```

Fine-grained, column/row access control applies to **reads**. On the **write** path the contract is a data-quality gate, not a per-principal permission, and that is sufficient, because the write-path risk is **integrity/availability, not confidentiality**: a write can corrupt or destroy data, but it cannot leak it. Write authorization is therefore coarse: endpoint availability + a project-level writer grant.

Two properties must hold for this to stay safe:

- **The ingest gate covers integrity, not just schema.** It must reject destructive writes on raw (the append-only / write-mode invariant, [ADR-0004](adr/0004-data-organization-and-ingestion.md)), not only validate that data conforms; schema validation alone does not stop a `replace` that wipes history.
- **The writer credential is platform-held, never user-held.** The DuckLake Writer role grants `SELECT` alongside `INSERT/UPDATE/DELETE`, so a direct writer connection is also a read-everything connection that bypasses contract-scoped reads. Writes stay leak-free only because the credential lives with Dagster (writes are pipeline-mediated) and the user holds the `trigger-job` action, not the connection. See [ADR-0008](adr/0008-identity-propagation-and-data-contracts.md) and the H1 credential-materialization spike.

## Naming conventions

### Containers

All containers use the prefix `srdp-`:

```
srdp-postgres
srdp-setup
srdp-traefik
srdp-zitadel
srdp-zitadel-init
srdp-zitadel-login
srdp-oauth2-proxy
srdp-dagster-webserver
srdp-dagster-daemon
srdp-dagster-code
srdp-api
srdp-marimo
srdp-streamlit
srdp-duckdb-ui
srdp-hub
srdp-marquez
srdp-marquez-web
srdp-garage
```

Every container has an explicit `container_name` in `docker-compose.yml` to prevent auto-generated names.

### Networks

| Name | Purpose |
|:---|:---|
| `srdp-app` | Services exposed via Traefik (HTTP traffic) |
| `srdp-db` | Database access (PostgreSQL only) |

### Volumes

| Name | Purpose |
|:---|:---|
| `srdp-pgdata` | PostgreSQL data directory |
| `srdp-dagster-compute-logs` | Dagster compute log storage |
| `srdp-ducklake-data` | DuckLake data files on a local volume |
| `srdp-garage-data` | Garage data, with the `s3` profile |

### Domains

Local development uses `*.srdp.localhost` with mkcert certificates:

| Domain | Service |
|:---|:---|
| `auth.srdp.localhost` | Zitadel |
| `dagster.srdp.localhost` | Dagster webserver |
| `marimo.srdp.localhost` | Marimo |
| `streamlit.srdp.localhost` | Streamlit |
| `api.srdp.localhost` | API |
| `duckdb.srdp.localhost` | DuckDB UI |
| `marquez.srdp.localhost` | Marquez |
| `srdp.localhost` | Hub page |

### Databases

One shared PostgreSQL instance. Each service gets its own database and user, created by the `srdp-setup` service from the `[setup]` table in the repo-root `srdp.toml` (Compose) or `setup.databases` in the chart's `values.yaml` (Kubernetes):

| Database | User | Used by |
|:---|:---|:---|
| `zitadel` | `zitadel` | Zitadel identity provider |
| `dagster` | `dagster` | Dagster run/event storage |
| `marquez` | `marquez` | Marquez lineage storage |
| `ducklake` | `postgres` | DuckLake catalog metadata (one schema per catalog) |

Today DuckLake uses its default metadata schema (`public`) in the `ducklake` database. The planned catalog definition ([ADR-0012](adr/0012-dlt-alongside-dagster.md)) gives each DuckLake catalog its own metadata schema. By default a tenant's projects share one catalog, and a project that is split out into a dedicated catalog gets its own schema (for example `ducklake_sales`, see [ADR-0006](adr/0006-deployment-and-project-isolation-model.md)). All four databases live in the single PostgreSQL instance, so one backup covers them.
On Kubernetes, the Bitnami subchart's `auth.*` fields create `zitadel` instead, so its entry in `setup.databases` is disabled.

## Component configuration

### PostgreSQL

Shared across all services. The `srdp-setup` service (`src/srdp/setup/`) creates the per-service databases and roles before any consumer starts, and it resets each role's password on every run, so it also repairs an existing volume. Adding a new service database means adding an entry to both the `[setup]` table in `srdp.toml` and the chart's `setup.databases`, plus a `SETUP_PASSWORDS__<ROLE>` env var on the setup service if the entry has its own role.

### Traefik

- `config/traefik/traefik.yml` holds the static configuration, and the file provider reads the routing from `/etc/traefik/dynamic/`.
- Every router, service and middleware is in `config/traefik/dynamic/srdp.yml`, with hostnames templated from `SRDP_DOMAIN`.
  Zitadel and Zitadel Login use a `serversTransport` with `insecureSkipVerify` for the self-signed backend.
- Compose mounts each routing file on its own, so an overlay can add a routing file of its own to `/etc/traefik/dynamic/`.
- TLS: mkcert certificates locally (via `tls.stores.default` in `dynamic/local-tls.yml`, mounted by `docker-compose.override.yml`), Let's Encrypt in production (via the ACME cert resolver on the `websecure` entrypoint in `docker-compose.prod.yml`).

### Zitadel

- Runs with TLS enabled (`ZITADEL_TLS_ENABLED: true`) using the same mkcert certificates.
- `zitadel-init` runs once to bootstrap the database schema, then exits.
- `zitadel-login` is the hosted Next.js login UI, connected via a personal access token generated during init.

### OAuth2-Proxy

- Configured as a Traefik forward-auth middleware (`zitadel-auth`).
- Protects all app services (Dagster, Marimo, Streamlit, API, DuckDB UI, Marquez and the hub). Requests are redirected to Zitadel for OIDC login.
- The `dagster.srdp.localhost` domain is included in the oauth2-proxy router rule alongside the other app domains.

### Dagster

Three containers, two images:

- **dagster-webserver** and **dagster-daemon** share an image (`dagster-webserver.Dockerfile`) that installs only the `[infra]` extra, with no source code. They connect to the code server over gRPC.
  On Kubernetes the chart runs the same image for them, so both targets run the Dagster version in `uv.lock`.
- **dagster-code** uses the project Dockerfile (`projects/cbs-example/Dockerfile`) which installs the full `srdp` package plus project code. It runs `dagster code-server start` to expose definitions over gRPC.
- The Helm chart uses `dagsterApiGrpcArgs` to configure the same gRPC server. The Dagster Helm chart manages the command internally, so `code-server` vs `api grpc` only applies to the Docker Compose setup.
- `dagster.yaml` configures PostgreSQL storage and the run launcher (`DefaultRunLauncher` locally, `K8sRunLauncher` in production).
- `workspace.yaml` tells the webserver/daemon where to find the code server (`srdp-dagster-code:3030`).

### Apps

Marimo, Streamlit, the DuckDB UI and the hub page need no database of their own.
Traefik routes them through the same OAuth2-Proxy auth chain as Dagster.
Quarto is a generic runtime in `services/quarto/`.
The Helm chart can run it, and it is off by default.

## Directory layout

```
config/
  dagster/
    dagster.yaml          # Dagster storage & run launcher config
    workspace.yaml        # Code server location
  traefik/
    traefik.yml           # Traefik static configuration
    dynamic/              # Routing (srdp.yml) and the local certificate (local-tls.yml)
deploy/
  docker/
    docker-compose.yml    # Local development stack
    docker-compose.override.yml  # TLS cert mounts
    dagster-webserver.Dockerfile
    srdp-setup.Dockerfile # Database/role bootstrap service
    certs/                # mkcert certificates (gitignored)
  kubernetes/
    srdp-chart/           # Helm umbrella chart
projects/
  cbs-example/            # Example Dagster project
    Dockerfile
    src/etl/
    notebooks/            # Marimo notebook (tenant-owned content)
services/
  duckdb-ui/              # SQL console runtime
  hub/                    # Landing page
  quarto/                 # Generic reporting runtime (Helm only, off by default)
src/
  srdp/                   # Core platform library (incl. setup/ for srdp-setup)
```

# Changelog

All notable changes to SRDP are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- `just cis-chart` checks the rendered Helm chart against Section 5 of the CIS Kubernetes Benchmark with kubescape (#202).
  It fails on a finding that `deploy/kubernetes/cis-accepted-findings.toml` does not accept.
  `just cis-bench` scans the deployed kind stack and writes a summary that gives each finding an owner.
  `docs/cis-benchmark.md` records the baseline.

### Changed

- The kind cluster runs the node image `kindest/node:v1.37.0`, pinned by digest, whatever kind binary is installed.

## [0.4.1] - 2026-12-29

Upgrade soon, because `0.4.0` has a login service with known account takeovers.
Make a backup of Postgres first. Zitadel changes its database during the upgrade, so going back to `0.4.0` needs that backup.
On Kubernetes, nobody can sign in until the Job `srdp-zitadel-setup` completes.

Replace the cookie secret of oauth2-proxy after the upgrade, so that older sessions stop working. Everyone must sign in again.

- Docker Compose: empty `OAUTH2_PROXY_COOKIE_SECRET` in `deploy/docker/.env`, and run `just docker-up-release 0.4.1 -d`. It generates a new value.
- Kubernetes: put 32 new random characters in the key `cookie-secret` of the Secret `srdp-oauth2-proxy`, and restart the Deployment `srdp-oauth2-proxy`.

### Security

- Zitadel and its login page go from 4.11.1 to 4.23.2, which fixes published critical and high vulnerabilities. Users must sign in again after the upgrade.
- oauth2-proxy goes from 7.13.0 to 7.15.6, and Traefik from 3.6.2 to 3.7.23.
- The DuckDB UI no longer passes the login cookie on to `ui.duckdb.org`. Replace the cookie secret, as described above.
- New installations do not let visitors register a user or an organization. An existing installation keeps its settings, so switch both off in the Zitadel console, under Default settings, Login Behavior and Security.
- `orjson` is gone from the images. It has critical vulnerabilities without a fixed version, and Dagster 1.13.35 no longer uses it.
- New base images fix the known high vulnerabilities in OpenSSL and glibc.
- `sqlparse`, `docutils` and `filelock` are updated to versions without known vulnerabilities.

### Fixed

- A dbt model can be built more than once. In `0.4.0`, every run of `srdp_etl_job` after the first one failed with `Cascade Drop not supported in DuckLake`.
- The marimo example shows the age breakdown and the CBS income data again.
- A partitioned asset that uses the DuckLake IO manager now fails with a clear error. Before, every write replaced the whole table, so only the last partition was kept. Check the tables of partitioned assets that ran on an earlier release.
- An asset no longer replaces the table of an asset with a different key, such as `raw/eu/orders` and `raw/eu_orders`. This does not cover two projects that use the same asset key, tables made by dbt, or tables with their own description. Start the asset keys of each project with its own schema name.
- A run that lost its worker no longer blocks the queue. Dagster stops every run after 6 hours, and a job that needs more time sets the tag `dagster/max_runtime`, in seconds.

### Changed

- Apps no longer receive cookies from the browser. An app gets the signed-in user in the headers `X-Auth-Request-User` and `X-Auth-Request-Email`. Streamlit runs without its own cookie check, so that file uploads keep working.
- Dagster is 1.13.35 on both targets, in the images and in the Helm subchart.
- The Zitadel subchart is 9.34.1, because older versions check the new login page at an address that no longer exists.
- Helm 3.22.2 and 4.3.3 still reject the chart. The prerequisites describe which version to use.
- `ty` checks `projects/` too, in the pre-commit hook, `just typecheck` and CI.
  CI's pre-commit job installs all groups and extras (`--all-groups --all-extras`), as `just init` does, so `ty` can resolve the imports of the example apps.
  Code that you copied into `projects/` must now pass `ty`.

### Removed

- The unused development dependency `uv-secure`.

## [0.4.0] - 2026-12-28

### Added

- The local stacks generate their own credentials, so no password lives in a tracked file.
  `just docker-up` fills every empty credential in `deploy/docker/.env` once, and `just local-deploy` creates the kind Secrets once. Values that exist stay.
  `deploy/secrets.toml` lists every credential with its Secret, key, `.env` variable and format, so a new component adds its entries there.
  The chart no longer renders `localSecrets`.
  On an existing kind cluster, `just local-deploy` keeps each Secret whose name and key did not change.
  The renamed ones are in the table under Changed.
  A `.env` variable is now the Secret name without `srdp-` plus the key, so Compose and Kubernetes use one name for each credential.

### Changed

- The example project's code location and image are called `cbs-example` instead of `srdp-etl`.
  The default registry in `srdp.toml` and the chart is `ghcr.io/srdp-hub`.
  Every release now publishes the example images there too (`cbs-example`, `srdp-api`, `marimo` and `streamlit`), so a fresh install from the defaults pulls every image.
  Compose names these images like the platform images, with `SRDP_REGISTRY` and `SRDP_VERSION`, so `just docker-up-release` runs one release for every image.
  The Dagster code location is renamed too, from `srdp-dagster-code:3030` on Compose and `srdp-etl` on Kubernetes.
  Runs of an existing install keep the old location name.
  Dagster stores the state of schedules and sensors per location.
  If you turned on `etl_schedule` before, turn it on again in the Dagster UI after the upgrade.
- `just docker-up` and `just local-deploy` create the local TLS certificate.
  Before, a new kind cluster served Traefik's default certificate.
- Credential names are the same on both targets. Rename these before you upgrade.

  | Before | Now |
  |:---|:---|
  | `.env` `ZITADEL_FIRSTINSTANCE_ORG_HUMAN_PASSWORD` | `ZITADEL_ADMIN_PASSWORD` |
  | `.env` `ZITADEL_DATABASE_POSTGRES_USER_PASSWORD` | `ZITADEL_DB_PASSWORD` |
  | `.env` `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_COOKIE_SECRET` | `OAUTH2_PROXY_CLIENT_ID`, `OAUTH2_PROXY_CLIENT_SECRET`, `OAUTH2_PROXY_COOKIE_SECRET` |
  | `.env` `DAGSTER_PG_PASSWORD` | `DAGSTER_POSTGRESQL_PASSWORD` |
  | Secret `srdp-dagster-postgresql` | `srdp-dagster` |
  | Secret `srdp-postgres`, key `postgres-password` | key `password` |
  | Secrets `srdp-ducklake-s3-writer` and `-reader`, keys `DUCKLAKE_S3_KEY_ID`, `DUCKLAKE_S3_SECRET` | keys `key-id`, `secret` |

  An old `.env` name that stays gets a new generated value under the new name, and Zitadel keeps its first admin password.
  A kind cluster from before this change needs a reset, which deletes its data. Run `just kind-down`, then `just local-deploy`.
  A redeploy would generate new values for the renamed Secrets, and the Garage keys and the Zitadel admin do not follow a new value.
- The Compose project is now named `srdp` in `docker-compose.yml`, and `COMPOSE_PROJECT_NAME` is gone from `.env`.
  Volumes and networks keep their names, so no data moves.
  Before you upgrade, stop the old stack with `docker compose -p local down` in `deploy/docker`, and remove `COMPOSE_PROJECT_NAME` from your `.env`.
  `just local-admin-password` prints the Zitadel admin password.
- A `LICENSE` file with the Mozilla Public License 2.0, and a `CODEOWNERS` file that asks the core maintainers to review every change.
  SRDP moves from Apache-2.0 to MPL-2.0. A changed MPL file that someone distributes must stay open, and code next to it can keep its own license.
- Hardened images for everything SRDP builds, including the example project's code location, API, marimo and streamlit images. They build on Docker Hardened Images, run as uid 65532 and scan clean in the Images workflow.
  Building from source needs a `docker login dhi.io`. Released images from ghcr.io need no login.
- Docker Compose runs every SRDP service, Traefik, oauth2-proxy and Marquez with a read-only root filesystem, no capabilities and no privilege escalation.
  The chart gives every pod the same limits through `global.securityContext`, and only the Postgres subchart does not meet Pod Security `restricted` yet.
  Upgrading an existing Compose install needs one step.
  Older releases ran as root, so a `srdp-ducklake-data` volume that holds data can contain directories that uid 65532 cannot write to.
  `srdp-setup` checks this before it changes anything and prints the `chown` command that fixes it, so no data is lost.
  The production overlay starts `traefik-acme-init`, which gives `./letsencrypt` to uid 65532 and keeps `acme.json` at mode 0600.
  The local stack runs Traefik as your own user, because the mkcert key is private to you.
- `DHI_USERNAME` and `DHI_TOKEN` repository secrets, for the Images and Renovate workflows to pull the base images.
- Actions and pre-commit hooks are pinned by commit SHA, chart images by digest, and the Dockerfiles use `uv sync --locked`. Tests in `tests/deploy` fail on an unpinned image, Action or hook.
- Signed platform images: every release builds `srdp-setup`, `dagster-webserver`, `duckdb-ui` and `hub` for amd64 and arm64, scans them for critical vulnerabilities, signs them with cosign, attests their provenance and publishes them to `ghcr.io/srdp-hub` once all four pass, tagged with the exact version (which never moves) and `latest` for the newest stable release. Pull requests and pushes to `main` that touch the images build and scan them without publishing. See "Verifying published images" in the deployment docs.
- Renovate proposes one monthly PR for the images, the chart dependencies and the Dagster packages. It needs a `RENOVATE_TOKEN` secret.
  Dependabot proposes one monthly PR each for the GitHub Actions and the other Python packages, and a major bump gets its own PR. Security updates come right away.
- `just pre-commit`, which runs every pre-commit hook on all files.
- `srdp-setup` service that creates every service database and role before the services that need them start, on Docker Compose and Kubernetes.
  It runs on every deploy, so it also repairs an existing volume that is missing a database, and it resets each role's password to the configured value.
  The database list lives in the `[setup]` table of the new repo-root `srdp.toml` (Compose) and in `setup.databases` in the chart's `values.yaml` (Kubernetes).
- `srdp.toml`, the start of the central platform config from #42.
  It holds no secrets, and `[setup]` is its first table.
- `MARQUEZ_DB_PASSWORD` in `deploy/docker/.env`.
  Existing Compose setups need to add it to `.env`.
- Streamlit in the Helm chart, behind the login on `streamlit.<domain>`.
- A shared `ducklake-data` volume in the chart, so the apps read the Parquet files that Dagster run pods write.
  It is only for local storage.
  With `ducklakeStorage.backend: s3` the apps no longer mount it, and `ducklakeData.enabled: false` drops it entirely.
  `values-prod.example.yaml` now keeps DuckLake on S3 without the volume, so no pod is pinned to the node that holds it.
- `global.srdpRegistry` and `global.imagePullSecrets` in the chart.
  `srdp.toml` holds the registry under `[deploy] registry`, and every `Justfile` deploy and build recipe reads it from there.
- `S3StorageBackend` stores the DuckLake data files in S3-compatible object storage (Scaleway, Hetzner, Garage) when `DUCKLAKE_STORAGE_BACKEND=s3` is set. Its settings live in their own `S3StorageSettings` (`DUCKLAKE_S3_*`), apart from the Postgres catalog settings. Endpoint, URL style and region are required, with no AWS defaults, and the DuckDB secret is scoped to the lake prefix. The default stays `local`, so nothing changes without the setting. An empty `DUCKLAKE_*` variable counts as unset. A catalog keeps the data path it was created with, so switching an existing catalog between `local` and `s3` needs a new catalog database. Part of #56.
- `srdp.io.dbt_plugin`, a dbt-duckdb plugin that attaches DuckLake with the same storage settings as Dagster, so a dbt profile no longer needs its own copy of them.
- `S3StorageBackend.dlt_filesystem_config()` renders the same bucket, endpoint and key for a dlt filesystem destination.
- DuckLake on S3 in Compose and the chart. `DUCKLAKE_STORAGE_BACKEND=s3` in `deploy/docker/.env`, or `ducklakeStorage.backend: s3` in the chart, moves the Parquet files to a bucket. Dagster and its run pods get the writer key, and marimo, streamlit, the api and duckdb-ui get a read-only key, so a SQL console cannot write to the lake. Part of #56.
- Garage serves as the local S3 server for that.
  Compose starts it with the `s3` profile, and kind with `values-local-s3.yaml` (`just local-deploy -f srdp-chart/values-local-s3.yaml`).
  An optional Garage step in the `srdp-setup` service creates the bucket and the two keys.
  The `[setup.garage]` table of `srdp.toml` switches it on, through `SETUP_GARAGE_ENABLED=true` in Compose's `.env` and `garage.enabled` in the chart, and the step takes its secrets from `SETUP_GARAGE__*` env vars.
  The whole setup config is validated before any database changes.
  Every DuckLake pod in the chart waits until it can list the lake prefix with its own key, which is the request DuckDB makes, in the configured URL style and with curl timeouts.
  The chart refuses a bucket or prefix that this request would have to URL-encode.
  MinIO stopped publishing its Docker images, so Garage takes its place.
- The chart reads the storage choice from one `srdp-ducklake-storage` ConfigMap and the keys from the `srdp-ducklake-s3-writer` and `srdp-ducklake-s3-reader` Secrets, which External Secrets has to create once S3 is on.
- ADR-0012, on how SRDP uses dlt with Dagster and DuckLake, with ADR-0002, ADR-0003 and ADR-0004 revised to secure by default.
- `domain` in the `[deploy]` table of `srdp.toml`, the base domain of every hostname (#91).
  The `Justfile` passes it to Docker Compose as `SRDP_DOMAIN`, to the certificates of `just docker-tls` and `just local-tls`, and to `just local-deploy`.
  The production Helm recipes keep reading the domain from `values-prod.yaml`.
- `ACME_CA_SERVER` in `deploy/docker/.env`, optional, to point Let's Encrypt at its staging directory while trying out a new domain.

### Security

- The first Zitadel admin must change the password at first login. Only `just docker-up` and `just local-deploy` skip this.
  An existing install keeps its admin, because Zitadel applies this setting only on a new database.
- `deploy/opentofu/gcp/tofu.tfvars` is no longer tracked, because it held a real cookie secret. Rotate that secret where the GCP deploy ran.
- A DuckLake settings error no longer prints the values it was given, so a misconfigured start cannot write the Postgres password or the S3 secret to the logs.
- Garage runs hardened.
  In the chart it runs as a non-root user with a read-only root filesystem, no capabilities, RuntimeDefault seccomp and no service account token.
  In Compose it gets a read-only root filesystem, no capabilities and `no-new-privileges`.

### Changed

- SRDP runs on Python 3.13, DuckDB 2 and Polars 2, and every image builds on `dhi.io/python:3.13`.
  The lock also moves msgpack to 1.2.4, which fixes CVE-2026-114613.
  In a test with a small catalog, a DuckLake catalog from DuckDB 1.5 attached and accepted writes under DuckDB 2 without a migration, and DuckDB 1.5 could still read it afterwards.
  `requires-python` is now `>=3.13,<3.14`.
- The DuckDB extensions (`ducklake`, `httpfs`, `postgres`, `ui`) are installed when an image is built, and a container downloads nothing at start.
  `DUCKLAKE_EXTENSION_DIRECTORY` points DuckDB at the baked extensions. Without it, local development still installs them.
  The Compose home tmpfs no longer allows execution.
- The apps that run user SQL (DuckDB UI, marimo, Streamlit, API) open the DuckLake catalog as a read-only Postgres role, `ducklake_reader`, and Dagster as the owner role, `ducklake_writer`.
  Before, all of them used the Postgres superuser.
  These apps also attach the catalog read-only (`DUCKLAKE_READ_ONLY`), so DuckDB refuses a write before it reaches Postgres.
  `srdp-setup` creates both roles, hands an older catalog to the owner, limits `CONNECT` on each managed database to its own roles, and creates the catalog tables once.
  Locally, `just docker-up` and `just local-deploy` generate the two passwords. Elsewhere, create the Secrets `srdp-ducklake-pg-writer` and `srdp-ducklake-pg-reader` (key `password`).
  With `manage_databases` off you create the roles and grants yourself, as `docs/06-deployment.md` describes.
  `setup_ducklake()` no longer creates the database and writes nothing to the catalog. Only the Dagster IO manager and the dbt plugin apply the `DUCKLAKE_*` tuning options.
- CI pins uv, Node, just, Terraform, tflint and zensical, and runs on `ubuntu-24.04`.
  Renovate waits 7 days for a new release, and Dependabot updates the Python packages in `uv.lock` (Dagster stays with Renovate).
- A failing image scan in a pull request now names the package, the installed version and the fixed version in the job summary.
  The new `scans.yml` workflow reports misconfigurations in the Dockerfiles, chart and Terraform, and findings in the workflows.
- A new `secrets` job in `ci.yml` scans the commits of each pull request with gitleaks and fails on a finding.
  The gitleaks hook in `pre-commit` only scans staged files, so it found nothing in CI.
- The new `mirror.yml` workflow copies the third-party images in `deploy/mirror.yaml` (Traefik and oauth2-proxy) from `dhi.io` to `ghcr.io/srdp-hub` with their attestations, after it scanned them.
  Renovate bumps the list in the weekly PR. Compose and the chart still pull from `dhi.io` until the first copy exists.
- The chart holds no passwords or keys.
  Every consumer reads a fixed-name Secret (`srdp-postgres`, `srdp-zitadel`, `srdp-oauth2-proxy`, `srdp-dagster`, `srdp-marquez`).
  Existing `values-prod.yaml` files must drop their password values and create these Secrets instead.
- Image `repository` values of the chart's own apps are bare names such as `marimo`, prefixed by `global.srdpRegistry`.
  Existing `values-prod.yaml` files that set a full repository path must shorten it.
- The chart's `srdp-setup` Job may run for up to 15 minutes (`setup.activeDeadlineSeconds: 900`), long enough for the database wait and the Garage step on a cold install.
  Until now a slow start could hit the deadline and fail `helm install`.
- Compose generates Garage's config inline, with `s3_region` taken from `DUCKLAKE_S3_REGION`, so changing the region no longer breaks request signing.
  `deploy/docker/garage.toml` is gone, and the Compose stack needs Docker Compose 2.23 or newer.
- Dagster queues runs and launches at most 3 at a time, of which at most one backfill (`workload_kind: backfill`), on both Compose and Kubernetes.
- The base and fast-lane Kubernetes run profiles request 512Mi with a 1536Mi limit, since a full `srdp_etl_job` run peaks at about 1Gi.
- `just prod-traefik-only` deploys only Traefik and the hub page, and `just prod-auth-only` adds only Zitadel, its database and OAuth2-Proxy.
  Both leave every app off, and only `prod-traefik-only` leaves the `srdp-setup` Job off.
- `srdp-setup` and `duckdb-ui` build in the uv image and run on `python:3.12-slim-bookworm`, without uv at runtime, and the hub image applies Alpine security updates, so all platform images pass the critical vulnerability scan.
- `just docker-tls` and `just local-tls` install mkcert's local CA themselves, so setup is install mkcert and run the recipe.
- The setup docs link to each tool's own install instructions, drop the unneeded `/etc/hosts` steps, and use `just` recipes throughout.
- Marquez loads its own config through `MARQUEZ_CONFIG` and reads its database password from `MARQUEZ_DB_PASSWORD`.
  Its role no longer uses the literal password `marquez`, and its config no longer holds the unused OpenSearch settings.
- Chart templates read the Postgres host from `global.postgresqlHost`, so production's `db-postgresql-primary` works without template edits.
- CI installs the `dbt` extra, so `ty` can resolve the dbt-duckdb plugin's imports.
- The cbs-example dbt profile attaches DuckLake through `srdp.io.dbt_plugin` and holds no storage settings of its own.
- `just local-deploy` passes extra arguments to both of its `helm` calls.
- On Kubernetes, each database consumer waits in an init container until it can log in to its own database with its own password.
  The chart templates share the `srdp.waitForDbLogin` helper, and the Dagster values carry literal copies because the subchart can't use it.
- `srdp-setup` validates its config strictly: unknown keys, database and role names that aren't lowercase Postgres identifiers of at most 63 characters, and the superuser as a role all fail at startup.
- `srdp-setup` sends role passwords as SCRAM hashes, so a logged statement never holds a plain password.
- `srdp-setup` and the wait containers run as non-root with a read-only filesystem and no capabilities.
- The chart's setup Job runs before Zitadel's hooks, gives up after 2 retries or 4 minutes, and can be switched off with `setup.enabled`.
  It stays after it succeeds, until the next install or upgrade, so `kubectl logs job/srdp-setup` always shows the last run.
  Each connection attempt times out after 5 seconds, so an unreachable host can't use up those 4 minutes.
- Zitadel uses its own database role on both targets and never gets the Postgres superuser password. `srdp-setup` creates the role, and Compose runs `init zitadel`.
  The `srdp-zitadel` Secret holds `masterkey`, `db-password` and `admin-password`. This breaks existing `values-prod.yaml` files and Secrets, which must drop `config-yaml`, the `password` key of `srdp-postgres`, and the `zitadel-db.auth.*`, `Admin`, `dbSslAdminCrtSecret` and `nc -z` wait blocks, and add the new keys.
  In kind, Zitadel waits for its login and restarts when `values-local.yaml` changes, and the Postgres pod restarts once on upgrade.
- `[setup] manage_databases = false` in `srdp.toml`, and `setup.manageDatabases` in the chart, make `srdp-setup` only check the connection and that the databases exist.
- `just build-and-push` stops on the first failed build or push.
- Every third-party container image is pinned to an exact version, by digest where possible, and Compose and the chart run the same version of each. A test checks it.
  Existing `values-prod.yaml` files must pin the same images in their wait containers, since their lists replace the chart's.
- Postgres is major 18 on both targets, up from 17 on Compose.
  The volume mounts at `/var/lib/postgresql`, so a Postgres 17 `srdp-pgdata` volume does not start.
  Remove it with `docker volume rm srdp-pgdata` (deletes the local data), or run `pg_dumpall` first.
- The platform images (`srdp-setup`, `dagster-webserver`, `duckdb-ui`, `hub`) come from `ghcr.io/srdp-hub` at the release version instead of `v1.0`, and local builds are tagged `dev`.
  `just docker-up` builds from source and `just docker-up-release <version>` pulls a release.
  This breaks `values-prod.yaml` files that set image tags, which must drop them, and `just build-and-push` no longer pushes `srdp-setup`.
  Until the first release publishes the images, production cannot pull them. The ghcr packages must be public, and the `public` job of `images.yml` checks it after a release.
- On Kubernetes the Dagster webserver and daemon run the `dagster-webserver` image built from `uv.lock`, and the Dagster subchart is 1.13.20. Only a fresh install was tested.
- For development only, the Compose override and `values-local.yaml` set `OPENSSL_armcap=0` on the Dagster containers, because `cryptography` 47 to 50 crashes on import on Colima on an Apple M4 (tested on that host only).
- One Python build in every image, from one `python` and one `uv` reference. A test checks it.
- Streamlit and Marimo are dependency groups in `pyproject.toml`, installed with `uv sync --group`.
- Docker Compose routing moved from `config/traefik/traefik.yml` to `config/traefik/dynamic/srdp.yml`, which takes every hostname from `SRDP_DOMAIN` (#91).
  `traefik.yml` keeps only Traefik's static configuration.
  Compose mounts each routing file on its own, so an overlay can add its own routing file to `/etc/traefik/dynamic/`.
  Routers edited in `traefik.yml` no longer apply, move them to `dynamic/srdp.yml`.
- Docker Compose requires `SRDP_DOMAIN` and won't start without it, instead of falling back to `srdp.localhost` (#91).
  The `just` recipes set it from `srdp.toml`, so `docker compose up` without `just`, including a production run, needs `SRDP_DOMAIN`.
- The Traefik dashboard port 8080 is published by `docker-compose.override.yml` only, so a production run doesn't expose it.

### Removed

- `deploy/docker/initdb/` and the chart's `zitadel-db.primary.initdb.scripts`.
  The `srdp-setup` service replaces both.
- `just build-and-push` and `deploy/opentofu/scaleway/build-and-push.sh`.
  Every release publishes the example images to `ghcr.io/srdp-hub`, so a deployment from the defaults builds nothing.
  Build your own project's images in your own CI and set `[deploy] registry` in `srdp.toml`.

### Fixed

- `/ingest/income` works on Kubernetes, because the API and the chart use the same code location name (#103).
- On Kubernetes the apps get the signed-in user, email and access token, as on Compose.
  Before, oauth2-proxy set no identity headers there, and the API's `/token` page stayed empty.
- The token on the API's `/token` page works as a `Bearer` token, as that page says.
  The Zitadel app now issues JWT access tokens, because OAuth2-Proxy accepts only a JWT as a `Bearer` token.
  `just docker-oidc` and `just local-oidc` switch an existing app.
- `srdp-setup` loads `httpfs` before it creates a catalog on S3, so it no longer depends on DuckDB autoloading it.
- The local stacks create the Zitadel OIDC application themselves, so the console step is gone.
  `just local-deploy` does it on kind, and `just docker-oidc` on Compose after the start.
  Both run one flow in `local_secrets.py` with the token of Zitadel's first admin machine user, `iam-admin`.
  It replaces `deploy/docker/provision-oidc.sh` and `just local-oidc-client`.
  On Compose, Zitadel writes that token to `deploy/zitadel-admin/admin.pat` only on its first start, and only in local development (`docker-compose.override.yml`).
  A local stack from before has no such file, but `provision-oidc.sh` saved an admin token in `deploy/docker/.env` as `ZITADEL_ADMIN_PAT`.
  Copy that value into `deploy/zitadel-admin/admin.pat` and remove the line from `.env`, so the stack and its data stay.
  Only a stack without that value needs a new start.
- After sign-in, the user lands on the page they asked for.
  Before, every app opened at `/`, and the API showed `Not Found` there.
- The `ducklake` database is now created at startup, before any consumer connects (#57).
- `docker-compose.prod.yml` serves HTTPS with Let's Encrypt certificates and keeps the Traefik dashboard off (#92).
  It gives Traefik a static configuration of its own, because Traefik ignored the flags it used to pass.
  The local mkcert certificate no longer loads in production, where its absence broke every TLS handshake.
  A production run now stops at startup when `ACME_EMAIL` is missing.
- Git ignores `deploy/docker/letsencrypt/`, where Traefik keeps the Let's Encrypt account and certificate keys.
- Concurrent requests to the API's catalog endpoints no longer fail or return a wrong result (#168).
  Each request now uses its own cursor on the shared DuckLake connection.
- The API's table info and preview endpoints no longer return 500 for every existing table on DuckDB 2.0.
- A release now tags its images.
  The `tag` job of `images.yml` failed on `0.4.0-rc.1` and `0.4.0-rc.2`, because skopeo would change the digest of the signed image index.
  It now uses regctl, which keeps that digest, so the version tag points at the signed image.

## [0.3.1] - 2026-09-27

### Fixed

- `README.md` (the content PyPI renders as the project description) rewritten to be accurate and professional. It previously claimed Quarto and dlt as active components, Quarto is optional and disabled by default, dlt isn't integrated yet.
- Duplicated content between `README.md` and `docs/index.md` removed. `README.md` is now a short intro linking to the docs site instead of a second copy of the component table, so the two can't drift out of sync again.

### Added

- `docs/00-about.md`: the original tone-of-voice component roster (credit: Daniel Kapitan), preserved and moved out of `README.md`/`docs/index.md` rather than deleted.

### Documentation

- Branch-naming and CHANGELOG-entry requirements added to `CONTRIBUTING.md`/`AGENTS.md`/the PR template.

## [0.3.0] - 2026-09-27

### Security

- Traefik no longer mounts the Docker socket. Routing moved from Docker label auto-discovery to a static file provider (`config/traefik/traefik.yml`), since a read-only socket mount does not restrict the Docker API reachable through it.

### Added

- OpenLineage bridge emits Dagster run and asset events to Marquez for lineage tracking.
- `cbs-example` project (renamed from `default-etl`): a dbt pipeline, income enrichment assets, a Marimo notebook with a push-based enrichment demo, and a Streamlit dashboard.
- Core FastAPI surface (`srdp.api`): catalog reads, Dagster status, and a bearer-token page for calling the API outside the browser.
- DuckDB UI reverse-proxied through Traefik, with its own background API calls exempted from the SSO redirect rewrite.
- Static hub landing page linking every platform service.
- Idempotent Zitadel OIDC redirect-URI provisioning script (`deploy/docker/provision-oidc.sh`).
- Local Kubernetes testing via `kind`, replacing Colima's built-in k3s.
- DuckLake IO manager wired into both the Helm chart and the Docker Compose deployment targets.
- Release management: `scripts/release.sh`, and GitHub Actions workflows that draft GitHub Releases and publish to PyPI via Trusted Publishing.
- ADRs on RBAC and authentication accepted; other ADRs updated for compliance.

### Changed

- Local domains renamed from `*.local.dev` to `*.srdp.localhost`. The `.localhost` TLD auto-resolves to loopback, so no `/etc/hosts` edit is needed.
- Quarto removed from the default stack.
- Marquez, the API, DuckDB UI, and the hub wired into `docker-compose.yml`, with database passwords externalized.

### Fixed

- Dagster module name corrected in `values-local.yaml`.
- `dagster` made executable in the Dockerfile without `uv run` by adding the venv to `PATH`.

### Documentation

- `cbs-example` README documents the built architecture.
- All `local.dev` references updated to `srdp.localhost`.

### Dependencies

- CVE remediation dependency upgrades.
- `api`, `dbt`, `openlineage`, and `dagster-postgres` extras added, build-system pinned, `python<3.13` pinned.

## [0.2.0] - 2026-06-12

### Changed

- Restructured the repository into a monorepo layout: platform library in `src/srdp/`, client ETL projects in `projects/`, service images in `services/`, and all deployment manifests under `deploy/` (Docker Compose, Helm chart, OpenTofu). Prior layout had these spread across `docker/`, `kubernetes/`, and `docker/apps/`.
- Expanded `just` task runner with recipes for local dev, production deployment, linting, testing, and CI.
- Updated `AGENTS.md` with comprehensive coding conventions for contributors and AI assistants.

### Added

- `src/srdp/io/ducklake.py` provides the DuckLake IO manager, backed by DuckDB and PostgreSQL.
- `src/srdp/io/storage.py` defines the abstract storage backend interface. Only the local filesystem implementation exists so far. Azure and S3 backends are tracked separately.
- `src/srdp/resources/k8s.py` defines Kubernetes resource definitions for Dagster.
- `pyproject.toml` sets up a proper monorepo package with `uv`.
- Architecture decision records (ADRs) in `docs/adr/` covering platform architecture, deployment model, auth, compute, and data organization.
- `.github/instructions/` holds domain-specific coding instructions for Python, Dagster, and deploy targets.
- `SECURITY.md`, `CONTRIBUTING.md`, issue templates, and PR template.

## [0.1.0] - 2024-01-01

Initial release.

[Unreleased]: https://github.com/srdp-hub/srdp/compare/v0.4.1...HEAD
[0.4.1]: https://github.com/srdp-hub/srdp/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/srdp-hub/srdp/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/srdp-hub/srdp/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/srdp-hub/srdp/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/srdp-hub/srdp/compare/0.1.0...v0.2.0
[0.1.0]: https://github.com/srdp-hub/srdp/releases/tag/0.1.0

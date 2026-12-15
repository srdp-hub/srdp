set shell := ["bash", "-c"]
set dotenv-load := false

namespace := "srdp"
# Registry prefix of every image this repo builds, from srdp.toml [deploy]. The
# deploy recipes pass it to the chart as global.srdpRegistry and as the Dagster
# code location's repository, a subchart value the chart cannot template.
registry := `uv run --no-project python -c 'import sys, tomllib; sys.stdout.write(tomllib.load(open("srdp.toml", "rb"))["deploy"]["registry"])'`
# Registry of the platform images SRDP publishes, the chart's global.platformRegistry.
platform_registry := "ghcr.io/srdp-hub"
# Helm patches deployments[0] in place only when a -f file defines the list
# (values.yaml or values-prod.yaml do), otherwise the --set replaces it.
registry_args := "--set-string 'global.srdpRegistry=" + registry + "' --set-string 'dagster.dagster-user-deployments.deployments[0].image.repository=" + registry + "/cbs-example'"
# Base domain of every hostname, from srdp.toml [deploy]. Compose reads it as
# SRDP_DOMAIN. The local kind deploy passes it to the chart as global.domain
# and to the Zitadel and OAuth2-Proxy subchart values derived from it, which
# the chart cannot template. The prod recipes keep taking the domain from
# values-prod.yaml.
domain := `uv run --no-project python -c 'import sys, tomllib; sys.stdout.write(tomllib.load(open("srdp.toml", "rb"))["deploy"]["domain"])'`
# Helm patches the list items in place because values.yaml defines the lists.
# The Zitadel login config is a single string in values-local.yaml, so it is
# set as a JSON string to keep its newlines.
domain_args := "--set-string 'global.domain=" + domain + "' --set-string 'zitadel.zitadel.configmapConfig.ExternalDomain=auth." + domain + "' --set-string 'oauth2-proxy.extraArgs.cookie-domain=." + domain + "' --set-string 'oauth2-proxy.extraArgs.whitelist-domain=." + domain + "' --set-string 'oauth2-proxy.extraArgs.oidc-issuer-url=https://auth." + domain + "' --set-string 'oauth2-proxy.extraArgs.extra-jwt-issuers=https://auth." + domain + "=$(OAUTH2_PROXY_CLIENT_ID)' --set-string 'oauth2-proxy.customRequestHeaders[0]=Host:auth." + domain + "' --set-string 'oauth2-proxy.hostAliases[0].hostnames[0]=auth." + domain + "'"
local_domain_args := domain_args + " --set-json 'zitadel.login.customConfigmapConfig=\"ZITADEL_SERVICE_USER_TOKEN_FILE=\\\"/login-client/pat\\\"\\nZITADEL_API_URL=\\\"http://srdp-zitadel:8080\\\"\\nCUSTOM_REQUEST_HEADERS=\\\"Host:auth." + domain + ",X-Zitadel-Public-Host:auth." + domain + "\\\"\\n\"'"
# Every hostname the stack serves, for the mkcert certificates. The wildcard
# also covers a client project's own hostnames under the domain.
domain_hosts := '"' + domain + '" "*.' + domain + '" "auth.' + domain + '" "marimo.' + domain + '" "dagster.' + domain + '" "streamlit.' + domain + '" "marquez.' + domain + '" "api.' + domain + '" "duckdb.' + domain + '"'
# Staged prod rollout: apps that every partial stage leaves off.
prod_apps_off := "--set dagster.enabled=false --set marimo.enabled=false --set quarto.enabled=false --set streamlit.enabled=false --set api.enabled=false --set duckdbUi.enabled=false --set marquez.enabled=false"
prod_traefik_only_args := "--set zitadel.enabled=false --set zitadel-db.enabled=false --set oauth2-proxy.enabled=false --set setup.enabled=false --set hub.enabled=false " + prod_apps_off
# Traefik, the hub page and the auth stack (Zitadel, its database, OAuth2-Proxy).
prod_auth_only_args := "--set zitadel.enabled=true --set oauth2-proxy.enabled=true " + prod_apps_off
kubeconfig := justfile_directory() + "/deploy/opentofu/scaleway/kubeconfig.yaml"

default: help

# List all available commands
help:
	@just --list

# ─── Scaleway landing zone (deploy/scaleway) ─────────────────────────────────

# Delegate to deploy/scaleway's own Justfile
scaleway *args:
	@just -f deploy/scaleway/Justfile -d deploy/scaleway {{args}}

# ─── Local development ────────────────────────────────────────────────────────

# Trust mkcert's local CA (no-op once done) and generate TLS certs for the local Docker Compose stack
docker-tls:
	mkcert -install
	mkdir -p deploy/docker/certs
	mkcert -cert-file deploy/docker/certs/selfsigned.crt -key-file deploy/docker/certs/selfsigned.key {{domain_hosts}}

# Create (or reuse) the local kind cluster
kind-up:
	kind get clusters 2>/dev/null | grep -qx srdp || kind create cluster --config deploy/kubernetes/kind-config.yaml
	kubectl config use-context kind-srdp

# Delete the local kind cluster
kind-down:
	kind delete cluster --name srdp

# Log in to dhi.io, the Docker Hardened Images registry. Building the SRDP images from source needs it.
dhi-login:
	docker login dhi.io

# Build all images, tagged dev, and load them into kind
kind-load-images: kind-up
	docker build -t {{platform_registry}}/srdp-setup:dev -f deploy/docker/srdp-setup.Dockerfile .
	docker build -t {{platform_registry}}/dagster-webserver:dev -f deploy/docker/dagster-webserver.Dockerfile .
	docker build -t {{platform_registry}}/duckdb-ui:dev --build-arg DUCKDB_EXTENSIONS="${DUCKDB_EXTENSIONS:-}" -f services/duckdb-ui/Dockerfile .
	docker build -t {{platform_registry}}/hub:dev services/hub
	docker build -t {{registry}}/marimo:dev -f projects/cbs-example/notebooks/Dockerfile .
	docker build -t {{registry}}/cbs-example:dev -f projects/cbs-example/Dockerfile .
	docker build -t {{registry}}/srdp-api:dev -f projects/cbs-example/api/Dockerfile .
	docker build -t {{registry}}/streamlit:dev -f projects/cbs-example/streamlit/Dockerfile .
	kind load docker-image \
		{{platform_registry}}/srdp-setup:dev \
		{{platform_registry}}/dagster-webserver:dev \
		{{platform_registry}}/duckdb-ui:dev \
		{{platform_registry}}/hub:dev \
		{{registry}}/marimo:dev \
		{{registry}}/cbs-example:dev \
		{{registry}}/srdp-api:dev \
		{{registry}}/streamlit:dev \
		--name srdp

# Trust mkcert's local CA (no-op once done) and generate TLS certs for the kind stack
local-tls: kind-up
	mkcert -install
	mkdir -p deploy/kubernetes/certs
	mkcert -cert-file deploy/kubernetes/certs/selfsigned.crt -key-file deploy/kubernetes/certs/selfsigned.key {{domain_hosts}}
	kubectl create namespace {{namespace}} --dry-run=client -o yaml | kubectl apply -f -
	kubectl create secret tls custom-ingress-cert --namespace {{namespace}} --key deploy/kubernetes/certs/selfsigned.key --cert deploy/kubernetes/certs/selfsigned.crt --dry-run=client -o yaml | kubectl apply -f -

# Fetch the subcharts pinned in Chart.lock into srdp-chart/charts/
chart-deps:
	cd deploy/kubernetes/srdp-chart && \
		awk '$2 == "name:" {name = $3} $1 == "repository:" {print name, $2}' Chart.yaml | \
		while read -r name url; do helm repo add --force-update "srdp-$name" "$url" >/dev/null; done && \
		helm dependency build

# Generate the credentials of the kind stack as Secrets, once. Existing values stay.
local-secrets: kind-up
	kubectl create namespace {{namespace}} --dry-run=client -o yaml | kubectl apply -f -
	uv run --no-project python src/srdp/setup/local_secrets.py kind {{namespace}}

# Create or update the oauth2-proxy app in the kind Zitadel and store its client. srdp-setup takes this over in #60.
local-oidc:
	kubectl config use-context kind-srdp
	SSL_CERT_FILE="$(mkcert -CAROOT)/rootCA.pem" uv run --no-project python src/srdp/setup/local_secrets.py oidc-kind {{namespace}} '{{domain}}'

# Print the generated password of the Zitadel admin in the kind stack
local-admin-password:
	@kubectl config use-context kind-srdp >/dev/null
	@kubectl get secret srdp-zitadel --namespace {{namespace}} --output jsonpath='{.data.admin-password}' | base64 -d; echo

# Deploy the full stack to local kind via Helm (extra args go to helm, e.g. -f srdp-chart/values-local-s3.yaml)
local-deploy *args: kind-load-images chart-deps local-tls local-secrets
	cd deploy/kubernetes && helm upgrade --install srdp srdp-chart --namespace {{namespace}} --create-namespace -f srdp-chart/values.yaml -f srdp-chart/values-local.yaml {{registry_args}} {{local_domain_args}} {{args}}
	@echo "Reading Traefik's assigned ClusterIP to wire it into oauth2-proxy's hostAliases..."
	@TRAEFIK_IP=$(kubectl get svc srdp-traefik -n {{namespace}} -o jsonpath='{.spec.clusterIP}'); \
	echo "Traefik ClusterIP: $TRAEFIK_IP"; \
	cd deploy/kubernetes && helm upgrade srdp srdp-chart --namespace {{namespace}} -f srdp-chart/values.yaml -f srdp-chart/values-local.yaml {{registry_args}} {{local_domain_args}} {{args}} --set-string "oauth2-proxy.hostAliases[0].ip=$TRAEFIK_IP"
	just local-oidc

# Uninstall the local Helm release and its PVCs
local-delete:
	kubectl config use-context kind-srdp
	helm uninstall srdp -n {{namespace}} || true
	# Dagster run Jobs are created by the run launcher, not by Helm, and their
	# pods keep the ducklake-data PVC in Terminating until they are gone. The
	# srdp-setup hook Job also outlives helm uninstall (no hook-succeeded).
	kubectl delete jobs --all -n {{namespace}} || true
	kubectl delete pvc --all -n {{namespace}} || true

# Generate the empty credentials in deploy/docker/.env, once. Values you set stay.
docker-secrets:
	uv run --no-project python src/srdp/setup/local_secrets.py compose deploy/docker/.env deploy/docker/.env.example
	mkdir -p -m 700 deploy/zitadel-admin

# Start the Docker Compose stack (local dev). Attached by default; pass -d to detach.
# Builds from source and tags the platform and project images dev, whatever SRDP_VERSION says.
docker-up *args: docker-tls docker-secrets
	cd deploy/docker && SRDP_UID=$(id -u) SRDP_GID=$(id -g) SRDP_DOMAIN='{{domain}}' SRDP_REGISTRY='{{registry}}' SRDP_VERSION=dev SRDP_DEV_PASSWORD_CHANGE_REQUIRED=false docker compose up --build {{args}}

# Start the Docker Compose stack with the published images of a release, e.g. `just docker-up-release 0.4.0 -d`.
# The project images come from [deploy] registry in srdp.toml, at the same version.
docker-up-release version *args: docker-tls docker-secrets
	cd deploy/docker && SRDP_DOMAIN='{{domain}}' SRDP_REGISTRY='{{registry}}' SRDP_VERSION='{{version}}' docker compose pull
	cd deploy/docker && SRDP_UID=$(id -u) SRDP_GID=$(id -g) SRDP_DOMAIN='{{domain}}' SRDP_REGISTRY='{{registry}}' SRDP_VERSION='{{version}}' docker compose up {{args}}

# Create or update the oauth2-proxy app in the Compose Zitadel and recreate oauth2-proxy. srdp-setup takes this over in #60.
docker-oidc:
	SSL_CERT_FILE="$(mkcert -CAROOT)/rootCA.pem" uv run --no-project python src/srdp/setup/local_secrets.py oidc-compose deploy/docker/.env '{{domain}}'
	cd deploy/docker && SRDP_DOMAIN='{{domain}}' docker compose up -d --no-deps oauth2-proxy

# Stop the Docker Compose stack
docker-down:
	cd deploy/docker && SRDP_DOMAIN='{{domain}}' docker compose down

# ─── CIS benchmark ────────────────────────────────────────────────────────────

# The kubescape CLI image, with the CIS frameworks built in at /home/nonroot/.kubescape.
kubescape_image := "quay.io/kubescape/kubescape-cli:v4.0.21@sha256:d10c4ead8317bba10834e42cbbb40d1939c55359846eafc95d0bc2cb1ca7fb2e"
kubescape_framework := "cis-v1.12.0"

kubescape_run := "docker run -i --rm --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp --env KS_SKIP_UPDATE_CHECK=true --entrypoint sh"
cis_accepted := "deploy/kubernetes/cis-accepted-findings.toml"

# Scan the rendered Helm chart for CIS Section 5 and fail on a finding that is not accepted
cis-chart:
	#!/usr/bin/env bash
	set -euo pipefail
	out="cis-results/chart"
	mkdir -p "$out"
	helm template srdp deploy/kubernetes/srdp-chart --namespace '{{namespace}}' > "$out/srdp.yaml"
	# The chart reaches the container through stdin, and the reports come back as a tar stream.
	{{kubescape_run}} --network none '{{kubescape_image}}' \
		-c 'mkdir /tmp/scan && cd /tmp/scan && cat > srdp.yaml && kubescape scan framework "$1" srdp.yaml --use-artifacts-from /home/nonroot/.kubescape --keep-local --format json,sarif --output /tmp/report/kubescape --logger warning >&2 && tar -C /tmp/report -cf - .' \
		kubescape '{{kubescape_framework}}' < "$out/srdp.yaml" | tar -C "$out" -xf -
	uv run python scripts/cis_benchmark.py check "$out/kubescape.json" '{{cis_accepted}}'

# Scan the deployed kind stack for CIS Section 5 and write the results to cis-results/ (report only)
cis-bench:
	#!/usr/bin/env bash
	set -euo pipefail
	if ! helm status srdp --kube-context kind-srdp --namespace '{{namespace}}' >/dev/null 2>&1; then
		echo "The srdp release is not deployed in kind. Run 'just local-deploy' first." >&2
		exit 1
	fi
	out="cis-results/$(date -u +%Y%m%dT%H%M%SZ)"
	mkdir -p "$out"
	# The kubeconfig reaches the container through stdin and lives only in its /tmp.
	# kubescape redacts Secret values in its output and reports nothing to a backend.
	kind get kubeconfig --internal --name srdp | {{kubescape_run}} --network kind '{{kubescape_image}}' \
		-c 'umask 077 && cat > /tmp/kubeconfig && exec kubescape scan framework "$1" --kubeconfig /tmp/kubeconfig --include-namespaces "$2" --use-artifacts-from /home/nonroot/.kubescape --keep-local --format json --logger warning' \
		kubescape '{{kubescape_framework}}' '{{namespace}}' > "$out/kubescape.json"
	{
		echo "git: $(git describe --always --dirty)"
		echo "kind: $(kind version)"
		echo "kubernetes: $(kubectl version --context kind-srdp | grep Server)"
		echo "kubescape: {{kubescape_image}}"
		echo "kubescape framework: {{kubescape_framework}}"
	} > "$out/versions.txt"
	uv run python scripts/cis_benchmark.py summary "$out" '{{namespace}}'

# ─── Production / infra ───────────────────────────────────────────────────────

# Provision the Scaleway cluster with OpenTofu
prod-apply:
	cd deploy/opentofu/scaleway && source ./secrets.sh && tofu apply -auto-approve

# Tear down the Scaleway cluster
prod-destroy:
	just prod-uninstall || echo "Helm uninstall skipped (cluster may already be down)"
	cd deploy/opentofu/scaleway && source ./secrets.sh && tofu destroy -auto-approve

# Write the Scaleway kubeconfig locally
prod-use-kubeconfig:
	cd deploy/opentofu/scaleway && tofu output -raw kubeconfig > "{{kubeconfig}}" && echo "kubeconfig written to {{kubeconfig}}"

# Print Traefik's LoadBalancer IP
prod-get-values:
	@echo "Fetching dynamic values..."
	@if [ ! -f "{{kubeconfig}}" ]; then echo "kubeconfig not found, run 'just prod-use-kubeconfig' first"; exit 1; fi
	@KUBECONFIG="{{kubeconfig}}" kubectl get svc srdp-traefik -n {{namespace}} -o jsonpath='{.status.loadBalancer.ingress[0].ip}' | xargs -I{} printf "LOAD_BALANCER_IP:\t%s\n" "{}"

# Deploy only Traefik, to get the first LoadBalancer IP
prod-traefik-only:
	cd deploy/kubernetes && \
		if [ ! -f "{{kubeconfig}}" ]; then echo "kubeconfig not found, run 'just prod-use-kubeconfig' first"; exit 1; fi; \
		export KUBECONFIG="{{kubeconfig}}"; \
		helm upgrade --install srdp srdp-chart --namespace {{namespace}} --create-namespace -f srdp-chart/values-prod.yaml {{registry_args}} {{prod_traefik_only_args}}

# Deploy Traefik plus the auth stack only
prod-auth-only:
	cd deploy/kubernetes && \
		if [ ! -f "{{kubeconfig}}" ]; then echo "kubeconfig not found, run 'just prod-use-kubeconfig' first"; exit 1; fi; \
		export KUBECONFIG="{{kubeconfig}}"; \
		helm upgrade srdp srdp-chart --namespace {{namespace}} --reset-values -f srdp-chart/values-prod.yaml {{registry_args}} {{prod_auth_only_args}}

# Deploy the complete production stack
prod-full:
	cd deploy/kubernetes && \
		if [ ! -f "{{kubeconfig}}" ]; then echo "kubeconfig not found, run 'just prod-use-kubeconfig' first"; exit 1; fi; \
		export KUBECONFIG="{{kubeconfig}}"; \
		helm upgrade srdp srdp-chart --namespace {{namespace}} --reset-values -f srdp-chart/values-prod.yaml {{registry_args}}

# Uninstall the production Helm release and release the LoadBalancer
prod-uninstall:
	cd deploy/kubernetes && \
		if [ ! -f "{{kubeconfig}}" ]; then echo "kubeconfig not found, run 'just prod-use-kubeconfig' first"; exit 1; fi; \
		export KUBECONFIG="{{kubeconfig}}"; \
		echo "Deleting LoadBalancer service (releases Scaleway LB)..." && \
		kubectl delete svc srdp-traefik -n {{namespace}} --ignore-not-found && \
		echo "Waiting 30s for LB cleanup..." && sleep 30 && \
		helm uninstall srdp -n {{namespace}} || true && \
		kubectl delete jobs --all -n {{namespace}} --ignore-not-found && \
		kubectl delete pvc --all -n {{namespace}} --ignore-not-found

# ─── Development ──────────────────────────────────────────────────────────────

# Install all dependencies and set up pre-commit
init:
	uv sync --all-groups --all-extras
	uv run pre-commit install

# Run all pre-commit hooks on every file
pre-commit:
	uv run pre-commit run --all-files

# Run ruff check and format check
lint:
	uv run ruff check src/ projects/
	uv run ruff format --check src/ projects/

# Run ty on src/srdp
typecheck:
	uv run ty check src/srdp

# Run pytest if tests/ has any, skip with a warning otherwise
test:
	@if [ -d tests ] && find tests -name 'test_*.py' -o -name '*_test.py' 2>/dev/null | grep -q .; then \
		uv run pytest tests --cov=srdp; \
	else \
		echo "warning: no tests/ found, skipping."; \
	fi

# Run lint + typecheck + test
ci: lint typecheck test

# Auto-fix all ruff lint + format issues
fix:
	uv run ruff check --fix src/ projects/
	uv run ruff format src/ projects/

# ─── Architecture (LikeC4) ────────────────────────────────────────────────────

# Pinned so the model renders the same for everyone.
likec4 := "npx --yes likec4@1.60.0"

# Serve the LikeC4 model with live reload, and open the overview
c4-serve port="5173":
	cd architecture && ( ( sleep 6; open "http://localhost:{{port}}/view/index/" || xdg-open "http://localhost:{{port}}/view/index/" ) >/dev/null 2>&1 & ) ; {{likec4}} start --port {{port}}

# Check the LikeC4 model, and fail on warnings
c4-validate:
	cd architecture && out="$(mktemp -d)" && \
		{{likec4}} validate > "$out/log" 2>&1; \
		status=$?; cat "$out/log"; \
		if grep -q 'WARN' "$out/log"; then echo "LikeC4 reported warnings" >&2; status=1; fi; \
		rm -rf "$out"; exit $status

# Build the LikeC4 viewer into the docs folder, for the docs site
c4-build:
	cd architecture && {{likec4}} build -o ../docs/architecture-viewer --base /architecture-viewer/ --use-hash-history

# Cut a release: bump version, run CI, commit, tag
release version:
	./scripts/release.sh "{{version}}"

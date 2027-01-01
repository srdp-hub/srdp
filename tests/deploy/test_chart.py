"""Render the Helm chart with `helm template` and check its contract with the Compose stack."""

import json
import re
import shlex
import shutil
import subprocess
import tarfile
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from srdp.setup.bootstrap import DATABASE_WAIT_SECONDS, DatabaseTarget
from srdp.setup.garage import GARAGE_WAIT_SECONDS
from srdp.setup.local_secrets import compose_gated_hosts, load_secrets

REPO_ROOT = Path(__file__).resolve().parents[2]
CHART_DIR = REPO_ROOT / "deploy" / "kubernetes" / "srdp-chart"
DEFAULT_REGISTRY = tomllib.loads((REPO_ROOT / "srdp.toml").read_text())["deploy"]["registry"]

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="needs helm")

Manifest = dict[str, Any]


@pytest.fixture(scope="module", autouse=True)
def _chart_dependencies() -> None:
    """Fail rather than skip without the subcharts, so CI cannot pass by testing nothing."""
    if not (CHART_DIR / "charts").is_dir():
        pytest.fail("chart dependencies missing, run `just chart-deps`")


def render(*values_files: str, set_values: tuple[str, ...] = (), extra_args: tuple[str, ...] = ()) -> list[Manifest]:
    """Render the chart with the given values files (relative to the chart), --set overrides and raw helm args."""
    # The schema of the Zitadel subchart needs a download for every render.
    args = ["helm", "template", "srdp", str(CHART_DIR), "--namespace", "srdp", "--skip-schema-validation"]
    for values_file in values_files:
        args += ["-f", str(CHART_DIR / values_file)]
    for set_value in set_values:
        args += ["--set", set_value]
    args += extra_args
    # Fixed argv, no shell: every argument comes from this test module.
    try:
        result = subprocess.run(args, capture_output=True, text=True, check=True)  # noqa: S603
    except subprocess.CalledProcessError as error:
        error.add_note(error.stderr)
        raise
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def find(manifests: list[Manifest], kind: str, name: str) -> Manifest:
    """Return the single manifest with this kind and name."""
    matches = [m for m in manifests if m["kind"] == kind and m["metadata"]["name"] == name]
    assert len(matches) == 1, f"expected one {kind}/{name}, found {len(matches)}"
    return matches[0]


def pod_specs(manifests: list[Manifest]) -> list[tuple[str, Manifest]]:
    """Return (name, pod spec) for every Deployment and Job."""
    return [
        (m["metadata"]["name"], m["spec"]["template"]["spec"]) for m in manifests if m["kind"] in {"Deployment", "Job"}
    ]


def containers(spec: Manifest) -> list[Manifest]:
    """Return the init containers and containers of a pod spec."""
    return spec.get("initContainers", []) + spec.get("containers", [])


@pytest.fixture(scope="module")
def local() -> list[Manifest]:
    """Render the chart the way `just local-deploy` does."""
    return render("values.yaml", "values-local.yaml")


def test_streamlit_runs_behind_the_login(local: list[Manifest]) -> None:
    deployment = find(local, "Deployment", "streamlit")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    assert container["image"].endswith("/streamlit:dev")
    assert find(local, "Service", "streamlit")["spec"]["ports"][0]["targetPort"] == 8000

    ingress = find(local, "Ingress", "streamlit-ingress")
    assert ingress["spec"]["rules"][0]["host"] == "streamlit.srdp.localhost"
    assert "oauth-auth" in ingress["metadata"]["annotations"]["traefik.ingress.kubernetes.io/router.middlewares"]
    auth_hosts = [r["host"] for r in find(local, "Ingress", "auth-routes-ingress")["spec"]["rules"]]
    assert "streamlit.srdp.localhost" in auth_hosts


def test_setup_job_gets_the_same_setup_as_srdp_toml(local: list[Manifest]) -> None:
    """The chart keeps its own copy of [setup], compared as the models srdp-setup loads, so defaults count too."""
    rendered = tomllib.loads(find(local, "ConfigMap", "srdp-setup-config")["data"]["srdp.toml"])["setup"]
    repo = tomllib.loads((REPO_ROOT / "srdp.toml").read_text())["setup"]
    assert rendered["manage_databases"] == repo["manage_databases"]
    targets = [DatabaseTarget(**d) for d in rendered["databases"]]
    assert targets == [DatabaseTarget(**d) for d in repo["databases"]]
    assert {d.name for d in targets if d.enabled} == {"zitadel", "dagster", "marquez", "ducklake"}


def test_setup_can_be_told_not_to_manage_databases() -> None:
    manifests = render("values.yaml", "values-local.yaml", set_values=("setup.manageDatabases=false",))
    toml = tomllib.loads(find(manifests, "ConfigMap", "srdp-setup-config")["data"]["srdp.toml"])
    assert toml["setup"]["manage_databases"] is False


def test_dagster_code_location_uses_the_compose_module_path(local: list[Manifest]) -> None:
    deployment = find(local, "Deployment", "srdp-dagster-user-deployments-cbs-example")
    args = deployment["spec"]["template"]["spec"]["containers"][0]["args"]
    assert args[args.index("-m") + 1] == "etl.definitions"


def test_compose_and_chart_queue_runs_the_same_way(local: list[Manifest]) -> None:
    """At most 3 runs at once, one of them a backfill, on both deployment targets."""
    instance = yaml.safe_load(find(local, "ConfigMap", "srdp-dagster-instance")["data"]["dagster.yaml"])
    compose = yaml.safe_load((REPO_ROOT / "config" / "dagster" / "dagster.yaml").read_text())
    backfills = [{"key": "workload_kind", "value": "backfill", "limit": 1}]
    for coordinator in (instance["run_coordinator"], compose["run_coordinator"]):
        assert coordinator["class"] == "QueuedRunCoordinator"
        assert coordinator["config"]["max_concurrent_runs"] == 3
        assert coordinator["config"]["tag_concurrency_limits"] == backfills


def test_both_targets_have_the_same_run_limit(local: list[Manifest]) -> None:
    """A run that died with its worker frees its queue slot at this limit."""
    instance = yaml.safe_load(find(local, "ConfigMap", "srdp-dagster-instance")["data"]["dagster.yaml"])
    compose = yaml.safe_load((REPO_ROOT / "config" / "dagster" / "dagster.yaml").read_text())
    for monitoring in (instance["run_monitoring"], compose["run_monitoring"]):
        assert monitoring["enabled"] is True
        assert monitoring["max_runtime_seconds"] == 21600


@pytest.mark.parametrize(
    "name",
    ["srdp-dagster-user-deployments-cbs-example", "api", "duckdb-ui", "marimo", "streamlit"],
)
def test_ducklake_readers_and_writers_share_one_data_volume(local: list[Manifest], name: str) -> None:
    spec = find(local, "Deployment", name)["spec"]["template"]["spec"]
    claims = [v["persistentVolumeClaim"]["claimName"] for v in spec.get("volumes", []) if "persistentVolumeClaim" in v]
    assert claims == ["ducklake-data"]
    container = spec["containers"][0]
    env = {e["name"]: e.get("value") for e in container.get("env", [])}
    mount_paths = [m["mountPath"] for m in container.get("volumeMounts", [])]
    assert env["DUCKLAKE_DATA_PATH"] in mount_paths


GENERATED = {(s.secret, s.key) for s in load_secrets()}


@pytest.mark.parametrize("values_files", [("values.yaml",), ("values.yaml", "values-local.yaml")])
def test_chart_renders_no_platform_secret(values_files: tuple[str, ...]) -> None:
    """The Secrets come from outside the chart, so a render holds none of them."""
    manifests = render(*values_files)
    names = {m["metadata"]["name"] for m in manifests if m["kind"] == "Secret"}
    assert not names & {name for name, _ in GENERATED}


def _secret_refs(node: object) -> set[tuple[str, str]]:
    if isinstance(node, dict):
        refs = {(node["secretKeyRef"]["name"], node["secretKeyRef"]["key"])} if "secretKeyRef" in node else set()
        return refs.union(*(_secret_refs(v) for v in node.values()))
    if isinstance(node, list):
        return set().union(*(_secret_refs(v) for v in node))
    return set()


def test_kind_generates_every_secret_it_reads(local: list[Manifest], local_s3: list[Manifest]) -> None:
    """Every srdp-* Secret key a kind pod reads is one that `just local-secrets` generates."""
    refs = {ref for ref in _secret_refs(local + local_s3) if ref[0].startswith("srdp-")}
    assert refs <= GENERATED, refs - GENERATED


def _kind_credential_vars(node: object) -> dict[str, set[tuple[str, str]]]:
    """Map every container variable that reads a Secret key to the keys it reads, anywhere in the manifests."""
    found: dict[str, set[tuple[str, str]]] = {}
    if isinstance(node, list):
        for item in node:
            for var, refs in _kind_credential_vars(item).items():
                found.setdefault(var, set()).update(refs)
    elif isinstance(node, dict):
        if "secretKeyRef" in (node.get("valueFrom") or {}):
            ref = node["valueFrom"]["secretKeyRef"]
            found[node["name"]] = {(ref["name"], ref["key"])}
        for var, refs in _kind_credential_vars(list(node.values())).items():
            found.setdefault(var, set()).update(refs)
    return found


def test_compose_and_kind_feed_vars_alike(local: list[Manifest], local_s3: list[Manifest]) -> None:
    """Each Compose container variable with a credential reads the same Secret key on kind."""
    by_env = {s.env: (s.secret, s.key) for s in load_secrets()}
    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text())["services"]
    compose_vars: dict[str, set[tuple[str, str]]] = {}
    for service in compose.values():
        env = service.get("environment") or {}
        pairs = env.items() if isinstance(env, dict) else (item.split("=", 1) for item in env)
        for var, value in pairs:
            for name in re.findall(r"\$\{(\w+)", str(value)):
                if name in by_env:
                    compose_vars.setdefault(var, set()).add(by_env[name])
    kind_vars = _kind_credential_vars(local + local_s3)

    assert compose_vars, "no Compose variable reads a credential"
    assert {var: kind_vars.get(var) for var in compose_vars} == compose_vars


def test_every_password_env_var_comes_from_a_secret(local: list[Manifest]) -> None:
    for name, spec in pod_specs(local):
        for container in containers(spec):
            for env in container.get("env", []):
                if "PASSWORD" in env["name"] or "SECRET" in env["name"]:
                    assert "secretKeyRef" in env.get("valueFrom", {}), f"{name}/{container['name']}: {env['name']}"


def test_setup_job_and_marquez_read_the_same_marquez_password(local: list[Manifest]) -> None:
    def ref(spec: Manifest, var: str) -> Manifest:
        env = {e["name"]: e for c in spec["containers"] for e in c.get("env", [])}
        return env[var]["valueFrom"]["secretKeyRef"]

    setup = find(local, "Job", "srdp-setup")["spec"]["template"]["spec"]
    marquez = find(local, "Deployment", "marquez")["spec"]["template"]["spec"]
    assert ref(setup, "SETUP_PASSWORDS__MARQUEZ") == ref(marquez, "MARQUEZ_DB_PASSWORD")


CATALOG_APPS = ("api", "duckdb-ui", "marimo", "streamlit")
CODE_LOCATION = "srdp-dagster-user-deployments-cbs-example"


@pytest.mark.parametrize("app", CATALOG_APPS)
def test_apps_open_the_catalog_with_the_reader_role(local: list[Manifest], app: str) -> None:
    """A SQL console must not hold the writer role, so each app reads the catalog as the read-only role."""
    env = pod_env(local, "Deployment", app)
    assert env["DUCKLAKE_PG_USER"]["value"] == "ducklake_reader"
    assert secret_ref(env, "DUCKLAKE_PG_PASSWORD") == ("srdp-ducklake-pg-reader", "password")
    assert env["DUCKLAKE_READ_ONLY"]["value"] == "true"


def test_dagster_uses_the_writer_role(local: list[Manifest]) -> None:
    """Only the Dagster code location writes the catalog, so it alone gets the writer Secret."""
    env = pod_env(local, "Deployment", CODE_LOCATION)
    assert env["DUCKLAKE_PG_USER"]["value"] == "ducklake_writer"
    assert secret_ref(env, "DUCKLAKE_PG_PASSWORD") == ("srdp-ducklake-pg-writer", "password")


def test_no_app_gets_writer_or_superuser(local: list[Manifest]) -> None:
    """The apps read neither the writer Secret nor the Postgres superuser Secret."""
    for app in CATALOG_APPS:
        spec = find(local, "Deployment", app)["spec"]["template"]["spec"]
        names = {
            e["valueFrom"]["secretKeyRef"]["name"]
            for c in containers(spec)
            for e in c.get("env", [])
            if "secretKeyRef" in e.get("valueFrom", {})
        }
        assert not names & {"srdp-ducklake-pg-writer", "srdp-postgres"}, app


@pytest.mark.parametrize("values_file", ["values-local.yaml", "values-prod.example.yaml"])
def test_only_setup_gets_the_superuser(values_file: str) -> None:
    """In kind and in the prod example, no Deployment or Job but srdp-setup reads srdp-postgres."""
    manifests = render("values.yaml", values_file)
    users = {name for name, spec in pod_specs(manifests) if "srdp-postgres" in json.dumps(spec)}
    assert users == {"srdp-setup"}


def test_setup_job_sets_the_consumer_passwords(local: list[Manifest]) -> None:
    """Setup resets each role to the password in the Secret that its consumer reads, as it does for Marquez."""
    setup = pod_env(local, "Job", "srdp-setup")
    code_location = pod_env(local, "Deployment", CODE_LOCATION)
    marimo = pod_env(local, "Deployment", "marimo")
    assert secret_ref(setup, "SETUP_PASSWORDS__DUCKLAKE_WRITER") == secret_ref(code_location, "DUCKLAKE_PG_PASSWORD")
    assert secret_ref(setup, "SETUP_PASSWORDS__DUCKLAKE_READER") == secret_ref(marimo, "DUCKLAKE_PG_PASSWORD")


def test_setup_job_uses_the_apps_data_path(local: list[Manifest]) -> None:
    """The catalog keeps its data path, so setup gets the storage settings and the path of the consumers."""
    job = find(local, "Job", "srdp-setup")["spec"]["template"]["spec"]
    [container] = job["containers"]
    assert {"configMapRef": {"name": "srdp-ducklake-storage"}} in container["envFrom"]
    app_env = pod_env(local, "Deployment", "marimo")
    setup_env = pod_env(local, "Job", "srdp-setup")
    assert setup_env["DUCKLAKE_DATA_PATH"]["value"] == app_env["DUCKLAKE_DATA_PATH"]["value"]


def test_apps_wait_for_the_catalog_tables(local: list[Manifest]) -> None:
    """A read-only role cannot create the catalog, so an app waits until setup has, as the reader."""
    spec = find(local, "Deployment", "marimo")["spec"]["template"]["spec"]
    [wait] = [c for c in spec["initContainers"] if c["name"] == "wait-for-ducklake-db"]
    assert "ducklake_metadata" in wait["command"][-1]
    env = {e["name"]: e for e in wait["env"]}
    assert env["PGUSER"]["value"] == "ducklake_reader"
    assert secret_ref(env, "PGPASSWORD") == ("srdp-ducklake-pg-reader", "password")


PROJECT_IMAGES = {"marimo", "cbs-example", "srdp-api", "streamlit"}


def image_name(image: str) -> str:
    """Return the repository name of an image, without registry, tag or digest."""
    return image.rsplit("/", 1)[-1].split("@", maxsplit=1)[0].split(":", maxsplit=1)[0]


def project_images(manifests: list[Manifest]) -> list[str]:
    """Return every image of the example project in the manifests."""
    return [
        c["image"]
        for _, spec in pod_specs(manifests)
        for c in containers(spec)
        if image_name(c["image"]) in PROJECT_IMAGES
    ]


def just_evaluate(variable: str, *overrides: str) -> list[str]:
    """Return a Justfile `--set`/`--set-string` args variable as `--set` values, with `--set` overrides."""
    just = shutil.which("just")
    if just is None:
        pytest.skip("needs just")
    # Fixed argv, no shell: every argument comes from this test module.
    result = subprocess.run(  # noqa: S603
        [just, *overrides, "--evaluate", variable], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    )
    args = shlex.split(result.stdout)
    assert set(args[::2]) <= {"--set", "--set-string"}, args
    return args[1::2]


def test_the_justfile_registry_moves_every_srdp_image() -> None:
    registry = "registry.example.com/acme"
    manifests = render(
        "values.yaml",
        "values-local.yaml",
        # The Dagster code location image is a subchart value the chart cannot
        # template, so registry_args also sets its repository.
        set_values=(
            *just_evaluate("registry_args", "--set", "registry", registry),
            "global.imagePullSecrets[0].name=registry-key",
        ),
    )
    images = project_images(manifests)
    assert {image_name(image) for image in images} == PROJECT_IMAGES
    assert all(image.startswith(f"{registry}/") for image in images), images
    # The platform images SRDP publishes stay on their own registry.
    platform = {i for i in manifest_images(manifests) if i.startswith(f"{PLATFORM_REGISTRY}/")}
    assert {i.rsplit("/", 1)[1].split(":")[0] for i in platform} >= {
        "srdp-setup",
        "duckdb-ui",
        "hub",
        "dagster-webserver",
    }
    for name in ("marimo", "api", "streamlit", "srdp-setup"):
        spec = next(s for n, s in pod_specs(manifests) if n == name)
        assert spec["imagePullSecrets"] == [{"name": "registry-key"}]


@pytest.mark.parametrize("values_file", ["values.yaml", "values-local.yaml", "values-prod.example.yaml"])
def test_chart_registry_defaults_match_srdp_toml(values_file: str) -> None:
    """Rendering without the Justfile must not land on a registry other than srdp.toml's."""
    registry = tomllib.loads((REPO_ROOT / "srdp.toml").read_text())["deploy"]["registry"]
    # The Justfile puts it inside single-quoted shell args and Helm --set values,
    # so a quote, comma or space would break or split them.
    assert re.fullmatch(r"[a-z0-9.-]+(:[0-9]+)?(/[a-z0-9._-]+)*", registry), registry
    values = yaml.safe_load((CHART_DIR / values_file).read_text())
    if "srdpRegistry" in values.get("global", {}):
        assert values["global"]["srdpRegistry"] == registry
    deployments = values["dagster"]["dagster-user-deployments"]["deployments"]
    assert [d["image"]["repository"] for d in deployments] == [f"{registry}/cbs-example"]


def test_default_registry_images_are_published() -> None:
    """With the default registry, a release publishes every image the chart pulls from it."""
    images_toml = tomllib.loads((REPO_ROOT / "deploy" / "images.toml").read_text())
    published = {image["name"] for image in images_toml["image"] if image["publish"]}
    images = manifest_images(render("values.yaml", "values-prod.example.yaml"))
    pulled = {image_name(i) for i in images if i.startswith((f"{DEFAULT_REGISTRY}/", f"{PLATFORM_REGISTRY}/"))}
    assert pulled
    assert pulled <= published, pulled - published


def just_args(variable: str, *overrides: str) -> tuple[str, ...]:
    """Return a Justfile helm args variable as raw argv, with `--set` overrides."""
    just = shutil.which("just")
    if just is None:
        pytest.skip("needs just")
    # Fixed argv, no shell: every argument comes from this test module.
    result = subprocess.run(  # noqa: S603
        [just, *overrides, "--evaluate", variable], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    )
    return tuple(shlex.split(result.stdout))


def test_the_justfile_domain_moves_every_hostname() -> None:
    """Zitadel and OAuth2-Proxy are subcharts that cannot template global.domain, so local_domain_args sets them."""
    domain = "example.test"
    manifests = render(
        "values.yaml",
        "values-local.yaml",
        extra_args=just_args("local_domain_args", "--set", "domain", domain),
    )
    assert "srdp.localhost" not in yaml.safe_dump_all(manifests)
    hosts = [r["host"] for r in find(manifests, "Ingress", "auth-routes-ingress")["spec"]["rules"]]
    assert hosts
    assert all(host == domain or host.endswith(f".{domain}") for host in hosts), hosts


def test_chart_domain_defaults_match_srdp_toml() -> None:
    """Rendering without the Justfile must land on srdp.toml's domain, so the Justfile args change nothing."""
    domain = tomllib.loads((REPO_ROOT / "srdp.toml").read_text())["deploy"]["domain"]
    # The Justfile puts it inside single-quoted shell args, Helm --set values
    # and a JSON string, so anything beyond a plain hostname would break them.
    assert re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", domain), domain
    assert render("values.yaml", "values-local.yaml") == render(
        "values.yaml", "values-local.yaml", extra_args=just_args("local_domain_args")
    )


def test_setup_job_outlives_its_success(local: list[Manifest]) -> None:
    """Its logs are the evidence the troubleshooting docs point to, so only the next hook run replaces it."""
    job = find(local, "Job", "srdp-setup")
    assert job["metadata"]["annotations"]["helm.sh/hook-delete-policy"] == "before-hook-creation"


@pytest.mark.parametrize(
    ("variable", "setup_jobs"),
    [("prod_traefik_only_args", []), ("prod_auth_only_args", ["srdp-setup"])],
)
def test_only_the_traefik_stage_leaves_the_setup_job_off(variable: str, setup_jobs: list[str]) -> None:
    """Zitadel logs in as a role the Job creates, so the auth stage needs it. The traefik stage has no Postgres."""
    manifests = render("values-prod.example.yaml", set_values=tuple(just_evaluate(variable)))
    assert [
        m["metadata"]["name"] for m in manifests if m["kind"] == "Job" and m["metadata"]["name"] == "srdp-setup"
    ] == setup_jobs


@pytest.mark.parametrize(
    ("variable", "expected"),
    [
        ("prod_traefik_only_args", {"srdp-traefik"}),
        ("prod_auth_only_args", {"srdp-traefik", "hub", "srdp-zitadel", "srdp-zitadel-login", "srdp-oauth2-proxy"}),
    ],
)
def test_staged_prod_recipes_deploy_only_what_their_name_says(variable: str, expected: set[str]) -> None:
    manifests = render("values-prod.example.yaml", set_values=tuple(just_evaluate(variable)))
    assert {m["metadata"]["name"] for m in manifests if m["kind"] == "Deployment"} == expected


def test_writers_and_readers_mount_ducklake_data_at_the_same_path(local: list[Manifest]) -> None:
    names = ["srdp-dagster-user-deployments-cbs-example", "api", "duckdb-ui", "marimo", "streamlit"]
    paths = set()
    for name in names:
        container = find(local, "Deployment", name)["spec"]["template"]["spec"]["containers"][0]
        paths |= {e["value"] for e in container["env"] if e["name"] == "DUCKLAKE_DATA_PATH"}
    assert len(paths) == 1, paths


# DuckLake on S3 (values-local-s3.yaml). The apps must only ever see the read-only key.
DUCKLAKE_WRITER = "srdp-dagster-user-deployments-cbs-example"
DUCKLAKE_READERS = ["api", "duckdb-ui", "marimo", "streamlit"]
READER_KEY = "srdp-ducklake-s3-reader"
WRITER_KEY = "srdp-ducklake-s3-writer"


@pytest.fixture(scope="module")
def local_s3() -> list[Manifest]:
    """Render the chart the way `just local-deploy -f srdp-chart/values-local-s3.yaml` does."""
    return render("values.yaml", "values-local.yaml", "values-local-s3.yaml")


def s3_key_refs(env: list[Manifest]) -> list[Manifest]:
    """Return the secretKeyRef of every DUCKLAKE_S3_* variable in an env list."""
    return [e["valueFrom"]["secretKeyRef"] for e in env if e["name"].startswith("DUCKLAKE_S3_") and "valueFrom" in e]


def run_pod_env(manifests: list[Manifest]) -> list[Manifest]:
    """Return the env the Dagster code location hands to every run pod it launches."""
    container = find(manifests, "Deployment", DUCKLAKE_WRITER)["spec"]["template"]["spec"]["containers"][0]
    context = next(e["value"] for e in container["env"] if e["name"] == "DAGSTER_CLI_API_GRPC_CONTAINER_CONTEXT")
    return yaml.safe_load(context)["k8s"]["env"]


@pytest.mark.parametrize("name", DUCKLAKE_READERS)
def test_s3_apps_get_only_the_read_only_key(local_s3: list[Manifest], name: str) -> None:
    spec = find(local_s3, "Deployment", name)["spec"]["template"]["spec"]
    refs = [ref for c in containers(spec) for ref in s3_key_refs(c.get("env", []))]
    assert {ref["name"] for ref in refs} == {READER_KEY}
    assert WRITER_KEY not in yaml.safe_dump(spec)


def test_s3_dagster_and_its_run_pods_get_only_the_writer_key(local_s3: list[Manifest]) -> None:
    spec = find(local_s3, "Deployment", DUCKLAKE_WRITER)["spec"]["template"]["spec"]
    refs = s3_key_refs(spec["containers"][0]["env"])
    assert {ref["name"] for ref in refs} == {WRITER_KEY}
    assert {ref["name"] for ref in s3_key_refs(run_pod_env(local_s3))} == {WRITER_KEY}
    assert READER_KEY not in yaml.safe_dump(spec)


@pytest.mark.parametrize("name", [DUCKLAKE_WRITER, *DUCKLAKE_READERS])
def test_every_ducklake_consumer_reads_one_storage_config(local_s3: list[Manifest], name: str) -> None:
    container = find(local_s3, "Deployment", name)["spec"]["template"]["spec"]["containers"][0]
    assert {"configMapRef": {"name": "srdp-ducklake-storage"}} in container["envFrom"]
    storage = find(local_s3, "ConfigMap", "srdp-ducklake-storage")["data"]
    assert storage["DUCKLAKE_STORAGE_BACKEND"] == "s3"
    assert storage["DUCKLAKE_S3_ENDPOINT"] == "garage:3900"


def test_local_storage_stays_the_default_and_needs_no_s3_key(local: list[Manifest]) -> None:
    assert find(local, "ConfigMap", "srdp-ducklake-storage")["data"]["DUCKLAKE_STORAGE_BACKEND"] == "local"
    for name in [DUCKLAKE_WRITER, *DUCKLAKE_READERS]:
        container = find(local, "Deployment", name)["spec"]["template"]["spec"]["containers"][0]
        assert all(ref["optional"] is True for ref in s3_key_refs(container["env"])), name
    assert all(ref["optional"] is True for ref in s3_key_refs(run_pod_env(local)))
    assert not [m for m in local if m["kind"] in {"Deployment", "StatefulSet"} and m["metadata"]["name"] == "garage"]


def setup_toml(manifests: list[Manifest]) -> dict[str, Any]:
    """Return the [setup] table the srdp-setup Job reads."""
    return tomllib.loads(find(manifests, "ConfigMap", "srdp-setup-config")["data"]["srdp.toml"])["setup"]


def test_s3_setup_job_gives_garage_exactly_the_keys_the_consumers_get(local_s3: list[Manifest]) -> None:
    assert not [m for m in local_s3 if m["kind"] == "Job" and m["metadata"]["name"] == "garage-setup"]
    env = find(local_s3, "Job", "srdp-setup")["spec"]["template"]["spec"]["containers"][0]["env"]
    refs = {e["name"]: e["valueFrom"]["secretKeyRef"] for e in env if "valueFrom" in e}
    assert refs["SETUP_GARAGE__ADMIN_TOKEN"] == {"name": "srdp-garage", "key": "admin-token"}
    assert refs["SETUP_GARAGE__WRITER_KEY_ID"] == {"name": WRITER_KEY, "key": "key-id"}
    assert refs["SETUP_GARAGE__WRITER_SECRET"] == {"name": WRITER_KEY, "key": "secret"}
    assert refs["SETUP_GARAGE__READER_KEY_ID"] == {"name": READER_KEY, "key": "key-id"}
    assert refs["SETUP_GARAGE__READER_SECRET"] == {"name": READER_KEY, "key": "secret"}
    assert not [e["name"] for e in env if e["name"].startswith("GARAGE_")]


def test_s3_setup_job_runs_the_garage_step_on_the_consumers_bucket(local_s3: list[Manifest]) -> None:
    garage = setup_toml(local_s3)["garage"]
    storage = find(local_s3, "ConfigMap", "srdp-ducklake-storage")["data"]
    assert garage == {"enabled": True, "admin_url": "http://garage:3903", "bucket": storage["DUCKLAKE_S3_BUCKET"]}
    admin_port = next(p["port"] for p in find(local_s3, "Service", "garage")["spec"]["ports"] if p["name"] == "admin")
    assert garage["admin_url"].endswith(f":{admin_port}")


def test_setup_job_skips_the_garage_step_without_garage(local: list[Manifest]) -> None:
    assert setup_toml(local)["garage"] == {"enabled": False}
    env = find(local, "Job", "srdp-setup")["spec"]["template"]["spec"]["containers"][0]["env"]
    assert not [e["name"] for e in env if e["name"].startswith(("GARAGE_", "SETUP_GARAGE__"))]


def bucket_wait(spec: Manifest) -> Manifest:
    """Return the wait-for-ducklake-bucket init container of a pod spec."""
    [container] = [c for c in spec.get("initContainers", []) if c["name"] == "wait-for-ducklake-bucket"]
    return container


@pytest.mark.parametrize(("name", "key"), [(DUCKLAKE_WRITER, WRITER_KEY)] + [(n, READER_KEY) for n in DUCKLAKE_READERS])
def test_s3_every_consumer_waits_for_the_bucket_with_its_own_key(local_s3: list[Manifest], name: str, key: str) -> None:
    wait = bucket_wait(find(local_s3, "Deployment", name)["spec"]["template"]["spec"])
    assert {"configMapRef": {"name": "srdp-ducklake-storage"}} in wait["envFrom"]
    assert {ref["name"] for ref in s3_key_refs(wait["env"])} == {key}


def test_s3_dagster_run_pods_wait_for_the_bucket_too(local_s3: list[Manifest]) -> None:
    container = find(local_s3, "Deployment", DUCKLAKE_WRITER)["spec"]["template"]["spec"]["containers"][0]
    context = next(e["value"] for e in container["env"] if e["name"] == "DAGSTER_CLI_API_GRPC_CONTAINER_CONTEXT")
    init = yaml.safe_load(context)["k8s"]["run_k8s_config"]["pod_spec_config"]["init_containers"]
    [wait] = [c for c in init if c["name"] == "wait-for-ducklake-bucket"]
    assert {ref["name"] for ref in s3_key_refs(wait["env"])} == {WRITER_KEY}


def test_s3_every_wait_container_runs_hardened(local_s3: list[Manifest]) -> None:
    # Only the chart's own waits, subcharts such as Zitadel bring their own.
    own = re.compile(r"wait-for-[a-z0-9-]+-(db|bucket)")
    waits = [
        (name, c)
        for name, spec in pod_specs(local_s3)
        for c in spec.get("initContainers", [])
        if own.fullmatch(c["name"])
    ]
    assert {c["name"] for _, c in waits} >= {"wait-for-ducklake-db", "wait-for-ducklake-bucket"}
    for name, c in waits:
        context = c.get("securityContext", {})
        assert context.get("runAsNonRoot") is True, f"{name}/{c['name']}"
        assert context.get("readOnlyRootFilesystem") is True, f"{name}/{c['name']}"
        assert context.get("allowPrivilegeEscalation") is False, f"{name}/{c['name']}"
        assert context.get("capabilities") == {"drop": ["ALL"]}, f"{name}/{c['name']}"


def test_setup_job_deadline_covers_the_database_and_garage_waits(local_s3: list[Manifest]) -> None:
    # A deadline kill fails `helm install`, so the Job must outlast both waits.
    deadline = find(local_s3, "Job", "srdp-setup")["spec"]["activeDeadlineSeconds"]
    assert deadline >= DATABASE_WAIT_SECONDS + GARAGE_WAIT_SECONDS


STUB_CURL = """#!/bin/sh
# Records its arguments and answers like curl -w '%{http_code}' on a 200.
printf '%s\\n' "$@" > "$CURL_ARGS"
cat > /dev/null
printf 200
"""


def run_bucket_wait(tmp_path: Path, wait: Manifest, env: dict[str, str]) -> list[str] | None:
    """Run a bucket wait container's script with a stub curl, and return curl's arguments."""
    stub = tmp_path / "curl"
    stub.write_text(STUB_CURL)
    stub.chmod(0o755)
    args_file = tmp_path / "curl-args"
    # Fixed argv, no shell string of our own: the script under test is the rendered one.
    result = subprocess.run(  # noqa: S603
        wait["command"],
        env={**env, "PATH": f"{tmp_path}:/usr/bin:/bin", "CURL_ARGS": str(args_file)},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return args_file.read_text().splitlines() if args_file.exists() else None


S3_ENV = {
    "DUCKLAKE_STORAGE_BACKEND": "s3",
    "DUCKLAKE_S3_REGION": "nl-ams",
    "DUCKLAKE_S3_KEY_ID": "key-id",
    "DUCKLAKE_S3_SECRET": "key-secret",
}


@pytest.mark.parametrize(
    ("storage", "url"),
    [
        (
            {
                "DUCKLAKE_S3_URL_STYLE": "path",
                "DUCKLAKE_S3_ENDPOINT": "garage:3900",
                "DUCKLAKE_S3_USE_SSL": "false",
                "DUCKLAKE_S3_BUCKET": "ducklake",
                "DUCKLAKE_S3_PREFIX": "kind",
            },
            "http://garage:3900/ducklake?list-type=2&max-keys=1&prefix=kind%2F",
        ),
        (
            {
                "DUCKLAKE_S3_URL_STYLE": "vhost",
                "DUCKLAKE_S3_ENDPOINT": "s3.nl-ams.scw.cloud",
                "DUCKLAKE_S3_USE_SSL": "true",
                "DUCKLAKE_S3_BUCKET": "lake",
                "DUCKLAKE_S3_PREFIX": "/dev/team/",
            },
            "https://lake.s3.nl-ams.scw.cloud/?list-type=2&max-keys=1&prefix=dev%2Fteam%2F",
        ),
        (
            {
                "DUCKLAKE_S3_URL_STYLE": "path",
                "DUCKLAKE_S3_ENDPOINT": "s3.example.test",
                "DUCKLAKE_S3_USE_SSL": "true",
                "DUCKLAKE_S3_BUCKET": "lake",
                "DUCKLAKE_S3_PREFIX": "",
            },
            "https://s3.example.test/lake?list-type=2&max-keys=1&prefix=",
        ),
    ],
    ids=["path-style", "vhost-style", "no-prefix"],
)
def test_bucket_wait_lists_the_lake_prefix_the_way_duckdb_addresses_it(
    tmp_path: Path, local_s3: list[Manifest], storage: dict[str, str], url: str
) -> None:
    # DuckDB lists s3://<bucket>/<prefix>/, so the wait asks for exactly that,
    # in the configured URL style. A HEAD on the bucket needs more rights.
    wait = bucket_wait(find(local_s3, "Deployment", "api")["spec"]["template"]["spec"])

    args = run_bucket_wait(tmp_path, wait, {**S3_ENV, **storage})

    assert args is not None
    assert args[-1] == url
    assert "-I" not in args
    assert "--aws-sigv4" in args
    assert args[args.index("--aws-sigv4") + 1] == "aws:amz:nl-ams:s3"
    assert float(args[args.index("--connect-timeout") + 1]) > 0
    assert float(args[args.index("--max-time") + 1]) > 0


def test_bucket_wait_skips_s3_with_local_storage(tmp_path: Path, local_s3: list[Manifest]) -> None:
    wait = bucket_wait(find(local_s3, "Deployment", "api")["spec"]["template"]["spec"])

    assert run_bucket_wait(tmp_path, wait, {"DUCKLAKE_STORAGE_BACKEND": "local"}) is None


def test_every_copy_of_the_bucket_wait_runs_the_same_script(local: list[Manifest], local_s3: list[Manifest]) -> None:
    # Helm cannot share a template with the Dagster subchart's values, so
    # values.yaml, values-local.yaml and values-prod.example.yaml each carry
    # a copy of srdp.waitForDucklakeBucket.
    helper = bucket_wait(find(local_s3, "Deployment", "api")["spec"]["template"]["spec"])
    copies = {
        values_file: bucket_wait(find(manifests, "Deployment", DUCKLAKE_WRITER)["spec"]["template"]["spec"])
        for values_file, manifests in [
            ("values.yaml", render("values.yaml")),
            ("values-local.yaml", local),
            ("values-prod.example.yaml", render("values.yaml", "values-prod.example.yaml")),
        ]
    }
    for values_file, copy in copies.items():
        assert copy["command"] == helper["command"], values_file
        assert copy["image"] == helper["image"], values_file
        assert copy["securityContext"] == helper["securityContext"], values_file


def render_error(*values_files: str, set_values: tuple[str, ...] = ()) -> str:
    """Render the chart, expect it to fail, and return Helm's error output."""
    with pytest.raises(subprocess.CalledProcessError) as exc:
        render(*values_files, set_values=set_values)
    return exc.value.stderr


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("prefix", "dev team"),
        ("prefix", "dev?x=1"),
        ("bucket", "Lake_1"),
        ("bucket", "lake/other"),
    ],
)
def test_s3_bucket_and_prefix_must_need_no_url_encoding(setting: str, value: str) -> None:
    # The bucket wait puts both into its request URL as they are.
    error = render_error(
        "values.yaml",
        "values-local.yaml",
        "values-local-s3.yaml",
        set_values=(f"ducklakeStorage.s3.{setting}={value}",),
    )
    assert f"ducklakeStorage.s3.{setting}" in error


def run_pod_k8s_config(manifests: list[Manifest]) -> Manifest:
    """Return the k8s config the Dagster code location hands to every run pod it launches."""
    container = find(manifests, "Deployment", DUCKLAKE_WRITER)["spec"]["template"]["spec"]["containers"][0]
    context = next(e["value"] for e in container["env"] if e["name"] == "DAGSTER_CLI_API_GRPC_CONTAINER_CONTEXT")
    return yaml.safe_load(context)["k8s"]


def claims(volumes: list[Manifest] | None) -> set[str]:
    """Return the PersistentVolumeClaim names a list of pod volumes refers to (None renders as no volumes)."""
    return {v["persistentVolumeClaim"]["claimName"] for v in volumes or [] if "persistentVolumeClaim" in v}


def referenced_claims(manifests: list[Manifest]) -> set[str]:
    """Return every claim a Deployment, StatefulSet, Job or Dagster run pod mounts."""
    found = set()
    for m in manifests:
        if m["kind"] in {"Deployment", "StatefulSet", "Job"}:
            found |= claims(m["spec"]["template"]["spec"].get("volumes"))
    return found | claims(run_pod_k8s_config(manifests).get("volumes"))


@pytest.fixture(scope="module")
def prod_example() -> list[Manifest]:
    """Render the chart with the production example values."""
    return render("values.yaml", "values-prod.example.yaml")


@pytest.mark.parametrize("name", DUCKLAKE_READERS)
def test_s3_apps_mount_no_ducklake_volume(local_s3: list[Manifest], name: str) -> None:
    spec = find(local_s3, "Deployment", name)["spec"]["template"]["spec"]
    assert "ducklake-data" not in claims(spec.get("volumes"))
    assert not [m for m in spec["containers"][0].get("volumeMounts", []) if m["name"] == "ducklake-data"]


def test_prod_example_keeps_ducklake_on_s3_without_the_data_volume(prod_example: list[Manifest]) -> None:
    # A ReadWriteOnce volume would pin every DuckLake pod to one node.
    assert find(prod_example, "ConfigMap", "srdp-ducklake-storage")["data"]["DUCKLAKE_STORAGE_BACKEND"] == "s3"
    assert not [
        m for m in prod_example if m["kind"] == "PersistentVolumeClaim" and m["metadata"]["name"] == "ducklake-data"
    ]
    assert "ducklake-data" not in referenced_claims(prod_example)


def test_local_storage_needs_the_ducklake_volume() -> None:
    error = render_error("values.yaml", "values-local.yaml", set_values=("ducklakeData.enabled=false",))
    assert "ducklakeData.enabled" in error


@pytest.mark.parametrize(
    "values_files",
    [
        ("values.yaml",),
        ("values.yaml", "values-local.yaml"),
        ("values.yaml", "values-local.yaml", "values-local-s3.yaml"),
        ("values.yaml", "values-prod.example.yaml"),
    ],
    ids=["default", "local", "local-s3", "prod-example"],
)
def test_every_claim_a_pod_mounts_exists(values_files: tuple[str, ...]) -> None:
    manifests = render(*values_files)
    pvcs = {m["metadata"]["name"] for m in manifests if m["kind"] == "PersistentVolumeClaim"}
    assert referenced_claims(manifests) <= pvcs


def test_garage_runs_hardened(local_s3: list[Manifest]) -> None:
    spec = find(local_s3, "Deployment", "garage")["spec"]["template"]["spec"]
    assert spec["automountServiceAccountToken"] is False
    pod = spec["securityContext"]
    assert pod["runAsNonRoot"] is True
    assert pod["runAsUser"] != 0
    assert pod["seccompProfile"] == {"type": "RuntimeDefault"}
    # Garage writes only to its data volume, which fsGroup makes writable.
    assert pod["fsGroup"] == pod["runAsGroup"]
    [container] = spec["containers"]
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }


def test_quarto_runs_hardened() -> None:
    manifests = render("values.yaml", "values-local.yaml", set_values=("quarto.enabled=true",))
    spec = find(manifests, "Deployment", "quarto")["spec"]["template"]["spec"]
    assert spec["securityContext"]["runAsNonRoot"] is True
    [container] = spec["containers"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert container["ports"] == [{"containerPort": 8080}]
    assert find(manifests, "Service", "quarto")["spec"]["ports"][0]["targetPort"] == 8080


def test_vhost_url_style_from_the_chart_reaches_the_bucket_wait(tmp_path: Path) -> None:
    manifests = render(
        "values.yaml", "values-local.yaml", "values-local-s3.yaml", set_values=("ducklakeStorage.s3.urlStyle=vhost",)
    )
    # The pod gets the storage ConfigMap through envFrom, so run the wait with exactly that.
    storage = find(manifests, "ConfigMap", "srdp-ducklake-storage")["data"]
    wait = bucket_wait(find(manifests, "Deployment", "api")["spec"]["template"]["spec"])

    args = run_bucket_wait(
        tmp_path, wait, {**storage, "DUCKLAKE_S3_KEY_ID": "key-id", "DUCKLAKE_S3_SECRET": "key-secret"}
    )

    assert args is not None
    assert args[-1] == "http://ducklake.garage:3900/?list-type=2&max-keys=1&prefix=kind%2F"


# A digest, or a full major.minor.patch tag. Never `latest`.
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
EXACT_TAG = re.compile(r"v?\d+\.\d+\.\d+")
PLATFORM_REGISTRY = "ghcr.io/srdp-hub"
DOCKER_HUB_PREFIXES = ("registry-1.docker.io/", "docker.io/", "library/")


def split_image(image: str) -> tuple[str, str, str]:
    """Split an image reference into (name, tag, digest), with Docker Hub prefixes removed."""
    reference, _, digest = image.partition("@")
    name, tag = reference, ""
    if ":" in reference.rsplit("/", 1)[-1]:
        name, tag = reference.rsplit(":", 1)
    for prefix in DOCKER_HUB_PREFIXES:
        name = name.removeprefix(prefix)
    return name, tag, digest


def is_pinned(image: str) -> bool:
    """Return whether the image has a digest or an exact version tag, and isn't `latest`."""
    _, tag, _ = split_image(image)
    if tag == "latest":
        return False
    return bool(DIGEST.search(image) or EXACT_TAG.fullmatch(tag))


def manifest_images(node: object) -> list[str]:
    """Return the image of every container and init container anywhere in the manifests."""
    if isinstance(node, list):
        return [image for item in node for image in manifest_images(item)]
    if not isinstance(node, dict):
        return []
    images = [c["image"] for key in ("containers", "initContainers") for c in node.get(key) or []]
    return images + [image for value in node.values() for image in manifest_images(value)]


def compose_images() -> list[str]:
    """Return the third-party image of every Compose service, with `${VAR:-default}` resolved to its default."""
    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text())
    # Services with a build are our own images, tagged by SRDP_VERSION instead of pinned.
    images = [s["image"] for s in compose["services"].values() if "image" in s and "build" not in s]
    return [re.sub(r"\$\{\w+:-(.*)\}", r"\1", image) for image in images]


def compose_profile_images() -> set[str]:
    """Return the names of images whose Compose service only starts with a profile, e.g. Garage with `s3`."""
    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text())
    return {split_image(s["image"])[0] for s in compose["services"].values() if "image" in s and s.get("profiles")}


FROM_LINE = re.compile(r"FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE)


def dockerfile_bases() -> list[tuple[str, str]]:
    """Return (Dockerfile, base image) for every FROM line in the repo's Dockerfiles."""
    dockerfiles = [
        path
        for pattern in ("**/Dockerfile", "**/*.Dockerfile")
        for path in REPO_ROOT.glob(pattern)
        if not {".venv", "node_modules", ".git", ".claude"} & set(path.relative_to(REPO_ROOT).parts)
    ]
    bases = []
    for path in dockerfiles:
        stages: set[str] = set()
        for line in path.read_text().splitlines():
            match = FROM_LINE.match(line)
            if match is None:
                continue
            if match[1] not in stages and match[1] != "scratch":
                bases.append((str(path.relative_to(REPO_ROOT)), match[1]))
            if match[2]:
                stages.add(match[2])
    return bases


RENDERS = {
    "default": (("values.yaml",), ()),
    "local": (("values.yaml", "values-local.yaml"), ()),
    "local-s3": (("values.yaml", "values-local.yaml", "values-local-s3.yaml"), ()),
    "prod": (("values-prod.example.yaml",), ()),
    "prod-with-metrics": (("values-prod.example.yaml",), ("zitadel-db.metrics.enabled=true",)),
}


@pytest.mark.parametrize("case", RENDERS)
def test_every_chart_image_is_pinned(case: str) -> None:
    values_files, set_values = RENDERS[case]
    images = set(manifest_images(render(*values_files, set_values=set_values)))
    # Our own images are tagged with the release (or dev locally), which the next tests check.
    own = {i for i in images if i.startswith((f"{DEFAULT_REGISTRY}/", f"{PLATFORM_REGISTRY}/"))}
    unpinned = {i for i in images if not is_pinned(i)} - own
    assert not unpinned, unpinned


def test_every_compose_image_is_pinned_by_digest() -> None:
    images = compose_images()
    assert images
    assert [i for i in images if not (is_pinned(i) and DIGEST.search(i))] == []


def test_every_dockerfile_base_is_pinned_by_digest() -> None:
    bases = dockerfile_bases()
    assert bases
    assert [(path, image) for path, image in bases if not DIGEST.search(image)] == []


@pytest.mark.parametrize("case", ["local", "local-s3", "prod"])
def test_compose_and_chart_run_the_same_versions(case: str) -> None:
    """Every image Compose pulls runs in the chart too, at the same tag, and the same digest where both pin one."""
    values_files, set_values = RENDERS[case]
    chart = [split_image(i) for i in manifest_images(render(*values_files, set_values=set_values))]
    for name, tag, digest in map(split_image, compose_images()):
        versions = {(t, d) for n, t, d in chart if n == name}
        # A profile-only service, such as Garage, runs in the chart only with its overlay.
        if not versions and name in compose_profile_images() and case != "local-s3":
            continue
        assert versions, f"{name} is not in the chart"
        for chart_tag, chart_digest in versions:
            assert chart_tag == tag, f"{name}: chart {chart_tag}, Compose {tag}"
            assert not chart_digest or chart_digest == digest, f"{name}: chart and Compose digests differ"


def chart_app_version() -> str:
    """Return the chart's appVersion, which is the SRDP release."""
    return yaml.safe_load((CHART_DIR / "Chart.yaml").read_text())["appVersion"]


@pytest.mark.parametrize("values_file", ["values.yaml", "values-prod.example.yaml"])
def test_release_tags_follow_the_chart_app_version(values_file: str) -> None:
    """Subchart image tags cannot be templated, so the release script keeps them in step with appVersion."""
    marked = re.findall(r'tag: "([^"]+)" # release-tag', (CHART_DIR / values_file).read_text())
    assert marked
    assert set(marked) == {chart_app_version()}


def test_chart_version_is_the_release_version() -> None:
    chart = yaml.safe_load((CHART_DIR / "Chart.yaml").read_text())
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]
    assert chart["version"] == chart["appVersion"] == project["version"]


@pytest.mark.parametrize("case", ["default", "local", "prod"])
def test_dagster_runs_srdp_images_only(case: str) -> None:
    """The webserver and daemon run our dagster-webserver image, so Dagster and Python match uv.lock."""
    values_files, set_values = RENDERS[case]
    images = manifest_images(render(*values_files, set_values=set_values))
    assert [i for i in images if "dagster/" in i and PLATFORM_REGISTRY not in i] == []
    assert any(i.startswith(f"{PLATFORM_REGISTRY}/dagster-webserver:") for i in images)


def test_compose_and_chart_run_the_same_postgres_major() -> None:
    """The chart's Postgres is a Bitnami image pinned by digest, so its major comes from the subchart's appVersion."""
    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text())
    compose_major = split_image(compose["services"]["postgres"]["image"])[1].split("-")[0]
    with tarfile.open(next((CHART_DIR / "charts").glob("postgresql-*.tgz"))) as archive:
        chart_file = archive.extractfile("postgresql/Chart.yaml")
        assert chart_file is not None
        subchart = yaml.safe_load(chart_file.read())
    assert subchart["appVersion"].split(".")[0] == compose_major


ZITADEL_PODS = [("Deployment", "srdp-zitadel"), ("Job", "srdp-zitadel-init"), ("Job", "srdp-zitadel-setup")]
ZITADEL_RENDERS = {
    "local": (("values.yaml", "values-local.yaml"), ()),
    "prod": (("values-prod.example.yaml",), ()),
}


def pod_env(manifests: list[Manifest], kind: str, name: str) -> dict[str, Manifest]:
    """Return the env of every container and init container of one workload, by variable name."""
    spec = find(manifests, kind, name)["spec"]["template"]["spec"]
    return {e["name"]: e for c in containers(spec) for e in c.get("env", [])}


def secret_ref(env: dict[str, Manifest], var: str) -> tuple[str, str]:
    """Return (Secret name, key) that one variable reads."""
    ref = env[var]["valueFrom"]["secretKeyRef"]
    return ref["name"], ref["key"]


@pytest.mark.parametrize("case", ZITADEL_RENDERS)
def test_zitadel_setup_and_login_wait_share_one_password(case: str) -> None:
    """srdp-setup sets the role's password from the same Secret key that Zitadel and its wait read."""
    values_files, set_values = ZITADEL_RENDERS[case]
    manifests = render(*values_files, set_values=set_values)
    setup = pod_env(manifests, "Job", "srdp-setup")
    expected = secret_ref(setup, "SETUP_PASSWORDS__ZITADEL")
    assert expected == ("srdp-zitadel", "db-password")
    for kind, name in ZITADEL_PODS:
        env = pod_env(manifests, kind, name)
        assert secret_ref(env, "PGPASSWORD") == expected, name
        assert secret_ref(env, "ZITADEL_DATABASE_POSTGRES_USER_PASSWORD") == expected, name
        assert env["PGUSER"]["value"] == env["PGDATABASE"]["value"] == "zitadel", name


@pytest.mark.parametrize("case", ZITADEL_RENDERS)
def test_zitadel_never_gets_the_postgres_superuser(case: str) -> None:
    values_files, set_values = ZITADEL_RENDERS[case]
    manifests = render(*values_files, set_values=set_values)
    for kind, name in ZITADEL_PODS:
        spec = find(manifests, kind, name)["spec"]["template"]["spec"]
        dump = yaml.safe_dump(spec)
        assert "srdp-postgres" not in dump, name
        assert "db-ssl-admin-crt" not in dump, name
        assert "ADMIN_PASSWORD" not in dump, name
        assert "postgres-cert" not in dump, name  # holds the server's private key
        assert "postgres-ca" in dump, name
    config = find(manifests, "ConfigMap", "srdp-zitadel-config-yaml")["data"]["zitadel-config-yaml"]
    assert "Admin" not in yaml.safe_load(config)["Database"]["Postgres"]


def test_zitadel_initialises_as_its_own_role() -> None:
    """The full `init` needs the superuser. `init zitadel` only needs the role and database srdp-setup made."""
    manifests = render("values.yaml", "values-local.yaml")
    job = find(manifests, "Job", "srdp-zitadel-init")["spec"]["template"]["spec"]
    command = next(c for c in job["containers"] if c["name"] == "zitadel-init")
    assert command["args"][:2] == ["init", "zitadel"]


@pytest.mark.parametrize(
    "set_values",
    [
        ("setup.enabled=false",),
        ("setup.databases[0].enabled=false",),
        ("setup.databases[0].name=other",),
    ],
)
def test_zitadel_needs_the_setup_job_to_create_its_role(set_values: tuple[str, ...]) -> None:
    with pytest.raises(subprocess.CalledProcessError) as error:
        render("values.yaml", "values-local.yaml", set_values=set_values)
    assert "zitadel" in error.value.stderr


def test_compose_zitadel_init_matches_the_chart() -> None:
    """Compose runs `init zitadel` as the role srdp-setup creates, never with the superuser."""
    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text())["services"]
    assert compose["zitadel-init"]["command"] == "init zitadel"
    assert compose["zitadel-init"]["depends_on"]["srdp-setup"]["condition"] == "service_completed_successfully"
    password = compose["srdp-setup"]["environment"]["SETUP_PASSWORDS__ZITADEL"]
    assert password == compose["zitadel-init"]["environment"]["ZITADEL_DATABASE_POSTGRES_USER_PASSWORD"]
    for name in ("zitadel-init", "zitadel"):
        env = compose[name].get("environment", {})
        assert not [var for var in env if var.startswith("ZITADEL_DATABASE_POSTGRES_ADMIN")], name


# A fake Kubernetes Secrets API for the certs job: one JSON file per Secret in $SECRET_STORE.
STUB_KUBE_CURL = """#!/usr/bin/env python3
import json, os, pathlib, sys
args, method, data, fail, url = sys.argv[1:], "GET", "", False, ""
it = iter(args)
for a in it:
    if a == "-X": method = next(it)
    elif a == "--data": data = next(it)
    elif a in ("--cacert", "--header"): next(it)
    elif a.startswith("-"): fail = fail or "f" in a
    else: url = a
store = pathlib.Path(os.environ["SECRET_STORE"])
name = url.rstrip("/").rsplit("/", 1)[-1]
if method == "POST":
    secret = json.loads(data) if data else {}
    name = secret.get("metadata", {}).get("name", "")
    target = store / f"{name}.json"
    if not name or target.exists(): sys.exit(22 if fail else 0)
    target.write_text(json.dumps(secret, indent=2))
    sys.exit(0)
target = store / f"{name}.json"
if not target.exists(): sys.exit(22 if fail else 0)
if method == "PUT": target.write_text(json.dumps(json.loads(data), indent=2))
else: print(target.read_text())
"""


def run_apply_certs(tmp_path: Path, existing: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Run the certs job's apply-certs script against a fake API holding these Secrets, and return its Secrets."""
    job = find(render("values.yaml"), "Job", "create-certs")
    container = job["spec"]["template"]["spec"]["containers"][0]
    store = tmp_path / "secrets"
    store.mkdir()
    for name, data in existing.items():
        (store / f"{name}.json").write_text(json.dumps({"metadata": {"name": name}, "data": data}, indent=2))
    stub = tmp_path / "curl"
    stub.write_text(STUB_KUBE_CURL)
    stub.chmod(0o755)
    # Fixed argv, the script under test is the rendered one. bash instead of the image's ash.
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", container["command"][-1]],  # noqa: S607
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "SECRET_STORE": str(store)},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return {path.stem: json.loads(path.read_text())["data"] for path in store.glob("*.json")}


@pytest.mark.parametrize("stale", [None, "c3RhbGUtY2E="])
def test_postgres_ca_follows_existing_server_cert(tmp_path: Path, stale: str | None) -> None:
    """An upgrade keeps postgres-cert from the earlier release, so postgres-ca must take its CA, not a new one."""
    existing = {
        "postgres-cert": {"ca.crt": "b2xkLWNh", "tls.crt": "b2xkLWNydA==", "tls.key": "b2xkLWtleQ=="},
        "zitadel-cert": {"ca.crt": "b2xkLWNh", "tls.crt": "eg==", "tls.key": "eg=="},
    }
    if stale:
        existing["postgres-ca"] = {"ca.crt": stale}

    secrets = run_apply_certs(tmp_path, existing)

    assert secrets["postgres-ca"] == {"ca.crt": "b2xkLWNh"}
    assert secrets["postgres-cert"] == existing["postgres-cert"]


def test_certs_role_only_touches_cert_secrets() -> None:
    """The hook pod must not read other Secrets, such as the Postgres superuser password."""
    role = find(render("values.yaml"), "Role", "secret-creator")
    for rule in role["rules"]:
        if set(rule["verbs"]) - {"create"}:
            assert rule["resourceNames"] == ["postgres-cert", "zitadel-cert", "postgres-ca"], rule


@pytest.mark.parametrize("case", ["local", "prod"])
def test_zitadel_wait_verifies_postgres(case: str) -> None:
    """The login probe sends Zitadel's password, so it must verify the server first."""
    values_files, set_values = RENDERS[case]
    manifests = render(*values_files, set_values=set_values)
    names = [("Deployment", "srdp-zitadel"), ("Job", "srdp-zitadel-init"), ("Job", "srdp-zitadel-setup")]
    for kind, name in names:
        spec = find(manifests, kind, name)["spec"]["template"]["spec"]
        [wait] = [c for c in spec["initContainers"] if c["name"] == "wait-for-zitadel-db"]
        env = {e["name"]: e.get("value") for e in wait["env"]}
        assert env["PGSSLMODE"] == "verify-full", name
        mount = {m["name"]: m["mountPath"] for m in wait["volumeMounts"]}["db-ssl-ca-crt"]
        assert env["PGSSLROOTCERT"] == f"{mount}/ca.crt", name
        assert "db-ssl-ca-crt" in {v["name"] for v in spec["volumes"]}, name


GATED = ["hub", "dagster", "marimo", "quarto", "streamlit", "api", "duckdbUi", "marquez", "setup"]


@pytest.mark.parametrize("gate", ["zitadel", "oauth2-proxy"])
@pytest.mark.parametrize("app", GATED)
def test_login_gate_is_mandatory(gate: str, app: str) -> None:
    """Any single app behind the gate needs Zitadel and oauth2-proxy."""
    others = tuple(f"{a}.enabled=false" for a in GATED if a != app)
    error = render_error("values.yaml", set_values=(*others, f"{app}.enabled=true", f"{gate}.enabled=false"))
    assert f"mandatory while {app} runs" in error


@pytest.mark.parametrize(
    ("values_files", "required"),
    [(("values.yaml",), True), (("values-prod.example.yaml",), True), (("values.yaml", "values-local.yaml"), False)],
)
def test_first_admin_must_change_password(values_files: tuple[str, ...], *, required: bool) -> None:
    """Every install forces the change at first login, except the local dev deploy."""
    config = find(render(*values_files), "ConfigMap", "srdp-zitadel-config-yaml")["data"]["zitadel-config-yaml"]
    assert yaml.safe_load(config)["FirstInstance"]["Org"]["Human"]["PasswordChangeRequired"] is required


def test_one_code_location_name_everywhere(local: list[Manifest]) -> None:
    """The chart, the Compose workspace and the API default name the same Dagster code location."""
    chart_name = yaml.safe_load((CHART_DIR / "values.yaml").read_text())["dagster"]["dagster-user-deployments"][
        "deployments"
    ][0]["name"]
    workspace = yaml.safe_load((REPO_ROOT / "config" / "dagster" / "workspace.yaml").read_text())
    api_env = pod_env(local, "Deployment", "api")
    assert workspace["load_from"][0]["grpc_server"]["location_name"] == chart_name
    assert api_env["DAGSTER_REPOSITORY_LOCATION"]["value"] == chart_name
    # The API needs its extras, so only this test skips without them.
    api_main = pytest.importorskip("srdp.api.main")
    assert chart_name == api_main.DAGSTER_REPOSITORY_LOCATION


# Flags that differ for a reason: the subchart's own ports and config file, oauth2-proxy
# defaults that Compose spells out, and values that Compose and the chart each fill in.
OAUTH2_PROXY_FLAGS_PER_TARGET = {
    "config",
    "https-address",
    "metrics-address",
    "cookie-expire",
    "cookie-name",
    "pass-authorization-header",
    "pass-host-header",
    "proxy-prefix",
    "cookie-domain",
    "whitelist-domain",
    "oidc-issuer-url",
    "extra-jwt-issuers",
}


def _flags(args: list[str]) -> dict[str, str]:
    """Map each ``--flag=value`` to its value, with ``true`` for a bare ``--flag``."""
    pairs = (arg.removeprefix("--").partition("=") for arg in args)
    return {name: value or "true" for name, _, value in pairs if name not in OAUTH2_PROXY_FLAGS_PER_TARGET}


def test_oauth2_proxy_flags_match_compose(local: list[Manifest]) -> None:
    """oauth2-proxy runs with the same flags on both targets, apart from the listed ones."""
    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text())["services"]
    proxy = find(local, "Deployment", "srdp-oauth2-proxy")["spec"]["template"]["spec"]["containers"][0]

    assert _flags(proxy["args"]) == _flags(compose["oauth2-proxy"]["command"])
    assert "--extra-jwt-issuers=https://auth.srdp.localhost=$(OAUTH2_PROXY_CLIENT_ID)" in proxy["args"]
    assert "OAUTH2_PROXY_CLIENT_ID" in {env["name"] for env in proxy["env"]}


def test_sign_in_returns_to_the_page(local: list[Manifest]) -> None:
    """After sign-in the user lands on the page they asked for, on both targets."""
    routes = yaml.safe_load((REPO_ROOT / "config" / "traefik" / "dynamic" / "srdp.yml").read_text())

    assert routes["http"]["middlewares"]["zitadel-errors"]["errors"]["query"] == "/oauth2/sign_in?rd={url}"
    assert find(local, "Middleware", "oauth-errors")["spec"]["errors"]["query"] == "/oauth2/sign_in?rd={url}"


@pytest.mark.parametrize(
    ("compose", "chart"), [("zitadel-auth", "oauth-auth"), ("zitadel-auth-token", "oauth-auth-token")]
)
def test_identity_headers_match_compose(local: list[Manifest], compose: str, chart: str) -> None:
    """Traefik passes the same identity headers to the apps on both targets."""
    routes = yaml.safe_load((REPO_ROOT / "config" / "traefik" / "dynamic" / "srdp.yml").read_text())
    compose_headers = routes["http"]["middlewares"][compose]["forwardAuth"]["authResponseHeaders"]
    chart_headers = find(local, "Middleware", chart)["spec"]["forwardAuth"]["authResponseHeaders"]
    assert chart_headers == compose_headers


def test_only_the_api_gets_the_token(local: list[Manifest]) -> None:
    """The user's access token reaches the API and no other app, on both targets."""
    header = "X-Auth-Request-Access-Token"
    routes = yaml.safe_load((REPO_ROOT / "config" / "traefik" / "dynamic" / "srdp.yml").read_text())["http"]
    with_token = {
        name
        for name, m in routes["middlewares"].items()
        if header in m.get("forwardAuth", {}).get("authResponseHeaders", [])
    }
    compose = {name for name, r in routes["routers"].items() if with_token & set(r.get("middlewares", []))}
    chart = {
        m["metadata"]["name"]
        for m in local
        if m["kind"] == "Ingress"
        and "oauth-auth-token@"
        in m["metadata"].get("annotations", {}).get("traefik.ingress.kubernetes.io/router.middlewares", "")
    }
    assert compose == {"api"}
    assert chart == {"api-ingress"}


def test_gated_hosts_match_compose(local: list[Manifest]) -> None:
    """The OIDC step gets the same hosts behind the login on both targets."""
    routes = (REPO_ROOT / "config" / "traefik" / "dynamic" / "srdp.yml").read_text()
    ingress = find(local, "Ingress", "auth-routes-ingress")

    chart_hosts = {rule["host"] for rule in ingress["spec"]["rules"]}
    assert chart_hosts == set(compose_gated_hosts(routes, "srdp.localhost"))


def test_no_app_receives_the_login_cookie(local: list[Manifest]) -> None:
    """The last middleware of every route with a login check removes all cookies, on both targets."""
    routes = yaml.safe_load((REPO_ROOT / "config" / "traefik" / "dynamic" / "srdp.yml").read_text())["http"]
    compose = [r["middlewares"] for r in routes["routers"].values() if "middlewares" in r]
    key = "traefik.ingress.kubernetes.io/router.middlewares"
    chart = [m["metadata"]["annotations"][key] for m in local if key in (m["metadata"].get("annotations") or {})]
    checked = [names for names in chart if "oauth-auth" in names]
    assert compose
    assert checked
    assert all(names[-1] == "no-cookies" for names in compose)
    assert all(names.endswith("-no-cookies@kubernetescrd") for names in checked)
    removed = {"headers": {"customRequestHeaders": {"Cookie": ""}}}
    assert routes["middlewares"]["no-cookies"] == removed
    assert find(local, "Middleware", "no-cookies")["spec"] == removed


def test_streamlit_uploads_need_no_cookie(local: list[Manifest]) -> None:
    """Streamlit's own cookie check is off on both targets, because the edge removes every cookie."""
    name = "STREAMLIT_SERVER_ENABLE_XSRF_PROTECTION"
    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text())["services"]
    assert compose["streamlit"]["environment"][name] == "false"
    container = find(local, "Deployment", "streamlit")["spec"]["template"]["spec"]["containers"][0]
    assert {"name": name, "value": "false"} in container["env"]

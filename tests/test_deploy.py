"""The production packaging stays in step with the code: deploy/compose/.env.prod.example lists
every variable (with no values), and docker-compose.prod.yml keeps its promises (nothing public,
memory that fits 2 GB, log rotation, healthchecks, restarts)."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = ROOT / "deploy/compose/docker-compose.prod.yml"
ENV_EXAMPLE = ROOT / "deploy/compose/.env.prod.example"
READS = re.compile(r'(?:environ\.get|env\.get|csv\(os\.environ, |flag\(os\.environ, |numbered_keys\(env, )\(?"([A-Z0-9_]+)"')
# set by the compose file itself, or only inside a sandbox (by the orchestrator)
NOT_IN_ENV_FILE = {"OTTO_ENV", "DATABASE_URL", "BUS_URL", "OTTO_SANDBOX_KUBECONFIG", "GITHUB_APP_KEY_PATH",
                   "SESSION_ID", "REPO_URL", "GITHUB_TOKEN", "OTTO_WORKSPACE"}
BACKUP_VARS = {"BACKUP_S3_BUCKET", "BACKUP_S3_PREFIX", "BACKUP_KEEP_DAYS", "BACKUP_CRON", "AWS_ACCESS_KEY_ID",
               "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION", "AWS_ENDPOINT_URL"}
MIB = {"m": 1, "g": 1024}


def code_vars() -> set[str]:
    found = set()
    for d in ("shared", "brain", "gateway", "orchestrator", "runner"):
        for f in (ROOT / d).glob("*.py"):
            found |= set(READS.findall(f.read_text()))
    return found


def env_lines() -> dict[str, str]:
    """name -> the line, for `NAME=` and `# NAME=` lines"""
    out = {}
    for line in ENV_EXAMPLE.read_text().splitlines():
        m = re.fullmatch(r"(?:# )?([A-Z][A-Z0-9_]*)=(.*)", line)
        if m:
            out[m.group(1)] = line
    return out


def compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


def test_the_env_example_lists_every_variable():
    listed = env_lines()
    compose_vars = set(re.findall(r"\$\{([A-Z0-9_]+)", COMPOSE.read_text()))
    wanted = (code_vars() - NOT_IN_ENV_FILE) | compose_vars | BACKUP_VARS
    assert wanted - listed.keys() == set()
    assert "AUTH_SECRET" in wanted and "POSTGRES_PASSWORD" in wanted  # the scan finds things


def test_the_env_example_has_no_values():
    assert {name: line for name, line in env_lines().items() if not line.endswith("=")} == {}


def test_the_compose_file_sets_what_the_env_file_must_not():
    env = compose()["x-backend"]["environment"]
    assert env["OTTO_ENV"] == "production"
    assert {"DATABASE_URL", "BUS_URL", "OTTO_SANDBOX_KUBECONFIG", "GITHUB_APP_KEY_PATH"} <= env.keys()


def test_nothing_is_published_publicly():
    services = compose()["services"]
    assert "ports" not in services["postgres"]
    for name, svc in services.items():
        for port in svc.get("ports", []):
            host = port.rsplit(":", 2)[0]
            assert host.startswith(("127.0.0.1", "${RABBITMQ_BIND:-127.0.0.1}")), (name, port)


def test_every_service_restarts_rotates_logs_and_fits_2_gb():
    services = compose()["services"]
    total = 0
    for name, svc in services.items():
        assert svc["restart"] == "unless-stopped", name
        assert svc["logging"]["options"] == {"max-size": "10m", "max-file": "3"}, name
        limit = svc["deploy"]["resources"]["limits"]["memory"]
        total += int(limit[:-1]) * MIB[limit[-1]]
    assert total <= 1700  # MiB: the rest of 2 GB is the system's


def test_the_long_running_services_have_healthchecks():
    services = compose()["services"]
    for name in ("postgres", "rabbitmq", "gateway", "worker", "cloudflared"):
        assert services[name]["healthcheck"]["test"], name


def test_the_worker_waits_for_the_gateway_which_migrates():
    services = compose()["services"]
    assert services["worker"]["depends_on"]["gateway"]["condition"] == "service_healthy"
    assert services["gateway"]["depends_on"]["postgres"]["condition"] == "service_healthy"


def test_the_cloudwatch_override_covers_every_service():
    """docker-compose.cloudwatch.yml (opt-in, after terraform) sends every service's logs to the
    group terraform creates and alarms on, without ever blocking the app."""
    override = yaml.safe_load((ROOT / "deploy/compose/docker-compose.cloudwatch.yml").read_text())
    assert override["services"].keys() == compose()["services"].keys()
    for name, svc in override["services"].items():
        assert svc["logging"]["driver"] == "awslogs", name
        assert svc["logging"]["options"]["awslogs-group"] == "/otto/prod", name
        assert svc["logging"]["options"]["mode"] == "non-blocking", name


def test_grafana_is_private_provisioned_and_fits():
    """docker-compose.grafana.yml: Grafana OSS on the Tailscale address only, with its data source
    and dashboards from deploy/grafana, and a memory limit that keeps the box inside 2 GB + swap."""
    import json
    grafana = yaml.safe_load((ROOT / "deploy/compose/docker-compose.grafana.yml").read_text())["services"]["grafana"]
    (port,) = grafana["ports"]
    assert port.startswith("${GRAFANA_BIND:-${RABBITMQ_BIND:-127.0.0.1}}:")  # never 0.0.0.0
    env = grafana["environment"]
    assert env["GF_AUTH_ANONYMOUS_ENABLED"] == "false" and env["GF_USERS_ALLOW_SIGN_UP"] == "false"
    assert "GRAFANA_ADMIN_PASSWORD" in env["GF_SECURITY_ADMIN_PASSWORD"]
    assert grafana["deploy"]["resources"]["limits"]["memory"] == "192m"
    mounts = {v.split(":")[1] for v in grafana["volumes"]}
    assert {"/etc/grafana/provisioning", "/var/lib/grafana/dashboards"} <= mounts

    ds = yaml.safe_load((ROOT / "deploy/grafana/provisioning/datasources/cloudwatch.yml").read_text())
    (cloudwatch,) = ds["datasources"]
    assert cloudwatch["jsonData"]["authType"] == "default"  # the instance role: no keys
    dash = json.loads((ROOT / "deploy/grafana/dashboards/otto-prod.json").read_text())
    for panel in dash["panels"]:
        assert panel["datasource"]["uid"] == cloudwatch["uid"], panel["title"]
        for target in panel["targets"]:
            assert target["datasource"]["uid"] == cloudwatch["uid"], panel["title"]


def test_the_env_example_lists_the_override_files_variables():
    listed = env_lines()
    for name in ("docker-compose.grafana.yml",):
        text = (ROOT / "deploy/compose" / name).read_text()
        assert set(re.findall(r"\$\{([A-Z0-9_]+)", text)) - {"RABBITMQ_BIND"} <= listed.keys(), name

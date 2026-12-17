"""Validate GitHub Actions CI and Release workflow definitions."""

import re
import tomllib
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
_PINNED_USES_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")


def _assert_workflow_actions_pinned_and_checkout_hardened(data: dict) -> None:
    for job_name, job in data["jobs"].items():
        for step in job.get("steps", []):
            uses = step.get("uses")
            if not uses:
                continue
            assert _PINNED_USES_RE.match(uses), (
                f"Job {job_name!r} uses unpinned action {uses!r}; require 40-char commit SHA"
            )
            if uses.startswith("actions/checkout@"):
                assert step.get("with", {}).get("persist-credentials") is False, (
                    f"Job {job_name!r} checkout step must set persist-credentials: false"
                )


def test_ci_workflow_valid():
    ci_path = WORKFLOWS_DIR / "ci.yml"
    data = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
    assert "jobs" in data
    assert {"lint-and-unit-tests", "integration-postgres", "docker-and-dev-package"} <= set(
        data["jobs"].keys()
    )
    assert data["permissions"] == {"contents": "read"}
    assert "permissions" not in data["jobs"]["lint-and-unit-tests"]
    assert "permissions" not in data["jobs"]["integration-postgres"]
    assert data["jobs"]["docker-and-dev-package"]["permissions"] == {
        "contents": "read",
        "packages": "write",
    }
    _assert_workflow_actions_pinned_and_checkout_hardened(data)
    raw_text = ci_path.read_text(encoding="utf-8")
    assert "ghcr.io/virapa/zeekrmate:dev" in raw_text
    assert "ghcr.io/virapa/zeekrmate-grafana:dev" in raw_text


def test_release_workflow_valid():
    rel_path = WORKFLOWS_DIR / "release.yml"
    data = yaml.safe_load(rel_path.read_text(encoding="utf-8"))
    assert "jobs" in data
    assert {"verify", "publish-images-and-release"} <= set(data["jobs"].keys())
    assert data["permissions"] == {"contents": "read"}
    assert "permissions" not in data["jobs"]["verify"]
    assert data["jobs"]["publish-images-and-release"]["permissions"] == {
        "contents": "write",
        "packages": "write",
    }
    _assert_workflow_actions_pinned_and_checkout_hardened(data)
    raw_text = rel_path.read_text(encoding="utf-8")
    assert "softprops/action-gh-release" not in raw_text
    assert "gh release create" in raw_text
    assert "linux/amd64,linux/arm64" in raw_text
    assert "ghcr.io/virapa/zeekrmate" in raw_text
    assert "ghcr.io/virapa/zeekrmate-grafana" in raw_text
    assert "docker-compose.yml" in raw_text


def test_grafana_datasource_uses_supported_env_syntax():
    ds_path = (
        Path(__file__).resolve().parents[1]
        / "grafana"
        / "provisioning"
        / "datasources"
        / "datasource.yml"
    )
    raw = ds_path.read_text(encoding="utf-8")
    # Grafana provisioning does not expand bash :- default syntax
    assert ":-" not in raw
    data = yaml.safe_load(raw)
    ds = data["datasources"][0]
    assert ds["url"] == "${DATABASE_HOST}:${DATABASE_PORT}"
    assert ds["user"] == "${DATABASE_USER}"
    assert ds["jsonData"]["database"] == "${DATABASE_NAME}"


def test_grafana_geomap_panels_use_osm_basemap():
    dashboards_dir = Path(__file__).resolve().parents[1] / "grafana" / "dashboards"
    geomap_count = 0
    for dash_file in dashboards_dir.rglob("*.json"):
        data = yaml.safe_load(dash_file.read_text(encoding="utf-8"))
        for panel in data.get("panels", []):
            if panel.get("type") == "geomap":
                geomap_count += 1
                basemap = panel.get("options", {}).get("basemap", {})
                assert basemap.get("type") == "osm-standard", (
                    f"{dash_file.name} panel {panel.get('title')} must use osm-standard basemap"
                )
                view = panel.get("options", {}).get("view", {})
                assert view.get("id") == "fit", (
                    f"{dash_file.name} panel {panel.get('title')} must auto-fit map view"
                )
                assert view.get("zoom", 1) > 1, (
                    f"{dash_file.name} panel {panel.get('title')} must set max zoom > 1 for fit"
                )
    assert geomap_count >= 2


def test_grafana_stat_panels_disable_wide_layout():
    dashboards_dir = Path(__file__).resolve().parents[1] / "grafana" / "dashboards"
    stat_count = 0
    for dash_file in dashboards_dir.rglob("*.json"):
        data = yaml.safe_load(dash_file.read_text(encoding="utf-8"))
        for panel in data.get("panels", []):
            if panel.get("type") == "stat":
                stat_count += 1
                opts = panel.get("options", {})
                assert opts.get("wideLayout") is False, (
                    f"{dash_file.name} panel {panel.get('title')} must set wideLayout=false"
                )
                assert opts.get("orientation") != "horizontal", (
                    f"{dash_file.name} panel {panel.get('title')} must not force horizontal stack"
                )
    assert stat_count >= 10


def test_overview_state_panel_includes_string_fields():
    ov_path = Path(__file__).resolve().parents[1] / "grafana" / "dashboards" / "overview.json"
    data = yaml.safe_load(ov_path.read_text(encoding="utf-8"))
    state_panel = next(p for p in data["panels"] if p.get("title") == "Estado Actual")
    reduce_opts = state_panel.get("options", {}).get("reduceOptions", {})
    assert reduce_opts.get("fields") == "/.*/"


def test_grafana_piechart_panels_show_row_values():
    dashboards_dir = Path(__file__).resolve().parents[1] / "grafana" / "dashboards"
    pie_count = 0
    for dash_file in dashboards_dir.rglob("*.json"):
        data = yaml.safe_load(dash_file.read_text(encoding="utf-8"))
        for panel in data.get("panels", []):
            if panel.get("type") == "piechart":
                pie_count += 1
                reduce_opts = panel.get("options", {}).get("reduceOptions", {})
                assert reduce_opts.get("values") is True, (
                    f"{dash_file.name} panel {panel.get('title')} must enable row values"
                )
    assert pie_count >= 2


def test_docker_and_compose_security_hardening():
    dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    for pattern in (".git", ".venv", ".env", "*secrets*.json", "tests/"):
        assert pattern in dockerignore
    assert (REPO_ROOT / "grafana" / ".dockerignore").exists()

    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim-bookworm" in dockerfile
    assert "USER 10001:10001" in dockerfile
    assert "--chown=root:root" in dockerfile
    assert "chown -R zeekrmate" not in dockerfile

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_data = pyproject["tool"]["setuptools"]["package-data"]["zeekrmate"]
    assert "web/templates/**/*.html" in pkg_data

    compose_raw = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "GRAFANA_ADMIN_PASSWORD:?" in compose_raw
    assert "${BIND_ADDR:-127.0.0.1}:" in compose_raw
    assert "${MQTT_BIND_ADDR:-127.0.0.1}:" in compose_raw

    compose = yaml.safe_load(compose_raw)
    zm = compose["services"]["zeekrmate"]
    assert zm["read_only"] is True
    assert "ALL" in zm["cap_drop"]
    assert "no-new-privileges:true" in zm["security_opt"]

    gf = compose["services"]["grafana"]
    assert "ALL" in gf["cap_drop"]
    assert "no-new-privileges:true" in gf["security_opt"]
    assert "no-new-privileges:true" in compose["services"]["database"]["security_opt"]
    assert "no-new-privileges:true" in compose["services"]["mosquitto"]["security_opt"]

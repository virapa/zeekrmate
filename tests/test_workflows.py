"""Validate GitHub Actions CI and Release workflow definitions."""

from pathlib import Path

import yaml

WORKFLOWS_DIR = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def test_ci_workflow_valid():
    ci_path = WORKFLOWS_DIR / "ci.yml"
    data = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
    assert "jobs" in data
    assert {"lint-and-unit-tests", "integration-postgres", "docker-and-dev-package"} <= set(
        data["jobs"].keys()
    )
    assert data["permissions"]["packages"] == "write"
    raw_text = ci_path.read_text(encoding="utf-8")
    assert "ghcr.io/virapa/zeekrmate:dev" in raw_text
    assert "ghcr.io/virapa/zeekrmate-grafana:dev" in raw_text


def test_release_workflow_valid():
    rel_path = WORKFLOWS_DIR / "release.yml"
    data = yaml.safe_load(rel_path.read_text(encoding="utf-8"))
    assert "jobs" in data
    assert {"verify", "publish-images-and-release"} <= set(data["jobs"].keys())
    assert data["permissions"]["packages"] == "write"
    assert data["permissions"]["contents"] == "write"
    raw_text = rel_path.read_text(encoding="utf-8")
    assert "linux/amd64,linux/arm64" in raw_text
    assert "ghcr.io/virapa/zeekrmate" in raw_text
    assert "ghcr.io/virapa/zeekrmate-grafana" in raw_text
    assert "docker-compose.yml" in raw_text

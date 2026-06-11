from __future__ import annotations

from scripts.render_dashboard_route import (
    DEFAULT_ASSISTANT_SERVICE,
    DEFAULT_WEB_SERVICE,
    render_dashboard_route,
)
from scripts.render_dashboard_route import main as route_main


def test_render_dashboard_route_uses_service_qualified_targets() -> None:
    rendered = render_dashboard_route(
        domain="llm-dashboard.example.com",
        room="llm-logger",
    )

    assert "domain: llm-dashboard.example.com" in rendered
    assert "name: llm-logger" in rendered
    assert f"meshagent.service.id: {DEFAULT_WEB_SERVICE}" in rendered
    assert f"targetPort: {DEFAULT_WEB_SERVICE}:8000" in rendered
    assert f"targetPort: {DEFAULT_ASSISTANT_SERVICE}:3001" in rendered
    assert "targetPort: 8000" not in rendered


def test_render_dashboard_route_accepts_custom_service_names() -> None:
    rendered = render_dashboard_route(
        domain="llm-dashboard.example.com",
        room="analytics",
        web_service="custom-dashboard",
        assistant_service="custom-assistant",
    )

    assert "meshagent.service.id: custom-dashboard" in rendered
    assert "targetPort: custom-dashboard:8000" in rendered
    assert "targetPort: custom-assistant:3001" in rendered


def test_route_cli_writes_output(tmp_path, monkeypatch, capsys) -> None:
    output = tmp_path / "dashboard_route.yaml"
    monkeypatch.setattr(
        "sys.argv",
        [
            "render_dashboard_route",
            "--domain",
            "llm-dashboard.example.com",
            "--room",
            "llm-logger",
            "--output",
            str(output),
        ],
    )

    route_main()

    assert str(output) in capsys.readouterr().out
    rendered = output.read_text(encoding="utf-8")
    assert "targetPort: llm-dashboard-web:8000" in rendered
    assert "targetPort: llm-dashboard-assistant:3001" in rendered

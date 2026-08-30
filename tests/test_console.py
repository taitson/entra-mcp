"""The local console: the permission model rendered, and the tools runnable."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from entra_mcp.audit import audit_privileges
from entra_mcp.console import create_app
from entra_mcp.graph import FixtureGraph
from entra_mcp.scopes import REGISTRY, required_scopes
from entra_mcp.server import configure
from entra_mcp.trail import AuditTrail

EXACT = set(required_scopes())


@pytest.fixture
def client_demo():
    configure(FixtureGraph(), "demo", AuditTrail(None))
    with TestClient(create_app("demo")) as client:
        yield client


# ---------------------------------------------------------------------------
# The page itself
# ---------------------------------------------------------------------------


def test_the_page_is_served(client_demo):
    res = client_demo.get("/")
    assert res.status_code == 200
    assert "entra-mcp console" in res.text


def test_the_page_says_it_is_unauthenticated(client_demo):
    """The console has no login. A local tool that does not say so is one
    somebody eventually binds to 0.0.0.0."""
    assert "no authentication" in client_demo.get("/").text


# ---------------------------------------------------------------------------
# State: tools next to what they cost
# ---------------------------------------------------------------------------


def test_state_lists_every_tool_with_its_declared_scopes(client_demo):
    state = client_demo.get("/api/state").json()
    assert {t["name"] for t in state["tools"]} == set(REGISTRY)
    for tool in state["tools"]:
        assert tool["scopes"], f"{tool['name']} shows no permission"
        assert tool["because"], f"{tool['name']} shows no reason"


def test_state_exposes_the_union_the_app_registration_needs(client_demo):
    assert set(client_demo.get("/api/state").json()["required"]) == EXACT


def test_state_carries_the_input_schema_so_the_page_can_build_a_form(client_demo):
    state = client_demo.get("/api/state").json()
    stale = next(t for t in state["tools"] if t["name"] == "entra_find_stale_accounts")
    assert set(stale["schema"]["properties"]) == {
        "days",
        "licensed_only",
        "include_never_signed_in",
    }


def test_demo_mode_reports_no_privilege_audit_rather_than_a_green_tick(client_demo):
    """There is no credential in demo mode, so there is nothing to compare.
    Showing 'least privilege holds' would be a claim the console has not earned."""
    assert client_demo.get("/api/state").json()["privilege"] is None


def test_the_mode_is_always_stated(client_demo):
    assert client_demo.get("/api/state").json()["mode"] == "demo"


# ---------------------------------------------------------------------------
# The privilege verdict, in live mode
# ---------------------------------------------------------------------------


def _live_client(granted: set[str]):
    configure(FixtureGraph(), "live", AuditTrail(None))
    return TestClient(create_app("live", audit_privileges(granted)))


def test_an_exact_credential_reports_ok():
    with _live_client(EXACT) as client:
        privilege = client.get("/api/state").json()["privilege"]
        assert privilege["ok"] is True
        assert privilege["excess"] == [] and privilege["missing"] == []


def test_an_over_permissioned_credential_is_reported_with_the_offending_scopes():
    with _live_client(EXACT | {"Directory.ReadWrite.All"}) as client:
        privilege = client.get("/api/state").json()["privilege"]
        assert privilege["ok"] is False
        assert privilege["usable"] is True
        assert privilege["excess"] == ["Directory.ReadWrite.All"]


def test_a_missing_permission_is_reported_as_unusable():
    with _live_client(EXACT - {"AuditLog.Read.All"}) as client:
        privilege = client.get("/api/state").json()["privilege"]
        assert privilege["usable"] is False
        assert privilege["missing"] == ["AuditLog.Read.All"]


# ---------------------------------------------------------------------------
# Running tools
# ---------------------------------------------------------------------------


def test_a_tool_runs_and_returns_its_json(client_demo):
    res = client_demo.post("/api/call", json={"tool": "entra_get_license_usage", "arguments": {}})
    assert res.status_code == 200
    result = res.json()["result"]
    assert result["totalUnassigned"] == 9
    assert result["mode"] == "demo"


def test_arguments_reach_the_tool(client_demo):
    res = client_demo.post(
        "/api/call",
        json={"tool": "entra_find_stale_accounts", "arguments": {"days": 90}},
    )
    assert res.json()["result"]["accountsFound"] == 6


def test_omitted_arguments_fall_back_to_the_schema_defaults(client_demo):
    """The page sends only the fields somebody filled in, so the defaults have
    to come from the tool rather than from the form."""
    res = client_demo.post("/api/call", json={"tool": "entra_find_stale_accounts", "arguments": {}})
    assert res.json()["result"]["threshold_days"] == 90


def test_an_unknown_tool_is_refused(client_demo):
    res = client_demo.post("/api/call", json={"tool": "entra_drop_tenant", "arguments": {}})
    assert res.status_code == 404


def test_invalid_arguments_come_back_as_a_message_next_to_the_form(client_demo):
    """Returned as data rather than a 500 so the page can show it beside the
    field that caused it."""
    res = client_demo.post(
        "/api/call",
        json={"tool": "entra_find_stale_accounts", "arguments": {"days": -5}},
    )
    assert res.status_code == 400
    assert "days" in res.json()["error"]


def test_a_body_that_is_not_json_is_refused(client_demo):
    res = client_demo.post("/api/call", content=b"not json")
    assert res.status_code == 400


# ---------------------------------------------------------------------------
# The trail, through the console
# ---------------------------------------------------------------------------


def test_calls_made_from_the_console_appear_in_the_trail(client_demo):
    assert client_demo.get("/api/trail").json()["entries"] == []

    client_demo.post("/api/call", json={"tool": "entra_get_license_usage", "arguments": {}})
    client_demo.post(
        "/api/call", json={"tool": "entra_find_stale_accounts", "arguments": {"days": 90}}
    )

    entries = client_demo.get("/api/trail").json()["entries"]
    # Newest first: an operator watching a page cares about the last call.
    assert [e["tool"] for e in entries] == [
        "entra_find_stale_accounts",
        "entra_get_license_usage",
    ]


def test_the_trail_shown_in_the_console_still_refuses_to_carry_the_directory(client_demo):
    client_demo.post("/api/call", json={"tool": "entra_list_users", "arguments": {"limit": 200}})
    entries = client_demo.get("/api/trail").json()["entries"]
    assert "Adele Vance" not in json.dumps(entries)
    assert entries[0]["summary"]["total"] == 25


def test_the_trail_works_without_a_file_configured(client_demo):
    """The console reads the in-memory buffer, so it renders even when the
    JSONL trail is off — which it is by default."""
    client_demo.post("/api/call", json={"tool": "entra_get_license_usage", "arguments": {}})
    assert len(client_demo.get("/api/trail").json()["entries"]) == 1


def test_docstrings_are_reflowed_for_the_browser(client_demo):
    """Docstrings are hard-wrapped at 79 columns for the source file. Rendering
    those breaks against a different measure comes out ragged."""
    state = client_demo.get("/api/state").json()
    stale = next(t for t in state["tools"] if t["name"] == "entra_find_stale_accounts")

    paragraphs = stale["description"].split("\n\n")
    assert len(paragraphs) >= 2, "paragraph breaks must survive"
    assert all("\n" not in p for p in paragraphs), "single newlines must become spaces"
    assert "Requires User.Read.All and AuditLog.Read.All." in stale["description"]

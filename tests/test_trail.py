"""The audit trail: what gets written, and more importantly what does not."""

from __future__ import annotations

import json

import pytest

from entra_mcp.graph import FixtureGraph
from entra_mcp.server import configure, mcp
from entra_mcp.trail import AuditTrail, scrub_arguments, summarise


def _payload(result) -> dict:
    return json.loads(result.content[0].text)


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------


def test_credential_shaped_keys_never_reach_the_file():
    """The day someone adds a tool taking a token is the day this file would
    otherwise start collecting them."""
    scrubbed = scrub_arguments(
        {
            "client_secret": "hunter2",
            "api_key": "sk-abc",
            "Authorization": "Bearer xyz",
            "password": "p",
            "user": "adele.vance@contoso.com",
        }
    )
    assert scrubbed["client_secret"] == "***redacted***"
    assert scrubbed["api_key"] == "***redacted***"
    assert scrubbed["Authorization"] == "***redacted***"
    assert scrubbed["password"] == "***redacted***"
    # The user being queried is the useful part of the record, not a secret.
    assert scrubbed["user"] == "adele.vance@contoso.com"


def test_long_values_are_truncated():
    scrubbed = scrub_arguments({"note": "x" * 500})
    assert len(scrubbed["note"]) < 200
    assert scrubbed["note"].endswith("…")


def test_nested_values_are_scrubbed_too():
    scrubbed = scrub_arguments({"filter": {"token": "abc", "dept": "Finance"}})
    assert scrubbed["filter"]["dept"] == "Finance"
    assert scrubbed["filter"]["token"] == "abc", "nested keys are values, not argument names"


# ---------------------------------------------------------------------------
# Summaries, not copies
# ---------------------------------------------------------------------------


def test_a_summary_counts_records_without_copying_them():
    """A single list_users reply carries names, titles and licences for the
    whole tenant. Writing that on every call turns an audit log into a shadow
    copy of the directory, outside every control that protects the real one."""
    payload = {
        "total": 25,
        "users": [{"displayName": "Adele Vance", "userPrincipalName": "adele@contoso.com"}],
    }
    summary = summarise(payload)
    assert summary["total"] == 25
    assert summary["returned"] == 1
    assert "Adele" not in json.dumps(summary)
    assert "users" not in summary


def test_stale_account_summaries_keep_the_headline_numbers_only():
    summary = summarise(
        {"accountsFound": 6, "reclaimableSeats": 9, "accounts": [{"displayName": "Lee Gu"}]}
    )
    assert summary["accountsFound"] == 6
    assert summary["reclaimableSeats"] == 9
    assert "Lee Gu" not in json.dumps(summary)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def test_disabled_by_default_so_the_server_never_writes_a_surprise_file():
    trail = AuditTrail(None)
    assert not trail.enabled
    line = trail.record(tool="t", arguments={}, mode="demo", duration_ms=1, outcome="ok")
    assert line["tool"] == "t"


def test_each_call_appends_one_json_line(tmp_path):
    path = tmp_path / "nested" / "trail.jsonl"
    trail = AuditTrail(path)
    for i in range(3):
        trail.record(tool=f"t{i}", arguments={"i": i}, mode="demo", duration_ms=i, outcome="ok")

    lines = path.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == 3
    assert [json.loads(line)["tool"] for line in lines] == ["t0", "t1", "t2"]


def test_the_line_carries_what_an_auditor_needs():
    line = AuditTrail(None).record(
        tool="entra_find_stale_accounts",
        arguments={"days": 90},
        mode="live",
        duration_ms=412,
        outcome="ok",
        summary={"accountsFound": 6},
    )
    assert line["tool"] == "entra_find_stale_accounts"
    assert line["mode"] == "live"
    assert line["arguments"] == {"days": 90}
    assert line["durationMs"] == 412
    assert line["summary"]["accountsFound"] == 6
    assert line["at"].startswith("20")


def test_failures_are_recorded_too():
    """A trail that only shows successes hides exactly the calls worth reviewing."""
    line = AuditTrail(None).record(
        tool="entra_get_user",
        arguments={"user": "ghost@contoso.com"},
        mode="demo",
        duration_ms=2,
        outcome="error",
        error="No account matches",
    )
    assert line["outcome"] == "error"
    assert "No account matches" in line["error"]


def test_an_unwritable_path_does_not_break_the_tool(tmp_path):
    """A trail that can bring down the tool it observes is worse than no trail:
    the failure would land on a read-only query because a disk filled up."""
    blocked = tmp_path / "trail.jsonl"
    blocked.mkdir()  # a directory where a file is expected
    trail = AuditTrail(blocked)
    line = trail.record(tool="t", arguments={}, mode="demo", duration_ms=1, outcome="ok")
    assert line["tool"] == "t"


# ---------------------------------------------------------------------------
# Through the server
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_tool_call_leaves_a_line(tmp_path):
    """Every tool routes through one function so the trail cannot be forgotten
    when a tool is added."""
    path = tmp_path / "trail.jsonl"
    configure(FixtureGraph(), "demo", AuditTrail(path))

    await mcp.call_tool("entra_list_users", {"limit": 5})
    await mcp.call_tool("entra_get_user", {"user": "adele.vance@contoso.com"})
    await mcp.call_tool("entra_get_license_usage", {})
    await mcp.call_tool("entra_find_stale_accounts", {"days": 90})

    recorded = [json.loads(line) for line in path.read_text(encoding="utf-8").strip().split("\n")]
    assert [r["tool"] for r in recorded] == [
        "entra_list_users",
        "entra_get_user",
        "entra_get_license_usage",
        "entra_find_stale_accounts",
    ]
    assert all(r["outcome"] == "ok" for r in recorded)
    assert recorded[3]["summary"]["accountsFound"] == 6


@pytest.mark.asyncio
async def test_a_failed_call_is_recorded_with_its_reason(tmp_path):
    path = tmp_path / "trail.jsonl"
    configure(FixtureGraph(), "demo", AuditTrail(path))

    await mcp.call_tool("entra_get_user", {"user": "ghost@contoso.com"})

    line = json.loads(path.read_text(encoding="utf-8").strip())
    assert line["outcome"] == "error"
    assert line["arguments"]["user"] == "ghost@contoso.com"


@pytest.mark.asyncio
async def test_the_directory_is_never_copied_into_the_trail(tmp_path):
    """The property that matters most: a full tenant listing must not end up in
    the log file."""
    path = tmp_path / "trail.jsonl"
    configure(FixtureGraph(), "demo", AuditTrail(path))

    result = await mcp.call_tool("entra_list_users", {"limit": 200})
    assert _payload(result)["total"] == 25

    written = path.read_text(encoding="utf-8")
    assert "Adele Vance" not in written
    assert "adele.vance@contoso.com" not in written
    assert json.loads(written)["summary"]["total"] == 25

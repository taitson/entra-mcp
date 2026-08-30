"""The MCP layer itself: registration, schemas, and a real call through the server.

``test_tools.py`` covers the logic. This file covers the wiring — that the
tools are registered under the right names, carry the right annotations, and
that a call actually returns JSON an agent can read.

It exists because of a concrete failure: the MCP Python SDK renamed ``FastMCP``
to ``MCPServer`` and moved every field from camelCase to snake_case in 2.x. The
logic tests all still passed, because none of them import the SDK. Only a test
that goes through the server catches an SDK that changed underneath the project.
"""

from __future__ import annotations

import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from entra_mcp.graph import FixtureGraph
from entra_mcp.scopes import REGISTRY
from entra_mcp.server import configure, mcp


@pytest.fixture(autouse=True)
def demo_backend():
    configure(FixtureGraph(), "demo")


def _text(result: CallToolResult) -> str:
    assert result.content, "tool returned no content"
    return result.content[0].text


def _payload(result: CallToolResult) -> dict:
    return json.loads(_text(result))


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_registered_tools_are_exactly_the_declared_ones():
    """Ties the server to the scope registry in both directions.

    A tool added without declaring its permission fails here, and so does a
    declaration left behind after a tool is removed. Without this the registry
    would drift into decoration.
    """
    registered = {t.name for t in await mcp.list_tools()}
    assert registered == set(REGISTRY)


@pytest.mark.asyncio
async def test_every_tool_has_a_description_and_a_title():
    for tool in await mcp.list_tools():
        assert tool.description and len(tool.description) > 40, tool.name
        assert tool.annotations is not None and tool.annotations.title, tool.name


@pytest.mark.asyncio
async def test_every_v01_tool_is_annotated_read_only():
    """The annotation is what a client uses to decide whether to ask before
    running a tool. Getting it wrong on a write tool is how an agent deletes
    something nobody approved."""
    for tool in await mcp.list_tools():
        assert tool.annotations.read_only_hint is True, tool.name
        assert tool.annotations.destructive_hint is False, tool.name


@pytest.mark.asyncio
async def test_tool_descriptions_name_the_permission_they_need():
    """An operator reading the tool list should not have to guess what the app
    registration will need."""
    by_name = {t.name: t for t in await mcp.list_tools()}
    for name, entry in REGISTRY.items():
        description = by_name[name].description
        for scope in entry.scopes:
            assert scope in description, f"{name} does not mention {scope}"


@pytest.mark.asyncio
async def test_input_schemas_expose_the_documented_parameters():
    by_name = {t.name: t for t in await mcp.list_tools()}

    stale = json.dumps(by_name["entra_find_stale_accounts"].input_schema)
    for field in ("days", "licensed_only", "include_never_signed_in"):
        assert field in stale

    users = json.dumps(by_name["entra_list_users"].input_schema)
    for field in ("department", "enabled_only", "limit", "offset"):
        assert field in users


# ---------------------------------------------------------------------------
# Calling through the server
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_license_usage_round_trips_as_json():
    payload = _payload(await mcp.call_tool("entra_get_license_usage", {}))
    assert payload["mode"] == "demo"
    assert payload["totalUnassigned"] == 9
    assert payload["totalPurchased"] == 43


@pytest.mark.asyncio
async def test_stale_accounts_reports_the_demo_headline():
    """The number the README promises. If this changes, the README is wrong."""
    payload = _payload(await mcp.call_tool("entra_find_stale_accounts", {"days": 90}))
    assert payload["accountsFound"] == 6
    assert payload["reclaimableSeats"] == 9
    assert payload["disabledButLicensed"] == 2


@pytest.mark.asyncio
async def test_defaults_apply_when_no_arguments_are_given():
    with_default = _payload(await mcp.call_tool("entra_find_stale_accounts", {}))
    explicit = _payload(await mcp.call_tool("entra_find_stale_accounts", {"days": 90}))
    assert with_default["accountsFound"] == explicit["accountsFound"]


@pytest.mark.asyncio
async def test_every_response_says_which_backend_answered():
    """An agent that cannot tell demo data from a live tenant will report
    fictional licence counts as fact."""
    for name, args in (
        ("entra_list_users", {"limit": 5}),
        ("entra_get_user", {"user": "adele.vance@contoso.com"}),
        ("entra_get_license_usage", {}),
        ("entra_find_stale_accounts", {}),
    ):
        assert _payload(await mcp.call_tool(name, args))["mode"] == "demo"


@pytest.mark.asyncio
async def test_mode_tag_follows_the_configured_backend():
    configure(FixtureGraph(), "live")
    assert _payload(await mcp.call_tool("entra_get_license_usage", {}))["mode"] == "live"


# ---------------------------------------------------------------------------
# Failure paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unknown_user_returns_actionable_json_not_a_crash():
    """A tool that raises gives the agent a stack trace to reason about. A tool
    that returns the next step gives it something to do."""
    payload = _payload(await mcp.call_tool("entra_get_user", {"user": "ghost@contoso.com"}))
    assert payload["status"] == 404
    assert "entra_list_users" in payload["whatToDo"]


@pytest.mark.asyncio
async def test_out_of_range_input_never_reaches_the_query():
    """`days` is bounded in the schema, so an absurd value is rejected by the
    SDK before the tool body runs. Validation at the edge is what keeps
    `find_stale_accounts` free of guard clauses."""
    with pytest.raises(ToolError) as caught:
        await mcp.call_tool("entra_find_stale_accounts", {"days": -5})
    assert "days" in str(caught.value)


@pytest.mark.asyncio
async def test_a_misspelled_argument_is_silently_ignored_by_the_sdk():
    """Characterisation, not endorsement.

    The SDK drops arguments that are not in the schema rather than refusing the
    call, so `departmnet` is discarded and the tool returns every user — a
    confidently wrong answer to a question the agent thought it had narrowed.
    Pinned here so the day the SDK starts rejecting them, this test fails and
    somebody reads it, instead of the behaviour changing unnoticed.
    """
    args = {"departmnet": "Finance", "limit": 200}
    typo = _payload(await mcp.call_tool("entra_list_users", args))
    everyone = _payload(await mcp.call_tool("entra_list_users", {"limit": 200}))
    assert typo["total"] == everyone["total"] == 25

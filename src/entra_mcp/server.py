"""MCP server: the four read tools of v0.1.

Tool bodies stay thin on purpose. All they do is call into ``tools.py`` and
serialise the result — so the logic worth testing never sits behind the MCP
transport.

Parameters are declared one by one with ``Annotated[..., Field(...)]`` rather
than as a single Pydantic model. The model form is tidier to read, but the SDK
nests it: the agent would have to send ``{"params": {"days": 90}}`` instead of
``{"days": 90}``. The schema an agent reads is part of the interface, and a
gratuitous wrapper object in it is a paper cut on every call.
"""

from __future__ import annotations

import json
import time
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from . import tools
from .graph import GraphClient, GraphError
from .trail import AuditTrail, summarise

mcp = MCPServer("entra_mcp", version="0.2.0")

#: Set once at startup by ``configure()``. Module-level because the tool
#: functions are registered at import time and have nowhere else to reach.
_client: GraphClient | None = None
_mode: str = "demo"
_trail: AuditTrail = AuditTrail(None)


def configure(client: GraphClient, mode: str, trail: AuditTrail | None = None) -> None:
    global _client, _mode, _trail
    _client, _mode = client, mode
    _trail = trail if trail is not None else AuditTrail(None)


def trail() -> AuditTrail:
    """The configured trail. Exposed for tests and for the CLI to report on."""
    return _trail


def _graph() -> GraphClient:
    if _client is None:  # pragma: no cover - guarded by the CLI
        raise GraphError(
            "The server was started without a Graph client.",
            remedy="Run `entra-mcp serve --demo` or `entra-mcp serve --live`.",
        )
    return _client


def _render(payload: dict[str, Any]) -> str:
    """Serialise a result, tagging which backend answered.

    The ``mode`` field is not decoration. An agent that cannot tell demo data
    from a live tenant will happily report fictional licence counts as fact,
    and so will the person reading its answer.
    """
    return json.dumps({"mode": _mode, **payload}, indent=2, ensure_ascii=False, default=str)


def _render_error(exc: GraphError) -> str:
    """Return the failure as data rather than raising.

    A tool that raises hands the agent a stack trace to reason about. A tool
    that returns the next step hands it something to do — which is why
    ``whatToDo`` is a field and not a log line.
    """
    return json.dumps(
        {
            "mode": _mode,
            "error": str(exc).split("\n\n")[0],
            "status": exc.status,
            "whatToDo": exc.remedy or "No further guidance available.",
        },
        indent=2,
        ensure_ascii=False,
    )


async def _run(tool_name: str, arguments: dict[str, Any], coro) -> str:
    """Run one tool call, then record it.

    Every tool goes through here so the trail cannot be forgotten on a new one:
    adding a tool without an audit line would mean not calling the only
    function that produces a result.
    """
    started = time.perf_counter()

    def elapsed_ms() -> int:
        return int((time.perf_counter() - started) * 1000)

    try:
        payload = await coro
    except GraphError as exc:
        _trail.record(
            tool=tool_name,
            arguments=arguments,
            mode=_mode,
            duration_ms=elapsed_ms(),
            outcome="error",
            error=str(exc).split("\n\n")[0],
        )
        return _render_error(exc)

    _trail.record(
        tool=tool_name,
        arguments=arguments,
        mode=_mode,
        duration_ms=elapsed_ms(),
        outcome="ok",
        summary=summarise(payload),
    )
    return _render(payload)


def _read_only(title: str) -> ToolAnnotations:
    """Annotations shared by every v0.1 tool.

    ``open_world_hint`` is true because the answers come from a tenant that
    changes underneath us: the same call tomorrow can legitimately differ.
    """
    return ToolAnnotations(
        title=title,
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )


@mcp.tool(name="entra_list_users", annotations=_read_only("List tenant users"))
async def entra_list_users(
    department: Annotated[
        str | None,
        Field(
            description="Only accounts in this department, matched exactly "
            "(e.g. 'Finance', 'Engineering')."
        ),
    ] = None,
    enabled_only: Annotated[
        bool,
        Field(
            description="Exclude disabled accounts. Leave false when auditing licence "
            "waste — disabled accounts are the ones most likely to be holding one."
        ),
    ] = False,
    limit: Annotated[int, Field(description="Maximum accounts to return.", ge=1, le=200)] = 50,
    offset: Annotated[
        int, Field(description="Accounts to skip, for paging through a large tenant.", ge=0)
    ] = 0,
) -> str:
    """List accounts in the Microsoft 365 tenant with the licences each one holds.

    Use this to answer "who works here", "who is in Finance", or as the first
    step before looking at a specific person. Results are paged: check
    `has_more` and raise `offset` to continue.

    Requires the Graph application permission User.Read.All.
    """
    args = {
        "department": department,
        "enabled_only": enabled_only,
        "limit": limit,
        "offset": offset,
    }
    return await _run(
        "entra_list_users",
        args,
        tools.list_users(
            _graph(),
            department=department,
            enabled_only=enabled_only,
            limit=limit,
            offset=offset,
        ),
    )


@mcp.tool(name="entra_get_user", annotations=_read_only("Get one user"))
async def entra_get_user(
    user: Annotated[
        str,
        Field(
            description="User principal name (adele.vance@contoso.com) or object id.",
            min_length=1,
            max_length=200,
        ),
    ],
) -> str:
    """Get one account's profile, manager, group memberships and licences.

    Use after entra_list_users when a question is about a specific person.

    Requires User.Read.All and Directory.Read.All.
    """
    return await _run("entra_get_user", {"user": user}, tools.get_user(_graph(), user))


@mcp.tool(
    name="entra_get_license_usage",
    annotations=_read_only("Licence seats bought vs assigned"),
)
async def entra_get_license_usage() -> str:
    """Show, per licence SKU, how many seats were purchased and how many are assigned.

    `unassigned` seats are paid for and held by nobody — the cheapest saving in
    any tenant, since reclaiming them affects no user. For seats assigned to
    people who never use them, call entra_find_stale_accounts instead.

    Requires Organization.Read.All.
    """
    return await _run("entra_get_license_usage", {}, tools.get_license_usage(_graph()))


@mcp.tool(
    name="entra_find_stale_accounts",
    annotations=_read_only("Find idle accounts holding licences"),
)
async def entra_find_stale_accounts(
    days: Annotated[
        int,
        Field(
            description="Minimum days since the last successful sign-in for an account "
            "to count as stale.",
            ge=1,
            le=3650,
        ),
    ] = 90,
    licensed_only: Annotated[
        bool,
        Field(
            description="Only accounts holding at least one licence. True answers 'what "
            "are we paying for'; false answers 'what should be cleaned up'."
        ),
    ] = True,
    include_never_signed_in: Annotated[
        bool,
        Field(
            description="Include accounts with no recorded sign-in. Turn off to filter "
            "out service accounts, which never sign in interactively."
        ),
    ] = True,
) -> str:
    """Find accounts that have not signed in recently and the licences they hold.

    Answers "which licences are we paying for that nobody uses?". Joins the
    user list, sign-in activity and the licence SKUs, and reports how many
    seats could be reclaimed, broken down by product. Disabled accounts that
    still hold a licence are listed first — they are pure waste.

    Requires User.Read.All and AuditLog.Read.All. Sign-in activity also needs
    Microsoft Entra ID P1 or higher on the tenant; without it, Graph does not
    expose this data at all and the tool will say so.
    """
    args = {
        "days": days,
        "licensed_only": licensed_only,
        "include_never_signed_in": include_never_signed_in,
    }
    return await _run(
        "entra_find_stale_accounts",
        args,
        tools.find_stale_accounts(
            _graph(),
            days=days,
            licensed_only=licensed_only,
            include_never_signed_in=include_never_signed_in,
        ),
    )


__all__ = ["configure", "mcp", "trail"]

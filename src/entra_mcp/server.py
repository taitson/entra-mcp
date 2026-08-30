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
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from . import tools
from .graph import GraphClient, GraphError

mcp = MCPServer("entra_mcp", version="0.1.0")

#: Set once at startup by ``configure()``. Module-level because the tool
#: functions are registered at import time and have nowhere else to reach.
_client: GraphClient | None = None
_mode: str = "demo"


def configure(client: GraphClient, mode: str) -> None:
    global _client, _mode
    _client, _mode = client, mode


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
    try:
        return _render(
            await tools.list_users(
                _graph(),
                department=department,
                enabled_only=enabled_only,
                limit=limit,
                offset=offset,
            )
        )
    except GraphError as exc:
        return _render_error(exc)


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
    try:
        return _render(await tools.get_user(_graph(), user))
    except GraphError as exc:
        return _render_error(exc)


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
    try:
        return _render(await tools.get_license_usage(_graph()))
    except GraphError as exc:
        return _render_error(exc)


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
    try:
        return _render(
            await tools.find_stale_accounts(
                _graph(),
                days=days,
                licensed_only=licensed_only,
                include_never_signed_in=include_never_signed_in,
            )
        )
    except GraphError as exc:
        return _render_error(exc)


__all__ = ["configure", "mcp"]

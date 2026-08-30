"""Microsoft Graph permission scopes, declared per tool.

This is the spine of the project. Every tool states the Graph application
permissions it needs, right next to its implementation, and nothing else in the
codebase is allowed to know that mapping.

Why it matters: the usual advice for an MCP server over Microsoft 365 is to
register an app with ``Directory.ReadWrite.All`` and move on. That hands an
agent the ability to delete your tenant so that it can list users. Here the
permission is part of the tool's definition, which makes two things possible:

* ``entra-mcp scopes`` prints exactly what the enabled tools require, so the
  app registration can be built to fit instead of guessed at.
* The startup audit (v0.2) decodes the access token, reads the ``roles`` claim
  — the permissions actually granted — and refuses to start when the app holds
  more than the enabled tools need.

A scope that no enabled tool declares is not a convenience. It is standing
authority that nothing in the running process will ever use, and that an
attacker who reaches the credential inherits in full.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolScopes:
    """The Graph application permissions one tool requires."""

    tool: str
    scopes: frozenset[str]
    #: Read tools are safe by default. Write tools stay disabled unless the
    #: operator opts in explicitly, one at a time (v1.0).
    writes: bool = False
    #: Human-readable reason, printed by ``entra-mcp scopes``. Being able to say
    #: *why* a permission is needed is what turns a permission list into a
    #: review someone can actually sign off on.
    because: str = ""


#: Every tool in the server. Registration is explicit rather than discovered by
#: introspection: a permission requirement that can appear without someone
#: typing it here would defeat the point.
REGISTRY: dict[str, ToolScopes] = {}


def declare(
    tool: str,
    scopes: set[str],
    *,
    writes: bool = False,
    because: str = "",
) -> ToolScopes:
    """Register a tool's permission requirement. Called at import time."""
    if tool in REGISTRY:
        raise ValueError(f"tool declared twice: {tool}")
    entry = ToolScopes(tool=tool, scopes=frozenset(scopes), writes=writes, because=because)
    REGISTRY[tool] = entry
    return entry


def required_scopes(tools: list[str] | None = None) -> set[str]:
    """The union of scopes needed by the given tools (default: all registered)."""
    names = tools if tools is not None else list(REGISTRY)
    missing = [n for n in names if n not in REGISTRY]
    if missing:
        raise KeyError(f"unknown tool(s): {', '.join(sorted(missing))}")
    out: set[str] = set()
    for name in names:
        out |= REGISTRY[name].scopes
    return out


def excess_scopes(granted: set[str], tools: list[str] | None = None) -> set[str]:
    """Permissions the app holds that no enabled tool asks for.

    This is the number the startup audit acts on. Empty set means the
    credential is exactly as powerful as the running server needs, and not one
    permission more.
    """
    return set(granted) - required_scopes(tools)


def missing_scopes(granted: set[str], tools: list[str] | None = None) -> set[str]:
    """Permissions the enabled tools need that the app does not have.

    Reported separately from excess because the fix is the opposite: grant
    these, remove those.
    """
    return required_scopes(tools) - set(granted)


# ---------------------------------------------------------------------------
# The v0.1 tools.
# ---------------------------------------------------------------------------

LIST_USERS = declare(
    "entra_list_users",
    {"User.Read.All"},
    because="Reads the user list and the licences assigned to each account.",
)

GET_USER = declare(
    "entra_get_user",
    {"User.Read.All", "Directory.Read.All"},
    because=(
        "Reads one account's profile and licences (User.Read.All), plus its "
        "manager and group memberships (Directory.Read.All)."
    ),
)

GET_LICENSE_USAGE = declare(
    "entra_get_license_usage",
    {"Organization.Read.All"},
    because="Reads the subscribed SKUs: how many seats were bought and how many are consumed.",
)

FIND_STALE_ACCOUNTS = declare(
    "entra_find_stale_accounts",
    {"User.Read.All", "AuditLog.Read.All"},
    because=(
        "Cross-references the user list with sign-in activity. AuditLog.Read.All "
        "requires Microsoft Entra ID P1 or higher on the tenant."
    ),
)

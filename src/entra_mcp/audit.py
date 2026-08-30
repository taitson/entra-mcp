"""Startup privilege audit: does the credential match what the tools need?

The idea the project exists for. ``scopes.py`` says what each tool requires;
this module reads what the app registration actually holds and compares the two.

WHERE THE GRANTED PERMISSIONS COME FROM

An app-only access token carries a ``roles`` claim listing the application
permissions that were granted and admin-consented. It is the authoritative
answer to "what can this credential do", and it is sitting in a token the
server already fetched to do its job.

ON NOT VERIFYING THE SIGNATURE

``decode_roles`` reads the JWT payload without checking the signature, which
would be a serious mistake in almost any other context. It is safe here for a
specific reason: this is *our own* token, received seconds ago over TLS
directly from ``login.microsoftonline.com``, and we are reading it to warn
ourselves about our own configuration. No authorisation decision is made from
it — the audit's only power is to refuse to start. An attacker able to forge
this token already holds the credential, and the worst they achieve by lying
in the ``roles`` claim is silencing a warning meant for the operator.

Verifying it properly would mean fetching Microsoft's signing keys, tracking
their rotation and adding a JWT library — real cost, for a check whose failure
mode is "the warning does not appear".
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass

from .scopes import REGISTRY, excess_scopes, missing_scopes, required_scopes


class TokenUnreadable(RuntimeError):
    """The access token was not a JWT we could read the claims from."""


def decode_roles(token: str) -> set[str]:
    """Pull the ``roles`` claim out of an app-only access token.

    Raises ``TokenUnreadable`` rather than returning an empty set on a malformed
    token: "no permissions granted" and "could not read the token" lead to
    opposite actions, and collapsing them would make the audit report a
    configuration disaster every time the token format surprised us.
    """
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenUnreadable(f"expected a 3-part JWT, got {len(parts)} part(s)")

    payload = parts[1]
    # JWTs use base64url without padding; b64decode insists on it.
    payload += "=" * (-len(payload) % 4)

    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TokenUnreadable(f"could not decode the token payload: {exc}") from exc

    roles = claims.get("roles", [])
    if not isinstance(roles, list):
        raise TokenUnreadable("the 'roles' claim was not a list")

    return {str(r) for r in roles}


@dataclass(frozen=True)
class PrivilegeReport:
    """What the credential holds, against what the enabled tools need."""

    granted: frozenset[str]
    required: frozenset[str]
    excess: frozenset[str]
    missing: frozenset[str]
    tools: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """True when the credential is exactly as powerful as the server needs."""
        return not self.excess and not self.missing

    @property
    def usable(self) -> bool:
        """True when the tools can actually run.

        Separate from ``ok`` because excess permission is a governance problem
        while missing permission is a broken server. The first is worth
        refusing over; the second cannot be waived at all.
        """
        return not self.missing


def audit_privileges(granted: set[str], tools: list[str] | None = None) -> PrivilegeReport:
    names = tuple(sorted(tools if tools is not None else REGISTRY))
    return PrivilegeReport(
        granted=frozenset(granted),
        required=frozenset(required_scopes(list(names))),
        excess=frozenset(excess_scopes(granted, list(names))),
        missing=frozenset(missing_scopes(granted, list(names))),
        tools=names,
    )


def format_report(report: PrivilegeReport, *, allow_excess: bool = False) -> str:
    """Render the audit for a terminal.

    Written to be actionable rather than complete: it names the permission and
    what to do about it, because an operator reading "policy violation" learns
    nothing and an operator reading the permission name fixes it in a minute.
    """
    lines: list[str] = []
    write_tools = sum(1 for name in report.tools if REGISTRY[name].writes)
    tier = "read-only" if write_tools == 0 else f"{write_tools} write tool(s) enabled"
    lines.append(f"  ✓ {len(report.tools)} tools enabled ({tier})")
    lines.append(f"  ✓ scopes required: {', '.join(sorted(report.required))}")
    lines.append("")

    if report.missing:
        lines.append(
            f"  ✗ MISSING: the app lacks {len(report.missing)} permission(s) the tools need"
        )
        for scope in sorted(report.missing):
            lines.append(f"      · {scope}")
        lines.append("")
        lines.append("  Add them to the app registration as Application permissions,")
        lines.append("  then click Grant admin consent. The server cannot work without them.")
        return "\n".join(lines)

    if report.excess:
        verb = "WARNING" if allow_excess else "REFUSED"
        lines.append(
            f"  ✗ {verb}: the app holds {len(report.excess)} permission(s) "
            "beyond what these tools use"
        )
        for scope in sorted(report.excess):
            lines.append(f"      · {scope}  (no enabled tool requires it)")
        lines.append("")
        if allow_excess:
            lines.append("  Starting anyway because --allow-excess was passed.")
        else:
            lines.append("  Remove them from the app registration, or pass --allow-excess")
            lines.append("  to start regardless (the permission stays granted either way).")
        return "\n".join(lines)

    lines.append("  ✓ the credential holds exactly these permissions and no others")
    return "\n".join(lines)

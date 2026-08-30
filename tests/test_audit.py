"""The startup privilege audit — the idea the project exists for."""

from __future__ import annotations

import base64
import json

import pytest

from entra_mcp.audit import (
    TokenUnreadable,
    audit_privileges,
    decode_roles,
    format_report,
)
from entra_mcp.scopes import required_scopes

EXACT = sorted(required_scopes())


def token_with(roles, *, claims_extra: dict | None = None) -> str:
    """A JWT-shaped string carrying a roles claim. Signature is not real."""
    payload = {"roles": roles, "aud": "https://graph.microsoft.com", **(claims_extra or {})}
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"header.{encoded}.signature"


# ---------------------------------------------------------------------------
# Reading the token
# ---------------------------------------------------------------------------


def test_reads_the_roles_claim():
    assert decode_roles(token_with(EXACT)) == set(EXACT)


def test_handles_base64_padding():
    """base64url in a JWT drops padding; b64decode insists on it. Roles of
    different lengths land on all four padding cases."""
    for count in range(1, 5):
        roles = [f"Scope{i}.Read.All" for i in range(count)]
        assert decode_roles(token_with(roles)) == set(roles)


def test_an_app_with_no_permissions_reads_as_empty_not_broken():
    assert decode_roles(token_with([])) == set()


def test_a_token_that_is_not_a_jwt_is_an_error_not_an_empty_set():
    """'No permissions granted' and 'could not read the token' lead to opposite
    actions. Collapsing them would report a configuration disaster every time
    the token format surprised us."""
    with pytest.raises(TokenUnreadable):
        decode_roles("not-a-jwt")
    with pytest.raises(TokenUnreadable):
        decode_roles("only.two")


def test_undecodable_payload_is_an_error():
    with pytest.raises(TokenUnreadable):
        decode_roles("header.!!!not-base64!!!.signature")


def test_roles_claim_of_the_wrong_shape_is_an_error():
    encoded = base64.urlsafe_b64encode(json.dumps({"roles": "User.Read.All"}).encode())
    with pytest.raises(TokenUnreadable):
        decode_roles(f"header.{encoded.decode().rstrip('=')}.sig")


# ---------------------------------------------------------------------------
# The verdict
# ---------------------------------------------------------------------------


def test_a_credential_that_fits_exactly_is_ok():
    report = audit_privileges(set(EXACT))
    assert report.ok
    assert report.usable
    assert not report.excess and not report.missing


def test_the_directory_readwrite_all_case_is_refused():
    """The scenario the project exists for: the permission every tutorial tells
    you to grant, which lets the agent delete the tenant so it can list users."""
    report = audit_privileges(set(EXACT) | {"Directory.ReadWrite.All"})
    assert not report.ok
    assert report.excess == {"Directory.ReadWrite.All"}
    # Still usable: over-permissioned is a governance problem, not a broken server.
    assert report.usable


def test_a_missing_permission_makes_the_server_unusable():
    report = audit_privileges(set(EXACT) - {"AuditLog.Read.All"})
    assert not report.ok
    assert not report.usable
    assert report.missing == {"AuditLog.Read.All"}


def test_excess_and_missing_are_reported_independently():
    granted = (set(EXACT) - {"User.Read.All"}) | {"Mail.Send"}
    report = audit_privileges(granted)
    assert report.missing == {"User.Read.All"}
    assert report.excess == {"Mail.Send"}


def test_enabling_fewer_tools_lowers_the_permission_needed():
    """Otherwise the declaration is decoration: switching a tool off has to
    shrink the credential the server will accept."""
    report = audit_privileges({"Organization.Read.All"}, tools=["entra_get_license_usage"])
    assert report.ok


def test_the_same_credential_can_be_fine_for_a_subset_and_excessive_for_it():
    granted = set(EXACT)
    assert audit_privileges(granted).ok
    narrowed = audit_privileges(granted, tools=["entra_get_license_usage"])
    assert not narrowed.ok
    assert "User.Read.All" in narrowed.excess


# ---------------------------------------------------------------------------
# What the operator reads
# ---------------------------------------------------------------------------


def test_the_refusal_names_the_permission_and_what_to_do():
    """An operator reading 'policy violation' learns nothing; one reading the
    permission name fixes it in the portal in a minute."""
    report = audit_privileges(set(EXACT) | {"Directory.ReadWrite.All", "Mail.Send"})
    text = format_report(report)
    assert "REFUSED" in text
    assert "Directory.ReadWrite.All" in text
    assert "Mail.Send" in text
    assert "Remove them from the app registration" in text
    assert "--allow-excess" in text


def test_allow_excess_downgrades_the_refusal_to_a_warning():
    report = audit_privileges(set(EXACT) | {"Mail.Send"})
    text = format_report(report, allow_excess=True)
    assert "WARNING" in text
    assert "REFUSED" not in text
    assert "Starting anyway" in text


def test_a_missing_permission_is_never_waivable_by_allow_excess():
    """--allow-excess forgives too much authority. It cannot forgive too little,
    because the tools simply will not work."""
    report = audit_privileges(set(EXACT) - {"User.Read.All"})
    for text in (format_report(report), format_report(report, allow_excess=True)):
        assert "MISSING" in text
        assert "User.Read.All" in text
        assert "Starting anyway" not in text


def test_a_clean_credential_says_so_plainly():
    text = format_report(audit_privileges(set(EXACT)))
    assert "exactly these permissions and no others" in text
    assert "REFUSED" not in text and "MISSING" not in text


def test_the_report_states_the_tier_so_write_access_is_never_a_surprise():
    text = format_report(audit_privileges(set(EXACT)))
    assert "read-only" in text

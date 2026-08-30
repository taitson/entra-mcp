"""Tool logic, exercised against the fixture tenant.

The whole suite runs offline: no tenant, no credentials, no network. That is
the point of the fixture backend, and it is what lets these tests run in CI on
every push.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from entra_mcp import tools
from entra_mcp.graph import FixtureGraph, GraphError
from entra_mcp.scopes import REGISTRY, excess_scopes, missing_scopes, required_scopes


@pytest.fixture
def graph() -> FixtureGraph:
    return FixtureGraph()


# ---------------------------------------------------------------------------
# list_users
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lists_the_whole_tenant(graph):
    result = await tools.list_users(graph, limit=200)
    assert result["total"] == 25
    assert result["returned"] == 25
    assert result["has_more"] is False


@pytest.mark.asyncio
async def test_users_come_back_sorted_by_name(graph):
    names = [u["displayName"] for u in (await tools.list_users(graph, limit=200))["users"]]
    assert names == sorted(names, key=str.lower)


@pytest.mark.asyncio
async def test_department_filter_is_exact_and_case_insensitive(graph):
    lower = await tools.list_users(graph, department="engineering", limit=200)
    upper = await tools.list_users(graph, department="ENGINEERING", limit=200)
    assert lower["total"] == upper["total"] == 5
    assert {u["department"] for u in lower["users"]} == {"Engineering"}


@pytest.mark.asyncio
async def test_unknown_department_returns_empty_not_error(graph):
    result = await tools.list_users(graph, department="Atlantis")
    assert result["total"] == 0
    assert result["users"] == []


@pytest.mark.asyncio
async def test_enabled_only_drops_the_two_disabled_accounts(graph):
    everyone = await tools.list_users(graph, limit=200)
    enabled = await tools.list_users(graph, enabled_only=True, limit=200)
    assert everyone["total"] - enabled["total"] == 2


@pytest.mark.asyncio
async def test_paging_walks_the_tenant_without_gaps_or_repeats(graph):
    seen: list[str] = []
    offset = 0
    while True:
        page = await tools.list_users(graph, limit=10, offset=offset)
        seen.extend(u["id"] for u in page["users"])
        if not page["has_more"]:
            break
        offset += 10
    assert len(seen) == 25
    assert len(set(seen)) == 25


@pytest.mark.asyncio
async def test_limit_is_capped_so_one_call_cannot_dump_the_tenant(graph):
    page = await tools.list_users(graph, limit=10_000)
    assert page["returned"] <= tools.MAX_PAGE


@pytest.mark.asyncio
async def test_licences_are_shown_by_name_not_guid(graph):
    users = (await tools.list_users(graph, limit=200))["users"]
    adele = next(u for u in users if u["userPrincipalName"] == "adele.vance@contoso.com")
    assert "Microsoft 365 E5" in adele["licenses"]
    assert not any(lic.count("-") == 4 for lic in adele["licenses"]), "a GUID leaked through"


# ---------------------------------------------------------------------------
# get_user
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_user_by_upn_and_by_id_agree(graph):
    by_upn = await tools.get_user(graph, "adele.vance@contoso.com")
    by_id = await tools.get_user(graph, by_upn["id"])
    assert by_upn == by_id


@pytest.mark.asyncio
async def test_get_user_is_case_insensitive(graph):
    assert (await tools.get_user(graph, "ADELE.VANCE@CONTOSO.COM"))["displayName"] == "Adele Vance"


@pytest.mark.asyncio
async def test_get_user_returns_manager_and_groups(graph):
    user = await tools.get_user(graph, "pradeep.gupta@contoso.com")
    assert user["manager"] == "Diego Siciliani"
    assert "Engineering" in user["groups"]


@pytest.mark.asyncio
async def test_unknown_user_raises_with_a_next_step(graph):
    with pytest.raises(GraphError) as caught:
        await tools.get_user(graph, "nobody@contoso.com")
    assert caught.value.status == 404
    # An error that only says "not found" sends the agent round the same loop.
    assert "entra_list_users" in caught.value.remedy


@pytest.mark.asyncio
async def test_service_account_reports_no_sign_in_rather_than_a_wrong_date(graph):
    svc = await tools.get_user(graph, "svc-backupagent@contoso.com")
    assert svc["lastSignIn"] is None
    assert svc["daysSinceSignIn"] is None


# ---------------------------------------------------------------------------
# get_license_usage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_licence_totals_add_up(graph):
    usage = await tools.get_license_usage(graph)
    assert usage["totalPurchased"] == sum(s["purchased"] for s in usage["skus"])
    assert usage["totalUnassigned"] == sum(s["unassigned"] for s in usage["skus"])


@pytest.mark.asyncio
async def test_unassigned_never_goes_negative(graph):
    usage = await tools.get_license_usage(graph)
    assert all(s["unassigned"] >= 0 for s in usage["skus"])


@pytest.mark.asyncio
async def test_biggest_waste_is_listed_first(graph):
    skus = (await tools.get_license_usage(graph))["skus"]
    assert [s["unassigned"] for s in skus] == sorted(
        (s["unassigned"] for s in skus), reverse=True
    )


# ---------------------------------------------------------------------------
# find_stale_accounts — the tool the project exists for
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ninety_day_threshold_finds_the_expected_accounts(graph):
    result = await tools.find_stale_accounts(graph, days=90)
    found = {a["userPrincipalName"] for a in result["accounts"]}
    assert found == {
        "irvin.sayers@contoso.com",       # 118 days
        "lee.gu@contoso.com",             # 204 days
        "alland.deyoung@contoso.com",     # 156 days
        "cameron.white@contoso.com",      # disabled, 287 days
        "bianca.pisani@contoso.com",      # disabled, 341 days
        "svc-backupagent@contoso.com",    # never signed in
    }


@pytest.mark.asyncio
async def test_disabled_accounts_holding_licences_are_counted_and_ranked_first(graph):
    result = await tools.find_stale_accounts(graph, days=90)
    assert result["disabledButLicensed"] == 2
    assert result["accounts"][0]["enabled"] is False
    assert result["accounts"][1]["enabled"] is False


@pytest.mark.asyncio
async def test_reclaimable_seats_match_the_licences_actually_held(graph):
    result = await tools.find_stale_accounts(graph, days=90)
    from_accounts = sum(len(a["licenses"]) for a in result["accounts"])
    assert result["reclaimableSeats"] == from_accounts
    assert result["reclaimableSeats"] == sum(s["seats"] for s in result["reclaimableBySku"])


@pytest.mark.asyncio
async def test_service_accounts_can_be_excluded(graph):
    with_svc = await tools.find_stale_accounts(graph, days=90, include_never_signed_in=True)
    without = await tools.find_stale_accounts(graph, days=90, include_never_signed_in=False)
    assert with_svc["accountsFound"] - without["accountsFound"] == 1
    assert all(a["daysSinceSignIn"] is not None for a in without["accounts"])


@pytest.mark.asyncio
async def test_raising_the_threshold_never_grows_the_result(graph):
    counts = [
        (await tools.find_stale_accounts(graph, days=d))["accountsFound"]
        for d in (30, 90, 150, 300, 3000)
    ]
    assert counts == sorted(counts, reverse=True)


@pytest.mark.asyncio
async def test_licensed_only_false_widens_the_search(graph):
    strict = await tools.find_stale_accounts(graph, days=90, licensed_only=True)
    loose = await tools.find_stale_accounts(graph, days=90, licensed_only=False)
    assert loose["accountsFound"] >= strict["accountsFound"]


@pytest.mark.asyncio
async def test_zero_days_is_rejected(graph):
    with pytest.raises(ValueError):
        await tools.find_stale_accounts(graph, days=0)


@pytest.mark.asyncio
async def test_fixture_dates_are_relative_so_the_demo_does_not_rot(graph):
    """A fixture with absolute dates starts lying the week after it is written.

    Every account would drift past the threshold until the demo that showed six
    idle licences showed twenty-five.
    """
    sign_ins = await graph.last_sign_ins()
    recent = [v for v in sign_ins.values() if v is not None]
    newest = max(datetime.fromisoformat(v) for v in recent)
    assert datetime.now(UTC) - newest < timedelta(days=2)


# ---------------------------------------------------------------------------
# Scope declarations
# ---------------------------------------------------------------------------


def test_every_tool_declares_at_least_one_scope():
    assert REGISTRY
    assert all(entry.scopes for entry in REGISTRY.values())


def test_v01_tools_are_all_read_only():
    assert not any(entry.writes for entry in REGISTRY.values())


def test_required_scopes_is_the_union_of_the_declarations():
    assert required_scopes() == {
        "User.Read.All",
        "Directory.Read.All",
        "Organization.Read.All",
        "AuditLog.Read.All",
    }


def test_excess_permission_is_detected():
    """The check the v0.2 startup audit is built on."""
    granted = required_scopes() | {"Directory.ReadWrite.All", "Mail.Send"}
    assert excess_scopes(granted) == {"Directory.ReadWrite.All", "Mail.Send"}
    assert missing_scopes(granted) == set()


def test_a_credential_that_fits_exactly_reports_nothing_to_fix():
    granted = required_scopes()
    assert excess_scopes(granted) == set()
    assert missing_scopes(granted) == set()


def test_missing_permission_is_detected_separately_from_excess():
    granted = required_scopes() - {"AuditLog.Read.All"}
    assert missing_scopes(granted) == {"AuditLog.Read.All"}
    assert excess_scopes(granted) == set()


def test_scopes_for_a_subset_of_tools_are_smaller():
    """Disabling a tool must lower the permission the app needs, or the
    declaration is decoration rather than a control."""
    subset = required_scopes(["entra_get_license_usage"])
    assert subset == {"Organization.Read.All"}
    assert subset < required_scopes()


def test_unknown_tool_name_is_an_error_not_a_silent_empty_set():
    with pytest.raises(KeyError):
        required_scopes(["entra_delete_everything"])


# ---------------------------------------------------------------------------
# Fixture integrity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_assigned_licence_exists_as_a_purchased_sku(graph):
    sku_ids = {s["skuId"] for s in await graph.subscribed_skus()}
    for user in await graph.users():
        for lic in user["assignedLicenses"]:
            assert lic["skuId"] in sku_ids, f"{user['displayName']} holds an unknown SKU"


@pytest.mark.asyncio
async def test_consumed_units_match_the_assignments_in_the_fixture(graph):
    """Otherwise the demo contradicts itself: the licence report and the stale
    account report would disagree about the same tenant."""
    counted: dict[str, int] = {}
    for user in await graph.users():
        for lic in user["assignedLicenses"]:
            counted[lic["skuId"]] = counted.get(lic["skuId"], 0) + 1

    for sku in await graph.subscribed_skus():
        assert counted.get(sku["skuId"], 0) == sku["consumedUnits"], sku["skuPartNumber"]


@pytest.mark.asyncio
async def test_no_sku_is_oversubscribed(graph):
    for sku in await graph.subscribed_skus():
        assert sku["consumedUnits"] <= sku["prepaidUnits"]["enabled"], sku["skuPartNumber"]


@pytest.mark.asyncio
async def test_fixture_serialises_cleanly_for_the_mcp_layer(graph):
    """Every tool result crosses the wire as JSON; a stray object would fail there."""
    for payload in (
        await tools.list_users(graph, limit=200),
        await tools.get_user(graph, "adele.vance@contoso.com"),
        await tools.get_license_usage(graph),
        await tools.find_stale_accounts(graph, days=90),
    ):
        json.dumps(payload, default=str)

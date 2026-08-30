"""Tool logic, independent of MCP.

Every function here takes a ``GraphClient`` and returns plain data. Nothing
imports the MCP SDK, which is what lets the whole test suite run without a
server, a transport, or a tenant.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .graph import GraphClient, GraphError

#: How many accounts one ``entra_list_users`` call may return. A tool that can
#: dump 200k users into a context window is a tool that will.
MAX_PAGE = 200


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _days_since(value: str | None, now: datetime) -> int | None:
    parsed = _parse_iso(value)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0, (now - parsed).days)


def _sku_index(skus: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {s["skuId"]: s for s in skus}


def _sku_label(sku: dict[str, Any] | None, sku_id: str) -> str:
    """Prefer the friendly name, fall back to the part number, then the GUID.

    ``displayName`` is not a field live Graph returns on /subscribedSkus — only
    ``skuPartNumber`` — so real tenants land on the middle branch. Keeping the
    fallback chain means the same code serves both modes without the fixture
    quietly looking better than production.
    """
    if not sku:
        return sku_id
    return sku.get("displayName") or sku.get("skuPartNumber") or sku_id


async def list_users(
    client: GraphClient,
    *,
    department: str | None = None,
    enabled_only: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Accounts in the tenant, with the licences each one holds."""
    users = await client.users()
    skus = _sku_index(await client.subscribed_skus())

    if department:
        needle = department.strip().lower()
        users = [u for u in users if (u.get("department") or "").lower() == needle]
    if enabled_only:
        users = [u for u in users if u.get("accountEnabled", True)]

    users.sort(key=lambda u: (u.get("displayName") or "").lower())
    total = len(users)
    window = users[offset : offset + min(limit, MAX_PAGE)]

    return {
        "total": total,
        "returned": len(window),
        "offset": offset,
        "has_more": offset + len(window) < total,
        "users": [
            {
                "id": u["id"],
                "displayName": u.get("displayName"),
                "userPrincipalName": u.get("userPrincipalName"),
                "department": u.get("department"),
                "jobTitle": u.get("jobTitle"),
                "enabled": u.get("accountEnabled", True),
                "licenses": [
                    _sku_label(skus.get(lic["skuId"]), lic["skuId"])
                    for lic in u.get("assignedLicenses", [])
                ],
            }
            for u in window
        ],
    }


async def get_user(client: GraphClient, user: str) -> dict[str, Any]:
    """One account: profile, manager, groups and licences."""
    detail = await client.user_detail(user)
    skus = _sku_index(await client.subscribed_skus())

    sku_ids: list[str] = [
        lic["skuId"] for lic in detail.get("assignedLicenses", [])
    ] or list(detail.get("skuIds", []))

    last_sign_in = detail.get("lastSignIn") or (
        detail.get("signInActivity") or {}
    ).get("lastSuccessfulSignInDateTime")

    return {
        "id": detail.get("id"),
        "displayName": detail.get("displayName"),
        "userPrincipalName": detail.get("userPrincipalName"),
        "department": detail.get("department"),
        "jobTitle": detail.get("jobTitle"),
        "enabled": detail.get("accountEnabled", True),
        "manager": detail.get("manager"),
        "groups": detail.get("groups", []),
        "licenses": [_sku_label(skus.get(s), s) for s in sku_ids],
        "lastSignIn": last_sign_in,
        "daysSinceSignIn": _days_since(last_sign_in, datetime.now(UTC)),
    }


async def get_license_usage(client: GraphClient) -> dict[str, Any]:
    """Seats bought versus seats assigned, per SKU.

    ``unassigned`` is the cheapest saving in any tenant: seats already paid for
    that nobody holds. It needs no investigation and no conversation with a
    manager — it is money already on the table.
    """
    skus = await client.subscribed_skus()

    rows = []
    for sku in skus:
        purchased = int((sku.get("prepaidUnits") or {}).get("enabled", 0))
        consumed = int(sku.get("consumedUnits", 0))
        rows.append(
            {
                "skuId": sku["skuId"],
                "name": _sku_label(sku, sku["skuId"]),
                "partNumber": sku.get("skuPartNumber"),
                "purchased": purchased,
                "assigned": consumed,
                "unassigned": max(0, purchased - consumed),
            }
        )

    rows.sort(key=lambda r: r["unassigned"], reverse=True)
    return {
        "totalPurchased": sum(r["purchased"] for r in rows),
        "totalAssigned": sum(r["assigned"] for r in rows),
        "totalUnassigned": sum(r["unassigned"] for r in rows),
        "skus": rows,
    }


async def find_stale_accounts(
    client: GraphClient,
    *,
    days: int = 90,
    licensed_only: bool = True,
    include_never_signed_in: bool = True,
) -> dict[str, Any]:
    """Accounts idle for ``days`` or more, and the licences they are holding.

    This is the tool the project exists for. Answering it by hand means the
    user list, the sign-in logs and the SKU list, joined three ways — which is
    why nobody does it, and why licences quietly accumulate on people who left.

    ``include_never_signed_in`` defaults to true but is worth turning off on a
    first pass: service accounts legitimately never sign in interactively, and
    they will dominate the list otherwise.
    """
    if days < 1:
        raise ValueError("days must be at least 1")

    now = datetime.now(UTC)
    users = await client.users()
    sign_ins = await client.last_sign_ins()
    skus = _sku_index(await client.subscribed_skus())

    stale: list[dict[str, Any]] = []
    idle_by_sku: dict[str, int] = {}

    for user in users:
        licenses = [lic["skuId"] for lic in user.get("assignedLicenses", [])]
        if licensed_only and not licenses:
            continue

        last = sign_ins.get(user["id"])
        elapsed = _days_since(last, now)

        if elapsed is None:
            if not include_never_signed_in:
                continue
            reason = "never signed in"
        elif elapsed >= days:
            reason = f"idle for {elapsed} days"
        else:
            continue

        for sku_id in licenses:
            idle_by_sku[sku_id] = idle_by_sku.get(sku_id, 0) + 1

        stale.append(
            {
                "id": user["id"],
                "displayName": user.get("displayName"),
                "userPrincipalName": user.get("userPrincipalName"),
                "department": user.get("department"),
                "enabled": user.get("accountEnabled", True),
                "lastSignIn": last,
                "daysSinceSignIn": elapsed,
                "reason": reason,
                "licenses": [_sku_label(skus.get(s), s) for s in licenses],
            }
        )

    # Disabled accounts first, then longest idle. A disabled account still
    # holding a licence is the clearest waste there is: nobody can even use it.
    stale.sort(key=lambda r: (r["enabled"], -(r["daysSinceSignIn"] or 10**6)))

    reclaimable = [
        {
            "name": _sku_label(skus.get(sku_id), sku_id),
            "seats": count,
        }
        for sku_id, count in sorted(idle_by_sku.items(), key=lambda kv: -kv[1])
    ]

    return {
        "threshold_days": days,
        "accountsFound": len(stale),
        "disabledButLicensed": sum(1 for r in stale if not r["enabled"]),
        "reclaimableSeats": sum(idle_by_sku.values()),
        "reclaimableBySku": reclaimable,
        "accounts": stale,
    }


__all__ = [
    "GraphError",
    "find_stale_accounts",
    "get_license_usage",
    "get_user",
    "list_users",
]

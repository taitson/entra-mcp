"""Access to Microsoft Graph, behind one interface with two implementations.

``FixtureGraph`` serves a small fictional tenant from a JSON file. ``LiveGraph``
talks to the real Graph with client-credentials auth.

The split is not a testing convenience bolted on afterwards — it is the reason
anyone will try this server. Evaluating an MCP server that needs a tenant, an
app registration and admin consent before it prints anything costs an hour of
someone's afternoon, so they don't bother. ``--demo`` makes that thirty
seconds, and the recorded demo keeps working long after any trial expires.

It also keeps the test suite offline and free, which is what lets it run in CI.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import Any

import httpx

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
LOGIN_ROOT = "https://login.microsoftonline.com"

#: Graph paginates with @odata.nextLink. This bounds how far we follow it, so a
#: tenant with 200k accounts cannot turn one tool call into a ten-minute stall.
MAX_PAGES = 50


class GraphError(RuntimeError):
    """A Graph call failed in a way the caller should surface to the agent.

    Carries the guidance with it: an agent that reads "403 Forbidden" retries
    the same call, while one that reads which permission is missing can say so.
    """

    def __init__(self, message: str, *, status: int | None = None, remedy: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.remedy = remedy

    def __str__(self) -> str:
        base = super().__str__()
        return f"{base}\n\n{self.remedy}" if self.remedy else base


class GraphClient(ABC):
    """The slice of Microsoft Graph this server reads.

    Deliberately narrow. Every method here is a resource the tools compose from,
    not a mirror of the Graph API — a wrapper that exposes everything would push
    the work of knowing Graph onto the agent.
    """

    @abstractmethod
    async def users(self) -> list[dict[str, Any]]:
        """Enabled and disabled accounts, with their assigned licence SKU ids."""

    @abstractmethod
    async def subscribed_skus(self) -> list[dict[str, Any]]:
        """Licence SKUs the tenant has bought, with purchased and consumed counts."""

    @abstractmethod
    async def last_sign_ins(self) -> dict[str, str | None]:
        """Most recent successful interactive sign-in per user id, ISO-8601 or None."""

    @abstractmethod
    async def user_detail(self, user_id: str) -> dict[str, Any]:
        """One account, plus manager and group memberships."""

    async def aclose(self) -> None:  # noqa: B027 - optional hook, not every backend holds resources
        """Release any held resources. No-op unless the backend opened something."""
        return None


# ---------------------------------------------------------------------------
# Demo mode
# ---------------------------------------------------------------------------


class FixtureGraph(GraphClient):
    """A fictional 25-person tenant, served from ``fixtures/contoso.json``.

    Sign-in dates in the file are stored as *days ago* rather than absolute
    timestamps, and resolved against the current clock on load. A fixture with
    hard-coded dates starts lying the week after it is written: every account
    slowly becomes stale, and the demo that showed 6 idle licences shows 25.
    """

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self._data = data if data is not None else self._load_packaged()
        self._now = datetime.now(UTC)

    @staticmethod
    def _load_packaged() -> dict[str, Any]:
        text = resources.files("entra_mcp.fixtures").joinpath("contoso.json").read_text("utf-8")
        return json.loads(text)

    def _resolve_sign_in(self, days_ago: int | None) -> str | None:
        if days_ago is None:
            return None
        return (self._now - timedelta(days=days_ago)).isoformat(timespec="seconds")

    async def users(self) -> list[dict[str, Any]]:
        return [
            {
                "id": u["id"],
                "displayName": u["displayName"],
                "userPrincipalName": u["userPrincipalName"],
                "department": u.get("department"),
                "jobTitle": u.get("jobTitle"),
                "accountEnabled": u.get("accountEnabled", True),
                "assignedLicenses": [{"skuId": s} for s in u.get("skuIds", [])],
            }
            for u in self._data["users"]
        ]

    async def subscribed_skus(self) -> list[dict[str, Any]]:
        return [dict(s) for s in self._data["subscribedSkus"]]

    async def last_sign_ins(self) -> dict[str, str | None]:
        return {
            u["id"]: self._resolve_sign_in(u.get("lastSignInDaysAgo"))
            for u in self._data["users"]
        }

    async def user_detail(self, user_id: str) -> dict[str, Any]:
        key = user_id.strip().lower()
        for u in self._data["users"]:
            if key in (u["id"].lower(), u["userPrincipalName"].lower()):
                detail = dict(u)
                detail["lastSignIn"] = self._resolve_sign_in(u.get("lastSignInDaysAgo"))
                detail.pop("lastSignInDaysAgo", None)
                return detail
        raise GraphError(
            f"No account matches {user_id!r} in the demo tenant.",
            status=404,
            remedy="Call entra_list_users to see the 25 accounts this fixture contains.",
        )


# ---------------------------------------------------------------------------
# Live mode
# ---------------------------------------------------------------------------


class LiveGraph(GraphClient):
    """Microsoft Graph over client credentials (app-only auth).

    App-only rather than delegated because this is an administration surface:
    the questions it answers ("who has not signed in for 90 days?") span the
    whole tenant, which no single signed-in user can see.
    """

    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        *,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        missing = [
            name
            for name, value in (
                ("ENTRA_TENANT_ID", tenant_id),
                ("ENTRA_CLIENT_ID", client_id),
                ("ENTRA_CLIENT_SECRET", client_secret),
            )
            if not value
        ]
        if missing:
            raise GraphError(
                f"Live mode needs {', '.join(missing)}.",
                remedy="Copy .env.example to .env and fill it in, or run with --demo.",
            )

        self._tenant_id = tenant_id
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = http or httpx.AsyncClient(timeout=30.0)
        self._owns_http = http is None
        self._token: str | None = None
        self._token_expires = datetime.min.replace(tzinfo=UTC)

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def access_token(self) -> str:
        """A cached app-only token, refreshed a minute before it lapses."""
        if self._token and datetime.now(UTC) < self._token_expires:
            return self._token

        resp = await self._http.post(
            f"{LOGIN_ROOT}/{self._tenant_id}/oauth2/v2.0/token",
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
        )
        if resp.status_code != 200:
            raise GraphError(
                f"Could not get a token ({resp.status_code}): {resp.text[:300]}",
                status=resp.status_code,
                remedy=(
                    "Check ENTRA_TENANT_ID, ENTRA_CLIENT_ID and ENTRA_CLIENT_SECRET. "
                    "A secret that was rotated or expired fails here first."
                ),
            )

        payload = resp.json()
        self._token = payload["access_token"]
        self._token_expires = datetime.now(UTC) + timedelta(
            seconds=int(payload.get("expires_in", 3600)) - 60
        )
        return self._token

    async def _get_all(
        self, path: str, *, params: dict[str, str] | None = None
    ) -> list[dict[str, Any]]:
        """GET a Graph collection, following @odata.nextLink up to MAX_PAGES."""
        token = await self.access_token()
        headers = {"Authorization": f"Bearer {token}"}
        url: str | None = f"{GRAPH_ROOT}{path}"
        items: list[dict[str, Any]] = []
        pages = 0

        while url and pages < MAX_PAGES:
            resp = await self._http.get(url, headers=headers, params=params if pages == 0 else None)
            if resp.status_code == 403:
                raise GraphError(
                    f"Graph refused {path} (403).",
                    status=403,
                    remedy=(
                        "The app registration is missing an application permission, or "
                        "admin consent was never granted. Run `entra-mcp scopes` to see "
                        "exactly which permissions the enabled tools require."
                    ),
                )
            if resp.status_code != 200:
                raise GraphError(
                    f"Graph returned {resp.status_code} for {path}: {resp.text[:300]}",
                    status=resp.status_code,
                )

            body = resp.json()
            items.extend(body.get("value", []))
            url = body.get("@odata.nextLink")
            pages += 1

        return items

    async def users(self) -> list[dict[str, Any]]:
        return await self._get_all(
            "/users",
            params={
                "$select": (
                    "id,displayName,userPrincipalName,department,"
                    "jobTitle,accountEnabled,assignedLicenses"
                ),
                "$top": "999",
            },
        )

    async def subscribed_skus(self) -> list[dict[str, Any]]:
        return await self._get_all("/subscribedSkus")

    async def last_sign_ins(self) -> dict[str, str | None]:
        """Read ``signInActivity``, which is where the P1 requirement bites.

        Graph rejects ``$select=signInActivity`` on a tenant without Entra ID
        P1, and the raw error does not mention licensing at all. Naming it here
        saves the next person an afternoon.
        """
        try:
            rows = await self._get_all(
                "/users", params={"$select": "id,signInActivity", "$top": "999"}
            )
        except GraphError as exc:
            if exc.status in (400, 403):
                raise GraphError(
                    "Sign-in activity is unavailable on this tenant.",
                    status=exc.status,
                    remedy=(
                        "signInActivity requires Microsoft Entra ID P1 or higher, plus the "
                        "AuditLog.Read.All application permission with admin consent. "
                        "On a tenant without P1 this data does not exist at all — run with "
                        "--demo to see the tool working."
                    ),
                ) from exc
            raise

        return {
            row["id"]: (row.get("signInActivity") or {}).get(
                "lastSuccessfulSignInDateTime"
            )
            for row in rows
        }

    async def user_detail(self, user_id: str) -> dict[str, Any]:
        token = await self.access_token()
        headers = {"Authorization": f"Bearer {token}"}

        resp = await self._http.get(f"{GRAPH_ROOT}/users/{user_id}", headers=headers)
        if resp.status_code == 404:
            raise GraphError(
                f"No account matches {user_id!r}.",
                status=404,
                remedy="Pass the user principal name (someone@contoso.com) or the object id.",
            )
        if resp.status_code != 200:
            raise GraphError(
                f"Graph returned {resp.status_code} for /users/{user_id}: {resp.text[:300]}",
                status=resp.status_code,
            )

        detail = resp.json()
        detail["groups"] = [
            g.get("displayName")
            for g in await self._get_all(f"/users/{user_id}/memberOf")
            if g.get("displayName")
        ]
        return detail

"""Command line entry point.

    entra-mcp serve --demo                 fictional Contoso tenant, no credentials
    entra-mcp serve --live                 a real tenant, credentials from .env
    entra-mcp serve --live --allow-excess  start even if the app is over-permissioned
    entra-mcp console                      a local page showing the permission model
    entra-mcp scopes                       print the Graph permissions the tools require

``scopes`` exists so the app registration can be built from the code rather
than guessed at. In ``--live`` the server then checks the other direction:
before serving anything it reads the permissions the credential actually holds
and refuses to start when they exceed what the enabled tools use.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from .audit import (
    PrivilegeReport,
    TokenUnreadable,
    audit_privileges,
    decode_roles,
    format_report,
)
from .graph import FixtureGraph, GraphClient, GraphError, LiveGraph
from .scopes import REGISTRY, required_scopes
from .server import configure, mcp
from .trail import AuditTrail


def _load_dotenv(path: str = ".env") -> None:
    """Read a .env file if present.

    Hand-rolled rather than pulling in python-dotenv: it is fifteen lines, and
    a dependency that only ever runs before main() is a dependency that only
    ever adds supply-chain surface.
    """
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def _print_scopes() -> None:
    print("Graph application permissions required by the enabled tools\n")
    for name in sorted(REGISTRY):
        entry = REGISTRY[name]
        tier = "write" if entry.writes else "read"
        print(f"  {name}  [{tier}]")
        for scope in sorted(entry.scopes):
            print(f"      {scope}")
        if entry.because:
            print(f"      └─ {entry.because}")
        print()

    print("Union — grant exactly these, as Application permissions, then Grant admin consent:\n")
    for scope in sorted(required_scopes()):
        print(f"  {scope}")
    print(
        "\nAnything beyond this list is authority the server will never exercise.\n"
        "AuditLog.Read.All additionally requires Microsoft Entra ID P1 on the tenant."
    )


async def _privilege_report(client: LiveGraph) -> PrivilegeReport | None:
    """Audit the credential. None means the audit could not run at all.

    Runs before the first tool call on purpose. An over-permissioned credential
    discovered after the server has been answering questions for a week is a
    finding; discovered at startup it is a two-minute fix in the portal.
    """
    try:
        token = await client.access_token()
    except GraphError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise

    try:
        granted = decode_roles(token)
    except TokenUnreadable as exc:
        # Degrade to a warning rather than refusing: an unreadable token means
        # the audit cannot run, not that the credential is wrong, and blocking
        # a working server over a claim-format surprise would be its own bug.
        print(f"  ! privilege audit skipped: {exc}", file=sys.stderr)
        print("    Starting anyway; verify the app registration by hand.", file=sys.stderr)
        return None

    return audit_privileges(granted)


async def _check_privileges(client: LiveGraph, *, allow_excess: bool) -> bool:
    """Returns True when it is safe to start serving."""
    try:
        report = await _privilege_report(client)
    except GraphError:
        return False

    if report is None:
        return True

    print(format_report(report, allow_excess=allow_excess), file=sys.stderr)
    print("", file=sys.stderr)

    if not report.usable:
        return False
    return report.ok or allow_excess


def _build_client(live: bool) -> tuple[GraphClient, str]:
    if not live:
        return FixtureGraph(), "demo"

    _load_dotenv()
    return (
        LiveGraph(
            tenant_id=os.environ.get("ENTRA_TENANT_ID", ""),
            client_id=os.environ.get("ENTRA_CLIENT_ID", ""),
            client_secret=os.environ.get("ENTRA_CLIENT_SECRET", ""),
        ),
        "live",
    )


def _run_console(args: argparse.Namespace) -> int:
    """Serve the console. Same startup audit as `serve`, same refusal."""
    import uvicorn

    from .console import create_app

    try:
        client, mode = _build_client(bool(args.live))
    except GraphError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    report = None
    if args.live:
        assert isinstance(client, LiveGraph)
        report = asyncio.run(_privilege_report(client))
        if report is not None:
            print(format_report(report, allow_excess=args.allow_excess), file=sys.stderr)
            print("", file=sys.stderr)
            if not report.usable or not (report.ok or args.allow_excess):
                return 3

    configure(client, mode, AuditTrail(args.audit_trail))

    if args.host != "127.0.0.1":
        print(
            f"  ! binding to {args.host}: the console has no authentication and will "
            "expose an unauthenticated view of your directory to anyone who can reach it.",
            file=sys.stderr,
        )

    print(f"entra-mcp console → http://{args.host}:{args.port}  ({mode} mode)", file=sys.stderr)
    uvicorn.run(create_app(mode, report), host=args.host, port=args.port, log_level="warning")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="entra-mcp", description=__doc__)
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="run the MCP server over stdio")
    backend = serve.add_mutually_exclusive_group()
    backend.add_argument(
        "--demo",
        action="store_true",
        help="serve the fictional Contoso tenant; no credentials, no Azure (default)",
    )
    backend.add_argument(
        "--live",
        action="store_true",
        help="serve a real tenant using ENTRA_TENANT_ID / ENTRA_CLIENT_ID / ENTRA_CLIENT_SECRET",
    )
    serve.add_argument(
        "--allow-excess",
        action="store_true",
        help="start even when the app registration holds more permission than the tools need",
    )
    serve.add_argument(
        "--audit-trail",
        metavar="PATH",
        default=os.environ.get("ENTRA_AUDIT_TRAIL"),
        help="append one JSONL line per tool call to PATH (also ENTRA_AUDIT_TRAIL)",
    )

    console = sub.add_parser(
        "console", help="serve a local page showing the tools and the permission model"
    )
    console_backend = console.add_mutually_exclusive_group()
    console_backend.add_argument("--demo", action="store_true", help="fictional tenant (default)")
    console_backend.add_argument("--live", action="store_true", help="a real tenant, from .env")
    console.add_argument("--allow-excess", action="store_true", help="see `serve --allow-excess`")
    console.add_argument(
        "--audit-trail", metavar="PATH", default=os.environ.get("ENTRA_AUDIT_TRAIL")
    )
    console.add_argument("--port", type=int, default=8765, help="default 8765")
    console.add_argument(
        "--host",
        default="127.0.0.1",
        help="default 127.0.0.1 — the console has no authentication, so binding it "
        "anywhere else exposes an unauthenticated view of your directory",
    )

    sub.add_parser("scopes", help="print the Graph permissions the tools require")

    args = parser.parse_args(argv)

    if args.command == "scopes":
        _print_scopes()
        return 0

    if args.command == "console":
        return _run_console(args)

    # No subcommand serves demo mode: the first thing anyone runs should work.
    live = bool(getattr(args, "live", False))
    allow_excess = bool(getattr(args, "allow_excess", False))
    trail_path = getattr(args, "audit_trail", None)

    try:
        client, mode = _build_client(live)
    except GraphError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if live:
        assert isinstance(client, LiveGraph)
        if not asyncio.run(_check_privileges(client, allow_excess=allow_excess)):
            return 3

    trail = AuditTrail(trail_path)
    configure(client, mode, trail)

    if mode == "demo":
        print(
            "entra-mcp: demo mode — fictional Contoso tenant, 25 accounts. "
            "Use --live for a real tenant.",
            file=sys.stderr,
        )
    if trail.enabled:
        print(f"entra-mcp: audit trail → {trail.path}", file=sys.stderr)

    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

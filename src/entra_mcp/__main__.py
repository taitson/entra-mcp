"""Command line entry point.

Two commands:

    entra-mcp serve --demo     run against the fictional Contoso tenant
    entra-mcp serve --live     run against a real tenant, credentials from .env
    entra-mcp scopes           print the Graph permissions the tools require

``scopes`` exists so the app registration can be built from the code rather
than guessed at. Copy its output into the Azure portal and the registration
holds exactly what the server uses, which is the state the v0.2 startup audit
will enforce.
"""

from __future__ import annotations

import argparse
import os
import sys

from .graph import FixtureGraph, GraphError, LiveGraph
from .scopes import REGISTRY, required_scopes
from .server import configure, mcp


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


def _build_client(live: bool):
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

    sub.add_parser("scopes", help="print the Graph permissions the tools require")

    args = parser.parse_args(argv)

    if args.command == "scopes":
        _print_scopes()
        return 0

    # No subcommand serves demo mode: the first thing anyone runs should work.
    live = bool(getattr(args, "live", False))

    try:
        client, mode = _build_client(live)
    except GraphError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    configure(client, mode)
    if mode == "demo":
        print(
            "entra-mcp: demo mode — fictional Contoso tenant, 25 accounts. "
            "Use --live for a real tenant.",
            file=sys.stderr,
        )
    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

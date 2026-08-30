"""A local console for the server: the permission model, made visible.

WHY THIS EXISTS AND WHAT IT IS NOT

An MCP server does not need a UI — the client is the interface, and that is the
point of the protocol. This is not an admin dashboard, and adding one would put
the project in a crowded category it has no business competing in.

What it *is*: a page that shows the thing the README argues. Every tool next to
the Graph permission it declares, the union that the app registration should
hold, and — in live mode — what the credential actually holds and where the two
disagree. Reading that in a browser lands harder than reading it in a terminal,
and it is the screen worth recording.

It also removes the last barrier to trying the server. Someone evaluating it no
longer needs an MCP client configured before they see anything work:

    entra-mcp console

Runs on Starlette and Uvicorn, both of which the MCP SDK already brings in, so
this costs no new dependency. It binds to 127.0.0.1 by default and has no
authentication — it is a local tool, and the section below says so out loud.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .audit import PrivilegeReport
from .scopes import REGISTRY, required_scopes
from .server import mcp, trail


def _page() -> str:
    return resources.files("entra_mcp").joinpath("console.html").read_text("utf-8")


def _prose(docstring: str) -> str:
    """Reflow a Python docstring into paragraphs a browser can wrap itself.

    Docstrings are hard-wrapped at 79 columns for the source file. Rendering
    them verbatim in a page reproduces those breaks against a completely
    different measure, and the text comes out ragged. Blank lines still
    separate paragraphs; single newlines become spaces.
    """
    paragraphs = [" ".join(block.split()) for block in docstring.strip().split("\n\n")]
    return "\n\n".join(p for p in paragraphs if p)


async def _tool_catalogue() -> list[dict[str, Any]]:
    """Tools as the console shows them: what they do, and what they cost in access."""
    catalogue = []
    for tool in await mcp.list_tools():
        declared = REGISTRY.get(tool.name)
        catalogue.append(
            {
                "name": tool.name,
                "title": (tool.annotations.title if tool.annotations else None) or tool.name,
                "description": _prose(tool.description or ""),
                "readOnly": bool(tool.annotations and tool.annotations.read_only_hint),
                "writes": bool(declared and declared.writes),
                "scopes": sorted(declared.scopes) if declared else [],
                "because": declared.because if declared else "",
                "schema": tool.input_schema,
            }
        )
    return catalogue


def create_app(mode: str, report: PrivilegeReport | None = None) -> Starlette:
    """Build the console. ``report`` is None in demo mode, where there is no
    credential to audit — and the page says that rather than showing a green
    tick it has not earned."""

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(_page())

    async def state(_: Request) -> JSONResponse:
        privilege: dict[str, Any] | None = None
        if report is not None:
            privilege = {
                "ok": report.ok,
                "usable": report.usable,
                "granted": sorted(report.granted),
                "excess": sorted(report.excess),
                "missing": sorted(report.missing),
            }
        return JSONResponse(
            {
                "mode": mode,
                "tools": await _tool_catalogue(),
                "required": sorted(required_scopes()),
                "privilege": privilege,
            }
        )

    async def call(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return JSONResponse({"error": "body must be JSON"}, status_code=400)

        name = body.get("tool")
        arguments = body.get("arguments") or {}
        if name not in REGISTRY:
            return JSONResponse({"error": f"unknown tool: {name}"}, status_code=404)

        try:
            result = await mcp.call_tool(name, arguments)
        except Exception as exc:
            # Schema validation lands here. Returned as data so the page can show
            # it next to the form that produced it, which is where it is useful.
            return JSONResponse({"error": str(exc)}, status_code=400)

        text = result.content[0].text if result.content else "{}"
        try:
            return JSONResponse({"result": json.loads(text)})
        except json.JSONDecodeError:
            return JSONResponse({"result": text})

    async def audit_trail(_: Request) -> JSONResponse:
        return JSONResponse({"entries": list(trail().recent)[-40:][::-1]})

    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/state", state),
            Route("/api/call", call, methods=["POST"]),
            Route("/api/trail", audit_trail),
        ]
    )

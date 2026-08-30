"""Audit trail: one JSONL line per tool call.

WHY THIS IS NOT OPTIONAL FURNITURE

"Who told the agent to disable that account?" is the question that stops agent
adoption in any organisation large enough to have a compliance function. An
agent that acts on a directory without leaving a record is one nobody is
allowed to run, however good its tools are. The trail is what makes the answer
"here is the line".

WHAT IT DELIBERATELY DOES NOT RECORD

Never the response body. A single `entra_list_users` reply carries names, job
titles, departments and licence assignments for the whole tenant; writing that
to a file on every call turns an audit log into a shadow copy of the directory,
sitting outside every access control that protects the real one. The line
records what was *asked* and a summary of what came back — enough to
reconstruct behaviour, not enough to be a data breach on its own.

Argument values are truncated and anything whose key looks like a credential is
masked, because the day someone adds a tool taking a token is the day this file
would otherwise start collecting them.

JSONL because it appends without parsing what came before, survives a process
killed mid-write with the loss of at most one line, and is read by everything.
"""

from __future__ import annotations

import json
import os
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: Keys whose values never reach the file, matched case-insensitively as
#: substrings. Deny-listing is imperfect, but the alternative — allow-listing
#: argument names — silently drops the context that makes a line useful.
SECRET_HINTS = ("secret", "password", "token", "credential", "key", "authorization")

#: Argument values longer than this are cut. Nothing an operator needs to
#: reconstruct a call requires more, and a tool taking a large blob would
#: otherwise put all of it here.
MAX_VALUE = 120


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_VALUE else value[:MAX_VALUE] + "…"
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value[:20]]
    return value


def scrub_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    """Truncate long values and mask anything that looks like a credential."""
    out: dict[str, Any] = {}
    for key, value in arguments.items():
        if any(hint in key.lower() for hint in SECRET_HINTS):
            out[key] = "***redacted***"
        else:
            out[key] = _scrub(value)
    return out


def summarise(payload: dict[str, Any]) -> dict[str, Any]:
    """Describe a result without copying it.

    Counts and totals only. This is the line between an audit trail and a
    second, unprotected copy of the directory.
    """
    summary: dict[str, Any] = {}
    for key in ("total", "returned", "accountsFound", "reclaimableSeats", "totalUnassigned"):
        if key in payload:
            summary[key] = payload[key]
    if "accounts" in payload:
        summary.setdefault("accountsFound", len(payload["accounts"]))
    if "users" in payload:
        summary.setdefault("returned", len(payload["users"]))
    if "skus" in payload:
        summary["skus"] = len(payload["skus"])
    return summary


class AuditTrail:
    """Appends one JSON object per tool call.

    Disabled unless a path is configured. A server that silently starts writing
    a file somewhere is a surprise, and this one may run on an operator's laptop.
    """

    def __init__(self, path: str | os.PathLike[str] | None, *, keep: int = 100) -> None:
        self.path = Path(path) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        # The console reads the trail without touching the file: it may not be
        # configured at all, and tailing a log to render a page would make the
        # UI depend on a feature that is off by default.
        self.recent: deque[dict[str, Any]] = deque(maxlen=keep)

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def record(
        self,
        *,
        tool: str,
        arguments: dict[str, Any],
        mode: str,
        duration_ms: int,
        outcome: str,
        summary: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        """Write one line. Returns it, which is what makes this testable.

        Never raises. A trail that can bring down the tool it observes is worse
        than no trail: the failure would land on the user of a read-only query
        because a disk filled up.
        """
        line: dict[str, Any] = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "tool": tool,
            "mode": mode,
            "arguments": scrub_arguments(arguments),
            "outcome": outcome,
            "durationMs": duration_ms,
        }
        if summary:
            line["summary"] = summary
        if error:
            line["error"] = error[:300]

        self.recent.append(line)

        if self.path:
            try:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
            except OSError as exc:  # pragma: no cover - depends on the filesystem
                print(f"[entra-mcp] could not write the audit trail: {exc}", flush=True)

        return line

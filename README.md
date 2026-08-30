# entra-mcp

An MCP server that gives an AI agent read access to Microsoft 365 — and refuses to run with more permission than its own tools require.

```bash
uvx --from git+https://github.com/taitson/entra-mcp entra-mcp serve
```

That command works right now, with no Azure tenant, no app registration and no credentials. It serves a fictional 25-person tenant so you can see what the tools do before deciding whether to point them at a real one.

---

## The problem this exists for

Every guide to connecting an agent to Microsoft 365 tells you to register an app with `Directory.ReadWrite.All` and move on. That hands the agent — and anyone who reaches its credential — the ability to delete your tenant, so that it can list users.

Nobody wants that. It happens because the permission lives in the Azure portal, far away from the code, and nothing checks that the two agree. Working out the minimum set by hand means reading the docs for every endpoint you call, and then re-checking it every time a tool is added.

`entra-mcp` moves the permission next to the tool that needs it:

```python
FIND_STALE_ACCOUNTS = declare(
    "entra_find_stale_accounts",
    {"User.Read.All", "AuditLog.Read.All"},
    because="Cross-references the user list with sign-in activity.",
)
```

From that, two things follow. `entra-mcp scopes` prints exactly what to grant, so the app registration is built from the code rather than guessed at. And the startup audit (v0.2) decodes the token, reads the permissions actually granted, and refuses to start when the app holds more than the enabled tools need:

```
$ entra-mcp serve --live

  ✓ 4 tools enabled (read-only)
  ✓ scopes required: User.Read.All, Directory.Read.All,
      Organization.Read.All, AuditLog.Read.All

  ✗ REFUSED: the app holds 2 permissions beyond what these tools use
      · Directory.ReadWrite.All  (no enabled tool requires it)
      · Mail.Send                (no enabled tool requires it)

  Remove them from the app registration, or pass --allow-excess.
```

A permission no enabled tool declares is not convenience. It is standing authority that nothing in the running process will ever exercise, and that an attacker who reaches the credential inherits in full.

---

## What it answers

The tools are chosen to compose, not to mirror the Graph API. The question they exist for is one every IT manager has and none can answer quickly:

> **"Which licences are we paying for that nobody has used in 90 days?"**

Answering it by hand means the user list, the sign-in logs and the purchased SKUs, joined three ways. Which is why nobody does it, and why licences quietly accumulate on people who left the company.

```
> Which licences are we paying for that nobody has used in 90 days?

  6 accounts, 9 reclaimable seats:

  · 2 disabled accounts still holding licences
      Cameron White    287 days   Microsoft 365 E5
      Bianca Pisani    341 days   Microsoft 365 E5, Power BI Pro

  · 3 active but idle over 90 days
      Lee Gu           204 days   Microsoft 365 E5, Power BI Pro
      Alland Deyoung   156 days   Microsoft 365 E3
      Irvin Sayers     118 days   Microsoft 365 E5, Power BI Pro

  · 1 service account, never signed in interactively
      Svc-BackupAgent            Microsoft 365 E3

  By product:  E5 ×4   Power BI Pro ×3   E3 ×2

  Separately, 9 purchased seats are assigned to nobody at all.
```

---

## Tools

| Tool | Answers | Graph permission |
|---|---|---|
| `entra_list_users` | Who is in the tenant, filtered by department or account state | `User.Read.All` |
| `entra_get_user` | One person: profile, manager, groups, licences | `User.Read.All`, `Directory.Read.All` |
| `entra_get_license_usage` | Seats bought vs. seats assigned, per SKU | `Organization.Read.All` |
| `entra_find_stale_accounts` | Idle accounts and the licences they hold | `User.Read.All`, `AuditLog.Read.All` |

All read-only. Write tools are planned for v1.0, disabled by default, opt-in per tool, with a dry-run mode.

Run `entra-mcp scopes` to print this list with the reason for each permission.

---

## Demo mode

```bash
entra-mcp serve          # demo is the default
entra-mcp serve --demo
```

The fictional Contoso tenant has 25 accounts, five licence SKUs, two disabled-but-licensed accounts and one service account that has never signed in — enough shape for every tool to return something interesting.

Sign-in dates are stored as *days ago* and resolved against the clock at load. A fixture with absolute dates starts lying the week after it is written: every account drifts past the staleness threshold until the demo that showed six idle licences shows twenty-five.

Demo mode is not only for evaluation. It keeps the test suite offline, free and fast, which is what lets it run on every push.

---

## Live mode

### 1. Register an app

Azure portal → **Microsoft Entra ID** → **App registrations** → **New registration**.

Under **API permissions**, add these as **Application permissions** (not Delegated), then click **Grant admin consent**:

```
User.Read.All
Directory.Read.All
Organization.Read.All
AuditLog.Read.All
```

Under **Certificates & secrets**, create a client secret and copy the value immediately — it is shown once.

> `AuditLog.Read.All` also requires **Microsoft Entra ID P1** or higher on the tenant. Without it, `signInActivity` does not exist in Graph at all and `entra_find_stale_accounts` will tell you so rather than returning a misleading empty result.

### 2. Provide the credentials

```bash
cp .env.example .env   # then fill in the three values
entra-mcp serve --live
```

`.env` is gitignored. The server reads `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID` and `ENTRA_CLIENT_SECRET` from the environment, so a secret manager works just as well.

Every response is tagged `"mode": "demo"` or `"mode": "live"`. An agent that cannot tell fictional data from a real tenant will report fictional licence counts as fact, and so will the person reading its answer.

---

## Use it with Claude Desktop

```json
{
  "mcpServers": {
    "entra": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/taitson/entra-mcp", "entra-mcp", "serve", "--demo"]
    }
  }
}
```

Swap `--demo` for `--live` once the credentials are in place.

---

## Development

```bash
git clone https://github.com/taitson/entra-mcp
cd entra-mcp
uv venv && uv pip install -e ".[dev]"
uv run pytest
```

The whole suite runs without a tenant, credentials or network access.

Layout:

```
src/entra_mcp/
  scopes.py    permission declarations and the audit primitives
  graph.py     one client interface, two backends (fixture and live HTTP)
  tools.py     tool logic — plain functions, no MCP imports
  server.py    MCP wiring: validate, call, serialise
```

`tools.py` never imports the MCP SDK, and `graph.py` never imports `tools.py`. That is what keeps the logic testable without a transport and the backends swappable without touching the tools.

---

## Roadmap

**v0.1** — the four read tools, demo mode, tests, this README. *(you are here)*

**v0.2** — startup privilege audit; JSONL audit trail with sensitive values redacted; `entra_list_devices`, `entra_list_group_members`, `entra_get_signin_activity`.

**v1.0** — write tier behind per-tool opt-in with dry-run; an evaluation harness that checks the agent picks the right tool *and* that the guardrails hold when it does not; Docker image; PyPI.

---

## Licence

MIT.

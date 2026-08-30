# The two-minute demo

The recording is the single highest-value artefact in this repository. Someone
deciding whether to look at the code will watch two minutes; almost nobody will
clone first.

Record in **demo mode**. No tenant, no credentials, nothing to expire — the
video still works in two years, and no real person appears in it.

---

## Setup

Point an MCP client at the server. For Claude Desktop, in
`claude_desktop_config.json`:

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

Before recording: full-screen the window, raise the font size until text is
readable on a phone, and close everything with a name or an avatar in it.

---

## The script

Four beats. Do not narrate the architecture — show the thing working and let
the code speak in the README.

### 1. The permission model (20 seconds)

Terminal, one command:

```
entra-mcp scopes
```

Say, over the output:

> "Every tool declares the Graph permission it needs, next to its
> implementation. This is what you grant — and nothing else."

That single screen is the whole thesis. Do not rush past it.

### 2. The question (60 seconds)

Switch to the chat. Type it out live rather than pasting, so it is obviously
not staged:

> **Which licences are we paying for that nobody has used in 90 days?**

Let the tool calls show. The agent will call `entra_find_stale_accounts`, and
probably `entra_get_license_usage` too. That composition *is* the point: no
single Graph endpoint answers this.

The answer lands on six accounts and nine reclaimable seats — two of them
disabled accounts still holding a licence.

Say one line:

> "Three API calls joined three ways. It's why nobody answers this by hand, and
> why licences pile up on people who left."

### 3. The follow-up (20 seconds)

Ask one more, unscripted-looking:

> **Who is Bianca Pisani and why is she on that list?**

The agent calls `entra_get_user`. The account is disabled, last sign-in 341
days ago, still holding Microsoft 365 E5 and Power BI Pro.

This beat matters more than it looks: it shows the tools compose into a
conversation instead of being four disconnected reports.

### 4. The refusal (20 seconds)

Back to the terminal. This is the beat that separates the project from every
other Graph wrapper:

```
entra-mcp serve --live
```

With an over-permissioned app registration it refuses to start and names the
permissions. Say:

> "The app had `Directory.ReadWrite.All`. No tool here needs it, so the server
> won't run. Least privilege it checks itself, rather than trusting whoever set
> it up."

Then stop. Do not add a summary — end on the refusal.

> If you have no tenant to produce a real refusal, record this beat against a
> screenshot rather than faking terminal output. A staged screen that someone
> later discovers was fabricated costs more than the beat is worth.

---

## Publishing it

Upload to YouTube unlisted, or drop the MP4 into a GitHub release and link it
from the top of the README. GitHub renders a video embedded in a release, and
a release also gives the repository a version tag.

Keep it under 2:30. Nobody watches more, and the four beats fit comfortably.

---

## What to leave out

- The stack. Nobody chooses an MCP server by its dependency list.
- A tour of the source. That is what the README is for.
- Your face and voice-over intro. Start on the terminal, in the first second.
- Anything from a real tenant. Ever.

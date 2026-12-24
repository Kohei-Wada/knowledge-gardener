# knowledge-gardener

A Claude Code plugin for **tending a long-term knowledge base** from inside your coding sessions.

## What It Does

Decides **when** to capture, update, link, or prune durable knowledge in your external vault (Obsidian, a plain markdown folder, anything with a README). Defers **how** — note format, filename rules, link syntax, frontmatter, folder layout — to the vault's own README. This separation is the whole point.

> The vault is the source of truth for **how**.
> This plugin is the source of truth for **when**.

## Why This Exists

Most "Obsidian-for-Claude" plugins hardcode a note format (PARA, Zettelkasten with Luhmann IDs, daily-note schemas, etc.). That makes them useful only if your vault matches the plugin's assumptions. The moment your vault has its own README spelling out conventions, those plugins fight you.

`knowledge-gardener` flips it: the **plugin reads your vault's README** before each operation and applies whatever conventions are documented there. Bring your own format.

## Installation

Inside Claude Code:

```
/plugin marketplace add Kohei-Wada/knowledge-gardener
/plugin install knowledge-gardener@knowledge-gardener
```

Set the vault path in your shell:

```bash
export KG_VAULT=~/path/to/your/vault
export KG_BLOG_REPO=~/path/to/your/blog/repo   # only needed for garden-harvest
```

Restart your Claude Code session.

### Vault Prerequisites

Your vault MUST have a `README.md` that documents at least:

- **Folder layout** — where do different kinds of notes go?
- **Filename rules** — kebab-case? Luhmann ID? date prefix?
- **Link syntax** — `[[wikilink]]`, `[md](rel-path.md)`, or both?
- **Frontmatter schema** — required fields, if any
- **Tag namespace** — any constraints

The README can live at either:

- `$KG_VAULT/README.md` — vault root (most specific, wins on conflict), or
- `$KG_VAULT/../README.md` — parent directory (common when the vault is a subdirectory of a git repo, e.g. `Obsidian/vault/`)

`garden-plant` reads both and merges; folder-scoped READMEs (e.g. `$KG_VAULT/06_People/README.md`) are also consulted when relevant.

The README may stay an index: local `.md` docs it links to (e.g. `docs/daily-notes.md`) count as part of the conventions. Auto-recap follows those links one hop.

If no README is found in either location, `garden-plant` will refuse to write and tell you what's missing. That's intentional: silent defaults are how vaults end up inconsistent.

## How It Works

1. **You converse with Claude as normal.**
2. **A durable insight surfaces** — a decision, a lesson, a workflow, a reference worth remembering.
3. **Claude proposes a note** — path, content, and rationale — formatted per your vault's README.
4. **You approve.** Claude writes the file. (Or skip the approval step by saying "save this to my vault".)
5. **You commit on your own cadence.** The plugin never auto-commits or pushes.

## What's Inside

### Skills

| Skill | What it does |
|-------|-------------|
| `using-knowledge-gardener` | Entry point — routes requests, declares the format contract |
| `garden-plant` | **(implemented)** Capture a new durable insight as a vault note |
| `garden-survey` | **(implemented)** Read-only search/listing primitive (text, tag, frontmatter, folder). Used directly and by other skills |
| `garden-water` | **(implemented)** Update an existing note — append content, add a link, fix a tag or frontmatter field. Minimal-diff edits |
| `garden-recap` | **(implemented)** Wrap up a session by writing what was worked on to today's daily note, so the next session can pick up context |
| `garden-connect` | **(implemented)** Link an existing MOC and an existing child note — atomic graph-edge insertion, bi-directional by default |
| `garden-prune` | **(implemented)** Remove a named note — archive by default (git mv into the vault's archive folder), hard-delete only on explicit request. Surfaces inbound-link warnings; cleanup goes through garden-water |
| `garden-harvest` | **(implemented)** Turn vault knowledge into a published blog post — follow the procedure the vault declares, write what the dialogue adds back via `garden-plant` / `garden-water`, emit and ship the post in the blog repo (`KG_BLOG_REPO`) per that repo's conventions; carries no writing or shipping rules of its own |

### Session Activity (read from the transcript)

The recap skills need a factual record of what a session did. Claude Code's own transcript already holds every tool call, so nothing is captured while the session runs: `recap/shared/tool_calls.py` reads the transcript when a recap is written, including the calls of subagents (`<transcript>/subagents/*.jsonl`). (`v0.8.0` to `v0.26.0` kept a separate log written by a `PostToolUse` hook; it is gone, and leftover `sessions/*.log` and `*.cursor` files can be deleted.)

What counts as activity:

- File-mutating tools (`Edit`, `Write`, `NotebookEdit`)
- Non-trivial `Bash` (after stripping `cd <dir> &&` prefixes; trivial commands like `ls`, `pwd`, `cat`, `grep`, `rg`, `wc`, `sort`, `date`, etc. are filtered)
- `Agent` dispatches (subagent type + short description)
- `WebFetch` / `WebSearch` (URL or query)
- MCP tool calls (`mcp__<server>__<name>` + one identifying argument)

What is skipped:

- Read-only tools (`Read`, `ToolSearch`, `AskUserQuestion`, …), except a `Read` of a note inside the vault, which is kept as a consulted note
- Internal task plumbing (`TodoWrite`, `TaskCreate`, `TaskUpdate`, …)
- Trivial shell commands
- Calls that failed or were denied

Privacy at the edge: `<private>...</private>` blocks and `<key>=<value>` shapes for `api_key` / `secret` / `token` / `password` / `auth` are replaced with `[REDACTED]` before a call's target reaches a Timeline or a prompt.

`garden-recap` builds its Timeline from the same record via `recap.manual_recap`, and falls back to recollection when the transcript cannot be found.

### Auto-Recap (Phase 3, opt-in)

`v0.10.0` adds a `Stop` hook (joined by a `SessionEnd` hook for the last pass) that **silently writes today's session block to the daily note** with no user action. It is **opt-in via env var**:

```bash
export KG_AUTO_RECAP=1
# Optional explicit overrides — usually NOT needed. When unset, the daily
# folder / filename / insertion anchor are auto-discovered by Claude from
# the vault README at each Stop event.
export KG_DAILY_FOLDER='<folder-relative-to-KG_VAULT>'              # override discovery
export KG_DAILY_FILENAME='<filename for today, e.g. 2026-05-21.md>'  # override discovery
export KG_DAILY_INSERT_BEFORE='## <heading the block must precede>' # override discovery; default = append at EOF
export KG_DAILY_TEMPLATE='<template-relative-to-KG_VAULT>'          # override discovery; seeds a brand-new daily note
# Substance gate — controls when the Timeline is regenerated by the LLM
export KG_RECAP_MIN_CALLS=5    # tool-call threshold (default 5)
export KG_RECAP_MIN_MINUTES=5  # duration threshold in minutes (default 5)
# Minimum minutes between two passes of one session (default 30)
export KG_RECAP_INTERVAL_MINUTES=30
# Model for the headless compose call (default sonnet)
export KG_AUTO_RECAP_MODEL=sonnet
# Machine label in the block heading (default: short hostname)
export KG_RECAP_HOST=laptop
```

When set, `recap/autorecap/` maintains **one coalesced block per session** (keyed by `kg-recap-sid:{sid8}`) in today's daily note, containing a single `### Timeline` composed by headless `claude -p` from the session's transcript.

A session is recapped in **passes**, and a pass is the only thing that composes, writes, commits and pushes:

- The first substantive Stop of a session runs a pass at once, so the block appears early.
- After that a Stop runs a pass at most once per `KG_RECAP_INTERVAL_MINUTES`, and only when the transcript has tool calls no block covers yet. Every other Stop leaves the vault alone.
- When the session ends (`/exit`, Ctrl-D, `/clear`, a closed terminal pane, `kill`), the `SessionEnd` hook runs one last pass for the uncovered activity, ignoring the interval. The hook itself returns at once and hands the pass to a detached process, because Claude Code gives a SessionEnd hook only about a second. `kill -9` and a crash fire no hook; what they leave uncovered is picked up only if the session is resumed the same day.

Each pass gives the model the Timeline already in the note plus the tool calls and conversation since then, and asks it to keep the earlier bullets and extend them, so a bullet's "why" survives later passes. A pass whose compose call fails keeps the Timeline the note already has.

The compose call runs `claude -p --safe-mode --tools "" --no-session-persistence --system-prompt … --model $KG_AUTO_RECAP_MODEL`: no plugins, hooks, MCP servers, CLAUDE.md, tools or saved transcript, which is all a one-prompt call needs. It requires a Claude Code that has `--safe-mode`.

When today's daily note does not exist yet, it is seeded from the vault's daily-note template before the block is written — the template path comes from the README via the same discovery step (`template:`), and the literal `{{date}}` placeholder is replaced with today's date. A vault whose README names no template keeps the previous behaviour: the file starts with the recap block. The template is never re-applied to a note that already exists.

The heading names the machine that wrote the block — `## Session 11:27〜12:10  @mac` — so a vault fed by more than one machine stays readable. The host is deliberately absent from the `kg-recap-sid:` marker, which is the upsert key: qualifying it would orphan every block already in the vault. Blocks written before `v0.23.0` pick the host up the next time the same session is upserted.

A session is substantive once it produced a durable change (Edit/Write, git commit/push, Agent dispatch), OR tool-call count >= `KG_RECAP_MIN_CALLS`, OR duration >= `KG_RECAP_MIN_MINUTES`. Until then its Stops do nothing; if it ends without becoming substantive, the last pass writes the mechanical Timeline and spends no LLM call.

A pass writes / updates the block in the daily note and `git commit && git push`; when the note already matches `HEAD` there is nothing to commit and it stops there. The `kg-discovery` block (naming the daily folder, today's filename, and optional insertion anchor) is derived from the vault README and cached per README revision.

**Notes consulted today.** A session that reads a note in the vault consulted knowledge that already existed — a procedure written three months ago, say. The created-notes convention only covers notes born today, so re-use leaves no trace in the journal. When the vault README declares a `references_section` heading, each pass appends one bullet per note read during the session, and two days that touched the same note become connected through that note instead of through a link between the days. Entries are mechanical (`Read` calls in the transcript whose path is under `$KG_VAULT`, never a judgement about what mattered), append-only, and skipped when the link is already somewhere in the note — which both de-duplicates across sessions and drops whatever the created-notes section already lists. Reads outside the vault stay skipped as navigation noise, and with no heading declared nothing is written.

**Per-session files.** When the vault README declares where per-session recaps live (`session_file`, e.g. `<sessions-folder>/{date}/{start}-{host}-{sid}.md`), each pass also writes the session's Timeline to its own file, with the notes the session read under the heading the README names (`session_references`) and the notes it created under another (`session_created`). A created note is one a `Write` call made new inside the vault; it is not repeated among the notes read, and one since moved or deleted is left out. Notes read here include those a shell command printed by name (`cat`, `sed -n`, `head` and the like, not a search over a folder). The README can name folders that session files do not link to (`session_links_skip`). Only the owning session writes that file, so machines never conflict on it, and `cat <sessions-folder>/<date>/*.md` gives the day in time order. The daily note's block is still written, in a separate commit, unless the README declares a session index. With no path declared nothing extra is written.

**Session template.** The vault can own the shape of a session file: when the README names a template for it (`session_template`), each pass renders the file from that template instead of the built-in form, and the headings above come from the template too. `{{date}}`, `{{start}}`, `{{end}}`, `{{host}}`, `{{sid}}` (first 8 characters) and `{{cwd}}` (the directory the session was opened in, with `~` for home) are single values; `{{timeline}}`, `{{created}}` and `{{references}}` are lists. A heading whose lists are all empty is left out with its section, and an unknown placeholder counts as empty. `{{timeline}}` must sit under its own fixed heading, because the next pass finds the earlier Timeline by it; a template without that is ignored and logged. In frontmatter, quote `{{sid}}`, `{{start}}` and `{{end}}`, which YAML can otherwise read as numbers.

**Session index.** When the README says the daily note only lists that day's session files under a heading (`session_index`), the daily note stops getting blocks and consulted notes. The first pass of a session adds one line, `- [<start> @<host>](<session file>)`, and later passes touch only the session's file. Two machines that add a line between pulls conflict; the push keeps both lines. A conflict that involves any other text is left for a person. For a plain `git pull`, set `merge=union` on the daily-note folder once every machine only adds lines there.

**When the vault's hooks reject a recap**, the pass takes its own write back out instead of leaving the file dirty, which would block every later pull. The daily note is first retried without the consulted-notes bullets. Uncommitted text the pass did not write is kept. The rejection is logged, and the next pass tries again.

This is the **format-agnostic** path: the script never assumes folder names like `04_DailyNotes` — Claude reads the vault README at every Stop event and adapts. The env-var overrides exist for users who want to skip discovery or whose README doesn't document a daily-note convention. If both discovery and env are absent, auto-recap silently degrades to a no-op (it never guesses a folder).

The Stop hook is registered with `async: true` so it runs fire-and-forget — Claude returns control to you immediately while the recap composes in the background (typically 10-60s). Failure modes (no claude binary, network error, malformed Claude output, etc.) all silently degrade. Diagnostics land in `$XDG_STATE_HOME/knowledge-gardener/auto-recap.log` (fallback `~/.local/state/`).

Default-off so OSS installs don't surprise users with auto-commits to their vault. Single-user private vault: turn it on. Shared / public vault: leave it off and use `garden-recap` manually.

Spec: [`docs/specs/2026-05-20-auto-recap-design.md`](docs/specs/2026-05-20-auto-recap-design.md) (auto-write), [`docs/specs/2026-11-14-recap-throttle-design.md`](docs/specs/2026-11-14-recap-throttle-design.md) (pass schedule), [`docs/specs/2026-11-14-recap-from-transcript-design.md`](docs/specs/2026-11-14-recap-from-transcript-design.md) (transcript as the activity record; supersedes the capture log of [`2026-05-18-session-capture-design.md`](docs/specs/2026-05-18-session-capture-design.md) and the aggregator CLI of [`2026-05-20-recap-aggregator-design.md`](docs/specs/2026-05-20-recap-aggregator-design.md)).

### What Counts as "Durable"

`garden-plant` captures things like:

- Decisions and principles ("from now on we...", "the rule is...")
- Non-obvious conclusions reached after deliberation
- Reusable workflows, recipes, and configs
- Lessons learned from incidents or surprises
- Architectural choices with reasoning
- Pointers to external resources (dashboards, ticket systems)

It explicitly does **not** capture:

- Per-project task state (use Claude Code's built-in auto-memory)
- Per-person behavioral notes (use [supernemawashi](https://github.com/Kohei-Wada/supernemawashi))
- Conversation context or in-progress reasoning
- Anything already in the vault

## Philosophy

- **Format is data, not code.** Conventions live in the vault, not in the plugin. Change conventions → no plugin change needed.
- **Propose, don't commit.** The vault is your brain. Writes need consent.
- **Fail loudly on missing convention.** Better to stop and ask than to invent a default that drifts from the rest of the vault.
- **Never bypass vault lints.** If your vault has pre-commit checks, they win.
- **Atomic where the vault is atomic.** Mirror the vault's granularity instead of imposing one.

## Coexistence with Other Skill Libraries

| Library | Domain |
|---------|--------|
| [superpowers](https://github.com/obra/superpowers) | Software engineering workflows |
| [supernemawashi](https://github.com/Kohei-Wada/supernemawashi) | Interpersonal communication & per-person profiles |
| **knowledge-gardener** | Long-term, format-agnostic vault curation |
| Claude Code auto-memory | Per-project short-term memory |

They do not overlap. `knowledge-gardener` is specifically for knowledge that should outlive a single project or conversation.

## Requirements

- [Claude Code](https://claude.ai/code)
- A markdown vault (folder of `.md` files) with a `README.md` that documents its own conventions
- `KG_VAULT` env var set to the vault root

## Contributing

Issues and PRs welcome at [github.com/Kohei-Wada/knowledge-gardener](https://github.com/Kohei-Wada/knowledge-gardener).

## License

MIT

---
name: garden-harvest
description: Use when the user wants to turn vault knowledge into a published blog post — follows the procedure the vault declares for building a post from its notes, writes what the dialogue adds back into the vault through garden-plant / garden-water, and emits the post into the blog repo per that repo's own conventions. Triggers on "blog 化して", "記事化して", "publish this as a post", "ブログにして", "harvest these notes into a post".
---

# Garden Harvest (Knowledge → Blog Post)

Turn vault knowledge into a blog post. `garden-harvest` is the "take it out into the world" verb, the counterpart to `garden-plant` (capture).

It owns **WHEN and orchestration only**. Two documents own every rule:

```
vault conventions ──▶ how a post is built from notes (topic, gathering, the dialogue, what goes back into the vault)
blog conventions  ──▶ how a post is written and shipped (format, worth-publishing test, masking, locales, verify, commit / PR / push)
```

This skill carries none of those rules itself. Where a document is silent on a step, **stop and ask**; do not invent a rule.

## When to Use

- "この話を blog 化して" / "記事化して" / "publish this as a post" / "ブログにして"
- A topic has matured across several notes and is worth publishing.

## When NOT to Use

- Capturing a new insight into the vault → `garden-plant`.
- Updating an existing note → `garden-water`.
- Just searching/listing → `garden-survey`.

## Process

### Step 1: Pre-flight — vault side

Follow [Pre-flight Setup](../using-knowledge-gardener/SKILL.md#pre-flight-setup-shared-by-all-operational-skills) to resolve `$KG_VAULT` and load vault conventions. Find the convention the vault declares for building a blog post from its notes (its **gather convention**). If there is none, stop and ask.

### Step 2: Pre-flight — blog side

1. Resolve `KG_BLOG_REPO` (a local path to the blog repo clone). If unset, stop and report: "Set `KG_BLOG_REPO` to your blog repo root (e.g. `export KG_BLOG_REPO=~/src/blog`) and restart the session." If the path does not exist, stop and report it.
2. Read `$KG_BLOG_REPO/README.md` and follow the pointers it declares to its agent and post-writing conventions. Do not hardcode a path; discover it from the README. Read those documents.
3. If the blog repo declares no post-writing conventions, stop and ask.

### Step 3: Build the post as the vault declares

Follow the vault's gather convention step by step, in a dialogue with the user: how a topic is chosen, how notes are gathered, how the material is ordered and checked, what is asked of the user. If the user named a topic, start from it; if the convention says how to find one, follow it; otherwise ask.

Whenever the convention says something from the dialogue goes into the vault, write it through `garden-plant` (a new note) or `garden-water` (an edit), each with its own propose-and-confirm and commit. This skill never edits vault files directly.

### Step 4: Emit as the blog repo declares

Write and ship the post exactly as the blog repo's conventions say: file layout and frontmatter, the worth-publishing test, PII masking, locales, verify steps, and whether to commit, open a pull request or push. Before writing files, follow [Common: Propose, Don't Commit](../using-knowledge-gardener/SKILL.md#common-propose-dont-commit): show the target path(s) under `$KG_BLOG_REPO`, the full draft of each file and a one-line rationale. If the blog conventions do not say how a post ships, stop after writing the files and ask.

## State

`garden-harvest` keeps no state of its own: no draft file, no cache, no state dir. Each invocation re-reads both repos' conventions and re-gathers from the vault. Anything the dialogue produces lives in the vault (via `garden-plant` / `garden-water`) or in the blog repo, as their conventions say.

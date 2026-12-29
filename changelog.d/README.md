# Changelog fragments

A pull request with a user-facing change adds one fragment here instead of editing
`CHANGELOG.md`, so parallel pull requests do not conflict on it. `check` fails if anything but
the placeholder line sits under `## Unreleased` in `CHANGELOG.md`.

- Name: `<slug>.<category>.md`, where the slug is short lowercase kebab-case and may start
  with the pull request number, for example `142-duckdb-timeouts.fixed.md`.
- Category: `added`, `changed`, `deprecated`, `removed`, `fixed`, or `security`, in
  [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) order.
- Body: one or more `- ` bullets wrapped like `CHANGELOG.md`, with continuation lines
  indented two spaces. No blank lines and no headings (the release adds them). UTF-8, ending
  with a newline.
- Only this README and fragments live here: dotfiles, editor backups and subdirectories fail
  `check`.

## Writing style

Write for someone deciding whether to upgrade, not as a commit log:

- Lead with a short bold topic and user impact (1–2 crisp sentences), not implementation details.
- Call out breaking or answer-changing behavior clearly.
- Write paths and links as they will read from `CHANGELOG.md`.
- Keep `security` fragments neutral (what changed, not how to exploit it) until any advisory is
  public.

## Releasing

```bash
uv run python scripts/changelog_fragments.py check    # validate fragments (CI runs this)
uv run python scripts/changelog_fragments.py preview  # print the pending Unreleased section
uv run python scripts/changelog_fragments.py release --version 0.4.0 --date 2026-12-15 \
  --title "Short release theme"
```

`release` inserts `## 0.4.0 — 2026-12-15 — Short release theme` below `## Unreleased`, with
`### Added`, `### Changed`, … subsections in the order above, then deletes the folded
fragments. Bullets keep file-name order compared as text (`142-…` sorts before `99-…`), so
zero-pad a numeric prefix if the order matters. `--version` also takes a pre-release such as
`0.4.0rc1`.

After running `release`, do a quick editorial pass on the new section in `CHANGELOG.md`: group
related items (for example, by warehouse or feature area), merge overlapping bullets, and tighten
wording so the release notes stay punchy and scannable rather than reading like a raw fragment
dump.

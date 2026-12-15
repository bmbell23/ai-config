# ai-config

Personal skills for Claude Code (both accounts) and Augment, kept in one place under source control.

```
skills/<name>/SKILL.md      # one directory per skill; SKILL.md is the entry point
skills/<name>/*.md          # optional supporting files the skill links to
skills/<name>/*.local.yaml  # names/recipients: gitignored, copy from *.example
```

Skills:
- `weekly-update`: status email to my manager.
- `team-update`: the weekly "DevOps Team - Weekly Update" email to my team, with a thank-you per person.
- `meeting-plan`, `meeting-recap`: recap each meeting from its transcript into Confluence.
- `deep-dive-recap`: for a one-topic-one-ticket meeting the owner doesn't attend, a few hours after it ends: one Jira comment per ticket discussed (decision, next steps, owners, dates); topics without a ticket are proposed, never filed.
- `maint-email`: draft a lab maintenance, outage or all-clear notice as an Outlook-ready HTML card (draft only, never sends).
- `pro-ticket`: create or flesh out a procurement ticket: host facts, OEM vs third-party prices with sources, every field (including the edit-screen-only ones), a price comparison comment.
- `onenote-to-confluence`: OneNote exports (.docx, .mht, .html) to clean Markdown, then a dry-run-first upload of that tree to a Confluence space with your own API token.
- `color-by-number`: printable color-by-number page + answer key; the image model draws, `cbn.py` numbers.

Vendored, unmodified third-party skills live in `vendor/<source>/skills/`, each source with its license and a README on where it came from and how to update it:
- `vendor/aws`: the AWS Agent Toolkit skills (`amazon-bedrock`, `aws-*`, `launch-with-aws`, `signing-in-to-aws`), Apache-2.0.

`./install.sh` links each skill into `~/.claude/skills`, `~/.claude-work/skills` and `~/.augment/skills`, and each vendored skill into `~/.claude/skills` only.
It is idempotent and never loses anything: it replaces a real dir with its link only when the dir is identical to the repo copy, and warns about anything else.

Never link or commit credentials, history, sessions, projects or settings.json.

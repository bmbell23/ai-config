# AWS Agent Toolkit skills (vendored)

Upstream: [aws/agent-toolkit-for-aws](https://github.com/aws/agent-toolkit-for-aws), `skills/core-skills/`.
License: Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).

`skills/` holds the 25 skills exactly as `aws configure agent-toolkit` installed them into
`~/.claude/skills` on 2026-11-08, unmodified. Each skill's `.aws-skill-metadata` holds its version.
They match no single upstream commit byte for byte: the installer rewrites each `SKILL.md`
frontmatter, and upstream has been reformatted since. `aws-blocks` has no
counterpart in upstream `main` any more.

`../../install.sh` links them into `~/.claude/skills` only (`VENDOR_TARGETS`), where they
were installed. Add a dir there to load them in another agent as well.

## Updating

Re-run `aws configure agent-toolkit`, then on a branch:

1. Copy each updated skill dir from `~/.claude/skills/<name>` over `vendor/aws/skills/<name>`
   (`rsync -a --delete`). If the installer wrote through the links, the main clone's
   `git status` shows the changes instead: move them to the branch.
2. Commit, merge, pull the main clone, and run `./install.sh`. It swaps each real dir that
   is identical to the repo copy for its link and warns about any that differ.

#!/bin/bash
# Link each skill in this repo into every agent's skills dir.
# Per-skill links only: the skills dirs also hold tool-managed content (synced/, .trash/).
# Never loses anything: a real dir is replaced by its link only when it is identical
# to the repo copy (diff -r); anything else is warned about and left alone.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGETS=("$HOME/.claude/skills" "$HOME/.claude-work/skills" "$HOME/.augment/skills")
# Vendored skills (vendor/<source>/skills/) go only where they were first installed.
VENDOR_TARGETS=("$HOME/.claude/skills")

link_skills() {  # <dir holding skill dirs> <target dir>...
    local src="$1" target skill name link
    shift
    for target in "$@"; do
        [ -d "$(dirname "$target")" ] || { echo "skip $target (no $(dirname "$target"))"; continue; }
        mkdir -p "$target"
        for skill in "$src"/*/; do
            skill="${skill%/}"
            name="$(basename "$skill")"
            link="$target/$name"
            if [ -L "$link" ]; then
                ln -sfn "$skill" "$link"
            elif [ -d "$link" ] && diff -rq "$link" "$skill" >/dev/null 2>&1; then
                rm -rf -- "$link"
                ln -s "$skill" "$link"
                echo "swap $link (was an identical copy)"
            elif [ -e "$link" ]; then
                echo "WARN $link exists, is not a link and differs from $skill; left alone"
                continue
            else
                ln -s "$skill" "$link"
            fi
            echo "ok   $link -> $skill"
        done
    done
}

link_skills "$REPO/skills" "${TARGETS[@]}"
for vendored in "$REPO"/vendor/*/skills; do
    [ -d "$vendored" ] && link_skills "$vendored" "${VENDOR_TARGETS[@]}"
done

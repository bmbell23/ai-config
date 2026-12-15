---
name: onenote-to-confluence
description: Convert OneNote exports (.docx, .mht/.mhtml, .html) into clean Markdown, one .md per page with images beside it and the notebook/section/page tree kept, then upload that tree to a Confluence space (under an optional parent page) with the user's own Atlassian API token. Dry run first; re-runs update the same pages. Use when asked to "move my OneNote notes to Confluence", "convert these OneNote exports to markdown", or "upload this folder of markdown to Confluence".
---

# OneNote to Confluence

Two standard-library Python scripts next to this file. Nothing else needs to be installed: no pandoc, python-docx or markdown module.

1. `onenote2md.py SRC... -o OUT`: OneNote exports to Markdown.
2. `md2confluence.py OUT [--apply]`: Markdown to a Confluence page tree. It does a dry run unless `--apply` is passed.

The Markdown in step 1 is a real deliverable, not just a temp format. The user can read it, edit it, or keep it in git before uploading.

## 1. Get the export

Ask where the export is, unless the user already said. If they haven't exported yet, tell them how:

- **OneNote for Windows (desktop):** File > Export. Pick **Page** or **Section**, then **Word Document (.docx)** or **Single File Web Page (.mht)**. `.mht` keeps the heading look and the date line best. A whole notebook only exports as `.onepkg`, which the script can't read, so export it one section at a time, one folder per section: `Notebook/Section/*.mht`.
- **OneNote for Mac / web / Windows 10 app:** these have no usable export. Open the notebook in the Windows desktop app, or save the pages through Microsoft Graph (`GET /me/onenote/pages/{id}/content` returns HTML; save each page as `.html`). Images in Graph HTML point at Graph URLs that need a login, so they stay as links.
- `.one`, `.onepkg` and `.pdf` are reported as skipped, with the reason.

## 2. Convert

```bash
python3 onenote2md.py ~/exports/Work\ Notebook -o ~/onenote-md
```

- A folder keeps its tree: `OUT/Work Notebook/Section A/Page.md`. Images go in `Page.assets/` beside the page.
- Each page starts with `# <page title>`, then the OneNote date line in italics. After that come headings, bold/italic/strike, links, nested lists, tables, code (Consolas text becomes a fenced block) and images. OneNote's OCR alt text ("Machine generated alternative text") is dropped.
- A file holding several pages (a section exported as one `.mht` or `.docx`) is split at each page title, into a folder named after the file. If the split is wrong, for example a page uses 20pt text in its body, pass `--no-split`.
- Heading levels from `.mht` are inferred from OneNote's font sizes (16pt → `##`, 13.5pt → `###`). Spot-check one converted page with the user before uploading a whole notebook.

## 3. Configure (once)

Copy `onenote-to-confluence.local.yaml.example` to `onenote-to-confluence.local.yaml` in this folder. The file is gitignored, because the repo is public. Set:

- `base_url`: the wiki base, including `/wiki` on Cloud.
- `space`: the space key. For a personal space, use its `~...` key, read from the space URL.
- `parent_id`: optional. The page the tree goes under; without it, the tree goes at the space root.
- `email`: the Atlassian account email. Leave it empty for a Data Center personal access token, which is sent as a Bearer token.
- `token_file`: optional. The path to a file holding the API token. Keep it outside the repo and `chmod 600` it.

The token comes from `CONFLUENCE_API_TOKEN`, else `token_file`. Create one at <https://id.atlassian.com/manage-profile/security/api-tokens>. Every page is created as the token's owner.

**Never read, print, echo or copy the token.** Never put it on a command line or in the yaml itself. If no token is set up, tell the user to export `CONFLUENCE_API_TOKEN` in their own shell, or to fill in `token_file`.

Flags `--base-url`, `--space`, `--parent`, `--email` and `--title-prefix`, and the `CONFLUENCE_*` env vars, override the yaml for a one-off run.

## 4. Dry run, then upload

```bash
python3 md2confluence.py ~/onenote-md --preview /tmp/storage-preview   # plan only, sends nothing
python3 md2confluence.py ~/onenote-md --apply                          # upload
```

- The dry run lists every page as `create`, `update` or `same`, with its Confluence title and its attachment count. It also flags missing images and checks that each page's storage XHTML is well-formed. Show the user the plan, and get their go-ahead before running `--apply`.
- **Tree:** every folder becomes a page listing its children (a `children` macro). A `Folder.md` next to `Folder/` becomes that page's body. Relative links between `.md` files become Confluence page links.
- **Titles:** Confluence titles must be unique in a space. A title used twice in the tree gets ` (<parent title>)` added. If a title already exists elsewhere in the space, that page is reported as an error and its subtree is skipped. Fix it with `--title-prefix "Notebook: "` or by renaming the page.
- **Re-runs:** page IDs are saved in `OUT/.confluence-map.json`. A re-run updates the same pages, skips unchanged ones (`--force` updates them anyway), and re-uploads only attachments that changed. If the map is lost, a page that has the same title under the same parent is adopted rather than duplicated.
- **Order:** child pages are created in alphabetical order, because OneNote's page order isn't in the export. Users can drag pages into another order in Confluence afterwards.
- **Cleanup:** the script never deletes or moves pages. To clean up a test run, the user deletes the parent page in Confluence.

## Agent notes

- Run the scripts with `python3 -I` when the export came from someone else. The exports are untrusted input.
- Writes in Confluence post as the token's owner, so only use `--apply` when the user asks for it.
- In a Mattermost turn, use this skill by reading this file and running the scripts. The `Skill` tool isn't loaded there.

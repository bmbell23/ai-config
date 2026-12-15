#!/usr/bin/env python3
"""md2confluence: upload a folder of Markdown pages to Confluence as a page tree.

    md2confluence.py PATH [--space KEY] [--parent ID] [--preview DIR] [--apply]

PATH is a folder or one .md file. Each .md becomes a page titled by its first
"# " line; each sub-folder becomes a parent page that lists its children (a
sibling <folder>.md, if any, is its body). Local images become attachments.
Dry run by default: prints the plan, sends nothing. --apply uploads.
PATH/.confluence-map.json remembers page IDs, so re-runs update the same pages
and skip unchanged ones. Standard library only.
"""
import argparse
import base64
import hashlib
import html
import json
import mimetypes
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

CONFIG = Path(__file__).resolve().with_name("onenote-to-confluence.local.yaml")
MAP = ".confluence-map.json"
LANG = {"python": "py", "python3": "py", "javascript": "js", "yaml": "yml", "sh": "bash", "shell": "bash",
        "console": "bash", "zsh": "bash", "c++": "cpp", "csharp": "c#", "cs": "c#", "ps1": "powershell",
        "html": "xml", "txt": "text", "plain": "text"}
FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})\s*([^`\s]*)")
HEAD = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
HR = re.compile(r"^ {0,3}([-*_])(?:\s*\1){2,}\s*$")
LIST = re.compile(r"^( *)([-*+]|\d{1,9}[.)])(?:( +)(.*))?$")
SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
LINK = re.compile(r"(!?)\[((?:\\.|[^\[\]\\])*)\]\(\s*(<[^>]*>|[^\s()]*(?:\([^\s()]*\)[^\s()]*)*)(?:\s+\"[^\"]*\")?\s*\)")
WRAP = '<r xmlns:ac="http://atlassian.com/content" xmlns:ri="http://atlassian.com/resource/identifier">%s</r>'


def esc(s):
    return html.escape(s, quote=True)


def unesc(s):
    return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", s)


# ---------- markdown -> storage format ----------

class Page:
    def __init__(self, path, titles):
        self.dir, self.titles, self.attachments, self.warnings = path.parent, titles, {}, []

    def image(self, alt, src):
        src = urllib.parse.unquote(src.strip("<>").strip())
        a = f' ac:alt="{esc(unesc(alt))}"' if alt else ""
        if re.match(r"(?i)https?://", src):
            return f'<ac:image{a}><ri:url ri:value="{esc(src)}"/></ac:image>'
        path = (self.dir / src).resolve()
        if not path.is_file():
            self.warnings.append(f"missing image {src}")
            return esc(f"[missing image: {src}]")
        name = next((n for n, p in self.attachments.items() if p == path), None)
        if name is None:
            base = re.sub(r"[^\w.-]+", "_", path.name) or "file"
            name, k = base, 2
            while name in self.attachments:
                name, k = f"{k}_{base}", k + 1
            self.attachments[name] = path
        return f'<ac:image{a}><ri:attachment ri:filename="{esc(name)}"/></ac:image>'

    def link(self, body, href):
        href = href.strip("<>").strip()
        if not re.match(r"(?i)[a-z][a-z0-9+.-]*:", href) and not href.startswith("#"):
            title = self.titles.get((self.dir / urllib.parse.unquote(href.split("#")[0])).resolve())
            if title:
                return f'<ac:link><ri:page ri:content-title="{esc(title)}"/><ac:link-body>{body}</ac:link-body></ac:link>'
        return f'<a href="{esc(href)}">{body}</a>'


def inline(text, pg, stash=None):
    top = stash is None
    stash = [] if top else stash

    def keep(s):
        stash.append(s)
        return f"\x00{len(stash) - 1}\x00"

    def code(m):
        c = m[2].replace("\n", " ")
        if c.startswith(" ") and c.endswith(" ") and c.strip():
            c = c[1:-1]
        return keep(f"<code>{esc(c)}</code>")

    text = re.sub(r"(?<!\\)(`+)(.+?)(?<!`)\1(?!`)", code, text, flags=re.S)
    text = text.replace("\x02", keep("<br/>"))
    text = re.sub(r"<br\s*/?>", lambda m: keep("<br/>"), text, flags=re.I)
    text = re.sub(r"\\([!-/:-@\[-`{-~])", lambda m: keep(esc(m[1])), text)
    text = re.sub(r"<(https?://[^\s>]+)>", lambda m: keep(f'<a href="{esc(m[1])}">{esc(m[1])}</a>'), text)
    text = LINK.sub(lambda m: keep(pg.image(m[2], m[3]) if m[1] else pg.link(inline(m[2], pg, stash), m[3])), text)
    text = esc(text).replace("\n", " ")
    for pat, rep in ((r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>"),
                     (r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", r"<strong>\1</strong>"),
                     (r"\*(?=\S)(.+?)(?<=\S)\*", r"<em>\1</em>"),
                     (r"(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)", r"<em>\1</em>"),
                     (r"~~(?=\S)(.+?)(?<=\S)~~", r'<span style="text-decoration: line-through;">\1</span>')):
        text = re.sub(pat, rep, text, flags=re.S)
    if top:
        while "\x00" in text:
            text = re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m[1])], text)
    return text


def indent(line):
    return len(line) - len(line.lstrip(" "))


def starts_block(line):
    return bool(FENCE.match(line) or HEAD.match(line) or HR.match(line) or line.lstrip().startswith(">")
                or LIST.match(line))


def cells(line):
    s = line.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def code_macro(lang, body):
    lang = LANG.get(lang, lang)
    p = f'<ac:parameter ac:name="language">{esc(lang)}</ac:parameter>' if lang else ""
    body = body.replace("]]>", "]]]]><![CDATA[>")
    return f'<ac:structured-macro ac:name="code">{p}<ac:plain-text-body><![CDATA[{body}]]></ac:plain-text-body></ac:structured-macro>'


def take_list(lines, i, pg):
    first = LIST.match(lines[i])
    ordered, items, n = first[2][0].isdigit(), [], len(lines)

    def item_start(line):  # None: not a new item here; False: ends this list; else the match
        m = LIST.match(line)
        if not m or HR.match(line) or (items and len(m[1]) >= items[-1][0]):
            return None
        return m if m[2][0].isdigit() == ordered else False

    while i < n:
        line = lines[i]
        if not line.strip():
            j = i + 1
            while j < n and not lines[j].strip():
                j += 1
            if j < n and items and (item_start(lines[j]) or indent(lines[j]) >= items[-1][0]):
                items[-1][1].extend([""] * (j - i))
                i = j
                continue
            break
        s = item_start(line)
        if s is False:
            break
        if s:
            gap = len(s[3]) if s[3] and len(s[3]) <= 4 else 1
            items.append([len(s[1]) + len(s[2]) + gap, [s[4] or ""]])
        elif indent(line) >= items[-1][0]:
            items[-1][1].append(line[items[-1][0]:])
        elif items[-1][1][-1].strip() and not starts_block(line):
            items[-1][1].append(line.strip())  # lazy continuation
        else:
            break
        i += 1
    out = []
    for _, body in items:
        prefix = ""
        task = re.match(r"\[([ xX])\]\s+", body[0])
        if task:
            body[0], prefix = body[0][task.end():], "&#9745; " if task[1] in "xX" else "&#9744; "
        inner = blocks(body, pg)
        if inner.startswith("<p>"):
            end = inner.index("</p>")
            inner = inner[3:end] + inner[end + 4:]
        out.append(f"<li>{prefix}{inner}</li>")
    tag = "ol" if ordered else "ul"
    return f"<{tag}>{''.join(out)}</{tag}>", i


def blocks(lines, pg):
    out, i, n = [], 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = FENCE.match(line)
        if m:
            ind, mark, lang = len(m[1]), m[2], m[3].lower()
            close = re.compile(rf"^ {{0,3}}{re.escape(mark[0])}{{{len(mark)},}}\s*$")
            body, i = [], i + 1
            while i < n and not close.match(lines[i]):
                body.append(lines[i][min(ind, indent(lines[i])):])
                i += 1
            out.append(code_macro(lang, "\n".join(body)))
            i += 1
            continue
        m = HEAD.match(line)
        if m:
            out.append(f"<h{len(m[1])}>{inline(m[2], pg)}</h{len(m[1])}>")
            i += 1
            continue
        if HR.match(line):
            out.append("<hr/>")
            i += 1
            continue
        if line.lstrip().startswith(">"):
            q = []
            while i < n and lines[i].strip() and (lines[i].lstrip().startswith(">") or q):
                q.append(re.sub(r"^\s*> ?", "", lines[i]))
                i += 1
            out.append(f"<blockquote>{blocks(q, pg)}</blockquote>")
            continue
        if ("|" in line and i + 1 < n and "-" in lines[i + 1] and SEP.match(lines[i + 1])
                and len(cells(line)) == len(cells(lines[i + 1]))):
            hdr, rows, i = cells(line), [], i + 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(cells(lines[i]))
                i += 1
            w = len(hdr)

            def row(cs, tag):
                return "<tr>" + "".join(f"<{tag}>{inline(c, pg)}</{tag}>" for c in (cs + [""] * w)[:w]) + "</tr>"
            out.append("<table><tbody>" + row(hdr, "th") + "".join(row(r, "td") for r in rows) + "</tbody></table>")
            continue
        if LIST.match(line):
            html_, i = take_list(lines, i, pg)
            out.append(html_)
            continue
        para = [line]
        i += 1
        while i < n and lines[i].strip() and not starts_block(lines[i]):
            para.append(lines[i])
            i += 1
        parts = []
        for j, l in enumerate(para):
            s = l.strip()
            hard = j < len(para) - 1 and (l.endswith("  ") or (s.endswith("\\") and not s.endswith("\\\\")))
            parts.append((s[:-1] if s.endswith("\\") and hard else s) + ("\x02" if hard else ""))
        out.append(f"<p>{inline(chr(10).join(parts), pg)}</p>")
    return "".join(out)


def first_title(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            m = re.match(r"^#\s+(.+?)\s*#*\s*$", line)
            return unesc(m[1]) if m else None
    return None


def render(path, titles):
    lines = path.read_text(encoding="utf-8").splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and re.match(r"^#\s+", lines[0]):
        lines.pop(0)
    pg = Page(path, titles)
    return blocks(lines, pg), pg


# ---------- tree ----------

def collect(root):
    nodes = []

    def walk(d, parent):
        entries = sorted(d.iterdir(), key=lambda p: p.name.lower())
        dirs = [p for p in entries if p.is_dir() and not p.name.startswith(".") and not p.name.endswith(".assets")]
        names = {p.name for p in dirs}
        for p in entries:
            if p.is_file() and p.suffix.lower() == ".md" and p.stem not in names:
                nodes.append({"rel": p.relative_to(base).as_posix(), "path": p, "parent": parent, "folder": False})
        for sub in dirs:
            body = d / (sub.name + ".md")
            rel = sub.relative_to(base).as_posix() + "/"
            nodes.append({"rel": rel, "path": body if body.is_file() else None, "name": sub.name, "parent": parent,
                          "folder": True})
            walk(sub, rel)

    if root.is_file():
        base = root.parent
        nodes.append({"rel": root.name, "path": root, "parent": None, "folder": False})
    else:
        base = root
        walk(root, None)
    return nodes


def assign_titles(nodes, prefix):
    by_rel = {nd["rel"]: nd for nd in nodes}
    for nd in nodes:
        t = first_title(nd["path"]) if nd["path"] else None
        nd["title"] = prefix + (t or nd.get("name") or nd["path"].stem)
        nd["base"] = nd["title"]
    counts = {}
    for nd in nodes:
        counts[nd["title"]] = counts.get(nd["title"], 0) + 1
    seen = set()
    for nd in nodes:  # Confluence titles are unique per space: qualify duplicates by their parent
        if counts[nd["title"]] > 1 and nd["parent"]:
            nd["title"] = f"{nd['title']} ({by_rel[nd['parent']]['base']})"
        t, k = nd["title"], 2
        while nd["title"] in seen:
            nd["title"], k = f"{t} ({k})", k + 1
        seen.add(nd["title"])


def sha(*parts):
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode())
        h.update(b"\0")
    return h.hexdigest()


# ---------- Confluence REST (v1: works on Cloud and Data Center) ----------

class Confluence:
    def __init__(self, base, email, token):
        self.api = base + "/rest/api"
        self.auth = ("Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()) if email else "Bearer " + token

    def call(self, method, path, params=None, body=None, data=None, headers=None, ok404=False):
        url = self.api + path + ("?" + urllib.parse.urlencode(params) if params else "")
        h = {"Authorization": self.auth, "Accept": "application/json"}
        if body is not None:
            data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
        h.update(headers or {})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=h), timeout=120) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if ok404 and e.code == 404:
                return None
            raise RuntimeError(f"{method} {path}: HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}") from None

    def get(self, pid):
        return self.call("GET", f"/content/{pid}", {"expand": "version,ancestors"}, ok404=True)

    def find(self, space, title):
        r = self.call("GET", "/content", {"spaceKey": space, "title": title, "type": "page", "expand": "version,ancestors"})
        return (r.get("results") or [None])[0]

    def create(self, space, title, parent, storage):
        d = {"type": "page", "title": title, "space": {"key": space},
             "body": {"storage": {"value": storage, "representation": "storage"}}}
        if parent:
            d["ancestors"] = [{"id": str(parent)}]
        return self.call("POST", "/content", body=d)["id"]

    def update(self, pid, title, storage, version):
        self.call("PUT", f"/content/{pid}", body={
            "id": pid, "type": "page", "title": title, "version": {"number": version, "message": "md2confluence"},
            "body": {"storage": {"value": storage, "representation": "storage"}}})

    def attach(self, pid, path, name):
        b = uuid.uuid4().hex
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        data = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n").encode() + path.read_bytes() + (
                f'\r\n--{b}\r\nContent-Disposition: form-data; name="minorEdit"\r\n\r\ntrue\r\n--{b}--\r\n').encode()
        self.call("PUT", f"/content/{pid}/child/attachment", data=data,
                  headers={"Content-Type": f"multipart/form-data; boundary={b}", "X-Atlassian-Token": "no-check"})


# ---------- main ----------

def load_config(path):
    if not path or not path.is_file():
        return {}
    text = path.read_text()
    try:
        import yaml
        return yaml.safe_load(text) or {}
    except ImportError:
        cfg = {}
        for line in text.splitlines():
            line = re.sub(r"\s+#.*$", "", line).strip()
            if line and not line.startswith("#") and ":" in line:
                k, v = line.split(":", 1)
                cfg[k.strip()] = v.strip().strip("'\"")
        return cfg


def main():
    ap = argparse.ArgumentParser(description="Upload a folder of Markdown pages to Confluence (dry run unless --apply).")
    ap.add_argument("path", type=Path, help="folder of .md pages (sub-folders become parent pages) or one .md file")
    ap.add_argument("--base-url", help="Confluence base URL, e.g. https://example.atlassian.net/wiki")
    ap.add_argument("--space", help="space key")
    ap.add_argument("--parent", dest="parent_id", help="page ID to put the tree under (default: space root)")
    ap.add_argument("--email", help="Atlassian account email (Cloud basic auth); omit for a Data Center bearer token")
    ap.add_argument("--title-prefix", help="prefix every page title, e.g. 'Ops notes: '")
    ap.add_argument("--config", type=Path, default=CONFIG, help=f"settings file (default {CONFIG.name} next to this script)")
    ap.add_argument("--preview", type=Path, help="also write each page's storage-format XHTML to this folder")
    ap.add_argument("--force", action="store_true", help="update pages even if unchanged since the last upload")
    ap.add_argument("--apply", action="store_true", help="really upload (default: dry run)")
    a = ap.parse_args()
    cfg = load_config(a.config)

    def setting(key, env):
        v = getattr(a, key, None) or os.environ.get(env) or cfg.get(key)
        return str(v).strip() if v not in (None, "") else ""

    base = setting("base_url", "CONFLUENCE_BASE_URL").rstrip("/")
    space, parent = setting("space", "CONFLUENCE_SPACE"), setting("parent_id", "CONFLUENCE_PARENT_ID")
    email = setting("email", "CONFLUENCE_EMAIL")
    prefix = a.title_prefix if a.title_prefix is not None else str(cfg.get("title_prefix") or "")
    if not base or not space:
        sys.exit("md2confluence: set base_url and space (flags, CONFLUENCE_* env, or the local yaml)")
    root = a.path.resolve()
    if not root.exists():
        sys.exit(f"md2confluence: {a.path} not found")
    nodes = collect(root)
    assign_titles(nodes, prefix)
    titles = {nd["path"].resolve(): nd["title"] for nd in nodes if nd["path"]}
    map_path = (root if root.is_dir() else root.parent) / MAP
    state = json.loads(map_path.read_text()) if map_path.is_file() else {}
    known = state.setdefault(f"{base}|{space}", {})

    bad, counts = 0, {"create": 0, "update": 0, "same": 0}
    print(f"Target: {base} space {space}" + (f" under page {parent}" if parent else " (space root)")
          + ("" if a.apply else "   [dry run: nothing is sent]"))
    for nd in nodes:
        storage, pg = render(nd["path"], titles) if nd["path"] else ("", None)
        if nd["folder"]:
            storage += '<ac:structured-macro ac:name="children"/>'
        nd["storage"], nd["files"] = storage, (pg.attachments if pg else {})
        try:
            ET.fromstring(WRAP % storage)
        except ET.ParseError as e:
            print(f"  ERROR   {nd['rel']}: storage XHTML is not well-formed ({e})")
            nd["bad"], bad = True, bad + 1
            continue
        nd["fsha"] = {n: sha(p.read_bytes()) for n, p in nd["files"].items()}
        nd["sha"] = sha(nd["title"], storage, nd["parent"], json.dumps(nd["fsha"], sort_keys=True))
        e = known.get(nd["rel"])
        nd["action"] = "create" if not e else "same" if e["sha"] == nd["sha"] and not a.force else "update"
        counts[nd["action"]] += 1
        extra = f"  (+{len(nd['files'])} attachments)" if nd["files"] else ""
        for w in pg.warnings if pg else []:
            extra += f"  WARNING: {w}"
        print(f"  {nd['action']:7} {nd['rel']}  ->  \"{nd['title']}\"{extra}")
        if a.preview:
            out = a.preview / (nd["rel"].rstrip("/") + (".folder" if nd["folder"] else "") + ".storage.xml")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(storage, encoding="utf-8")
    print(f"{counts['create']} to create, {counts['update']} to update, {counts['same']} unchanged, {bad} errors")
    if not a.apply:
        print("Dry run. Re-run with --apply to upload.")
        return 1 if bad else 0

    token = os.environ.get("CONFLUENCE_API_TOKEN", "").strip()
    if not token and cfg.get("token_file"):
        tf = Path(str(cfg["token_file"])).expanduser()
        token = tf.read_text().strip() if tf.is_file() else ""
    if not token:
        sys.exit("md2confluence: no API token (set CONFLUENCE_API_TOKEN or token_file in the local yaml)")
    api = Confluence(base, email, token)
    ids = {}
    for nd in nodes:
        rel = nd["rel"]
        if nd.get("bad"):
            continue
        if nd["parent"] and nd["parent"] not in ids:
            print(f"  skip    {rel}: its parent page wasn't uploaded")
            continue
        want_parent = ids[nd["parent"]] if nd["parent"] else parent
        e = known.get(rel)
        if nd["action"] == "same":
            ids[rel] = e["id"]
            continue
        try:
            page = api.get(e["id"]) if e else None
            if page is None:
                page = api.find(space, nd["title"])
                if page:
                    anc = page.get("ancestors") or []
                    if str(anc[-1]["id"] if anc else "") != str(want_parent or ""):
                        print(f"  ERROR   {rel}: \"{nd['title']}\" already exists elsewhere in {space} "
                              f"(page {page['id']}); rename it or use --title-prefix")
                        bad += 1
                        continue
            if page:
                pid, act = page["id"], "updated"
                api.update(pid, nd["title"], nd["storage"], page["version"]["number"] + 1)
            else:
                pid, act = api.create(space, nd["title"], want_parent, nd["storage"]), "created"
            old = (e or {}).get("files", {}) if act == "updated" else {}
            for name, path in nd["files"].items():
                if old.get(name) != nd["fsha"][name]:
                    api.attach(pid, path, name)
        except RuntimeError as err:
            print(f"  ERROR   {rel}: {err}")
            bad += 1
            continue
        ids[rel] = pid
        known[rel] = {"id": pid, "title": nd["title"], "sha": nd["sha"], "files": nd["fsha"]}
        map_path.write_text(json.dumps(state, indent=1, sort_keys=True))
        print(f"  {act:7} {rel}  ->  {base}/pages/viewpage.action?pageId={pid}")
    print(f"Done, {bad} errors. Page IDs are kept in {map_path}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""onenote2md: OneNote exports (.docx, .mht/.mhtml, .html/.htm) to Markdown.

    onenote2md.py SRC [SRC ...] -o OUTDIR [--no-split]

SRC is an exported file or a folder of them. A folder keeps its tree under
OUTDIR/<folder name>/ (notebook/section/...). Each page becomes <name>.md with
its images in <name>.assets/. A file that holds several pages (a section
exported as one .mht or .docx) becomes a folder with one .md per page, split at
each page title. The first line of every page is "# <page title>".
Standard library only.
"""
import argparse
import base64
import email
import email.policy
import os
import posixpath
import re
import sys
import urllib.parse
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

SUPPORTED = {".docx", ".mht", ".mhtml", ".html", ".htm"}
UNSUPPORTED = {
    ".one": "OneNote's own section file: open it in OneNote and export the pages or section as .docx or .mht",
    ".onepkg": "a packed notebook: open it in OneNote and export each section as .docx or .mht",
    ".onetoc2": "a notebook table of contents (no page content)",
    ".pdf": "a PDF keeps no structure: export the page as .docx or .mht instead",
}
VOID = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "wbr", "source"}
SKIP = {"head", "script", "style", "title", "meta", "link", "xml", "noscript", "template"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
LISTS = {"ul", "ol"}
BLOCK = HEADINGS | LISTS | {
    "p", "div", "li", "table", "pre", "blockquote", "hr", "html", "body", "section", "article",
    "main", "header", "footer", "center", "figure", "figcaption", "dl", "dt", "dd", "address",
    "nav", "aside", "x-title"}
MONO = ("consolas", "courier", "monospace", "lucida console", "menlo", "monaco", "source code", "cascadia")
# OneNote's built-in heading colors (Heading 1-6); the page title is ~20pt, dates are #767676.
HEAD_COLORS = {"#1e4e79", "#2e75b5", "#1f3763", "#2f5496"}
DATE_RE = re.compile(r"(?i)\b(mon|tues|wednes|thurs|fri|satur|sun)day\b|\b(january|february|march|april|may|june|"
                     r"july|august|september|october|november|december)\b|\b\d{1,2}:\d{2}\b")
BR = "\x01"


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs=None):
        self.tag, self.attrs, self.children, self.parent = tag, dict(attrs or {}), [], None

    def add(self, child):
        if isinstance(child, Node):
            child.parent = self
        self.children.append(child)
        return child

    def text(self):
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)

    def find(self, tag):
        for c in self.children:
            if isinstance(c, Node):
                if c.tag == tag:
                    return c
                hit = c.find(tag)
                if hit is not None:
                    return hit
        return None

    def has(self, tags):
        return any(isinstance(c, Node) and (c.tag in tags or c.has(tags)) for c in self.children)


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = self.cur = Node("#root")

    def handle_starttag(self, tag, attrs):
        n = self.cur.add(Node(tag, {k: v or "" for k, v in attrs}))
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.add(Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.add(data)


def parse_html(text):
    t = _Tree()
    t.feed(text)
    t.close()
    return t.root


# ---------- styles ----------

def style(n):
    out = {}
    for decl in n.attrs.get("style", "").split(";"):
        if ":" in decl:
            k, v = decl.split(":", 1)
            out[k.strip().lower()] = v.strip().strip("'\"").lower()
    return out


def pt(v):
    m = re.match(r"\s*([\d.]+)\s*(pt|px)?", v or "")
    if not m:
        return None
    try:
        x = float(m[1])
    except ValueError:
        return None
    return round(x * 0.75, 1) if m[2] == "px" else x


def is_mono(st):
    return any(f in st.get("font-family", "") for f in MONO)


def text_styles(n, inh=None):
    """The merged style of every non-blank text run under n."""
    st = dict(inh or {})
    st.update(style(n))
    if n.tag in ("code", "tt", "pre", "kbd", "samp"):
        st["font-family"] = "monospace"
    for c in n.children:
        if isinstance(c, str):
            if c.strip():
                yield st
        elif c.tag not in SKIP:
            yield from text_styles(c, st)


def uniform(n, fn):
    vals = {fn(s) for s in text_styles(n)}
    return vals.pop() if len(vals) == 1 else None


# ---------- markdown helpers ----------

def esc(s):
    s = s.replace("\\", "\\\\")
    s = re.sub(r"([`*\[\]<])", r"\\\1", s)
    s = re.sub(r"(?<![0-9A-Za-z])_|_(?![0-9A-Za-z])", r"\\_", s)
    return s.replace("~~", "\\~\\~")


def esc_start(line):
    line = re.sub(r"^(#|>|[-+](?=\s))", r"\\\1", line)
    return re.sub(r"^(\d+)([.)])(?=\s|$)", r"\1\\\2", line)


def mdurl(u):
    return urllib.parse.quote(u, safe="/:#?&=%@+,;~!$*'")


def code_span(t):
    t = " ".join(t.replace("\xa0", " ").split())
    if not t:
        return ""
    n = max([0] + [len(m) for m in re.findall(r"`+", t)]) + 1
    pad = " " if t.startswith("`") or t.endswith("`") else ""
    return f"{'`' * n}{pad}{t}{pad}{'`' * n}"


def fence(text, lang=""):
    n = max([3] + [len(m) + 1 for m in re.findall(r"`{3,}", text)])
    return f"{'`' * n}{lang}\n{text.rstrip()}\n{'`' * n}"


def wrap(inner, flags):
    core = inner.strip()
    if not core or not flags & {"b", "i", "s"}:
        return inner
    lead, trail = inner[:len(inner) - len(inner.lstrip())], inner[len(inner.rstrip()):]
    if "i" in flags:
        mark = "_" if "b" in flags else "*"
        core = f"{mark}{core}{mark}"
    if "b" in flags:
        core = f"**{core}**"
    if "s" in flags:
        core = f"~~{core}~~"
    return lead + core + trail


def para(s):
    s = s.replace("****", "").replace("~~~~", "")
    lines = [esc_start(" ".join(line.split())) for line in s.split(BR)]
    return "\\\n".join(line for line in lines if line)


def raw(n, pre=False):
    out = []
    for c in n.children:
        if isinstance(c, str):
            out.append(c if pre else c.replace("\r", "").replace("\n", " "))
        elif c.tag == "br":
            out.append("\n")
        elif c.tag not in SKIP:
            out.append(raw(c, pre))
    return "".join(out).replace("\xa0", " ").replace("\t", "    ")


def merge(items):
    """Join consecutive code-styled paragraphs into one fenced block."""
    out = []
    for kind, txt in items:
        if kind == "codeline":
            if out and out[-1][0] == "codelines":
                out[-1][1].append(txt)
            else:
                out.append(["codelines", [txt]])
        else:
            out.append([kind, txt])
    return [("code", fence("\n".join(t.rstrip() for t in txt))) if kind == "codelines" else (kind, txt)
            for kind, txt in out]


def render(items):
    return "\n\n".join(txt for _, txt in merge(items) if txt)


# ---------- HTML tree -> markdown ----------

class Md:
    def __init__(self, resolve_img):
        self.resolve_img = resolve_img
        self.depth = 0  # >0 inside lists/tables: no heading or title guessing there

    def blocks(self, node):
        items, buf = [], []

        def flush():
            t = para("".join(buf))
            buf.clear()
            if t:
                items.append(("p", t))

        for c in node.children:
            if isinstance(c, Node) and c.tag in SKIP:
                continue
            if isinstance(c, str) or c.tag not in BLOCK:
                buf.append(self.inline_one(c, frozenset()))
            else:
                flush()
                items.extend(self.block(c))
        flush()
        return items

    def block(self, n):
        t = n.tag
        if t in LISTS or t == "table":
            self.depth += 1
            try:
                return [("list", self.list_md(n))] if t in LISTS else [("table", self.table_md(n))]
            finally:
                self.depth -= 1
        if t == "pre":
            return [("code", fence(raw(n, pre=True)))]
        if t == "hr":
            return [("hr", "---")]
        if t == "blockquote":
            inner = render(self.blocks(n))
            return [("quote", "\n".join("> " + l if l else ">" for l in inner.split("\n")))] if inner else []
        if t == "x-title":
            txt = " ".join(n.text().split())
            return [("title", txt)] if txt else []
        if t in HEADINGS:
            txt = para(self.styled(n, heading=True))
            return [("h", "#" * min(int(t[1]) + 1, 6) + " " + txt)] if txt else []
        if t in ("p", "li", "dt", "dd", "address", "figcaption"):
            return self.para_block(n)
        return self.blocks(n)

    def para_block(self, n):
        if n.has(BLOCK):
            return self.blocks(n)
        plain = " ".join(n.text().split())
        if not plain and not n.has({"img"}):
            return []
        if plain and uniform(n, is_mono) is True:
            return [("codeline", raw(n))]
        if plain and self.depth == 0 and len(plain) <= 200:
            size = uniform(n, lambda s: pt(s.get("font-size")))
            color = uniform(n, lambda s: s.get("color", ""))
            if size:
                if size >= 19:
                    return [("title", plain)]
                level = 2 if size >= 15.5 else 3 if size >= 13 else 4 if size >= 11.5 and color in HEAD_COLORS else 0
                if level:
                    return [("h", "#" * level + " " + para(self.styled(n, heading=True)))]
            if color == "#767676" and len(plain) < 60 and DATE_RE.search(plain):
                return [("date", plain)]
        txt = para(self.styled(n))
        return [("p", txt)] if txt else []

    def flags(self, n):
        st, t, f = style(n), n.tag, set()
        if t in ("b", "strong") or st.get("font-weight", "") in ("bold", "bolder", "600", "700", "800", "900"):
            f.add("b")
        if t in ("i", "em", "cite", "var") or st.get("font-style") == "italic":
            f.add("i")
        if t in ("s", "strike", "del") or "line-through" in st.get("text-decoration", ""):
            f.add("s")
        if t in ("code", "tt", "kbd", "samp") or is_mono(st):
            f.add("c")
        return f

    def styled(self, n, heading=False):
        f = self.flags(n) - {"c"}
        if heading:
            f.discard("b")
        return wrap(self.inline(n, frozenset(f)), f)

    def inline(self, n, fmt):
        return "".join(self.inline_one(c, fmt) for c in n.children)

    def inline_one(self, c, fmt):
        if isinstance(c, str):
            return esc(re.sub(r"\s+", " ", c))
        t = c.tag
        if t in SKIP:
            return ""
        if t == "br":
            return BR
        if t == "img":
            return self.img(c)
        if t == "a":
            inner = self.inline(c, fmt).strip()
            href = (c.attrs.get("href") or "").strip()
            if not href or href.startswith("#") or href.lower().startswith("javascript:"):
                return inner
            return f"[{inner or esc(href)}]({mdurl(href)})"
        new = self.flags(c) - fmt
        if "c" in new:
            return code_span(c.text())
        return wrap(self.inline(c, fmt | new), new)

    def img(self, n):
        src = (n.attrs.get("src") or "").strip()
        alt = " ".join((n.attrs.get("alt") or "").split())
        if alt.lower().startswith("machine generated alternative text"):
            alt = ""  # OneNote's OCR dump
        target = self.resolve_img(src) if src else None
        if not target:
            return f"*\\[image not in export: {esc(src or alt or '?')}\\]*"
        return f"![{esc(alt[:100])}]({mdurl(target)})"

    def list_md(self, n):
        ordered, items = n.tag == "ol", []
        for c in n.children:
            if isinstance(c, str):
                if c.strip():
                    items.append([esc(" ".join(c.split())), []])
                continue
            if c.tag in SKIP:
                continue
            if c.tag in LISTS:  # OneNote nests a sub-list as the sibling of its <li>
                sub = self.list_md(c)
                if items:
                    items[-1][1].append(sub)
                else:
                    items.append(["", [sub]])
                continue
            if c.tag == "li" and not c.has(BLOCK):
                parts = [("p", para(self.styled(c)))]
            elif c.tag in BLOCK:
                parts = self.blocks(c) if c.tag == "li" else self.block(c)
            else:
                parts = [("p", para(self.inline_one(c, frozenset())))]
            text, nested = [], []
            for kind, txt in merge(parts):
                if kind in ("p", "h", "title", "date") and not nested:
                    text.append(txt.lstrip("#").strip() if kind == "h" else txt)
                elif txt:
                    nested.append(txt)
            items.append(["\\\n".join(t for t in text if t), nested])
        lines = []
        for i, (text, nested) in enumerate(items):
            marker = f"{i + 1}." if ordered else "-"
            pad = " " * (len(marker) + 1)
            first, *rest = text.split("\n") if text else [""]
            lines.append(f"{marker} {first}".rstrip())
            lines += [pad + l if l.strip() else "" for l in rest]
            for sub in nested:
                lines += [pad + l if l.strip() else "" for l in sub.split("\n")]
        return "\n".join(lines)

    def table_md(self, n):
        def rows(x):
            for c in x.children:
                if isinstance(c, Node):
                    if c.tag == "tr":
                        yield c
                    elif c.tag != "table":
                        yield from rows(c)

        grid = []
        for tr in rows(n):
            cells = [c for c in tr.children if isinstance(c, Node) and c.tag in ("td", "th")]
            if cells:
                grid.append([self.cell(c) for c in cells])
        if not grid:
            return ""
        w = max(len(r) for r in grid)
        grid = [r + [""] * (w - len(r)) for r in grid]
        out = ["| " + " | ".join(grid[0]) + " |", "|" + "|".join(["---"] * w) + "|"]
        return "\n".join(out + ["| " + " | ".join(r) + " |" for r in grid[1:]])

    def cell(self, c):
        parts = [txt for _, txt in merge(self.blocks(c)) if txt]
        s = "<br>".join(p.replace("\\\n", "<br>").replace("\n", "<br>") for p in parts)
        return s.replace("|", "\\|")


def split_pages(items, no_split):
    pages, cur = [], None
    for kind, txt in merge(items):
        if kind == "title":
            if cur is not None and not cur["title"] and not cur["body"]:
                cur["title"] = txt
                continue
            if cur is not None and no_split:
                cur["body"].append("## " + esc(txt))
                continue
            cur = {"title": txt, "dates": [], "body": []}
            pages.append(cur)
            continue
        if cur is None:
            cur = {"title": None, "dates": [], "body": []}
            pages.append(cur)
        if kind == "date" and not cur["body"]:
            cur["dates"].append(txt)
            continue
        cur["body"].append(esc(txt) if kind == "date" else txt)
    return pages or [{"title": None, "dates": [], "body": []}]


def page_md(p):
    out = [f"# {esc(p['title'])}"]
    if p["dates"]:
        out.append("*" + esc(" ".join(p["dates"])) + "*")
    return "\n\n".join(out + p["body"]) + "\n"


# ---------- inputs ----------

class Assets:
    def __init__(self):
        self.files = {}

    def add(self, name, data):
        name = re.sub(r"[^\w.-]+", "_", posixpath.basename(name.replace("\\", "/"))).strip("._")[:80] or "image"
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        cand, k = name, 2
        while cand in self.files and self.files[cand] != data:
            cand = f"{stem}_{k}{dot}{ext}"
            k += 1
        self.files[cand] = data
        return "asset:" + cand


def data_uri(src, assets):
    m = re.match(r"data:image/([\w.+-]+)?(?:;[^,]*)?;base64,(.*)", src, re.S)
    if not m:
        return None
    ext = {"jpeg": "jpg", "svg+xml": "svg"}.get(m[1] or "png", m[1] or "png")
    return assets.add(f"image{len(assets.files) + 1}.{ext}", base64.b64decode(m[2]))


def read_mht(path):
    with open(path, "rb") as f:
        msg = email.message_from_binary_file(f, policy=email.policy.default)
    html, base, res = None, "", {}
    for part in msg.walk():
        if part.is_multipart():
            continue
        loc = (part.get("Content-Location") or "").strip()
        if part.get_content_type() == "text/html" and html is None:
            try:
                html = part.get_content()
            except Exception:
                html = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
            base = loc
            continue
        data = part.get_payload(decode=True)
        if data is None:
            continue
        cid = (part.get("Content-ID") or "").strip().strip("<>")
        for k in (loc, urllib.parse.unquote(loc), cid and "cid:" + cid):
            if k:
                res[k] = data
        if loc:
            res.setdefault("name:" + posixpath.basename(urllib.parse.unquote(loc).replace("\\", "/")).lower(), data)
    if html is None:
        raise ValueError("no text/html part in the archive")
    return html, base, res


def read_text(path):
    data = path.read_bytes()
    m = re.search(rb"charset=[\"']?([\w-]+)", data[:4096])
    for enc in ([m[1].decode()] if m else []) + ["utf-8", "cp1252"]:
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", "replace")


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


class Docx:
    """A .docx as the same Node tree an HTML export gives (runs keep their fonts, sizes and colors)."""

    def __init__(self, path, assets):
        self.z = zipfile.ZipFile(path)
        self.names = set(self.z.namelist())
        self.assets = assets
        self.rels, self.styles, self.nums = {}, {}, {}
        rx = self.xml("word/_rels/document.xml.rels")
        for r in rx if rx is not None else []:
            self.rels[r.get("Id")] = r.get("Target") or ""
        sx = self.xml("word/styles.xml")
        for s in sx.iter(W + "style") if sx is not None else []:
            nm = s.find(W + "name")
            self.styles[s.get(W + "styleId")] = (nm.get(W + "val") if nm is not None else "").lower()
        nx = self.xml("word/numbering.xml")
        if nx is not None:
            absd = {}
            for a in nx.findall(W + "abstractNum"):
                lv = {}
                for l in a.findall(W + "lvl"):
                    f = l.find(W + "numFmt")
                    lv[l.get(W + "ilvl")] = f.get(W + "val") if f is not None else "bullet"
                absd[a.get(W + "abstractNumId")] = lv
            for num in nx.findall(W + "num"):
                a = num.find(W + "abstractNumId")
                if a is not None:
                    self.nums[num.get(W + "numId")] = absd.get(a.get(W + "val"), {})

    def xml(self, name):
        return ET.fromstring(self.z.read(name)) if name in self.names else None

    def tree(self):
        root = Node("body")
        self.blocks(self.xml("word/document.xml").find(W + "body"), root)
        return root

    def blocks(self, el, node):
        stack = []  # [(ilvl, list node)]
        for c in el:
            if c.tag == W + "sdt":
                sc = c.find(W + "sdtContent")
                if sc is not None:
                    self.blocks(sc, node)
                continue
            if c.tag == W + "tbl":
                stack = []
                node.add(self.table(c))
                continue
            if c.tag != W + "p":
                continue
            p, num = self.para(c)
            if num is None:
                stack = []
                node.add(p)
                continue
            lvl, tag = num
            p.tag = "li"
            while stack and (stack[-1][0] > lvl or (stack[-1][0] == lvl and stack[-1][1].tag != tag)):
                stack.pop()
            if not stack or stack[-1][0] < lvl:
                parent = stack[-1][1].children[-1] if stack and stack[-1][1].children else node
                stack.append((lvl, parent.add(Node(tag))))
            stack[-1][1].add(p)

    def para(self, p):
        ppr = p.find(W + "pPr")
        sid, num = "", None
        if ppr is not None:
            ps = ppr.find(W + "pStyle")
            sid = ps.get(W + "val") if ps is not None else ""
            npr = ppr.find(W + "numPr")
            if npr is not None:
                nid, il = npr.find(W + "numId"), npr.find(W + "ilvl")
                nid = nid.get(W + "val") if nid is not None else None
                lvl = int(il.get(W + "val") or 0) if il is not None else 0
                if nid and nid != "0":
                    fmt = self.nums.get(nid, {}).get(str(lvl), "bullet")
                    num = (lvl, "ul" if fmt in ("bullet", "none") else "ol")
        sname = self.styles.get(sid, sid.lower())
        m = re.match(r"heading\s*(\d)", sname)
        tag = "x-title" if sname == "title" else f"h{m[1]}" if m and num is None else "p"
        mono = any(k in sname for k in ("code", "preformatted", "source"))
        n = Node(tag, {"style": "font-family:monospace" if mono else ""})
        self.inline(p, n)
        return n, num

    def inline(self, el, node):
        for c in el:
            if c.tag == W + "r":
                self.run(c, node)
            elif c.tag == W + "hyperlink":
                href = self.rels.get(c.get(R + "id") or "")
                self.inline(c, node.add(Node("a", {"href": href} if href else {})))
            elif c.tag in (W + "smartTag", W + "ins", W + "sdt", W + "sdtContent", W + "fldSimple", W + "customXml"):
                self.inline(c, node)

    def run(self, r, node):
        rpr, st = r.find(W + "rPr"), []
        if rpr is not None:
            def on(tag):
                e = rpr.find(W + tag)
                return e is not None and (e.get(W + "val") or "true") not in ("0", "false", "none")
            if on("b"):
                st.append("font-weight:bold")
            if on("i"):
                st.append("font-style:italic")
            if on("strike") or on("dstrike"):
                st.append("text-decoration:line-through")
            f = rpr.find(W + "rFonts")
            if f is not None:
                fam = " ".join(filter(None, (f.get(W + "ascii"), f.get(W + "hAnsi")))).lower()
                if fam:
                    st.append("font-family:" + fam)
            sz = rpr.find(W + "sz")
            if sz is not None and (sz.get(W + "val") or "").isdigit():
                st.append(f"font-size:{int(sz.get(W + 'val')) / 2}pt")
            col = rpr.find(W + "color")
            if col is not None and re.fullmatch(r"[0-9A-Fa-f]{6}", col.get(W + "val") or ""):
                st.append("color:#" + col.get(W + "val").lower())
        span = node.add(Node("span", {"style": ";".join(st)}))
        for c in r:
            if c.tag == W + "t":
                span.add(c.text or "")
            elif c.tag == W + "tab":
                span.add("\t")
            elif c.tag in (W + "br", W + "cr"):
                span.add(Node("br"))
            elif c.tag in (W + "drawing", W + "pict", W + "object"):
                self.image(c, span)

    def image(self, el, span):
        alt = ""
        for e in el.iter():
            if e.tag.endswith("}docPr"):
                alt = e.get("descr") or e.get("title") or ""
            rid = e.get(R + "embed") or (e.get(R + "id") if e.tag.endswith("}imagedata") else None)
            target = self.rels.get(rid or "")
            if target:
                zpath = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("word", target))
                if zpath in self.names:
                    span.add(Node("img", {"src": self.assets.add(zpath, self.z.read(zpath)), "alt": alt}))
                return

    def table(self, tbl):
        t = Node("table")
        for tr in tbl.findall(W + "tr"):
            row = t.add(Node("tr"))
            for tc in tr.findall(W + "tc"):
                self.blocks(tc, row.add(Node("td")))
        return t


# ---------- driver ----------

def safe_file(title):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", title).strip(" .")[:100] or "Untitled"


def convert(path, outdir, no_split=False):
    assets, ext = Assets(), path.suffix.lower()
    head = None
    if ext == ".docx":
        root = Docx(path, assets).tree()

        def resolve(src):
            return src if src.startswith("asset:") or re.match(r"(?i)https?://", src) else None
    else:
        if ext in (".mht", ".mhtml"):
            text, base, res = read_mht(path)
        else:
            text, base, res = read_text(path), None, {}
        root = parse_html(text)
        t = root.find("title")
        head = " ".join(t.text().split()) if t is not None else None

        def resolve(src):
            if src.startswith("data:"):
                return data_uri(src, assets)
            uq = urllib.parse.unquote(src)
            name = posixpath.basename(uq.replace("\\", "/"))
            for k in (src, uq, urllib.parse.urljoin(base, src) if base else None, "name:" + name.lower()):
                if k and k in res:
                    return assets.add(name, res[k])
            if re.match(r"(?i)https?://", src):
                return src
            local = path.parent / uq.replace("file://", "")
            if not base and local.is_file():
                return assets.add(name, local.read_bytes())
            return None

    body = root.find("body") or root
    pages = split_pages(Md(resolve).blocks(body), no_split)
    if len(pages) == 1:
        pages[0]["title"] = pages[0]["title"] or head or path.stem
        targets = [(pages[0], outdir / f"{safe_file(path.stem)}.md")]
    else:
        pages[0]["title"] = pages[0]["title"] or head or "Untitled"
        targets, seen = [], {}
        folder = outdir if outdir.name == safe_file(path.stem) else outdir / safe_file(path.stem)
        for p in pages:
            name = safe_file(p["title"])
            seen[name] = seen.get(name, 0) + 1
            targets.append((p, folder / (name + (f" ({seen[name]})" if seen[name] > 1 else "") + ".md")))
    written = []
    for p, md_path in targets:
        md = page_md(p)
        used = sorted(set(re.findall(r"\]\(asset:([^)\s]+)\)", md)))
        adir = md_path.with_name(md_path.stem + ".assets")
        md_path.parent.mkdir(parents=True, exist_ok=True)
        if used:
            adir.mkdir(exist_ok=True)
            for name in used:
                (adir / name).write_bytes(assets.files[name])
        md = re.sub(r"\]\(asset:([^)\s]+)\)", lambda m: "](" + mdurl(f"{adir.name}/{m[1]}") + ")", md)
        md_path.write_text(md, encoding="utf-8")
        written.append((md_path, len(used)))
    return written


def main():
    ap = argparse.ArgumentParser(description="Convert OneNote exports (.docx, .mht, .html) to Markdown.")
    ap.add_argument("src", nargs="+", type=Path, help="exported file(s) or folder(s)")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output folder")
    ap.add_argument("--no-split", action="store_true",
                    help="keep a multi-page export as one .md (later page titles become ## headings)")
    a = ap.parse_args()
    jobs = []
    for s in a.src:
        if s.is_dir():
            top = s.resolve()
            for dirpath, dirs, files in os.walk(top):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not d.endswith(("_files", ".files", ".assets")))
                for f in sorted(files):
                    p = Path(dirpath) / f
                    jobs.append((p, a.out / top.name / p.parent.relative_to(top)))
        elif s.is_file():
            jobs.append((s, a.out))
        else:
            print(f"FAIL  {s}: not found", file=sys.stderr)
            return 2
    ok = skipped = failed = 0
    for path, outdir in jobs:
        ext = path.suffix.lower()
        if ext in UNSUPPORTED:
            print(f"skip  {path}: {UNSUPPORTED[ext]}", file=sys.stderr)
            skipped += 1
            continue
        if ext not in SUPPORTED:
            continue
        try:
            written = convert(path, outdir, a.no_split)
        except Exception as e:  # keep going: one bad export shouldn't stop a notebook
            print(f"FAIL  {path}: {type(e).__name__}: {e}", file=sys.stderr)
            failed += 1
            continue
        for md_path, nimg in written:
            print(f"ok    {path} -> {md_path}" + (f" ({nimg} images)" if nimg else ""))
        ok += 1
    print(f"{ok} converted, {skipped} skipped, {failed} failed -> {a.out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

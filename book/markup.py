"""The small, strict markup the chapters are written in (book/chapters/*.md).

    # Part I: Title            part (paragraphs right after it are the part's introduction)
    ## Title                   numbered chapter
    ##* Title                  unnumbered chapter (front matter, appendices); #* Title = unnumbered part
    ### Title / #### Title     section / subsection
    - item  /  1. item         bullet / numbered list (indented continuation lines; indented "- " = one level of
                               sub-bullets, stored as [text, [sub-items]])
    | a | b |                  table (first row = header; a |---| row is ignored)
    :::kind Optional title     callout box until a line ":::" (kinds: see layout.CALLOUTS)
    {{figure:name|arg}}        generated figure;  {{table:name|arg}} generated table;  {{pagebreak}}
    > text                     lead paragraph (chapter introduction)
    Inline: **bold**, *italic*, `code`. Anything else that looks like markup is an error, not silently dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from book.layout import CALLOUTS


class MarkupError(ValueError):
    pass


@dataclass
class Block:
    kind: str  # part chapter front section sub para lead list olist table callout figure tableref pagebreak
    text: str = ""
    items: list = field(default_factory=list)  # list items / table rows / callout children
    arg: str = ""  # callout kind, placeholder argument


_PLACEHOLDER = re.compile(r"^\{\{(figure|table|pagebreak)(?::([a-z0-9_]+))?(?:\|(.*))?\}\}$")
_OL = re.compile(r"^(\d+)\.\s+(.*)$")


def _row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse(text: str, source: str = "<text>") -> list[Block]:
    lines = text.splitlines()
    blocks, _ = _parse(lines, 0, source, inside=None)
    return blocks


def _parse(lines: list[str], i: int, source: str, inside: str | None) -> tuple[list[Block], int]:
    out: list[Block] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            out.append(Block("para", " ".join(s.strip() for s in buf)))
            buf.clear()

    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()
        s = line.strip()
        where = f"{source}:{i + 1}"
        if not s:
            flush()
            i += 1
            continue
        if s == ":::":
            flush()
            if inside is None:
                raise MarkupError(f"{where}: ':::' closes nothing")
            return out, i + 1
        if s.startswith(":::"):
            flush()
            head = s[3:].strip()
            kind, _, title = head.partition(" ")
            if kind not in CALLOUTS:
                raise MarkupError(f"{where}: unknown callout {kind!r} (known: {sorted(CALLOUTS)})")
            if inside is not None:
                raise MarkupError(f"{where}: callouts cannot be nested")
            children, i = _parse(lines, i + 1, source, inside=kind)
            out.append(Block("callout", title.strip(), children, kind))
            continue
        if s.startswith("#"):
            flush()
            if inside is not None:
                raise MarkupError(f"{where}: headings are not allowed inside a callout")
            m = re.match(r"^(#{1,4})(\*?)\s+(.+)$", s)
            if not m:
                raise MarkupError(f"{where}: bad heading {s!r}")
            level, star, title = len(m.group(1)), m.group(2), m.group(3).strip()
            kind = {1: "part_u" if star else "part", 2: "front" if star else "chapter", 3: "section",
                    4: "sub"}[level]
            if star and level > 2:
                raise MarkupError(f"{where}: '*' only applies to # and ## headings")
            out.append(Block(kind, title))
            i += 1
            continue
        if s.startswith("{{"):
            flush()
            m = _PLACEHOLDER.match(s)
            if not m or (m.group(1) != "pagebreak" and not m.group(2)):
                raise MarkupError(f"{where}: bad placeholder {s!r}")
            kind = {"figure": "figure", "table": "tableref", "pagebreak": "pagebreak"}[m.group(1)]
            out.append(Block(kind, m.group(2) or "", arg=(m.group(3) or "").strip()))
            i += 1
            continue
        if s.startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                r = _row(lines[i])
                if not all(re.fullmatch(r":?-{3,}:?", c) for c in r):
                    rows.append(r)
                i += 1
            if len({len(r) for r in rows}) > 1:
                raise MarkupError(f"{where}: table rows have different numbers of cells")
            out.append(Block("table", items=rows))
            continue
        if s.startswith("- ") or _OL.match(s):
            flush()
            ordered = not s.startswith("- ")
            items: list[str] = []
            while i < len(lines):
                cur = lines[i].rstrip()
                cs = cur.strip()
                if not cs:
                    break
                if ordered and _OL.match(cs):
                    items.append(_OL.match(cs).group(2))
                elif not ordered and cs.startswith("- "):
                    items.append(cs[2:])
                elif cur.startswith("  ") and items:  # indented: a sub-bullet or a continuation line
                    if _OL.match(cs):
                        raise MarkupError(f"{source}:{i + 1}: nested numbered lists are not supported")
                    if isinstance(items[-1], str):
                        items[-1] = [items[-1], []]
                    text, subs = items[-1]
                    if cs.startswith("- "):
                        subs.append(cs[2:])
                    elif subs:
                        subs[-1] += " " + cs
                    else:
                        items[-1] = [text + " " + cs, subs]
                    if not items[-1][1]:
                        items[-1] = items[-1][0]
                else:
                    break
                i += 1
            out.append(Block("olist" if ordered else "list", items=items))
            continue
        if s.startswith(">"):
            flush()
            text = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                text.append(lines[i].strip()[1:].strip())
                i += 1
            out.append(Block("lead", " ".join(text)))
            continue
        if s.startswith(("::", "{%", "<!--")):
            raise MarkupError(f"{where}: unsupported markup {s[:20]!r}")
        buf.append(line)
        i += 1
    flush()
    if inside is not None:
        raise MarkupError(f"{source}: callout {inside!r} is not closed with ':::'")
    return out, i

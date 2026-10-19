"""Build the study book PDF.

    .venv/bin/python -m book.build                      # -> docs/Neketrader-guide-to-Forex.pdf
    .venv/bin/python -m book.build --synthetic          # without research/data (illustration data)

Chapters are book/chapters/*.md in file-name order: files starting with 00 come before the contents page.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from reportlab.lib.units import mm

from book import layout as L
from book.data import BookData
from book.markup import Block, MarkupError, parse
from bot.config import PROJECT_ROOT

CHAPTERS_DIR = Path(__file__).resolve().parent / "chapters"
DEFAULT_OUT = PROJECT_ROOT / "docs" / "Neketrader-guide-to-Forex.pdf"
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"]


class Builder:
    def __init__(self, data: BookData):
        from book.figures import FIGURES
        from book.tables import TABLES

        self.data, self.figures, self.tables = data, FIGURES, TABLES
        self.part = 0
        self.chapter = 0
        self.label = ""  # "3" or "A" for numbering figures/tables
        self.n_fig = self.n_tab = 0
        self.total_figures = 0
        self.titles: list[str] = []

    # ------------------------------------------------------------------ blocks -> flowables

    def render(self, blocks: list[Block], source: str) -> list:
        out: list = []
        in_part_intro = False
        pending_heading: list = []
        for b in blocks:
            if b.kind in ("part", "part_u"):
                if b.kind == "part":
                    self.part += 1
                    title, label = f"Part {ROMAN[self.part - 1]}: {b.text}", f"PART {ROMAN[self.part - 1]}"
                else:
                    title, label = b.text, "REFERENCE"
                self.titles.append(title)
                out += [L.NextPageTemplate("opener"), L.PageBreak(), L.Spacer(1, 52 * mm),
                        L.Marker("part", title, f"part{len(self.titles)}"),
                        L.Paragraph(label, L.S["part_label"]),
                        L.Paragraph(L.inline(b.text), L.S["part_title"]), L.Rule(70, space=18)]
                in_part_intro = True
                continue
            if b.kind in ("chapter", "front"):
                in_part_intro = False
                if b.kind == "chapter":
                    self.chapter += 1
                    self.label = str(self.chapter)
                    head = [L.Paragraph(f"CHAPTER {self.chapter}", L.S["ch_label"])]
                    toc_text = f"{self.chapter}.  {b.text}"
                else:
                    self.label = b.text.split(":")[0].replace("Appendix", "").strip() if b.text.startswith(
                        "Appendix") else "F"
                    head = []
                    toc_text = b.text
                self.titles.append(toc_text)
                self.n_fig = self.n_tab = 0
                key = f"ch{len(self.titles)}"
                out += [L.NextPageTemplate("body"), L.PageBreak(), L.Marker(b.kind, toc_text, key), *head,
                        L.Paragraph(L.inline(b.text), L.S["ch_title"]), L.Rule(60)]
                continue
            if in_part_intro and b.kind == "para":
                out.append(L.para(b.text, "part_intro"))
                continue
            flow = self.block(b, source)
            if pending_heading:  # a heading never ends a page: keep it with what follows
                head = [f for f in pending_heading if not isinstance(f, L.CondPageBreak)]
                # nested KeepTogethers report an "infinite" height to their parent: flatten them
                body = [g for f in flow for g in (f._content if isinstance(f, L.KeepTogether) else [f])]
                flow = [L.KeepTogether(head + body)]
                pending_heading = []
            if b.kind in ("section", "sub"):
                pending_heading = flow
                continue
            out += flow
        return out + pending_heading

    def block(self, b: Block, source: str, style: str = "body") -> list:
        if b.kind == "section":
            return [L.CondPageBreak(38 * mm), L.Paragraph(L.inline(b.text), L.S["h_section"])]
        if b.kind == "sub":
            return [L.CondPageBreak(24 * mm), L.Paragraph(L.inline(b.text), L.S["h_sub"])]
        if b.kind == "para":
            return [L.para(b.text, style)]
        if b.kind == "lead":
            return [L.para(b.text, "lead")]
        if b.kind in ("list", "olist"):
            return [L.bullets(b.items, ordered=b.kind == "olist", style="callout" if style == "callout" else "bullet")]
        if b.kind == "table":
            t = L.table(b.items)
            return [L.KeepTogether([t]) if len(b.items) <= 13 else t, L.Spacer(1, 8)]
        if b.kind == "callout":
            inner = []
            for c in b.items:
                if c.kind in ("list", "olist"):  # one row per item, so long boxes can break between items
                    for k, item in enumerate(c.items, 1):
                        inner.append(L.bullets([item], ordered=c.kind == "olist", style="callout", start=k))
                    continue
                inner += self.block(c, source, style="callout")
            box = L.callout(b.arg, b.text or None, inner)
            _, h = box.wrap(L.CONTENT_W, L.FRAME_H)  # short boxes move whole; long ones may break between items
            return [L.Spacer(1, 4), L.KeepTogether([box]) if h < 0.4 * L.FRAME_H else box, L.Spacer(1, 10)]
        if b.kind == "figure":
            fn = self.figures.get(b.text)
            if fn is None:
                raise MarkupError(f"{source}: unknown figure {b.text!r}")
            fig, caption = fn(self.data, b.arg)
            self.n_fig += 1
            self.total_figures += 1
            return [L.figure(fig, f"Figure {self.label}.{self.n_fig}. {caption}")]
        if b.kind == "tableref":
            fn = self.tables.get(b.text)
            if fn is None:
                raise MarkupError(f"{source}: unknown table {b.text!r}")
            res = fn(self.data, b.arg)
            rows, caption = res[0], res[1]
            widths = res[2] if len(res) > 2 else None
            self.n_tab += 1
            cap = L.Paragraph(L.inline(f"Table {self.label}.{self.n_tab}. {caption}"), L.S["caption"])
            t = L.table(rows, widths=widths)
            return [L.KeepTogether([t, cap])] if len(rows) <= 13 else [L.CondPageBreak(30 * mm), t, cap]
        if b.kind == "pagebreak":
            return [L.PageBreak()]
        raise MarkupError(f"{source}: block {b.kind!r} not allowed here")

    # ------------------------------------------------------------------ book

    def story(self, files: list[Path]) -> list:
        front = [f for f in files if f.name.startswith("00")]
        rest = [f for f in files if not f.name.startswith("00")]
        story: list = [L.NextPageTemplate("plain"), L.PageBreak()]  # page 1 = cover (drawn by its template)
        first = True
        for f in front:
            blocks = parse(f.read_text(), f.name)
            for b in blocks:
                if b.kind == "front":
                    if not first:
                        story.append(L.PageBreak())
                    first = False
                    story += [L.Paragraph(L.inline(b.text), L.S["front_title"]), L.Rule(50)]
                else:
                    story += self.block(b, f.name)
        story += [L.NextPageTemplate("plain"), L.PageBreak(), L.Paragraph("Contents", L.S["toc_title"]), L.toc()]
        for f in rest:
            story += self.render(parse(f.read_text(), f.name), f.name)
        return story


def build(out: Path = DEFAULT_OUT, synthetic: bool = False, chapters_dir: Path = CHAPTERS_DIR,
          data: BookData | None = None) -> dict:
    t0 = time.time()
    data = data or BookData(synthetic=synthetic)
    files = sorted(chapters_dir.glob("*.md"))
    b = Builder(data)
    story = b.story(files)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = L.BookDoc(str(out))
    doc.multiBuild(story)
    return {"path": out, "pages": doc.page, "figures": b.total_figures, "titles": b.titles,
            "synthetic": data.synthetic, "seconds": round(time.time() - t0, 1)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--synthetic", action="store_true")
    args = ap.parse_args()
    res = build(args.out, args.synthetic)
    print(f"{res['path']}: {res['pages']} pages, {res['figures']} figures, {len(res['titles'])} parts/chapters"
          f"{' (SYNTHETIC data)' if res['synthetic'] else ''} in {res['seconds']}s")


if __name__ == "__main__":
    main()

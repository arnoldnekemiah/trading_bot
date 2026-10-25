"""Typesetting for the book (reportlab): fonts, page templates, styles and the flowables chapters are made of.

Pages: cover (drawn), part openers (navy, white text), body pages with a running header (book title + current
part) and a page-number footer. Parts and chapters feed the table of contents and the PDF outline.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_CENTER, TA_LEFT  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402
from reportlab.platypus import (  # noqa: E402
    BaseDocTemplate,
    CondPageBreak,
    Flowable,
    Frame,
    Image,
    KeepTogether,
    ListFlowable,
    ListItem,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents  # noqa: E402

TITLE = "Neketrader guide to Forex"
SUBTITLE = "Basics, strategies and consistency: a complete course for the independent trader"
PAGE_W, PAGE_H = A4
MX, MTOP, MBOTTOM = 22 * mm, 25 * mm, 22 * mm
CONTENT_W = PAGE_W - 2 * MX
FRAME_H = PAGE_H - MTOP - MBOTTOM

NAVY = colors.HexColor("#14213d")
GOLD = colors.HexColor("#c9a227")
INK = colors.HexColor("#1f1f1d")
MUTED = colors.HexColor("#6b6a66")
RULE = colors.HexColor("#d9d6cf")
ZEBRA = colors.HexColor("#f6f4ef")
WHITE = colors.white

# kind -> (default title, accent, tint)
CALLOUTS = {
    "objectives": ("What you will learn", "#14213d", "#eef1f7"),
    "idea": ("Key idea", "#1b4f72", "#eaf2f8"),
    "example": ("Worked example", "#3b6d11", "#eef5e6"),
    "practice": ("Practice drill", "#8a6d06", "#fbf5e0"),
    "rules": ("The rules", "#14213d", "#f3f1ea"),
    "checklist": ("Checklist", "#0f6e56", "#eef7f3"),
    "mistake": ("Common mistake", "#a32d2d", "#fcebeb"),
    "exercise": ("Exercises", "#534ab7", "#eeedfe"),
    "takeaways": ("Key takeaways", "#0f6e56", "#e1f5ee"),
    "note": ("Note", "#5f5e5a", "#f1efe8"),
}


# --------------------------------------------------------------------------- fonts and styles


def register_fonts() -> None:
    if "Serif" in pdfmetrics.getRegisteredFontNames():
        return
    ttf = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    faces = {
        "Serif": ("DejaVuSerif", "DejaVuSerif-Bold", "DejaVuSerif-Italic", "DejaVuSerif-BoldItalic"),
        "Sans": ("DejaVuSans", "DejaVuSans-Bold", "DejaVuSans-Oblique", "DejaVuSans-BoldOblique"),
        "Mono": ("DejaVuSansMono", "DejaVuSansMono-Bold", "DejaVuSansMono-Oblique", "DejaVuSansMono-BoldOblique"),
    }
    for family, files in faces.items():
        names = [family, f"{family}-Bold", f"{family}-Italic", f"{family}-BoldItalic"]
        for name, file in zip(names, files, strict=True):
            pdfmetrics.registerFont(TTFont(name, str(ttf / f"{file}.ttf")))
        pdfmetrics.registerFontFamily(family, normal=names[0], bold=names[1], italic=names[2], boldItalic=names[3])


def styles() -> dict[str, ParagraphStyle]:
    register_fonts()
    body = ParagraphStyle("body", fontName="Serif", fontSize=10.2, leading=15.2, textColor=INK, alignment=TA_LEFT,
                          spaceAfter=7)
    s = {
        "body": body,
        "lead": ParagraphStyle("lead", parent=body, fontSize=11.2, leading=16.5, textColor=NAVY, spaceAfter=10),
        "small": ParagraphStyle("small", parent=body, fontSize=8.8, leading=12.4),
        "bullet": ParagraphStyle("bullet", parent=body, spaceAfter=3),
        "h_section": ParagraphStyle("h_section", fontName="Sans-Bold", fontSize=13.5, leading=17, textColor=NAVY,
                                    spaceBefore=12, spaceAfter=6),
        "h_sub": ParagraphStyle("h_sub", fontName="Sans-Bold", fontSize=10.8, leading=14, textColor=INK,
                                spaceBefore=8, spaceAfter=4),
        "ch_label": ParagraphStyle("ch_label", fontName="Sans-Bold", fontSize=10, leading=13, textColor=GOLD,
                                   spaceAfter=4),
        "ch_title": ParagraphStyle("ch_title", fontName="Sans-Bold", fontSize=23, leading=28, textColor=NAVY,
                                   spaceAfter=6),
        "part_label": ParagraphStyle("part_label", fontName="Sans-Bold", fontSize=13, leading=16, textColor=GOLD,
                                     spaceAfter=10),
        "part_title": ParagraphStyle("part_title", fontName="Sans-Bold", fontSize=30, leading=36, textColor=WHITE,
                                     spaceAfter=18),
        "part_intro": ParagraphStyle("part_intro", fontName="Serif", fontSize=11.5, leading=17,
                                     textColor=colors.HexColor("#dfe4ee"), spaceAfter=8),
        "caption": ParagraphStyle("caption", fontName="Sans-Italic", fontSize=8.4, leading=11, textColor=MUTED,
                                  spaceBefore=3, spaceAfter=10),
        "cell": ParagraphStyle("cell", fontName="Sans", fontSize=8.4, leading=10.8, textColor=INK),
        "cell_head": ParagraphStyle("cell_head", fontName="Sans-Bold", fontSize=8.4, leading=10.8, textColor=WHITE),
        "callout_title": ParagraphStyle("callout_title", fontName="Sans-Bold", fontSize=9.6, leading=12),
        "callout": ParagraphStyle("callout", parent=body, fontSize=9.6, leading=14, spaceAfter=4),
        "toc_title": ParagraphStyle("toc_title", fontName="Sans-Bold", fontSize=23, leading=28, textColor=NAVY,
                                    spaceAfter=16),
        "front_title": ParagraphStyle("front_title", fontName="Sans-Bold", fontSize=18, leading=23, textColor=NAVY,
                                      spaceAfter=10),
        "center_small": ParagraphStyle("center_small", parent=body, fontSize=8.8, leading=12.4, alignment=TA_CENTER,
                                       textColor=MUTED),
    }
    return s


S = styles()

_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITAL = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")


def inline(text: str) -> str:
    """Book markup -> reportlab paragraph markup: escape XML, then `code`, **bold**, *italic*."""
    t = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    t = _CODE.sub(lambda m: f'<font face="Mono" size="9">{m.group(1)}</font>', t)
    t = _BOLD.sub(r"<b>\1</b>", t)
    return _ITAL.sub(r"<i>\1</i>", t)


# --------------------------------------------------------------------------- flowables


class Rule(Flowable):
    def __init__(self, width: float = 60, color=GOLD, thickness: float = 2.2, space: float = 14):
        super().__init__()
        self.w, self.color, self.t, self.space = width, color, thickness, space

    def wrap(self, aw, ah):
        return self.w, self.t + self.space

    def draw(self):
        self.canv.setStrokeColor(self.color)
        self.canv.setLineWidth(self.t)
        self.canv.line(0, self.space, self.w, self.space)


class Marker(Flowable):
    """Zero-size flowable that tells the doc a part/chapter starts here (TOC, outline, running header)."""

    def __init__(self, kind: str, text: str, key: str):
        super().__init__()
        self.kind, self.text, self.key = kind, text, key

    def wrap(self, aw, ah):
        return 0, 0

    def draw(self):
        pass


def para(text: str, style: str = "body") -> Paragraph:
    return Paragraph(inline(text), S[style])


def bullets(items: list, ordered: bool = False, style: str = "bullet", start: int = 1) -> ListFlowable:
    """Items are strings, or [text, [sub-items]] for one level of nested bullets."""
    flow = []
    for i in items:
        if isinstance(i, list):
            text, subs = i
            flow.append(ListItem([Paragraph(inline(text), S[style]), bullets(subs, style=style)], leftIndent=14))
        else:
            flow.append(ListItem(Paragraph(inline(i), S[style]), leftIndent=14))
    if ordered:
        return ListFlowable(flow, bulletType="1", start=start, bulletFontName="Sans-Bold", bulletFontSize=9,
                            leftIndent=16, bulletColor=NAVY, spaceAfter=2)
    return ListFlowable(flow, bulletType="bullet", start="•", bulletFontName="Sans", bulletFontSize=9,
                        leftIndent=14, bulletColor=GOLD, spaceAfter=2)


def table(rows: list[list[str]], widths: list[float] | None = None, header: bool = True,
          font_size: float | None = None) -> Table:
    """A styled table; cells are book markup strings (wrapped). Column widths follow the text length."""
    if not rows:
        return Spacer(1, 1)
    ncol = max(len(r) for r in rows)
    rows = [list(r) + [""] * (ncol - len(r)) for r in rows]
    cell = S["cell"] if font_size is None else ParagraphStyle("c", parent=S["cell"], fontSize=font_size,
                                                                leading=font_size * 1.3)
    head = S["cell_head"] if font_size is None else ParagraphStyle("h", parent=S["cell_head"], fontSize=font_size,
                                                                     leading=font_size * 1.3)
    blank = [c for c in range(ncol) if header and len(rows) > 1 and not any(str(r[c]).strip() for r in rows[1:])]
    if widths is None:
        lens = [max(max(min(len(str(r[c])), 48) for r in rows) + 4, 10) for c in range(ncol)]
        for c in blank:  # template columns to fill in by hand
            lens[c] = 40
        widths = [CONTENT_W * n / sum(lens) for n in lens]
        # never break a single word (e.g. 0.0001) across lines: widen such columns, shrink the others
        size = cell.fontSize
        need = [max((pdfmetrics.stringWidth(w, "Sans-Bold" if (header and i == 0) else "Sans", size)
                     for i, r in enumerate(rows) for w in re.sub(r"[*`]", "", str(r[c])).split()), default=0) + 12
                for c in range(ncol)]
        # repeat: shrinking the other columns can push one of them below its own longest word
        base, pinned = list(widths), set()
        for _ in range(ncol):
            short = {c for c in range(ncol) if c not in pinned and widths[c] < need[c]}
            if not short or sum(need[c] for c in pinned | short) >= CONTENT_W * 0.8:
                break
            pinned |= short
            spare = CONTENT_W - sum(need[c] for c in pinned)
            rest = sum(base[c] for c in range(ncol) if c not in pinned)
            widths = [need[c] if c in pinned else base[c] * spare / rest for c in range(ncol)]
    data = [[Paragraph(inline(str(v)), head if (header and i == 0) else cell) for v in r] for i, r in enumerate(rows)]
    t = Table(data, colWidths=widths, repeatRows=1 if header else 0, hAlign="LEFT")
    style = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 5),
             ("RIGHTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 3.5),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5), ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE)]
    if blank:  # room to write
        style += [("TOPPADDING", (0, 1), (-1, -1), 9), ("BOTTOMPADDING", (0, 1), (-1, -1), 9)]
    if header:
        style += [("BACKGROUND", (0, 0), (-1, 0), NAVY)]
    for i in range(1 if header else 0, len(rows)):
        if (i % 2 == 0) == header:
            style.append(("BACKGROUND", (0, i), (-1, i), ZEBRA))
    t.setStyle(TableStyle(style))
    return t


def callout(kind: str, title: str | None, content: list) -> Table:
    """Tinted box with a coloured bar on the left; one row per flowable so long boxes split across pages."""
    default, accent, tint = CALLOUTS[kind]
    head = Paragraph(inline(title or default),
                     ParagraphStyle("ct", parent=S["callout_title"], textColor=colors.HexColor(accent)))
    # the title shares the first row with the first item, so a box never splits right after its title
    rows = [[[head, *content[:1]]]] + [[f] for f in content[1:]]
    t = Table(rows, colWidths=[CONTENT_W - 2], hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(tint)),
        ("LINEBEFORE", (0, 0), (0, -1), 3, colors.HexColor(accent)),
        ("LEFTPADDING", (0, 0), (-1, -1), 11), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
        ("TOPPADDING", (0, 0), (-1, 0), 8), ("BOTTOMPADDING", (0, -1), (-1, -1), 8),
    ]))
    return t


def figure(fig, caption: str, width: float | None = None, dpi: int = 190) -> KeepTogether:
    if width is None:  # figures are drawn 7.2 in wide for the full column; narrower ones keep their proportion
        width = CONTENT_W * min(1.0, fig.get_size_inches()[0] / 7.2)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    img = Image(buf)
    scale = width / img.imageWidth
    img.drawWidth, img.drawHeight = width, img.imageHeight * scale
    if img.drawHeight > FRAME_H * 0.78:  # keep room for the caption
        k = FRAME_H * 0.78 / img.drawHeight
        img.drawWidth, img.drawHeight = img.drawWidth * k, img.drawHeight * k
    img.hAlign = "CENTER"
    return KeepTogether([Spacer(1, 4), img, Paragraph(inline(caption), S["caption"])])


# --------------------------------------------------------------------------- document


def _draw_cover(canv, doc) -> None:
    w, h = PAGE_W, PAGE_H
    canv.saveState()
    canv.setFillColor(NAVY)
    canv.rect(0, 0, w, h, stroke=0, fill=1)
    # candlestick motif (decorative)
    import random

    rnd = random.Random(7)
    x, price = 28 * mm, 0.0
    canv.setLineWidth(0.9)
    for _ in range(26):
        o = price
        c = o + rnd.uniform(-1, 1.25)
        hi, lo = max(o, c) + rnd.uniform(0.1, 0.6), min(o, c) - rnd.uniform(0.1, 0.6)
        base, k = h * 0.42, 9 * mm
        col = GOLD if c >= o else colors.HexColor("#3d4f73")
        canv.setStrokeColor(col)
        canv.setFillColor(col)
        canv.line(x, base + lo * k, x, base + hi * k)
        canv.rect(x - 2.4 * mm, base + min(o, c) * k, 4.8 * mm, max(abs(c - o) * k, 0.6), stroke=0, fill=1)
        x += 6.2 * mm
        price = c
    canv.setFillColor(GOLD)
    canv.rect(MX, h - 62 * mm, 26 * mm, 2.2 * mm, stroke=0, fill=1)
    canv.setFillColor(WHITE)
    canv.setFont("Sans-Bold", 40)
    canv.drawString(MX, h - 82 * mm, "Neketrader")
    canv.setFont("Sans-Bold", 30)
    canv.drawString(MX, h - 97 * mm, "guide to Forex")
    canv.setFont("Serif-Italic", 12.5)
    canv.setFillColor(colors.HexColor("#dfe4ee"))
    y = h - 112 * mm
    for line in ("Basics, strategies and consistency:", "a complete course for the independent trader"):
        canv.drawString(MX, y, line)
        y -= 6.5 * mm
    canv.setFillColor(GOLD)
    canv.setFont("Sans-Bold", 10.5)
    canv.drawString(MX, 34 * mm, "MAJOR CURRENCY PAIRS  ·  GOLD (XAU/USD)  ·  BITCOIN (BTC/USD)")
    canv.setFillColor(colors.HexColor("#aab4c8"))
    canv.setFont("Sans", 9)
    canv.drawString(MX, 26 * mm, "First edition · October 2026 · Examples from real Exness market data, 2023–2026")
    canv.restoreState()


def _draw_opener(canv, doc) -> None:
    canv.saveState()
    canv.setFillColor(NAVY)
    canv.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
    canv.setFillColor(GOLD)
    canv.rect(0, 0, 9 * mm, PAGE_H, stroke=0, fill=1)
    canv.setFillColor(colors.HexColor("#8f9bb3"))
    canv.setFont("Sans", 8)
    canv.drawRightString(PAGE_W - MX, 14 * mm, str(doc.page))
    canv.restoreState()


def _draw_plain(canv, doc) -> None:
    canv.saveState()
    canv.setFont("Sans", 8)
    canv.setFillColor(MUTED)
    canv.drawCentredString(PAGE_W / 2, 12 * mm, str(doc.page))
    canv.restoreState()


def _draw_body(canv, doc) -> None:
    canv.saveState()
    canv.setFont("Sans", 7.8)
    canv.setFillColor(MUTED)
    top = PAGE_H - 14 * mm
    canv.drawString(MX, top, TITLE)
    canv.drawRightString(PAGE_W - MX, top, getattr(doc, "current_part", ""))
    canv.setStrokeColor(RULE)
    canv.setLineWidth(0.5)
    canv.line(MX, top - 2.5 * mm, PAGE_W - MX, top - 2.5 * mm)
    canv.setFont("Sans", 8)
    canv.drawCentredString(PAGE_W / 2, 12 * mm, str(doc.page))
    canv.restoreState()


class BookDoc(BaseDocTemplate):
    def __init__(self, target, **kw):
        super().__init__(target, pagesize=A4, leftMargin=MX, rightMargin=MX, topMargin=MTOP, bottomMargin=MBOTTOM,
                         title=TITLE, author="Neketrader", subject=SUBTITLE, creator="book/build.py", **kw)
        frame = Frame(MX, MBOTTOM, CONTENT_W, FRAME_H, id="body", leftPadding=0, rightPadding=0, topPadding=0,
                      bottomPadding=0)
        opener = Frame(MX + 8 * mm, MBOTTOM, CONTENT_W - 8 * mm, FRAME_H, id="opener", leftPadding=0,
                       rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates([PageTemplate("cover", [frame], onPage=_draw_cover),
                               PageTemplate("plain", [frame], onPage=_draw_plain),
                               PageTemplate("opener", [opener], onPage=_draw_opener),
                               PageTemplate("body", [frame], onPage=_draw_body)])
        self.current_part = ""

    def afterFlowable(self, flowable) -> None:
        if not isinstance(flowable, Marker):
            return
        level = {"part": 0, "chapter": 1, "front": 1}[flowable.kind]
        if flowable.kind == "part":
            self.current_part = flowable.text
        elif flowable.kind == "front" and flowable.text.startswith("Appendix"):
            self.current_part = "Appendices"
        self.canv.bookmarkPage(flowable.key)
        self.canv.addOutlineEntry(flowable.text, flowable.key, level=level, closed=level > 0)
        self.notify("TOCEntry", (level, flowable.text, self.page, flowable.key))


def toc() -> TableOfContents:
    t = TableOfContents(dotsMinLevel=1)
    t.levelStyles = [
        ParagraphStyle("toc0", fontName="Sans-Bold", fontSize=10.5, leading=14, textColor=NAVY, spaceBefore=9,
                       spaceAfter=2),
        ParagraphStyle("toc1", fontName="Serif", fontSize=9.6, leading=13, leftIndent=12, textColor=INK),
    ]
    return t


__all__ = ["BookDoc", "CONTENT_W", "CondPageBreak", "KeepTogether", "Marker", "NextPageTemplate", "PageBreak",
           "Paragraph", "Rule", "S", "Spacer", "bullets", "callout", "figure", "inline", "para", "table", "toc"]

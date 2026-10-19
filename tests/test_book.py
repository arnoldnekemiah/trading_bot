"""The study book: markup parser, generated tables and a small build on synthetic data."""

import ast
import re
from pathlib import Path

import pytest

from book.markup import MarkupError, parse
from tests.conftest import FIXTURE_CONFIG

ROOT = Path(__file__).resolve().parents[1]


def test_markup_elements():
    blocks = parse("""# Part title
Part intro.

## Chapter one
> Lead text.

### Section
A paragraph with **bold**, *italic* and `code`
over two lines.

- one
- two
  continued
1. first
2. second

| a | b |
|---|---|
| 1 | 2 |

:::example A worked example
Inside text.
- item
:::

{{figure:quote_ladder|EURUSD}}
{{table:pip_values}}
{{pagebreak}}
##* Appendix A: Glossary
""")
    kinds = [b.kind for b in blocks]
    assert kinds == ["part", "para", "chapter", "lead", "section", "para", "list", "olist", "table", "callout",
                     "figure", "tableref", "pagebreak", "front"]
    assert blocks[5].text.endswith("over two lines.")
    assert blocks[6].items == ["one", "two continued"]
    assert blocks[8].items == [["a", "b"], ["1", "2"]]
    assert blocks[9].arg == "example" and blocks[9].text == "A worked example"
    assert [c.kind for c in blocks[9].items] == ["para", "list"]
    assert (blocks[10].text, blocks[10].arg) == ("quote_ladder", "EURUSD")


@pytest.mark.parametrize("bad", [":::nonsense\nx\n:::", ":::idea\nnever closed", ":::", "{{figure}}",
                                 "| a | b |\n| 1 |", ":::idea\n## heading inside\n:::", "###* starred"])
def test_markup_errors(bad):
    with pytest.raises(MarkupError):
        parse(bad)


def test_inline_markup_is_escaped():
    from book.layout import inline

    assert inline("a < b & **c** *d* `e`") == ('a &lt; b &amp; <b>c</b> <i>d</i> '
                                               '<font face="Mono" size="9">e</font>')


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    from book.data import BookData

    return BookData(synthetic=True, config_dir=FIXTURE_CONFIG, cache_dir=tmp_path_factory.mktemp("cache"),
                    synthetic_days=40)


def test_pip_values_agree_with_the_bot_sizing(data):
    from book.data import PIP
    from book.tables import TABLES, pip_value
    from bot.risk import size_position

    rows, _ = TABLES["pip_values"](data, "")[:2]
    assert len(rows) == 6
    spec = data.spec("EURUSD")
    # risking the value of 20 pips on 1 lot must size exactly 1 lot
    res = size_position(10_000, 100 * 20 * pip_value(data, "EURUSD") / 10_000, 1.1, 1.1 - 20 * PIP["EURUSD"], spec)
    assert res.volume == pytest.approx(1.0)


def test_small_build_on_synthetic_data(tmp_path, data):
    from book.build import build

    chapters = tmp_path / "chapters"
    chapters.mkdir()
    (chapters / "00_front.md").write_text("##* About this book\nEducation only.\n")
    (chapters / "10_part.md").write_text("""# How the market works
The basics.

## Currencies and pairs
> Every trade is two currencies.

### Base and quote
Text with **bold**.

:::idea
A key idea.
:::

{{figure:quote_ladder|EURUSD}}
{{table:pip_values}}

## Pips and lots
{{table:breakeven}}
""")
    out = tmp_path / "book.pdf"
    res = build(out, chapters_dir=chapters, data=data)
    assert out.read_bytes()[:4] == b"%PDF"
    assert res["titles"] == ["Part I: How the market works", "1.  Currencies and pairs", "2.  Pips and lots"]
    assert res["figures"] == 1 and res["pages"] >= 6 and res["synthetic"]


def test_unknown_figure_fails_the_build(tmp_path, data):
    from book.build import build

    chapters = tmp_path / "chapters"
    chapters.mkdir()
    (chapters / "10_x.md").write_text("# P\n## C\n{{figure:does_not_exist}}\n")
    with pytest.raises(MarkupError):
        build(tmp_path / "x.pdf", chapters_dir=chapters, data=data)


def test_one_level_of_sub_bullets():
    (b,) = parse("1. step one\n   - sub a\n   - sub b\n     continued\n2. step two\n")
    assert b.items == [["step one", ["sub a", "sub b continued"]], "step two"]
    with pytest.raises(MarkupError):
        parse("- item\n  1. a numbered list under a bullet\n")


FORBIDDEN = re.compile(r"\bbots?\b|\bbot's\b|telegram|/approve|approve mode|watch mode|config/|\bthe lab\b",
                       re.IGNORECASE)


def _strings(path):
    """Every string literal (including f-string parts) in a module, without import lines."""
    out = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and not isinstance(node, ast.Import):
            out.append(node.value)
    return out


def test_the_book_never_mentions_the_bot():
    from book.build import CHAPTERS_DIR

    for f in sorted(CHAPTERS_DIR.glob("*.md")):
        for n, line in enumerate(f.read_text().splitlines(), 1):
            assert not FORBIDDEN.search(line), f"{f.name}:{n}: {line[:80]}"
    for mod in ("figures.py", "tables.py", "layout.py"):
        for s in _strings(ROOT / "book" / mod):
            if s.startswith(("bot.", "from bot")) or "\n" in s and s.strip().startswith('"""'):
                continue
            assert not FORBIDDEN.search(s), f"{mod}: {s[:80]}"


def test_teaching_strategies_trade_on_synthetic_data(data):
    for name in ("trend_pullback", "range_reversal"):
        t = data.backtest(name, "EURUSD")
        assert "r_multiple" in t.columns
        if len(t):  # every trade has a stop and target on the right side of the entry
            buys = t[t["side"] == "buy"]
            assert (buys["sl"] < buys["open_price"]).all() and (buys["tp"] > buys["open_price"]).all()

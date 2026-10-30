from loguru import logger

from bot.logging_setup import setup_logging


def test_file_sink_level_defaults_to_info(tmp_path):
    setup_logging("t", tmp_path)
    logger.debug("dbg-line")
    logger.info("info-line")
    logger.complete()
    text = (tmp_path / "t.jsonl").read_text()
    assert "info-line" in text and "dbg-line" not in text
    setup_logging("d", tmp_path, file_level="DEBUG")
    logger.debug("dbg-two")
    logger.complete()
    assert "dbg-two" in (tmp_path / "d.jsonl").read_text()
    logger.remove()


def test_rotation_at_midnight_or_at_the_size_cap():
    import io
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from bot.logging_setup import DailyOrSize

    def msg(t, text="x" * 10):
        m = SimpleNamespace(record={"time": t})
        return type("M", (str,), {"record": m.record})(text)

    rot = DailyOrSize(max_bytes=100)
    f = io.StringIO()
    day = datetime(2026, 10, 30, 23, 0, tzinfo=UTC)
    assert not rot(msg(day), f)
    f.write("y" * 95)
    assert rot(msg(day), f)  # would pass 100 bytes
    f = io.StringIO()
    assert rot(msg(datetime(2026, 10, 31, 0, 0, 1, tzinfo=UTC)), f)  # a new day
    assert not rot(msg(datetime(2026, 10, 31, 9, 0, tzinfo=UTC)), f)

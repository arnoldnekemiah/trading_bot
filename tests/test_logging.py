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

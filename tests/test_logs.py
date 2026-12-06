import io
import json
import logging

from lutron2mqtt import logs


def test_json_lines_and_extra_fields() -> None:
    stream = io.StringIO()
    logs.setup("info", stream)
    logging.getLogger("t").info("hello", extra={"event": "x", "secret": "no"})
    logging.getLogger("t").debug("hidden")
    doc = json.loads(stream.getvalue())
    assert doc["msg"] == "hello"
    assert doc["event"] == "x"
    assert "secret" not in doc
    assert stream.getvalue().count("\n") == 1

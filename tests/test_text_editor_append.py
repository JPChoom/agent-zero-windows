"""Appending past the end of a file whose last line has no newline."""

import pytest

from plugins._text_editor.helpers import file_ops


def _append(tmp_path, original: bytes, content: str) -> bytes:
    path = tmp_path / "f.txt"
    path.write_bytes(original)
    edits, error = file_ops.validate_edits([{"from": 99, "content": content}])
    assert not error
    file_ops.apply_patch(str(path), edits)
    return path.read_bytes()


@pytest.mark.parametrize(
    "original,expected",
    [
        (b"one\ntwo", b"one\ntwo\nthree\n"),  # no final newline: start a new line
        (b"one\ntwo\n", b"one\ntwo\nthree\n"),  # terminated: unchanged behaviour
        (b"one\r\ntwo", b"one\r\ntwo\r\nthree\r\n"),  # keeps the file's line ending
        (b"", b"three\n"),
    ],
)
def test_appended_text_never_merges_into_the_last_line(tmp_path, original, expected):
    assert _append(tmp_path, original, "three") == expected

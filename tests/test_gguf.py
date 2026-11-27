"""GGUF metadata reader (helpers/gguf.py) - used by the context auto-tuner to
find a model's trained context length. No model file needed."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from helpers import gguf


def _gguf_bytes(entries, tokens=None) -> bytes:
    """Serialise a minimal GGUF header. `entries` is [(key, str|int)]; `tokens`
    adds a string array (the vocab) to prove the reader skips arrays."""
    parts = [b"GGUF", struct.pack("<I", 3), struct.pack("<Q", 0)]  # magic, v3, 0 tensors
    kv = list(entries)
    if tokens is not None:
        kv.append(("tokenizer.ggml.tokens", ("arr_str", tokens)))

    def w_str(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    parts.append(struct.pack("<Q", len(kv)))
    for key, val in kv:
        parts.append(w_str(key))
        if isinstance(val, str):
            parts.append(struct.pack("<I", 8) + w_str(val))
        elif isinstance(val, int):
            parts.append(struct.pack("<I", 4) + struct.pack("<I", val))
        elif isinstance(val, tuple) and val[0] == "arr_str":
            parts.append(struct.pack("<I", 9) + struct.pack("<I", 8) + struct.pack("<Q", len(val[1])))
            for s in val[1]:
                parts.append(w_str(s))
        else:  # pragma: no cover
            raise TypeError(val)
    return b"".join(parts)


def _llama_gguf(tmp_path, *, ctx_train=32768) -> str:
    # arch fields come AFTER the vocab array, so this fails unless the reader
    # skips the array and stays aligned.
    entries = [
        ("general.architecture", "llama"),
        ("llama.block_count", 32),
        ("llama.attention.head_count", 32),
        ("llama.attention.head_count_kv", 8),
        ("llama.embedding_length", 4096),
        ("llama.context_length", ctx_train),
    ]
    path = tmp_path / "model.gguf"
    path.write_bytes(_gguf_bytes(entries, tokens=["<unk>", "<s>", "</s>", "hi", "there"]))
    return str(path)


def test_model_shape_reads_fields_and_skips_the_vocab_array(tmp_path):
    shape = gguf.model_shape(_llama_gguf(tmp_path))
    assert shape == {"arch": "llama", "n_layers": 32, "n_head_kv": 8, "head_dim": 128, "n_ctx_train": 32768}


def test_head_dim_falls_back_to_embedding_over_heads(tmp_path):
    assert gguf.model_shape(_llama_gguf(tmp_path))["head_dim"] == 128  # 4096 / 32


def test_missing_head_count_kv_defaults_to_head_count(tmp_path):
    entries = [("general.architecture", "x"), ("x.block_count", 4), ("x.attention.head_count", 16), ("x.embedding_length", 2048)]
    (tmp_path / "m.gguf").write_bytes(_gguf_bytes(entries))
    assert gguf.model_shape(str(tmp_path / "m.gguf"))["n_head_kv"] == 16


def test_non_gguf_or_truncated_is_none(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"not a gguf file at all")
    assert gguf.model_shape(str(tmp_path / "a.txt")) is None
    (tmp_path / "t.gguf").write_bytes(b"GGUF" + struct.pack("<I", 3) + b"\x00" * 3)  # truncated
    assert gguf.model_shape(str(tmp_path / "t.gguf")) is None
    assert gguf.read_metadata(str(tmp_path / "missing.gguf")) == {}

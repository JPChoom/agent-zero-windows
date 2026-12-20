"""Minimal GGUF header reader - the fields needed to size a model's KV cache,
and each tensor's size, with no llama.cpp or third-party dependency.

GGUF starts with a header of key/value metadata before the tensor data. This
reads that header straight from the file (never the tensor bytes), keeping the
scalar ints and the architecture string and reading past everything else
(arrays, the token vocab) so later keys stay aligned. Any malformed or
truncated file yields {} / None, so callers fail safe.

Spec: https://github.com/ggml-org/ggml/blob/master/docs/gguf.md
"""

from __future__ import annotations

import os
import struct

_MAGIC = b"GGUF"

# GGUF value-type ids (the order is the spec's enum).
(_U8, _I8, _U16, _I16, _U32, _I32, _F32, _BOOL, _STR, _ARR, _U64, _I64, _F64) = range(13)
_FIXED = {
    _U8: ("<B", 1), _I8: ("<b", 1), _U16: ("<H", 2), _I16: ("<h", 2),
    _U32: ("<I", 4), _I32: ("<i", 4), _F32: ("<f", 4), _BOOL: ("<?", 1),
    _U64: ("<Q", 8), _I64: ("<q", 8), _F64: ("<d", 8),
}


class _Reader:
    """Sequential reader over a binary file handle (header only)."""

    def __init__(self, fh):
        self._fh = fh

    def take(self, n: int) -> bytes:
        b = self._fh.read(n)
        if len(b) < n:
            raise EOFError("GGUF header ended early")
        return b

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.take(8))[0]

    def gstr(self) -> str:
        return self.take(self.u64()).decode("utf-8", "replace")

    def value(self, vtype: int):
        """Read (and return scalars for) one value; arrays are read past and
        reported as None so we never materialise the token vocab."""
        if vtype in _FIXED:
            fmt, size = _FIXED[vtype]
            return struct.unpack(fmt, self.take(size))[0]
        if vtype == _STR:
            return self.gstr()
        if vtype == _ARR:
            atype = self.u32()
            alen = self.u64()
            for _ in range(alen):
                self.value(atype)  # advance only
            return None
        raise ValueError(f"unknown GGUF value type {vtype}")


def _read_header(reader: _Reader) -> tuple[int, dict] | None:
    """(tensor_count, scalar/string metadata), or None if this is no GGUF."""
    if reader.take(4) != _MAGIC:
        return None
    if reader.u32() not in (2, 3):
        return None
    tensors = reader.u64()
    kv_count = reader.u64()
    if kv_count > 1_000_000:  # guard against a bogus/huge count
        return None
    meta: dict = {}
    for _ in range(kv_count):
        key = reader.gstr()
        val = reader.value(reader.u32())
        if isinstance(val, (int, str)):
            meta[key] = val
    return tensors, meta


def read_metadata(path: str) -> dict:
    """Scalar/string metadata from a GGUF file's header, or {} if unreadable."""
    try:
        with open(path, "rb") as fh:
            header = _read_header(_Reader(fh))
            return header[1] if header else {}
    except (EOFError, ValueError, OSError, struct.error):
        return {}


def tensor_sizes(path: str) -> list[tuple[str, int]] | None:
    """(name, bytes in the file) for every tensor, or None if unreadable.

    A size is the distance to the next tensor's data, so it includes alignment
    padding and needs no table of quantization types.
    """
    try:
        with open(path, "rb") as fh:
            reader = _Reader(fh)
            header = _read_header(reader)
            if not header or header[0] > 1_000_000:
                return None
            count, meta = header
            infos = []
            for _ in range(count):
                name = reader.gstr()
                for _ in range(reader.u32()):
                    reader.u64()  # dimension
                reader.u32()  # type
                infos.append((reader.u64(), name))
            align = meta.get("general.alignment") or 32
            start = (fh.tell() + align - 1) // align * align
        data = os.path.getsize(path) - start
        infos.sort()
        ends = [offset for offset, _ in infos[1:]] + [data]
        sizes = [(name, end - offset) for (offset, name), end in zip(infos, ends)]
        return None if any(size < 0 for _, size in sizes) else sizes
    except (EOFError, ValueError, OSError, struct.error):
        return None


def model_shape(path: str) -> dict | None:
    """The fields needed to size the KV cache, or None when they are missing.

    Returns arch, n_layers, n_head_kv, head_dim and n_ctx_train (the model's
    trained context length, 0 if absent).
    """
    meta = read_metadata(path)
    arch = meta.get("general.architecture")
    if not isinstance(arch, str) or not arch:
        return None

    def field(suffix):
        return meta.get(f"{arch}.{suffix}")

    n_layers = field("block_count")
    n_head = field("attention.head_count")
    n_embd = field("embedding_length")
    if not (isinstance(n_layers, int) and isinstance(n_head, int) and isinstance(n_embd, int)) \
            or n_layers <= 0 or n_head <= 0 or n_embd <= 0:
        return None

    n_head_kv = field("attention.head_count_kv")
    if not isinstance(n_head_kv, int) or n_head_kv <= 0:
        n_head_kv = n_head
    key_len = field("attention.key_length")
    head_dim = key_len if isinstance(key_len, int) and key_len > 0 else n_embd // n_head
    ctx_train = field("context_length")
    return {
        "arch": arch,
        "n_layers": n_layers,
        "n_head_kv": n_head_kv,
        "head_dim": head_dim,
        "n_ctx_train": ctx_train if isinstance(ctx_train, int) and ctx_train > 0 else 0,
    }

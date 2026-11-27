"""Measurement-based context auto-tuning for the local llama.cpp server.

A model's KV-cache size per token cannot be computed reliably from GGUF
metadata - compressed / latent-attention architectures (Qwen3.5, DeepSeek)
store far less than `layers x kv_heads x head_dim` implies, so a formula
under-shoots by many times. Instead we *measure*: start the server at a
candidate context and read how much GPU memory spilled to system RAM
(`llama_server.gpu_shared_mib`, the same counter the spill warning uses).
Spill grows monotonically with context once the model is loaded, so a binary
search finds the largest context that still fits with negligible spill.

This is architecture-proof: the real engine on the real GPU is the oracle.
The cost is one server start per trial (~2 trials when the model's trained
context already fits, ~8 when it must be searched down).
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Callable

from helpers import gguf, llama_server

# Spill (MiB) at or below which a context is considered to fit. The idle
# driver/weights already show a few hundred MiB even when fully resident
# (see llama_server.SPILL_WARN_MIB), so this reuses that same boundary.
DEFAULT_MAX_SPILL_MIB = llama_server.SPILL_WARN_MIB
CONTEXT_STEP = 1024
MIN_CONTEXT = 2048
HARD_MAX_CONTEXT = 131072
# Returned by a trial that could not even launch (weights don't fit, etc.).
DOES_NOT_FIT = 10**9


def tune_context(
    measure: Callable[[int], int],
    lo: int,
    hi: int,
    max_spill_mib: int = DEFAULT_MAX_SPILL_MIB,
    step: int = CONTEXT_STEP,
    on_trial: Callable[[dict], None] | None = None,
) -> tuple[int, list[dict]]:
    """Largest context in [lo, hi] (snapped to `step`) whose measured spill is
    <= max_spill_mib. `measure(context) -> spill_mib` is the expensive probe.

    Returns (best_context, trace); best_context is 0 when even `lo` overflows
    (the weights/layers themselves don't fit - lower gpu_layers). Monotonic
    spill is assumed, so this is a binary search: ~2 probes when `hi` fits,
    ~log2((hi-lo)/step) otherwise.
    """
    lo = max(step, (lo // step) * step)
    hi = max(lo, (hi // step) * step)
    trace: list[dict] = []

    def fits(context: int) -> bool:
        spill = measure(context)
        row = {"context": context, "spill_mib": spill, "fits": spill <= max_spill_mib}
        trace.append(row)
        if on_trial:
            on_trial(row)
        return row["fits"]

    if not fits(lo):
        return 0, trace
    if fits(hi):
        return hi, trace

    best, low, high = lo, lo, hi
    while high - low > step:
        mid = (((low + high) // 2) // step) * step
        if mid <= low:
            mid = low + step
        if fits(mid):
            best, low = mid, mid
        else:
            high = mid
    return best, trace


def _context_range(model_path: str) -> tuple[int, int]:
    """[MIN_CONTEXT, model's trained context] clamped to the hard cap."""
    shape = gguf.model_shape(model_path) if model_path else None
    trained = (shape or {}).get("n_ctx_train") or HARD_MAX_CONTEXT
    return MIN_CONTEXT, max(MIN_CONTEXT, min(int(trained), HARD_MAX_CONTEXT))


def make_spill_probe(sup, base_config, settle_seconds: float = llama_server.SPILL_SETTLE_SECONDS):
    """A `measure(context)` that starts the server at that context, lets it
    settle, and returns its spill in MiB (DOES_NOT_FIT if it won't launch)."""

    def measure(context: int) -> int:
        sup.stop()
        cfg = replace(base_config, context_size=int(context))
        try:
            sup.start(cfg)
        except llama_server.SupervisorError:
            return DOES_NOT_FIT
        time.sleep(settle_seconds)
        pid = sup.status().get("pid")
        if not pid:
            return DOES_NOT_FIT
        spill = llama_server.gpu_shared_mib(int(pid))
        return spill if spill is not None else 0

    return measure


def autotune_context(
    sup,
    base_config,
    *,
    max_spill_mib: int = DEFAULT_MAX_SPILL_MIB,
    on_trial: Callable[[dict], None] | None = None,
    measure: Callable[[int], int] | None = None,
) -> dict:
    """Drive the real server to find the best context for `base_config`'s
    model + gpu_layers + flags. Leaves the server stopped afterwards; the
    caller applies the result and restarts. `measure` is injectable for tests.
    """
    if not base_config.model:
        return {"ok": False, "reason": "Choose a GGUF model first."}
    lo, hi = _context_range(base_config.model)
    probe = measure or make_spill_probe(sup, base_config)
    try:
        best, trace = tune_context(probe, lo, hi, max_spill_mib=max_spill_mib, on_trial=on_trial)
    finally:
        if measure is None:
            sup.stop()
    if best <= 0:
        return {"ok": False, "reason": "The model does not fit on the GPU even at minimum context - lower GPU layers.",
                "trace": trace}
    fit = next((t for t in trace if t["context"] == best), None)
    return {
        "ok": True,
        "context_size": best,
        "spill_mib": fit["spill_mib"] if fit else None,
        "trials": len(trace),
        "trace": trace,
        "reason": f"Largest context that fits with <= {max_spill_mib} MiB spill, measured over {len(trace)} trials.",
    }


# ------------------------------------------------------------------ background job

# Auto-tuning restarts the server several times over a few minutes, so the
# WebUI runs it as a background job and polls its progress. One at a time.
class _Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.done = False
        self.trials: list[dict] = []
        self.result: dict | None = None


_job = _Job()


def start_job(sup, base_config) -> dict:
    """Begin an auto-tune in a background thread. {ok: False} if one is already
    running or no model is set."""
    if not base_config.model:
        return {"ok": False, "reason": "Choose a GGUF model first."}
    with _job.lock:
        if _job.running:
            return {"ok": False, "reason": "An auto-tune is already running."}
        _job.running, _job.done, _job.trials, _job.result = True, False, [], None

    def on_trial(row: dict) -> None:
        with _job.lock:
            _job.trials.append(row)

    def run() -> None:
        try:
            res = autotune_context(sup, base_config, on_trial=on_trial)
        except Exception as exc:  # never leave the job stuck "running"
            res = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
        with _job.lock:
            _job.result, _job.done, _job.running = res, True, False

    threading.Thread(target=run, name="llama-autotune", daemon=True).start()
    return {"ok": True, "started": True}


def job_status() -> dict:
    with _job.lock:
        return {"running": _job.running, "done": _job.done,
                "trials": list(_job.trials), "result": _job.result}

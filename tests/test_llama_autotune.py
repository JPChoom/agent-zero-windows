"""Measurement-based context auto-tuning (helpers/llama_autotune.py) - T1.
Pure binary-search logic + the spill probe, exercised with synthetic spill
curves and a fake supervisor. No GPU or model."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from helpers import llama_autotune, llama_server


def _curve(fit_ceiling: int, base: int = 300, slope_per_1k: int = 100):
    """Spill (MiB): flat `base` up to fit_ceiling, then climbs above it."""
    def spill(ctx: int) -> int:
        over = max(0, ctx - fit_ceiling)
        return base + (over // 1024) * slope_per_1k
    return spill


# -- pure binary search ---------------------------------------------------------

def test_returns_hi_in_two_trials_when_everything_fits():
    best, trace = llama_autotune.tune_context(_curve(200_000), lo=2048, hi=65536, max_spill_mib=600)
    assert best == 65536 and len(trace) == 2  # lo fits, hi fits -> done


def test_converges_to_the_fit_boundary():
    # fits up to 65536 (spill 300); above, +100 MiB per 1k; ceiling 600 -> ~+3k
    best, trace = llama_autotune.tune_context(_curve(65536), lo=2048, hi=131072, max_spill_mib=600)
    assert 65536 <= best <= 69632
    probe = _curve(65536)
    assert probe(best) <= 600 and probe(best + 1024) > 600
    assert len(trace) < 12  # binary search, not linear


def test_zero_when_even_minimum_context_overflows():
    best, trace = llama_autotune.tune_context(lambda ctx: llama_autotune.DOES_NOT_FIT, lo=2048, hi=65536)
    assert best == 0 and len(trace) == 1  # bailed at lo


# -- the spill probe ------------------------------------------------------------

@dataclass
class _Cfg:
    model: str = "m.gguf"
    context_size: int = 8192
    gpu_layers: int = 99
    extra_args: list = field(default_factory=list)
    vram_check: bool = True


class _FakeSup:
    def __init__(self):
        self.ctx = None
        self.starts = []
        self.fail_at = set()

    def stop(self):
        pass

    def start(self, cfg):
        if cfg.context_size in self.fail_at:
            raise llama_server.SupervisorError("won't launch")
        self.ctx = cfg.context_size
        self.starts.append(cfg.context_size)

    def status(self):
        return {"pid": 4321}


def test_probe_starts_each_context_and_reads_spill(monkeypatch):
    sup = _FakeSup()
    monkeypatch.setattr(llama_server, "gpu_shared_mib", lambda pid: _curve(65536)(sup.ctx))
    probe = llama_autotune.make_spill_probe(sup, _Cfg(), settle_seconds=0)
    assert probe(32768) == 300                       # fits
    assert probe(98304) > 600                         # spills
    assert sup.starts == [32768, 98304]


def test_probe_reports_launch_failure_as_not_fitting(monkeypatch):
    sup = _FakeSup()
    sup.fail_at = {120000}
    monkeypatch.setattr(llama_server, "gpu_shared_mib", lambda pid: 300)
    probe = llama_autotune.make_spill_probe(sup, _Cfg(), settle_seconds=0)
    assert probe(120000) == llama_autotune.DOES_NOT_FIT


# -- end to end (injected measure) ---------------------------------------------

def test_autotune_drives_the_trained_context_range(monkeypatch):
    monkeypatch.setattr(llama_autotune.gguf, "model_shape",
                        lambda p: {"arch": "qwen35", "n_layers": 65, "n_head_kv": 8, "head_dim": 128, "n_ctx_train": 65536})
    out = llama_autotune.autotune_context(_FakeSup(), _Cfg(), measure=_curve(200_000))
    assert out["ok"] and out["context_size"] == 65536  # trained max fits
    assert out["spill_mib"] == 300 and out["trials"] >= 2


def test_autotune_reports_when_nothing_fits(monkeypatch):
    monkeypatch.setattr(llama_autotune.gguf, "model_shape",
                        lambda p: {"arch": "x", "n_layers": 1, "n_head_kv": 1, "head_dim": 1, "n_ctx_train": 65536})
    out = llama_autotune.autotune_context(_FakeSup(), _Cfg(), measure=lambda ctx: llama_autotune.DOES_NOT_FIT)
    assert out["ok"] is False and "does not fit" in out["reason"].lower()


def test_autotune_needs_a_model():
    out = llama_autotune.autotune_context(_FakeSup(), _Cfg(model=""), measure=lambda ctx: 0)
    assert out["ok"] is False

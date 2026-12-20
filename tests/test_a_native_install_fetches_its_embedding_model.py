# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2635`. A native install downloads the local embedding model, as the image carries it.

Booted from a clean checkout of `89827c7` with no `data/`, a native install
logged *"FastEmbed init failed: the local embedding model is not downloaded,
and Pantheon does not fetch models on its own"*, and memory and document search
fell back to keywords (`MemoryVectorStore DEGRADED`). The Docker image bakes the
model at build (`B1712`); the Windows and macOS launchers had no such step. The
owner, 2026-12-20: *"Yes, download it"*.

`scripts/fetch-embedding-model.py` runs from both launchers after the
requirements and setup. It skips when the app's own test says a model is there,
and a failed download never stops the launch.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "fetch-embedding-model.py"


def _load():
    spec = importlib.util.spec_from_file_location("_fetch_embedding_model", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_default_is_the_apps_and_the_images():
    from src import embeddings

    mod = _load()
    assert mod.DEFAULT_MODEL == embeddings._DEFAULT_FASTEMBED_MODEL
    assert f"FASTEMBED_SEED_MODEL={mod.DEFAULT_MODEL}" in (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_a_cached_model_is_not_fetched_again(monkeypatch, capsys):
    import src.embedding_lanes as lanes

    monkeypatch.setattr(lanes, "fastembed_model_is_cached", lambda: True)
    called = []
    monkeypatch.setitem(sys.modules, "fastembed",
                        types.SimpleNamespace(TextEmbedding=lambda *a, **k: called.append(a)))
    assert _load().main() == 0
    assert called == []
    assert "already on disk" in capsys.readouterr().out


def test_it_fetches_into_the_cache_the_app_reads(monkeypatch, tmp_path, capsys):
    import src.constants as constants
    import src.embedding_lanes as lanes

    monkeypatch.setattr(lanes, "fastembed_model_is_cached", lambda: False)
    monkeypatch.setattr(constants, "FASTEMBED_CACHE_DIR", str(tmp_path / "fastembed_cache"))
    monkeypatch.delenv("FASTEMBED_MODEL", raising=False)
    seen = {}

    def fake(model, cache_dir):
        seen.update(model=model, cache_dir=cache_dir)
        out = Path(cache_dir) / "models--x" / "model.onnx"
        out.parent.mkdir(parents=True)
        out.write_bytes(b"onnx")

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=fake))
    assert _load().main() == 0
    assert seen == {"model": "sentence-transformers/all-MiniLM-L6-v2",
                    "cache_dir": str(tmp_path / "fastembed_cache")}
    assert "ready" in capsys.readouterr().out


def test_no_network_never_stops_the_launch(monkeypatch, tmp_path, capsys):
    import src.constants as constants
    import src.embedding_lanes as lanes

    monkeypatch.setattr(lanes, "fastembed_model_is_cached", lambda: False)
    monkeypatch.setattr(constants, "FASTEMBED_CACHE_DIR", str(tmp_path / "c"))

    def offline(*a, **k):
        raise ValueError("Could not load model from any source.")

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=offline))
    assert _load().main() == 0
    assert "Pantheon still starts" in capsys.readouterr().out


@pytest.mark.parametrize("launcher", ["launch-windows.ps1", "start-macos.sh"])
def test_both_launchers_run_it_after_setup(launcher):
    text = (ROOT / launcher).read_text(encoding="utf-8")
    assert "fetch-embedding-model.py" in text
    assert text.index("setup.py") < text.index("fetch-embedding-model.py")

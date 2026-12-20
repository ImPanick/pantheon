#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2635`. Put the local embedding model on disk during a native install.

The Docker image bakes it while it is built (`B1712`), so memory and document
search are semantic on a fresh container. A native install had no such step:
the running app will not fetch a model on its own (`allow_model_download`,
`Law 16`), so a fresh Windows or macOS install searched by keywords until
someone found that switch. The owner, 2026-12-20, asked whether the launchers
should download it at install as the image does: *"Yes, download it"*.

`launch-windows.ps1` and `start-macos.sh` run this with the app's own Python
after the requirements are installed. Installing is the install reaching
Hugging Face the way `pip install` reaches PyPI; the running app still reaches
nobody. It does nothing when a model is already cached (the app's own test,
`embedding_lanes.fastembed_model_is_cached`), and it never fails the launch:
without network the app starts as before and says what is missing.

    python scripts/fetch-embedding-model.py
"""
from __future__ import annotations

import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

#: The app's default (`src/embeddings._DEFAULT_FASTEMBED_MODEL`), and the image's
#: `FASTEMBED_SEED_MODEL`.
DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def main() -> int:
    from src.constants import FASTEMBED_CACHE_DIR
    from src.embedding_lanes import fastembed_model_is_cached

    if fastembed_model_is_cached():
        print("Embedding model already on disk - skipping.")
        return 0
    model = os.getenv("FASTEMBED_MODEL") or DEFAULT_MODEL
    print(f"Downloading the local embedding model ({model}, about 90 MB, once)...")
    try:
        from fastembed import TextEmbedding

        os.makedirs(FASTEMBED_CACHE_DIR, exist_ok=True)
        TextEmbedding(model, cache_dir=FASTEMBED_CACHE_DIR)
    except Exception as e:  # noqa: BLE001 — never fail the launch over this
        print(f"Could not download it ({type(e).__name__}: {e}). Pantheon still starts; "
              "memory and document search use keywords until the model is there.")
        return 0
    if not glob.glob(os.path.join(FASTEMBED_CACHE_DIR, "**", "*.onnx"), recursive=True):
        print("The download finished without a model file; search will use keywords.")
        return 0
    print("Embedding model ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

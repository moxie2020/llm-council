"""Local text embeddings for meaning-based search. No network, no cost.

Uses the small static embedding table bundled in the `wordllama` package
(MIT; the vectors derive from Llama token embeddings): a passage is the mean of
its token vectors. It finds paraphrases that keyword search misses, but is much
weaker than a hosted embedding model, so it only ever complements keyword search
(see knowledge.search). If the package is missing, search falls back to keywords.
"""

import importlib.util
import os
import threading
from typing import List, Optional

DIMENSIONS = 256
MAX_TOKENS = 512

_lock = threading.Lock()
_model = None
_failed = False


def _load():
    global _model, _failed
    with _lock:
        if _model is not None or _failed:
            return _model
        try:
            if os.getenv("SEMANTIC_SEARCH", "on").strip().lower() in ("off", "0", "false", "no"):
                raise RuntimeError("turned off by SEMANTIC_SEARCH")
            import numpy as np
            from safetensors import safe_open
            from tokenizers import Tokenizer

            # The files are read directly: the package's own loader looks online
            base = os.path.dirname(importlib.util.find_spec("wordllama").origin)
            tokenizer = Tokenizer.from_file(os.path.join(base, "tokenizers", "l2_supercat_tokenizer_config.json"))
            tokenizer.enable_truncation(MAX_TOKENS)
            tokenizer.no_padding()
            with safe_open(os.path.join(base, "weights", "l2_supercat_256.safetensors"), "np") as f:
                weights = f.get_tensor("embedding.weight")
            _model = (np, tokenizer, weights)
        except Exception as e:
            _failed = True
            print(f"Semantic search unavailable, using keyword search only: {e}")
        return _model


def available() -> bool:
    return _load() is not None


def embed(texts: List[str]) -> Optional[List[bytes]]:
    """One normalised float16 vector per text, as bytes; None if unavailable."""
    model = _load()
    if model is None:
        return None
    np, tokenizer, weights = model
    out = []
    for enc in tokenizer.encode_batch([t or " " for t in texts], add_special_tokens=False):
        v = weights[enc.ids].astype(np.float32).mean(axis=0) if enc.ids else np.zeros(DIMENSIONS, np.float32)
        norm = float(np.linalg.norm(v))
        out.append((v / norm if norm else v).astype(np.float16).tobytes())
    return out


def similarities(query: bytes, vectors: List[bytes]) -> List[float]:
    """Cosine similarity of the query to each stored vector."""
    if not vectors:
        return []
    np = _load()[0]
    matrix = np.frombuffer(b"".join(vectors), dtype=np.float16).reshape(len(vectors), DIMENSIONS).astype(np.float32)
    return (matrix @ np.frombuffer(query, dtype=np.float16).astype(np.float32)).tolist()

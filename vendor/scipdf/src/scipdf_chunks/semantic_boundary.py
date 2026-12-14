from __future__ import annotations

from dataclasses import dataclass
import numpy as np

from .chunking_common import lexical_tfidf_adjacent_similarities


@dataclass
class HybridSemanticScorer:
    requested_mode: str = "auto"
    model_name: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

    def __post_init__(self):
        mode = (self.requested_mode or "auto").lower()
        self.method = "lexical_tfidf"
        self.model = None
        self.fallback_reason: str | None = None
        if mode == "off":
            self.method = "off"
            return
        if mode in ("auto", "embedding"):
            try:
                from sentence_transformers import SentenceTransformer
                self.model = SentenceTransformer(self.model_name)
                self.method = "sentence_transformer"
                return
            except Exception as e:
                if mode == "embedding":
                    raise RuntimeError(
                        f"Could not initialize SentenceTransformer '{self.model_name}': {type(e).__name__}: {e}"
                    ) from e
                self.fallback_reason = f"{type(e).__name__}: {e}"
        self.method = "lexical_tfidf"

    def adjacent_similarities(self, texts: list[str]) -> list[float]:
        if len(texts) < 2:
            return []
        if self.method == "off":
            return [1.0] * (len(texts) - 1)
        if self.method == "sentence_transformer" and self.model is not None:
            arr = self.model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
            arr = np.asarray(arr, dtype=np.float32)
            return [float(x) for x in np.sum(arr[:-1] * arr[1:], axis=1)]
        return lexical_tfidf_adjacent_similarities(texts)


def build_hybrid_semantic_scorer(mode: str = "auto", model_name: str | None = None) -> HybridSemanticScorer:
    return HybridSemanticScorer(
        requested_mode=mode,
        model_name=model_name or "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    )

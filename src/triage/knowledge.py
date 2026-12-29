"""Finds the sections of the shop's own documents that fit an email."""

import re
from pathlib import Path

import numpy as np

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"  # small, runs on the server, French and English in one space


class Knowledge:
    def __init__(self, documents: dict[str, str], cache: str = "", light: str = ""):
        """`light`: the folder made by triage.light, which needs less memory."""
        if light:
            from .light import LightModel

            self.model = LightModel(Path(light))
        else:
            from fastembed import TextEmbedding

            self.model = TextEmbedding(MODEL, threads=2, **({"cache_dir": cache} if cache else {}))
        self.sections = []
        for text in documents.values():
            title = re.search(r"^# (.+)$", text, re.M)[1]
            for part in re.split(r"^## ", text, flags=re.M)[1:]:
                heading, _, body = part.partition("\n")
                self.sections.append({"id": f"{title} › {heading.strip()}", "text": body.strip()})
        self.vectors = self.embed([f"{s['id']}\n{s['text']}" for s in self.sections])

    def embed(self, texts: list[str]) -> np.ndarray:
        v = np.array(list(self.model.embed(texts)))
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    def search(self, subject: str, body: str, limit: int = 8) -> list[dict]:
        """Each sentence searches on its own, because one email often asks two things."""
        parts = [subject, *re.split(r"(?<=[.?!])\s+|\n+", body)]
        parts = [p.strip() for p in parts if len(p.strip()) > 8][:20] or [subject or body or "?"]
        best = (self.embed(parts) @ self.vectors.T).max(axis=0)
        return [self.sections[i] for i in np.argsort(-best)[:limit]]

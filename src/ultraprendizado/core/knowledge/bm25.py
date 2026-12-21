"""BM25 (Okapi) em Python puro com tokenização para português (sem dependências)."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Stopwords curtas de português (o vocabulário é pequeno de propósito: em
# perguntas técnicas, termos curtos como "io", "db" e "no" podem ser relevantes).
STOPWORDS: frozenset[str] = frozenset(
    """
    a o as os um uma uns umas de do da dos das em no na nos nas por pelo pela pelos pelas
    para com sem sobre entre ate apos e ou mas que se como quando onde qual quais quem
    seu sua seus suas meu minha meus minhas este esta estes estas esse essa esses essas
    isso isto aquilo ele ela eles elas eu tu voce voces nos ja nao sim muito mais menos
    ao aos aonde cada todo toda todos todas
    """.split()
)


def fold(text: str) -> str:
    """Minúsculas e sem acentos."""
    normalized = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


def tokenize(text: str, *, remove_stopwords: bool = True) -> list[str]:
    tokens = _TOKEN_RE.findall(fold(text))
    if remove_stopwords:
        filtered = [token for token in tokens if token not in STOPWORDS]
        if filtered:
            return filtered
    return tokens


class BM25:
    """Índice BM25 Okapi construído em memória sobre uma lista de documentos."""

    def __init__(self, documents: list[str], *, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.doc_count = len(documents)
        self.doc_tokens = [tokenize(document) for document in documents]
        self.doc_lengths = [len(tokens) for tokens in self.doc_tokens]
        self.avg_length = (sum(self.doc_lengths) / self.doc_count) if self.doc_count else 0.0
        self.doc_freqs: Counter[str] = Counter()
        for tokens in self.doc_tokens:
            for token in set(tokens):
                self.doc_freqs[token] += 1

    def _idf(self, token: str) -> float:
        df = self.doc_freqs.get(token, 0)
        if df == 0:
            return 0.0
        # variante sempre positiva do IDF clássico
        return math.log(1.0 + (self.doc_count - df + 0.5) / (df + 0.5))

    def scores(self, query: str) -> list[float]:
        if self.doc_count == 0:
            return []
        terms = tokenize(query)
        if not terms:
            return [0.0] * self.doc_count
        result: list[float] = []
        for tokens, length in zip(self.doc_tokens, self.doc_lengths, strict=True):
            counts = Counter(tokens)
            score = 0.0
            for term in terms:
                tf = counts.get(term, 0)
                if tf == 0:
                    continue
                denom = tf + self.k1 * (1.0 - self.b + self.b * (length / self.avg_length if self.avg_length else 0.0))
                score += self._idf(term) * (tf * (self.k1 + 1.0)) / denom
            result.append(score)
        return result

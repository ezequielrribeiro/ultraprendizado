"""Conversão de legendas/transcrições (.srt, .vtt, texto) em Markdown limpo.

Inspirado no pipeline de documentos do ``automate-rag``: o material bruto é
normalizado para Markdown antes de ser indexado. Aqui o foco são transcrições
de aulas (inclusive legendas automáticas "rolantes", com cues repetidos).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from ..parser import MaterialError

_TIMESTAMP = r"(?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3}"
_CUE_RE = re.compile(rf"^\s*({_TIMESTAMP})\s*-->\s*({_TIMESTAMP})(?:\s+.*)?$")
_TAG_RE = re.compile(r"<[^>]+>")
_SPEAKER_RE = re.compile(r"<v(?:\.[^\s>]+)?\s+([^>]+)>", re.IGNORECASE)
_NON_SPEECH_RE = re.compile(
    r"^\s*[\[(](?:music|música|musica|applause|aplausos|laughter|risos|silence|silêncio|inaudible|inaudível)[\])]\s*$",
    re.IGNORECASE,
)
_INLINE_WS = re.compile(r"[ \t]+")


@dataclass
class Cue:
    start: float
    end: float
    text: str


def _parse_timestamp(value: str) -> float:
    value = value.replace(",", ".")
    parts = value.split(":")
    if len(parts) == 2:
        minutes, seconds = parts
        hours = "0"
    elif len(parts) == 3:
        hours, minutes, seconds = parts
    else:  # pragma: no cover - regex garante 2 ou 3 partes
        raise ValueError(f"timestamp inválido: {value}")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _clean_cue_text(raw_lines: list[str]) -> str:
    lines: list[str] = []
    for line in raw_lines:
        text = _SPEAKER_RE.sub(lambda m: f"{m.group(1).strip()}: ", line)
        text = _TAG_RE.sub("", text)
        text = html.unescape(text).replace("\u200b", "").replace("\ufeff", "")
        text = _INLINE_WS.sub(" ", text).strip()
        if not text or _NON_SPEECH_RE.match(text):
            continue
        lines.append(text)
    return " ".join(lines).strip()


def parse_cues(text: str) -> list[Cue]:
    """Extrai cues de SRT ou WebVTT, ignorando cabeçalhos, NOTEs, STYLE e ids."""
    text = (text or "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    cues: list[Cue] = []
    index = 0
    block_skip = {"NOTE", "STYLE", "REGION"}
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if stripped.startswith("WEBVTT") or stripped in ("Kind: captions",) or stripped.startswith("Language:"):
            index += 1
            continue
        if stripped.split(" ", 1)[0] in block_skip:
            # bloco especial do WebVTT: vai até a próxima linha em branco
            while index < len(lines) and lines[index].strip():
                index += 1
            continue
        match = _CUE_RE.match(line)
        if not match:
            index += 1
            continue
        start = _parse_timestamp(match.group(1))
        end = _parse_timestamp(match.group(2))
        index += 1
        raw_lines: list[str] = []
        while index < len(lines) and lines[index].strip():
            if _CUE_RE.match(lines[index]):
                break  # cue sem linha em branco separando o próximo
            raw_lines.append(lines[index])
            index += 1
        cleaned = _clean_cue_text(raw_lines)
        if cleaned:
            cues.append(Cue(start=start, end=end, text=cleaned))
    return cues


def _dedupe_rolling(cues: list[Cue]) -> list[tuple[float, float, str]]:
    """Remove repetições típicas de legendas automáticas (janela deslizante).

    Devolve a lista de (início, fim, trecho novo) acrescentada por cada cue.
    """
    pieces: list[tuple[float, float, str]] = []
    previous_words: list[str] = []
    previous_end: float | None = None
    for cue in cues:
        text = cue.text.strip()
        if not text:
            continue
        words = text.split()
        # Legendas "rolantes" só repetem texto em cues contíguos; após uma pausa,
        # a fala é nova e não deve ter o prefixo removido.
        contiguous = previous_end is not None and -0.5 <= (cue.start - previous_end) <= 1.0
        if not previous_words or not contiguous:
            addition = words
        elif text == " ".join(previous_words) or words == previous_words:
            addition = []
        elif len(text) >= len(" ".join(previous_words)) and text.startswith(" ".join(previous_words)):
            addition = text[len(" ".join(previous_words)) :].split()
        elif len(previous_words) >= len(words) and previous_words[-len(words) :] == words:
            addition = []
        else:
            max_overlap = min(len(previous_words), len(words))
            overlap = 0
            for size in range(max_overlap, 0, -1):
                if previous_words[-size:] == words[:size]:
                    overlap = size
                    break
            addition = words[overlap:]
        if addition:
            pieces.append((cue.start, cue.end, " ".join(addition)))
        previous_words = words
        previous_end = cue.end
    return pieces


def _join_pieces(pieces: list[tuple[float, float, str]], max_paragraph_chars: int = 600) -> list[str]:
    paragraphs: list[str] = []
    current: list[str] = []
    current_len = 0
    last_end: float | None = None

    def flush() -> None:
        nonlocal current, current_len
        if current:
            paragraphs.append(" ".join(current))
        current = []
        current_len = 0

    for start, end, text in pieces:
        gap = (start - last_end) if last_end is not None else 0.0
        if current and gap > 1.5:
            flush()
        if current and current_len + len(text) > max_paragraph_chars:
            flush()
        current.append(text)
        current_len += len(text) + 1
        last_end = end
    flush()
    return paragraphs


def convert_transcript(text: str, *, title: str = "Transcrição") -> str:
    """Converte legendas SRT/VTT em Markdown (``# Título`` + parágrafos)."""
    cues = parse_cues(text)
    if not cues:
        raise MaterialError(
            "não foi possível encontrar legendas válidas no arquivo (esperado .srt ou .vtt com timestamps)"
        )
    pieces = _dedupe_rolling(cues)
    paragraphs = _join_pieces(pieces)
    if not paragraphs:  # pragma: no cover - cues não vazios sempre geram ao menos um trecho
        raise MaterialError("a transcrição não contém texto aproveitável")
    heading = (title or "Transcrição").strip() or "Transcrição"
    body = "\n\n".join(paragraphs)
    return f"# {heading}\n\n{body}\n"

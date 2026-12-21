import pytest

from ultraprendizado.core.knowledge.transcripts import convert_transcript, parse_cues
from ultraprendizado.core.parser import MaterialError

SRT_ROLLING = """1
00:00:00,000 --> 00:00:02,000
olá pessoal

2
00:00:02,000 --> 00:00:04,000
olá pessoal bem vindos

3
00:00:04,000 --> 00:00:06,000
bem vindos ao curso de python

4
00:00:10,500 --> 00:00:12,000
<i>hoje vamos falar de listas</i>

5
00:00:12,000 --> 00:00:14,000
[Music]

6
00:00:14,000 --> 00:00:16,000
listas são mutáveis e tuplas são imutáveis
"""

VTT_SAMPLE = """WEBVTT
Kind: captions
Language: pt-BR

NOTE comentário interno
isto não deve aparecer

STYLE
::cue { color: white }

cue-1
00:00:01.000 --> 00:00:03.500 align:start position:0%
<v Professor>Primeira frase da aula.

00:03.500 --> 00:05.000
Segunda frase &amp; continuação.
"""


def test_srt_conversion_removes_timestamps_tags_and_rolling_duplicates():
    cues = parse_cues(SRT_ROLLING)
    assert len(cues) == 5  # [Music] foi descartado
    result = convert_transcript(SRT_ROLLING, title="Aula 1 — Introdução")
    assert result.startswith("# Aula 1 — Introdução\n\n")
    assert "-->" not in result and "00:00" not in result
    assert "<i>" not in result and "[Music]" not in result
    assert "olá pessoal bem vindos ao curso de python" in result
    assert result.count("olá pessoal") == 1
    assert result.count("bem vindos") == 1
    assert "hoje vamos falar de listas" in result
    assert "listas são mutáveis e tuplas são imutáveis" in result
    # pausa > 1,5 s gera novo parágrafo
    assert "\n\n" in result.split("\n\n", 1)[1]


def test_vtt_conversion_skips_metadata_and_keeps_speaker():
    result = convert_transcript(VTT_SAMPLE, title="Aula VTT")
    assert result == "# Aula VTT\n\nProfessor: Primeira frase da aula. Segunda frase & continuação.\n"
    assert "NOTE" not in result and "color: white" not in result and "align:start" not in result


def test_vtt_without_hours_and_without_speaker():
    text = "WEBVTT\n\n00:01.000 --> 00:02.000\nPrimeira parte\n\n00:02.000 --> 00:03.000\nsegunda parte\n"
    result = convert_transcript(text, title="Teste")
    assert "Primeira parte segunda parte" in result


def test_default_title_and_paragraph_breaks_on_long_text():
    lines = ["WEBVTT", ""]
    for i in range(12):
        start = i * 5
        lines += [
            f"00:{start:02d}.000 --> 00:{start + 4:02d}.000",
            f"Frase número {i} com conteúdo suficiente para o parágrafo.",
        ]
        lines.append("")
    result = convert_transcript("\n".join(lines))
    assert result.startswith("# Transcrição\n\n")
    paragraphs = [p for p in result.split("\n\n")[1:] if p.strip()]
    assert len(paragraphs) >= 2
    assert "Frase número 11" in result


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        "isto não é uma legenda",
        "WEBVTT\n\nNOTE sem cues\n",
        "1\n00:00:01,000 --> 00:00:02,000\n[Music]\n",
    ],
)
def test_invalid_transcript_raises_material_error(invalid):
    with pytest.raises(MaterialError, match="legendas válidas"):
        convert_transcript(invalid)

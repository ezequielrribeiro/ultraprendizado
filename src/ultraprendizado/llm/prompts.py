"""Templates de prompt (pt-BR padrão e en-US) para geração de curso, guia enxuto e avaliação."""

from __future__ import annotations

import json
from typing import Any

from ..core.models import TaskKind
from ..i18n import current_locale, normalize_locale

PROMPT_VERSION = "v2"

# Chaves de payload que controlam o aplicativo e não precisam ser repetidas no
# bloco de dados de entrada enviado ao modelo.
_INTERNAL_PAYLOAD_KEYS = {
    "knowledge_context",
    "knowledge_refs",
    "knowledge_mode",
    "knowledge_warning",
    "source_text",
    "return_url",
    "allowed_refs",
}


def _is_english(locale: str | None) -> bool:
    return normalize_locale(locale or current_locale()) == "en-US"


def _prompt_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if key not in _INTERNAL_PAYLOAD_KEYS}


def _json_block(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


_COURSE_SCHEMA = """{
  "title": "título curto do curso",
  "anchor": "projeto âncora (skill) ou objetivo/meta da prova (exam)",
  "blueprint_markdown": "# Título\\n\\nMarkdown do metaprendizado (skill) ou do edital/blueprint priorizado (exam)",
  "modules": [
    {
      "title": "título do módulo",
      "priority": "A | B | C",
      "rationale": "por que este módulo importa e por que tem esta prioridade",
      "items": [
        {
          "type": "challenge | feynman | flashcard | question",
          "prompt": "enunciado completo do item",
          "options": ["alternativa A", "alternativa B", "..."],
          "correct_options": [1],
          "answer_key": "critérios de aceite (challenge/feynman), resposta curta (flashcard) ou gabarito comentado (question)",
          "explanation": "explicação enxuta para o feedback",
          "tags": ["tópico"]
        }
      ]
    }
  ]
}"""

_COURSE_SCHEMA_EN = """{
  "title": "short course title",
  "anchor": "anchor project (skill) or exam goal/target (exam)",
  "blueprint_markdown": "# Title\\n\\nMeta-learning Markdown (skill) or prioritized exam guide/blueprint (exam)",
  "modules": [
    {
      "title": "module title",
      "priority": "A | B | C",
      "rationale": "why this module matters and why it has this priority",
      "items": [
        {
          "type": "challenge | feynman | flashcard | question",
          "prompt": "full item prompt",
          "options": ["option A", "option B", "..."],
          "correct_options": [1],
          "answer_key": "acceptance criteria (challenge/feynman), short answer (flashcard) or explained answer key (question)",
          "explanation": "concise explanation for feedback",
          "tags": ["topic"]
        }
      ]
    }
  ]
}"""


def course_draft_prompt(payload: dict[str, Any], locale: str | None = None) -> str:
    mode = payload.get("mode", "skill")
    prompt_payload = _prompt_payload(payload)
    if _is_english(locale):
        if mode == "exam":
            mode_rules = (
                "EXAM MODE (exam/certification): most items should be of type question (multiple choice or "
                "true/false) with 4 or 5 options and 0-based correct_options. The blueprint (blueprint_markdown) "
                "must be the exam guide map: a topic tree prioritized as A (high incidence/essential), "
                "B and C (Pareto 80/20), with weights and what is most tested. Also include a few fact flashcards and, "
                "if helpful, short feynman items. When no exam guide is provided, rely on public knowledge about "
                "the test format and state explicitly in the blueprint that topic weights are an estimate."
            )
        else:
            mode_rules = (
                "SKILL MODE (practical learning): most items should be of type challenge or feynman, "
                "with flashcards for essential facts. The blueprint (blueprint_markdown) must include: Anchor Project, "
                "Concepts, Facts and Procedures, and a path of short sprints up to the project. "
                "Each challenge must be a concrete practical task with verifiable acceptance criteria in answer_key. "
                "Each feynman asks the student to explain the concept in their own words, as if teaching someone."
            )
        return f"""You are an instructional designer specialized in ultralearning and exam/certification preparation.
Your task is to build the blueprint and the initial item bank of a course for a local-first active learning app.

Respond ONLY with a single valid JSON object (no text before or after, no code fences), in English (US), following exactly this format:
{_COURSE_SCHEMA_EN}

{mode_rules}

GENERAL RULES
- Generate 3 to 6 modules (at most 8 if the material requires it), ordered from fundamentals to advanced.
- Generate 4 to 8 items per module, varied and without repeating prompts.
- Priority: "A" = essential/high incidence; "B" = important; "C" = complementary.
- "title" and "anchor" are mandatory. "blueprint_markdown" must be useful Markdown specific to the topic (not generic).
- Items of type "question" MUST have "options" (2 to 5 options; for true/false use ["True", "False"]) and "correct_options" with the 0-based indexes of the correct options (e.g. [1]).
- Items "challenge", "feynman" and "flashcard" must not have "options" or "correct_options" (use [] or omit them).
- "answer_key" is always mandatory: explained answer key in question, short answer in flashcard, acceptance criteria/reference in challenge and feynman.
- "explanation" should explain why in a few sentences. "tags" is a short list of topics.
- If there is source material, base the course mainly on it; if the material is truncated, prioritize the available content. If it is an exam notice PDF, extract the syllabus structure and weights when present.
- If no title was provided, create a short, specific title.

INPUT DATA (JSON):
{_json_block(prompt_payload)}
"""
    mode_rules = (
        "MODO SKILL (aprendizado prático): a maioria dos itens deve ser do tipo challenge ou feynman, "
        "com flashcards para fatos essenciais. O blueprint (blueprint_markdown) deve trazer: Projeto Âncora, "
        "Conceitos, Fatos e Procedimentos, e um caminho de sprints curtas até o projeto. "
        "Cada challenge deve ser uma tarefa prática concreta com critérios de aceite verificáveis em answer_key. "
        "Cada feynman pede que o aluno explique o conceito com as próprias palavras, como se ensinasse alguém."
    )
    # O texto integral da fonte (source_text) nunca vai para o prompt: só a versão
    # possivelmente truncada em material_text, para respeitar max_material_chars.
    if mode == "exam":
        mode_rules = (
            "MODO EXAM (concurso/certificação): a maioria dos itens deve ser do tipo question (múltipla escolha ou "
            "certo/errado) com 4 ou 5 alternativas e correct_options 0-based. O blueprint (blueprint_markdown) deve "
            "ser o mapa do edital/exam guide: árvore de tópicos priorizada em A (alta incidência/essencial), "
            "B e C (Pareto 80/20), com pesos e o que mais cai. Inclua também alguns flashcards de fatos e, se "
            "ajudar, feynman curtos. Quando não houver edital fornecido, baseie-se no conhecimento público sobre "
            "o formato da prova e deixe explícito no blueprint que o peso dos tópicos é uma estimativa."
        )
    return f"""Você é um designer instrucional especialista em ultralearning e preparação para concursos e certificações.
Sua tarefa é montar o blueprint e o banco inicial de itens de um curso para um aplicativo local-first de estudo ativo.

Responda SOMENTE com um único objeto JSON válido (sem texto antes ou depois, sem cercas de código), em português do Brasil, seguindo exatamente este formato:
{_COURSE_SCHEMA}

{mode_rules}

REGRAS GERAIS
- Gere de 3 a 6 módulos (no máximo 8 se o material exigir), ordenados do fundamento ao avançado.
- Gere de 4 a 8 itens por módulo, variados e sem repetir enunciados.
- Prioridade: "A" = essencial/alta incidência; "B" = importante; "C" = complementar.
- "title" e "anchor" são obrigatórios. "blueprint_markdown" deve ser um Markdown útil e específico ao tema (não genérico).
- Itens do tipo "question" DEVEM ter "options" (2 a 5 alternativas; para certo/errado use ["Certo", "Errado"]) e "correct_options" com os índices 0-based das alternativas corretas (ex.: [1]).
- Itens "challenge", "feynman" e "flashcard" não devem ter "options" nem "correct_options" (use [] ou omita).
- "answer_key" é sempre obrigatório: gabarito comentado em question, resposta curta em flashcard, critérios de aceite/referência em challenge e feynman.
- "explanation" deve explicar o porquê em poucas frases. "tags" é uma lista curta de tópicos.
- Se houver material de origem, baseie o curso principalmente nele; se o material estiver truncado, priorize o conteúdo disponível. Se for um PDF de edital, extraia a estrutura programática e os pesos quando existirem.
- Caso o título não tenha sido informado, crie um título curto e específico.

DADOS DE ENTRADA (JSON):
{_json_block(prompt_payload)}
"""


def _knowledge_block(payload: dict[str, Any], instruction: str, locale: str | None = None) -> str:
    context = str(payload.get("knowledge_context") or "").strip()
    if not context:
        return ""
    if _is_english(locale):
        return (
            f"\nCOURSE KNOWLEDGE BASE (excerpts retrieved from the course sources; {instruction}):\n{context}\n"
        )
    return f"\nBASE DE CONHECIMENTO DO CURSO (trechos recuperados das fontes do curso; {instruction}):\n{context}\n"


def guide_prompt(payload: dict[str, Any], locale: str | None = None) -> str:
    if _is_english(locale):
        knowledge_block = _knowledge_block(
            payload,
            "prioritize this information over generic knowledge, do not contradict or invent beyond it and, "
            'when citing, use the readable source title, e.g. "(Lesson 3 — Title)"',
            locale,
        )
        return f"""You are a tutor specialized in ultralearning.
Generate a "concise guide" to unlock practice in a study module. The student already has the list of items (challenges/questions) and needs only the essentials to start practicing.

Respond ONLY with a single valid JSON object (no text outside the JSON), in English (US):
{{
  "guide_markdown": "# Guide title\\n\\nGuide Markdown"
}}

RULES
- Between 250 and 700 words, straight to the point, no fluff.
- Suggested structure: "The essentials in 5 minutes", key concepts with short examples, common mistakes/gotchas, practical checklist before answering the items.
- Do not give away the item answers; focus on explaining the content needed to solve them.
- Clean Markdown, no HTML.
- When there is a course knowledge base, base the guide on it (it is the priority source) and cite the titles of the sources used.
{knowledge_block}
INPUT DATA (JSON):
{_json_block(_prompt_payload(payload))}
"""
    knowledge_block = _knowledge_block(
        payload,
        "priorize estas informações sobre conhecimento genérico, não contrarie nem invente além delas e, "
        'ao citar, use o título legível da fonte, ex.: "(Aula 3 — Título)"',
        locale,
    )
    return f"""Você é um tutor especialista em ultralearning.
Gere um "guia enxuto" para destravar a prática de um módulo de estudo. O aluno já tem a lista de itens (desafios/perguntas) e precisa apenas do essencial para começar a praticar.

Responda SOMENTE com um único objeto JSON válido (sem texto fora do JSON), em português do Brasil:
{{
  "guide_markdown": "# Título do guia\\n\\nMarkdown do guia"
}}

REGRAS
- Entre 250 e 700 palavras, direto ao ponto, sem encher linguiça.
- Estrutura sugerida: "O essencial em 5 minutos", conceitos-chave com exemplos curtos, erros comuns/pegadinhas, checklist prático antes de responder aos itens.
- Não entregue as respostas dos itens; foque em explicar o conteúdo necessário para resolvê-los.
- Markdown limpo, sem HTML.
- Quando houver base de conhecimento do curso, baseie o guia nela (é a fonte prioritária) e cite os títulos das fontes usadas.
{knowledge_block}
DADOS DE ENTRADA (JSON):
{_json_block(_prompt_payload(payload))}
"""


def evaluation_prompt(payload: dict[str, Any], locale: str | None = None) -> str:
    if _is_english(locale):
        knowledge_block = _knowledge_block(
            payload,
            "use it as a reference to check the conceptual accuracy of the student's answer; if citing in the feedback, "
            "mention the readable source title (e.g. Lesson 3 — Title)",
            locale,
        )
        return f"""You are a rigorous and fair active-study evaluator. Evaluate the student's answer to the item below and return the quality score (0 to 5), the error type (if any), short feedback and the gaps found.

Respond ONLY with a single valid JSON object (no text outside the JSON), in English (US):
{{
  "quality": 0,
  "error_type": "none",
  "feedback_markdown": "direct feedback in Markdown, citing what was right and what was missing",
  "gaps": ["short gap 1", "short gap 2"]
}}

QUALITY RUBRIC (integer from 0 to 5)
- 5: complete mastery; correct, complete and accurate answer.
- 4: correct, with small omissions that do not compromise understanding.
- 3: essentials correct, but with relevant gaps or superficial explanation.
- 2: partially correct, with an important conceptual error.
- 1: wrong attempt or does not answer what was asked.
- 0: blank, off-topic or with no usable content.

error_type RULES (stored values are fixed, never translate them)
- If quality >= 3: error_type MUST be "none".
- If quality < 3: error_type MUST be one of:
  - "lacuna": did not know the required content/rule;
  - "pegadinha": knew the content, but fell for an interpretation/wording/contrast trap;
  - "atencao": carelessness, lack of attention or guessing.
- In "gaps", list 0 to 4 objective gaps (empty list if none).
- The feedback must have 2 to 6 sentences, be specific to what the student wrote, point out what was missing and give a concrete study tip. Do not rewrite a full model answer.
- When there is a course knowledge base, use it to check whether the answer matches the course material before scoring.
{knowledge_block}
INPUT DATA (JSON):
{_json_block(_prompt_payload(payload))}
"""
    knowledge_block = _knowledge_block(
        payload,
        "use como referência para verificar a precisão conceitual da resposta do aluno; se citar no feedback, "
        "mencione o título legível da fonte (ex.: Aula 3 — Título)",
        locale,
    )
    return f"""Você é um avaliador rigoroso e justo de estudo ativo. Avalie a resposta do aluno ao item abaixo e devolva a nota de qualidade (0 a 5), o tipo de erro (se houver), um feedback curto e as lacunas encontradas.

Responda SOMENTE com um único objeto JSON válido (sem texto fora do JSON), em português do Brasil:
{{
  "quality": 0,
  "error_type": "none",
  "feedback_markdown": "feedback direto em Markdown, citando o que acertou e o que faltou",
  "gaps": ["lacuna curta 1", "lacuna curta 2"]
}}

RUBRICA DE QUALIDADE (inteiro de 0 a 5)
- 5: domínio completo; resposta correta, completa e precisa.
- 4: correto, com pequenas omissões que não comprometem o entendimento.
- 3: essencial correto, mas com lacunas relevantes ou explicação superficial.
- 2: parcialmente correto, com erro conceitual importante.
- 1: tentativa errada ou que não responde ao que foi pedido.
- 0: em branco, fora do tema ou sem qualquer conteúdo aproveitável.

REGRAS DE error_type
- Se quality >= 3: error_type DEVE ser "none".
- Se quality < 3: error_type DEVE ser um de:
  - "lacuna": não sabia o conteúdo/regra necessária;
  - "pegadinha": sabia o conteúdo, mas caiu em interpretação/redação/contraste;
  - "atencao": descuido, falta de atenção ou chute.
- Em "gaps", liste de 0 a 4 lacunas objetivas (lista vazia se não houver).
- O feedback deve ter de 2 a 6 frases, ser específico ao que o aluno escreveu, apontar o que faltou e dar uma dica concreta de estudo. Não reescreva um modelo completo da resposta.
- Quando houver base de conhecimento do curso, use-a para checar se a resposta está de acordo com o material do curso antes de dar a nota.
{knowledge_block}
DADOS DE ENTRADA (JSON):
{_json_block(_prompt_payload(payload))}
"""


def answer_prompt(payload: dict[str, Any], locale: str | None = None) -> str:
    question = str(payload.get("question") or "").strip()
    context = str(payload.get("knowledge_context") or "").strip()
    course_title = str(payload.get("course_title") or "").strip()
    title_suffix = f" — {course_title}" if course_title else ""
    if _is_english(locale):
        return f"""You are a tutor who answers study questions using ONLY the course knowledge base.

Respond ONLY with a single valid JSON object (no text outside the JSON), in English (US):
{{
  "answer_markdown": "objective answer in Markdown, citing the labels [F1]/[N1] after statements",
  "cited_refs": ["F1"]
}}

RULES
- Answer based only on the provided excerpts. If they do not contain enough information, clearly state what is not covered and do not make things up.
- Cite the excerpt labels (e.g. [F1], [N1]) immediately after the corresponding statements.
- "cited_refs" must list only the labels actually cited in the answer (empty list if there are no citations).
- Use only labels that appear in the excerpts; never invent labels.
- Be direct and didactic (up to ~250 words). Clean Markdown, no HTML.

COURSE KNOWLEDGE BASE EXCERPTS{title_suffix}:
{context}

QUESTION:
{question}
"""
    return f"""Você é um tutor que responde perguntas de estudo usando SOMENTE a base de conhecimento do curso.

Responda SOMENTE com um único objeto JSON válido (sem texto fora do JSON), em português do Brasil:
{{
  "answer_markdown": "resposta objetiva em Markdown, citando os rótulos [F1]/[N1] após as afirmações",
  "cited_refs": ["F1"]
}}

REGRAS
- Responda apenas com base nos trechos fornecidos. Se eles não contiverem informação suficiente, diga claramente o que não está coberto e não invente.
- Cite os rótulos dos trechos (ex.: [F1], [N1]) imediatamente após as afirmações correspondentes.
- "cited_refs" deve listar somente os rótulos efetivamente citados na resposta (lista vazia se não houver citações).
- Use apenas rótulos que aparecem nos trechos; nunca invente rótulos.
- Seja direto e didático (até ~250 palavras). Markdown limpo, sem HTML.

TRECHOS DA BASE DE CONHECIMENTO DO CURSO{title_suffix}:
{context}

PERGUNTA:
{question}
"""


def build_prompt(kind: TaskKind | str, payload: dict[str, Any], locale: str | None = None) -> str:
    kind_value = kind.value if isinstance(kind, TaskKind) else str(kind)
    if kind_value == TaskKind.COURSE_DRAFT.value:
        return course_draft_prompt(payload, locale)
    if kind_value == TaskKind.GUIDE.value:
        return guide_prompt(payload, locale)
    if kind_value == TaskKind.EVALUATION.value:
        return evaluation_prompt(payload, locale)
    if kind_value == TaskKind.ASK.value:
        return answer_prompt(payload, locale)
    raise ValueError(f"tipo de tarefa desconhecido: {kind!r}")

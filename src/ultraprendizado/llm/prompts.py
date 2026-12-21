"""Templates de prompt (pt-BR) para geração de curso, guia enxuto e avaliação."""

from __future__ import annotations

import json
from typing import Any

from ..core.models import TaskKind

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


def course_draft_prompt(payload: dict[str, Any]) -> str:
    mode = payload.get("mode", "skill")
    mode_rules = (
        "MODO SKILL (aprendizado prático): a maioria dos itens deve ser do tipo challenge ou feynman, "
        "com flashcards para fatos essenciais. O blueprint (blueprint_markdown) deve trazer: Projeto Âncora, "
        "Conceitos, Fatos e Procedimentos, e um caminho de sprints curtas até o projeto. "
        "Cada challenge deve ser uma tarefa prática concreta com critérios de aceite verificáveis em answer_key. "
        "Cada feynman pede que o aluno explique o conceito com as próprias palavras, como se ensinasse alguém."
    )
    # O texto integral da fonte (source_text) nunca vai para o prompt: só a versão
    # possivelmente truncada em material_text, para respeitar max_material_chars.
    prompt_payload = _prompt_payload(payload)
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


def _knowledge_block(payload: dict[str, Any], instruction: str) -> str:
    context = str(payload.get("knowledge_context") or "").strip()
    if not context:
        return ""
    return f"\nBASE DE CONHECIMENTO DO CURSO (trechos recuperados das fontes do curso; {instruction}):\n{context}\n"


def guide_prompt(payload: dict[str, Any]) -> str:
    knowledge_block = _knowledge_block(
        payload,
        "priorize estas informações sobre conhecimento genérico, não contrarie nem invente além delas e, "
        'ao citar, use o título legível da fonte, ex.: "(Aula 3 — Título)"',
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


def evaluation_prompt(payload: dict[str, Any]) -> str:
    knowledge_block = _knowledge_block(
        payload,
        "use como referência para verificar a precisão conceitual da resposta do aluno; se citar no feedback, "
        "mencione o título legível da fonte (ex.: Aula 3 — Título)",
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


def answer_prompt(payload: dict[str, Any]) -> str:
    question = str(payload.get("question") or "").strip()
    context = str(payload.get("knowledge_context") or "").strip()
    course_title = str(payload.get("course_title") or "").strip()
    title_suffix = f" — {course_title}" if course_title else ""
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


def build_prompt(kind: TaskKind | str, payload: dict[str, Any]) -> str:
    kind_value = kind.value if isinstance(kind, TaskKind) else str(kind)
    if kind_value == TaskKind.COURSE_DRAFT.value:
        return course_draft_prompt(payload)
    if kind_value == TaskKind.GUIDE.value:
        return guide_prompt(payload)
    if kind_value == TaskKind.EVALUATION.value:
        return evaluation_prompt(payload)
    if kind_value == TaskKind.ASK.value:
        return answer_prompt(payload)
    raise ValueError(f"tipo de tarefa desconhecido: {kind!r}")

# ultraprendizado

[![CI](https://github.com/ezequielrribeiro/ultraprendizado/actions/workflows/ci.yml/badge.svg)](https://github.com/ezequielrribeiro/ultraprendizado/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
[![Licença MIT](https://img.shields.io/badge/licença-MIT-green)](LICENSE)

**Motor de estudo ativo e ultralearning local-first para PC** — transforma um
tema livre, um edital ou um material seu (PDF, Markdown, texto) em um ciclo
prático de estudo, com dois modos:

- **`skill` (Habilidade prática):** projeto âncora, desafios práticos,
  explicação Feynman e flashcards.
- **`exam` (Exame / concurso):** blueprint/edital priorizado A/B/C, questões
  objetivas, simulados cronometrados e caderno de erros.

Tudo vive em arquivos `.md`/`.json`/`.jsonl`/`.npy` legíveis na sua máquina — a
interface web é só uma lente sobre esses arquivos. A IA é **opcional**: por
padrão o app funciona no **Manual Bridge** (gera o prompt, você cola a resposta
de qualquer LLM) e também suporta **Gemini nativo**, **OpenAI-compatible** e
**Ollama**. Interface em **pt-BR** e **en-US**.

> Este README é o resumo. O guia completo — configuração, base de conhecimento,
> regras de negócio, CLI e atualização — está em
> [`docs/guia-completo.md`](docs/guia-completo.md).

![Tela Hoje do ultraprendizado, com revisões e próximo bloco de estudo (dados de demonstração)](docs/assets/ultraprendizado.png)

## Destaques

- **Local-first de verdade** — cursos, histórico, simulados e base de
  conhecimento em arquivos seus, com backup em zip; nenhum servidor, nenhuma
  conta.
- **IA opcional e substituível** — Manual Bridge (sem chave nenhuma), Gemini,
  qualquer endpoint OpenAI-compatible ou Ollama local. Se a chamada falhar, o
  app preserva o formulário e cria a tarefa manual: você nunca perde o que
  digitou.
- **Base de conhecimento por curso** — fontes (transcrições `.srt/.vtt`, PDFs,
  textos, notas Markdown) com busca local BM25 + embeddings (fusão RRF) e
  consulta com IA citando as fontes.
- **Repetição espaçada SM-2** com mastery/prontidão derivados e seleção de
  itens por atraso e prioridade; simulados com sorteio ponderado A/B/C,
  cronômetro e classificação de erros.
- **Segurança local levada a sério** — valida `Host` (loopback) e origem dos
  formulários, bloqueando CSRF e DNS rebinding contra a interface.
- **Distribuição completa** — instalador Windows de uma linha com SHA-256
  conferido, `doctor`, atualização com rollback e changelog em semver.

## Arquitetura

```mermaid
flowchart LR
    B[Navegador] --> WEB[FastAPI + Jinja2<br/>rotas por domínio]
    WEB --> SVC[Serviços<br/>study · exam · knowledge]
    SVC --> SRS[SM-2 / mastery]
    SVC --> KB[Base de conhecimento<br/>BM25 + embeddings · RRF]
    SVC --> ST[(Arquivos locais<br/>.md · .json · .jsonl)]
    KB --> ST
    SVC --> LLM{Provedor de IA}
    LLM --> MB[Manual Bridge<br/>copiar/colar]
    LLM --> GEM[Gemini]
    LLM --> OAI[OpenAI-compatible]
    LLM --> OLL[Ollama local]
    CLI[CLI Typer<br/>start · backup · doctor · update] --> SVC
```

## Decisões de engenharia

- **Arquivos legíveis como banco de dados** — dá para inspecionar, versionar e
  fazer backup dos cursos sem ferramenta especial; a web é descartável, os
  dados não.
- **IA atrás de uma interface única**, com o Manual Bridge como padrão: o app
  funciona sem chave, sem custo e sem prender o usuário a um provedor.
- **Servidor local tratado como superfície de ataque** — mesmo rodando em
  `127.0.0.1`, qualquer site aberto no navegador poderia tentar POSTs contra
  ele; por isso a validação de `Host`/`Origin`/`Sec-Fetch-Site`.
- **Rotas síncronas fora do event loop** — chamadas de IA/parse/reindexação
  rodam no threadpool do FastAPI para não congelar as demais requisições.
- **Testes sem rede** — provedores com HTTP mockado, `FakeEmbedder` para a
  busca híbrida e fluxos web completos (Manual Bridge, simulado ponta a ponta,
  backup/restauração) na suíte.

## Instalação

Windows 10/11 (instalador oficial) ou qualquer sistema com Python 3.11+ e
[`uv`](https://docs.astral.sh/uv/).

```powershell
irm https://github.com/ezequielrribeiro/ultraprendizado/releases/latest/download/install.ps1 | iex
ultraprendizado start --open   # http://127.0.0.1:8000
```

O instalador provisiona `uv` + Python 3.12, baixa o wheel da última release
conferindo SHA-256, instala com `uv tool install`, cria `.env` e `data/` em
`%LOCALAPPDATA%\ultraprendizado` (sem sobrescrever nada) e roda `doctor`.

Desenvolvimento, a partir do checkout:

```powershell
uv sync --dev
uv run ultraprendizado start --open
uv run pytest -q
uv run ruff check src tests
```

## Como usar (resumo)

1. **Novo curso** — escolha `skill` ou `exam`, informe objetivo/nível/tempo e,
   opcionalmente, um material resumido (ementa, edital, programa do curso).
2. **Hoje** — revisões vencidas e o próximo bloco de cada curso ativo.
3. **Sessão ativa** — um item por vez, com cronômetro: questões com correção
   local imediata, flashcards com autoavaliação, desafios/Feynman com avaliação
   por IA ou autoavaliação.
4. **Simulados** (modo `exam`) — sorteio ponderado por prioridade, auto-envio
   ao zerar o cronômetro, gabarito comentado e caderno de erros.
5. **Conhecimento** — adicione fontes ao curso aos poucos e consulte com
   citações; notas em Markdown entram no mesmo índice.

Detalhes de cada fluxo, provedores de IA e configuração (`.env`) no
[guia completo](docs/guia-completo.md).

## Testes e qualidade

```powershell
uv run pytest -q
uv run ruff check src tests
```

A suíte cobre SM-2, métricas derivadas, storage atômico/seguro, prompts e
parsing, provedores (HTTP mockado), base de conhecimento (chunking, BM25,
busca híbrida, reindexação incremental), fluxos web completos, i18n com
paridade de catálogos e o instalador/update (manifesto, SHA-256, rollback).
O CI roda em Linux (Python 3.11/3.12, ruff + testes) e tem um job Windows que
gera os artefatos, instala de verdade e roda `doctor`.

## Limitações atuais

- PDF escaneado sem camada de texto não tem OCR; vídeo/áudio não são
  transcritos (a base recebe `.srt/.vtt/.txt/.md/.pdf` ou texto colado).
- Base de conhecimento é por curso, sem busca global nem reranker; embeddings
  só locais (`sentence-transformers` opcional).
- Simulados só com questões objetivas e não retomáveis.
- Sem sincronização mobile, multiusuário ou autenticação — o servidor deve
  ficar restrito a loopback; não exponha em rede pública.
- Instalador oficial e delegação do `update` são para Windows; em Linux/macOS,
  instalação via `uv`/`pip`.

Lista completa no [guia](docs/guia-completo.md#limitações-atuais).

## Licença

Distribuído sob a licença [MIT](LICENSE).

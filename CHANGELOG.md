# Changelog

Todas as mudanças notáveis deste projeto são documentadas neste arquivo.

O formato segue [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e o
projeto adere a [Semantic Versioning](https://semver.org/lang/pt-BR/).

## [Unreleased]

## [0.1.0] - 2026-12-21

Primeira versão pública do **ultraprendizado**, motor de estudo ativo e
ultralearning local-first para PC.

### Adicionado

#### Estudo ativo (V1)

- Dois modos de curso: `skill` (habilidade prática) e `exam` (exame/concurso), com blueprint/edital, módulos, itens e progresso derivado (domínio, cobertura, prontidão).
- Repetição espaçada SM-2 com seleção diária de revisões, sessão ativa, autoavaliação e feedback.
- Modo `exam` com prioridade A/B/C, simulados cronometrados, gabarito comentado, relatório por módulo e caderno de erros.
- Provedores de IA: Manual Bridge (padrão, sem rede), Gemini nativo, OpenAI-compatible e Ollama, com fallback para tarefa manual e validação tolerante de respostas.
- Geração de cursos a partir de tema livre ou material (`.pdf`, `.md`, `.txt`), com preservação da fonte e tarefas manuais persistidas.
- Interface web local (FastAPI, Jinja2, HTMX e CSS sem build Node) e CLI (`start`, `list`, `backup`).
- Armazenamento local em arquivos Markdown/JSON/JSONL com escrita atômica, lock por curso, proteção contra path traversal e backup em `.zip`.

#### Base de Conhecimento (V2)

- Fontes por curso: upload múltiplo de `.srt`, `.vtt`, `.pdf`, `.md`, `.txt` ou texto colado, com metadados (seção, módulo, ordem, URL do vídeo, tags) e conversão de transcrições/PDF para Markdown.
- Caderno de notas em Markdown com frontmatter, tipos de nota, vínculos entre notas e fontes, e edição manual no disco.
- Índice incremental por hash com chunking de Markdown/PDF; busca lexical BM25 pura por padrão e busca híbrida opcional (BM25 + embeddings locais via `sentence-transformers`) com fusão RRF e fallback lexical.
- Busca com citações (`[F1]`, `[N1]`...) e filtros por tipo e módulo.
- Consulta com IA fundamentada nos trechos fornecidos, com validação dos rótulos citados, salvamento em `consultas.jsonl` e suporte a Manual Bridge.
- Integração opcional da base com a geração de guia enxuto e a avaliação de respostas abertas/Feynman, registrando a proveniência das fontes.
- Verificação de integridade da base e comandos de CLI: `conhecimento status`, `buscar`, `reindexar` e `verificar`.

#### Qualidade

- Suíte de testes unitários e de integração cobrindo SRS, simulados, storage, provedores (com HTTP mockado), fluxos web, base de conhecimento e CLI.
- Configuração de lint com Ruff e workflow de CI no GitHub Actions para Python 3.11 e 3.12.

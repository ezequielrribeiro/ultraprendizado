# ultraprendizado

**Motor de estudo ativo e ultralearning local-first para PC** — transforma um tema livre, um edital ou um material seu (PDF, Markdown, texto) em um ciclo prático de estudo com dois modos:

- **`skill` (Habilidade prática):** projeto âncora, desafios práticos, explicação Feynman e flashcards.
- **`exam` (Exame / concurso):** blueprint/edital priorizado A/B/C, questões objetivas, simulados cronometrados e caderno de erros.

Tudo vive em arquivos `.md`/`.json`/`.jsonl`/`.npy` legíveis na sua máquina. A interface web é só uma lente sobre esses arquivos. A IA é opcional: por padrão o app funciona no **Manual Bridge** (gera o prompt, você cola a resposta de qualquer LLM) e também suporta **Gemini nativo**, **OpenAI-compatible** e **Ollama**.

A partir da **V2**, cada curso tem uma **Base de Conhecimento** própria (fontes como transcrições `.srt/.vtt`, PDFs, textos, notas em Markdown, busca local BM25/embeddings e consulta com IA citando as fontes) — pensada para adicionar cursos de plataformas em vídeo (ex.: Hotmart) aos poucos.

A interface está disponível em **português do Brasil (`pt-BR`)** e **inglês (`en-US`)** — o idioma é escolhido no cabeçalho e também define o idioma dos prompts e das respostas geradas pela IA. Cursos podem ser excluídos definitivamente (com confirmação pelo título) e a tela de configurações separa o essencial (**Configuração básica → Provedor de IA**) das opções avançadas.

---

## Sumário

- [Requisitos e instalação](#requisitos-e-instalação)
- [Configuração (.env)](#configuração-env)
- [Executar](#executar)
- [Como usar](#como-usar)
- [Provedores de IA](#provedores-de-ia)
- [Base de conhecimento (V2)](#base-de-conhecimento-v2)
- [Dados e backup](#dados-e-backup)
- [Regras de negócio](#regras-de-negócio)
- [CLI](#cli)
- [Atualização](#atualização)
- [Testes e qualidade](#testes-e-qualidade)
- [Limitações atuais](#limitações-atuais)

---

## Requisitos e instalação

- Windows 10/11 para o instalador oficial (`install.ps1`, PowerShell 5.1+)
- Python **3.11+** (testado em 3.15) — o instalador provisiona Python 3.12
- [uv](https://docs.astral.sh/uv/) (recomendado) ou `venv` + `pip`; o instalador garante o `uv`
- Internet para baixar `uv`, Python e os artefatos da release

### Instalação no Windows (recomendada)

```powershell
irm https://github.com/ezequielrribeiro/ultraprendizado/releases/latest/download/install.ps1 | iex
```

O instalador executa, nesta ordem:

1. garante o `uv` (winget ou instalador oficial) e provisiona Python 3.12;
2. lê o `release.json` da última release do GitHub (ou de um bundle local informado em `-From`);
3. baixa o wheel e o `install.ps1` do release e confere os SHA-256;
4. instala com `uv tool install --python 3.12` e adiciona o binário ao PATH do usuário;
5. roda `ultraprendizado init` (cria `.env` e `data/` em `%LOCALAPPDATA%\ultraprendizado` sem sobrescrever nada) e `ultraprendizado doctor`.

| Opção | Efeito |
|---|---|
| `-From <dir\|url>` | usa um bundle local (pasta com `release.json` + wheel + `install.ps1`) ou outra URL HTTPS de manifesto em vez da última release |
| `-Version <x>` | exige que o manifesto seja exatamente a versão informada |
| `-Update` | modo de atualização usado por `ultraprendizado update` (não sobrescreve `.env`/`data`) |
| `-Embeddings` | instala também `sentence-transformers` (busca híbrida local); updates preservam o extra |
| `-DryRun` | mostra o que seria feito, sem baixar/instalar nem alterar o estado |
| `-StatusFile <arquivo>` | onde gravar o status final (padrão: `<state_dir>\updates\last-status.json`) |

Instalação local a partir do checkout (gera os artefatos em `dist/`):

```powershell
uv run python scripts/release.py --clean
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -From .\dist
```

### Onde ficam configuração e dados

Instalado, o ultraprendizado usa a state dir `%LOCALAPPDATA%\ultraprendizado` (ou `ULTRAPRENDIZADO_HOME`):

| Caminho | Conteúdo |
|---|---|
| `.env` | configuração criada por `ultraprendizado init` (edite pela tela `/configuracoes` ou à mão) |
| `data/` | cursos, histórico, simulados, tarefas e base de conhecimento (`ULTRAPRENDIZADO_DATA_DIR`) |
| `updates/<versão>/` | wheel, `release.json` e `install.ps1` verificados da versão (usados no `--rollback`) |
| `updates/previous/` | bundle da versão anterior guardada antes de atualizar |
| `updates/update-<versão>.log` / `.pid` | log e PID do instalador destacado no Windows |
| `updates/last-status.json` | resultado do último install/update (`version`, `exit`, `finished`, `error`, `at`) |

No checkout de desenvolvimento, o `.env` e `./data` do diretório atual continuam sendo usados (a precedência está em [Configuração](#configuração-env)).

### Desenvolvimento (uv)

```powershell
uv sync --dev
uv run ultraprendizado start --open

# opcional: busca híbrida (BM25 + embeddings locais via sentence-transformers)
uv sync --extra embeddings
```

### Com venv + pip

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
pip install pytest ruff   # apenas para desenvolvimento
# pip install -e ".[embeddings]"   # opcional: busca híbrida com embeddings locais
ultraprendizado start --open
```

> O frontend é 100% servido pelo Python: Jinja2 + HTMX local (`src/ultraprendizado/web/static/htmx.min.js`) + CSS + JS sem build Node. Funciona offline, exceto pelas chamadas à API de IA quando configurada.

---

## Configuração (.env)

Copie `.env.example` para `.env` e ajuste — ou use a tela **Configurações** (`/configuracoes`) no app. Todas as variáveis usam o prefixo `ULTRAPRENDIZADO_`; as chaves de API também aceitam `GEMINI_API_KEY` e `LLM_API_KEY` sem prefixo.

Ordem de resolução do `.env`: caminho explícito / `ULTRAPRENDIZADO_ENV_FILE` → `.env` do checkout do ultraprendizado (desenvolvimento) → `%LOCALAPPDATA%\ultraprendizado\.env` → `.env` do diretório atual (compatibilidade quando a state dir ainda não foi inicializada). Variáveis de ambiente do sistema têm precedência sobre o `.env`; a tela de configurações avisa quais campos estão sendo sobrescritos pelo ambiente.

Na tela `/configuracoes`:

- a tela é dividida em **Configuração básica** (apenas **Provedor de IA**) e **Configurações avançadas** (Servidor, Ingestão de material e tarefas e Base de conhecimento, esta em seção recolhível);
- na configuração básica, os campos visíveis dependem do provedor escolhido: `manual` mostra só a explicação do Manual Bridge; `gemini` mostra modelo, chave do Gemini, URL base opcional e timeout; `openai_compat` mostra URL base obrigatória, modelo, chave da API e timeout; `ollama` mostra modelo, URL base opcional e timeout. Cada provedor e cada campo têm texto explicativo;
- campos ocultos pelo provedor não são enviados e têm os valores atuais preservados ao salvar (inclusive segredos); trocar para `manual` não apaga a configuração de IA já salva;
- os valores são validados antes de gravar e o `.env` é atualizado preservando comentários, ordem e chaves desconhecidas;
- chaves de API nunca são reexibidas: deixe o campo em branco para manter a atual ou marque a opção de remover;
- IA e parâmetros da base de conhecimento passam a valer **ao salvar**; `HOST`, `PORT` e `DATA_DIR` mostram aviso de que exigem reiniciar o servidor;
- mudar provedor/modelo/dispositivo de embeddings avisa que a base dos cursos deve ser reindexada.

O **idioma da interface** (`pt-BR` ou `en-US`) é escolhido no seletor do cabeçalho e guardado no cookie `ultraprendizado_lang` (não vai para o `.env`). Na primeira visita, o app usa `Accept-Language` e cai em `pt-BR` se não houver idioma suportado. A troca é imediata e afeta também os prompts e as respostas geradas pela IA: em `en-US`, os prompts instruem o modelo a responder em inglês (as chaves JSON e os valores persistidos de enum continuam os mesmos).

| Variável | Padrão | Descrição |
|---|---|---|
| `ULTRAPRENDIZADO_ENV_FILE` | — | Caminho explícito do arquivo `.env` |
| `ULTRAPRENDIZADO_HOME` | `%LOCALAPPDATA%\ultraprendizado` | State dir da instalação (`.env`, `data/`, `updates/`) |
| `ULTRAPRENDIZADO_RELEASE_URL` | `release.json` mais recente do GitHub | Manifesto alternativo usado por `ultraprendizado update --from`/padrão |
| `ULTRAPRENDIZADO_DATA_DIR` | `./data` (ou `<state_dir>\data` no `init`) | Onde ficam cursos, histórico, simulados e tarefas pendentes |
| `ULTRAPRENDIZADO_HOST` | `127.0.0.1` | Endereço de escuta do servidor |
| `ULTRAPRENDIZADO_PORT` | `8000` | Porta do servidor |
| `ULTRAPRENDIZADO_LLM_PROVIDER` | `manual` | `manual`, `gemini`, `openai_compat` ou `ollama` |
| `ULTRAPRENDIZADO_LLM_MODEL` | — | Obrigatório para `gemini`, `openai_compat` e `ollama` (use o nome atual do modelo) |
| `ULTRAPRENDIZADO_GEMINI_API_KEY` | — | Chave do Gemini (fallback: `GEMINI_API_KEY`, depois `LLM_API_KEY`) |
| `ULTRAPRENDIZADO_LLM_API_KEY` | — | Chave para `openai_compat` (fallback: `LLM_API_KEY`) |
| `ULTRAPRENDIZADO_LLM_BASE_URL` | conforme provedor | Sobrescreve o endpoint (`https://generativelanguage.googleapis.com`, `http://localhost:11434` ou a URL do servidor OpenAI-compatible) |
| `ULTRAPRENDIZADO_LLM_TIMEOUT_SECONDS` | `120` | Timeout das chamadas de IA |
| `ULTRAPRENDIZADO_MAX_MATERIAL_CHARS` | `60000` | Limite de caracteres do material enviado no prompt |
| `ULTRAPRENDIZADO_MAX_UPLOAD_MB` | `15` | Tamanho máximo de upload (`.pdf`, `.md`, `.txt`) |
| `ULTRAPRENDIZADO_TASK_TTL_DAYS` | `7` | Validade das tarefas manuais pendentes em `data/.tarefas/` |
| `ULTRAPRENDIZADO_EMBEDDING_PROVIDER` | `none` | `none` (busca lexical BM25) ou `local` (híbrida com `sentence-transformers`; requer o extra `embeddings`) |
| `ULTRAPRENDIZADO_EMBEDDING_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | Modelo local de embeddings (ex.: `BAAI/bge-m3` para paridade com o `/rag` do Auto-Mate; mais pesado) |
| `ULTRAPRENDIZADO_EMBEDDING_DEVICE` | `cpu` | Dispositivo do `sentence-transformers` (`cpu`, `cuda`...) |
| `ULTRAPRENDIZADO_KNOWLEDGE_CHUNK_SIZE` | `800` | Tamanho-alvo dos chunks (caracteres) da base de conhecimento |
| `ULTRAPRENDIZADO_KNOWLEDGE_CHUNK_OVERLAP` | `120` | Sobreposição entre chunks |
| `ULTRAPRENDIZADO_KNOWLEDGE_TOP_K` | `6` | Trechos retornados por busca/contexto |
| `ULTRAPRENDIZADO_KNOWLEDGE_MAX_CONTEXT_CHARS` | `6000` | Tamanho máximo do bloco de contexto enviado à IA |
| `ULTRAPRENDIZADO_KNOWLEDGE_IN_LLM` | `true` | Fornecer trechos automaticamente ao gerar guia e avaliar respostas abertas |

`data/` e `.env` estão no `.gitignore`.

---

## Executar

```powershell
ultraprendizado start            # http://127.0.0.1:8000
ultraprendizado start --port 9000 --open
ultraprendizado start --reload   # desenvolvimento
# ou
python -m ultraprendizado start
```

O comando imprime a versão, o `.env` em uso, a pasta de dados e o provedor de IA. Sem nenhuma chave configurada, o app inicia em **modo manual** e mostra `IA: manual` no rodapé. A tela **Configurações** fica em `/configuracoes`.

Proteção local: o servidor só aceita requisições com `Host` de loopback (`localhost`, `127.0.0.1`, `::1`) ou do host configurado, e recusa POST/PUT/DELETE feitos por outro site (`Origin`/`Sec-Fetch-Site` divergentes). Isso bloqueia CSRF e DNS rebinding contra a interface. Ao iniciar com `--host`/`ULTRAPRENDIZADO_HOST` fora do loopback (por exemplo `0.0.0.0`), a CLI mostra um aviso: não há autenticação, então não exponha o servidor em rede pública ou compartilhada.

---

## Como usar

### 1. Criar um curso (`Novo curso`)

1. Escolha o modo **Habilidade prática** ou **Exame / concurso**.
2. Informe título (opcional), objetivo, nível, minutos por dia e prazo (opcional).
3. Opcionalmente envie um arquivo (`.pdf`, `.md`, `.txt`, até 15 MB) ou cole um texto. Se enviar arquivo, ele tem prioridade sobre o texto colado. **Prefira sempre um documento resumido** (ementa de matéria, programa/cronograma de curso ou edital resumido, apenas com as partes de interesse): documentos extensos são mais difíceis de interpretar, tendem a gerar um curso menos preciso e consomem mais tokens. Materiais complementares com o conteúdo (apostilas, transcrições, PDFs, anotações) devem ser adicionados **depois de criar o curso**, na seção **Conhecimento** do curso.

**Com o Manual Bridge (padrão):**
1. O app gera um prompt estruturado em `/tarefas/{id}`. Clique em **Copiar prompt**, envie para sua IA (Gemini, ChatGPT, Claude...) e copie o JSON retornado.
2. Cole o JSON em **2. Cole a resposta da IA** e clique em **Aplicar resposta**.
3. Se o JSON vier com texto em volta ou cercas ```` ```json ````, o app extrai o objeto. Se algo estiver inválido, a página mostra o campo com problema e **preserva o que você colou** para correção.
4. Ao aplicar, o curso é gravado em `data/cursos/<slug>/` e você é levado para a página do curso.

**Com provedor de IA configurado:** a geração acontece na hora, com uma mensagem de andamento (ex.: “Geração do blueprint em andamento, aguarde...”) exibida enquanto a plataforma aguarda a resposta do modelo. Se a chamada falhar ou a resposta não passar na validação, o app cria a tarefa correspondente com o aviso e o texto bruto (para editar) — você nunca perde o formulário nem precisa recomeçar.

### 2. Estudar (`Hoje` e `Sessão ativa`)

- **Hoje** mostra as revisões vencidas (com link direto para o item) e o próximo bloco de cada curso ativo.
- **Curso** mostra blueprint, módulos com status/domínio/cobertura, prontidão estimada e histórico de simulados.
- **Módulo** lista os itens com estado do SRS, permite **gerar o guia enxuto sob demanda** e exibe o caderno de erros (modo exame).
- **Sessão ativa** apresenta um item por vez com cronômetro:
  - `question` com alternativas: correção local imediata (uma ou mais corretas).
  - `flashcard`: "Mostrar resposta" → autoavaliação (Não consegui / Difícil / Bom / Fácil).
  - `challenge`, `feynman` ou `question` aberta: escreva a resposta e **Avaliar com IA** (inline ou Manual Bridge) ou **Autoavaliar** (vê a referência e escolhe a nota).
  - Atalhos: teclas `1`–`9` marcam alternativas; `Enter` confirma a resposta objetiva.
- **Feedback** (`/tentativas/{id}`) mostra sua resposta, a referência, a explicação, o feedback da IA (se houver) e o próximo vencimento. Em questões objetivas erradas no modo `exam`, é obrigatório **classificar o erro** antes de liberar o próximo item.
- Sempre que a plataforma chama o modelo (curso, guia enxuto, avaliação de resposta aberta e consulta à base de conhecimento) é exibido um overlay de andamento com a mensagem correspondente, evitando dúvidas e envios duplicados. No modo Manual Bridge não há chamada ao modelo e, portanto, não há overlay de requisição.

### 4. Excluir um curso (irreversível)

- Na página do curso ou na lista de cursos, clique em **Excluir curso**. A página de confirmação lista o que será apagado (módulos e itens, registros do histórico, simulados e a base de conhecimento do curso) e exige digitar o **título exato** do curso para habilitar o botão **Excluir definitivamente**.
- O servidor valida o título novamente; ao confirmar, apaga a pasta do curso em `data/cursos/<id>/` e remove tarefas pendentes associadas. A ação é **irreversível** — exporte um backup antes se precisar guardar algo.

### 3. Simulados (modo `exam`)

- Em **Curso → Novo simulado**, escolha quantidade de questões (padrão `min(10, disponíveis)`) e duração (padrão `2 min/questão`).
- O sorteio é ponderado pela prioridade do módulo (**A=3, B=2, C=1**) e inclui apenas questões objetivas.
- A prova tem cronômetro regressivo com **auto-envio ao zerar** e confirmação ao entregar manualmente.
- Ao entregar: nota, aproveitamento por módulo, gabarito comentado, SRS/histórico atualizados para as questões respondidas (em branco contam como erro na nota, sem alterar o SRS) e classificação dos erros em lote para o caderno de erros.

---

## Provedores de IA

### Gemini nativo (recomendado para geração automática)

```env
ULTRAPRENDIZADO_LLM_PROVIDER=gemini
ULTRAPRENDIZADO_LLM_MODEL=<modelo disponível para sua chave, ex.: gemini-2.5-flash>
ULTRAPRENDIZADO_GEMINI_API_KEY=<sua chave>
# opcional: ULTRAPRENDIZADO_LLM_BASE_URL=https://generativelanguage.googleapis.com
```

- Chamada: `POST {base_url}/v1beta/models/{model}:generateContent` com header `x-goog-api-key` e `generationConfig.responseMimeType = "application/json"`.
- A resposta é extraída de `candidates[0].content.parts[*].text` (ignorando partes de raciocínio) e passa pelo mesmo parser tolerante a cercas de código.
- Erros tratados com mensagem amigável e fallback automático para a página manual: chave/modelo inválidos (401/403/404), requisição recusada (400, ex.: material grande demais), cota (429), indisponibilidade (5xx), timeout/rede, bloqueio de segurança (`promptFeedback.blockReason`/`finishReason`) e resposta vazia.
- Como testar: configure o `.env`, reinicie o servidor (o rodapé deve mostrar `IA: gemini`) e gere o guia enxuto de um módulo. Se a chamada falhar, a página da tarefa mostra o motivo e permite colar a resposta manualmente.

### OpenAI-compatible (OpenAI, OpenRouter, LM Studio, vLLM...)

```env
ULTRAPRENDIZADO_LLM_PROVIDER=openai_compat
ULTRAPRENDIZADO_LLM_BASE_URL=https://api.openai.com/v1
ULTRAPRENDIZADO_LLM_MODEL=<modelo>
ULTRAPRENDIZADO_LLM_API_KEY=<chave>   # opcional para servidores locais
```

### Ollama local

```env
ULTRAPRENDIZADO_LLM_PROVIDER=ollama
ULTRAPRENDIZADO_LLM_MODEL=llama3.1
# ULTRAPRENDIZADO_LLM_BASE_URL=http://localhost:11434
```

### Manual Bridge (padrão)

Não faz nenhuma chamada de rede. Funciona com qualquer LLM e é o fallback permanente: mesmo com API configurada, uma tarefa que falhar pode ser concluída colando a resposta na página `/tarefas/{id}`.

---

## Base de conhecimento (V2)

Cada curso tem uma base própria em **Curso → Conhecimento** (`/cursos/<id>/conhecimento`). Ela é **aditiva e opcional**: sem fontes, o app funciona exatamente como antes.

Inspirada nos packs `/rag` (ingestão incremental por hash, chunking por headings/páginas, índice híbrido BM25 + embeddings com fusão RRF, citações) e `/brain` (notas em Markdown com frontmatter, busca lexical determinística, verificação de integridade) do Auto-Mate, mas implementada dentro do `ultraprendizado` com dados no próprio curso.

### 1. Fontes (adição gradual)

Em **Conhecimento → Nova fonte** você adiciona uma ou várias fontes por vez:

| Entrada | Como é convertida |
|---|---|
| `.srt` / `.vtt` (transcrições/legendas) | Markdown limpo: remove timestamps, numeração, `NOTE`/`STYLE`, tags e **legendas automáticas repetidas**; mantém nomes de falantes (`<v Nome>` → `Nome:`); parágrafos por pausa/pontuação |
| `.pdf` | Markdown com seções `## Página N` (citação por página); PDF escaneado/sem texto ou protegido gera erro claro (sem OCR) |
| `.md` / `.txt` / texto colado | Markdown normalizado |
| Upload múltiplo | Cada arquivo vira uma fonte própria (título = nome do arquivo; ordem sequencial) — prático para subir várias aulas de uma vez |

Metadados por fonte: **título**, **seção** livre (ex.: `Módulo 1 — Fundamentos`, usada para agrupar), **módulo do curso** opcional (vincula a um módulo do app e prioriza o contexto de IA dele), **ordem** (ex.: número da aula), **URL do vídeo** (`http/https`) e **tags**. O arquivo original enviado fica preservado em `fontes/<src-id>/original.<ext>`.

O texto convertido é salvo em `conhecimento/fontes/<src-id>/conteudo.md` e pode ser editado à mão (ex.: corrigir uma transcrição). Ao adicionar/editar/remover, a reindexação incremental roda automaticamente; edições manuais no disco aparecem como **“Índice desatualizado”** e são incorporadas pelo botão **Reindexar (incremental)** (ou **Reindexar tudo**).

### 2. Fluxo sugerido para um curso em vídeo (ex.: Hotmart)

1. Crie o curso normalmente em **Novo curso** (ex.: modo `skill`, tema/objetivo do curso).
2. Para cada aula, obtenha a **transcrição** (`.srt`/`.vtt`) e os **materiais de apoio** (PDFs) — respeitando os termos da plataforma (não contorne DRM; use apenas o que é disponibilizado/permitido). Sem legenda, uma transcrição local (ex.: Whisper) pode gerar o texto.
3. Em **Conhecimento → Nova fonte**, envie os arquivos daquele módulo com a mesma **seção** (ex.: `Módulo 1 — Introdução`), a **ordem** (1, 2, 3...) e a **URL do vídeo**; opcionalmente selecione o módulo do app e tags.
4. Repita módulo a módulo, aos poucos. O índice é incremental: só o que mudou é reprocessado.
5. Use **Buscar** para consultar os trechos com citação (aula, seção, página) e **Perguntar à IA** para obter uma resposta fundamentada citando `[F1]`, `[N1]`...
6. Registre sínteses no **Caderno** e gere **guia enxuto** / avaliações com a base de conhecimento marcada (veja abaixo).

> O vídeo em si não é baixado nem reproduzido: a base trabalha com o texto (transcrições, PDFs, notas) e guarda o link para você abrir a aula na plataforma.

### 3. Caderno de notas

Notas em Markdown puro com frontmatter em `conhecimento/caderno/nt-0001-<slug>.md`, editáveis fora do app:

```markdown
---
id: "nt-0001"
title: "Lambda vs EC2"
kind: "conceito"
tags: ["aws", "computação"]
related: ["nt-0002"]
sources: ["src-0001"]
created: "2026-12-20T21:00:00-03:00"
updated: "2026-12-20T21:00:00-03:00"
---
Conteúdo em Markdown...
```

- Tipos (`kind`): `resumo`, `conceito`, `duvida`, `mnemonico`, `insight`, `referencia`.
- `related` (IDs `nt-…`) e `sources` (IDs `src-…`) são opcionais e validados contra o que existe.
- Notas entram no **mesmo índice** das fontes (`doc_kind=nota`) e são citadas como `Nota: Título › Seção`.
- O parser aceita o frontmatter gerado pelo app e também listas em bloco simples (`- item`) para edição manual.
- Notas inválidas não derrubam o app: aparecem em “Avisos”/verificação e ficam fora do índice até serem corrigidas.

### 4. Índice e busca

- **Lexical (padrão, sem dependências extras):** BM25 Okapi em Python puro com tokenização para português (dobra de acentos, stopwords curtas; `k1=1.5`, `b=0.75`). Funciona 100% offline.
- **Híbrida (opcional):** instale o extra `embeddings` (`uv sync --extra embeddings`), configure `ULTRAPRENDIZADO_EMBEDDING_PROVIDER=local` e reinicie. O modelo é baixado do HuggingFace no primeiro uso e fica em cache no processo. A fusão é **RRF** (`k=60`, peso 0.6 denso + 0.4 lexical) entre o cosseno dos embeddings e o BM25.
- **Fallbacks:** se o extra/modelo não estiver disponível, o índice é gravado em modo lexical com aviso (nunca bloqueia) e a busca continua funcionando; trocar o modelo exige **Reindexar tudo** (a página avisa e a busca cai para lexical até reindexar). Embeddings via API não são suportados na V2.
- **Chunks:** Markdown dividido por headings H1–H3 (mapa de headings vira citação), com split recursivo por parágrafo/frase e sobreposição sem cortar palavras; PDF por página (`## Página N` vira o metadado `page`). Chunks determinísticos `doc_id:índice`.
- **Reindexação incremental por hash:** documentos inalterados reaproveitam chunks e vetores; alterados são rechunkados; removidos saem do índice; `full` refaz tudo. O manifesto registra modelo/dimensão e hashes por documento.
- **Arquivos do índice:** `indice/chunks.json`, `indice/manifesto.json` e `indice/vetores.npy` (float32 L2-normalizados, sem pickle; escrito só quando há embeddings).
- **Busca na UI:** `/cursos/<id>/conhecimento/busca` com filtros por tipo (fonte/nota) e módulo; mostra trecho, citação, rótulo (`F1`, `F2`… para fontes; `N1`… para notas), score e posições lexical/semântica. A busca é sempre local (não chama LLM).

### 5. Integração opcional com a IA

Controlada por `ULTRAPRENDIZADO_KNOWLEDGE_IN_LLM` (padrão `true`). Sem índice ou com o contexto desligado, os prompts ficam exatamente como na V1.

- **Guia enxuto:** na página do módulo aparece o checkbox **Usar base de conhecimento** (marcado por padrão quando há índice). A consulta usa título do módulo + enunciados/tags dos itens; se houver fontes vinculadas àquele módulo, prioriza só elas; senão busca no curso inteiro. O prompt recebe o bloco “BASE DE CONHECIMENTO DO CURSO” e instruções para priorizar essas fontes e citá-las pelo título. Ao aplicar, as fontes usadas ficam em `modulos/<id>/guia-enxuto.fontes.json` e são exibidas no módulo (“Gerado com apoio da base de conhecimento”).
- **Avaliação de respostas abertas/Feynman:** quando há índice, os trechos mais relevantes para o enunciado/tags (até 4, ~4000 caracteres) entram no prompt de avaliação como referência do material do curso. O evento de tentativa registra `knowledge_refs` (ex.: `"[F1] Aula 1 — Lambda"`) e o feedback mostra “Trechos da base de conhecimento consultados na avaliação”.
- **Consulta com IA (tutor):** na página de busca, **Responder com IA usando estes trechos** envia pergunta + trechos numerados; a resposta deve ser JSON `{"answer_markdown": "...", "cited_refs": ["F1"]}` e só pode citar rótulos fornecidos (rótulo inventado gera erro de validação e permite corrigir/colar de novo). Funciona com API inline ou Manual Bridge (emite tarefa `ask`). A resposta fica salva em `conhecimento/consultas.jsonl` e exibida com as fontes citadas e os trechos fornecidos.

### 6. Verificação e CLI

```powershell
ultraprendizado conhecimento status [--curso <id>]
ultraprendizado conhecimento buscar "computação sem servidor" --curso <id> [--top-k N] [--tipo fonte|nota] [--modulo <mid>] [--json]
ultraprendizado conhecimento reindexar [--curso <id>] [--full]
ultraprendizado conhecimento verificar --curso <id>
```

`verificar` aponta: `conteudo.md` ausente, pastas órfãs de fonte, notas com frontmatter inválido ou IDs duplicados, `related`/`sources` apontando para itens inexistentes, documentos alterados/não indexados/removidos e índice ausente ou inconsistente.

---

## Dados e backup

```text
<DATA_DIR>/
├── cursos/<course_id>/
│   ├── roadmap.json            # estrutura: id, título, modo, status, âncora, prazo, módulos
│   ├── 00-blueprint.md         # metaprendizado (skill) ou edital/blueprint (exam)
│   ├── fonte.md                # material de origem completo, se houver
│   ├── historico.jsonl         # eventos append-only: attempt e error_classified
│   ├── modulos/<NN-slug>/
│   │   ├── itens.json          # itens + SRS + agregados de tentativas
│   │   ├── guia-enxuto.md      # criado sob demanda
│   │   ├── guia-enxuto.fontes.json  # proveniência da base de conhecimento (se usada)
│   │   └── erros.md            # caderno de erros (exam)
│   ├── conhecimento/           # Base de Conhecimento (V2)
│   │   ├── fontes.json         # metadados das fontes (seção, módulo, ordem, URL, tags, hash)
│   │   ├── fontes/<src-0001>/
│   │   │   ├── original.<ext>  # arquivo enviado (se houver)
│   │   │   └── conteudo.md     # Markdown convertido (editável)
│   │   ├── caderno/nt-0001-<slug>.md  # notas em Markdown + frontmatter
│   │   ├── indice/
│   │   │   ├── chunks.json     # trechos com metadados de citação (heading, página, módulo)
│   │   │   ├── manifesto.json  # hashes por documento, modelo/dimensão dos embeddings, built_at
│   │   │   └── vetores.npy     # opcional: float32 L2-normalizados (sem pickle)
│   │   └── consultas.jsonl     # perguntas/respostas do tutor com citações
│   └── simulados/<YYYY-MM-DD-HHMMSS>.json
└── .tarefas/<task_id>.json     # prompts manuais pendentes (TTL)
```

- **Progresso é derivado, não gravado:** `mastery`, `cobertura` e `status` do módulo são calculados a cada leitura a partir de `itens.json` (não há risco de divergência entre arquivos).
- Você pode editar Markdown e JSON manualmente; arquivos inválidos geram uma página de erro amigável naquele curso/módulo, sem derrubar o app.
- **Escrita atômica** (arquivo temporário + `fsync` + `os.replace`) e lock por curso.
- **Backup:** botão/link *Exportar backup (.zip)* em qualquer página (`GET /export`) ou `ultraprendizado backup`. O `.zip` contém a pasta `cursos/`. Para restaurar, extraia o conteúdo em `<DATA_DIR>/`.
- Identificadores de rota são validados por regex e confinados ao diretório de dados (proteção contra path traversal).

---

## Regras de negócio

### SM-2 (`core/srs.py`)

Qualidade `q` inteira de 0 a 5. O fator de facilidade é atualizado primeiro (para todo `q`, piso 1.3):
`EF' = max(1.3, EF + 0.1 - (5-q) * (0.08 + (5-q) * 0.02))`

- `q < 3`: `reps = 0`, `interval_days = 1`.
- `q >= 3`: `reps += 1`; intervalo `1` (1º acerto), `6` (2º), depois `max(1, round(intervalo_anterior * EF'))`.
- `due_date = data local da revisão + interval_days`.

| Situação | q |
|---|---|
| Errou questão objetiva / "Não consegui" | 1 |
| LLM q=0–2 / "Difícil" | conforme avaliação / 3 |
| Acertou objetiva / "Bom" / LLM q=4 | 4 |
| "Fácil" / LLM q=5 | 5 |

### Mastery e prontidão (derivados)

- `m_item = 0` se `reps == 0`; senão `min(1, interval_days / 21)`.
- `mastery_módulo = média(m_item)`; `cobertura = itens com attempts > 0 / total`.
- `status`: `todo` (nenhuma tentativa), `done` (todos com `reps >= 1`), senão `in_progress`. Módulos `done` continuam gerando revisões vencidas.
- **Prontidão (exam):** média ponderada de `mastery_módulo` com pesos A=3, B=2, C=1. No modo skill, exibe o domínio médio.

### Seleção de itens

- **Hoje:** itens já tentados com `due_date <= hoje` (inclusive lapsos com `reps == 0`) em cursos ativos; ordenados por atraso, prioridade e ordem do curso; top 10.
- **Próximo item da sessão:** vencido mais atrasado → depois inédito (`attempts == 0`). Itens errados hoje (vencem amanhã) não repetem; `?item=<id>` força a prática de um item específico.
- **Erros:** questão objetiva errada em `exam` fica pendente de classificação (`lacuna`, `pegadinha` ou `atencao`) e vai para `erros.md` ao classificar; erros avaliados por IA/autoavaliação já entram classificados. No simulado, a classificação é em lote no relatório. O modo `skill` registra o tipo no histórico, sem caderno de erros.

---

## CLI

```powershell
ultraprendizado --version             # mostra a versão instalada
ultraprendizado start [--host 127.0.0.1] [--port 8000] [--reload] [--open]
ultraprendizado list                 # cursos + progresso resumido
ultraprendizado backup [saida.zip]   # compacta cursos/ (padrão: ./ultraprendizado-backup-<data>.zip)
ultraprendizado init                  # cria .env e data/ na state dir (idempotente)
ultraprendizado doctor [--json]       # diagnóstico de instalação/configuração/dados (exit 1 se houver erro)

ultraprendizado update [--check] [--dry-run] [--rollback] [--version X] [--from <dir|url>]

ultraprendizado conhecimento status [--curso <id>]
ultraprendizado conhecimento buscar "consulta" --curso <id> [--top-k N] [--tipo fonte|nota] [--modulo <mid>] [--json]
ultraprendizado conhecimento reindexar [--curso <id>] [--full]
ultraprendizado conhecimento verificar --curso <id>
```

`doctor` verifica Python, `.env` carregado, escrita na pasta de dados, configuração do provedor de IA (sem chamar a API), disponibilidade do extra de embeddings quando `EMBEDDING_PROVIDER=local` e os assets web.

---

## Atualização

```powershell
ultraprendizado update --check          # compara instalada x última release
ultraprendizado update                  # baixa, confere SHA-256, instala e roda doctor
ultraprendizado update --dry-run        # mostra o que faria
ultraprendizado update --from .\dist    # usa bundle local ou manifesto HTTPS alternativo
ultraprendizado update --version 0.2.0  # exige uma versão específica do manifesto
ultraprendizado update --rollback       # reinstala a versão guardada em updates\previous\
```

- `--check` retorna `0` se estiver em dia, `2` se houver atualização disponível e `1` em caso de erro.
- O manifesto padrão é `https://github.com/ezequielrribeiro/ultraprendizado/releases/latest/download/release.json` (override por `ULTRAPRENDIZADO_RELEASE_URL`); remoto só aceita HTTPS e todo artefato é validado por SHA-256.
- O wheel e o `install.ps1` baixados ficam em `<state_dir>\updates\<versão>`; antes de atualizar, o bundle atual é copiado para `<state_dir>\updates\previous`.
- No Windows o update delega ao `install.ps1 -Update` em um processo separado (`updates\update-<versão>.log` e `.pid`), porque o executável/servidor em uso pode manter arquivos abertos; se o servidor `ultraprendizado start` estiver rodando, encerre-o antes de atualizar caso o instalador não consiga substituir os arquivos.
- O extra `sentence-transformers` é preservado automaticamente quando estava instalado.
- `init`, `doctor` e updates nunca sobrescrevem `.env` ou `data/` existentes.

---

## Testes e qualidade

```powershell
uv run pytest -q
uv run ruff check src tests
```

A suíte cobre SM-2, métricas derivadas, validação de modelos, storage atômico/seguro, prompts/parsing, provedores (Gemini/OpenAI-compatible/Ollama com HTTP mockado, sem chamadas reais), tarefas persistidas, extração de material (incluindo PDF gerado no teste), simulados e os fluxos web completos: Manual Bridge (skill e exam), erros de validação preservando o texto, classificação de erros, autoavaliação, flashcard, guia sob demanda, Gemini-like inline e fallback, simulado ponta a ponta, arquivamento, corrupção de arquivos, backup e persistência após "reiniciar" o servidor.

Da V2 (base de conhecimento): conversão de SRT/VTT (incluindo legendas rolantes, speakers e pausas), chunking Markdown/PDF com overlap, BM25 puro, frontmatter de notas (round-trip e edição manual), CRUD de fontes/notas, busca lexical e híbrida (com `FakeEmbedder` — sem baixar modelos nos testes), fusão RRF, fallback quando embeddings faltam/falham, detecção de modelo trocado, reindexação incremental vs. `full`, índice corrompido, verificação, consultas com validação de rótulos citados, integração com guia/avaliação (checkbox e proveniência), fallback lexical com `embedding_provider=local` sem o extra instalado, CLI e backup/restauração.

Da V3 (configuração e distribuição): leitura/gravação incremental do `.env` preservando comentários e aspas, resolução de caminho/state dir, tela `/configuracoes` (validação, segredos mascarados, aplicação ao vivo de IA/base, avisos de reinício e de variáveis de ambiente), `init`/`doctor`/`--version`, validação de manifesto e SHA-256 do update, rollback, delegação Windows do instalador e geração de `release.json`/`SHA256SUMS`.

Da v0.3.0 (usabilidade e i18n): exclusão definitiva de curso com confirmação por título e limpeza de tarefas, catálogos `pt-BR`/`en-US` (paridade de chaves e placeholders) e seletor no cabeçalho, prompts em inglês com enums preservados, configurações básicas/avançadas com campos condicionais por provedor, orientação de material resumido e atributos de overlay de andamento nas quatro chamadas ao modelo.

---

## Limitações atuais

- Material em **passada única** no fluxo de criação de curso (V1): até `MAX_MATERIAL_CHARS` caracteres vão para o prompt (o texto completo fica em `fonte.md`); a base de conhecimento (V2) não tem esse limite para *busca*, mas o contexto enviado à IA é limitado a `KNOWLEDGE_MAX_CONTEXT_CHARS`.
- PDF escaneado (sem camada de texto) não tem OCR — o app pede para colar o texto ou usar outro PDF. O mesmo vale para os PDFs adicionados à base.
- **Vídeo/áudio não são transcritos** pela ferramenta: a base recebe `.srt/.vtt/.txt/.md/.pdf` ou texto colado. O vídeo original não é baixado nem reproduzido.
- A base de conhecimento é **por curso**, sem busca global entre cursos nem reranker; embeddings via API não são suportados (somente `sentence-transformers` local opcional).
- Ainda não há geração automática de módulos/itens “1:1” a partir das aulas adicionadas (o guia pode ser gerado por módulo com apoio da base; a expansão automática de itens por aula fica para uma próxima etapa). Resumo automático de aula → nota também não está incluído.
- Simulados usam **apenas questões objetivas** e não são retomáveis (um simulado em andamento abandonado é ignorado; ao reabrir, o cronômetro continua de onde estava).
- Erros de simulado são classificados uma vez (em lote); reclassificação e geração automática de drills ficam para versões futuras.
- Sem sincronização mobile, multiusuário, autenticação ou edição de itens pela interface (edite os arquivos manualmente se precisar).
- Adaptadores nativos apenas para Gemini; OpenAI/Anthropic/outros via endpoint OpenAI-compatible ou Ollama.
- O instalador oficial (`install.ps1`) e a delegação do `update` são para Windows; em Linux/macOS use a instalação via `uv`/`pip` (o `update` em processo funciona onde houver `uv` no PATH).
- A tela de configurações edita o `.env` local sem autenticação adicional; o servidor deve continuar restrito a loopback (`127.0.0.1`). O `Host` e a origem dos formulários são validados, mas isso não substitui autenticação se você optar por expor o servidor.
- A internacionalização cobre a interface web e os prompts/instruções para a IA em `pt-BR` e `en-US`; mensagens internas de domínio (diagnósticos de storage/base de conhecimento) e a CLI permanecem em português do Brasil.
- As mensagens de andamento das chamadas ao modelo são exibidas no navegador enquanto o `POST` aguarda a resposta (não há progresso em tempo real por etapas no servidor).

> Inspiração: os padrões de índice híbrido incremental e de caderno em Markdown vêm dos packs `/rag` e `/brain` do Auto-Mate (o `/rag` é derivado de `local-rag-system`, MIT, Copyright (c) 2026 ezequielrribeiro). A implementação aqui é própria e vive dentro do `ultraprendizado`.

---

## Licença

Distribuído sob a licença [MIT](LICENSE).

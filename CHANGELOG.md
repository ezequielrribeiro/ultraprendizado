# Changelog

Todas as mudanças notáveis deste projeto são documentadas neste arquivo.

O formato segue [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e o
projeto adere a [Semantic Versioning](https://semver.org/lang/pt-BR/).

## [Unreleased]

## [0.3.3] - 2026-12-22

Itens "nice to have" restantes da auditoria: código mais enxuto e instalador consistente.

### Removido

- **HTMX vendorizado sem uso**: `src/ultraprendizado/web/static/htmx.min.js` (~51 KB) era carregado em toda página sem nenhum atributo `hx-`; o `<script>` saiu de `base.html` e o arquivo foi apagado.
- **Código morto**: alias `parse_structured` (nunca chamado), `read_env_file` (usado só por teste) e o wrapper `_atomic_write_text`/`atomic_write_text` duplicado.

### Alterado

- **Helpers unificados**: `decode_text` e `extract_pdf_pages` agora vivem só em `core/parser.py` (o chunker importa o extrator de PDF em vez de duplicar leitura/descriptografia); o resumo de erros Pydantic virou `format_validation_error` em `core/models.py`, usado por storage, base de conhecimento e validação de respostas da IA. O parsing Markdown já era criado uma vez por processo desde a 0.3.2.
- **Instalador Windows honra o Python do manifesto**: `install.ps1` lê `python` do `release.json` (validado no formato `3.12`/`3.12.1`) em vez de fixar `3.12`, alinhado ao `update.py` em Linux/macOS; ausente mantém o padrão `3.12`.

## [0.3.2] - 2026-12-22

Correções de segurança, robustez e desempenho após auditoria do repositório.

### Segurança

- **Proteção contra CSRF e DNS rebinding**: o middleware valida o cabeçalho `Host` (apenas loopback ou o host configurado) e recusa POST/PUT/DELETE com `Origin` de outro site ou `Sec-Fetch-Site: cross-site`/`same-site`. Um site visitado não consegue mais alterar `/configuracoes` (por exemplo, trocar a URL base da IA) nem chamar rotas destrutivas. A CLI avisa quando o servidor é iniciado fora do loopback, onde não há autenticação.

### Corrigido

- **Pasta de curso sem `roadmap.json`**: `Storage.iter_courses()` agora tolera `NotFoundError`; uma pasta órfã em `data/cursos/` não derruba mais as páginas `Hoje` e `Cursos` nem a CLI `list`.
- **Classificação de erros de simulado**: o lote valida todos os valores e itens antes de gravar; o relatório é salvo a cada questão e classificações já gravadas no histórico são reaproveitadas, permitindo recuperar de falha parcial sem ficar preso em "já classificada".
- **Fonte órfã na base de conhecimento**: novos uploads pulam IDs cuja pasta já existe; a remoção de fonte não ignora mais erro de `rmtree` (mantém o registro e mostra o erro).
- **Avaliações repetidas**: `StudyService.apply_attempt()` é idempotente pelo `attempt_id`; reenviar a mesma avaliação não duplica SRS, contagem nem histórico (e reutilizar o ID em outro item é recusado).
- **Upload em lote**: adicionar vários arquivos reindexa o curso uma única vez ao final (e reindexa o que já entrou se um arquivo posterior falhar).

### Alterado

- **Rotas não bloqueiam mais o servidor**: rotas que chamam IA/parse/reindexação de forma síncrona deixaram de ser `async def` e rodam no threadpool do FastAPI; chamadas demoradas (até o timeout da IA) não congelam mais as demais requisições.
- **Verificação barata da base**: `has_indexed_content()` lê apenas o manifesto do índice em vez de reler e recalcular hash de todas as fontes e notas a cada página de módulo ou avaliação.
- **Código web dividido por domínio**: `main.py` caiu de ~1.950 para ~230 linhas; filtros/constantes foram para `web/helpers.py`, o estado compartilhado para `web/services.py` (com aplicação centralizada das configurações ao vivo) e as rotas para `web/routes/{common,study,exam,knowledge,settings}.py`. O parser Markdown é criado uma vez por processo.
- **CI**: novo job `Windows installer` que gera os artefatos, executa `install.ps1 -From dist` (instalação e atualização) em um `ULTRAPRENDIZADO_HOME` temporário e roda `doctor` e `--version`.

## [0.3.1] - 2026-12-22

Correção da exclusão de cursos na interface.

### Corrigido

- **Botão "Excluir definitivamente" preso em desabilitado**: o formulário de exclusão agora exibe mensagem dinâmica quando o título digitado não coincide com o título do curso (inclusive alertando sobre diferenças de grafia), com estado visual de conferência; a comparação normaliza Unicode (NFC), espaços e maiúsculas/minúsculas no navegador e no servidor.
- **Fallback sem JavaScript/JS antigo em cache**: o botão não nasce mais `disabled` no HTML (o JS o desabilita no carregamento quando necessário); mesmo sem JS ou com `app.js` antigo em cache, o clique chega ao servidor, que valida o título e devolve erro claro. O campo também desativa corretor ortográfico e autocapitalização.
- **Cache de assets estáticos**: CSS, JS, HTMX e favicon passam a usar `?v=<versão>` na URL e as respostas de `/static/` enviam `Cache-Control: no-cache`, evitando que o navegador continue usando `app.js` de uma versão anterior após atualizar o app.
- Testes de integração cobrindo o fallback do botão, as mensagens de divergência, a normalização Unicode no servidor, as URLs versionadas e o cabeçalho `Cache-Control`.

## [0.3.0] - 2026-12-22

Versão de usabilidade e internacionalização: exclusão definitiva de cursos,
interface e prompts em pt-BR/en-US, configurações reorganizadas por nível,
orientação para materiais resumidos e mensagens de andamento nas chamadas à IA.

### Adicionado

- **Exclusão definitiva de cursos**: botão **Excluir curso** na página do curso e na lista de cursos, com página de confirmação que lista o que será apagado (módulos, itens, histórico, simulados e base de conhecimento) e exige digitar o título exato do curso; o servidor valida a confirmação, remove a pasta do curso e limpa tarefas pendentes associadas. Ação irreversível.
- **Internacionalização (pt-BR e en-US)**: seletor de idioma no cabeçalho persistido em cookie (`ultraprendizado_lang`), negociação inicial por `Accept-Language` e fallback para `pt-BR`; todos os templates, rótulos, mensagens de validação, textos do `app.js` e formatos de data foram traduzidos. Os catálogos ficam em `src/ultraprendizado/web/locales/`.
- **Prompts e respostas da IA no idioma selecionado**: os templates de prompt de curso, guia enxuto, avaliação e consulta à base passam a instruir o modelo a responder em inglês quando a interface está em `en-US`, mantendo inalteradas as chaves JSON e os valores persistidos de enum (`lacuna`, `pegadinha`, `atencao` etc.); em `pt-BR` o comportamento anterior foi preservado.
- **Mensagens de andamento nas chamadas ao modelo**: overlay com spinner e texto específico ("Geração do blueprint em andamento, aguarde...", "Geração do guia enxuto em andamento, aguarde...", "Avaliação da resposta em andamento, aguarde...", "Respondendo à consulta com a base de conhecimento, aguarde...") exibido apenas quando há provedor de IA ativo, com bloqueio de duplo envio; no modo Manual Bridge não há overlay de requisição.
- **Orientação no Novo curso**: a seção **Material de origem** agora explica que o ideal é um documento resumido (ementa, programa/cronograma ou edital resumido, apenas as partes de interesse), que documentos extensos são mais difíceis de interpretar e consomem mais tokens, e que materiais complementares devem ser adicionados depois na seção **Conhecimento** do curso.
- Testes unitários e de integração para exclusão de cursos, catálogos i18n (paridade de chaves e placeholders), prompts em inglês, troca de idioma/negociação, nova tela de configurações, orientação de material e atributos de andamento.

### Alterado

- **Tela de configurações** dividida em **Configuração básica** (apenas **Provedor de IA**) e **Configurações avançadas** (Servidor, Ingestão de material e tarefas, Base de conhecimento, em seção recolhível).
- Na configuração básica, os campos exibidos mudam conforme o provedor selecionado (`manual`, `gemini`, `openai_compat`, `ollama`), com textos explicativos para cada provedor e para cada configuração; campos ocultos não são enviados e têm os valores atuais preservados ao salvar (inclusive segredos).
- Cabeçalho com seletor de idioma; rodapé e mensagens de confirmação do `app.js` traduzidos.
- README atualizado com exclusão de cursos, idiomas e prompts, nova tela de configurações, orientação de material e mensagens de andamento.

## [0.2.0] - 2026-12-21

Versão de configuração e distribuição: tela de configurações, instalador
Windows com atualização pela CLI e publicação automatizada de releases.

### Adicionado

- **Tela de configurações (`/configuracoes`)**: edita os valores do `.env` (servidor, IA, ingestão, base de conhecimento) com validação; segredos são mascarados (campo em branco mantém, opção dedicada remove); aplica IA e parâmetros da base ao salvar, mantendo aviso de reinício para `HOST`, `PORT` e `DATA_DIR`, aviso de reindexação ao trocar embeddings e alerta quando variáveis do sistema sobrescrevem o `.env`.
- **Leitura/gravação incremental do `.env`** preservando comentários, ordem e chaves desconhecidas, com escrita atômica.
- **Resolução de configuração e state dir**: `ULTRAPRENDIZADO_ENV_FILE` e `ULTRAPRENDIZADO_HOME`; instalado usa `%LOCALAPPDATA%\ultraprendizado` (`.env`, `data/`, `updates/`), enquanto o checkout de desenvolvimento continua com `.env`/`./data`.
- **CLI**: `--version`, `init` (cria `.env` e `data/` sem sobrescrever), `doctor [--json]` e `update [--check|--dry-run|--from|--version|--rollback]`.
- **Update pela CLI**: lê o `release.json` mais recente do GitHub (ou bundle local/HTTPS alternativo), valida SHA-256 de wheel e instalador, guarda a versão anterior em `updates/previous`, preserva o extra `sentence-transformers`, roda `doctor` e delega a troca ao `install.ps1 -Update` em processo separado no Windows (log/PID em `updates/`). `--check` retorna 0/2/1.
- **Instalador Windows (`install.ps1`)**: garante `uv` e Python 3.12, instala via `uv tool install`, adiciona ao PATH, cria a configuração com `init`, valida com `doctor`, aceita `-From`, `-Version`, `-Update`, `-Embeddings`, `-DryRun` e grava `updates/last-status.json`.
- **Release**: `scripts/release.py` (wheel, sdist, `install.ps1`, `release.json` com hashes e `SHA256SUMS`) e workflow `.github/workflows/release.yml` para tags `v*`, com smoke do instalador em `-DryRun`.

### Alterado

- `start` imprime o `.env` em uso; `list`, `backup` e comandos `conhecimento` usam o `.env` resolvido pela mesma regra da tela de configurações.
- `.env.example` documenta as novas variáveis (`ENV_FILE`, `HOME`, `RELEASE_URL`) e a tela `/configuracoes`.
- README com instalação Windows, estado da instalação, tela de configurações, CLI e seção de atualização.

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

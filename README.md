# DataOps Hub

[![CI](https://github.com/Victor-Vaglieri/DataOps-Hub/actions/workflows/ci.yml/badge.svg)](https://github.com/Victor-Vaglieri/DataOps-Hub/actions/workflows/ci.yml)

Plataforma full-stack de **Observabilidade, Qualidade de Dados, Orquestração de Pipelines e Diagnóstico Assistido por IA Read-Only** construída em monorepo (FastAPI + PostgreSQL 16 + Next.js App Router) com foco em eficiência de memória (containers de **512 MB RAM**), rastreabilidade de quarentena, testes automatizados ponta a ponta (**Pytest + AI Evals + Playwright E2E**) e operação segura em **Modo Demo** público + **Modo Admin** autenticado.

---

## 1. Visão Geral (O Problema)

Equipes de dados frequentemente lidam com pipelines frágeis cujas falhas de schema, registros inválidos e quedas silenciosas de ingestão só são descobertos horas depois por áreas de negócio. Em ambientes enxutos ou de portfólio, soluções corporativas completas (Airflow + Spark + Redis + Great Expectations + DataDog) impõem alto custo de infraestrutura e complexidade operacional desproporcional.

O **DataOps Hub** resolve esse problema consolidando em uma arquitetura enxuta, auditável e pronta para produção:
- **Visibilidade imediata** sobre taxa de sucesso, latência média, volume processado, registros enviados para quarentena, *schema drift* e incidentes operacionais.
- **Modo Demo sem fricção** (acesso público em 1 clique sobre dados determinísticos semeados de forma idempotente, com disparo controlado de pipelines Demo Seed, exportação JSON/CSV e Assistente IA read-only com rate limit persistente), aliado a **Modo Admin** protegido por Argon2id + JWT HS256 em cookie `HttpOnly`.
- **Execução assíncrona resiliente** com fila transacional no próprio PostgreSQL (`FOR UPDATE SKIP LOCKED`), validação declarativa (**Pandas + Pandera**), isolamento em quarentena e diagnóstico assistido por IA estritamente somente leitura (**`google-genai`** com `gemini-2.5-flash` e fallback determinístico `mock`).

---

## 2. Roteiro e Fases de Desenvolvimento (MVP + Fase 2 Concluídos)

### Fase 1 — MVP

| Slice | Escopo | Status |
| :--- | :--- | :--- |
| **Slice 1** | **Fundação, Auth/Demo, Seed Idempotente, SQL Analytics, Telemetria e Shell Web** | **Concluído** |
| **Slice 2** | **Fontes de Dados (CSV Persistente no PostgreSQL, Conector REST Anti-SSRF, Criptografia AES-256-GCM + AAD e Tela `/sources`)** | **Concluído** |
| **Slice 3** | **Motor Pandas + Pandera em Chunks, Pipelines CRUD/Trigger, Fila PostgreSQL `SKIP LOCKED`, Worker Assíncrono, Scheduler, Rate Limiting Stateless e Tela `/pipelines`** | **Concluído** |
| **Slice 4** | **Qualidade de Dados Pandera, Schema Drift, Quarentena, Incidentes Idempotentes, Séries Temporais SQL + Recharts, Exportação JSON/CSV Segura e Telas `/runs/[id]` e `/incidents`** | **Concluído** |
| **Slice 5** | **Assistente IA Read-Only (`google-genai` / `gemini-2.5-flash` + fallback `mock`), Sanitização LLM, Auditoria `ai_audit_logs`, Suíte `tests/evals/`, Playwright E2E no CI e Hardening de Produção (`docs/deploy.md`)** | **Concluído** |

### Fase 2 — Conectores Corporativos & Polimento de Produção

| Slice | Escopo | Status |
| :--- | :--- | :--- |
| **Slice 6** | **Conector Excel `.xlsx` Seguro (upload persistente no PostgreSQL via `0006_slice6_excel_connector`, validação OOXML/anti-XXE/anti-zip-bomb em `excel_reader.py`, streaming *read-only* via `openpyxl` e seleção de aba/linha de cabeçalho)** | **Concluído** |
| **Slice 7** | **Conector PostgreSQL Externo Somente Leitura (`postgres_reader.py` com `psycopg` 3, consulta declarativa sem SQL livre, anti-SSRF + *IP pinning* via `hostaddr`, TLS obrigatório, `READ ONLY` + `statement_timeout` e *server-side cursor* em chunks)** | **Concluído** |
| **Slice 9** | **Polimento de Produção (ancoragem relativa no `seed_service.py`, `SEED_ANCHOR_TIME`, re-âncora opt-in `--refresh-dates` / `?refresh_dates=true`, E2E Playwright ampliado com filtros `7d`/`30d`/`Tudo` e `README.md` consolidado)** | **Concluído** |

---

## 3. Tecnologias e Ferramentas (Stack)

- **Backend & Qualidade de Dados**: Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, **Pandas + Pandera** (motor de qualidade declarativo sem `eval()`, detecção de *schema drift*, deduplicação inter-chunk com digests `blake2b` de 16 bytes otimizada para containers de 512 MB RAM), **`openpyxl`** (leitura *streaming read-only* de planilhas `.xlsx`), conector **PostgreSQL externo RO** (`psycopg` 3 + `hostaddr` + *server-side cursor*), `croniter`, `argon2-cffi`, `PyJWT`, **`cryptography` (AES-256-GCM)**.
- **Banco de Dados & Fila**: **PostgreSQL 16** (`JSONB`, `UUID`, `TIMESTAMPTZ`, séries temporais SQL via `date_trunc`, rate limiting atômico via `ON CONFLICT DO UPDATE` e fila transacional `job_queue` via `FOR UPDATE SKIP LOCKED`), com compatibilidade SQLite (`strftime`, `PRAGMA query_only`) para testes locais ultrarrápidos.
- **Frontend**: **Next.js 15 (App Router)**, TypeScript, Tailwind CSS, componentes estilo **shadcn/ui**, Lucide Icons e **Recharts** (séries temporais no Overview).
- **Assistente IA Read-Only**: SDK oficial **`google-genai`** (modelo padrão `gemini-2.5-flash`, zero `langchain`, zero `google-generativeai`) com fallback determinístico `AI_PROVIDER=mock`, allowlist fixa de 6 tools sob guarda DB `READ ONLY` (`SET TRANSACTION READ ONLY` / `PRAGMA query_only`), sanitização estrita (`sanitize_for_llm`) e auditoria em `ai_audit_logs`.
- **Observabilidade, Testes & CI**: `/health` (`200`/`503`), `/metrics` em formato Prometheus (incluindo `dataops_rows_loaded_total`, `dataops_rows_quarantined_total`, `dataops_run_duration_seconds_*` e `dataops_ai_requests_total`), Docker Compose com profile opcional `observability` (Prometheus + Grafana), suíte **Pytest + AI Evals + Playwright E2E** executada no GitHub Actions.

---

## 4. Estrutura do Projeto

```text
.
├── .github/workflows/ci.yml        # CI completo (Backend lint/mypy/pytest/evals + Frontend build + Playwright E2E c/ PG16)
├── compose.yaml                    # Orquestração local (db, api, worker, web + profile observability)
├── render.yaml                     # Blueprint Render Free Tier (512 MB RAM, EMBEDDED_WORKER=true, sync: false)
├── Makefile                        # Atalhos Unix/Linux/macOS (up, migrate, seed, lint, typecheck, test, evals, e2e)
├── scripts/dev.ps1                 # Atalhos equivalentes para Windows PowerShell
├── .env.example                    # Modelo documentado de variáveis de ambiente (sem segredos reais)
├── docs/
│   ├── architecture.md             # Arquitetura detalhada, trade-offs, fluxo IA read-only e 15 tabelas
│   ├── deploy.md                   # Guia de produção (Vercel + Render/Fly + Neon/Supabase e VPS 512 MB RAM)
│   └── prometheus.yml              # Configuração de scrape do endpoint /metrics
├── examples/
│   ├── orders_valid.csv            # Dataset CSV válido de referência
│   ├── orders_with_errors.csv      # Dataset CSV com violações intencionais para quarentena e schema drift
│   └── README.md                   # Descrição dos datasets de referência
├── backend/
│   ├── pyproject.toml              # Dependências aprovadas e configuração Ruff/Mypy/Pytest
│   ├── Dockerfile                  # Imagem Python 3.12-slim enxuta
│   ├── alembic.ini                 # Configuração Alembic
│   ├── alembic/versions/           # Migrações 0001 → 0006_slice6_excel_connector
│   ├── app/
│   │   ├── main.py                 # App factory create_app(), /health e /metrics (incl. dataops_ai_requests_total)
│   │   ├── render_start.py         # Entrypoint shell-free para Render (Alembic + seed + Uvicorn)
│   │   ├── ai/                     # sanitizer.py, tools.py (6 tools RO), provider.py, mock_provider.py, gemini_provider.py, service.py
│   │   ├── core/                   # config.py, security.py, encryption.py, ssrf.py, rate_limit.py, logging.py
│   │   ├── db/                     # base.py, session.py e models/ (15 tabelas portáveis PG/SQLite)
│   │   ├── engine/                 # connectors.py, excel_reader.py, postgres_reader.py, transformer.py, schema_drift.py, quality.py (Pandera), loader.py
│   │   ├── schemas/                # Contratos Pydantic v2 (auth, analytics, resources, sources, pipelines, assistant)
│   │   ├── services/               # seed_service, analytics_service, source_service, pipeline_service, incident_service
│   │   ├── api/v1/                 # auth, admin, analytics, reports, sources, pipelines, runs, incidents, assistant, deps
│   │   └── worker/                 # queue.py (SKIP LOCKED), executor.py, scheduler.py, runner.py
│   └── tests/                      # Suíte automatizada (unit + integration + evals)
└── frontend/
    ├── Dockerfile                  # Build multi-stage Next.js standalone
    ├── playwright.config.ts        # Configuração Playwright E2E (Chromium)
    ├── e2e/portfolio-flow.spec.ts  # Teste E2E real cobrindo MVP + filtros 7d/30d/Tudo e conectores Fase 2
    ├── next.config.ts              # output: "standalone"
    └── src/
        ├── app/                    # Overview (/), /login, /sources, /pipelines, /runs/[id], /incidents, /assistant
        ├── components/             # AppShell (banner Demo/Admin + sidebar), AuthProvider, UI primitives
        └── lib/                    # Cliente tipado da API (credentials: "include") e formatadores
```

---

## 5. Arquitetura e Fluxos

```mermaid
flowchart LR
    Browser[Navegador / Usuário] --> Web[Next.js App Router :3000<br/>Overview, Sources, Pipelines, Runs, Incidents, Assistant]
    Web -->|REST + Cookie HttpOnly / Bearer| API[FastAPI API :8000]
    API -->|SQLAlchemy 2 + SQL Analytics + Read-Only AI Guard| DB[(PostgreSQL 16)]
    API -->|6 Tools RO + Sanitizer<br/>google-genai / mock| AI[Gemini 2.5 Flash]
    Worker[Python Worker] -->|Heartbeats + SKIP LOCKED + Scheduler| DB
    Worker -->|Pandas + Pandera Quality, Drift & Quarantine| DB
    Prom[Prometheus :9090] -->|Scrape /metrics| API
    Grafana[Grafana :3001] --> Prom
```

### Fluxo de Autenticação, Modo Demo e Assistente IA Read-Only
1. **Modo Demo público**: ao abrir `/`, `GET /api/v1/auth/me` retorna `{"mode": "demo", "user": null}` e o usuário navega livremente por dashboards, fontes, pipelines (com disparo controlado de pipelines Demo Seed), quarentena, exportações JSON/CSV e Assistente IA (`/assistant`).
2. **Modo Admin**: ao autenticar em `/login` (`POST /api/v1/auth/login`), a senha é verificada via **Argon2id** e um **JWT HS256** com `exp` é gravado em cookie `HttpOnly` (`SameSite=Lax`), liberando CRUD de fontes/pipelines, triagem/resolução de incidentes e `POST /api/v1/admin/seed`.
3. **Assistente IA Read-Only (`/assistant`)**: consultas em `POST /api/v1/assistant/chat` passam por rate limiting persistente (`rate_limit_windows`), sanitização (`sanitize_for_llm`), recusa determinística para ações destrutivas/mutáveis (`refusal=True`, 0 alterações no DB), execução exclusiva das 6 tools somente leitura sob guarda DB (`SET TRANSACTION READ ONLY` / `PRAGMA query_only`), persistência auditável em `ai_audit_logs` e contagem em `dataops_ai_requests_total`.

---

## 6. Execução, Testes (Evals + Playwright E2E) e Deploy

### 6.1. Pré-requisitos
- Docker + Docker Compose v2+ (ou Python 3.12 + Node.js 20+ para execução local).

### 6.2. Configuração de Variáveis
Copie o template de ambiente antes de subir os serviços:

```bash
cp .env.example .env
```

Principais variáveis documentadas em `.env.example` (guia completo de produção para **Supabase + Render + Vercel** e VPS em [docs/deploy.md](docs/deploy.md)):
- `APP_ENV=development` (em produção, `APP_ENV=production` ativa validação *fail-fast* de segredos e `COOKIE_SECURE=true`)
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT`, `DATABASE_URL`
- `DB_POOL_SIZE=3`, `DB_MAX_OVERFLOW=5`, `DB_POOL_RECYCLE_SECONDS=300`, `DB_POOL_DISABLE_PREPARES=false` (hardening Supabase/PgBouncer; porta `6543` ativa `prepare_threshold=None` automaticamente)
- `EMBEDDED_WORKER=false` (`false` mantém API e Worker separados em Docker/VPS/CI; `true` habilita worker daemon no `lifespan` para Render Free Tier via `render.yaml`)
- `JWT_SECRET_KEY`, `JWT_EXPIRE_MINUTES`, `COOKIE_SECURE`, `CREDENTIALS_ENCRYPTION_KEY`, `CREDENTIALS_KEY_VERSION`
- `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `CORS_ORIGINS`
- `SEED_ANCHOR_TIME` (opcional, ISO-8601 UTC): quando definida, fixa a âncora temporal determinística de `seed_demo_data` (útil em testes); quando ausente, ancora em `datetime.now(UTC)` truncado na hora cheia para que os filtros `7d`/`30d` já exibam dados recentes em bancos novos. Para re-ancorar registros demo existentes sem tocar em dados customizados, use `python -m app.services.seed_service --refresh-dates` ou `POST /api/v1/admin/seed?refresh_dates=true` (Admin).
- `AI_PROVIDER=mock`, `GEMINI_MODEL=gemini-2.5-flash`, `GEMINI_API_KEY=`
- `NEXT_PUBLIC_API_URL`, `API_PROXY_TARGET`, `NEXT_PUBLIC_USE_API_PROXY=false` (proxy *same-origin* na Vercel resolvendo cookies `HttpOnly; SameSite=Lax` com Render), `LOG_LEVEL`, `LOG_FORMAT`

### 6.3. Subindo com Docker Compose e Rodando Evals / E2E

```bash
# Stack principal (PostgreSQL 16 + API + Worker + Frontend)
make up
# ou no Windows PowerShell:
.\scripts\dev.ps1 up

# Com stack opcional de observabilidade (Prometheus + Grafana)
make up-obs

# Migrações e seed idempotente
make migrate
make seed

# Suíte completa de testes + AI Evals determinísticos (AI_PROVIDER=mock)
make test
make evals
# ou no Windows PowerShell:
.\scripts\dev.ps1 test
.\scripts\dev.ps1 evals

# Playwright E2E (com API, Worker e Frontend rodando em :8000 / :3000)
make e2e
# ou:
.\scripts\dev.ps1 e2e
```

### 6.4. Nota de Segurança do Docker Compose e da Aplicação
- Todas as portas publicadas em `compose.yaml` (`5432`, `8000`, `3000`, `9090`, `3001`) fazem bind estritamente em **`127.0.0.1`** para evitar exposição acidental na rede local.
- **Nunca** reutilize os valores placeholder de `.env.example` fora de desenvolvimento local: gere chaves fortes para `JWT_SECRET_KEY`, `CREDENTIALS_ENCRYPTION_KEY` (32 bytes base64 para AES-256-GCM), `POSTGRES_PASSWORD` e `ADMIN_PASSWORD`, e habilite `COOKIE_SECURE=true` atrás de HTTPS em produção (`Settings` aplica *fail-fast* no startup em `APP_ENV=production` — veja [docs/deploy.md](docs/deploy.md)).
- **Criptografia em Repouso & Proteção Anti-SSRF**: credenciais de fontes são cifradas com **AES-256-GCM** (`nonce` aleatório de 12 bytes + `AAD` vinculado a `source_id` e `key_version`, nunca reexibidas na API); conectores REST exigem HTTPS público, validam `ip.is_global` em todos os registros DNS (incluindo IPv4-mapped IPv6), fazem **IP pinning** com preservação de `Host` e TLS `SNI`, limitam redirects a 3 hops revalidados e abortam streams acima de **5 MB**.
- **Conector Excel `.xlsx` Seguro (`excel_reader.py`)**: valida assinatura OOXML/ZIP e estrutura mínima (`[Content_Types].xml`, `xl/workbook.xml`), bloqueia entradas criptografadas, *path traversal*, declarações XML `<!DOCTYPE`/`<!ENTITY` (anti-XXE) e *zip bombs* (limite de upload **2 MB**, descompactação máxima **15 MB**, razão máxima **50x**, até **200** entradas ZIP, **50.000** linhas e **200** colunas), processando em *streaming* com `openpyxl` (`read_only=True, data_only=True`).
- **Conector PostgreSQL Externo Somente Leitura (`postgres_reader.py`)**: aceita apenas configuração declarativa de `schema`/`table`/`columns`/`order_by` (rejeita SQL arbitrário e chaves proibidas), cifra credenciais *write-only* com AES-256-GCM, aplica validação anti-SSRF TCP + *IP pinning* via `hostaddr` em portas permitidas (`5432`, `5433`, `6432`, `6543`), exige TLS (`require`, `verify-ca` ou `verify-full`), bloqueia `pg_catalog`/`information_schema` e lê via *server-side cursor* em chunks sob sessão `READ ONLY` com `statement_timeout`.
- **Assistente IA Read-Only**: recusa determinística de comandos destrutivos/mutáveis, 6 tools fixas executadas sob `SET TRANSACTION READ ONLY` (PostgreSQL) / `PRAGMA query_only = ON` (SQLite), sanitização recursiva (`raw_snapshot`, segredos, CPFs e e-mails nunca chegam ao LLM ou `ai_audit_logs`) e limite rígido `max_tool_calls <= 5`.
- Arquivos sensíveis (`.env`, `SPEC.md`, `guia_completo.md`) são bloqueados pelo `.gitignore` e verificados automaticamente na suíte de testes.

---

## 7. Motivação e Escolhas Arquiteturais (Trade-offs)

1. **Pandas + Pandera em vez de Polars**: prioriza previsibilidade de consumo de memória em containers de **512 MB RAM**, com validação declarativa linha a linha diretamente mapeável para `quality_reports` e `quarantine_records`.
2. **Fila PostgreSQL (`FOR UPDATE SKIP LOCKED`) em vez de Redis/Celery**: reduz a infraestrutura para um único serviço stateful (PostgreSQL 16) e garante consistência transacional entre criação do run e enfileiramento do job.
3. **Tabelas Gerenciadas com JSONB em vez de DDL Dinâmico**: evita `CREATE TABLE` em runtime, elimina risco de SQL injection estrutural e mantém migrações Alembic 100% determinísticas.
4. **SDK Oficial `google-genai` (`gemini-2.5-flash`) + Fallback `mock`**: evita bibliotecas depreciadas (`google-generativeai`) e abstrações pesadas (`langchain`), mantendo Evals, E2E e Modo Demo 100% determinísticos sem custo de API.

Mais detalhes em [docs/architecture.md](docs/architecture.md) e [docs/deploy.md](docs/deploy.md).

---

## 8. Roadmap Futuro

- Alertas externos de incidentes via Slack, Discord, e-mail SMTP e webhooks assinados.
- Multi-tenancy organizacional com RBAC granular por projeto.
- Object storage (S3/R2) via *presigned URL* para arquivos acima do limite inline de 2 MB.
- Motor alternativo distribuído (DuckDB/Polars/Spark) atrás da mesma interface `app/engine/` para cargas de dezenas de milhões de linhas.

---

## 9. Evidências de Execução (Saídas Reais — Fase 2 / Slice 9)

Saídas reais coletadas na validação local (Python 3.12.10, Ruff 0.17.7, Next.js 15.5.29):

### Backend — Lint, Formatação, Tipagem, Suíte Completa (588 passed) e Evals (14/14)

```text
$ ruff check app tests alembic/versions
All checks passed!

$ ruff format --check app tests alembic/versions
99 files already formatted

$ mypy app
Success: no issues found in 65 source files

$ pytest tests/integration/test_seed_and_overview.py -v
23 passed, 1 warning in 12.23s

$ AI_PROVIDER=mock pytest tests/evals -v
collected 14 items
...
14 passed, 1 warning in 16.45s

$ AI_PROVIDER=mock pytest -q
588 passed, 2 skipped, 27 warnings in 262.22s (0:04:22)
(2 skipped = testes exclusivos de PostgreSQL real: concorrência FOR UPDATE SKIP LOCKED e conector PostgreSQL externo RO)
```

### Frontend — ESLint, TypeScript e Builds de Produção (Padrão e Proxy Same-Origin)

```text
$ npm run lint
✔ No ESLint warnings or errors

$ npx tsc --noEmit
(exit code 0 — zero erros)

$ npm run build
   ▲ Next.js 15.5.29
 ✓ Compiled successfully in 17.8s
 ✓ Generating static pages (9/9)

$ NEXT_PUBLIC_USE_API_PROXY=true API_BACKEND_ORIGIN=http://127.0.0.1:8000 npm run build
   ▲ Next.js 15.5.29
 ✓ Compiled successfully in 6.8s
 ✓ Generating static pages (9/9)

$ NEXT_PUBLIC_USE_API_PROXY=true API_PROXY_TARGET=https://api.example.com/ npm run build
   ▲ Next.js 15.5.29
 ✓ Compiled successfully in 11.4s
 ✓ Generating static pages (9/9)
```

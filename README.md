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

## 2. Roteiro e Fases de Desenvolvimento (MVP Concluído)

| Slice | Escopo | Status |
| :--- | :--- | :--- |
| **Slice 1** | **Fundação, Auth/Demo, Seed Idempotente, SQL Analytics, Telemetria e Shell Web** | **Concluído** |
| **Slice 2** | **Fontes de Dados (CSV Persistente no PostgreSQL, Conector REST Anti-SSRF, Criptografia AES-256-GCM + AAD e Tela `/sources`)** | **Concluído** |
| **Slice 3** | **Motor Pandas + Pandera em Chunks, Pipelines CRUD/Trigger, Fila PostgreSQL `SKIP LOCKED`, Worker Assíncrono, Scheduler, Rate Limiting Stateless e Tela `/pipelines`** | **Concluído** |
| **Slice 4** | **Qualidade de Dados Pandera, Schema Drift, Quarentena, Incidentes Idempotentes, Séries Temporais SQL + Recharts, Exportação JSON/CSV Segura e Telas `/runs/[id]` e `/incidents`** | **Concluído** |
| **Slice 5** | **Assistente IA Read-Only (`google-genai` / `gemini-2.5-flash` + fallback `mock`), Sanitização LLM, Auditoria `ai_audit_logs`, Suíte `tests/evals/`, Playwright E2E no CI e Hardening de Produção (`docs/deploy.md`)** | **Concluído** |

---

## 3. Tecnologias e Ferramentas (Stack)

- **Backend & Qualidade de Dados**: Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, **Pandas + Pandera** (motor de qualidade declarativo sem `eval()`, detecção de *schema drift*, deduplicação inter-chunk com digests `blake2b` de 16 bytes otimizada para containers de 512 MB RAM), `croniter`, `argon2-cffi`, `PyJWT`, **`cryptography` (AES-256-GCM)**.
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
│   ├── alembic/versions/           # Migrações 0001 → 0005_slice5_ai_audit_logs
│   ├── app/
│   │   ├── main.py                 # App factory create_app(), /health e /metrics (incl. dataops_ai_requests_total)
│   │   ├── ai/                     # sanitizer.py, tools.py (6 tools RO), provider.py, mock_provider.py, gemini_provider.py, service.py
│   │   ├── core/                   # config.py, security.py, encryption.py, ssrf.py, rate_limit.py, logging.py
│   │   ├── db/                     # base.py, session.py e models/ (15 tabelas portáveis PG/SQLite)
│   │   ├── engine/                 # connectors.py, transformer.py, schema_drift.py, quality.py (Pandera), loader.py
│   │   ├── schemas/                # Contratos Pydantic v2 (auth, analytics, resources, sources, pipelines, assistant)
│   │   ├── services/               # seed_service, analytics_service, source_service, pipeline_service, incident_service
│   │   ├── api/v1/                 # auth, admin, analytics, reports, sources, pipelines, runs, incidents, assistant, deps
│   │   └── worker/                 # queue.py (SKIP LOCKED), executor.py, scheduler.py, runner.py
│   └── tests/                      # Suíte automatizada (unit + integration + evals)
└── frontend/
    ├── Dockerfile                  # Build multi-stage Next.js standalone
    ├── playwright.config.ts        # Configuração Playwright E2E (Chromium)
    ├── e2e/portfolio-flow.spec.ts  # Teste E2E real cobrindo os 6 critérios de aceite do MVP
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

Principais variáveis documentadas em `.env.example` (guia completo de produção em [docs/deploy.md](docs/deploy.md)):
- `APP_ENV=development` (em produção, `APP_ENV=production` ativa validação *fail-fast* de segredos e `COOKIE_SECURE=true`)
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT`, `DATABASE_URL`
- `JWT_SECRET_KEY`, `JWT_EXPIRE_MINUTES`, `COOKIE_SECURE`, `CREDENTIALS_ENCRYPTION_KEY`, `CREDENTIALS_KEY_VERSION`
- `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `CORS_ORIGINS`
- `AI_PROVIDER=mock`, `GEMINI_MODEL=gemini-2.5-flash`, `GEMINI_API_KEY=`
- `NEXT_PUBLIC_API_URL`, `LOG_LEVEL`, `LOG_FORMAT`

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

## 8. Roadmap Pós-MVP (Fase 2)

- Multi-tenancy organizacional com RBAC granular por projeto.
- Conectores adicionais (object storage S3/R2 via *presigned URL* para arquivos > 2 MB, bancos SQL externos em *read-replica*).
- Alertas externos de incidentes via Slack, Discord, e-mail SMTP e webhooks assinados.
- Motor alternativo distribuído (DuckDB/Polars/Spark) atrás da mesma interface `app/engine/` para cargas de dezenas de milhões de linhas.

---

## 9. Evidências de Execução (Saídas Reais — Slice 5 / MVP Completo)

Saídas reais coletadas na validação local final do MVP (Python 3.12.10, Node.js, Next.js 15.5.29, Playwright Chromium 159):

### Backend — Lint, Formatação, Tipagem, Migração `0005`, Suíte Completa (330 testes) e Evals (14/14)

```text
$ ruff check app tests alembic/versions
All checks passed!

$ ruff format --check app tests alembic/versions
89 files already formatted

$ mypy app
Success: no issues found in 62 source files

$ AI_PROVIDER=mock pytest tests/evals -v
collected 14 items
...
14 passed

$ AI_PROVIDER=mock pytest -v
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-8.4.2, pluggy-1.7.0
collected 331 items
...
=========== 330 passed, 1 skipped, 27 warnings in 144.07s (0:02:24) ===========
(1 skipped = teste de concorrência real FOR UPDATE SKIP LOCKED no PostgreSQL 16; docker compose config --quiet validado com exit code 0)

$ alembic upgrade head && python -m app.services.seed_service && alembic downgrade 0004_slice4_quality_incidents && alembic upgrade head && alembic downgrade base && alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade 0004_slice4_quality_incidents -> 0005_slice5_ai_audit_logs, Slice 5 schema evolution: structured read-only AI audit columns on ai_audit_logs.
INFO  [alembic.runtime.migration] Running downgrade 0005_slice5_ai_audit_logs -> 0004_slice4_quality_incidents
INFO  [alembic.runtime.migration] Running upgrade 0004_slice4_quality_incidents -> 0005_slice5_ai_audit_logs
ALEMBIC_SLICE5_ROUNDTRIP_OK
```

### Frontend — ESLint, TypeScript, Build de Produção e Playwright E2E Real (`frontend/`)

```text
$ npm run lint
✔ No ESLint warnings or errors

$ npx tsc --noEmit
(exit code 0 — zero erros)

$ npm run build
   ▲ Next.js 15.5.29
 ✓ Compiled successfully in 8.2s
 ✓ Generating static pages (9/9)
Route (app)                                 Size  First Load JS
┌ ○ /                                     147 kB         261 kB
├ ○ /_not-found                            992 B         104 kB
├ ○ /assistant                           8.01 kB         122 kB
├ ○ /incidents                           5.78 kB         119 kB
├ ○ /login                               4.26 kB         118 kB
├ ○ /pipelines                           7.39 kB         125 kB
├ ƒ /runs/[id]                           8.45 kB         122 kB
└ ○ /sources                             7.04 kB         124 kB

$ npx playwright test   # contra FastAPI + Worker Python + Next.js reais (AI_PROVIDER=mock)
Running 1 test using 1 worker
  ok 1 [chromium] › e2e\portfolio-flow.spec.ts:24:3 › DataOps Hub — Portfolio E2E Flow (6 Acceptance Criteria) › executes full Demo Mode observability, quality/quarantine, export, and read-only AI flow (6.2s)

  1 passed (6.8s)
```

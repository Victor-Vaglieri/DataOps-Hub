# DataOps Hub

[![CI](https://github.com/Victor-Vaglieri/DataOps-Hub/actions/workflows/ci.yml/badge.svg)](https://github.com/Victor-Vaglieri/DataOps-Hub/actions/workflows/ci.yml)

Plataforma full-stack de **Observabilidade, Qualidade de Dados e Orquestração de Pipelines** construída em monorepo (FastAPI + PostgreSQL 16 + Next.js App Router) com foco em eficiência de memória (containers de 512 MB RAM), rastreabilidade de quarentena e operação segura em **Modo Demo** público + **Modo Admin** autenticado.

---

## 1. Visão Geral (O Problema)

Equipes de dados frequentemente lidam com pipelines frágeis cujas falhas de schema, registros inválidos e quedas silenciosas de ingestão só são descobertos horas depois por áreas de negócio. Em ambientes enxutos ou de portfólio, soluções corporativas completas (Airflow + Spark + Redis + Great Expectations + DataDog) impõem alto custo de infraestrutura e complexidade operacional desproporcional.

O **DataOps Hub** resolve esse problema consolidando em uma arquitetura enxuta e observável:
- **Visibilidade imediata** sobre taxa de sucesso, latência média, volume processado, registros enviados para quarentena e incidentes operacionais.
- **Modo Demo sem fricção** (somente leitura) sobre dados determinísticos semeados de forma idempotente, aliado a **Modo Admin** protegido por Argon2id + JWT HS256 em cookie `HttpOnly`.
- **Fundação pronta para execução assíncrona** com fila transacional no próprio PostgreSQL (`FOR UPDATE SKIP LOCKED`), validação declarativa (**Pandas + Pandera**) e diagnóstico assistido por IA (**`google-genai`** com `gemini-2.5-flash` e fallback `mock`).

---

## 2. Roteiro e Fases de Desenvolvimento

| Slice | Escopo | Status |
| :--- | :--- | :--- |
| **Slice 1** | **Fundação, Auth/Demo, Seed Idempotente, SQL Analytics, Telemetria e Shell Web** | **Concluído** |
| **Slice 2** | **Fontes de Dados (CSV Persistente no PostgreSQL, Conector REST Anti-SSRF, Criptografia AES-256-GCM + AAD e Tela `/sources`)** | **Concluído (Ativo)** |
| **Slice 3** | Motor de Execução Assíncrona (`SKIP LOCKED` + Pandas + Pandera), Quarentena Dinâmica e Triagem de Incidentes | Planejado |
| **Slice 4** | Assistente IA Operacional (`google-genai` / `gemini-2.5-flash` + fallback `mock`, auditoria e rate limiting) | Planejado |
| **Slice 5** | Gráficos Históricos (Recharts), Suíte E2E (Playwright), Endurecimento 512 MB RAM e Deploy Final | Planejado |

---

## 3. Tecnologias e Ferramentas (Stack)

- **Backend & Qualidade de Dados**: Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, **Pandas + Pandera** (otimizado para containers de 512 MB RAM), `argon2-cffi`, `PyJWT`, **`cryptography` (AES-256-GCM)**.
- **Banco de Dados & Fila**: **PostgreSQL 16** (`JSONB`, `UUID`, `TIMESTAMPTZ` e fila transacional `job_queue` via `FOR UPDATE SKIP LOCKED`), com compatibilidade SQLite para testes locais ultrarrápidos.
- **Frontend**: **Next.js (App Router)**, TypeScript, Tailwind CSS, componentes estilo **shadcn/ui**, Lucide Icons (e **Recharts** no backlog visual).
- **Assistente IA**: SDK oficial **`google-genai`** (modelo padrão `gemini-2.5-flash`) com fallback determinístico `AI_PROVIDER=mock`.
- **Observabilidade & CI**: `/health` (`200`/`503`), `/metrics` em formato Prometheus, Docker Compose com profile opcional `observability` (Prometheus + Grafana), GitHub Actions (`ruff`, `mypy`, `pytest`, ESLint, `tsc`, `next build`).

---

## 4. Estrutura do Projeto

```text
.
├── .github/workflows/ci.yml        # Pipeline de CI (Backend lint/typecheck/pytest + Frontend lint/tsc/build)
├── compose.yaml                    # Orquestração local (db, api, worker, web + profile observability)
├── Makefile                        # Atalhos Unix/Linux/macOS
├── scripts/dev.ps1                 # Atalhos equivalentes para Windows PowerShell
├── .env.example                    # Modelo documentado de variáveis de ambiente (sem segredos reais)
├── docs/
│   ├── architecture.md             # Arquitetura detalhada, trade-offs e dicionário das 15 tabelas
│   └── prometheus.yml              # Configuração de scrape do endpoint /metrics
├── examples/
│   ├── orders_valid.csv            # Dataset CSV válido de referência
│   ├── orders_with_errors.csv      # Dataset CSV com violações intencionais para quarentena
│   └── README.md                   # Descrição dos datasets de referência
├── backend/
│   ├── pyproject.toml              # Dependências aprovadas e configuração Ruff/Mypy/Pytest
│   ├── Dockerfile                  # Imagem Python 3.12-slim enxuta
│   ├── alembic.ini                 # Configuração Alembic
│   ├── alembic/versions/           # Migrações 0001_initial_schema.py e 0002_slice2_sources_crypto_csv.py
│   ├── app/
│   │   ├── main.py                 # App factory create_app(), /health e /metrics
│   │   ├── core/                   # config.py, security.py, encryption.py (AES-256-GCM), ssrf.py, logging.py
│   │   ├── db/                     # base.py, session.py e models/ (15 tabelas portáveis PG/SQLite)
│   │   ├── schemas/                # Contratos Pydantic v2 (auth, analytics, resources, sources)
│   │   ├── services/               # seed_service.py, analytics_service.py, source_service.py
│   │   ├── api/v1/                 # auth, admin, analytics, sources, pipelines, runs, incidents, deps
│   │   └── worker/runner.py        # Esqueleto funcional do worker com heartbeats
│   └── tests/                      # Suíte automatizada (unit + integration)
└── frontend/
    ├── Dockerfile                  # Build multi-stage Next.js standalone
    ├── next.config.ts              # output: "standalone"
    └── src/
        ├── app/                    # Overview (/), /login, /sources, /pipelines, /incidents, /assistant
        ├── components/             # AppShell (banner Demo/Admin + sidebar), AuthProvider, UI primitives
        └── lib/                    # Cliente tipado da API (credentials: "include") e formatadores
```

---

## 5. Arquitetura e Fluxos

```mermaid
flowchart LR
    Browser[Navegador / Usuário] --> Web[Next.js App Router :3000]
    Web -->|REST + Cookie HttpOnly / Bearer| API[FastAPI API :8000]
    API -->|SQLAlchemy 2 + SQL Analytics| DB[(PostgreSQL 16)]
    Worker[Python Worker] -->|Heartbeats + SKIP LOCKED| DB
    Prom[Prometheus :9090] -->|Scrape /metrics| API
    Grafana[Grafana :3001] --> Prom
    API -.->|Slice 4: google-genai / mock| AI[Gemini 2.5 Flash]
```

### Fluxo de Autenticação e Modo Demo
1. Ao abrir a aplicação sem sessão, `GET /api/v1/auth/me` retorna `{"mode": "demo", "user": null}` e o usuário navega livremente pelos dashboards e leituras (`GET /api/v1/analytics/overview`, `/pipelines`, `/runs`, `/incidents`).
2. Ao autenticar em `/login` (`POST /api/v1/auth/login`), a senha é verificada via **Argon2id**, um **JWT HS256** com `exp` é emitido no payload e gravado em cookie `HttpOnly` (`SameSite=Lax`), liberando ações administrativas como `POST /api/v1/admin/seed`.
3. `POST /api/v1/auth/logout` limpa o cookie de sessão e retorna imediatamente ao Modo Demo.

---

## 6. Execução e Variáveis de Ambiente

### 6.1. Pré-requisitos
- Docker + Docker Compose v2+ (ou Python 3.12 + Node.js 20+ para execução local sem container).

### 6.2. Configuração de Variáveis
Copie o template de ambiente antes de subir os serviços:

```bash
cp .env.example .env
```

Principais variáveis documentadas em `.env.example`:
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT`, `DATABASE_URL`
- `JWT_SECRET_KEY`, `JWT_EXPIRE_MINUTES`, `COOKIE_SECURE`, `CREDENTIALS_ENCRYPTION_KEY`, `CREDENTIALS_KEY_VERSION`
- `ADMIN_EMAIL`, `ADMIN_PASSWORD`
- `AI_PROVIDER=mock`, `GEMINI_MODEL=gemini-2.5-flash`, `GEMINI_API_KEY=`
- `NEXT_PUBLIC_API_URL`, `LOG_LEVEL`, `LOG_FORMAT`

### 6.3. Subindo com Docker Compose

```bash
# Stack principal (PostgreSQL 16 + API + Worker + Frontend)
make up
# ou no Windows PowerShell:
.\scripts\dev.ps1 up

# Com stack opcional de observabilidade (Prometheus + Grafana)
make up-obs
# ou:
.\scripts\dev.ps1 up-obs

# Migrações e seed idempotente
make migrate
make seed
```

### 6.4. Nota de Segurança do Docker Compose e da Aplicação
- Todas as portas publicadas em `compose.yaml` (`5432`, `8000`, `3000`, `9090`, `3001`) fazem bind estritamente em **`127.0.0.1`** para evitar exposição acidental na rede local.
- **Nunca** reutilize os valores placeholder de `.env.example` fora de desenvolvimento local: gere chaves fortes para `JWT_SECRET_KEY`, `CREDENTIALS_ENCRYPTION_KEY` (32 bytes base64 para AES-256-GCM), `POSTGRES_PASSWORD` e `ADMIN_PASSWORD`, e habilite `COOKIE_SECURE=true` atrás de HTTPS em produção (`Settings` aplica fail-fast no startup em `APP_ENV=production`).
- **Criptografia em Repouso & Proteção Anti-SSRF (Slice 2)**: credenciais de fontes são cifradas com **AES-256-GCM** (`nonce` aleatório de 12 bytes + `AAD` vinculado a `source_id` e `key_version`, nunca reexibidas na API); conectores REST exigem HTTPS público, validam `ip.is_global` em todos os registros DNS (incluindo IPv4-mapped IPv6), fazem **IP pinning** com preservação de `Host` e TLS `SNI` contra DNS rebinding, limitam redirects a 3 hops revalidados e abortam streams acima de **5 MB**.
- Arquivos sensíveis (`.env`, `SPEC.md`, `guia_completo.md`) são bloqueados pelo `.gitignore` e verificados automaticamente na suíte de testes.
- Logs em formato JSON (`app/core/logging.py`) aplicam redação automática de campos sensíveis (`password`, `token`, `secret`, `api_key`, `credentials`, `credentials_encrypted`).

---

## 7. Motivação e Escolhas Arquiteturais (Trade-offs)

1. **Pandas + Pandera em vez de Polars**: prioriza previsibilidade de consumo de memória em containers de **512 MB RAM**, com validação declarativa linha a linha diretamente mapeável para `quality_reports` e `quarantine_records`.
2. **Fila PostgreSQL (`FOR UPDATE SKIP LOCKED`) em vez de Redis/Celery**: reduz a infraestrutura para um único serviço stateful (PostgreSQL 16) e garante consistência transacional entre criação do run e enfileiramento do job.
3. **Tabelas Gerenciadas com JSONB em vez de DDL Dinâmico**: evita `CREATE TABLE` em runtime, elimina risco de SQL injection estrutural e mantém migrações Alembic 100% determinísticas.
4. **SDK Oficial `google-genai` (`gemini-2.5-flash`) + Fallback `mock`**: evita bibliotecas depreciadas (`google-generativeai`) e abstrações pesadas, mantendo testes e Modo Demo 100% determinísticos sem custo de API.

Mais detalhes em [docs/architecture.md](docs/architecture.md).

---

## 8. Próximos Passos (Backlog Futuro)

- **Slice 3**: Worker consumindo `job_queue` com `FOR UPDATE SKIP LOCKED`, motor Pandas + Pandera gravando `dataset_raw_records` / `dataset_processed_records` / `quarantine_records`, CRUD/execução de pipelines e triagem/resolução de incidentes.
- **Slice 4**: Assistente IA conversacional via `google-genai` com contexto de logs/quarentena, `ai_audit_logs` e `rate_limit_windows`.
- **Slice 5**: Visualizações históricas (Recharts), testes E2E (Playwright) no CI e hardening de deploy em 512 MB RAM.

---

## 9. Evidências de Execução (Saídas Reais — Slice 2)

Saídas reais coletadas na validação local do Slice 2 (Python 3.12.10, PostgreSQL 16 via Docker Engine, Node.js, Next.js 15.5.29):

### Backend — Lint, Formatação, Tipagem e Suíte Completa (`backend/`)

```text
$ ruff check app tests
All checks passed!

$ ruff format --check app tests
50 files already formatted

$ mypy app
Success: no issues found in 39 source files

$ pytest -v
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-8.4.2, pluggy-1.7.0
collected 187 items
...
====================== 187 passed, 7 warnings in 51.33s =======================
```

### Banco de Dados Real — PostgreSQL 16 (Migrações `0001` → `0002`, Seed 2x e Integração)

```text
$ alembic upgrade head
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_initial_schema, Initial DataOps Hub Slice 1 schema (15 core tables).
INFO  [alembic.runtime.migration] Running upgrade 0001_initial_schema -> 0002_slice2_sources_crypto_csv, Slice 2 schema evolution: AES-256-GCM credentials, demo seed flag, test status, and persistent CSV bytes.

$ python -m app.services.seed_service   # 1ª execução
{"message": "Demo seed completed", "extra": {"seed_result": {"status": "ok", "created": {"users": 1, "data_sources": 3, "source_csv_uploads": 2, "pipelines": 3, "pipeline_runs": 15, "quality_reports": 15, "quarantine_records": 10, "run_logs": 30, "incidents": 4}}}}

$ python -m app.services.seed_service   # 2ª execução (idempotência confirmada)
{"message": "Demo seed completed", "extra": {"seed_result": {"status": "ok", "created": {"users": 0, "data_sources": 0, "source_csv_uploads": 0, "pipelines": 0, "pipeline_runs": 0, "quality_reports": 0, "quarantine_records": 0, "run_logs": 0, "incidents": 0}}}}

$ TEST_DATABASE_URL="postgresql+psycopg://dataops:...@127.0.0.1:5432/dataops_hub" pytest tests/integration -v
======================= 32 passed, 1 warning in 33.59s ========================
```

### Stack Completo Docker Compose (`db` + `api` + `worker` + `web`)

```text
$ GET http://127.0.0.1:8000/health
{"status":"ok","database":"ok","worker":"ok"}

$ GET http://127.0.0.1:8000/metrics
dataops_runs_total{status="FAILED"} 2
dataops_runs_total{status="PARTIAL_SUCCESS"} 3
dataops_runs_total{status="SUCCESS"} 10
dataops_open_incidents 2
dataops_queue_depth 0

$ GET http://127.0.0.1:8000/api/v1/sources
total=3 (orders-csv-source + orders_valid.csv, customers-rest-source, payments-ledger-source + orders_with_errors.csv)

$ GET http://127.0.0.1:3000         => HTTP 200
$ GET http://127.0.0.1:3000/sources => HTTP 200
```

### Frontend — ESLint, TypeScript e Build de Produção (`frontend/`)

```text
$ npm run lint
✔ No ESLint warnings or errors

$ npx tsc --noEmit
(exit code 0 — zero erros)

$ npm run build
   ▲ Next.js 15.5.29
 ✓ Compiled successfully in 4.5s
 ✓ Generating static pages (9/9)
Route (app)                                 Size  First Load JS
┌ ○ /                                    5.29 kB         119 kB
├ ○ /_not-found                            990 B         104 kB
├ ○ /assistant                             123 B         103 kB
├ ○ /incidents                           3.31 kB         114 kB
├ ○ /login                               3.52 kB         117 kB
├ ○ /pipelines                           3.28 kB         114 kB
└ ○ /sources                             9.43 kB         123 kB
```

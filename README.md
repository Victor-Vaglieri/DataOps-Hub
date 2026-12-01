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
| **Slice 1** | **Fundação, Auth/Demo, Seed Idempotente, SQL Analytics, Telemetria e Shell Web** | **Concluído (Ativo)** |
| **Slice 2** | Fontes de Dados (Upload CSV + Conector REST com proteção SSRF e credenciais cifradas) e CRUD de Pipelines | Planejado |
| **Slice 3** | Motor de Execução Assíncrona (`SKIP LOCKED` + Pandas + Pandera), Quarentena Dinâmica e Triagem de Incidentes | Planejado |
| **Slice 4** | Assistente IA Operacional (`google-genai` / `gemini-2.5-flash` + fallback `mock`, auditoria e rate limiting) | Planejado |
| **Slice 5** | Gráficos Históricos (Recharts), Suíte E2E (Playwright), Endurecimento 512 MB RAM e Deploy Final | Planejado |

---

## 3. Tecnologias e Ferramentas (Stack)

- **Backend & Qualidade de Dados**: Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, **Pandas + Pandera** (otimizado para containers de 512 MB RAM), `argon2-cffi`, `PyJWT`.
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
│   ├── alembic/versions/           # Migração 0001_initial_schema.py (15 tabelas)
│   ├── app/
│   │   ├── main.py                 # App factory create_app(), /health e /metrics
│   │   ├── core/                   # config.py, security.py (Argon2id + JWT), logging.py (JSON + redação)
│   │   ├── db/                     # base.py, session.py e models/ (15 tabelas portáveis PG/SQLite)
│   │   ├── schemas/                # Contratos Pydantic v2
│   │   ├── services/               # seed_service.py (idempotente) e analytics_service.py (SQL KPIs)
│   │   ├── api/v1/                 # auth, admin, analytics, pipelines, runs, incidents, deps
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
- `JWT_SECRET_KEY`, `JWT_EXPIRE_MINUTES`, `COOKIE_SECURE`, `CREDENTIALS_ENCRYPTION_KEY`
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
- **Nunca** reutilize os valores placeholder de `.env.example` fora de desenvolvimento local: gere chaves fortes para `JWT_SECRET_KEY`, `CREDENTIALS_ENCRYPTION_KEY`, `POSTGRES_PASSWORD` e `ADMIN_PASSWORD`, e habilite `COOKIE_SECURE=true` atrás de HTTPS em produção.
- Arquivos sensíveis (`.env`, `SPEC.md`, `guia_completo.md`) são bloqueados pelo `.gitignore` e verificados automaticamente na suíte de testes.
- Logs em formato JSON (`app/core/logging.py`) aplicam redação automática de campos sensíveis (`password`, `token`, `secret`, `api_key`, `credentials`).

---

## 7. Motivação e Escolhas Arquiteturais (Trade-offs)

1. **Pandas + Pandera em vez de Polars**: prioriza previsibilidade de consumo de memória em containers de **512 MB RAM**, com validação declarativa linha a linha diretamente mapeável para `quality_reports` e `quarantine_records`.
2. **Fila PostgreSQL (`FOR UPDATE SKIP LOCKED`) em vez de Redis/Celery**: reduz a infraestrutura para um único serviço stateful (PostgreSQL 16) e garante consistência transacional entre criação do run e enfileiramento do job.
3. **Tabelas Gerenciadas com JSONB em vez de DDL Dinâmico**: evita `CREATE TABLE` em runtime, elimina risco de SQL injection estrutural e mantém migrações Alembic 100% determinísticas.
4. **SDK Oficial `google-genai` (`gemini-2.5-flash`) + Fallback `mock`**: evita bibliotecas depreciadas (`google-generativeai`) e abstrações pesadas, mantendo testes e Modo Demo 100% determinísticos sem custo de API.

Mais detalhes em [docs/architecture.md](docs/architecture.md).

---

## 8. Próximos Passos (Backlog Futuro)

- **Slice 2**: Upload CSV com hash SHA-256 (`source_csv_uploads`), conector REST com proteção SSRF, criptografia Fernet de credenciais e CRUD de fontes/pipelines.
- **Slice 3**: Worker consumindo `job_queue` com `FOR UPDATE SKIP LOCKED`, motor Pandas + Pandera gravando `dataset_raw_records` / `dataset_processed_records` / `quarantine_records` e fluxo de resolução de incidentes.
- **Slice 4**: Assistente IA conversacional via `google-genai` com contexto de logs/quarentena, `ai_audit_logs` e `rate_limit_windows`.
- **Slice 5**: Visualizações históricas (Recharts), testes E2E (Playwright) no CI e hardening de deploy em 512 MB RAM.

---

## 9. Evidências de Execução (Saídas Reais)

Saídas reais coletadas na validação local do Slice 1 (Python 3.12.10, Node.js v24.20.0, Docker Compose v5.7.0):

### Backend — Lint, Formatação, Tipagem e Suíte de Testes (`backend/`)

```text
$ ruff check app tests
All checks passed!

$ ruff format --check app tests
40 files already formatted

$ mypy app
Success: no issues found in 34 source files

$ pytest -v
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-8.4.2, pluggy-1.7.0
collected 48 items
...
======================= 48 passed, 1 warning in 23.28s ========================
```

### Banco de Dados — Migração Alembic + Seed Idempotente

```text
$ alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_initial_schema, Initial DataOps Hub Slice 1 schema (15 core tables).

$ python -m app.services.seed_service
{"timestamp": "2026-12-01T16:43:35.606779+00:00", "level": "INFO", "logger": "__main__", "message": "Demo seed completed", "extra": {"seed_result": {"status": "ok", "created": {"users": 1, "data_sources": 3, "pipelines": 3, "pipeline_runs": 15, "quality_reports": 15, "quarantine_records": 10, "run_logs": 30, "incidents": 4}}}}
```

### Infraestrutura — Validação Docker Compose

```text
$ docker compose config --quiet
docker compose config: OK
```

### Frontend — ESLint, TypeScript e Build de Produção (`frontend/`)

```text
$ npm run lint
✔ No ESLint warnings or errors

$ npx tsc --noEmit
(exit code 0 — zero erros)

$ npm run build
   ▲ Next.js 15.5.29
 ✓ Compiled successfully in 4.4s
 ✓ Generating static pages (9/9)
Route (app)                                 Size  First Load JS
┌ ○ /                                    5.05 kB         119 kB
├ ○ /_not-found                            995 B         104 kB
├ ○ /assistant                             127 B         103 kB
├ ○ /incidents                           3.06 kB         113 kB
├ ○ /login                               3.26 kB         117 kB
├ ○ /pipelines                           3.03 kB         113 kB
└ ○ /sources                               127 B         103 kB
```

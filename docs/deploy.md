# Guia de Deploy em Produção — DataOps Hub

Este guia cobre o deploy completo do **DataOps Hub** na arquitetura gratuita **Supabase + Render (Free Tier com `EMBEDDED_WORKER=true`) + Vercel (Proxy Same-Origin)** respeitando **512 MB RAM** por container, bem como a opção de **VPS com Docker Compose** (API e Worker em processos separados), sempre com os guardrails *fail-fast* de produção (`APP_ENV=production`).

---

## 1. Arquitetura de Deploy Recomendada

O DataOps Hub opera com **apenas 1 serviço stateful** (PostgreSQL 16), dispensando Redis, RabbitMQ, Celery e object storage pago no MVP:

| Componente | Opção A — Cloud Free Tier (100% Gratuito) | Opção B — Cloud Starter / VPS (Docker Compose) | Orçamento de Memória |
| :--- | :--- | :--- | :--- |
| **PostgreSQL 16** | **Supabase** (Free Tier, TLS `sslmode=require`) | Serviço `db` (`postgres:16-alpine`) ou Neon/Supabase | Compartilhado / ~128 MB |
| **API FastAPI + Worker** | **Render Free Web Service** via `render.yaml` (`EMBEDDED_WORKER=true`, `--workers 1`) | Serviços separados: `api` + `worker` (`EMBEDDED_WORKER=false`) | **<= 512 MB RAM** |
| **Frontend Next.js** | **Vercel** (`Root Directory: frontend`, proxy *same-origin* via `API_PROXY_TARGET` + `NEXT_PUBLIC_USE_API_PROXY=true`) | Serviço `web` (`next start` standalone) | Serverless / ~128 MB |

### Por que `EMBEDDED_WORKER=true` no Render Free Tier?
- O **Render Free Tier** oferece apenas Web Services gratuitos (Background Workers são pagos).
- Quando `EMBEDDED_WORKER=true`, o `lifespan` do FastAPI inicia **uma thread daemon gerenciada** (`app/worker/runner.py`) dentro do único worker Uvicorn (`--workers 1`), executando `worker_heartbeats`, `enqueue_due_schedules` e `claim_next_job` + `execute_job` sem bloquear o event loop da API e encerrando imediatamente via `threading.Event` no shutdown.
- Em Docker Compose, VPS, CI ou planos pagos com Background Worker dedicado, mantenha o padrão `EMBEDDED_WORKER=false` para isolar CPU/memória entre API e Worker.

---

## 2. Checklist Obrigatório de Variáveis de Produção

Quando `APP_ENV=production`, a classe `Settings` (`backend/app/core/config.py`) executa validação **fail-fast** no startup e impede a subida se qualquer segredo placeholder ou configuração insegura for detectada.

### 2.1. Gerando Segredos Criptográficos Fortes

Execute localmente (ou no shell seguro de deploy) antes de preencher as variáveis no Render/VPS:

```bash
# 1. JWT_SECRET_KEY (>= 32 chars, alta entropia)
python -c "import secrets; print(secrets.token_urlsafe(48))"

# 2. CREDENTIALS_ENCRYPTION_KEY (exatamente 32 bytes em base64 para AES-256-GCM)
python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"

# 3. ADMIN_PASSWORD (>= 12 chars, >= 8 únicos, >= 3 classes de caracteres)
python -c "import secrets; print('Adm!' + secrets.token_urlsafe(18))"
```

### 2.2. Matriz Completa de Variáveis (`API` e `Worker`)

| Variável | Obrigatória em Prod? | Valor / Exemplo Seguro | Guardrail / Observação |
| :--- | :--- | :--- | :--- |
| `APP_ENV` | **Sim** | `production` | Ativa validação fail-fast de segredos e `COOKIE_SECURE`. |
| `DATABASE_URL` | **Sim** | `postgresql+psycopg://postgres.<ref>:<pass>@aws-0-<regiao>.pooler.supabase.com:5432/postgres?sslmode=require` | Obrigatório usar TLS (`sslmode=require`). Veja seção **3.1** sobre porta `5432` vs `6543`. |
| `DB_POOL_SIZE` | Opcional | `3` | Pool enxuto para respeitar limites do Supabase Free Tier e 512 MB RAM. |
| `DB_MAX_OVERFLOW` | Opcional | `5` | Conexões extras sob pico (`pool_size + max_overflow <= 8`). |
| `DB_POOL_RECYCLE_SECONDS` | Opcional | `300` | Recicla conexões ociosas antes do idle timeout do Supabase/PgBouncer (`pool_pre_ping=True`). |
| `DB_POOL_DISABLE_PREPARES` | Se PgBouncer Transaction | `false` (ou `true` na porta `6543`) | Desativa *prepared statements* do `psycopg` (`prepare_threshold=None`). Também ativado **automaticamente** quando a porta da `DATABASE_URL` é `6543`. |
| `EMBEDDED_WORKER` | Opcional | `true` (Render Free) / `false` (VPS/Docker) | `true` inicia a thread daemon do worker no `lifespan` da API; `false` exige processo `python -m app.worker.runner` separado. |
| `JWT_SECRET_KEY` | **Sim** | `<saída secrets.token_urlsafe(48)>` | Rejeita < 32 chars, placeholders, sequências ou entropia Shannon < 3.0 bits/char. |
| `JWT_EXPIRE_MINUTES` | Opcional | `60` | Duração da sessão Admin (cookie `HttpOnly` + Bearer). |
| `ADMIN_EMAIL` | **Sim** | `admin@seudominio.com` | E-mail do administrador semeado pelo `seed_service`. |
| `ADMIN_PASSWORD` | **Sim** | `<senha forte gerada>` | Rejeita < 12 chars, marcadores fracos (`admin123`, `password`), < 8 únicos ou < 3 classes. |
| `CREDENTIALS_ENCRYPTION_KEY` | **Sim** | `<32 bytes base64>` | Chave AES-256-GCM. Rejeita < 12 bytes únicos, entropia < 3.5 bits/byte ou sequências. |
| `CREDENTIALS_KEY_VERSION` | **Sim** | `1` | Incremente ao rotacionar chaves mantendo a anterior em `CREDENTIALS_PREVIOUS_KEYS_JSON`. |
| `CREDENTIALS_PREVIOUS_KEYS_JSON` | Rotação | `{"1":"<chave-antiga-b64>"}` | Permite decifrar credenciais antigas sem downtime durante rotação. |
| `COOKIE_SECURE` | **Sim** | `true` | **Obrigatório `true`** em `APP_ENV=production` (envio apenas sob HTTPS). |
| `CORS_ORIGINS` | **Sim** | `https://dataops-hub.vercel.app` | Lista separada por vírgula. Wildcard `*` é **estritamente bloqueado** (`allow_credentials=True`). |
| `AI_PROVIDER` | **Sim** | `mock` ou `gemini` | `mock` = 100% gratuito/determinístico; `gemini` = SDK oficial `google-genai`. |
| `GEMINI_MODEL` | **Sim** | `gemini-2.5-flash` | Configurável via ambiente (ex.: `gemini-2.5-flash-lite`, `gemini-2.5-pro`). |
| `GEMINI_API_KEY` | Se `AI_PROVIDER=gemini` | `<AIza...>` | Obrigatória apenas quando `AI_PROVIDER=gemini`. Nunca comite ou exponha no frontend. |
| `LOG_LEVEL` | Opcional | `INFO` | Logs JSON estruturados com redação automática de segredos. |
| `LOG_FORMAT` | Opcional | `json` | Formato estruturado pronto para Render Logs / Datadog / CloudWatch. |
| `WORKER_CHUNK_SIZE` | Opcional | `500` | Mantém pico de RAM controlado em containers de 512 MB. |
| `WORKER_LOAD_BATCH_SIZE` | Opcional | `200` | Tamanho dos lotes transacionais inseridos em JSONB. |
| `DEMO_TRIGGER_RATE_LIMIT_MAX_REQUESTS` | Opcional | `10` | Limite de disparos Demo por IP por janela (`rate_limit_windows`). |
| `DEMO_ASSISTANT_RATE_LIMIT_MAX_REQUESTS` | Opcional | `15` | Limite de consultas Demo ao Assistente IA por IP por janela. |

### 2.3. Variáveis do Frontend (`Vercel` ou `web`)

| Variável | Modo Proxy Same-Origin (Vercel + Render — **Recomendado**) | Modo Direto (Local / Mesmo Domínio-Raiz) | Observação |
| :--- | :--- | :--- | :--- |
| `API_PROXY_TARGET` | `https://dataops-hub-api.onrender.com` | *(vazio)* | Variável server-side lida em `frontend/next.config.ts` (`rewrites`). Aceita apenas `http://` ou `https://` sem credenciais na URL. |
| `NEXT_PUBLIC_USE_API_PROXY` | `true` | `false` | Quando `true`, `frontend/src/lib/api.ts` usa `API_BASE_URL = ""` (relativo *same-origin*) e `API_DOCS_URL = "/docs"`. |
| `NEXT_PUBLIC_API_URL` | *(não necessária quando proxy ativo)* | `http://127.0.0.1:8000` | Fallback usado quando `NEXT_PUBLIC_USE_API_PROXY !== "true"`. |

> **Como o Proxy Same-Origin resolve Cookies `HttpOnly; SameSite=Lax` entre Vercel e Render**:
> Sem proxy, o navegador considera `*.vercel.app` e `*.onrender.com` como *cross-site* (domínios distintos na Public Suffix List), bloqueando o envio do cookie de sessão `SameSite=Lax` em requisições `fetch`.
> Com `API_PROXY_TARGET=https://dataops-hub-api.onrender.com` e `NEXT_PUBLIC_USE_API_PROXY=true`, o Next.js na Vercel encaminha `/api/v1/:path*`, `/health`, `/docs` e `/openapi.json` no servidor de borda para o Render, tornando todas as chamadas do navegador **100% same-origin** — login Admin em `/login`, cookie `HttpOnly; Secure; SameSite=Lax`, exports e `/docs` funcionam sem qualquer relaxamento de segurança (`SameSite=None`).

---

## 3. Deploy Passo a Passo — Supabase + Render (Free Tier) + Vercel

### 3.1. Passo 1 — Banco PostgreSQL 16 no Supabase (Porta `5432` vs. Porta `6543`)

1. Crie um projeto no [Supabase](https://supabase.com) (PostgreSQL 16) e clique em **Connect**.
2. Converta o prefixo da URL para o driver `psycopg` v3 (`postgresql+psycopg://`) mantendo `?sslmode=require`.
3. Entenda a diferença crítica entre as portas do Supabase:

| Modo Supabase | Porta | Compatibilidade | Quando usar |
| :--- | :--- | :--- | :--- |
| **Direct / Session Pooler (IPv4)** | **`5432`** | **100% compatível** com Alembic DDL, transações longas, `FOR UPDATE SKIP LOCKED` e *prepared statements*. | **Recomendado** para `DATABASE_URL` no Render Free Tier (especialmente o **Session Pooler na porta `5432`**, que suporta IPv4 no Render). |
| **Transaction Pooler (PgBouncer)** | **`6543`** | **Não suporta** *prepared statements* de sessão nem advisory locks persistentes entre transações; exige `prepare_threshold=None`. | Use apenas para alto volume de conexões curtas na API. O backend detecta automaticamente a porta `6543` (ou `DB_POOL_DISABLE_PREPARES=true`) e injeta `connect_args={"prepare_threshold": None}` no `psycopg`. Para rodar `alembic upgrade head`, prefira sempre a porta `5432`. |

Exemplo recomendado (Supabase Session Pooler IPv4 — porta `5432`):

```text
postgresql+psycopg://postgres.<project-ref>:<SENHA_FORTE>@aws-0-<regiao>.pooler.supabase.com:5432/postgres?sslmode=require
```

Se precisar utilizar o Transaction Pooler na porta `6543`:

```text
DATABASE_URL=postgresql+psycopg://postgres.<project-ref>:<SENHA_FORTE>@aws-0-<regiao>.pooler.supabase.com:6543/postgres?sslmode=require
DB_POOL_DISABLE_PREPARES=true
```

### 3.2. Passo 2 — API FastAPI + Embedded Worker no Render Free Tier (`render.yaml`)

1. No [Render](https://render.com), clique em **New → Blueprint** (ou **New → Web Service** apontando para `backend/` com Docker) e conecte o repositório.
2. O arquivo [`render.yaml`](../render.yaml) na raiz já pré-configura:
   - `plan: free` (512 MB RAM)
   - `rootDir: backend` + `dockerfilePath: ./Dockerfile`
   - `dockerCommand`:
     ```sh
     python -m app.render_start
     ```
     *(Esse módulo Python executa `alembic upgrade head` e `python -m app.services.seed_service` — ambos estritamente idempotentes — e substitui o processo por `uvicorn app.main:app --host 0.0.0.0 --port <PORT> --workers 1` via `os.execvp`, mantendo o Uvicorn como PID 1 e evitando erro `127` de quoting de `sh -c` no Render.)*
   - `healthCheckPath: /health`
   - `APP_ENV=production`, `COOKIE_SECURE=true`, `EMBEDDED_WORKER=true`, `DB_POOL_SIZE=3`, `DB_MAX_OVERFLOW=5`, `DB_POOL_RECYCLE_SECONDS=300`
3. Preencha no painel do Render as variáveis marcadas com `sync: false`:
   - `DATABASE_URL` (porta `5432` do Supabase com `?sslmode=require`)
   - `JWT_SECRET_KEY` (gerado na seção 2.1)
   - `CREDENTIALS_ENCRYPTION_KEY` (gerado na seção 2.1)
   - `ADMIN_EMAIL` e `ADMIN_PASSWORD` (gerada na seção 2.1)
   - `CORS_ORIGINS` (ex.: `https://dataops-hub.vercel.app`)
   - `GEMINI_API_KEY` (opcional; necessária apenas se alterar `AI_PROVIDER=gemini`)
4. Após o deploy, confirme em `https://<seu-servico>.onrender.com/health`:
   ```json
   {"status": "ok", "database": "ok", "worker": "ok"}
   ```

> **Nota sobre cold start do Render Free Tier**: instâncias gratuitas entram em repouso após ~15 min sem requisições HTTP. Na primeira chamada após repouso, a subida leva ~30–50s (executando `alembic upgrade head` + `seed_service` idempotentes e reativando a thread do `EMBEDDED_WORKER`). Para agendamentos contínuos 24/7 sem repouso, utilize um plano Starter ou VPS com Worker dedicado (`EMBEDDED_WORKER=false`).

### 3.3. Passo 3 — Frontend Next.js na Vercel (Proxy Same-Origin)

1. Importe o repositório na [Vercel](https://vercel.com) configurando **Root Directory** = `frontend`.
2. Configure as variáveis de ambiente do projeto na Vercel:
   - `API_PROXY_TARGET=https://<seu-servico>.onrender.com` *(sem barra final)*
   - `NEXT_PUBLIC_USE_API_PROXY=true`
3. Faça o deploy e atualize `CORS_ORIGINS` no Render com a URL final da Vercel (ex.: `https://dataops-hub.vercel.app`).
4. Valide o fluxo completo em produção:
   - `https://<seu-app>.vercel.app/health` responde `{"status": "ok", "database": "ok", "worker": "ok"}` via proxy.
   - Dashboard `/` abre em **Modo Demo** já populado.
   - Disparo em `/pipelines` é processado pelo `EMBEDDED_WORKER` até `SUCCESS` / `PARTIAL_SUCCESS`.
   - Login Admin em `/login` grava cookie `HttpOnly; Secure; SameSite=Lax` no próprio domínio da Vercel e `/api/v1/auth/me` retorna `mode: "admin"`.
   - Consulta no `/assistant` retorna diagnóstico read-only e recusa mutações (`refusal: true`).

---

## 4. Deploy em VPS com Docker Compose (API + Worker Separados, 512 MB–1 GB RAM)

1. Provisione uma VPS Linux (Ubuntu 24.04) com Docker Engine + Compose v2 e proxy reverso HTTPS (Caddy ou Nginx + Certbot).
2. Clone o repositório e crie o `.env` de produção (nunca versionado):
   ```bash
   cp .env.example .env
   chmod 600 .env
   ```
3. Edite `.env` definindo `APP_ENV=production`, `COOKIE_SECURE=true`, `EMBEDDED_WORKER=false`, `CORS_ORIGINS=https://seu-dominio`, segredos gerados na seção 2.1 e `NEXT_PUBLIC_API_URL=https://api.seu-dominio` (ou `API_PROXY_TARGET` + `NEXT_PUBLIC_USE_API_PROXY=true`).
4. Suba os serviços (`compose.yaml` já mantém API e Worker separados e portas presas em `127.0.0.1`):
   ```bash
   docker compose up -d --build
   docker compose exec api alembic upgrade head
   docker compose exec api python -m app.services.seed_service
   ```
5. Opcionalmente habilite Prometheus + Grafana (acessíveis apenas via túnel SSH em `127.0.0.1:9090` / `127.0.0.1:3001`):
   ```bash
   docker compose --profile observability up -d
   ```

---

## 5. Checklist de Pós-Deploy & Observabilidade

- [ ] `GET /health` (no Render e via `/health` na Vercel) retorna HTTP `200` com `{"status": "ok", "database": "ok", "worker": "ok"}`.
- [ ] `GET /metrics` expõe `dataops_runs_total`, `dataops_open_incidents`, `dataops_queue_depth`, `dataops_rows_loaded_total`, `dataops_rows_quarantined_total`, `dataops_run_duration_seconds_*` e `dataops_ai_requests_total`.
- [ ] Login Admin em `/login` grava cookie `HttpOnly; Secure; SameSite=Lax` e `GET /api/v1/auth/me` retorna `mode: "admin"`.
- [ ] `POST /api/v1/assistant/chat` em Modo Demo respeita rate limit (`429` + `Retry-After`), grava trilha sanitizada em `ai_audit_logs` e recusa comandos destrutivos (`refusal: true`).
- [ ] Backup automático do PostgreSQL 16 (Supabase/VPS) habilitado e chave `CREDENTIALS_ENCRYPTION_KEY` salva em cofre de segredos separado do banco.

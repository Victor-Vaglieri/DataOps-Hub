# Guia de Deploy em Produção — DataOps Hub

Este guia cobre o deploy completo do **DataOps Hub** em ambientes econômicos/gratuitos (**512 MB RAM** por container) e em **VPS com Docker Compose**, respeitando todos os guardrails de segurança de produção implementados no backend (`APP_ENV=production`).

---

## 1. Arquitetura de Deploy Recomendada (Free Tier / Baixo Custo)

O DataOps Hub foi projetado para rodar com **apenas 1 serviço stateful** (PostgreSQL 16), dispensando Redis, RabbitMQ, Celery e object storage pago no MVP:

| Componente | Opção A — Cloud Free/Starter | Opção B — VPS (Docker Compose) | Orçamento de Memória |
| :--- | :--- | :--- | :--- |
| **PostgreSQL 16** | Neon / Supabase / Render Postgres | Serviço `db` (`postgres:16-alpine`) | Compartilhado / ~128 MB |
| **API FastAPI** | Render Web Service / Fly.io | Serviço `api` (`uvicorn --workers 1`) | **<= 512 MB RAM** |
| **Worker Assíncrono** | Render Background Worker / Fly.io | Serviço `worker` (`python -m app.worker.runner`) | **<= 512 MB RAM** |
| **Frontend Next.js** | Vercel (Root Directory: `frontend`) | Serviço `web` (`next start` standalone) | Serverless / ~128 MB |

---

## 2. Checklist Obrigatório de Variáveis de Produção

Quando `APP_ENV=production`, a classe `Settings` (`backend/app/core/config.py`) executa validação **fail-fast** no startup e impede a subida se qualquer segredo placeholder ou configuração insegura for detectada.

### 2.1. Gerando Segredos Criptográficos Fortes

Execute localmente (ou no shell seguro de deploy) antes de configurar os secrets do provedor:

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
| `DATABASE_URL` | **Sim** | `postgresql+psycopg://user:pass@host:5432/dataops_hub?sslmode=require` | Obrigatório usar TLS (`sslmode=require`) em bancos gerenciados (Neon/Supabase/Render). |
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
| `LOG_FORMAT` | Opcional | `json` | Formato estruturado pronto para CloudWatch/Datadog/Render Logs. |
| `WORKER_CHUNK_SIZE` | Opcional | `500` | Mantém pico de RAM controlado em containers de 512 MB. |
| `WORKER_LOAD_BATCH_SIZE` | Opcional | `200` | Tamanho dos lotes transacionais inseridos em JSONB. |
| `DEMO_TRIGGER_RATE_LIMIT_MAX_REQUESTS` | Opcional | `10` | Limite de disparos Demo por IP por janela (`rate_limit_windows`). |
| `DEMO_ASSISTANT_RATE_LIMIT_MAX_REQUESTS` | Opcional | `15` | Limite de consultas Demo ao Assistente IA por IP por janela. |

### 2.3. Variáveis do Frontend (`Vercel` ou `web`)

| Variável | Exemplo | Observação |
| :--- | :--- | :--- |
| `NEXT_PUBLIC_API_URL` | `https://dataops-hub-api.onrender.com` | URL pública HTTPS da API FastAPI (sem barra final). |

> **Importante sobre Cookies Cross-Site (Vercel + Render)**:
> O cookie `HttpOnly` usa `SameSite=Lax`. Para manter cookies funcionando nativamente em produção sem fricção de *third-party cookies*, recomenda-se publicar frontend e API sob o mesmo domínio-raiz (ex.: `app.seudominio.com` e `api.seudominio.com`) ou configurar `rewrites` no `next.config.ts` encaminhando `/api/v1/*` para a API.

---

## 3. Deploy Passo a Passo — Cloud Free/Starter (Neon + Render/Fly + Vercel)

### Passo 1 — Banco PostgreSQL 16 (Neon ou Supabase)
1. Crie um projeto PostgreSQL 16 no [Neon](https://neon.tech) ou [Supabase](https://supabase.com).
2. Copie a connection string convertendo o prefixo para o driver `psycopg` v3:
   ```text
   postgresql+psycopg://<user>:<password>@<host>/<db>?sslmode=require
   ```

### Passo 2 — API FastAPI (Render ou Fly.io — 512 MB RAM)
1. Crie um Web Service apontando para o diretório `backend/` (Dockerfile ou Python 3.12).
2. **Start Command** (1 worker Uvicorn para respeitar 512 MB RAM):
   ```bash
   alembic upgrade head && python -m app.services.seed_service && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1
   ```
   *(Tanto `alembic upgrade head` quanto `seed_service` são estritamente idempotentes.)*
3. Configure **Health Check Path**: `/health`.
4. Preencha todas as variáveis obrigatórias da seção 2.2 (incluindo `CORS_ORIGINS` com a URL da Vercel).

### Passo 3 — Worker Assíncrono (Render Background Worker ou Fly.io Machine)
1. Crie um serviço de background usando o mesmo diretório `backend/` e as mesmas variáveis de ambiente da API.
2. **Start Command**:
   ```bash
   python -m app.worker.runner
   ```
3. Verifique em `GET /health` que `"database": "ok"` e `"worker": "ok"` (heartbeat ativo em `worker_heartbeats`).

### Passo 4 — Frontend Next.js (Vercel)
1. Importe o repositório na [Vercel](https://vercel.com) configurando **Root Directory** = `frontend`.
2. Defina `NEXT_PUBLIC_API_URL` apontando para a URL HTTPS da API.
3. Faça o deploy e valide o fluxo completo:
   - Dashboard `/` abrindo em **Modo Demo** já populado.
   - Disparo em `/pipelines` processado pelo Worker até `SUCCESS` / `PARTIAL_SUCCESS`.
   - Consulta no `/assistant` retornando diagnóstico read-only e recusando mutações.

---

## 4. Deploy em VPS com Docker Compose (512 MB–1 GB RAM)

1. Provisione uma VPS Linux (Ubuntu 24.04) com Docker Engine + Compose v2 e proxy reverso HTTPS (Caddy ou Nginx + Certbot).
2. Clone o repositório e crie o `.env` de produção (nunca versionado):
   ```bash
   cp .env.example .env
   chmod 600 .env
   ```
3. Edite `.env` definindo `APP_ENV=production`, `COOKIE_SECURE=true`, `CORS_ORIGINS=https://seu-dominio`, segredos gerados na seção 2.1 e `NEXT_PUBLIC_API_URL=https://api.seu-dominio`.
4. Suba os serviços com limites de memória explícitos (ou usando `compose.yaml` com proxy reverso apontando para `127.0.0.1:3000` e `127.0.0.1:8000`):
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

- [ ] `GET /health` retorna HTTP `200` com `{"status": "ok", "database": "ok", "worker": "ok"}`.
- [ ] `GET /metrics` expõe `dataops_runs_total`, `dataops_open_incidents`, `dataops_queue_depth`, `dataops_rows_loaded_total`, `dataops_rows_quarantined_total`, `dataops_run_duration_seconds_*` e `dataops_ai_requests_total`.
- [ ] Login Admin em `/login` grava cookie `HttpOnly; Secure; SameSite=Lax` e `GET /api/v1/auth/me` retorna `mode: "admin"`.
- [ ] `POST /api/v1/assistant/chat` em Modo Demo respeita rate limit (`429` + `Retry-After`), grava trilha sanitizada em `ai_audit_logs` e recusa comandos destrutivos (`refusal: true`).
- [ ] Backup automático do PostgreSQL 16 habilitado e chave `CREDENTIALS_ENCRYPTION_KEY` salva em cofre de segredos separado do banco.

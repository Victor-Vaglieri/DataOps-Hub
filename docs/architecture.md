# Arquitetura — DataOps Hub

## 1. Visão Arquitetural

O **DataOps Hub** é um monorepo full-stack composto por:

- **Frontend (`frontend/`)**: Next.js (App Router) + TypeScript + Tailwind CSS + componentes estilo shadcn/ui + Lucide Icons (e Recharts para séries históricas nos próximos slices). Opera em **Modo Demo** público (somente leitura + disparo controlado de pipelines Demo Seed) e **Modo Admin** autenticado.
- **API (`backend/app/`)**: FastAPI + Pydantic v2 + SQLAlchemy 2 + Alembic, responsável por autenticação (Argon2id + JWT HS256 em cookie `HttpOnly` e Bearer), gestão de fontes CSV/REST com criptografia **AES-256-GCM** e proteção **anti-SSRF**, CRUD/trigger de pipelines com rate limiting stateless em PostgreSQL, consultas de amostras processadas, SQL analytics e telemetria (`/health` e `/metrics`).
- **Worker (`backend/app/worker/`)**: processo assíncrono desacoplado que publica heartbeats em `worker_heartbeats`, enfileira agendamentos vencidos (`scheduler.py`), consome a fila PostgreSQL (`job_queue`) via `SELECT ... FOR UPDATE SKIP LOCKED` com recuperação de *stale leases* e backoff exponencial (`queue.py`) e executa pipelines em chunks com **Pandas + Pandera** e carga idempotente (`executor.py`).
- **Persistência (`PostgreSQL 16`)**: banco único relacional + JSONB, eliminando a necessidade de broker separado (Redis/RabbitMQ) ou catálogo externo.

## 2. Diagrama de Componentes

```mermaid
flowchart LR
    User[Usuário / Navegador] --> Web[Next.js App Router :3000]
    Web -->|REST + Cookie HttpOnly| API[FastAPI API :8000]
    API -->|SQLAlchemy 2| PG[(PostgreSQL 16)]
    Worker[Python Worker] -->|Heartbeat + SKIP LOCKED + Scheduler| PG
    Worker -->|Pandas + Pandera Chunks -> JSONB| PG
    API -.->|Slice 4: google-genai / Mock| Gemini[Gemini 2.5 Flash]
    Prom[Prometheus :9090] -->|Scrape /metrics| API
    Grafana[Grafana :3001] --> Prom
```

## 3. Decisões Arquiteturais Fechadas (Trade-offs)

### 3.1. Pandas + Pandera para containers de 512 MB RAM
- **Decisão**: adotar **Pandas + Pandera** no motor de transformação e data quality (Slice 3), descartando Polars.
- **Motivo**: em ambientes de deploy gratuito/econômico com teto de **512 MB RAM** (ex.: Render Free/Starter), Pandas com leitura em chunks e tipagem controlada oferece footprint previsível, ecossistema maduro com Pandera para validação declarativa linha a linha e geração direta de registros de quarentena.

### 3.2. Fila de Jobs em PostgreSQL (`FOR UPDATE SKIP LOCKED` + Índice Parcial)
- **Decisão**: usar a tabela `job_queue` no próprio PostgreSQL com `SELECT ... FOR UPDATE SKIP LOCKED` em vez de Redis + Celery/RQ, indexada pelo índice parcial `idx_job_queue_claim` em `(priority DESC, available_at ASC) WHERE status = 'QUEUED'`.
- **Motivo**: reduz custo operacional e superfície de falha para 1 banco de dados, garante atomicidade transacional entre criação de `pipeline_runs` e enfileiramento do job (outbox natural), mantém o índice de claim compacto (indexando apenas jobs realmente enfileirados) e simplifica backup e observabilidade.

### 3.3. Tabelas Gerenciadas com JSONB (Sem DDL Dinâmico)
- **Decisão**: armazenar registros ingeridos em `dataset_raw_records` e `dataset_processed_records` com colunas `JSONB` (e `JSON` portável em SQLite nos testes locais), evitando `CREATE TABLE` dinâmico por pipeline.
- **Motivo**: elimina riscos de SQL injection em DDL dinâmico, previne proliferação de tabelas órfãs, mantém migrações Alembic estritamente determinísticas e preserva capacidade de indexação e consulta no PostgreSQL 16.

### 3.4. SDK Oficial `google-genai` com `gemini-2.5-flash` e Fallback `mock`
- **Decisão**: usar o SDK oficial `google-genai` apontando para `gemini-2.5-flash` por padrão, mantendo `AI_PROVIDER=mock` como default seguro para desenvolvimento, CI e Modo Demo sem chaves externas.
- **Motivo**: evita dependências depreciadas (`google-generativeai`) e abstrações pesadas (`langchain`), garantindo execução 100% determinística em testes e custo zero fora de demonstrações com chave real.

### 3.5. Segurança: Argon2id, JWT HS256 Fixo, Suporte Dual Cookie HttpOnly + Bearer e Guardrails de Produção
- Senhas hasheadas exclusivamente com **Argon2id** (`argon2-cffi`).
- Sessões Admin emitidas via **JWT com algoritmo fixo `HS256`** (`JWT_ALGORITHM = "HS256"` em `app/core/security.py`, não configurável dinamicamente, rejeitando `none`, `HS384` e outros algoritmos) e claim obrigatório `exp`.
- **Trade-off de transporte dual (`HttpOnly` cookie + `Bearer`)**: `POST /api/v1/auth/login` grava o token em cookie `HttpOnly` (`SameSite=Lax`) para o navegador e também retorna `access_token` no JSON para compatibilidade direta com Swagger `/docs`, scripts operacionais e clientes HTTP. Para mitigar exposição em cache ou XSS no browser:
  - O frontend Next.js **nunca** lê nem armazena `access_token` em `localStorage`, `sessionStorage` ou estado JS, operando exclusivamente via cookie `HttpOnly` (`credentials: "include"`).
  - As rotas `/api/v1/auth/login`, `/api/v1/auth/me` e `/api/v1/auth/logout` emitem `Cache-Control: no-store` e `Pragma: no-cache`.
- **Guardrails de startup**: `cors_origins` proíbe wildcard `*` (incompatível com `allow_credentials=True`), e quando `APP_ENV=production`, `Settings` falha no startup caso `JWT_SECRET_KEY` (< 32 chars ou placeholder), `ADMIN_PASSWORD` (fraca/placeholder), `CREDENTIALS_ENCRYPTION_KEY` (ausente, inválida ou placeholder) ou `COOKIE_SECURE=false` sejam detectados.
- Visitantes não autenticados operam em **Modo Demo** somente leitura sobre dados determinísticos gerados pelo `seed_service`, enquanto endpoints mutáveis (como `POST /api/v1/admin/seed` e escrita em `/api/v1/sources`) exigem autenticação Admin (`401` se ausente/inválido, `403` para não-admin).

### 3.6. Slice 2: Criptografia AES-256-GCM em Repouso, Anti-SSRF e Persistência Stateless de CSV
- **Criptografia autenticada de credenciais (`app/core/encryption.py`)**:
  - Usa **AES-256-GCM** (`cryptography.hazmat.primitives.ciphers.aead.AESGCM`) com chave de 32 bytes em base64 (`CREDENTIALS_ENCRYPTION_KEY`), versionamento explícito (`CREDENTIALS_KEY_VERSION`) e keyring opcional para rotação sem downtime (`CREDENTIALS_PREVIOUS_KEYS_JSON`).
  - Cada gravação gera um **nonce aleatório de 12 bytes** (`os.urandom(12)`) e vincula **AAD** (`dataops-hub:data_source:{source_id}:v{key_version}`), impedindo *ciphertext replay* entre fontes diferentes ou downgrade de versão.
  - O formato binário armazenado em `data_sources.credentials_encrypted` (`BYTEA`) é `[12B nonce][ciphertext][16B GCM tag]`. A API **nunca** devolve segredos nem blobs criptografados — expõe apenas `has_credentials: bool`, `credential_keys: list[str]` e `credentials_key_version`.
  - O `JsonFormatter` (`app/core/logging.py`) aplica redação estrita para `credentials`, `credentials_encrypted`, `api_key`, `authorization` e tokens `Bearer`/`Basic`.
- **Proteção Anti-SSRF (`app/core/ssrf.py`)**:
  - `validate_rest_url`: exige HTTPS por padrão (`http://` apenas com `allow_http=True`), bloqueia `userinfo` na URL, restringe portas (`443` padrão), resolve DNS via `socket.getaddrinfo` e exige `ip.is_global` (desembrulhando IPv4-mapped IPv6 `::ffff:...` e bloqueando loopback, RFC1918, link-local/metadata `169.254.169.254`, CGNAT `100.64.0.0/10`, `0.0.0.0`, multicast e reservados) para **todos** os IPs retornados.
  - `safe_fetch_rest`: previne **DNS rebinding** conectando diretamente no IP validado com `Host` preservado e `extensions={"sni_hostname": hostname}` para TLS SNI; previne **redirect bypass** com `follow_redirects=False` e loop manual de no máximo 3 hops revalidando SSRF a cada destino (e removendo cabeçalhos sensíveis em redirects *cross-origin*); aplica timeouts rígidos (`connect=5s`, `read=15s`), streaming com abort imediato acima de **5 MB** e allowlist estrita de `Content-Type` (`application/json`, `text/csv`).
- **Persistência Stateless de CSV no PostgreSQL (`source_csv_uploads`)**:
  - Arquivos CSV (até **2 MB**, UTF-8 válido e parseáveis) são gravados em `source_csv_uploads.content_bytes` (`BYTEA`) junto com `content_sha256`, `size_bytes`, `row_count` e `is_active` (com índice parcial único `uq_source_csv_uploads_one_active` garantindo no máximo 1 upload ativo por fonte).
  - Evita dependência de disco efêmero de container ou bucket S3 pago em deploys econômicos (512 MB RAM), garantindo que API e Worker compartilhem exatamente a mesma versão ativa do CSV de forma transacional.

```mermaid
flowchart TD
    Admin[Admin UI / API] -->|POST/PATCH /api/v1/sources| Val[validate_rest_url: HTTPS + Port + DNS is_global]
    Val -->|OK| Enc[AES-256-GCM + Nonce 12B + AAD=source_id]
    Enc -->|BYTEA + credential_keys| PG[(PostgreSQL 16)]
    Admin -->|POST /sources/:id/test| Dec[Decrypt in memory only]
    Dec --> Fetch[safe_fetch_rest: IP Pinning + SNI + Max 3 Hops + 5MB Stream Cap]
    Fetch -->|JSON / CSV| Diag[Sanitized Schema Diagnostic]
```

### 3.7. Slice 3: Motor Pandas + Pandera em Chunks, Fila `SKIP LOCKED`, Retries Idempotentes e Scheduler
- **Motor Chunked para 512 MB RAM (`app/engine/`)**:
  - `connectors.py`: `extract_csv_chunks` lê `source_csv_uploads.content_bytes` em chunks (`chunksize=500` padrão) preservando índice 1-based `row_number`; `extract_rest_chunks` descriptografa credenciais apenas em memória, chama `safe_fetch_rest` (anti-SSRF) e fatia respostas JSON (array ou envelopes `items`/`data`/`results`/`records`) ou CSV em chunks com `row_number` 1-based.
  - `transformer.py`: `transform_dataframe` aplica `rename`, `trim`, `cast` (`int`/`float`/`str`/`bool`/`date`/`datetime`), filtros determinísticos e validação de contrato via **Pandera** (`DataFrameSchema` a partir de `expected_schema_json`), preservando o índice `row_number`; `compute_record_key` gera chave SHA-256 determinística; `serialize_jsonb_payload` converte `NaN`/`NaT`/`pd.NA`/`Inf` em `None` e datas/datetimes em ISO-8601 estrito.
  - `loader.py`: `load_run_records` persiste `dataset_raw_records` e `dataset_processed_records` em batches transacionais sem commit interno. No primeiro chunk (`clear_existing=True`), remove previamente quaisquer linhas antigas do mesmo `pipeline_run_id` na mesma transação — garantindo **zero duplicatas em retries** mesmo após falha parcial anterior.
- **Fila PostgreSQL `SKIP LOCKED`, Stale Lease Recovery e Backoff (`app/worker/queue.py`)**:
  - `claim_next_job` seleciona 1 job elegível (`status = 'QUEUED' AND available_at <= now` OU `status = 'LEASED' AND leased_until < now`) ordenado por `priority DESC, available_at ASC, created_at ASC` usando `WITH FOR UPDATE SKIP LOCKED`, atribui `leased_by`/`leased_until` e incrementa `attempts`. Dois workers concorrentes jamais capturam o mesmo `job_id`.
  - `fail_or_retry_job` diferencia falhas transitórias (timeouts/rede/`5xx`/DB transiente) de permanentes (SSRF, Pandera `SchemaError`, erro de credencial/configuração): falhas transitórias com `attempts < max_attempts` voltam para `QUEUED` com backoff exponencial (`5s`, `10s`, `20s`...) e `pipeline_runs.status = 'PENDING'`; falhas permanentes ou tentativas esgotadas marcam `job.status = 'DEAD'` e `pipeline_runs.status = 'FAILED'`.
- **Scheduler Determinístico (`app/worker/scheduler.py`)**:
  - Suporta `manual`, `interval` (`30s`, `15m`, `1h`, `1d`) e `cron` 5 campos via `croniter`.
  - `enqueue_due_schedules` bloqueia pipelines ativos vencidos (`next_run_at <= now`) com `FOR UPDATE SKIP LOCKED`, gera `idempotency_key` determinístico por slot (`schedule:{pipeline_id}:{slot_utc}`) para impedir duplicação mesmo em reexecuções, enfileira `PipelineRun` + `JobQueue` e avança `next_run_at`.
- **Rate Limiting Stateless em PostgreSQL (`app/core/rate_limit.py`)**:
  - Upsert atômico (`INSERT ... ON CONFLICT (bucket_key) DO UPDATE ... RETURNING`) sobre `rate_limit_windows` sem depender de Redis, protegendo `POST /api/v1/pipelines/{id}/trigger` (retornando `429 Too Many Requests` + `Retry-After`).

```mermaid
flowchart TD
    Trigger["POST /api/v1/pipelines/:id/trigger (202)"] -->|Idempotency-Key + DB Rate Limit| Enq["Insert PipelineRun(PENDING) + JobQueue(QUEUED)"]
    Sched["Worker Scheduler (enqueue_due_schedules)"] -->|Slot idempotency_key + next_run_at| Enq
    Enq --> PG[(PostgreSQL 16)]
    PG -->|SELECT ... FOR UPDATE SKIP LOCKED| Claim["Worker claim_next_job (LEASED + attempts++)"]
    Claim --> Exec["execute_job: Extract Chunks -> Pandas+Pandera -> Idempotent JSONB Load"]
    Exec -->|OK| Done["Job COMPLETED + Run SUCCESS + RunLog"]
    Exec -->|Transient & attempts < max| Retry["Job QUEUED + Exponential Backoff"]
    Exec -->|Permanent or Exhausted| Dead["Job DEAD + Run FAILED + Error RunLog"]
```

## 4. Modelo de Dados (15 Tabelas — Migrações `0001`, `0002` e `0003_slice3_pipelines_queue`)

1. `users`: contas administrativas e papéis.
2. `data_sources`: fontes de dados configuradas (`csv`, `rest`), `credentials_encrypted` (`BYTEA` AES-256-GCM), `credentials_key_version`, `credential_keys_json`, `is_demo_seed`, `last_tested_at` e `last_test_status`.
3. `source_csv_uploads`: armazenamento persistente em `BYTEA` (`content_bytes`), hash `content_sha256`, `size_bytes`, `row_count`, `is_active` (índice parcial único por fonte) e `uploaded_at`.
4. `pipelines`: definição de pipelines, `target_dataset`, `expected_schema_json`, `transform_rules_json`, `quality_rules_json`, `schedule_type`, `schedule_expr`, `next_run_at` e `is_demo_seed`.
5. `pipeline_runs`: histórico de execuções (`PENDING`, `RUNNING`, `SUCCESS`, `PARTIAL_SUCCESS`, `FAILED`), `idempotency_key` único, `attempt`, `rows_extracted`, `rows_loaded`/`rows_processed` e `duration_ms`.
6. `job_queue`: fila transacional consumida pelo worker via `SKIP LOCKED`, com `leased_by`, `leased_until`, `last_error`, índice parcial `idx_job_queue_claim` (`QUEUED`) e `idx_job_queue_stale_lease` (`LEASED`).
7. `dataset_raw_records`: payload bruto ingerido em JSONB.
8. `dataset_processed_records`: payload validado e transformado em JSONB.
9. `quality_reports`: sumário de regras avaliadas e score de qualidade por execução.
10. `quarantine_records`: registros rejeitados pela validação com motivo estruturado.
11. `run_logs`: trilha estruturada de logs por execução.
12. `incidents`: incidentes operacionais (`open`, `resolved`) com severidade e causa raiz.
13. `worker_heartbeats`: registro periódico de vitalidade do worker (consumido por `/health`).
14. `ai_audit_logs`: auditoria de prompts, respostas e provedor do Assistente IA (Slice 4).
15. `rate_limit_windows`: controle persistente de janelas de rate limiting.

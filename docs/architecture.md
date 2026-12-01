# Arquitetura — DataOps Hub

## 1. Visão Arquitetural

O **DataOps Hub** é um monorepo full-stack composto por:

- **Frontend (`frontend/`)**: Next.js (App Router) + TypeScript + Tailwind CSS + componentes estilo shadcn/ui + Lucide Icons (e Recharts para séries históricas nos próximos slices). Opera em **Modo Demo** público (somente leitura) e **Modo Admin** autenticado.
- **API (`backend/app/`)**: FastAPI + Pydantic v2 + SQLAlchemy 2 + Alembic, responsável por autenticação (Argon2id + JWT HS256 em cookie `HttpOnly` e Bearer), gestão de fontes CSV/REST com criptografia **AES-256-GCM** e proteção **anti-SSRF**, consultas analíticas em SQL, telemetria (`/health` e `/metrics`) e futura orquestração de pipelines e assistente IA.
- **Worker (`backend/app/worker/runner.py`)**: processo assíncrono desacoplado que mantém batimento de vida em `worker_heartbeats` (Slice 1) e consumirá a fila PostgreSQL (`job_queue`) via `SELECT ... FOR UPDATE SKIP LOCKED` para executar pipelines de ingestão e qualidade (Slice 3).
- **Persistência (`PostgreSQL 16`)**: banco único relacional + JSONB, eliminando a necessidade de broker separado (Redis/RabbitMQ) ou catálogo externo.

## 2. Diagrama de Componentes

```mermaid
flowchart LR
    User[Usuário / Navegador] --> Web[Next.js App Router :3000]
    Web -->|REST + Cookie HttpOnly| API[FastAPI API :8000]
    API -->|SQLAlchemy 2| PG[(PostgreSQL 16)]
    Worker[Python Worker] -->|Heartbeat + SKIP LOCKED| PG
    Worker -.->|Slice 3: Pandas + Pandera| PG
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

## 4. Modelo de Dados (15 Tabelas — Migrações `0001_initial_schema` e `0002_slice2_sources_crypto_csv`)

1. `users`: contas administrativas e papéis.
2. `data_sources`: fontes de dados configuradas (`csv`, `rest`), `credentials_encrypted` (`BYTEA` AES-256-GCM), `credentials_key_version`, `credential_keys_json`, `is_demo_seed`, `last_tested_at` e `last_test_status`.
3. `source_csv_uploads`: armazenamento persistente em `BYTEA` (`content_bytes`), hash `content_sha256`, `size_bytes`, `row_count`, `is_active` (índice parcial único por fonte) e `uploaded_at`.
4. `pipelines`: definição de pipelines, origem e contrato de qualidade.
5. `pipeline_runs`: histórico de execuções (`QUEUED`, `RUNNING`, `SUCCESS`, `PARTIAL_SUCCESS`, `FAILED`), métricas de duração e contagens.
6. `job_queue`: fila transacional consumida pelo worker via `SKIP LOCKED`.
7. `dataset_raw_records`: payload bruto ingerido em JSONB.
8. `dataset_processed_records`: payload validado e transformado em JSONB.
9. `quality_reports`: sumário de regras avaliadas e score de qualidade por execução.
10. `quarantine_records`: registros rejeitados pela validação com motivo estruturado.
11. `run_logs`: trilha estruturada de logs por execução.
12. `incidents`: incidentes operacionais (`open`, `resolved`) com severidade e causa raiz.
13. `worker_heartbeats`: registro periódico de vitalidade do worker (consumido por `/health`).
14. `ai_audit_logs`: auditoria de prompts, respostas e provedor do Assistente IA (Slice 4).
15. `rate_limit_windows`: controle persistente de janelas de rate limiting.

# GTM Payments API

API REST de pagamentos para plataforma de produtos digitais e pedidos, desenvolvida em **Python 3.12** e **FastAPI**, com persistência em **PostgreSQL 16**, autenticação **JWT (HS256)** com hash **Argon2id**, máquina de estados persistente, idempotência por usuário, webhooks autenticados via **HMAC-SHA256** e integração desacoplada com o gateway de pagamentos **Juntos Se Faz**.

## Demo ao Vivo (Render + Supabase)

- **API Base:** [https://gtm-payments-api.onrender.com](https://gtm-payments-api.onrender.com)
- **Swagger UI (interativo):** [https://gtm-payments-api.onrender.com/docs](https://gtm-payments-api.onrender.com/docs)
- **Health Check:** [https://gtm-payments-api.onrender.com/health](https://gtm-payments-api.onrender.com/health)

> **Nota:** A instância pública executa em `GATEWAY_MODE=mock` (sem dependência de token pago externo, mantendo paridade contratual com o gateway **Juntos Se Faz**) no **Render Free Tier + Supabase PostgreSQL 16** — a primeira requisição após inatividade pode levar ~30s para acordar o serviço. Para testar os endpoints protegidos, crie uma conta em `POST /api/v1/auth/register`, faça login em `POST /api/v1/auth/login` e clique em **Authorize** no Swagger UI.

---

## Sumário

- [Visão Geral](#visão-geral)
- [Arquitetura e Decisões Técnicas](#arquitetura-e-decisões-técnicas)
- [Tecnologias Utilizadas](#tecnologias-utilizadas)
- [Modelo de Dados](#modelo-de-dados)
- [Como Executar Localmente](#como-executar-localmente)
- [Autenticação JWT e Swagger UI](#autenticação-jwt-e-swagger-ui)
- [Endpoints e Exemplos `curl`](#endpoints-e-exemplos-curl)
- [Testes, Lint, Tipagem e Migrações](#testes-lint-tipagem-e-migrações)
- [Deploy em Produção](#deploy-em-produção)
- [Uso de Inteligência Artificial](#uso-de-inteligência-artificial)
- [Autor](#autor)

---

## Visão Geral

A **GTM Payments API** gerencia o ciclo de vida completo de pagamentos (`pix`, `card` e `boleto`) de uma plataforma de produtos digitais e pedidos, oferecendo:

- Isolamento estrito de dados por usuário autenticado (multi-tenant em nível de conta).
- Integração dual com o gateway **Juntos Se Faz** (`GATEWAY_MODE=staging` para chamadas HTTP reais ao ambiente de homologação e `GATEWAY_MODE=mock` para desenvolvimento/demonstração offline com paridade contratual).
- Trilha de auditoria imutável (`payment_events`) de todas as criações, sincronizações, ações manuais e notificações assíncronas.
- Recebimento seguro e idempotente de webhooks assinados (`webhook_events`).
- Observabilidade estruturada em JSON com redação automática de segredos e *health check* de banco de dados.

---

## Arquitetura e Decisões Técnicas

### Diagrama de Camadas

```text
┌────────────────────────────────────────────────────────────────────────────┐
│                              HTTP / FastAPI                                │
│  GET /health   |   /api/v1/auth/*   |   /api/v1/payments/*   |  /webhooks  │
└────────────────────────────────────┬───────────────────────────────────────┘
                                     │ Validação de entrada/saída (Pydantic v2)
                                     ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                         Camada de Serviços (app/services)                  │
│  auth_service  |  payment_service  |  state_machine  |  webhook_service    │
│  - Idempotency-Key por usuário       - Máquina de estados estrita          │
│  - Trilha de auditoria imutável      - Verificação HMAC-SHA256 + dedup     │
└───────────────────┬────────────────────────────────────┬───────────────────┘
                    │                                    │
                    ▼                                    ▼
┌──────────────────────────────────────┐  ┌──────────────────────────────────┐
│  Gateway Adapter (app/gateway)       │  │  Persistência (app/db)           │
│  Protocol: PaymentGatewayClient      │  │  SQLAlchemy 2 + psycopg v3       │
│  ├─ JuntosSeFazGatewayClient (HTTP)  │  │  Alembic Migrations              │
│  └─ MockJuntosSeFazGatewayClient     │  │  PostgreSQL 16 (Supabase/Docker) │
└──────────────────────────────────────┘  └──────────────────────────────────┘
```

### Principais Decisões Técnicas

1. **Cliente Dual sob Protocolo (`PaymentGatewayClient`):**
   - A camada de negócio depende apenas do protocolo `PaymentGatewayClient` (`app/gateway/base.py`), instanciado via fábrica (`app/gateway/factory.py`) conforme `GATEWAY_MODE`.
   - `GATEWAY_MODE=staging` usa `JuntosSeFazGatewayClient` (`httpx.Client` com timeout de 15s, validação estrita de `payment_id` contra *path traversal*, limite de payload de 32 KB, mapeamento granular de erros HTTP e sanitização de tokens em exceções).
   - `GATEWAY_MODE=mock` usa `MockJuntosSeFazGatewayClient` em memória (*thread-safe*), mantendo paridade contratual (prefixo `payments_`, geração de `pix_code` simulado, validação de 32 KB e máquina de estados).

2. **Máquina de Estados Persistente como Fonte de Verdade:**
   - Todos os pagamentos seguem os 6 estados canônicos: `pending`, `approved`, `declined`, `failed`, `cancelled` e `refunded`.
   - Matriz de transições permitidas (`app/services/state_machine.py`):
     - `pending` → `approved` | `declined` | `failed` | `cancelled`
     - `approved` → `refunded`
     - Estados terminais (`declined`, `failed`, `cancelled`, `refunded`) → nenhuma transição permitida.
   - Em ações de ciclo de vida (`/approve`, `/decline`, `/cancel`, `/refund`), a linha do pagamento é bloqueada com `SELECT ... FOR UPDATE` e a transição é validada **antes** de acionar o gateway externo. Transições inválidas retornam `409 Conflict` sem gerar chamadas indevidas ao provedor.
   - Em sincronizações (`GET /api/v1/payments/{payment_id}?sync=true`) e webhooks, apenas transições válidas para frente são aplicadas; estados regressivos ou fora de ordem são ignorados com segurança.

3. **Idempotência por Usuário (`Idempotency-Key`):**
   - `POST /api/v1/payments` aceita o header `Idempotency-Key` com unicidade garantida no banco pela constraint `uq_payments_user_idempotency_key (user_id, idempotency_key)`.
   - Reenvio com o mesmo payload canônico retorna `200 OK` com o header `X-Idempotency-Replayed: true` sem duplicar a cobrança no gateway.
   - Reutilização da mesma chave com payload divergente retorna `409 Conflict`.
   - Condições de corrida simultâneas são tratadas capturando `IntegrityError`, executando `rollback()` e reconciliando o registro vencedor.

4. **Webhooks Seguros (HMAC-SHA256, 32 KB e Deduplicação Atômica):**
   - `POST /api/v1/webhooks/payments` lê o corpo bruto em *streaming* com limite estrito de **32 KB** (`413 Content Too Large`) antes de validar JSON ou calcular HMAC.
   - A autenticidade é verificada via **HMAC-SHA256** sobre os bytes brutos exatos usando `WEBHOOK_SECRET`, header `X-Webhook-Signature` (aceitando `sha256=<hex>` ou `<hex>`) e comparação em tempo constante (`hmac.compare_digest`), com comportamento *fail-closed* caso o segredo ou a assinatura estejam ausentes/malformados.
   - A idempotência é garantida pela coluna única `webhook_events.external_event_id` (`event_id`): entregas repetidas retornam `200 OK` com `status: "duplicate"`, e eventos fora de ordem ou sem pagamento correspondente são auditados e retornam `status: "ignored"`.

5. **Logging JSON Estruturado com Redação Recursiva:**
   - `app/core/logging.py` formata logs em JSON (`LOG_FORMAT=json`) e aplica redação recursiva (`[REDACTED]`) sobre chaves sensíveis (`password`, `token`, `secret`, `authorization`, `api_key`, `signature`, `credential`, etc.) e padrões inline (`Bearer ...`, `chave=valor`), inclusive em mensagens de exceção.

6. **Validação *Fail-Fast* de Segredos em `staging`/`production`:**
   - Em `development`/`test`, `JWT_SECRET_KEY` e `WEBHOOK_SECRET` vazios recebem valores efêmeros gerados com `secrets.token_urlsafe`.
   - Em `staging`/`production`, `app/core/config.py` rejeita a inicialização caso `JWT_SECRET_KEY` ou `WEBHOOK_SECRET` tenham menos de 32 caracteres, menos de 10 caracteres únicos, entropia de Shannon inferior a 3.0 bits/caractere, placeholders ou padrões previsíveis, ou caso `JUNTOS_SE_FAZ_API_TOKEN` esteja vazio com `GATEWAY_MODE=staging`.

7. **Pool de Conexões Otimizado para PostgreSQL 16 / Supabase PgBouncer:**
   - `app/db/session.py` configura `pool_pre_ping=True`, `pool_recycle=1800`, `pool_size` e `max_overflow` enxutos, e desabilita automaticamente *prepared statements* (`prepare_threshold=None`) quando a porta da URL é `6543` (Supabase Transaction Pooler) ou quando `DB_POOL_DISABLE_PREPARES=true`.

---

## Tecnologias Utilizadas

| Camada | Tecnologia |
| :--- | :--- |
| Linguagem & Framework | **Python 3.12**, **FastAPI**, **Uvicorn** |
| Validação & Configuração | **Pydantic v2**, **pydantic-settings** |
| Banco de Dados & ORM | **PostgreSQL 16**, **SQLAlchemy 2**, **Alembic**, **psycopg v3** |
| Segurança & Autenticação | **PyJWT** (JWT HS256), **Argon2** (`argon2-cffi`, variante Argon2id), **HMAC-SHA256** |
| Cliente HTTP | **httpx** |
| Containers & Deploy | **Docker**, **Docker Compose**, **Render** (`render.yaml`), **Supabase** |
| Qualidade & Testes | **Pytest**, **respx**, **Ruff**, **Mypy**, **GitHub Actions** |

---

## Modelo de Dados

O schema gerenciado pelo Alembic (`alembic/versions/0001_initial_schema.py`) possui 4 tabelas relacionais com suporte nativo a `JSONB` no PostgreSQL (e fallback transparente para `JSON` em SQLite nos testes):

1. **`users`** — Contas autenticadas da API:
   - `id` (UUID PK), `email` (único, indexado, normalizado em lowercase), `full_name`, `password_hash` (Argon2id), `is_active`, `created_at`, `updated_at`.
2. **`payments`** — Transações de pagamento gerenciadas pela API:
   - `id` (UUID PK), `user_id` (FK `users.id`, `ON DELETE RESTRICT`), `idempotency_key`, `external_id` (único, indexado), `amount` (`Numeric(12, 2)`), `currency` (`BRL`), `payment_method` (`pix` | `card` | `boleto`), `status` (`pending` | `approved` | `declined` | `failed` | `cancelled` | `refunded`), `description`, `customer_name`, `customer_email`, `customer_document`, `gateway_mode`, `gateway_response` (`JSONB`), `created_at`, `updated_at`.
   - Constraint de idempotência: `UNIQUE (user_id, idempotency_key)` (`uq_payments_user_idempotency_key`).
3. **`payment_events`** — Trilha de auditoria imutável do ciclo de vida:
   - `id` (UUID PK), `payment_id` (FK `payments.id`, `ON DELETE CASCADE`), `event_type` (ex.: `payment.created`, `payment.approved`), `previous_status`, `new_status`, `payload` (`JSONB`), `created_at`.
4. **`webhook_events`** — Registro de entregas de webhooks para deduplicação e auditoria:
   - `id` (UUID PK), `provider` (`juntos_se_faz`), `external_event_id` (único, indexado), `event_type`, `payment_id` (FK `payments.id`, `ON DELETE SET NULL`), `signature_valid`, `processed`, `payload` (`JSONB`), `received_at`, `processed_at`.

---

## Como Executar Localmente

### 1. Configurar Variáveis de Ambiente

Copie o arquivo de modelo `.env.example` para `.env`:

```bash
cp .env.example .env
```

Edite o `.env` substituindo todos os placeholders `CHANGE_ME_*` por valores locais seguros (nunca versione `.env` nem use credenciais reais no repositório). Você pode gerar segredos aleatórios com:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

### 2. Executar com Docker Compose (Recomendado)

Com o `.env` configurado (note que no Docker Compose o host do banco para o container `api` é `db`, ou seja: `DATABASE_URL=postgresql+psycopg://payments:<SUA_SENHA_DB>@db:5432/payments`):

```bash
# Subir PostgreSQL 16 + API FastAPI
docker compose up --build -d

# Aplicar as migrações Alembic no banco
docker compose exec api alembic upgrade head

# Verificar saúde do serviço
curl -sS http://127.0.0.1:8000/health
```

Para encerrar os containers:

```bash
docker compose down
```

### 3. Executar Sem Docker (Ambiente Virtual Python 3.12)

```bash
# Criar e ativar o ambiente virtual
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows (PowerShell):
.\.venv\Scripts\Activate.ps1

# Instalar dependências da aplicação e de desenvolvimento
pip install -e ".[dev]"

# Aplicar migrações (funciona com PostgreSQL local ou SQLite, ex.: DATABASE_URL=sqlite:///./payments.db)
alembic upgrade head

# Iniciar o servidor de desenvolvimento com reload
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### 4. Alternar entre `GATEWAY_MODE=mock` e `GATEWAY_MODE=staging`

- **Modo Mock (padrão local, sem necessidade de token externo):**
  ```env
  GATEWAY_MODE=mock
  JUNTOS_SE_FAZ_API_TOKEN=
  ```
- **Modo Staging (integração HTTP real com o gateway Juntos Se Faz):**
  ```env
  GATEWAY_MODE=staging
  JUNTOS_SE_FAZ_BASE_URL=https://www.juntosefaz.com.br/gateway/api/v1
  JUNTOS_SE_FAZ_API_TOKEN=<SEU_TOKEN_JUNTOS_SE_FAZ>
  ```

---

## Autenticação JWT e Swagger UI

A documentação interativa OpenAPI está disponível em:

- **Swagger UI:** `http://127.0.0.1:8000/docs`
- **ReDoc:** `http://127.0.0.1:8000/redoc`

### Fluxo de Autenticação

1. Crie uma conta via `POST /api/v1/auth/register` (ou habilite o usuário demo local definindo `SEED_DEMO_USER=true`, `DEMO_USER_EMAIL` e `DEMO_USER_PASSWORD` no `.env`).
2. Autentique-se via `POST /api/v1/auth/login` para obter um token **JWT** (`access_token`, algoritmo `HS256`, validade configurável por `JWT_EXPIRE_MINUTES`).
3. No Swagger UI (`/docs`), clique em **Authorize**, informe o token no campo **HTTPBearer** (Bearer JWT) e execute normalmente os endpoints protegidos de **Authentication** e **Payments**.
4. Em chamadas HTTP diretas, envie o cabeçalho `Authorization: Bearer <ACCESS_TOKEN>`.

---

## Endpoints e Exemplos `curl`

### Tabela de Rotas

| Método | Rota | Autenticação | Descrição |
| :---: | :--- | :---: | :--- |
| `GET` | `/health` | Pública | Verifica status da API, conexão com o banco (`SELECT 1`) e `gateway_mode`. |
| `POST` | `/api/v1/auth/register` | Pública | Cadastra novo usuário com senha criptografada em Argon2id (`201 Created`). |
| `POST` | `/api/v1/auth/login` | Pública | Autentica credenciais e emite JWT Bearer (`Cache-Control: no-store`). |
| `GET` | `/api/v1/auth/me` | JWT Bearer | Retorna o perfil do usuário autenticado. |
| `POST` | `/api/v1/payments` | JWT Bearer | Cria pagamento no gateway. Suporta header `Idempotency-Key` (`201` novo / `200` replay). |
| `GET` | `/api/v1/payments` | JWT Bearer | Lista pagamentos do usuário com paginação (`page`, `page_size`) e filtros (`status`, `method`, `reference`, `created_from`, `created_to`). |
| `GET` | `/api/v1/payments/{payment_id}` | JWT Bearer | Consulta detalhes de um pagamento. Aceita `?sync=true` para reconciliar estado com o gateway. |
| `GET` | `/api/v1/payments/{payment_id}/events` | JWT Bearer | Retorna a trilha cronológica de eventos de auditoria do pagamento. |
| `POST` | `/api/v1/payments/{payment_id}/approve` | JWT Bearer | Aprova pagamento `pending` → `approved`. |
| `POST` | `/api/v1/payments/{payment_id}/decline` | JWT Bearer | Recusa pagamento `pending` → `declined`. |
| `POST` | `/api/v1/payments/{payment_id}/cancel` | JWT Bearer | Cancela pagamento `pending` → `cancelled`. |
| `POST` | `/api/v1/payments/{payment_id}/refund` | JWT Bearer | Estorna pagamento `approved` → `refunded`. |
| `POST` | `/api/v1/webhooks/payments` | HMAC-SHA256 | Recebe notificação assinada (`X-Webhook-Signature`) com limite de 32 KB e deduplicação por `event_id`. |

### Exemplos `curl`

#### 1. Health Check

```bash
curl -sS http://127.0.0.1:8000/health
```

#### 2. Registro, Login e Perfil (`/api/v1/auth/*`)

```bash
# Registrar novo usuário
curl -sS -X POST http://127.0.0.1:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{
    "email": "alice@example.com",
    "password": "<SUA_SENHA_SEGURA>",
    "full_name": "Alice Silva"
  }'

# Efetuar login e guardar o token JWT
curl -sS -X POST http://127.0.0.1:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{
    "email": "alice@example.com",
    "password": "<SUA_SENHA_SEGURA>"
  }'

# Consultar perfil autenticado
curl -sS http://127.0.0.1:8000/api/v1/auth/me \
  -H "Authorization: Bearer <ACCESS_TOKEN>"
```

#### 3. Criar, Listar, Sincronizar e Auditar Pagamentos (`/api/v1/payments`)

```bash
# Criar pagamento PIX com proteção de idempotência
curl -sS -X POST http://127.0.0.1:8000/api/v1/payments \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: pedido-2026-0001" \
  -d '{
    "amount": 199.90,
    "currency": "BRL",
    "method": "pix",
    "reference": "order-2026-0001",
    "description": "Curso Completo de Arquitetura API",
    "customer_name": "Maria Souza",
    "customer_email": "maria@example.com",
    "customer_document": "12345678901",
    "metadata": {"order_id": "order-2026-0001", "channel": "web"}
  }'

# Listar pagamentos com filtros e paginação
curl -sS "http://127.0.0.1:8000/api/v1/payments?status=pending&method=pix&page=1&page_size=20" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"

# Consultar pagamento sincronizando status com o gateway (?sync=true)
curl -sS "http://127.0.0.1:8000/api/v1/payments/<PAYMENT_ID>?sync=true" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"

# Consultar trilha de auditoria do pagamento
curl -sS "http://127.0.0.1:8000/api/v1/payments/<PAYMENT_ID>/events" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"
```

#### 4. Ações de Ciclo de Vida (`/approve`, `/decline`, `/cancel`, `/refund`)

```bash
# Aprovar pagamento pendente (pending -> approved)
curl -sS -X POST "http://127.0.0.1:8000/api/v1/payments/<PAYMENT_ID>/approve" \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"reason": "Pagamento confirmado"}'

# Estornar pagamento aprovado (approved -> refunded)
curl -sS -X POST "http://127.0.0.1:8000/api/v1/payments/<PAYMENT_ID>/refund" \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"reason": "Solicitação do cliente dentro do prazo de garantia"}'

# Recusar pagamento pendente (pending -> declined)
curl -sS -X POST "http://127.0.0.1:8000/api/v1/payments/<PAYMENT_ID>/decline" \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"reason": "Análise antifraude"}'

# Cancelar pagamento pendente (pending -> cancelled)
curl -sS -X POST "http://127.0.0.1:8000/api/v1/payments/<PAYMENT_ID>/cancel" \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"reason": "Pedido cancelado antes da liquidação"}'
```

#### 5. Webhook Assinado com HMAC-SHA256 (`/api/v1/webhooks/payments`)

```bash
BODY='{"event_id":"evt_20261203_0001","event_type":"payment.approved","gateway_payment_id":"<EXTERNAL_ID>","status":"approved","reason":"Liquidado via PIX"}'

# Calcule a assinatura HMAC-SHA256 sobre os bytes exatos do BODY usando WEBHOOK_SECRET
SIG="sha256=$(BODY="$BODY" WEBHOOK_SECRET="$WEBHOOK_SECRET" python3 -c 'import hashlib, hmac, os; print(hmac.new(os.environ["WEBHOOK_SECRET"].encode("utf-8"), os.environ["BODY"].encode("utf-8"), hashlib.sha256).hexdigest())')"

curl -sS -X POST http://127.0.0.1:8000/api/v1/webhooks/payments \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Signature: $SIG" \
  -d "$BODY"
```

---

## Testes, Lint, Tipagem e Migrações

Com o ambiente virtual ativo e as dependências de desenvolvimento instaladas (`pip install -e ".[dev]"`):

```bash
# Executar toda a suíte de testes unitários e de integração
pytest -v

# Verificação de lint (Ruff)
ruff check app tests alembic/versions

# Verificação de formatação (Ruff)
ruff format --check app tests alembic/versions

# Verificação estática de tipos (Mypy)
mypy app

# Smoke test de migrações Alembic (upgrade -> downgrade -> upgrade)
alembic upgrade head
alembic downgrade base
alembic upgrade head

# Validar sintaxe do Docker Compose
docker compose config --quiet
```

Todos esses checks também são executados automaticamente no pipeline de CI em [`.github/workflows/ci.yml`](.github/workflows/ci.yml) a cada `push` na `main` e em todo `pull_request`.

---

## Deploy em Produção

O projeto está pronto para deploy gratuito com **Supabase (PostgreSQL 16)** + **Render (Docker Web Service)** usando o Blueprint [`render.yaml`](render.yaml) na raiz do repositório:

- Container Docker não-root (`Dockerfile`, Python 3.12, porta `8000`) com `healthCheckPath: /health`.
- Todas as variáveis sensíveis (`DATABASE_URL`, `JWT_SECRET_KEY`, `WEBHOOK_SECRET`, `JUNTOS_SE_FAZ_API_TOKEN`, `DEMO_USER_PASSWORD`) declaradas com `sync: false`, sem nenhum segredo no código.
- Compatibilidade automática com o Transaction Pooler do Supabase (porta `6543`, `prepare_threshold=None`).

Consulte o passo a passo completo de infraestrutura, migrações e checklist de segurança em [`docs/deploy.md`](docs/deploy.md).

---

## Uso de Inteligência Artificial

Este projeto utilizou exclusivamente o **Google Antigravity** como assistente de engenharia de software durante o ciclo de desenvolvimento, atuando como apoio em:

- Estruturação incremental das camadas da aplicação, contratos Pydantic, testes automatizados e documentação técnica.
- Revisão de segurança, cobertura de casos de borda (idempotência concorrente, máquina de estados, HMAC-SHA256 em tempo constante, validação de entropia de segredos e redação de logs) e verificação de qualidade estática.

Todas as decisões de arquitetura, modelagem de domínio, critérios de segurança, validação funcional e revisão final do código permaneceram sob responsabilidade e controle direto do autor.

---

## Autor

**Victor Vaglieri de Oliveira**

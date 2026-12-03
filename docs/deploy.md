# Guia de Deploy em Produção — Supabase (PostgreSQL 16) + Render (Docker)

Este guia descreve o passo a passo completo para publicar a **Deságio Payments API** utilizando o plano gratuito do **Supabase** (PostgreSQL 16 gerenciado) e do **Render** (Docker Web Service via Blueprint `render.yaml`).

---

## 1. Visão Geral da Topologia

```text
Cliente / Frontend / Gateway (Webhooks)
          │  HTTPS (TLS gerenciado pelo Render)
          ▼
Render Web Service (Docker · Python 3.12 · Uvicorn · Porta 8000)
          │  psycopg v3 · pool_pre_ping=True · prepare_threshold=None
          ▼
Supabase PostgreSQL 16 (Transaction Pooler :6543 em runtime | Direct/Session :5432 para Alembic)
```

---

## 2. Configuração do Banco de Dados no Supabase (PostgreSQL 16)

1. Acesse o painel do [Supabase](https://supabase.com) e crie um novo projeto no plano gratuito.
2. Defina uma senha forte para o usuário do banco e guarde-a em um cofre de segredos.
3. No menu **Project Settings → Database → Connection string**, observe as duas modalidades de conexão disponíveis:

| Tipo de Conexão | Porta | Quando Utilizar | Observações |
| :--- | :---: | :--- | :--- |
| **Direct / Session Pooler** | `5432` | Migrações DDL (`alembic upgrade head`) | Mantém sessão dedicada e suporta locks transacionais de migração sem limitações do pooler. |
| **Transaction Pooler (PgBouncer)** | `6543` | Runtime da API no Render (`DATABASE_URL`) | Suporta maior concorrência no plano gratuito com baixo uso de conexões simultâneas. |

### Formato da Connection String (`psycopg` v3)

A aplicação utiliza **SQLAlchemy 2 + `psycopg` v3**, portanto substitua o prefixo padrão `postgresql://` por `postgresql+psycopg://` e adicione `?sslmode=require`:

```text
# URL de runtime (Transaction Pooler - porta 6543)
postgresql+psycopg://<SEU_USUARIO>:<SUA_SENHA>@<HOST_POOLER_SUPABASE>:6543/postgres?sslmode=require

# URL para migrações (Direct / Session - porta 5432)
postgresql+psycopg://<SEU_USUARIO>:<SUA_SENHA>@<HOST_DIRECT_SUPABASE>:5432/postgres?sslmode=require
```

### Compatibilidade Automática com PgBouncer (`prepare_threshold=None`)

O Transaction Pooler do Supabase (porta `6543`) compartilha conexões físicas entre transações diferentes. Por padrão, o driver `psycopg` v3 cria *prepared statements* em nível de sessão, o que causaria erros (`DuplicatePreparedStatement` ou `InvalidSqlStatementName`) sob PgBouncer em modo transaction.

Em `app/db/session.py`, a API trata isso automaticamente:
- Sempre que `DB_POOL_DISABLE_PREPARES=true` **ou** a porta da `DATABASE_URL` é `6543`, o engine configura `connect_args={"prepare_threshold": None}`, desabilitando *prepared statements* no driver.
- Além disso, o pool utiliza `pool_pre_ping=True`, `pool_recycle=1800`, `DB_POOL_SIZE=3` e `DB_MAX_OVERFLOW=5`, evitando conexões ociosas corrompidas e respeitando limites do plano gratuito.

---

## 3. Executando as Migrações Alembic no Supabase

Antes (ou logo após) criar o serviço no Render, aplique o schema inicial (`users`, `payments`, `payment_events`, `webhook_events`) apontando para a URL **Direct / Session (porta `5432`)**:

```bash
export APP_ENV=development
export DATABASE_URL="postgresql+psycopg://<SEU_USUARIO>:<SUA_SENHA>@<HOST_DIRECT_SUPABASE>:5432/postgres?sslmode=require"
alembic upgrade head
```

> **Dica:** Em `alembic/env.py`, o Alembic utiliza `NullPool` e reaproveita `build_engine_kwargs()`. Caso precise rodar migrações a partir de um ambiente com apenas IPv4 (onde o endpoint Direct pode exigir Session Pooler na porta `5432`), use a **Session Pooler URI** fornecida pelo Supabase.

---

## 4. Deploy no Render via Blueprint (`render.yaml`)

O repositório inclui o manifesto [`render.yaml`](../render.yaml) na raiz, configurado com:
- `type: web`
- `runtime: docker` (build automático a partir do `Dockerfile`, rodando com usuário não-root `appuser`)
- `plan: free`
- `healthCheckPath: /health`
- `autoDeploy: true`
- `PORT: "8000"` (alinhado com `EXPOSE 8000` e `--port 8000` no `Dockerfile`)

### Passo a passo no Render

1. Acesse o painel do [Render](https://render.com) e clique em **New + → Blueprint**.
2. Conecte o repositório Git do projeto e selecione a branch `main`.
3. O Render detectará automaticamente o arquivo `render.yaml` e exibirá as variáveis marcadas com `sync: false` para preenchimento manual seguro.
4. Preencha as variáveis secretas no dashboard do Render (nenhum segredo é versionado no repositório).
5. Clique em **Apply** para iniciar o build Docker e o deploy.

---

## 5. Variáveis de Ambiente e Requisitos de Segurança

### Variáveis Não Sensíveis (pré-configuradas no `render.yaml`)

| Variável | Valor Padrão no `render.yaml` | Descrição |
| :--- | :--- | :--- |
| `PORT` | `8000` | Porta HTTP exposta pelo container Docker. |
| `APP_ENV` | `production` | Ativa validação *fail-fast* de segredos e entropia. |
| `GATEWAY_MODE` | `staging` | Modo do gateway (`staging` ou `mock`). |
| `JUNTOS_SE_FAZ_BASE_URL` | `https://www.juntosefaz.com.br/gateway/api/v1` | URL base da API do gateway Juntos Se Faz. |
| `SEED_DEMO_USER` | `false` | Mantém o seeding automático de usuário demo desabilitado em produção. |
| `JWT_EXPIRE_MINUTES` | `60` | Validade dos tokens JWT em minutos. |
| `DB_POOL_PRE_PING` | `true` | Valida conexões antes de reutilizá-las do pool. |
| `DB_POOL_SIZE` | `3` | Tamanho base do pool SQLAlchemy. |
| `DB_MAX_OVERFLOW` | `5` | Conexões extras permitidas em picos. |
| `DB_POOL_DISABLE_PREPARES` | `true` | Força `prepare_threshold=None` para compatibilidade com PgBouncer/pooler. |
| `LOG_LEVEL` | `INFO` | Nível mínimo de log estruturado. |
| `LOG_FORMAT` | `json` | Saída em JSON estruturado com redação recursiva de segredos. |

### Variáveis Sensíveis (`sync: false` — preencher somente no painel do Render)

| Variável | Obrigatória em Produção? | Requisitos Validados na Inicialização (`app/core/config.py`) |
| :--- | :---: | :--- |
| `DATABASE_URL` | Sim | URI `postgresql+psycopg://...` do Supabase (porta `6543` com `?sslmode=require`). |
| `JWT_SECRET_KEY` | Sim | Mínimo **32 caracteres**, >= 10 caracteres únicos, entropia de Shannon >= 3.0 bits/char, sem placeholders ou sequências previsíveis. |
| `WEBHOOK_SECRET` | Sim | Mínimo **32 caracteres**, >= 10 caracteres únicos, entropia de Shannon >= 3.0 bits/char, sem placeholders ou sequências previsíveis. |
| `JUNTOS_SE_FAZ_API_TOKEN` | Sim se `GATEWAY_MODE=staging` | Token Bearer emitido pelo gateway Juntos Se Faz. Não é exigido quando `GATEWAY_MODE=mock`. |
| `DEMO_USER_PASSWORD` | Não | Deixe em branco em produção (com `SEED_DEMO_USER=false`). |

### Como Gerar Segredos Criptograficamente Fortes

Execute localmente para gerar valores distintos para `JWT_SECRET_KEY` e `WEBHOOK_SECRET`:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

> **Falha Rápida (*Fail-Fast*):** Quando `APP_ENV` é `staging` ou `production`, a aplicação valida `JWT_SECRET_KEY`, `WEBHOOK_SECRET` e (se `GATEWAY_MODE=staging`) `JUNTOS_SE_FAZ_API_TOKEN` no carregamento das configurações. Se algum requisito de tamanho ou entropia falhar, o container recusa inicializar, impedindo deploy inseguro.

---

## 6. Alternando entre `GATEWAY_MODE=staging` e `GATEWAY_MODE=mock`

A arquitetura desacoplada por protocolo (`PaymentGatewayClient`) permite alternar o modo do gateway apenas por variável de ambiente no painel do Render (seguido de redeploy automático):

- **Integração real com o ambiente de staging do Juntos Se Faz (`GATEWAY_MODE=staging`):**
  - Defina `GATEWAY_MODE=staging`
  - Preencha `JUNTOS_SE_FAZ_API_TOKEN` com o token válido fornecido pelo gateway
  - Mantenha `JUNTOS_SE_FAZ_BASE_URL=https://www.juntosefaz.com.br/gateway/api/v1`
- **Modo demonstrativo sem token externo (`GATEWAY_MODE=mock`):**
  - Altere `GATEWAY_MODE=mock` no painel do Render
  - O serviço usa o adaptador `MockJuntosSeFazGatewayClient` em memória, preservando paridade contratual (PIX simulado, limites de 32 KB e máquina de estados) sem necessidade de `JUNTOS_SE_FAZ_API_TOKEN`.

---

## 7. Validação Pós-Deploy

Substitua `<RENDER_URL>` pela URL HTTPS gerada pelo Render (ex.: `https://desagio-payments-api.onrender.com`).

### 7.1 Health Check

```bash
curl -sS https://<RENDER_URL>/health
```

Resposta esperada (`200 OK`):

```json
{
  "status": "ok",
  "database": "ok",
  "gateway_mode": "staging"
}
```

### 7.2 Swagger UI

Acesse `https://<RENDER_URL>/docs` no navegador para confirmar que a especificação OpenAPI está publicada e interativa.

### 7.3 Autenticação JWT

```bash
# 1. Registrar usuário
curl -sS -X POST https://<RENDER_URL>/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"operador@empresa.com","password":"<SUA_SENHA_FORTE>","full_name":"Operador"}'

# 2. Efetuar login e capturar o access_token
curl -sS -X POST https://<RENDER_URL>/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"operador@empresa.com","password":"<SUA_SENHA_FORTE>"}'

# 3. Validar rota protegida
curl -sS https://<RENDER_URL>/api/v1/auth/me \
  -H "Authorization: Bearer <ACCESS_TOKEN>"
```

### 7.4 Teste de Webhook Assinado (HMAC-SHA256)

```bash
BODY='{"event_id":"evt_smoke_001","event_type":"payment.approved","gateway_payment_id":"<EXTERNAL_ID>","status":"approved","reason":"Smoke test"}'
SIG="sha256=$(BODY="$BODY" WEBHOOK_SECRET="$WEBHOOK_SECRET" python3 -c 'import hashlib, hmac, os; print(hmac.new(os.environ["WEBHOOK_SECRET"].encode("utf-8"), os.environ["BODY"].encode("utf-8"), hashlib.sha256).hexdigest())')"

curl -sS -X POST https://<RENDER_URL>/api/v1/webhooks/payments \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Signature: $SIG" \
  -d "$BODY"
```

---

## 8. Checklist de Segurança em Produção

- [ ] **Zero segredos versionados:** `DATABASE_URL`, `JWT_SECRET_KEY`, `WEBHOOK_SECRET`, `JUNTOS_SE_FAZ_API_TOKEN` e `DEMO_USER_PASSWORD` configurados exclusivamente no painel do Render (`sync: false`).
- [ ] **Segredos de alta entropia:** `JWT_SECRET_KEY` e `WEBHOOK_SECRET` distintos entre si, gerados com CSPRNG (`>= 32` caracteres).
- [ ] **Usuário demo desabilitado:** `SEED_DEMO_USER=false` em produção e `DEMO_USER_PASSWORD` vazio.
- [ ] **Transporte criptografado:** Acesso público apenas via HTTPS (Render) e conexão ao Supabase com `sslmode=require`.
- [ ] **CORS restrito:** Caso um frontend web em outro domínio passe a consumir a API diretamente do navegador, configure `CORSMiddleware` com lista explícita de origens confiáveis (nunca `*` com credenciais).
- [ ] **Container não-root:** Imagem Docker executada sob usuário de sistema `appuser` (definido no `Dockerfile`).
- [ ] **Observabilidade segura:** `LOG_FORMAT=json` ativo para inspeção nos logs do Render com redação automática de tokens, senhas e assinaturas.
- [ ] **Rotação periódica:** Planeje rotação regular de `JWT_SECRET_KEY`, `WEBHOOK_SECRET`, credenciais do Supabase e `JUNTOS_SE_FAZ_API_TOKEN`.

---

## 9. Nota sobre o Plano Gratuito do Render

Serviços Web no plano `free` do Render hibernam após períodos de inatividade (~15 minutos), podendo apresentar *cold start* de alguns segundos na primeira requisição. Como a aplicação usa `--workers 1`, pool enxuto (`DB_POOL_SIZE=3`) e `pool_pre_ping=True`, a reconexão ao Supabase ocorre de forma transparente assim que a instância desperta.

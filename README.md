# CloudMed

**A cloud-native medical question-answering REST API on Google Cloud Platform.**
DSAI 523 – Cloud Computing and Distributed Systems · Mini Project · Group `<N>`

CloudMed answers health questions with a large language model (Kimi K3.1 Pro) that is grounded in a
curated medical knowledge base, and keeps every consultation in a managed cloud database. It is the
cloud edition of our **MedLLM** capstone project
([burakdemirci03/CAPSTONE_MedLLM](https://github.com/burakdemirci03/CAPSTONE_MedLLM)), re-architected
for serverless deployment on Google Cloud.

> **Disclaimer:** CloudMed is an educational project and **not** a substitute for professional medical advice.

| | |
|---|---|
| Demo video | `<YouTube link>` |
| Live API | `<https://cloudmed-api-xxxxxxxxxx.europe-west1.run.app>` |
| Interactive API docs (Swagger UI) | `<live API>/docs` |

---

## Contents

1. [Team](#1-team)
2. [What the application does](#2-what-the-application-does)
3. [Architecture on Google Cloud](#3-architecture-on-google-cloud)
4. [How the project meets the assessment criteria](#4-how-the-project-meets-the-assessment-criteria)
5. [REST API reference](#5-rest-api-reference)
6. [External REST services](#6-external-rest-services)
7. [Cloud database](#7-cloud-database)
8. [Security (Option 2)](#8-security-option-2)
9. [Project structure](#9-project-structure)
10. [Running locally and testing](#10-running-locally-and-testing)
11. [Deploying to Google Cloud](#11-deploying-to-google-cloud)
12. [From the capstone to the cloud edition](#12-from-the-capstone-to-the-cloud-edition)

---

## 1. Team

| Member | Student ID | Contribution |
|---|---|---|
| Can Kısacık | `<ID>` | External REST services: LLM client (RunPod · Kimi K3.1 Pro), openFDA client, guardrails |
| Himmet Emre Çimen | `<ID>` | REST API design and CRUD endpoints, request/response models, tests |
| Ahmetcan Teltik | `<ID>` | Cloud SQL database design, knowledge-base retrieval, GCP deployment |
| `<Full name 4>` | `<ID>` | Security (Option 2): HTTPS, password hashing, JWT, roles, row-level security, IAM |

## 2. What the application does

1. A patient **registers** and **logs in** (JWT access token).
2. They **ask a medical question**. CloudMed screens it with prompt-safety guardrails, retrieves the
   most relevant entries from its **knowledge base** (PostgreSQL full-text search in Cloud SQL),
   sends the question plus that evidence to **Kimi K3.1 Pro through RunPod's REST API**, screens the
   answer and stores the question/answer pair as a **consultation**.
3. They can ask **follow-up questions** (the conversation history is sent as context), rename,
   list and delete their consultations. Nobody else, not even an administrator, can read them.
4. Anyone can **look up a drug** (purpose, indications, warnings, dosage) through the
   **openFDA REST API**.
5. **Administrators** curate the knowledge base (seeded with 94 chest X-ray Q&A pairs from the
   capstone) and manage user accounts and roles.

Answers can be requested in **English or Turkish** (`"language": "en" | "tr"`), as in the capstone.

## 3. Architecture on Google Cloud

```mermaid
flowchart LR
    client["Client<br/>browser · Swagger UI · curl"]
    subgraph GCP["Google Cloud Platform · europe-west1"]
        run["Cloud Run service<br/>cloudmed-api · FastAPI"]
        job["Cloud Run job<br/>cloudmed-db-init"]
        sql[("Cloud SQL<br/>PostgreSQL 16")]
        sm["Secret Manager"]
        ar["Artifact Registry"]
        cb["Cloud Build"]
    end
    llm["RunPod Public Endpoint<br/>Kimi K3.1 Pro · REST"]
    openfda["openFDA API<br/>drug labels · REST"]

    client -- "HTTPS (TLS terminated by Google)" --> run
    run -- "Cloud SQL connector · role cloudmed_app · RLS" --> sql
    job -- "schema · roles · policies · seed" --> sql
    sm -.-> run
    sm -.-> job
    cb -- "docker build + push" --> ar
    ar --> run
    ar --> job
    run -- "POST /v2/moonshot-kimi/openai/v1/chat/completions" --> llm
    run -- "GET /drug/label.json" --> openfda
```

| GCP service | Role in CloudMed |
|---|---|
| **Cloud Run** (service) | Runs the stateless FastAPI container, autoscaling 0 → 3 instances, public HTTPS URL with a Google-managed TLS certificate |
| **Cloud SQL for PostgreSQL 16** | Persistent storage: accounts, consultations, messages, knowledge base; full-text search; row-level security |
| **Cloud Run** (job) | One-off database initialisation (`python -m app.db_init`) with administrator credentials the API never sees |
| **Secret Manager** | Database passwords, JWT signing key, LLM (RunPod) API key, admin password, injected as environment variables |
| **Cloud Build + Artifact Registry** | Builds the Docker image remotely and stores it |
| **IAM** | Two dedicated service accounts with least privilege (see [§8](#8-security-option-2)) |

How a consultation is answered:

```mermaid
sequenceDiagram
    participant C as Client
    participant API as Cloud Run · FastAPI
    participant DB as Cloud SQL
    participant LLM as RunPod · Kimi K3.1 Pro
    C->>API: POST /api/v1/consultations (Bearer JWT)
    API->>DB: auth_get_user_by_id() — account still exists? current role?
    API->>API: input guardrails (injection, scope, emergency) → 422 if blocked
    API->>DB: full-text search in knowledge_entries (top 4)
    API->>LLM: system prompt + retrieved evidence + question
    LLM-->>API: answer
    API->>API: output guardrails → 502 if unsafe
    API->>DB: INSERT consultation + 2 messages (RLS: owner only)
    API-->>C: 201 Created · Location: /api/v1/consultations/{id}
```

## 4. How the project meets the assessment criteria

| Criterion (points) | What we built | Where |
|---|---|---|
| **REST API** with a sufficient set of services, REST-conformant responses (20) | 20 endpoints over 6 resources; `GET/POST/PUT/PATCH/DELETE`; status codes `200, 201 + Location, 204, 400, 401 + WWW-Authenticate, 403, 404, 409, 422, 502, 503, 504`; limit/offset pagination; OpenAPI document generated dynamically from the code, Swagger UI at `/docs` | `app/routers/`, `app/schemas.py`, `app/errors.py` |
| **External REST services** (20) | **RunPod** Public Endpoint (OpenAI-compatible) runs **Kimi K3.1 Pro** to generate the answers; **openFDA** drug label API provides official drug information. Timeouts → 504, failures → 502 | `app/services/llm.py`, `app/services/openfda.py` |
| **Cloud database** (20) | **Cloud SQL for PostgreSQL 16**: 4 tables, foreign keys with cascades, GIN full-text index used for retrieval, connection pool over the Cloud SQL connector | `db/schema.sql`, `app/db.py`, `app/services/assistant.py` |
| **Documentation** (10) | Module and function docstrings in every Python file, commented SQL/Dockerfile/scripts, this README | whole repository |
| **Option 2** (30, any 3 of 4) | **All 4** implemented: HTTPS · hash-based authentication · user accounts and access management · database secured with role-based policies | [§8](#8-security-option-2) |

> **Framework:** the guide proposes Python + Flask and allows another framework when the team has
> experience with it. We use **FastAPI** (Python), the framework of our MedLLM capstone. It also
> generates the OpenAPI specification and the Swagger UI used in the demo.

## 5. REST API reference

Base URL: the Cloud Run URL. Interactive documentation: `/docs` (Swagger UI) and `/openapi.json`.
🔓 public · 🔑 any logged-in user · 👑 administrator only.

| Method | Path | Auth | Description | Success | Errors |
|---|---|---|---|---|---|
| GET | `/health` | 🔓 | Service and database status | 200 | 503 |
| POST | `/api/v1/auth/register` | 🔓 | Create an account (role `user`) | 201 + Location | 409, 422 |
| POST | `/api/v1/auth/login` | 🔓 | OAuth2 password form → JWT | 200 | 401, 422 |
| GET | `/api/v1/auth/me` | 🔑 | The caller's account | 200 | 401 |
| POST | `/api/v1/consultations` | 🔑 | Ask a question → new consultation | 201 + Location | 401, 422, 502, 503, 504 |
| GET | `/api/v1/consultations?limit&offset` | 🔑 | List own consultations | 200 | 401, 422 |
| GET | `/api/v1/consultations/{id}` | 🔑 | Consultation with all messages | 200 | 401, 404 |
| POST | `/api/v1/consultations/{id}/messages` | 🔑 | Follow-up question (uses history) | 201 | 401, 404, 422, 502, 503, 504 |
| PATCH | `/api/v1/consultations/{id}` | 🔑 | Rename | 200 | 401, 404, 422 |
| DELETE | `/api/v1/consultations/{id}` | 🔑 | Delete with its messages | 204 | 401, 404 |
| GET | `/api/v1/knowledge?q&label&limit&offset` | 🔓 | Full-text search / list | 200 | 422 |
| GET | `/api/v1/knowledge/{id}` | 🔓 | One entry | 200 | 404 |
| POST | `/api/v1/knowledge` | 👑 | Add an entry | 201 + Location | 401, 403, 409, 422 |
| PUT | `/api/v1/knowledge/{id}` | 👑 | Replace an entry | 200 | 401, 403, 404, 409, 422 |
| DELETE | `/api/v1/knowledge/{id}` | 👑 | Delete an entry | 204 | 401, 403, 404 |
| GET | `/api/v1/drugs?name&limit` | 🔓 | Drug labels from openFDA | 200 | 404, 422, 502, 504 |
| GET | `/api/v1/users?limit&offset` | 👑 | List accounts | 200 | 401, 403 |
| GET | `/api/v1/users/{id}` | 🔑 | Own account (admins: any) | 200 | 401, 404 |
| PATCH | `/api/v1/users/{id}` | 👑 | Change role `user` ↔ `admin` | 200 | 400, 401, 403, 404, 422 |
| DELETE | `/api/v1/users/{id}` | 👑 | Delete an account and its data | 204 | 400, 401, 403, 404 |

Example session (replace `$API` with the service URL):

```bash
curl -i -X POST $API/api/v1/auth/register -H 'Content-Type: application/json' \
     -d '{"username": "alice", "password": "correct-horse-42"}'          # 201 Created + Location
TOKEN=$(curl -s -X POST $API/api/v1/auth/login -d 'username=alice&password=correct-horse-42' \
        | python3 -c 'import sys, json; print(json.load(sys.stdin)["access_token"])')
curl -i -X POST $API/api/v1/consultations -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"question": "What are the symptoms of pleural effusion?", "language": "en"}'   # 201 Created
curl "$API/api/v1/drugs?name=ibuprofen&limit=1"                                          # openFDA
```

Error bodies always have the form `{"detail": "..."}`. Guardrail rejections (422) also return the
safety verdict, e.g. `{"detail": "...", "safety": {"input": {"labels": ["PROMPT_INJECTION"], ...}}}`.

## 6. External REST services

| Service | Used for | Request | Error handling |
|---|---|---|---|
| **RunPod Public Endpoint** – `https://api.runpod.ai/v2/moonshot-kimi/openai/v1/chat/completions` | Generating the medical answer with **Kimi K3.1 Pro** (Moonshot AI, open-weight reasoning model) | `POST` JSON `{model: "kimi-k3.1-pro", messages, max_tokens}`, `Authorization: Bearer <RunPod API key>` | missing key → 503, timeout → 504, non-200 / malformed / empty answer → 502 |
| **openFDA** – `https://api.fda.gov/drug/label.json` | Official FDA drug label data | `GET ?search=openfda.brand_name:"x" OR openfda.generic_name:"x"&limit=n` | openFDA's 404 → our 404 "not found", timeout → 504, other failures → 502 |

The LLM endpoint is OpenAI-compatible, so the provider is configuration only (`LLM_API_URL`,
`LLM_MODEL`, `LLM_API_KEY`). Kimi K3.1 Pro reasons before it answers; only the final answer is kept.
The LLM is called **without holding a database connection**, and both clients are unit-tested with
`httpx.MockTransport` (`tests/test_external_services.py`). openFDA labels are post-processed into a
compact summary (first value of each section, whitespace-normalised, trimmed to 600 characters, ISO dates).
The drug name is validated against `^[A-Za-z0-9][A-Za-z0-9 -]{1,59}$` so it cannot inject openFDA query syntax.

## 7. Cloud database

**Cloud SQL for PostgreSQL 16** (Enterprise edition, `db-f1-micro`). The Cloud Run service reaches it
through the built-in Cloud SQL connector (a Unix socket at `/cloudsql/<project>:<region>:cloudmed-db`,
IAM-authorised and encrypted); the instance has no authorised networks, so it is not reachable directly from the internet.

```mermaid
erDiagram
    users ||--o{ consultations : owns
    consultations ||--o{ messages : contains
    users {
        bigint id PK
        text username UK
        text password_hash "PBKDF2, never plaintext"
        text role "user | admin"
        timestamptz created_at
    }
    consultations {
        bigint id PK
        bigint user_id FK
        text title
        text language "en | tr"
        timestamptz created_at
        timestamptz updated_at
    }
    messages {
        bigint id PK
        bigint consultation_id FK
        text role "user | assistant"
        text content
        bigint_array sources "knowledge entries used"
        jsonb safety "guardrail verdicts"
        timestamptz created_at
    }
    knowledge_entries {
        bigint id PK
        text question UK
        text answer
        text label
        text source
        tsvector search "generated, GIN index"
    }
```

* **Retrieval (RAG):** `knowledge_entries.search` is a generated `tsvector` column with a GIN index.
  For each question we OR its stemmed words into a `tsquery`, rank with `ts_rank` and give the top
  4 entries to the LLM, which cites them as `[KB#id]`; their ids are stored in `messages.sources`.
* **Initialisation:** `app/db_init.py` (run as the Cloud Run job `cloudmed-db-init`) applies
  `db/schema.sql`, sets the role passwords from Secret Manager, seeds the 94 CheXpert Q&A pairs from
  `data/chest-xray.jsonl` and creates the administrator. It is idempotent.
* **Connections:** one psycopg pool per Cloud Run instance (max 5; 3 instances × 5 stay below the
  `db-f1-micro` limit). Pooled connections are health-checked, and an unreachable database
  yields `503` instead of hanging requests.

## 8. Security (Option 2)

All four Option 2 features are implemented; the integration tests prove each of them
(`tests/test_api.py`, `tests/test_database_policies.py`).

### 8.1 Serving the application over HTTPS
* Cloud Run serves the API only over **HTTPS** with a Google-managed certificate; plain HTTP
  requests are redirected to HTTPS, and TLS is terminated by Google's front end.
* The API adds **HSTS** (`Strict-Transport-Security: max-age=31536000; includeSubDomains`) and other
  security headers to every response (`app/middleware.py`). Uvicorn runs with `--proxy-headers`, so
  the app knows the original scheme was HTTPS.
* Traffic from the API to Cloud SQL, RunPod and openFDA is encrypted too.

### 8.2 Hash-based authentication
* Passwords are stored only as **PBKDF2-HMAC-SHA256** hashes with a random 16-byte salt per password
  and **600 000 iterations** (`pbkdf2_sha256$600000$<salt>$<hash>`); verification uses a
  constant-time comparison (`app/security.py`). Unknown usernames cost the same time as wrong passwords.
* Login returns a **JWT signed with HMAC-SHA256 (HS256)** and valid for one hour. The signing key lives
  in Secret Manager. Tampered, expired or `alg: none` tokens are rejected with 401.

### 8.3 User accounts and access management
* Self-registration always creates role `user`. Only an administrator can promote or demote
  accounts, and administrators cannot change their own role or delete themselves.
* Every request re-reads the account from the database, so promotions, demotions and deletions take
  effect immediately (a deleted user's token stops working at once).
* `401` without a valid token, `403` for admin-only operations, `404` for resources owned by
  someone else (their existence is not revealed).
* **Privacy by design:** consultations are visible only to their owner, not even to administrators.

### 8.4 Securing the database with role-based policies
Defined in `db/schema.sql`:

| Database role | Can | Cannot |
|---|---|---|
| `postgres` (Cloud SQL admin) | own the schema; used only by the init job | (never given to the API) |
| `cloudmed_app` (API) | `SELECT/INSERT/DELETE` on its tables; `UPDATE` only on listed columns; execute the auth functions | read `users.password_hash`; any DDL (`CREATE/ALTER/DROP/TRUNCATE`); `UPDATE/DELETE` messages (append-only history) |
| `cloudmed_readonly` (analytics) | read the knowledge base and consultation metadata (`id, user_id, language, timestamps`) | read message text, titles, usernames or hashes; write anything |

**Row-level security** is enabled on all four tables. The API stores the verified caller in
transaction-local settings (`app.user_id`, `app.role`, see `app/db.py`) and the policies use them:

| Policy | Rule |
|---|---|
| `consultations_owner`, `messages_owner` | rows visible/writable only by their owner (no admin exception) |
| `users_select` / `users_update` / `users_delete` | own account only; administrators manage all |
| `knowledge_read` / `knowledge_admin_*` | everyone reads; only administrators write |

Login and registration go through `SECURITY DEFINER` functions (`auth_get_user`,
`auth_get_user_by_id`, `auth_register_user`) with a pinned `search_path`, so the API role never needs
direct access to password hashes and cannot register itself as an administrator.

On the GCP side: two service accounts with least privilege. `cloudmed-api` has `roles/cloudsql.client`
and read access to exactly three secrets; `cloudmed-dbinit` holds the database root password, which the API never receives.
The container runs as a non-root user.

Additional hardening carried over from the capstone: prompt-injection guardrails (English and
Turkish, including base64-hidden instructions), redaction of e-mails, national-ID numbers and secrets before text is sent
to the LLM, output screening for active HTML/JS, and blocking of vulnerability-scanner probes (`/.env`, `/wp-admin`, …).

## 9. Project structure

```
├── app/
│   ├── main.py              FastAPI app: routers, middleware, error handlers, lifespan
│   ├── config.py            settings from environment variables / Secret Manager
│   ├── db.py                Cloud SQL connection pool + RLS-scoped transactions
│   ├── security.py          PBKDF2 hashing, JWT, auth dependencies
│   ├── errors.py            domain exceptions → HTTP status codes
│   ├── schemas.py           Pydantic request/response models
│   ├── middleware.py        security headers (HSTS) + scanner blocking
│   ├── guard.py             prompt-safety guardrails (from the capstone)
│   ├── guard_patterns.json  guardrail patterns (EN + TR)
│   ├── prompts/             system and task prompts (from the capstone)
│   ├── routers/             health, auth, consultations, knowledge, drugs, users
│   ├── services/            llm.py (RunPod · Kimi), openfda.py, assistant.py (QA pipeline)
│   └── db_init.py           schema + roles + policies + seed + admin
├── db/schema.sql            tables, indexes, roles, grants, RLS policies, auth functions
├── data/chest-xray.jsonl    94 CheXpert Q&A pairs (knowledge-base seed)
├── tests/                   unit + API + database-policy tests (pytest)
├── deploy/gcp_deploy.sh     one-command deployment to GCP
├── deploy/teardown.sh       removes all GCP resources
├── docs/VIDEO_SCRIPT.md     demo video plan
├── Dockerfile
└── .github/workflows/ci.yml tests on every push against PostgreSQL 16
```

## 10. Running locally and testing

Requirements: Python 3.12 and a PostgreSQL ≥ 15 server, for example
`docker run -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=cloudmed postgres:16`.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env          # fill in passwords, JWT_SECRET and LLM_API_KEY (RunPod API key)
python -m app.db_init         # schema, roles, RLS policies, seed data, admin account
uvicorn app.main:app --reload # http://127.0.0.1:8000/docs
```

Tests (the API and database tests need the PostgreSQL server above and read the same `DB_*`
variables / `.env`; the external services are mocked; the tests create throw-away accounts, so use
a separate `DB_NAME` if you want to keep your development data clean):

```bash
pytest
```

GitHub Actions runs the same suite on every push against a PostgreSQL 16 service container
(`.github/workflows/ci.yml`).

## 11. Deploying to Google Cloud

Prerequisites: a GCP project with billing enabled, an authenticated `gcloud` CLI (Google Cloud
Shell has one), and a **RunPod API key** with account credit (RunPod console → Settings → API Keys).

```bash
git clone https://github.com/cankisacik/cloudmed.git && cd cloudmed
PROJECT_ID=<your-project-id> bash deploy/gcp_deploy.sh
```

The script (about 15 minutes the first time) enables the APIs; creates the secrets, the Cloud SQL
instance, the Artifact Registry repository and the two service accounts; builds the image with
Cloud Build; runs the `cloudmed-db-init` job; deploys the `cloudmed-api` service; and finishes with a
`/health` smoke test. Re-run it after every code change to roll out a new revision.

| Useful commands | |
|---|---|
| Admin password | `gcloud secrets versions access latest --secret=cloudmed-admin-password` |
| Service logs | `gcloud run services logs read cloudmed-api --region=europe-west1` |
| SQL console | Cloud Console → SQL → `cloudmed-db` → **Cloud SQL Studio** (database `cloudmed`) |
| Pause the database (keep data) | `gcloud sql instances patch cloudmed-db --activation-policy=NEVER` |
| Delete everything | `PROJECT_ID=<id> bash deploy/teardown.sh` |

Cost: Cloud Run scales to zero and stays within the free tier for a demo; the `db-f1-micro` Cloud SQL
instance is the main fixed cost (roughly USD 10 per month), which free-trial credits cover. Kimi K3.1
Pro on RunPod is billed per token (USD 2 per million input and 10 per million output tokens), a few
cents per answer.

## 12. From the capstone to the cloud edition

| Capstone (MedLLM) | Cloud edition (CloudMed) | Why |
|---|---|---|
| AWS EC2 + S3, Docker on a VM | **Google Cloud Run** (serverless containers) | autoscaling, HTTPS and zero ops |
| MongoDB Atlas (vector search) | **Cloud SQL for PostgreSQL** (full-text search) | relational data, transactions, roles and RLS |
| LangChain tool-calling agent via OpenRouter | one explicit OpenAI-compatible **REST call to RunPod** (Kimi K3.1 Pro) | transparent external REST integration |
| Local embedding, ViT and CLIP models (PyTorch, ~3 GB) | removed | fits a 512 MB serverless container with fast cold starts |
| Chat history in browser `sessionStorage` | **consultations + messages** in the cloud database | persistent, per-user, private |
| `.env` and certificates copied by CI | **Secret Manager** + service-account IAM | no secrets on disks or in CI |
| – | accounts, roles, JWT, PBKDF2, RLS | multi-user cloud application |

Kept from the capstone: the prompt-safety guardrails (improved), the system prompts with explicit
trust boundaries, English/Turkish support, the CheXpert Q&A knowledge, and the vulnerability-scanner blocking.

## License

MIT, see [LICENSE](LICENSE).

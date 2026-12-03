# CloudMed

[![CI](https://github.com/cankisacik/cloudmed/actions/workflows/ci.yml/badge.svg)](https://github.com/cankisacik/cloudmed/actions/workflows/ci.yml)

CloudMed is a medical question-answering REST API running on Google Cloud. A user asks a health
question; CloudMed finds the most relevant entries in its medical knowledge base, asks a large
language model (GLM-5.3) to answer using that evidence, and stores the whole consultation in
Cloud SQL. It can also look up official drug information from the openFDA API.

Mini project for DSAI 523 – Cloud Computing and Distributed Systems.

- **Web app and REST API:** https://cloudmed-api-441778400873.europe-west1.run.app
- **Interactive API documentation (Swagger UI):** https://cloudmed-api-441778400873.europe-west1.run.app/docs
- **Demo video:** `<YouTube link>`

CloudMed is an educational project and does not replace professional medical advice.

## Team

| Member | Contribution |
|---|---|
| Can Kısacık | External REST services (LLM client for RunPod, openFDA client), prompt-safety guardrails, architecture |
| Himmet Emre Çimen | REST API and CRUD endpoints, hash-based authentication, user accounts and access management, tests |
| Ahmetcan Teltik | Cloud SQL database, deployment on Google Cloud, HTTPS, database role-based policies |

## Features

- **Accounts:** registration, login with JWT access tokens, two roles (`user`, `admin`).
- **Consultations:** ask a question and get an answer grounded in the knowledge base; ask
  follow-up questions in the same thread; list, rename and delete your consultations.
- **Knowledge base:** 94 question–answer pairs about chest X-ray findings (CheXpert labels such as
  pleural effusion, pneumothorax, cardiomegaly), full-text searchable; administrators can add,
  replace and delete entries.
- **Drug lookup:** purpose, indications, warnings and dosage from the openFDA drug label API.
- **Guardrails:** prompt-injection detection in English and Turkish (also inside base64 text),
  greetings and non-medical questions are answered without calling the LLM, emergencies are
  flagged, e-mail addresses and ID numbers are removed before text leaves the system, and model
  output containing HTML/JavaScript is rejected.
- **Languages:** answers in English or Turkish (`"language": "en"` or `"tr"`).
- **Web interface:** a single page at `/` (log in, ask questions, follow-ups, past consultations,
  drug lookup) that only calls the REST API; served from the same HTTPS address with a strict
  Content-Security-Policy.

## Architecture

```mermaid
flowchart LR
    client["Client<br/>browser · Swagger UI · curl"]
    subgraph GCP["Google Cloud · europe-west1"]
        run["Cloud Run service<br/>cloudmed-api · FastAPI"]
        job["Cloud Run job<br/>cloudmed-db-init"]
        sql[("Cloud SQL<br/>PostgreSQL 16")]
        sm["Secret Manager"]
        ar["Artifact Registry"]
        cb["Cloud Build"]
    end
    llm["RunPod Public Endpoint<br/>GLM-5.3 · REST"]
    openfda["openFDA API<br/>drug labels · REST"]

    client -- "HTTPS" --> run
    run -- "Cloud SQL connector · role cloudmed_app" --> sql
    job -- "schema · roles · policies · seed data" --> sql
    sm -.-> run
    sm -.-> job
    cb -- "docker build + push" --> ar
    ar --> run
    ar --> job
    run -- "POST /v2/b1dd8hy2hqo1nb/openai/v1/chat/completions" --> llm
    run -- "GET /drug/label.json" --> openfda
```

| Google Cloud service | What it does here |
|---|---|
| Cloud Run (service) | Runs the FastAPI container; scales from 0 to 3 instances; public HTTPS URL with a Google-managed certificate |
| Cloud SQL for PostgreSQL 16 | Stores accounts, consultations, messages and the knowledge base; full-text search; row-level security |
| Cloud Run (job) | Initialises the database (`python -m app.db_init`) with administrator credentials the API never receives |
| Secret Manager | Database passwords, JWT signing key, RunPod API key and admin password, passed to Cloud Run as environment variables |
| Cloud Build, Artifact Registry | Build the Docker image in the cloud and store it |
| IAM | Two service accounts with the minimum permissions they need |

How a question is answered:

```mermaid
sequenceDiagram
    participant C as Client
    participant API as Cloud Run (FastAPI)
    participant DB as Cloud SQL
    participant LLM as RunPod (GLM-5.3)
    C->>API: POST /api/v1/consultations with Bearer token
    API->>DB: load the account and its current role
    API->>API: input guardrails (422 if rejected)
    API->>DB: full-text search in knowledge_entries (top 4)
    API->>LLM: system prompt + evidence + question
    LLM-->>API: answer
    API->>API: output guardrails (502 if unsafe)
    API->>DB: insert consultation and messages
    API-->>C: 201 Created, Location: /api/v1/consultations/{id}
```

## Course requirements

| Requirement | How CloudMed covers it | Code |
|---|---|---|
| REST API for the application domain, REST-conformant responses | 20 endpoints over 6 resources with `GET`, `POST`, `PUT`, `PATCH`, `DELETE`; status codes 200, 201 with `Location`, 204, 400, 401 with `WWW-Authenticate`, 403, 404, 409, 422, 502, 503, 504; pagination; OpenAPI document generated from the code | `app/routers/`, `app/schemas.py`, `app/errors.py` |
| External REST services | RunPod Public Endpoint running GLM-5.3 for the answers; openFDA for drug information | `app/services/llm.py`, `app/services/openfda.py` |
| Cloud database | Cloud SQL for PostgreSQL 16 with four related tables, full-text search and a connection pool | `db/schema.sql`, `app/db.py`, `app/services/assistant.py` |
| Documentation | Docstrings in every module and function, commented SQL, Dockerfile and scripts, this README | whole repository |
| Option 2 | All four items: HTTPS, hash-based authentication, user accounts and access management, database secured with role-based policies | see [Security](#security-option-2) |
| Option 1 | Kubernetes load balancing and autoscaling on GKE: load balancer in front of 1–4 pods, Horizontal Pod Autoscaler, shared Cloud SQL over a private IP, demonstrated with a load test | see [Deployment on GKE](#deployment-on-gke-load-balancing-and-autoscaling-option-1), `deploy/gke/` |

We use **FastAPI** instead of Flask (the guide allows another framework when the team has
experience with it). FastAPI also generates the OpenAPI specification and the Swagger UI.

## REST API

Interactive documentation is served at `/docs`. Access: **public** = no login, **user** = any
logged-in user, **admin** = administrators only.

| Method | Path | Access | Description | Success | Errors |
|---|---|---|---|---|---|
| GET | `/health` | public | Service and database status | 200 | 503 |
| POST | `/api/v1/auth/register` | public | Create an account (role `user`) | 201 | 409, 422 |
| POST | `/api/v1/auth/login` | public | Username and password (form) → JWT | 200 | 401, 422 |
| GET | `/api/v1/auth/me` | user | Current account | 200 | 401 |
| POST | `/api/v1/consultations` | user | Ask a question, creating a consultation | 201 | 401, 422, 502, 503, 504 |
| GET | `/api/v1/consultations` | user | List own consultations (`limit`, `offset`) | 200 | 401, 422 |
| GET | `/api/v1/consultations/{id}` | user | One consultation with all messages | 200 | 401, 404 |
| POST | `/api/v1/consultations/{id}/messages` | user | Follow-up question (history is sent to the LLM) | 201 | 401, 404, 422, 502, 503, 504 |
| PATCH | `/api/v1/consultations/{id}` | user | Rename | 200 | 401, 404, 422 |
| DELETE | `/api/v1/consultations/{id}` | user | Delete with its messages | 204 | 401, 404 |
| GET | `/api/v1/knowledge` | public | Search (`q`), filter (`label`), paginate | 200 | 422 |
| GET | `/api/v1/knowledge/{id}` | public | One entry | 200 | 404 |
| POST | `/api/v1/knowledge` | admin | Add an entry | 201 | 401, 403, 409, 422 |
| PUT | `/api/v1/knowledge/{id}` | admin | Replace an entry | 200 | 401, 403, 404, 409, 422 |
| DELETE | `/api/v1/knowledge/{id}` | admin | Delete an entry | 204 | 401, 403, 404 |
| GET | `/api/v1/drugs` | public | Drug labels from openFDA (`name`, `limit`) | 200 | 404, 422, 502, 504 |
| GET | `/api/v1/users` | admin | List accounts | 200 | 401, 403 |
| GET | `/api/v1/users/{id}` | user | Own account (admins: any account) | 200 | 401, 404 |
| PATCH | `/api/v1/users/{id}` | admin | Change a role | 200 | 400, 401, 403, 404, 422 |
| DELETE | `/api/v1/users/{id}` | admin | Delete an account and its data | 204 | 400, 401, 403, 404 |

Every `201` response carries a `Location` header pointing to the new resource. Errors return
`{"detail": "..."}`; questions rejected by the guardrails also return the safety verdict.

```bash
API=https://cloudmed-api-441778400873.europe-west1.run.app
curl -i -X POST $API/api/v1/auth/register -H 'Content-Type: application/json' \
     -d '{"username": "alice", "password": "correct-horse-42"}'
TOKEN=$(curl -s -X POST $API/api/v1/auth/login -d 'username=alice&password=correct-horse-42' \
        | python3 -c 'import sys, json; print(json.load(sys.stdin)["access_token"])')
curl -i -X POST $API/api/v1/consultations -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"question": "What are the symptoms of pleural effusion?", "language": "en"}'
curl "$API/api/v1/drugs?name=ibuprofen&limit=1"
```

## External REST services

| Service | Endpoint | Used for |
|---|---|---|
| RunPod Public Endpoint (GLM-5.3) | `POST https://api.runpod.ai/v2/b1dd8hy2hqo1nb/openai/v1/chat/completions` | Generating the answer. OpenAI-compatible JSON (`model`, `messages`, `max_tokens`), Bearer API key |
| openFDA | `GET https://api.fda.gov/drug/label.json` | Drug label data, searched by brand or generic name |

- Errors from these services are mapped to proper status codes: timeout → 504, failure → 502,
  missing API key → 503. openFDA's "no match" (404) becomes our 404.
- Answers are capped at 1024 tokens. URL, model and key are
  configuration (`LLM_API_URL`, `LLM_MODEL`, `LLM_API_KEY`), so any OpenAI-compatible provider can
  be used without code changes.
- No database connection is held while waiting for the LLM.
- openFDA labels are reduced to a short summary (each section trimmed to 600 characters). The drug
  name is validated (`^[A-Za-z0-9][A-Za-z0-9 -]{1,59}$`) so it cannot change the openFDA query.

## Database (Cloud SQL)

Cloud SQL for PostgreSQL 16, Enterprise edition, `db-f1-micro`. Cloud Run connects through the
built-in Cloud SQL connector (Unix socket `/cloudsql/<project>:<region>:cloudmed-db`, authorised by
IAM and encrypted). The instance has no authorised networks, so it cannot be reached directly from
the internet.

```mermaid
erDiagram
    users ||--o{ consultations : owns
    consultations ||--o{ messages : contains
    users {
        bigint id PK
        text username UK
        text password_hash "PBKDF2, never plaintext"
        text role "user or admin"
        timestamptz created_at
    }
    consultations {
        bigint id PK
        bigint user_id FK
        text title
        text language "en or tr"
        timestamptz created_at
        timestamptz updated_at
    }
    messages {
        bigint id PK
        bigint consultation_id FK
        text role "user or assistant"
        text content
        bigint_array sources "knowledge entries used"
        jsonb safety "guardrail results"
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

- **Retrieval:** `knowledge_entries.search` is a generated `tsvector` column with a GIN index. The
  question's stemmed words are combined into an OR query, ranked with `ts_rank`, and the top four
  entries are sent to the LLM, which cites them as `[KB#id]`. Their ids are stored in `messages.sources`.
- **Initialisation:** `app/db_init.py`, run as the Cloud Run job `cloudmed-db-init`, applies
  `db/schema.sql`, sets the role passwords from Secret Manager, loads `data/chest-xray.jsonl` and
  creates the administrator account. Running it again changes nothing that is already in place.
- **Connections:** one psycopg pool per Cloud Run instance (at most 5 connections; 3 instances × 5 stay
  under the `db-f1-micro` limit). If the database is unreachable the API answers 503 instead of hanging.

## Security (Option 2)

All four Option 2 items are implemented and covered by tests (`tests/test_api.py`,
`tests/test_database_policies.py`).

**1. HTTPS.** Cloud Run serves the API only over HTTPS with a Google-managed certificate and
redirects plain HTTP to HTTPS. The API adds `Strict-Transport-Security` and other security headers
to every response (`app/middleware.py`). Connections from the API to Cloud SQL, RunPod and openFDA
are encrypted as well.

**2. Hash-based authentication.** Passwords are stored only as PBKDF2-HMAC-SHA256 hashes with a
random 16-byte salt and 600 000 iterations (`pbkdf2_sha256$600000$<salt>$<hash>`) and are checked
with a constant-time comparison. A login for an unknown username takes as long as one with a wrong
password. After login the client receives a JWT signed with HMAC-SHA256 (HS256), valid for one hour;
the signing key is kept in Secret Manager. Modified, expired or unsigned tokens get 401 (`app/security.py`).

**3. User accounts and access management.** Registration always creates a `user`; only an
administrator can change roles, and administrators cannot change their own role or delete
themselves. The account is read from the database on every request, so role changes and deletions
apply immediately. Missing or invalid token → 401, admin-only operation → 403, someone else's
consultation → 404 (its existence is not revealed). Consultations are private: not even
administrators can read them.

**4. Database secured with role-based policies** (`db/schema.sql`).

| Database role | Allowed | Not allowed |
|---|---|---|
| `postgres` | owns the schema; used only by the initialisation job | never given to the API |
| `cloudmed_app` (used by the API) | `SELECT`, `INSERT`, `DELETE` on its tables, `UPDATE` only on listed columns, the login functions | reading `users.password_hash`, any `CREATE`/`ALTER`/`DROP`/`TRUNCATE`, changing or deleting messages |
| `cloudmed_readonly` (reporting) | the knowledge base and consultation metadata (`id`, `user_id`, `language`, timestamps) | message text, titles, usernames, password hashes, any write |

Row-level security is enabled on all four tables. For each request the API writes the
authenticated user into transaction-local settings (`app.user_id`, `app.role`, see `app/db.py`),
and the policies use them:

| Policy | Rule |
|---|---|
| `consultations_owner`, `messages_owner` | only the owner can see or write the rows |
| `users_select`, `users_update`, `users_delete` | users see their own account; administrators manage all accounts |
| `knowledge_read`, `knowledge_admin_*` | everyone can read; only administrators can write |

Login and registration use `SECURITY DEFINER` functions (`auth_get_user`, `auth_get_user_by_id`,
`auth_register_user`) with a fixed `search_path`, so the API role never reads password hashes directly
and cannot create administrator accounts.

On Google Cloud, the `cloudmed-api` service account has only `roles/cloudsql.client` and read access
to three secrets; the database root password is available only to the `cloudmed-dbinit` account.
The container runs as a non-root user, and requests probing for files such as `/.env` or
`/wp-admin` are rejected.

## Design decisions

| Decision | Reason |
|---|---|
| Cloud Run instead of a virtual machine | Scales to zero, Google manages HTTPS and certificates, nothing to patch |
| Cloud SQL for PostgreSQL | Related data with foreign keys and transactions, database roles and row-level security, built-in full-text search |
| Full-text search instead of a vector database | The knowledge base is small and curated; retrieval stays inside the same managed database |
| LLM through a REST API instead of a local model | No GPU or large model files in the container, so the image is small and starts quickly |
| Secret Manager for all credentials | No secrets in the repository, the image or CI |

## Project structure

```
├── app/
│   ├── main.py              FastAPI app: routers, middleware, error handlers, start-up
│   ├── config.py            settings from environment variables
│   ├── db.py                Cloud SQL connection pool, transactions with the caller's identity
│   ├── security.py          password hashing, JWT, authentication dependencies
│   ├── errors.py            exceptions and their HTTP status codes
│   ├── schemas.py           request and response models
│   ├── middleware.py        security headers, blocking of scanner requests
│   ├── static/              web interface (index.html, app.js, style.css)
│   ├── guard.py             prompt-safety guardrails
│   ├── guard_patterns.json  guardrail patterns (English and Turkish)
│   ├── prompts/             system and task prompts
│   ├── routers/             health, auth, consultations, knowledge, drugs, users
│   ├── services/            llm.py (RunPod), openfda.py, assistant.py (answer pipeline)
│   └── db_init.py           database initialisation
├── db/schema.sql            tables, indexes, roles, grants, row-level security, login functions
├── data/chest-xray.jsonl    knowledge-base seed data
├── tests/                   unit, API and database-policy tests
├── deploy/gcp_deploy.sh     deployment to Google Cloud (Cloud Run)
├── deploy/teardown.sh       deletes the Google Cloud resources
├── deploy/gke/              Kubernetes manifests: db-init job, deployment, service, ingress, HPA
├── deploy/gke_deploy.sh     deployment to GKE + Cloud SQL (private IP)
├── deploy/gke_teardown.sh   deletes the GKE resources
├── deploy/load_test.py      load generator for the autoscaling demo
├── docs/VIDEO_SCRIPT.md     plan for the demo video
├── Dockerfile
└── .github/workflows/ci.yml runs the tests on every push
```

## Deployment on GKE: load balancing and autoscaling (Option 1)

The same container image also runs on **Google Kubernetes Engine** behind a Google load balancer,
with a **Horizontal Pod Autoscaler** that adds API pods when traffic grows and removes them when it
drops. All pods share one **Cloud SQL** database reached over a private IP, so no pod keeps any data.

- **Web app and REST API on GKE:** https://cloudmed.emrecimen.com

```mermaid
flowchart LR
    client["Clients<br/>browsers · load_test.py"]
    subgraph GCP["Google Cloud · project cloudmed-gke-523 · europe-west1"]
        lb["External Application Load Balancer<br/>(GKE Ingress) · static IP · managed TLS cert<br/>health check GET /health"]
        subgraph GKE["GKE cluster cloudmed-cluster · 2 × e2-medium nodes (VMs)"]
            hpa["HorizontalPodAutoscaler<br/>1–4 pods · CPU target 50 %"]
            pods["cloudmed-api pods<br/>FastAPI · stateless"]
            job["Job cloudmed-db-init"]
        end
        sql[("Cloud SQL · PostgreSQL 16<br/>private IP only · TLS")]
        ar["Artifact Registry"]
        cb["Cloud Build"]
        sm["Secret Manager"]
    end
    client -- "HTTPS" --> lb
    lb -- "spreads requests over ready pods" --> pods
    hpa -. "adds / removes pods" .-> pods
    pods -- "VPC private IP :5432" --> sql
    job -- "schema · roles · seed" --> sql
    cb -- "docker build + push" --> ar
    ar --> pods
    sm -. "Kubernetes Secrets" .-> pods
```

| Piece | What it does here |
|---|---|
| GKE Standard cluster | Two `e2-medium` Compute Engine VMs (the nodes) run the pods |
| Deployment `cloudmed-api` | Identical, stateless FastAPI pods; readiness probe `GET /health` (database reachable), liveness probe on the port |
| HorizontalPodAutoscaler | 1 to 4 pods. Adds pods when average CPU exceeds 50 % of the pod's request (200m); removes them 60 s after the load is gone |
| Ingress → external Application Load Balancer | One global static IP for all pods, container-native load balancing (requests go straight to pod IPs), health checks, Google-managed TLS certificate, HTTP → HTTPS redirect |
| Cloud SQL for PostgreSQL 16 | One database for every pod. No public IP: reachable only inside the VPC through private services access (VPC peering); only encrypted connections accepted (`PGSSLMODE=require`) |
| Job `cloudmed-db-init` | Runs `python -m app.db_init` once per deployment with the administrator credentials, which the API pods never receive |
| Secret Manager → Kubernetes Secrets | Generated passwords and keys; the API pods get only `DB_PASSWORD`, `JWT_SECRET`, `LLM_API_KEY` |
| IAM | The nodes run as `cloudmed-gke-nodes`, which can only write logs/metrics and pull images |

**Why the pods can scale freely.** HTTP requests are stateless (JWT in every request) and all
persistent data is in Cloud SQL. A new pod can therefore serve any request immediately, and a
removed pod loses nothing. Each pod keeps at most 5 database connections, so 4 pods use at most 20,
below the limit of the `db-f1-micro` instance; this is why `maxReplicas` is 4.

**Scaling pods versus scaling VMs.** The HPA changes the number of *pods* (containers) on the
existing nodes within seconds. GKE could also change the number of *nodes* (VMs) with the cluster
autoscaler, which takes minutes; the two nodes have room for all four pods, so this project scales
pods only.

### Deploy

```bash
PROJECT_ID=<project-id> DOMAIN=<your.domain> bash deploy/gke_deploy.sh
```

The script enables the APIs, creates the secrets, the private network peering, Cloud SQL, the GKE
cluster, the static IP and the image, runs the database job and applies the manifests in
`deploy/gke/`. Point the domain's DNS `A` record to the printed IP; the certificate becomes Active
15–60 minutes later. Run the script again then to switch on the HTTP → HTTPS redirect.
`deploy/gke_teardown.sh` deletes everything.

Running costs about USD 3 per day (two `e2-medium` nodes, the load balancer, `db-f1-micro`;
the GKE management fee is covered by Google's free-tier credit for one zonal cluster). Between
demos, pause the nodes and the database (about USD 0.70 per day, data is kept):

| Task | Command |
|---|---|
| Pause | `gcloud container clusters resize cloudmed-cluster --node-pool=default-pool --num-nodes=0 --zone=europe-west1-b` and `gcloud sql instances patch cloudmed-db --activation-policy=NEVER` |
| Resume (~5 min) | `gcloud sql instances patch cloudmed-db --activation-policy=ALWAYS` and `gcloud container clusters resize cloudmed-cluster --node-pool=default-pool --num-nodes=2 --zone=europe-west1-b`, then check `kubectl -n cloudmed get pods` and `https://<domain>/health` |

### Demonstrating load balancing and autoscaling

```bash
kubectl -n cloudmed get hpa,pods -o wide -w                                              # terminal 1
python3 deploy/load_test.py https://cloudmed.emrecimen.com --workers 8 --duration 180   # terminal 2
```

`load_test.py` (standard library, same idea as the Lab 11 load test) registers a throw-away account
and logs in from several threads. Each login verifies a 600 000-round PBKDF2 hash, so CPU rises,
the HPA adds pods, and the script's per-pod counts (response header `X-Served-By`, which carries
the pod name) show the load balancer spreading the requests over the new pods. About a minute
after the test ends, the HPA removes the extra pods one by one.

## Run locally and test

You need Python 3.12 and PostgreSQL 15 or newer, for example
`docker run -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=cloudmed postgres:16`.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env          # set the passwords, JWT_SECRET and LLM_API_KEY (RunPod API key)
python -m app.db_init         # schema, roles, policies, seed data, admin account
uvicorn app.main:app --reload # open http://127.0.0.1:8000/docs
```

Run the tests with `pytest`. The API and database tests use the PostgreSQL server above (same
`DB_*` settings as the app) and create throw-away accounts, so use a separate `DB_NAME` to keep
development data clean. The external services are mocked. GitHub Actions runs the same tests on
every push against PostgreSQL 16.

## Deploy to Google Cloud

Requirements: a Google Cloud project with billing, an authenticated `gcloud` CLI (Cloud Shell has
one), and a RunPod API key with credit (RunPod console → Settings → API Keys).

```bash
git clone https://github.com/cankisacik/cloudmed.git && cd cloudmed
PROJECT_ID=<your-project-id> bash deploy/gcp_deploy.sh
```

The script enables the required APIs, creates the secrets, the Cloud SQL instance, the Artifact
Registry repository and the two service accounts, builds the image with Cloud Build, runs the
`cloudmed-db-init` job, deploys the `cloudmed-api` service and checks `/health`. The first run takes
about 15 minutes; run it again after code changes to deploy a new revision.

| Task | Command |
|---|---|
| Admin password | `gcloud secrets versions access latest --secret=cloudmed-admin-password` |
| Service logs | `gcloud run services logs read cloudmed-api --region=europe-west1` |
| SQL console | Cloud Console → SQL → `cloudmed-db` → Cloud SQL Studio (database `cloudmed`) |
| Stop the database, keep the data | `gcloud sql instances patch cloudmed-db --activation-policy=NEVER` |
| Delete all resources | `PROJECT_ID=<id> bash deploy/teardown.sh` |

Costs: Cloud Run scales to zero and a demo stays within its free tier. The `db-f1-micro` Cloud SQL
instance costs about USD 10 per month. GLM-5.3 on RunPod is billed per token (USD 0.77 per
million input tokens, USD 2.42 per million output tokens), well under one cent per answer.

## License

MIT, see [LICENSE](LICENSE).

# CloudMed

[![CI/CD](https://github.com/cankisacik/cloudmed/actions/workflows/ci.yml/badge.svg)](https://github.com/cankisacik/cloudmed/actions/workflows/ci.yml)

CloudMed is a medical question-answering REST API running on Google Cloud. A user asks a health
question; CloudMed finds the most relevant entries in its medical knowledge base, asks a large
language model (Qwen3.8 Flash) to answer using that evidence, and stores the whole consultation in
Cloud SQL. It can also look up official drug information from the openFDA API.

It runs on **Google Kubernetes Engine (GKE)** behind a Google load balancer: a Horizontal Pod
Autoscaler adds API pods when traffic grows and removes them when it drops, and every pod shares one
Cloud SQL for PostgreSQL database reached over a private IP.

Mini project for DSAI 523 – Cloud Computing and Distributed Systems.

- **Web app and REST API:** https://cloudmed.emrecimen.com
- **Interactive API documentation (Swagger UI):** https://cloudmed.emrecimen.com/docs
- **Demo video:** `<YouTube link>`

CloudMed is an educational project and does not replace professional medical advice.

## Team

| Member | Contribution |
|---|---|
| Can Kısacık | External REST services (LLM client for OpenRouter, openFDA client), prompt-safety guardrails, architecture |
| Himmet Emre Çimen | REST API and CRUD endpoints, hash-based authentication, user accounts and access management, tests |
| Ahmetcan Teltik | Cloud SQL database, deployment on Google Cloud, HTTPS, database role-based policies |

## Features

- **Accounts:** registration with an e-mail confirmation code, login with JWT access tokens,
  "Continue with Google" (OAuth 2.0), two roles (`user`, `admin`).
- **Consultations:** ask a question and get an answer grounded in the knowledge base; ask
  follow-up questions in the same thread; list, rename and delete your consultations.
- **Knowledge base:** 94 question–answer pairs about chest X-ray findings (CheXpert labels such as
  pleural effusion, pneumothorax, cardiomegaly), full-text searchable; administrators can add,
  replace and delete entries.
- **Drug lookup:** purpose, indications, warnings and dosage from the openFDA drug label API.
- **Doctor referral and appointments:** for a consultation the LLM recommends a medical specialty
  with an urgency level, a triage summary and questions to ask. The patient picks a doctor from the
  directory, books a free 30-minute slot and receives a confirmation e-mail with a calendar
  invitation. The directory is demo data: the hospitals are real, the doctors are fictional (their
  portraits are stock photos) and no real appointment is made.
- **Guardrails:** prompt-injection detection (English and Turkish wording, also inside base64 text),
  greetings and non-medical questions are answered without calling the LLM, emergencies are
  flagged, e-mail addresses and ID numbers are removed before text leaves the system, and model
  output containing HTML/JavaScript is rejected.
- **Image assessment:** a question can carry one image. Only X-rays and photos of skin problems are
  assessed: the vision model first classifies the image and everything else (CT, ECG, documents,
  ordinary photos, …) is rejected. The image is sent to the LLM with the question and is not stored.
- **Language:** English only. A question in another language is rejected before it reaches the LLM.
- **Web interface:** a landing page, sign-in / sign-up and a chat app in one page (`#/`, `#/login`,
  `#/register`, `#/chat/<id>`): history grouped by date with search, rename and delete, citations
  that open their knowledge-base entry, a drug-facts sheet, a find-a-doctor sheet, an image attachment in the composer, light and dark themes, and layouts for
  desktop and phone. It only calls the REST API and is served from the same HTTPS address under a
  strict Content-Security-Policy. It honours the "reduce motion" and "reduce transparency" settings.
- **Elastic deployment:** 1 to 4 identical API pods behind a load balancer, scaled automatically by
  CPU load; every response names the pod that served it (`X-Served-By` header).

## Architecture

```mermaid
flowchart LR
    client["Clients<br/>browser · Swagger UI · curl · load_test.py"]
    subgraph GCP["Google Cloud · europe-west1"]
        lb["External Application Load Balancer<br/>GKE Ingress · static IP<br/>managed TLS certificate · health check GET /health"]
        subgraph GKE["GKE cluster cloudmed-cluster · 2 × e2-medium nodes (VMs)"]
            hpa["HorizontalPodAutoscaler<br/>1–4 pods · CPU target 50 %"]
            pods["cloudmed-api pods<br/>FastAPI · stateless"]
            job["Job cloudmed-db-init"]
        end
        sql[("Cloud SQL<br/>PostgreSQL 16<br/>private IP only · TLS")]
        sm["Secret Manager"]
        ar["Artifact Registry"]
        cb["Cloud Build"]
    end
    llm["OpenRouter API<br/>Qwen3.8 Flash · REST"]
    openfda["openFDA API<br/>drug labels · REST"]
    google["Google OAuth 2.0<br/>sign-in · REST"]
    smtp["SMTP server<br/>confirmation codes · invitations"]
    gha["GitHub Actions<br/>CI/CD on push to main"]

    client -- "HTTPS" --> lb
    lb -- "spreads requests over ready pods" --> pods
    hpa -. "adds / removes pods" .-> pods
    pods -- "VPC private IP · role cloudmed_app" --> sql
    job -- "schema · roles · policies · seed data" --> sql
    sm -. "Kubernetes Secrets" .-> pods
    sm -. "Kubernetes Secret" .-> job
    cb -- "docker build + push<br/>(gke_deploy.sh)" --> ar
    gha -- "docker push · kubectl apply<br/>keyless (Workload Identity Federation)" --> ar
    ar --> pods
    ar --> job
    pods -- "POST /api/v1/chat/completions" --> llm
    pods -- "GET /drug/label.json" --> openfda
    pods -- "POST /token · GET /userinfo" --> google
    pods -- "STARTTLS" --> smtp
```

| Google Cloud service | What it does here |
|---|---|
| Google Kubernetes Engine (Standard, zonal) | Two `e2-medium` Compute Engine VMs (the nodes) run the containers (pods) |
| Deployment `cloudmed-api` | Identical, stateless FastAPI pods; readiness probe `GET /health` (database reachable), liveness probe on the port |
| HorizontalPodAutoscaler | 1 to 4 pods; adds pods when average CPU exceeds 50 % of a pod's request, removes them about a minute after the load is gone |
| Ingress → external Application Load Balancer | One global static IP for all pods, container-native load balancing (straight to pod IPs), health checks, Google-managed TLS certificate, HTTP → HTTPS redirect |
| Cloud SQL for PostgreSQL 16 | Stores accounts, consultations, messages and the knowledge base; full-text search; row-level security; no public IP |
| Job `cloudmed-db-init` | Initialises the database (`python -m app.db_init`) with administrator credentials the API never receives |
| Secret Manager | Database passwords, JWT signing key, OpenRouter API key and admin password; copied into two Kubernetes Secrets (one for the API, one for the job) |
| Artifact Registry | Stores the Docker images, tagged with the git commit; built by GitHub Actions on every push to `main` (CI/CD) or by Cloud Build when `deploy/gke_deploy.sh` runs |
| Workload Identity Federation | Lets GitHub Actions act as the `cloudmed-github-deployer` service account without any stored key (see [CI/CD](#cicd)) |
| VPC + IAM | Private services access (VPC peering) to Cloud SQL; the nodes run as a service account that can only pull images and write logs/metrics |

How a question is answered:

```mermaid
sequenceDiagram
    participant C as Client
    participant LB as Load balancer
    participant API as API pod (FastAPI)
    participant DB as Cloud SQL
    participant LLM as OpenRouter (Qwen3.8 Flash)
    C->>LB: POST /api/v1/consultations with Bearer token (HTTPS)
    LB->>API: forward to one ready pod
    API->>DB: load the account and its current role
    API->>API: input guardrails (422 if rejected)
    opt an image is attached
        API->>LLM: is it an X-ray, a skin photo or something else?
        LLM-->>API: one word (422 unless xray or skin)
    end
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
| REST API for the application domain, REST-conformant responses | 35 endpoints over 8 resources with `GET`, `POST`, `PUT`, `PATCH`, `DELETE`; status codes 200, 201 with `Location`, 202, 204, 400, 401 with `WWW-Authenticate`, 403, 404, 409, 422, 429, 502, 503, 504; pagination; OpenAPI document generated from the code | `app/routers/`, `app/schemas.py`, `app/errors.py` |
| External REST services | OpenRouter API serving Qwen3.8 Flash for the answers and referrals; openFDA for drug information; Google OAuth 2.0 / OpenID Connect for sign-in | `app/services/llm.py`, `app/services/openfda.py`, `app/services/google.py` |
| Cloud database | Cloud SQL for PostgreSQL 16 with seven related tables, full-text search and a connection pool | `db/schema.sql`, `app/db.py`, `app/services/assistant.py` |
| Documentation | Docstrings in every module and function, commented SQL, Kubernetes manifests, Dockerfile and scripts, this README | whole repository |
| Option 1 | Kubernetes load balancing and autoscaling on GKE: load balancer in front of 1–4 pods, Horizontal Pod Autoscaler, shared Cloud SQL over a private IP, demonstrated with a load test | see [Load balancing and autoscaling](#load-balancing-and-autoscaling-option-1), `deploy/gke/` |
| Option 2 | All four items: HTTPS, hash-based authentication, user accounts and access management, database secured with role-based policies | see [Security](#security-option-2) |

We use **FastAPI** instead of Flask (the guide allows another framework when the team has
experience with it). FastAPI also generates the OpenAPI specification and the Swagger UI.

## REST API

Interactive documentation is served at `/docs`. Access: **public** = no login, **user** = any
logged-in user, **admin** = administrators only.

| Method | Path | Access | Description | Success | Errors |
|---|---|---|---|---|---|
| GET | `/health` | public | Service and database status | 200 | 503 |
| POST | `/api/v1/auth/register` | public | Create an account (role `user`) and e-mail a confirmation code | 201 | 409, 422, 502 |
| POST | `/api/v1/auth/verify-email` | public | Confirm the e-mail address with the 6-digit code | 200 | 400, 422, 429 |
| POST | `/api/v1/auth/resend-code` | public | E-mail a new code (at most one per minute) | 202 | 422, 429, 502, 503 |
| POST | `/api/v1/auth/login` | public | Username or e-mail and password (form) → JWT | 200 | 401, 403, 422 |
| GET | `/api/v1/auth/me` | user | Current account | 200 | 401 |
| GET | `/api/v1/auth/providers` | public | Which sign-in options this server offers | 200 | |
| GET | `/api/v1/auth/google/start` | public | Redirect to Google's sign-in page | 307 | 503 |
| GET | `/api/v1/auth/google/callback` | public | Google redirects back here; ends on the web page with a JWT | 303 | |
| POST | `/api/v1/consultations` | user | Ask a question, optionally with an `image` (X-ray or skin photo), creating a consultation | 201 | 401, 422, 502, 503, 504 |
| GET | `/api/v1/consultations` | user | List own consultations (`limit`, `offset`) | 200 | 401, 422 |
| GET | `/api/v1/consultations/{id}` | user | One consultation with all messages | 200 | 401, 404 |
| POST | `/api/v1/consultations/{id}/messages` | user | Follow-up question, optionally with an `image` (history is sent to the LLM) | 201 | 401, 404, 422, 502, 503, 504 |
| PATCH | `/api/v1/consultations/{id}` | user | Rename | 200 | 401, 404, 422 |
| DELETE | `/api/v1/consultations/{id}` | user | Delete with its messages | 204 | 401, 404 |
| POST | `/api/v1/consultations/{id}/referral` | user | The LLM recommends a specialty, urgency, triage summary and questions | 201 | 401, 404, 422, 502, 503, 504 |
| GET | `/api/v1/consultations/{id}/referral` | user | The stored referral | 200 | 401, 404 |
| GET | `/api/v1/doctors` | public | Doctor directory (`specialty`, `title`, `hospital_id`) | 200 | 422 |
| GET | `/api/v1/doctors/{id}` | public | One doctor with CV | 200 | 404 |
| GET | `/api/v1/doctors/{id}/slots` | public | Free 30-minute appointment times of the next 14 days | 200 | 404 |
| POST | `/api/v1/appointments` | user | Book a free slot; e-mails a confirmation with a calendar invitation | 201 | 401, 404, 409, 422 |
| GET | `/api/v1/appointments` | user | Own appointments, next first | 200 | 401 |
| GET | `/api/v1/appointments/{id}` | user | One appointment | 200 | 401, 404 |
| GET | `/api/v1/appointments/{id}/invite` | user | Calendar file (`text/calendar`) | 200 | 401, 404 |
| DELETE | `/api/v1/appointments/{id}` | user | Cancel; the slot is free again | 204 | 401, 404 |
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
`{"detail": "..."}`; questions rejected by the guardrails also return the safety verdict. Every
response carries `X-Served-By: <pod name>`. A new password account answers 403 at login until its
e-mail address is confirmed; a server without a mail service (`SMTP_HOST` unset) confirms accounts
immediately, and one without a Google OAuth client answers 503 on `/google/start`.

```bash
API=https://cloudmed.emrecimen.com
curl -i -X POST $API/api/v1/auth/register -H 'Content-Type: application/json' \
     -d '{"username": "alice", "password": "correct-horse-42", "email": "alice@example.com"}'
# if the server e-mails confirmation codes, enter the code before logging in:
curl -X POST $API/api/v1/auth/verify-email -H 'Content-Type: application/json' \
     -d '{"username": "alice", "code": "123456"}'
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
| OpenRouter (Qwen3.8 Flash) | `POST https://openrouter.ai/api/v1/chat/completions` | Generating the answer and the referral, classifying and assessing an attached image (vision input). OpenAI-compatible JSON (`model`, `messages`, `max_tokens`), Bearer API key |
| openFDA | `GET https://api.fda.gov/drug/label.json` | Drug label data, searched by brand or generic name |
| Google OAuth 2.0 / OpenID Connect | `POST https://oauth2.googleapis.com/token`, `GET https://openidconnect.googleapis.com/v1/userinfo` | "Continue with Google": the authorization code is exchanged and the profile is read on the server |

- Errors from these services are mapped to proper status codes: timeout → 504, failure → 502,
  missing API key → 503. openFDA's "no match" (404) becomes our 404.
- Answers are capped at 1024 tokens. Any OpenAI-compatible provider works: the URL and model
  default to `DEFAULT_LLM_API_URL` / `DEFAULT_LLM_MODEL` in `app/config.py` (overridable with
  `LLM_API_URL` / `LLM_MODEL`, e.g. in a local `.env`), and the key comes from `LLM_API_KEY`. On GKE
  the URL and model ship with the image, so changing them in `app/config.py` and merging to `main`
  deploys the new model; the key lives in Secret Manager (`cloudmed-llm-api-key`).
- An image is sent as a data URL in the `image` field of the question (JPEG, PNG or WebP, at most 4 MB;
  the web page scales it down to 1568 pixels first). The API checks the file signature, then asks the
  model for one word, `xray`, `skin` or `other`, and answers 422 unless it is one of the first two
  (anything unexpected counts as `other`). Only then is the image sent with the question for the
  assessment, which describes what is visible and names possibilities, never a diagnosis.
- No database connection is held while waiting for the LLM.
- openFDA labels are reduced to a short summary (each section trimmed to 600 characters). The drug
  name is validated (`^[A-Za-z0-9][A-Za-z0-9 -]{1,59}$`) so it cannot change the openFDA query.

- Google sign-in is the authorization-code flow, done entirely on the server (`app/services/google.py`),
  so the page loads no third-party script and its Content-Security-Policy stays `default-src 'self'`.
  A random `state` travels to Google and back and must match an HttpOnly cookie. The account is found
  by Google's user id, else by the Google-verified e-mail address, else it is created. Google only
  accepts the redirect addresses registered for the OAuth client:
  `https://cloudmed.emrecimen.com/api/v1/auth/google/callback` and, for local runs, the same path on
  `http://127.0.0.1:8000` and `http://localhost:8000`.
- The referral is a second LLM call with its own prompt (`app/prompts/referral_task.txt`); the model
  may only choose one of the specialty codes of `app/services/directory.py`.

### E-mail

Confirmation codes and appointment confirmations are sent over SMTP (`app/services/mail.py`); Google
Cloud has no mail service of its own. Any provider works; the team uses a Gmail account with an app
password (`smtp.gmail.com`, port 587, STARTTLS). The password is never sent over an unencrypted
connection, the mail server's certificate is verified, and failures become 502/503 like those of the
other external services. An appointment mail carries the calendar invitation as a `text/calendar`
part (mail apps show Yes/No buttons) and as an `.ics` attachment. Whether a message lands in the
inbox or in spam is decided by the sender's domain: use a provider that signs the mail (DKIM) for
the `MAIL_FROM` domain. Without `SMTP_HOST` no mail is sent: new accounts need no code and a booking
is confirmed on screen only.

## Database (Cloud SQL)

Cloud SQL for PostgreSQL 16, Enterprise edition, `db-f1-micro`, outside the cluster so that every
pod uses the same data. The instance has **no public IP**: through private services access (VPC
peering) it gets an address inside the project's VPC, and the pods connect to that private IP on
port 5432. The instance accepts encrypted connections only, and the pods require TLS
(`PGSSLMODE=require`).

```mermaid
erDiagram
    users ||--o{ consultations : owns
    consultations ||--o{ messages : contains
    users ||--o{ appointments : books
    hospitals ||--o{ doctors : employs
    doctors ||--o{ appointments : receives
    consultations |o--o{ appointments : "referred from"
    users {
        bigint id PK
        text username UK
        text password_hash "PBKDF2, never plaintext"
        text role "user or admin"
        text email UK "confirmed with a 6-digit code"
        timestamptz email_verified_at
        text google_sub UK "Google account id"
        timestamptz created_at
    }
    consultations {
        bigint id PK
        bigint user_id FK
        text title
        text language "en"
        jsonb referral "specialty, urgency, triage summary"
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
    hospitals {
        bigint id PK
        text code UK
        text name
        text city
        text address
        float latitude
        float longitude
    }
    doctors {
        bigint id PK
        text code UK
        bigint hospital_id FK
        text full_name
        text title "professor, specialist, surgeon, general_practitioner"
        text specialty
        jsonb education
        jsonb experience
        smallint_array weekdays "clinic days"
        time day_start
        time day_end
    }
    appointments {
        bigint id PK
        bigint user_id FK
        bigint doctor_id FK
        bigint consultation_id FK
        timestamptz starts_at "unique per doctor"
        jsonb triage "copy of the referral"
        timestamptz created_at
    }
```

- **Retrieval:** `knowledge_entries.search` is a generated `tsvector` column with a GIN index. The
  question's stemmed words are combined into an OR query, ranked with `ts_rank`, and the top four
  entries are sent to the LLM, which cites them as `[KB#id]`. Their ids are stored in `messages.sources`.
- **Initialisation:** `app/db_init.py`, run as the Kubernetes Job `cloudmed-db-init` on every
  deployment, applies `db/schema.sql`, sets the role passwords from Secret Manager, loads
  `data/chest-xray.jsonl` and the doctor directory (`data/doctors.json`) and creates the administrator account. Running it again changes nothing
  that is already in place.
- **Appointments:** free times are derived from a doctor's clinic days and hours on request; only
  booked slots are rows, and `UNIQUE (doctor_id, starts_at)` makes a double booking fail in the
  database itself (→ 409).
- **Connections:** one psycopg pool per pod (at most 5 connections; 4 pods × 5 = 20 stay under the
  `db-f1-micro` limit, which is why the autoscaler stops at 4). If the database is unreachable the
  API answers 503 instead of hanging, and the pod is taken out of the load balancer until it is ready again.

## Load balancing and autoscaling (Option 1)

**Why the pods can scale freely.** HTTP requests are stateless (a JWT in every request) and all
persistent data is in Cloud SQL. A new pod can therefore serve any request immediately, and a
removed pod loses nothing.

| Kubernetes object | Settings (`deploy/gke/`) |
|---|---|
| Deployment `cloudmed-api` | CPU request 150m (four pods fit on the two nodes), limit 1 CPU; rolling updates with no unavailable pod; runs as a non-root user |
| Service + BackendConfig | Container-native load balancing (network endpoint groups); health check `GET /health` every 10 s; 30 s connection draining when a pod is removed |
| Ingress + ManagedCertificate + FrontendConfig | External Application Load Balancer on the static IP `cloudmed-ip`, certificate for `cloudmed.emrecimen.com`, HTTP → HTTPS redirect |
| HorizontalPodAutoscaler | `minReplicas: 1`, `maxReplicas: 4`, target 50 % average CPU utilisation; scale up at once (up to +2 pods per 15 s), scale down after 60 s (1 pod per 30 s) |

The load balancer exists even with one pod: it is the single public entry point and health-checks
the pods. When the HPA adds pods, the load balancer starts sending them requests as soon as they are ready.

**Scaling pods versus scaling VMs.** The HPA changes the number of *pods* (containers) on the
existing nodes within seconds. GKE could also change the number of *nodes* (VMs) with the cluster
autoscaler, which takes minutes; the two nodes have room for all four pods, so CloudMed scales pods only.

### Demonstration

```bash
while true; do clear; date +%T; kubectl -n cloudmed get hpa,pods -o wide; sleep 2; done   # terminal 1 (Ctrl+C to stop)
python3 deploy/load_test.py https://cloudmed.emrecimen.com --workers 8 --duration 180   # terminal 2
```

`kubectl get` accepts `-w` with a single resource type only, so terminal 1 refreshes the HPA and the
pods together every 2 s instead. `load_test.py` needs Python 3.10 or newer (macOS's `/usr/bin/python3` is 3.9).

`load_test.py` (standard library, same idea as the Lab 11 load test) registers a throw-away account
and logs in from several threads. Each login verifies a 600 000-round PBKDF2 hash, so CPU rises,
the HPA adds pods, and the script's per-pod counts (from the `X-Served-By` header) show the load
balancer spreading the requests over the new pods. About a minute after the test ends, the HPA
removes the extra pods one by one.

Measured on 3 December 2026 (8 workers, 150 s, all 406 requests answered 200):

| Time | Pods | Throughput | Mean latency |
|---|---|---|---|
| 0–25 s | 1 | ~1.2 logins/s | ~6 s |
| 30–50 s | 2 → 3 → 4 (CPU 497 % of target) | rising | falling |
| 50–150 s | 4 | ~3.2 logins/s | ~2.5 s |
| after the test | 4 → 3 → 2 → 1 within ~2 minutes | | |

## Security (Option 2)

All four Option 2 items are implemented and covered by tests (`tests/test_api.py`,
`tests/test_database_policies.py`).

**1. HTTPS.** The load balancer serves `cloudmed.emrecimen.com` with a Google-managed certificate
and redirects plain HTTP to HTTPS (301). The API adds `Strict-Transport-Security` and other security
headers to every response (`app/middleware.py`). Connections from the pods to Cloud SQL (TLS
required, private network), OpenRouter and openFDA are encrypted as well.

**2. Hash-based authentication.** Passwords are stored only as PBKDF2-HMAC-SHA256 hashes with a
random 16-byte salt and 600 000 iterations (`pbkdf2_sha256$600000$<salt>$<hash>`) and are checked
with a constant-time comparison. A login for an unknown username takes as long as one with a wrong
password. After login the client receives a JWT signed with HMAC-SHA256 (HS256), valid for one hour;
the signing key is kept in Secret Manager. Modified, expired or unsigned tokens get 401 (`app/security.py`).

**3. User accounts and access management.** Registration always creates a `user`; only an
administrator can change roles, and administrators cannot change their own role or delete
themselves. The account is read from the database on every request, so role changes and deletions
apply immediately. A password account must confirm its e-mail address with a 6-digit code (valid
for 15 minutes, stored only as an HMAC, locked after five wrong guesses → 429) and gets 403 at
login until then; a Google account is already verified by Google. Missing or invalid token → 401, admin-only operation → 403, someone else's
consultation → 404 (its existence is not revealed). Consultations are private: not even
administrators can read them.

**4. Database secured with role-based policies** (`db/schema.sql`).

| Database role | Allowed | Not allowed |
|---|---|---|
| `postgres` | owns the schema; used only by the initialisation job | never given to the API |
| `cloudmed_app` (used by the API) | `SELECT`, `INSERT`, `DELETE` on its tables, `UPDATE` only on listed columns, the login functions | reading `users.password_hash`, any `CREATE`/`ALTER`/`DROP`/`TRUNCATE`, changing or deleting messages |
| `cloudmed_readonly` (reporting) | the knowledge base, the doctor directory, consultation metadata (`id`, `user_id`, `language`, timestamps) and appointment metadata (`id`, `doctor_id`, times) | message text, titles, usernames, password hashes, who booked an appointment and its triage text, any write |

Row-level security is enabled on all seven tables. For each request the API writes the
authenticated user into transaction-local settings (`app.user_id`, `app.role`, see `app/db.py`),
and the policies use them:

| Policy | Rule |
|---|---|
| `consultations_owner`, `messages_owner` | only the owner can see or write the rows |
| `appointments_owner` | only the patient can see, book or cancel; a booking may only refer to the patient's own consultation |
| `hospitals_read`, `doctors_read` | everyone can read the directory; no role has a write grant |
| `users_select`, `users_update`, `users_delete` | users see their own account; administrators manage all accounts |
| `knowledge_read`, `knowledge_admin_*` | everyone can read; only administrators can write |

Login and registration use `SECURITY DEFINER` functions (`auth_get_user`, `auth_get_user_by_id`,
`auth_register_user`, `auth_find_login`, `auth_set_email_code`, `auth_confirm_email`, `auth_google_login`) with a fixed `search_path`, so the API role never reads password hashes directly
and cannot create administrator accounts.

On Google Cloud, the secrets are split into two Kubernetes Secrets: the API pods receive only the
`cloudmed_app` password, the JWT key, the OpenRouter key and, if configured, the mail and Google OAuth credentials; the database root and admin passwords go
only to the initialisation job. The nodes run as the `cloudmed-gke-nodes` service account, which can
only pull images and write logs and metrics. The database has no public IP. The containers run as a
non-root user without privilege escalation and with all Linux capabilities dropped, and requests
probing for files such as `/.env` or `/wp-admin` are rejected.

## Design decisions

| Decision | Reason |
|---|---|
| GKE instead of Cloud Run or a single VM | An explicit load balancer, health checks and a Horizontal Pod Autoscaler (Option 1); new pods start in seconds on VMs that Google manages |
| Cloud SQL outside the cluster | One database shared by every pod, so pods stay stateless; Google runs, patches and backs up PostgreSQL |
| Private IP for Cloud SQL | The database cannot be reached from the internet; pods connect directly inside the VPC, with no proxy container |
| Scale pods, not VMs | Pods start in seconds, VMs in minutes; two nodes have room for the maximum of four pods |
| CPU as the scaling metric | Built into Kubernetes; logins (PBKDF2) make CPU a good signal of load for this API |
| Cloud SQL for PostgreSQL | Related data with foreign keys and transactions, database roles and row-level security, built-in full-text search |
| Full-text search instead of a vector database | The knowledge base is small and curated; retrieval stays inside the same managed database |
| LLM through a REST API instead of a local model | No GPU or large model files in the container, so the image is small and pods start quickly |
| Secret Manager for all credentials | No secrets in the repository, the image or CI |
| Workload Identity Federation for CI/CD | GitHub Actions gets a short-lived Google token per run; there is no service-account key to leak or rotate |

## Project structure

```
├── app/
│   ├── main.py              FastAPI app: routers, middleware, error handlers, start-up
│   ├── config.py            settings from environment variables
│   ├── db.py                Cloud SQL connection pool, transactions with the caller's identity
│   ├── security.py          password hashing, JWT, authentication dependencies
│   ├── errors.py            exceptions and their HTTP status codes
│   ├── schemas.py           request and response models
│   ├── middleware.py        security headers, X-Served-By, blocking of scanner requests
│   ├── static/              web interface (index.html, app.js, style.css, logo.png, doctors/ portraits)
│   ├── guard.py             prompt-safety guardrails
│   ├── guard_patterns.json  guardrail patterns (medical keywords; injection wording in English and Turkish)
│   ├── prompts/             system and task prompts
│   ├── routers/             health, auth, consultations, doctors, appointments, knowledge, drugs, users
│   ├── services/            llm.py (OpenRouter), openfda.py, google.py (OAuth), mail.py (SMTP), assistant.py (answers),
│   │                        referral.py (specialty recommendation), directory.py (doctors, slots), invite.py (calendar files)
│   └── db_init.py           database initialisation
├── db/schema.sql            tables, indexes, roles, grants, row-level security, login functions
├── data/chest-xray.jsonl    knowledge-base seed data
├── data/doctors.json        demo doctor directory: real hospitals, fictional doctors
├── tests/                   unit, API and database-policy tests
├── deploy/gke/              Kubernetes manifests: db-init job, deployment, service, ingress, autoscaler
├── deploy/gke_deploy.sh     deployment to GKE + Cloud SQL (infrastructure + first release)
├── deploy/gke_sync_secrets.sh  Secret Manager → Kubernetes Secrets, restarts the pods
├── deploy/gke_cicd_setup.sh keyless GitHub Actions → GKE access (Workload Identity Federation)
├── deploy/gke_teardown.sh   deletes the Google Cloud resources
├── deploy/load_test.py      load generator for the autoscaling demo
├── docs/VIDEO_SCRIPT.md     plan for the demo video
├── Dockerfile
├── ruff.toml                linter rules
├── CLAUDE.md                guide for AI coding agents working on this repository
└── .github/workflows/ci.yml CI/CD: checks on every push, deployment to GKE on every push to main
```

## Run locally and test

You need Python 3.12 and PostgreSQL 15 or newer, for example
`docker run -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=cloudmed postgres:16`.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env          # set the passwords, JWT_SECRET and LLM_API_KEY (OpenRouter API key)
python -m app.db_init         # schema, roles, policies, seed data, admin account
uvicorn app.main:app --reload # open http://127.0.0.1:8000/docs
```

E-mail and Google sign-in are optional: with `SMTP_HOST` and `GOOGLE_CLIENT_ID` left empty in `.env`,
new accounts need no confirmation code and the Google button reports that it is not configured.

Run the tests with `pytest`. The API and database tests use the PostgreSQL server above (same
`DB_*` settings as the app) and create throw-away accounts, so use a separate `DB_NAME` to keep
development data clean. The external services are mocked. GitHub Actions runs the same tests on
every push against PostgreSQL 16 (see [CI/CD](#cicd)). Lint with `pip install ruff && ruff check .`.

## Deploy to Google Cloud

Requirements: a Google Cloud project with billing, `gcloud` (logged in), `kubectl` and
`gke-gcloud-auth-plugin` (Cloud Shell has all three), a domain whose DNS you control, and an
OpenRouter API key with credit (https://openrouter.ai/keys).

```bash
git clone https://github.com/cankisacik/cloudmed.git && cd cloudmed
PROJECT_ID=<your-project-id> DOMAIN=<your.domain> bash deploy/gke_deploy.sh
```

The script enables the required APIs, creates the secrets, the private network peering, the Cloud
SQL instance, the GKE cluster, the static IP and the node service account, builds the image with
Cloud Build, runs the `cloudmed-db-init` job, applies the manifests in `deploy/gke/` and checks
`/health`. The first run takes about 20 minutes. Point the domain's DNS `A` record to the printed IP;
the certificate becomes Active 15–60 minutes later, and running the script again then switches on
the HTTP → HTTPS redirect. After that, run `deploy/gke_cicd_setup.sh` once (see [CI/CD](#cicd)):
from then on every merge to `main` deploys itself, and the script is only needed again for
infrastructure changes.

| Task | Command |
|---|---|
| Admin password | `gcloud secrets versions access latest --secret=cloudmed-admin-password` |
| Set or rotate the OpenRouter key | see [Configuration and secrets](#configuration-and-secrets), then `PROJECT_ID=<id> bash deploy/gke_sync_secrets.sh` |
| Copy any changed secret into the cluster | `PROJECT_ID=<id> bash deploy/gke_sync_secrets.sh` (restarts the pods) |
| Pods and autoscaler | `kubectl -n cloudmed get hpa,pods -o wide` |
| API logs | `kubectl -n cloudmed logs -l app=cloudmed-api --prefix --tail=50` |
| SQL console | Cloud Console → SQL → `cloudmed-db` → Cloud SQL Studio (database `cloudmed`) |
| Pause (data kept) | `gcloud container clusters resize cloudmed-cluster --node-pool=default-pool --num-nodes=0 --zone=europe-west1-b` and `gcloud sql instances patch cloudmed-db --activation-policy=NEVER` |
| Resume (~5 min) | `gcloud sql instances patch cloudmed-db --activation-policy=ALWAYS` and `gcloud container clusters resize cloudmed-cluster --node-pool=default-pool --num-nodes=2 --zone=europe-west1-b`; if something was merged while paused, re-run the latest `deploy` job (Actions tab) |
| Re-run a skipped deployment | Actions tab → latest CI/CD run on `main` → Re-run `deploy`, or `gh run rerun <run-id> --job <deploy-job-id>` |
| Delete all resources | `PROJECT_ID=<id> bash deploy/gke_teardown.sh` |

Costs (europe-west1 list prices): about USD 3 per day while running — two `e2-medium` nodes
(USD 1.77), the load balancer (USD 0.60), `db-f1-micro` (USD 0.25), node IPs and disks (USD 0.38).
The GKE management fee is covered by Google's free-tier credit for one zonal cluster. Paused, it costs
about USD 0.70 per day. Qwen3.8 Flash on OpenRouter is billed per token (USD 0.15 per million input tokens, USD 0.47 per million output tokens), well under one cent per answer.

## Configuration and secrets

There are two separate places for settings, and nothing copies one into the other:

| Where | What | Who reads it |
|---|---|---|
| `.env` on your machine (template: `.env.example`) | your own local values: database passwords, `JWT_SECRET`, your `LLM_API_KEY`, optionally `SMTP_*` and `GOOGLE_CLIENT_*` | only the app you run locally. `.env` is git-ignored and excluded from the image and Cloud Build (`.gitignore`, `.dockerignore`, `.gcloudignore`), so it never leaves your machine |
| Secret Manager in the Google Cloud project | the production values: `cloudmed-db-*-password`, `cloudmed-jwt-secret`, `cloudmed-admin-password`, `cloudmed-llm-api-key`, and optionally `cloudmed-smtp-host`, `cloudmed-smtp-username`, `cloudmed-smtp-password`, `cloudmed-google-client-id`, `cloudmed-google-client-secret` | the cluster, after `deploy/gke_sync_secrets.sh` copies them |

```
Secret Manager ──deploy/gke_sync_secrets.sh──▶ Kubernetes Secrets ──envFrom──▶ pod environment variables
```

- The containers have no `.env` file: `app/config.py` reads plain environment variables, which
  Kubernetes fills from the two Secrets (`cloudmed-api-secrets` for the API pods,
  `cloudmed-dbinit-secrets` for the db-init job). Non-secret settings (LLM URL and model) are
  defaults in `app/config.py` and ship with the image.
- **E-mail and Google sign-in are optional in production.** Without their five secrets both stay
  switched off and everything else works. The mail server's host name is stored next to its
  password (not in the manifest), so a pod never has `SMTP_HOST` without the credentials: mail is
  either fully configured or off.
- **CI/CD never handles secrets.** The image contains none, and the deployer account can read
  neither Secret Manager nor the Kubernetes Secrets in the cluster, so a merge never changes a secret,
  and a new secret value does not need a merge.
- **Run `deploy/gke_sync_secrets.sh` only when a secret is created or changed**, not after every
  merge: the Kubernetes Secrets stay in the cluster, and new pods pick them up by themselves. Anyone
  with the Secret Manager Secret Accessor role can run it, from their machine or Cloud Shell; the
  cluster must be running.

```bash
# set or rotate the OpenRouter key (paste it, press Enter; nothing is echoed), then copy it into the cluster
read -rs KEY && printf '%s' "$KEY" | gcloud secrets versions add cloudmed-llm-api-key --data-file=- --project=cloudmed-gke-523 && unset KEY
PROJECT_ID=cloudmed-gke-523 bash deploy/gke_sync_secrets.sh

# switch on e-mail and Google sign-in (optional): create the five secrets, then copy them into the cluster
for NAME in cloudmed-smtp-host cloudmed-smtp-username cloudmed-smtp-password cloudmed-google-client-id cloudmed-google-client-secret; do
  echo "$NAME:"; read -rs V && printf '%s' "$V" | gcloud secrets create "$NAME" --replication-policy=automatic --data-file=- --project=cloudmed-gke-523; unset V
done
PROJECT_ID=cloudmed-gke-523 bash deploy/gke_sync_secrets.sh

# use the team's key locally without printing it (only for real LLM calls; tests fake the LLM)
echo "LLM_API_KEY=$(gcloud secrets versions access latest --secret=cloudmed-llm-api-key --project=cloudmed-gke-523)" >> .env
```

## CI/CD

Every push and pull request runs [`.github/workflows/ci.yml`](.github/workflows/ci.yml) on GitHub
Actions. Every push to `main` — a merged pull request or a direct push — that passes all checks is
deployed to GKE automatically.

```mermaid
flowchart LR
  push["git push / merged PR"] --> lint["lint<br/>ruff"]
  push --> test["test<br/>pytest + PostgreSQL 16"]
  push --> deps["dependencies<br/>pip-audit"]
  push --> k8s["manifests<br/>kubeconform"]
  push --> img["image<br/>docker build + Trivy"]
  lint & test & deps & k8s & img -->|"all green, branch main"| deploy
  subgraph deploy["deploy (main only)"]
    direction TB
    auth["sign in to Google Cloud<br/>Workload Identity Federation"] --> build["build + push image<br/>Artifact Registry, tag = commit"]
    build --> dbinit["db-init job<br/>(idempotent schema)"]
    dbinit --> roll["rolling update<br/>maxSurge 1, maxUnavailable 0"]
    roll --> smoke["smoke test<br/>https://…/health"]
    smoke -->|fails| undo["kubectl rollout undo"]
  end
```

| Job | What it checks |
|---|---|
| `lint` | [ruff](https://docs.astral.sh/ruff/) static analysis with the rules in `ruff.toml` |
| `test` | the whole pytest suite against a real PostgreSQL 16 server, including the row-level-security policies |
| `dependencies` | [pip-audit](https://github.com/pypa/pip-audit): known vulnerabilities in the pinned Python packages |
| `manifests` | [kubeconform](https://github.com/yannh/kubeconform): `deploy/gke/*.yaml` against the Kubernetes and GKE CRD schemas |
| `image` | the Docker image builds, and [Trivy](https://trivy.dev) finds no fixable HIGH or CRITICAL vulnerability in it |
| `deploy` | `main` only, after all checks: builds and pushes the image, runs the `cloudmed-db-init` job, rolls the pods to the new image, smoke-tests `https://cloudmed.emrecimen.com/health`, and rolls back if the rollout or the smoke test fails |

**Zero-downtime deployment.** The Deployment's rolling update starts one new pod at a time and stops an
old pod only after the new one passes its readiness probe, so the load balancer always has a healthy pod.
`X-Served-By` shows the switch from old to new pod names.

**Keyless access to Google Cloud.** GitHub Actions has no Google credentials stored anywhere. Each run
asks GitHub for a signed OIDC token, and Google's Security Token Service exchanges it for a short-lived
token of the `cloudmed-github-deployer` service account — only if the token was issued for this
repository (by numeric id) and for `refs/heads/main`. That account can only push images to the
`cloudmed` Artifact Registry repository and manage Kubernetes objects through the custom role
`cloudmedDeployer`: Kubernetes Engine Developer (`roles/container.developer`) without the
`container.secrets.*` permissions. It can read neither Secret Manager nor the Kubernetes Secrets
(the Deployment only references them by name), and it cannot change IAM or infrastructure.
One-time setup, after `gke_deploy.sh`:

```bash
PROJECT_ID=<your-project-id> bash deploy/gke_cicd_setup.sh
```

**What a deployment changes, and what it does not.**

| Change | How it reaches production |
|---|---|
| Application code, prompts, guardrails, LLM URL/model (`app/config.py`), web interface | merge to `main` → new image → rolling update |
| Database schema, roles, policies, seed data (`db/schema.sql`, `data/`) | merge to `main` → `cloudmed-db-init` job (idempotent: `CREATE … IF NOT EXISTS`, `CREATE OR REPLACE`) |
| `deploy/gke/20-deployment.yaml`, `21-service.yaml`, `30-hpa.yaml` | merge to `main` → `kubectl apply` |
| Secrets (passwords, JWT key, OpenRouter key) | not by CI/CD: Secret Manager, then `deploy/gke_sync_secrets.sh` (see [Configuration and secrets](#configuration-and-secrets)) |
| Ingress, certificate, namespace, cluster, Cloud SQL, IP, IAM | not by CI/CD: `deploy/gke_deploy.sh` |
| Workload Identity Federation, deployer account | not by CI/CD: `deploy/gke_cicd_setup.sh` |

While the cluster is paused (0 nodes) the `deploy` job skips the deployment with a warning; after
resuming, re-run the job from the Actions tab.

**Development workflow: always a branch and a pull request, never a direct push to `main`.**

```bash
git fetch origin && git switch -c my-change origin/main   # branch from the latest main
# ... commit ...
git push -u origin my-change && gh pr create --base main   # open a pull request
```

The five checks run on the pull request before anything reaches `main`, a teammate reviews it, and
merging deploys. A direct push to `main` skips both: the code lands in `main` even if a check then
fails, nobody reviews it, and because every green push to `main` deploys, it goes straight to
production. Pull requests also keep the record of who changed what and why. AI agents working on
this repository follow the same rule (see [`CLAUDE.md`](CLAUDE.md)) and warn you if you start on `main`.

Run the same checks locally before pushing:

```bash
pip install ruff==0.17.6 pip-audit==2.10.1
ruff check .                                              # lint
pytest                                                    # needs PostgreSQL, see "Run locally and test"
pip-audit -r requirements.txt -r requirements-dev.txt     # vulnerable dependencies
docker build -t cloudmed-api:local .                      # the image still builds
```

A repository administrator should protect `main` (Settings → Branches → require the `lint`, `test`,
`dependencies`, `manifests` and `image` checks), so that a red pull request cannot be merged. Without
it, a failing check only stops the deployment. Editing files under `.github/workflows/` needs a
GitHub token with the `workflow` scope (`gh auth refresh -s workflow`).

Working with an AI coding agent (Claude Code or similar)? [`CLAUDE.md`](CLAUDE.md) describes the
repository's commands, conventions and the rules for the shared Google Cloud project.

## License

MIT, see [LICENSE](LICENSE).

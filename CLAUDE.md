# CLAUDE.md

Guide for AI coding agents (Claude Code, including cloud sessions that clone this repository) and
for humans who want the short version. `README.md` is the full documentation; read the sections it
points to before changing deployment or security code.

## What this is

CloudMed: a FastAPI medical question-answering REST API with a small web UI, for the DSAI 523 Cloud
Computing mini project (three-person team). The app runs on **GKE** behind a Google load balancer
with a Horizontal Pod Autoscaler (1–4 pods) and uses **Cloud SQL for PostgreSQL 16** over a private IP.
Answers come from **Qwen3.8 Flash on OpenRouter** grounded in a full-text-searched knowledge base;
drug data comes from **openFDA**.

The project is graded on: a REST API, external REST services, a cloud database, documentation
(docstrings everywhere + README), Option 1 (Kubernetes load balancing/autoscaling, shown in the demo
video) and Option 2 (HTTPS, hashed passwords, accounts/roles, database role policies). Do not weaken
any of these.

## Repository map

| Path | What it is |
|---|---|
| `app/main.py` | FastAPI app, routers, middleware, error handlers, web page with its CSP |
| `app/config.py` | settings from env vars; **`DEFAULT_LLM_API_URL` / `DEFAULT_LLM_MODEL` live here** |
| `app/db.py` | psycopg pool (max 5 per pod) and transactions that set `app.user_id` / `app.role` for RLS |
| `app/security.py` | PBKDF2 hashing, JWT (HS256), auth dependencies |
| `app/errors.py` | domain exceptions → HTTP status codes |
| `app/routers/` | health, auth (e-mail code, Google sign-in), consultations (+ referral), doctors, appointments, knowledge, drugs, users |
| `app/services/` | `llm.py` (OpenRouter client), `openfda.py`, `google.py` (OAuth), `mail.py` (SMTP), `assistant.py` (retrieval + answer pipeline), `referral.py`, `directory.py` (doctors, slots), `invite.py` (calendar files) |
| `app/guard.py`, `app/guard_patterns.json` | prompt-safety guardrails: questions must be English, injection wording is matched in EN + TR. The image gate (only X-rays and skin photos) is in `app/services/assistant.py` |
| `app/middleware.py` | security headers, `X-Served-By: <pod name>`, scanner blocking |
| `app/static/` | web UI: landing, sign-in/sign-up and chat views switched by URL hash (plain JS; strict CSP: no inline scripts or styles; must work in Safari 15) |
| `app/db_init.py`, `db/schema.sql`, `data/chest-xray.jsonl`, `data/doctors.json` | idempotent schema, roles, grants, RLS policies, seed data (knowledge base; demo doctor directory with portraits in `app/static/doctors/`), admin account |
| `tests/` | unit, API and database-policy tests |
| `deploy/gke/*.yaml` | Kubernetes manifests (placeholders `__IMAGE__`, `__DB_HOST__`, `__DOMAIN__`) |
| `deploy/gke_deploy.sh` | creates/updates the whole infrastructure and does a full release |
| `deploy/gke_sync_secrets.sh` | Secret Manager → Kubernetes Secrets, then restarts the pods |
| `deploy/gke_cicd_setup.sh` | Workload Identity Federation + deployer service account for GitHub Actions |
| `deploy/gke_teardown.sh` | deletes everything (irreversible) |
| `deploy/load_test.py` | stdlib load generator for the autoscaling demo |
| `.github/workflows/ci.yml` | CI (5 checks) on every push/PR + CD `deploy` job on pushes to `main` |
| `docs/VIDEO_SCRIPT.md` | plan for the demo video |

## Commands

Python **3.12** (same as the image). From the repository root:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pip install ruff==0.17.6 pip-audit==2.10.1

ruff check .                                            # lint (rules in ruff.toml; E501 ignored)
pytest                                                  # all tests
pip-audit -r requirements.txt -r requirements-dev.txt   # vulnerable dependencies
docker build -t cloudmed-api:local .                    # image builds
```

**Tests need PostgreSQL for the API and database tests, and they are SKIPPED, not failed, when no
database is reachable.** A green `pytest` without a database proves little: check the summary for
skips. Start one with Docker:

```bash
docker run -d --name cloudmed-pg -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=cloudmed postgres:16
```

Without Docker (e.g. a cloud sandbox), install PostgreSQL 16 from the OS packages and set the
`postgres` password to `postgres`. `tests/conftest.py` fills the remaining variables (fast
`PASSWORD_HASH_ITERATIONS=1000`, test passwords, fake LLM key); the LLM and openFDA are faked, so no
network or API key is needed. The tests create throw-away accounts in whatever `DB_NAME` points to.

Run the app locally: `cp .env.example .env` (fill passwords, `JWT_SECRET`, `LLM_API_KEY`), then
`python -m app.db_init` and `uvicorn app.main:app --reload` → http://127.0.0.1:8000/docs.

## Conventions

- **Documentation is graded:** every module, class and function has a docstring; Kubernetes
  manifests, scripts and SQL carry comments explaining *why*. Keep README tables and diagrams in
  sync with behaviour changes (endpoints, status codes, deployment, CI/CD).
- English for code, comments, docs and commit messages. Commit subject: imperative sentence, no
  prefix (`Add …`, `Fix …`, `Switch …`), body explains why.
- Dependencies are pinned with a comment saying what each one is for. A pip-audit failure is fixed
  by bumping the pinned version and re-running the tests.
- REST: correct status codes (201 + `Location` on create, 204 on delete, 401 vs 403 vs 404 as in
  README "REST API"); raise the exceptions in `app/errors.py` instead of building responses.
- Database access only through `app/db.py` so row-level security sees the caller. A new table needs
  grants for `cloudmed_app` / `cloudmed_readonly` and RLS policies in `db/schema.sql`, plus a test in
  `tests/test_database_policies.py`.
- **`db/schema.sql` runs on every deployment** (the `cloudmed-db-init` job). Every statement must be
  idempotent (`IF NOT EXISTS`, `CREATE OR REPLACE`, `DROP POLICY IF EXISTS` + `CREATE POLICY`) and
  must not destroy data. There is no migration tool; write additive changes.
- The LLM URL and model are code (`app/config.py`), not deployment settings. Never commit a key;
  `.env` is git-ignored and `.env.example` is the template.
- The HPA maximum (4 pods) is tied to the pool size (5) and the `db-f1-micro` connection limit; change
  them together.
- Web UI: no inline `<script>`/`style=`; the page CSP in `app/main.py` would block it.

## Secrets and `.env`

- `.env` is **local only** (git-ignored, excluded from the image and Cloud Build). It is never sent
  to the cluster, and no script reads it for deployment. Each developer has their own.
- Production secrets live in **Secret Manager** (`cloudmed-db-*-password`, `cloudmed-jwt-secret`,
  `cloudmed-admin-password`, `cloudmed-llm-api-key`, and the optional `cloudmed-smtp-host`,
  `cloudmed-smtp-username`, `cloudmed-smtp-password`, `cloudmed-google-client-id`,
  `cloudmed-google-client-secret`: without them e-mail and Google sign-in are off).
  `deploy/gke_sync_secrets.sh` copies them into the
  Kubernetes Secrets `cloudmed-api-secrets` / `cloudmed-dbinit-secrets`, and the pods get them as
  environment variables (`envFrom`). The containers have no `.env`.
- CI/CD never handles secrets: the image has none, and the deployer's custom role `cloudmedDeployer`
  (container.developer minus `container.secrets.*`) can read neither Secret Manager nor Kubernetes
  Secrets. Keep it that way: never grant the deployer secret access to "fix" a pipeline. So
  `gke_sync_secrets.sh` is needed **only when a secret is created or changed**, not after merges.
- If a user asks "how do I send my `.env` / the key to the server?", the answer is: put the value
  in Secret Manager (`read -rs V && printf '%s' "$V" | gcloud secrets versions add <name> --data-file=- && unset V`,
  so the value is neither echoed nor in shell history), then run the sync script.
  Never put a secret in the repository, a manifest, the Dockerfile, a workflow or a commit message.
- To use the team's LLM key locally, append it to `.env` without echoing it:
  `echo "LLM_API_KEY=$(gcloud secrets versions access latest --secret=cloudmed-llm-api-key --project=cloudmed-gke-523)" >> .env`.
  Tests do not need it (the LLM is faked).

## Git, CI and CD

**Team rule: nobody works on `main` directly. Every change goes through a branch and a pull request.**

1. Start from an up-to-date `main`: `git fetch origin && git switch -c <short-topic-branch> origin/main`.
2. Commit there, push the branch, open a pull request to `main` (`gh pr create --base main`).
3. Wait for the five checks to pass on the pull request; a team member reviews and merges.

Why pull requests matter here:
- The checks run on the pull request *before* the code reaches `main`. A direct push lands in `main`
  even when a check then fails, and teammates never see or review the change.
- **Every push to `main` deploys to production** once the checks pass, so a direct push is a release
  that nobody approved.
- Pull requests are the team's record of who changed what and why, which also matters for grading.

**Agents: enforce this proactively.** Before the first commit, check the branch (`git branch --show-current`).
If it is `main`, tell the user about this rule and create a branch before committing. Never commit
to or push `main` yourself; if the user insists on a direct push, remind them once that it skips
review and deploys immediately, and do it only after they confirm. When the work is done, open the
pull request yourself and leave the merge to the humans.

- CI runs on every push and PR: `lint` (ruff), `test` (pytest + PostgreSQL 16 service),
  `dependencies` (pip-audit), `manifests` (kubeconform on the *rendered* manifests, GKE CRD schemas),
  `image` (docker build + Trivy: fails on fixable HIGH/CRITICAL CVEs; the Dockerfile's
  `apt-get upgrade` usually fixes base-image findings).
- CD (`deploy` job, `main` only): Workload Identity Federation sign-in → build and push
  `europe-west1-docker.pkg.dev/cloudmed-gke-523/cloudmed/cloudmed-api:<short sha>` → db-init job →
  `kubectl apply` of `20-deployment`, `21-service`, `30-hpa` → rollout → smoke test
  `https://cloudmed.emrecimen.com/health` → `kubectl rollout undo` on failure. It skips with a
  warning while the cluster is paused.
- CD does **not** touch secrets, the Ingress/certificate, the cluster, Cloud SQL or IAM (see the
  table in README "CI/CD").
- Third-party actions are pinned to full commit SHAs; keep it that way when updating them.
- Pushing changes under `.github/workflows/` needs a token with the `workflow` scope.
- Status of a branch: `gh run list --branch <branch>`; logs of failures: `gh run view <id> --log-failed`.

## Google Cloud (shared project — be careful)

Project `cloudmed-gke-523`, region `europe-west1`, zone `europe-west1-b`. Resources: GKE cluster
`cloudmed-cluster` (node pool `default-pool`, 2 × e2-medium), Cloud SQL `cloudmed-db`, namespace
`cloudmed`, Deployment `cloudmed-api`, Job `cloudmed-db-init`, static IP `cloudmed-ip`, Artifact
Registry repo `cloudmed`, secrets `cloudmed-*` in Secret Manager. Domain: `cloudmed.emrecimen.com`.

The project runs on a student credit. **The cluster is usually paused** to save it (~USD 3/day
running, ~0.70 paused): node pool at 0 nodes, Cloud SQL activation policy `NEVER`. The site answers
502 while paused; that is expected.

```bash
P=--project=cloudmed-gke-523
gcloud container clusters get-credentials cloudmed-cluster --zone=europe-west1-b $P
kubectl get nodes                                   # 0 nodes = paused
# resume (~5 min)
gcloud sql instances patch cloudmed-db --activation-policy=ALWAYS $P
gcloud container clusters resize cloudmed-cluster --node-pool=default-pool --num-nodes=2 --zone=europe-west1-b $P
# pause
gcloud container clusters resize cloudmed-cluster --node-pool=default-pool --num-nodes=0 --zone=europe-west1-b $P
gcloud sql instances patch cloudmed-db --activation-policy=NEVER $P
# inspect
kubectl -n cloudmed get deploy,hpa,pods -o wide
kubectl -n cloudmed logs -l app=cloudmed-api --prefix --tail=50
```

Rules for agents:

- Ask the user before resuming, pausing, re-running `gke_deploy.sh`, or anything that costs money;
  offer to pause again when finished.
- Never run `deploy/gke_teardown.sh`, delete cloud resources, or change IAM / Workload Identity
  Federation unless the user explicitly asks.
- Never print, log or commit secret values (`gcloud secrets versions access` output goes straight
  into a command or file, never into the chat or a commit).
- After a secret changes (e.g. the OpenRouter key): `PROJECT_ID=cloudmed-gke-523 bash deploy/gke_sync_secrets.sh`
  (cluster must be running).
- Something merged while the cluster was paused is not live: after resuming, re-run the latest
  `deploy` job (`gh run rerun <run-id> --job <job-id>`).
- Autoscaling demo: `while true; do clear; date +%T; kubectl -n cloudmed get hpa,pods -o wide; sleep 2; done` in one terminal
  (`-w` takes one resource type only) and `python3 deploy/load_test.py https://cloudmed.emrecimen.com --workers 8 --duration 180` in another
  (Python 3.10+).

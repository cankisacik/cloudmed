#!/usr/bin/env bash
# =============================================================================
# CloudMed - deployment to Google Cloud Platform.
#
# Run from the repository root with an authenticated gcloud CLI (for example in
# Google Cloud Shell, where gcloud, git and openssl are pre-installed):
#
#     PROJECT_ID=<your-project-id> bash deploy/gcp_deploy.sh
#
# Optional variables: REGION (default europe-west1), SQL_TIER (default
# db-f1-micro), LLM_API_URL / LLM_MODEL (default: Kimi K3.1 Pro on RunPod),
# LLM_API_KEY (the RunPod API key; otherwise you are prompted once).
#
# Every step is idempotent: re-run the script after a code change to rebuild
# the image, re-apply the database schema and roll out a new revision.
#
# Resources created:
#   Secret Manager secrets  -> DB passwords, JWT secret, LLM API key, admin password
#   Cloud SQL instance      -> PostgreSQL 16, database "cloudmed"
#   Artifact Registry repo  -> Docker image built by Cloud Build
#   2 service accounts      -> least privilege: API vs. database-init job
#   Cloud Run job           -> cloudmed-db-init (schema, roles, RLS policies, seed data)
#   Cloud Run service       -> cloudmed-api (public HTTPS endpoint)
# =============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID, e.g.  PROJECT_ID=my-project bash deploy/gcp_deploy.sh}"
REGION="${REGION:-europe-west1}"
SQL_TIER="${SQL_TIER:-db-f1-micro}"
LLM_API_URL="${LLM_API_URL:-https://api.runpod.ai/v2/moonshot-kimi/openai/v1/chat/completions}"
LLM_MODEL="${LLM_MODEL:-kimi-k3.1-pro}"

SERVICE="cloudmed-api"
JOB="cloudmed-db-init"
SQL_INSTANCE="cloudmed-db"
DB_NAME="cloudmed"
REPO="cloudmed"
API_SA="cloudmed-api@${PROJECT_ID}.iam.gserviceaccount.com"
DBINIT_SA="cloudmed-dbinit@${PROJECT_ID}.iam.gserviceaccount.com"
IMAGE_TAG="$(git rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M%S)"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${SERVICE}:${IMAGE_TAG}"

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }

# create_secret NAME VALUE - creates the secret once; never overwrites an existing one
create_secret() {
  if gcloud secrets describe "$1" >/dev/null 2>&1; then
    echo "    secret $1 already exists - kept"
  else
    printf '%s' "$2" | gcloud secrets create "$1" --replication-policy=automatic --data-file=- >/dev/null
    echo "    secret $1 created"
  fi
}

# ensure_service_account NAME DISPLAY_NAME
ensure_service_account() {
  local email="$1@${PROJECT_ID}.iam.gserviceaccount.com"
  if ! gcloud iam service-accounts describe "$email" >/dev/null 2>&1; then
    gcloud iam service-accounts create "$1" --display-name="$2"
    sleep 15  # let the new account propagate before granting roles
  fi
}

# grant_secret SECRET SERVICE_ACCOUNT_EMAIL - read access to ONE secret only
grant_secret() {
  gcloud secrets add-iam-policy-binding "$1" --member="serviceAccount:$2" \
    --role="roles/secretmanager.secretAccessor" >/dev/null
}

gcloud config set project "$PROJECT_ID" >/dev/null

# Ask for the only value we cannot generate, before the long-running steps.
if ! gcloud secrets describe cloudmed-llm-api-key >/dev/null 2>&1 && [ -z "${LLM_API_KEY:-}" ]; then
  read -r -s -p "RunPod API key for the LLM endpoint: " LLM_API_KEY
  echo
  [ -n "$LLM_API_KEY" ] || { echo "An LLM API key is required (RunPod console -> Settings -> API Keys)."; exit 1; }
fi

step "1/9 Enabling Google Cloud APIs"
gcloud services enable run.googleapis.com sqladmin.googleapis.com secretmanager.googleapis.com \
  cloudbuild.googleapis.com artifactregistry.googleapis.com iam.googleapis.com compute.googleapis.com

step "2/9 Secrets in Secret Manager (random values, never printed)"
create_secret cloudmed-db-root-password "$(openssl rand -hex 24)"
create_secret cloudmed-db-app-password "$(openssl rand -hex 24)"
create_secret cloudmed-db-readonly-password "$(openssl rand -hex 24)"
create_secret cloudmed-admin-password "$(openssl rand -hex 12)"
create_secret cloudmed-jwt-secret "$(openssl rand -hex 32)"
create_secret cloudmed-llm-api-key "${LLM_API_KEY:-}"

step "3/9 Starting Cloud SQL for PostgreSQL 16 creation (continues in the background)"
if ! gcloud sql instances describe "$SQL_INSTANCE" >/dev/null 2>&1; then
  gcloud sql instances create "$SQL_INSTANCE" \
    --database-version=POSTGRES_16 --edition=enterprise --tier="$SQL_TIER" \
    --region="$REGION" --storage-size=10 \
    --root-password="$(gcloud secrets versions access latest --secret=cloudmed-db-root-password)" \
    --async
fi

step "4/9 Building the container image with Cloud Build"
gcloud artifacts repositories describe "$REPO" --location="$REGION" >/dev/null 2>&1 ||
  gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" \
    --description="CloudMed container images"
# New projects build with the Compute Engine default service account: make sure it may build and push.
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
gcloud projects add-iam-policy-binding "$PROJECT_ID" --condition=None \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/cloudbuild.builds.builder" >/dev/null 2>&1 ||
  echo "    (could not grant roles/cloudbuild.builds.builder - continuing, the default may suffice)"
gcloud builds submit --tag "$IMAGE" .

step "5/9 Waiting for Cloud SQL to be ready (first creation takes ~10 minutes)"
state=""
for _ in $(seq 1 60); do
  state="$(gcloud sql instances describe "$SQL_INSTANCE" --format='value(state)' 2>/dev/null || true)"
  [ "$state" = "RUNNABLE" ] && break
  echo "    Cloud SQL state: ${state:-PENDING_CREATE} - checking again in 20 s"
  sleep 20
done
[ "$state" = "RUNNABLE" ] || { echo "Cloud SQL instance is not RUNNABLE - check the Cloud Console, then re-run."; exit 1; }
gcloud sql databases describe "$DB_NAME" --instance="$SQL_INSTANCE" >/dev/null 2>&1 ||
  gcloud sql databases create "$DB_NAME" --instance="$SQL_INSTANCE"
INSTANCE_CONNECTION_NAME="$(gcloud sql instances describe "$SQL_INSTANCE" --format='value(connectionName)')"

step "6/9 Service accounts with least-privilege IAM roles"
ensure_service_account cloudmed-api "CloudMed API (Cloud Run service)"
ensure_service_account cloudmed-dbinit "CloudMed database initialisation (Cloud Run job)"
for sa in "$API_SA" "$DBINIT_SA"; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --condition=None \
    --member="serviceAccount:${sa}" --role="roles/cloudsql.client" >/dev/null
done
for secret in cloudmed-db-app-password cloudmed-jwt-secret cloudmed-llm-api-key; do
  grant_secret "$secret" "$API_SA"  # the API never sees the root or admin passwords
done
for secret in cloudmed-db-root-password cloudmed-db-app-password cloudmed-db-readonly-password cloudmed-admin-password; do
  grant_secret "$secret" "$DBINIT_SA"
done

step "7/9 Database initialisation job (schema, roles, RLS policies, seed data, admin)"
gcloud run jobs deploy "$JOB" --image="$IMAGE" --region="$REGION" \
  --service-account="$DBINIT_SA" \
  --set-cloudsql-instances="$INSTANCE_CONNECTION_NAME" \
  --command=python --args="-m,app.db_init" \
  --set-env-vars="DB_HOST=/cloudsql/${INSTANCE_CONNECTION_NAME},DB_NAME=${DB_NAME},DB_ADMIN_USER=postgres,ADMIN_USERNAME=admin" \
  --set-secrets="DB_ADMIN_PASSWORD=cloudmed-db-root-password:latest,DB_PASSWORD=cloudmed-db-app-password:latest,DB_READONLY_PASSWORD=cloudmed-db-readonly-password:latest,ADMIN_PASSWORD=cloudmed-admin-password:latest" \
  --max-retries=0 --task-timeout=10m
gcloud run jobs execute "$JOB" --region="$REGION" --wait

step "8/9 Cloud Run service (public HTTPS REST API)"
gcloud run deploy "$SERVICE" --image="$IMAGE" --region="$REGION" \
  --service-account="$API_SA" \
  --add-cloudsql-instances="$INSTANCE_CONNECTION_NAME" \
  --set-env-vars="DB_HOST=/cloudsql/${INSTANCE_CONNECTION_NAME},DB_NAME=${DB_NAME},DB_USER=cloudmed_app,LLM_API_URL=${LLM_API_URL},LLM_MODEL=${LLM_MODEL}" \
  --set-secrets="DB_PASSWORD=cloudmed-db-app-password:latest,JWT_SECRET=cloudmed-jwt-secret:latest,LLM_API_KEY=cloudmed-llm-api-key:latest" \
  --allow-unauthenticated --port=8080 --cpu=1 --memory=512Mi \
  --min-instances=0 --max-instances=3 --concurrency=40 --timeout=300
URL="$(gcloud run services describe "$SERVICE" --region="$REGION" --format='value(status.url)')"

step "9/9 Smoke test"
curl -fsS "${URL}/health"
echo
cat <<EOF

CloudMed is live.
  API base URL : ${URL}
  Swagger UI   : ${URL}/docs
  Admin user   : admin
  Admin pass   : gcloud secrets versions access latest --secret=cloudmed-admin-password
EOF

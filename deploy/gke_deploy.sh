#!/usr/bin/env bash
# =============================================================================
# CloudMed - deployment to Google Kubernetes Engine (GKE) + Cloud SQL.
#
#     PROJECT_ID=<project> DOMAIN=<cloudmed.example.com> bash deploy/gke_deploy.sh
#
# Needs gcloud (logged in), kubectl and gke-gcloud-auth-plugin
# (`gcloud components install gke-gcloud-auth-plugin`). Google Cloud Shell has all three.
#
# Optional variables: REGION (europe-west1), ZONE (europe-west1-b), SQL_TIER
# (db-f1-micro), NODE_COUNT (2), MACHINE_TYPE (e2-medium), LLM_API_URL,
# LLM_MODEL, LLM_API_KEY (RunPod API key; asked once if missing and interactive).
#
# Architecture (see README, "Deployment on GKE"):
#
#   client --HTTPS--> Ingress = Google external Application Load Balancer
#                       (static IP, managed certificate, health check GET /health)
#            --> cloudmed-api pods (Deployment, 1-4 replicas via HPA) on GKE nodes
#            --> Cloud SQL for PostgreSQL 16, private IP only (VPC peering), TLS
#
# Every step is idempotent: re-run after a code change to build a new image,
# re-apply the database schema and roll the pods to the new version.
# =============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID, e.g.  PROJECT_ID=my-project DOMAIN=cloudmed.example.com bash deploy/gke_deploy.sh}"
DOMAIN="${DOMAIN:?Set DOMAIN to the host name the TLS certificate is issued for}"
REGION="${REGION:-europe-west1}"
ZONE="${ZONE:-europe-west1-b}"
SQL_TIER="${SQL_TIER:-db-f1-micro}"
NODE_COUNT="${NODE_COUNT:-2}"
MACHINE_TYPE="${MACHINE_TYPE:-e2-medium}"
LLM_API_URL="${LLM_API_URL:-https://api.runpod.ai/v2/b1dd8hy2hqo1nb/openai/v1/chat/completions}"
LLM_MODEL="${LLM_MODEL:-glm-5.3}"

CLUSTER="cloudmed-cluster"
SQL_INSTANCE="cloudmed-db"
DB_NAME="cloudmed"
REPO="cloudmed"
STATIC_IP="cloudmed-ip"
PSA_RANGE="google-managed-services-default"  # private services access range for Cloud SQL
NODE_SA="cloudmed-gke-nodes@${PROJECT_ID}.iam.gserviceaccount.com"
NS="cloudmed"
GKE_DIR="$(cd "$(dirname "$0")" && pwd)/gke"
IMAGE_TAG="$(git rev-parse --short HEAD 2>/dev/null || echo manual)"
git diff --quiet HEAD 2>/dev/null || IMAGE_TAG="${IMAGE_TAG}-$(date +%Y%m%d%H%M%S)"  # uncommitted changes
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/cloudmed-api:${IMAGE_TAG}"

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

secret() { gcloud secrets versions access latest --secret="$1"; }

# render FILE - fill the placeholders of a manifest
render() {
  sed -e "s|__IMAGE__|${IMAGE}|g" -e "s|__DB_HOST__|${DB_HOST}|g" -e "s|__DOMAIN__|${DOMAIN}|g" \
      -e "s|__LLM_API_URL__|${LLM_API_URL}|g" -e "s|__LLM_MODEL__|${LLM_MODEL}|g" "$1"
}

gcloud config set project "$PROJECT_ID" >/dev/null

# Ask for the only value we cannot generate, before the long-running steps.
if ! gcloud secrets describe cloudmed-llm-api-key >/dev/null 2>&1 && [ -z "${LLM_API_KEY:-}" ] && [ -t 0 ]; then
  read -r -s -p "RunPod API key for the LLM endpoint (Enter = skip for now): " LLM_API_KEY
  echo
fi

step "1/10 Enabling Google Cloud APIs"
gcloud services enable container.googleapis.com sqladmin.googleapis.com servicenetworking.googleapis.com \
  secretmanager.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  compute.googleapis.com iam.googleapis.com

step "2/10 Secrets in Secret Manager (random values, never printed)"
create_secret cloudmed-db-root-password "$(openssl rand -hex 24)"
create_secret cloudmed-db-app-password "$(openssl rand -hex 24)"
create_secret cloudmed-db-readonly-password "$(openssl rand -hex 24)"
create_secret cloudmed-admin-password "$(openssl rand -hex 12)"
create_secret cloudmed-jwt-secret "$(openssl rand -hex 32)"
if [ -n "${LLM_API_KEY:-}" ]; then
  create_secret cloudmed-llm-api-key "$LLM_API_KEY"
elif ! gcloud secrets describe cloudmed-llm-api-key >/dev/null 2>&1; then
  echo "    WARNING: no LLM API key yet - questions will answer 503 until you run:"
  echo "      gcloud secrets create cloudmed-llm-api-key --data-file=-   (paste the key, then Ctrl-D)"
  echo "    and re-run this script."
fi

step "3/10 Private networking: VPC peering so Cloud SQL gets a private IP in the default VPC"
gcloud compute networks describe default >/dev/null 2>&1 ||
  gcloud compute networks create default --subnet-mode=auto
gcloud compute addresses describe "$PSA_RANGE" --global >/dev/null 2>&1 ||
  gcloud compute addresses create "$PSA_RANGE" --global --purpose=VPC_PEERING --prefix-length=16 --network=default
if ! gcloud services vpc-peerings list --network=default --format='value(service)' 2>/dev/null |
     grep -q servicenetworking.googleapis.com; then
  # Right after the API is enabled its service agent may not exist yet; create it and retry.
  gcloud beta services identity create --service=servicenetworking.googleapis.com --quiet >/dev/null 2>&1 || true
  for attempt in 1 2 3 4 5; do
    gcloud services vpc-peerings connect --service=servicenetworking.googleapis.com \
      --ranges="$PSA_RANGE" --network=default && break
    [ "$attempt" = 5 ] && { echo "VPC peering failed - re-run the script in a few minutes."; exit 1; }
    echo "    VPC peering not ready yet - retrying in 30 s"; sleep 30
  done
fi

step "4/10 Starting Cloud SQL for PostgreSQL 16 (private IP only, TLS required; continues in the background)"
if ! gcloud sql instances describe "$SQL_INSTANCE" >/dev/null 2>&1; then
  gcloud sql instances create "$SQL_INSTANCE" \
    --database-version=POSTGRES_16 --edition=enterprise --tier="$SQL_TIER" \
    --region="$REGION" --storage-size=10 \
    --network="projects/${PROJECT_ID}/global/networks/default" --no-assign-ip \
    --ssl-mode=ENCRYPTED_ONLY \
    --root-password="$(secret cloudmed-db-root-password)" \
    --async
fi

step "5/10 Starting the GKE cluster (${NODE_COUNT} x ${MACHINE_TYPE} nodes; continues in the background)"
if ! gcloud iam service-accounts describe "$NODE_SA" >/dev/null 2>&1; then
  gcloud iam service-accounts create cloudmed-gke-nodes --display-name="CloudMed GKE nodes"
  sleep 15  # let the new account propagate before granting roles
fi
for role in roles/container.defaultNodeServiceAccount roles/artifactregistry.reader; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --condition=None \
    --member="serviceAccount:${NODE_SA}" --role="$role" >/dev/null
done
if ! gcloud container clusters describe "$CLUSTER" --zone="$ZONE" >/dev/null 2>&1; then
  gcloud container clusters create "$CLUSTER" --zone="$ZONE" \
    --num-nodes="$NODE_COUNT" --machine-type="$MACHINE_TYPE" \
    --disk-type=pd-standard --disk-size=30 \
    --network=default --enable-ip-alias --release-channel=regular \
    --service-account="$NODE_SA" --scopes=cloud-platform \
    --async
fi
gcloud compute addresses describe "$STATIC_IP" --global >/dev/null 2>&1 ||
  gcloud compute addresses create "$STATIC_IP" --global
LB_IP="$(gcloud compute addresses describe "$STATIC_IP" --global --format='value(address)')"
echo "    Load balancer IP: ${LB_IP}  ->  DNS record needed:  ${DOMAIN}  A  ${LB_IP}"

step "6/10 Building the container image with Cloud Build"
gcloud artifacts repositories describe "$REPO" --location="$REGION" >/dev/null 2>&1 ||
  gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" \
    --description="CloudMed container images"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
gcloud projects add-iam-policy-binding "$PROJECT_ID" --condition=None \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/cloudbuild.builds.builder" >/dev/null 2>&1 ||
  echo "    (could not grant roles/cloudbuild.builds.builder - continuing, the default may suffice)"
gcloud builds submit --region="$REGION" --tag "$IMAGE" .

step "7/10 Waiting for Cloud SQL (first creation takes ~10 minutes)"
state=""
for _ in $(seq 1 90); do
  state="$(gcloud sql instances describe "$SQL_INSTANCE" --format='value(state)' 2>/dev/null || true)"
  [ "$state" = "RUNNABLE" ] && break
  echo "    Cloud SQL state: ${state:-PENDING_CREATE} - checking again in 20 s"
  sleep 20
done
[ "$state" = "RUNNABLE" ] || { echo "Cloud SQL is not RUNNABLE - check the Cloud Console, then re-run."; exit 1; }
gcloud sql databases describe "$DB_NAME" --instance="$SQL_INSTANCE" >/dev/null 2>&1 ||
  gcloud sql databases create "$DB_NAME" --instance="$SQL_INSTANCE"
DB_HOST="$(gcloud sql instances describe "$SQL_INSTANCE" \
  --format='value(ipAddresses.filter(type:PRIVATE).extract(ipAddress).flatten())' 2>/dev/null || true)"
[ -n "$DB_HOST" ] || DB_HOST="$(gcloud sql instances describe "$SQL_INSTANCE" --format='value(ipAddresses[0].ipAddress)')"
echo "    Cloud SQL private IP: ${DB_HOST}"

step "8/10 Waiting for the GKE cluster"
status=""
for _ in $(seq 1 90); do
  status="$(gcloud container clusters describe "$CLUSTER" --zone="$ZONE" --format='value(status)' 2>/dev/null || true)"
  [ "$status" = "RUNNING" ] && break
  echo "    GKE cluster status: ${status:-PROVISIONING} - checking again in 20 s"
  sleep 20
done
[ "$status" = "RUNNING" ] || { echo "GKE cluster is not RUNNING - check the Cloud Console, then re-run."; exit 1; }
gcloud container clusters get-credentials "$CLUSTER" --zone="$ZONE"

step "9/10 Kubernetes objects: secrets, database job, API, load balancer, autoscaler"
kubectl apply -f "$GKE_DIR/00-namespace.yaml"
# Secret values go from Secret Manager straight into Kubernetes Secrets (never on the command line).
# The API pods get only what they need; the admin credentials go to the db-init job alone.
kubectl -n "$NS" create secret generic cloudmed-api-secrets \
  --from-file=DB_PASSWORD=<(secret cloudmed-db-app-password) \
  --from-file=JWT_SECRET=<(secret cloudmed-jwt-secret) \
  --from-file=LLM_API_KEY=<(secret cloudmed-llm-api-key 2>/dev/null || true) \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "$NS" create secret generic cloudmed-dbinit-secrets \
  --from-file=DB_ADMIN_PASSWORD=<(secret cloudmed-db-root-password) \
  --from-file=DB_PASSWORD=<(secret cloudmed-db-app-password) \
  --from-file=DB_READONLY_PASSWORD=<(secret cloudmed-db-readonly-password) \
  --from-file=ADMIN_PASSWORD=<(secret cloudmed-admin-password) \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" delete job cloudmed-db-init --ignore-not-found
render "$GKE_DIR/10-db-init-job.yaml" | kubectl apply -f -
if ! kubectl -n "$NS" wait --for=condition=complete job/cloudmed-db-init --timeout=300s; then
  kubectl -n "$NS" logs job/cloudmed-db-init || true
  echo "Database initialisation failed."; exit 1
fi
kubectl -n "$NS" logs job/cloudmed-db-init | tail -5

for manifest in 20-deployment.yaml 21-service.yaml 22-ingress.yaml 30-hpa.yaml; do
  render "$GKE_DIR/$manifest" | kubectl apply -f -
done
kubectl -n "$NS" rollout restart deployment/cloudmed-api >/dev/null  # pick up changed secrets too
kubectl -n "$NS" rollout status deployment/cloudmed-api --timeout=300s

step "10/10 Load balancer and HTTPS certificate"
cert="$(kubectl -n "$NS" get managedcertificate cloudmed-cert -o jsonpath='{.status.certificateStatus}' 2>/dev/null || true)"
if [ "$cert" = "Active" ]; then
  kubectl -n "$NS" annotate ingress cloudmed --overwrite \
    networking.gke.io/v1beta1.FrontendConfig=cloudmed-frontend >/dev/null
  echo "    Certificate Active - HTTP now redirects to HTTPS"
else
  echo "    Certificate status: ${cert:-Provisioning} (needs the DNS record; usually 15-60 min)."
  echo "    Re-run this script once it is Active to switch on the HTTP -> HTTPS redirect."
fi
echo "    Waiting for the load balancer to answer (first time ~5-10 minutes) ..."
for _ in $(seq 1 60); do
  if curl -fsS --max-time 5 "http://${LB_IP}/health" >/dev/null 2>&1 ||
     curl -fsS --max-time 5 "https://${DOMAIN}/health" >/dev/null 2>&1; then
    echo "    Load balancer is serving."; break
  fi
  sleep 15
done

cat <<EOF

CloudMed is deployed on GKE.
  Load balancer IP : ${LB_IP}
  DNS record       : ${DOMAIN}  A  ${LB_IP}
  URL              : https://${DOMAIN}   (http://${LB_IP} until the certificate is Active)
  Admin user       : admin
  Admin password   : gcloud secrets versions access latest --secret=cloudmed-admin-password
  Watch scaling    : kubectl -n ${NS} get hpa,pods -w
  Load test        : python3 deploy/load_test.py https://${DOMAIN} --workers 8 --duration 120
EOF

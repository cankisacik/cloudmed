#!/usr/bin/env bash
# =============================================================================
# CloudMed - copy the secrets from Secret Manager into the cluster's two
# Kubernetes Secrets and restart the API pods so they read the new values.
#
#     PROJECT_ID=<project> bash deploy/gke_sync_secrets.sh
#
# Use it after creating or rotating a secret, e.g. the OpenRouter key:
#     read -rs KEY && printf '%s' "$KEY" | gcloud secrets versions add cloudmed-llm-api-key --data-file=- && unset KEY
#   (paste the key, press Enter; use `secrets create` instead of `versions add` the first time)
#
# deploy/gke_deploy.sh runs this script too (with RESTART=0, it restarts the pods
# itself). The CI/CD pipeline deliberately can read neither Secret Manager nor the
# Kubernetes Secrets, so a new secret value reaches the pods only through this script.
#
# E-mail and sign-in with Google are optional. They are switched on by creating these secrets and
# running this script (same `read -rs ... | gcloud secrets create <name> --data-file=-` as above):
#     cloudmed-smtp-host      e.g. smtp.gmail.com (port 587 is the default, see app/config.py)
#     cloudmed-smtp-username  the mailbox that sends, also used as the sender address
#     cloudmed-smtp-password  its password (Gmail: an app password)
#     cloudmed-google-client-id / cloudmed-google-client-secret   OAuth client of type "Web application"
# Without them the keys below are empty and both features stay off.
#
# Needs a running cluster (resume it first if it is paused).
# =============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID}"
ZONE="${ZONE:-europe-west1-b}"
RESTART="${RESTART:-1}"
NS="cloudmed"

# secret NAME - latest value, without a trailing newline (a pasted key often ends with one,
# which would break the "Authorization: Bearer <key>" header)
secret() { printf '%s' "$(gcloud secrets versions access latest --secret="$1" --project="$PROJECT_ID")"; }
# optional NAME - like secret, but empty when the secret does not exist (the feature is then switched off)
optional() { secret "$1" 2>/dev/null || true; }

gcloud container clusters get-credentials cloudmed-cluster --zone="$ZONE" --project="$PROJECT_ID" >/dev/null 2>&1

# Secret values go from Secret Manager straight into Kubernetes Secrets (never on the command line).
# The API pods get only what they need; the admin credentials go to the db-init job alone.
# SMTP_HOST is not a secret, but it travels with the mail password so that a pod never has a mail
# server without credentials (every registration would then fail with 502).
kubectl -n "$NS" create secret generic cloudmed-api-secrets \
  --from-file=DB_PASSWORD=<(secret cloudmed-db-app-password) \
  --from-file=JWT_SECRET=<(secret cloudmed-jwt-secret) \
  --from-file=LLM_API_KEY=<(optional cloudmed-llm-api-key) \
  --from-file=SMTP_HOST=<(optional cloudmed-smtp-host) \
  --from-file=SMTP_USERNAME=<(optional cloudmed-smtp-username) \
  --from-file=SMTP_PASSWORD=<(optional cloudmed-smtp-password) \
  --from-file=GOOGLE_CLIENT_ID=<(optional cloudmed-google-client-id) \
  --from-file=GOOGLE_CLIENT_SECRET=<(optional cloudmed-google-client-secret) \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "$NS" create secret generic cloudmed-dbinit-secrets \
  --from-file=DB_ADMIN_PASSWORD=<(secret cloudmed-db-root-password) \
  --from-file=DB_PASSWORD=<(secret cloudmed-db-app-password) \
  --from-file=DB_READONLY_PASSWORD=<(secret cloudmed-db-readonly-password) \
  --from-file=ADMIN_PASSWORD=<(secret cloudmed-admin-password) \
  --dry-run=client -o yaml | kubectl apply -f -

if ! gcloud secrets describe cloudmed-llm-api-key --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "WARNING: secret cloudmed-llm-api-key does not exist - questions answer 503 until it is created."
fi

if [ "$RESTART" = "1" ] && kubectl -n "$NS" get deployment cloudmed-api >/dev/null 2>&1; then
  kubectl -n "$NS" rollout restart deployment/cloudmed-api
  kubectl -n "$NS" rollout status deployment/cloudmed-api --timeout=300s
fi

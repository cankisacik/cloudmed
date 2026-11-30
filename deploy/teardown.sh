#!/usr/bin/env bash
# =============================================================================
# CloudMed - remove every GCP resource created by deploy/gcp_deploy.sh.
#
#     PROJECT_ID=<your-project-id> bash deploy/teardown.sh
#
# IRREVERSIBLE: the Cloud SQL database (all accounts and consultations) and
# all secrets are deleted. Run it only after the project has been graded.
# To merely stop paying for the database while keeping the data, use instead:
#     gcloud sql instances patch cloudmed-db --activation-policy=NEVER
# =============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID}"
REGION="${REGION:-europe-west1}"

read -r -p "Delete ALL CloudMed resources in project ${PROJECT_ID}? Type 'delete' to confirm: " answer
[ "$answer" = "delete" ] || { echo "Aborted."; exit 1; }

gcloud config set project "$PROJECT_ID" >/dev/null
gcloud run services delete cloudmed-api --region="$REGION" --quiet || true
gcloud run jobs delete cloudmed-db-init --region="$REGION" --quiet || true
gcloud sql instances delete cloudmed-db --quiet || true
gcloud artifacts repositories delete cloudmed --location="$REGION" --quiet || true
for secret in cloudmed-db-root-password cloudmed-db-app-password cloudmed-db-readonly-password \
              cloudmed-admin-password cloudmed-jwt-secret cloudmed-llm-api-key; do
  gcloud secrets delete "$secret" --quiet || true
done
for sa in cloudmed-api cloudmed-dbinit; do
  gcloud iam service-accounts delete "${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --quiet || true
done
echo "Done."

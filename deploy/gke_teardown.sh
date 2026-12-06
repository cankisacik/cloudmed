#!/usr/bin/env bash
# =============================================================================
# CloudMed - remove every GCP resource created by deploy/gke_deploy.sh.
#
#     PROJECT_ID=<project> bash deploy/gke_teardown.sh
#
# IRREVERSIBLE: the GKE cluster, the Cloud SQL database (all accounts and
# consultations), the images and all secrets are deleted. Run it only after
# the project has been graded. To stop paying for most of it but keep the data:
#     gcloud container clusters resize cloudmed-cluster --zone=europe-west1-b --num-nodes=0
#     gcloud sql instances patch cloudmed-db --activation-policy=NEVER
# =============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID}"
REGION="${REGION:-europe-west1}"
ZONE="${ZONE:-europe-west1-b}"

read -r -p "Delete ALL CloudMed GKE resources in project ${PROJECT_ID}? Type 'delete' to confirm: " answer
[ "$answer" = "delete" ] || { echo "Aborted."; exit 1; }

gcloud config set project "$PROJECT_ID" >/dev/null
# Deleting the Ingress first lets GKE remove the load balancer it created.
if gcloud container clusters get-credentials cloudmed-cluster --zone="$ZONE" 2>/dev/null; then
  kubectl delete namespace cloudmed --ignore-not-found --wait=true || true
fi
gcloud container clusters delete cloudmed-cluster --zone="$ZONE" --quiet || true
gcloud sql instances delete cloudmed-db --quiet || true
gcloud compute addresses delete cloudmed-ip --global --quiet || true
gcloud artifacts repositories delete cloudmed --location="$REGION" --quiet || true
for secret in cloudmed-db-root-password cloudmed-db-app-password cloudmed-db-readonly-password \
              cloudmed-admin-password cloudmed-jwt-secret cloudmed-llm-api-key; do
  gcloud secrets delete "$secret" --quiet || true
done
gcloud iam service-accounts delete "cloudmed-gke-nodes@${PROJECT_ID}.iam.gserviceaccount.com" --quiet || true
# CI/CD (deploy/gke_cicd_setup.sh): the GitHub Actions deployer and its identity pool.
gcloud iam service-accounts delete "cloudmed-github-deployer@${PROJECT_ID}.iam.gserviceaccount.com" --quiet || true
gcloud iam workload-identity-pools delete github --location=global --quiet || true
gcloud iam roles delete cloudmedDeployer --project="$PROJECT_ID" --quiet || true
echo "Done. (The VPC peering range google-managed-services-default is left in place; it costs nothing.)"

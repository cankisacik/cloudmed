#!/usr/bin/env bash
# =============================================================================
# CloudMed - one-time setup that lets GitHub Actions deploy to GKE (the "deploy"
# job in .github/workflows/ci.yml). Run once, after deploy/gke_deploy.sh:
#
#     PROJECT_ID=<project> bash deploy/gke_cicd_setup.sh
#
# Keyless authentication with Workload Identity Federation (WIF):
#
#   GitHub Actions run --OIDC token--> Google STS (pool "github", provider
#   "cloudmed-repo") --short-lived token--> service account cloudmed-github-deployer
#
# No service-account JSON key exists anywhere. Google accepts the token only if
# GitHub signed it for this repository (matched by its numeric id, which cannot
# be taken over by renaming another repository) and for DEPLOY_REF, the branch
# that is allowed to deploy (default refs/heads/main).
#
# The deployer account may only push images to the cloudmed Artifact Registry
# repository and manage Kubernetes objects in the cluster, through the custom role
# "cloudmedDeployer": the permissions of roles/container.developer without
# container.secrets.*. It can therefore neither read Secret Manager nor the copies
# of the secrets inside the cluster (Kubernetes Secrets), and it cannot change IAM
# or create/delete infrastructure. Deployments only reference Secrets by name,
# which needs no permission on them.
# =============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID}"
REGION="${REGION:-europe-west1}"
GITHUB_REPO="${GITHUB_REPO:-cankisacik/cloudmed}"
DEPLOY_REF="${DEPLOY_REF:-refs/heads/main}"

POOL="github"
PROVIDER="cloudmed-repo"
SA_NAME="cloudmed-github-deployer"
SA="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
ROLE_ID="cloudmedDeployer"

gcloud config set project "$PROJECT_ID" >/dev/null
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
# GitHub's numeric repository id (public API, no login needed).
REPO_ID="${REPO_ID:-$(curl -fsS "https://api.github.com/repos/${GITHUB_REPO}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')}"
CONDITION="assertion.repository_id == '${REPO_ID}' && assertion.ref == '${DEPLOY_REF}'"

echo "==> APIs for keyless authentication"
gcloud services enable iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com

echo "==> Workload identity pool '${POOL}' and OIDC provider '${PROVIDER}'"
gcloud iam workload-identity-pools describe "$POOL" --location=global >/dev/null 2>&1 ||
  gcloud iam workload-identity-pools create "$POOL" --location=global --display-name="GitHub Actions"
MAPPING="google.subject=assertion.sub,attribute.repository_id=assertion.repository_id,attribute.repository=assertion.repository,attribute.ref=assertion.ref"
if gcloud iam workload-identity-pools providers describe "$PROVIDER" --location=global \
     --workload-identity-pool="$POOL" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools providers update-oidc "$PROVIDER" --location=global \
    --workload-identity-pool="$POOL" --attribute-mapping="$MAPPING" --attribute-condition="$CONDITION"
else
  gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" --location=global \
    --workload-identity-pool="$POOL" --display-name="${GITHUB_REPO}" \
    --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="$MAPPING" --attribute-condition="$CONDITION"
fi

echo "==> Deployer service account ${SA}"
if ! gcloud iam service-accounts describe "$SA" >/dev/null 2>&1; then
  gcloud iam service-accounts create "$SA_NAME" --display-name="CloudMed GitHub Actions deployer"
  sleep 15  # let the new account propagate before granting roles
fi
gcloud artifacts repositories add-iam-policy-binding cloudmed --location="$REGION" \
  --member="serviceAccount:${SA}" --role=roles/artifactregistry.writer >/dev/null

echo "==> Custom role ${ROLE_ID}: roles/container.developer without access to Kubernetes Secrets"
PERMISSIONS="$(gcloud iam roles describe roles/container.developer --format='value(includedPermissions)' |
  tr ';' '\n' | grep -v -e '^container\.secrets\.' -e '^resourcemanager\.projects\.list$' |  # (*)
  paste -sd, -)"
# (*) resourcemanager.projects.list is not allowed in project-level custom roles.
if gcloud iam roles describe "$ROLE_ID" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud iam roles update "$ROLE_ID" --project="$PROJECT_ID" --permissions="$PERMISSIONS" --quiet >/dev/null
else
  gcloud iam roles create "$ROLE_ID" --project="$PROJECT_ID" --stage=GA --quiet \
    --title="CloudMed deployer" \
    --description="Kubernetes Engine Developer without access to Kubernetes Secrets (GitHub Actions CD)" \
    --permissions="$PERMISSIONS" >/dev/null
fi
gcloud projects add-iam-policy-binding "$PROJECT_ID" --condition=None \
  --member="serviceAccount:${SA}" --role="projects/${PROJECT_ID}/roles/${ROLE_ID}" >/dev/null
# Earlier versions of this script granted the full roles/container.developer: remove it.
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --condition=None \
  --member="serviceAccount:${SA}" --role=roles/container.developer >/dev/null 2>&1 || true
# Only workflow runs of this repository may act as the deployer.
gcloud iam service-accounts add-iam-policy-binding "$SA" --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/attribute.repository_id/${REPO_ID}" >/dev/null

cat <<EOF

Done. Values used by .github/workflows/ci.yml (job "deploy"):
  workload_identity_provider: projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/providers/${PROVIDER}
  service_account:            ${SA}
  allowed ref:                ${DEPLOY_REF}  (repository id ${REPO_ID})
EOF

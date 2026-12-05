# =============================================================================
# CloudMed API - container image.
# Built remotely by Google Cloud Build (deploy/gke_deploy.sh) and run as pods
# on Google Kubernetes Engine. The same image also runs the database
# initialisation job (`python -m app.db_init`).
# =============================================================================
FROM python:3.12-slim

# No .pyc files; unbuffered output so logs reach Cloud Logging immediately.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Security fixes Debian published after the base image was built (e.g. OpenSSL);
# the Trivy scan in CI fails on fixable HIGH/CRITICAL vulnerabilities.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first, so this layer stays cached when only the code changes.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Application code, database schema and knowledge-base seed data.
COPY app/ ./app/
COPY db/ ./db/
COPY data/ ./data/

# Never run as root inside the container.
RUN useradd --create-home --uid 10001 cloudmed
USER cloudmed

# Listens on $PORT (8080, set in deploy/gke/20-deployment.yaml). --proxy-headers
# trusts X-Forwarded-Proto from Google's HTTPS load balancer, so the app knows
# requests arrived over HTTPS.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'"]

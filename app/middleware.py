"""
HTTP security middleware applied to every request.

* Blocks obvious vulnerability-scanner probes such as /.env or /wp-admin
  (ported from the MedLLM capstone) and logs the source IP to Cloud Logging.
* Adds security headers to every response. Strict-Transport-Security (HSTS)
  tells browsers to use HTTPS only for this host; TLS itself is terminated by
  Google's load balancer (GKE Ingress), which serves HTTPS with a managed
  certificate and redirects plain HTTP to HTTPS.
* Adds `X-Served-By: <hostname>`. On Kubernetes (GKE) the hostname is the pod
  name, so a client can see the load balancer spreading requests over the
  replicas that the Horizontal Pod Autoscaler started.
"""

import logging
import socket

from fastapi import Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("security")

INSTANCE_NAME = socket.gethostname()  # pod name on GKE, container id elsewhere

SCANNER_KEYWORDS = (".env", ".php", ".git", ".yaml", ".yml", ".sql", "wp-admin", "config", ".bak", ".save")
SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


async def security_middleware(request: Request, call_next):
    """Reject scanner probes with 403, add the security headers and the serving instance."""
    path = request.url.path.lower()
    if any(keyword in path for keyword in SCANNER_KEYWORDS):
        client_ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "unknown")
        logger.warning("BLOCKED_SCANNER path=%s ip=%s", path, client_ip)
        response = JSONResponse(status_code=403, content={"detail": "Forbidden"})
    else:
        response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    response.headers["X-Served-By"] = INSTANCE_NAME
    return response

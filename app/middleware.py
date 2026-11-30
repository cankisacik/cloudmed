"""
HTTP security middleware applied to every request.

* Blocks obvious vulnerability-scanner probes such as /.env or /wp-admin
  (ported from the MedLLM capstone) and logs the source IP to Cloud Logging.
* Adds security headers to every response. Strict-Transport-Security (HSTS)
  tells browsers to use HTTPS only for this host; TLS itself is terminated by
  Google's front end, which serves Cloud Run over HTTPS with a managed
  certificate and redirects plain HTTP to HTTPS.
"""

import logging

from fastapi import Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("security")

SCANNER_KEYWORDS = (".env", ".php", ".git", ".yaml", ".yml", ".sql", "wp-admin", "config", ".bak", ".save")
SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


async def security_middleware(request: Request, call_next):
    """Reject scanner probes with 403 and add the security headers."""
    path = request.url.path.lower()
    if any(keyword in path for keyword in SCANNER_KEYWORDS):
        client_ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "unknown")
        logger.warning("BLOCKED_SCANNER path=%s ip=%s", path, client_ip)
        response = JSONResponse(status_code=403, content={"detail": "Forbidden"})
    else:
        response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    return response

"""
Load generator for the GKE autoscaling / load-balancing demo (standard library only).

Same idea as the course's Lab 11 `load_test.py`, but time-bounded and aimed at
a CPU-heavy endpoint so the Horizontal Pod Autoscaler has something to react to:

* It registers one throw-away account, then N worker threads log in again and
  again (POST /api/v1/auth/login). Every login verifies a PBKDF2 hash with
  600 000 rounds inside the pod, which costs real CPU.
* Every 5 s it prints throughput, latency (mean / p95), status codes and how
  many requests each pod served (response header X-Served-By), so you can see
  the load balancer spread the traffic as the HPA adds pods.

Needs Python 3.10+. Run it against your own deployment only, next to
`kubectl -n cloudmed get hpa -w` and `kubectl -n cloudmed get pods -w`:

    python3 deploy/load_test.py https://cloudmed.example.com --workers 8 --duration 120
"""

import argparse
import collections
import secrets
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

lock = threading.Lock()
window = {"latencies": [], "status": collections.Counter(), "pods": collections.Counter()}
totals = {"requests": 0, "status": collections.Counter(), "pods": collections.Counter()}


def request(url: str, data: bytes | None = None, content_type: str | None = None, timeout: float = 30):
    """Send one request; return (status, served_by, latency_ms)."""
    req = urllib.request.Request(url, data=data, headers={"Content-Type": content_type} if content_type else {})
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            response.read()
            status, pod = response.status, response.headers.get("X-Served-By", "?")
    except urllib.error.HTTPError as exc:
        status, pod = exc.code, exc.headers.get("X-Served-By", "?")
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        status, pod = "error", "-"
    return status, pod, (time.perf_counter() - started) * 1000


def worker(base: str, form: bytes, stop: float) -> None:
    """Log in repeatedly until the deadline."""
    while time.time() < stop:
        status, pod, latency = request(f"{base}/api/v1/auth/login", form, "application/x-www-form-urlencoded")
        with lock:
            window["latencies"].append(latency)
            window["status"][status] += 1
            window["pods"][pod] += 1
            totals["requests"] += 1
            totals["status"][status] += 1
            totals["pods"][pod] += 1


def report(elapsed: float, interval: float) -> None:
    """Print and reset the statistics of the last interval."""
    with lock:
        latencies = sorted(window["latencies"])
        status, pods = dict(window["status"]), dict(window["pods"])
        for key in window:
            window[key] = [] if key == "latencies" else collections.Counter()
    if not latencies:
        print(f"[{elapsed:5.0f}s] no completed requests yet")
        return
    p95 = latencies[max(0, (95 * len(latencies) + 99) // 100 - 1)]
    print(
        f"[{elapsed:5.0f}s] {len(latencies) / interval:5.1f} req/s | mean {statistics.mean(latencies):6.0f} ms"
        f" | p95 {p95:6.0f} ms | status {status} | pods {len(pods)}: {pods}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="CPU load for the CloudMed HPA demo")
    parser.add_argument("base_url", help="e.g. https://cloudmed.example.com (your own deployment)")
    parser.add_argument("--workers", type=int, default=8, help="concurrent clients (1-32)")
    parser.add_argument("--duration", type=int, default=120, help="seconds of load (10-600)")
    args = parser.parse_args()
    if not 1 <= args.workers <= 32 or not 10 <= args.duration <= 600:
        parser.error("use 1-32 workers and 10-600 seconds")
    base = args.base_url.rstrip("/")

    username, password = f"loadtest_{secrets.token_hex(4)}", secrets.token_urlsafe(16)
    status, _, _ = request(
        f"{base}/api/v1/auth/register",
        f'{{"username": "{username}", "password": "{password}", "email": "{username}@example.com"}}'.encode(),
        "application/json",
    )
    if status != 201:
        raise SystemExit(f"Could not register the load-test account (HTTP {status}) - is {base} up?")
    form = urllib.parse.urlencode({"username": username, "password": password}).encode()
    print(f"Account {username} registered. {args.workers} workers, {args.duration} s against {base}\n")

    started = time.time()
    stop = started + args.duration
    threads = [threading.Thread(target=worker, args=(base, form, stop), daemon=True) for _ in range(args.workers)]
    for thread in threads:
        thread.start()
    interval = 5.0
    while any(thread.is_alive() for thread in threads):
        time.sleep(interval)
        report(time.time() - started, interval)

    print(f"\nTotal: {totals['requests']} requests in {time.time() - started:.0f} s")
    print(f"Status codes: {dict(totals['status'])}")
    print(f"Requests per pod: {dict(totals['pods'])}")
    print("Client-side timings include network overhead; check the HPA and pod count with kubectl.")


if __name__ == "__main__":
    main()

"""Minimal EPO OPS client: token refresh + adaptive throttling from response headers."""

import os
import re
import time

import httpx
from dotenv import load_dotenv

from config import CACHE

OPS = "https://ops.epo.org/3.2"
load_dotenv()

# seconds to wait after a request, depending on the service light colour
COLOR_FACTOR = {"green": 1, "yellow": 2, "red": 4}
MIN_WAIT = 3.0  # s between requests, even when OPS says green: bursts get the account flagged as a robot
# when OPS blocks us, until when (unix time): shared by all the scripts, since a request sent
# during the block seems to start it again
BLOCKED = CACHE / "ops_blocked_until"


def wait_if_blocked():
    try:
        until = float(BLOCKED.read_text())
    except (OSError, ValueError):
        return
    if until > time.time():
        print(f"  OPS blocked us earlier: waiting {until - time.time():.0f}s before the next request", flush=True)
        time.sleep(until - time.time())


class QuotaExceeded(Exception):
    """Hourly/weekly OPS quota reached: stop instead of hammering the server."""


def as_list(x):
    return x if isinstance(x, list) else [x]


class OpsClient:
    def __init__(self, service: str = "images"):
        """service: the throttling bucket to respect (images, search, inpadoc, retrieval...)."""
        self.service = service
        self.http = httpx.Client(timeout=60)
        self.token = None
        self.token_time = 0
        self.wait = MIN_WAIT  # seconds between requests, adjusted from headers
        self.last = 0.0
        self.last_response = None  # for quota_used()

    def _auth(self):
        r = self.http.post(
            f"{OPS}/auth/accesstoken",
            auth=(os.environ["OPS_KEY"], os.environ["OPS_SECRET"]),
            data={"grant_type": "client_credentials"},
        )
        r.raise_for_status()
        self.token = r.json()["access_token"]
        self.token_time = time.time()

    def _update_throttle(self, headers):
        """Parse e.g. 'busy (images=green:50, search=yellow:5, ...)' into a delay."""
        tc = headers.get("x-throttling-control", "")
        m = re.search(rf"{self.service}=(\w+):(\d+)", tc)
        if not m:
            return
        color, per_minute = m.group(1), int(m.group(2))
        if color == "black":
            self.wait = 60
        else:
            self.wait = max(60 / max(per_minute, 1) * COLOR_FACTOR.get(color, 4), MIN_WAIT)

    def get(self, path: str, retries: int = 5, **kwargs) -> httpx.Response:
        """GET {OPS}/rest-services/{path}. Returns the response (404 included); raises on other errors."""
        for attempt in range(retries):
            if self.token is None or time.time() - self.token_time > 15 * 60:  # tokens last 20 min
                self._auth()
            wait_if_blocked()
            time.sleep(max(0, self.last + self.wait - time.time()))

            headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"} | kwargs.pop("headers", {})
            r = self.http.get(f"{OPS}/rest-services/{path}", headers=headers, **kwargs)
            self.last = time.time()
            self.last_response = r
            self._update_throttle(r.headers)

            if r.status_code in (200, 404):
                return r
            if r.status_code in (400, 401) and "token" in r.text.lower():
                self.token = None  # expired token: re-auth and retry
                continue
            if r.status_code in (403, 429, 503):
                if "quota" in r.text.lower() and "exceeded" in r.text.lower():
                    raise QuotaExceeded(r.text[:300])
                pause = int(r.headers.get("retry-after", 0) or 0) or 30 * (attempt + 1)
                if pause > 3600:  # OPS sends milliseconds (seen: 289289 with CLIENT.RobotDetected)
                    pause = pause / 1000
                pause = min(pause, 900)
                why = "robot detected" if "RobotDetected" in r.text else f"HTTP {r.status_code}"
                print(f"  throttled ({why}), pausing {pause:.0f}s", flush=True)
                BLOCKED.parent.mkdir(parents=True, exist_ok=True)
                BLOCKED.write_text(str(time.time() + pause))
                time.sleep(pause)
                kwargs["headers"] = headers
                continue
            if r.status_code in (500, 502, 504):  # transient server errors are common on OPS
                pause = 5 * (attempt + 1)
                print(f"  server error (HTTP {r.status_code}), retrying in {pause}s")
                time.sleep(pause)
                kwargs["headers"] = headers
                continue
            r.raise_for_status()
        r.raise_for_status()
        return r

    def quota_used(self, r: httpx.Response) -> str:
        used = int(r.headers.get("x-registeredquotaperweek-used", 0))
        return f"{used / 1e6:.1f} MB"

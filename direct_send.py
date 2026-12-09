#!/usr/bin/env python3
"""
Direct HTTP version: no browser, no page rendering.

The AP Classroom sign-in is an Okta hosted-widget flow, so the whole "send me
an email" sequence is four JSON calls to prod.idp.collegeboard.org:

    GET  /oauth2/{authzId}/v1/authorize          -> HTML holding a stateToken
    POST /idp/idx/introspect  {stateToken}       -> stateHandle
    POST /idp/idx/identify    {identifier, stateHandle}
    POST /idp/idx/challenge   {authenticator:{id}, stateHandle}              (Select Email)
    POST /idp/idx/challenge   {authenticator:{id, methodType:"email"}, ...}  (Send me an email)

The challenge step hands back the same stateHandle it was given, so every
resend after the first is a single POST of that last body.

Usage:
    python3 direct_send.py --email you@example.com --loops 5 --delay 30
"""

import argparse
import json
import random
import re
import sys
import time
from datetime import datetime

import requests

IDP = "https://prod.idp.collegeboard.org"
AUTHZ_ID = "aus3koy55cz6p83gt5d7"          # AP Classroom / account.collegeboard.org
CLIENT_ID = "0oa3koxakyZGbffcq5d7"

RATE_LIMIT_BASE = 20          # seconds; doubles per retry when no Retry-After

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def js_unescape(s):
    """Undo the \\x3D / \\u003d escapes Okta embeds in the widget config."""
    if "\\" not in s:
        return s
    return s.encode().decode("unicode_escape").encode("latin-1", "ignore").decode()


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


class Flow:
    def __init__(self, email):
        self.email = email
        self.s = requests.Session()
        self.s.headers.update({
            "user-agent": UA,
            "accept-language": "en-US,en;q=0.9",
            "origin": IDP,
        })
        self.state_handle = None
        self.authenticator_id = None

    # -- plumbing ---------------------------------------------------------
    def _post(self, path, payload, retries=6):
        """POST an IDX step, absorbing 429 rate limits.

        A 429 still carries a usable stateHandle, so the session survives:
        wait out Retry-After (or back off) and replay the same body.
        """
        for attempt in range(1, retries + 1):
            r = self.s.post(
                f"{IDP}/idp/idx/{path}",
                json=payload,
                headers={
                    "accept": "application/json; okta-version=1.0.0",
                    "content-type": "application/json",
                    "x-okta-user-agent-extended":
                        "okta-auth-js/7.14.4 okta-signin-widget/7.46.3 okta-hosted",
                    "referer": f"{IDP}/oauth2/{AUTHZ_ID}/v1/authorize",
                },
                timeout=30,
            )
            if r.status_code == 200:
                return r.json()

            if r.status_code == 429:
                wait = self._retry_after(r.headers)
                if wait is None:
                    wait = min(RATE_LIMIT_BASE * (2 ** (attempt - 1)), 300)
                log(f"  429 rate limited on {path}; waiting {wait:.0f}s "
                    f"(attempt {attempt}/{retries})")
                if attempt == retries:
                    raise RuntimeError(
                        "still rate limited after "
                        f"{retries} attempts - raise --delay or lower --loops")
                time.sleep(wait)
                continue

            raise RuntimeError(f"{path} -> HTTP {r.status_code}: {r.text[:300]}")
        raise RuntimeError("retry loop exited unexpectedly")

    @staticmethod
    def _retry_after(headers):
        """Retry-After in seconds, from either header form."""
        for key in ("retry-after", "Retry-After"):
            val = headers.get(key)
            if not val:
                continue
            val = str(val).strip()
            if val.isdigit():
                return float(val)
            try:
                from email.utils import parsedate_to_datetime
                return max(0.0, parsedate_to_datetime(val).timestamp() - time.time())
            except Exception:
                return None
        return None

    @staticmethod
    def _remediation(data, name):
        for item in data.get("remediation", {}).get("value", []):
            if item.get("name") == name:
                return item
        return None

    # -- steps ------------------------------------------------------------
    def start(self):
        """login page -> mslogin authUrl -> authorize HTML -> stateToken
        -> introspect -> stateHandle.

        The stateToken in the HTML is JS-escaped (\x3D, \u003d ...); it has to
        be unescaped or Okta answers 401 'session has expired'.
        """
        self.s.get("https://account.collegeboard.org/login/login", timeout=30,
                   headers={"accept": "text/html"})
        auth_url = self.s.post(
            "https://mslogin.collegeboard.org/login/auth/url",
            json={"signOnPolicy": "DEFAULT"}, timeout=30,
            headers={"accept": "application/json",
                     "content-type": "application/json",
                     "origin": "https://account.collegeboard.org"}).json()["authUrl"]

        r = self.s.get(auth_url, timeout=30, headers={"accept": "text/html"})
        m = re.search(r'"stateToken"\s*:\s*"([^"]+)"', r.text)
        if not m:
            raise RuntimeError(f"stateToken not found (HTTP {r.status_code}, "
                               f"{len(r.text)} bytes)")
        token = js_unescape(m.group(1))
        data = self._post("introspect", {"stateToken": token})
        self.state_handle = data["stateHandle"]
        log(f"  state established (token {len(m.group(1))} -> {len(token)} chars)")

    def identify(self):
        data = self._post("identify",
                          {"identifier": self.email,
                           "stateHandle": self.state_handle})
        self.state_handle = data["stateHandle"]

        item = self._remediation(data, "select-authenticator-authenticate")
        if not item:
            names = [x.get("name") for x in data.get("remediation", {}).get("value", [])]
            raise RuntimeError(f"no authenticator list in identify (got {names})")
        options = item["value"][0]["options"]
        for opt in options:
            label = (opt.get("label") or "").lower()
            authn_id = opt["value"]["form"]["value"][0]["value"]
            if "email" in label:
                self.authenticator_id = authn_id
                log(f"  email authenticator: {authn_id}")
                return
        raise RuntimeError(f"no email authenticator among {[o.get('label') for o in options]}")

    def select_email(self):
        self._post("challenge", {
            "authenticator": {"id": self.authenticator_id},
            "stateHandle": self.state_handle,
        })

    def send_email(self):
        data = self._post("challenge", {
            "authenticator": {"id": self.authenticator_id, "methodType": "email"},
            "stateHandle": self.state_handle,
        })
        # the state handle is stable across resends; keep whatever comes back
        self.state_handle = data.get("stateHandle", self.state_handle)
        if "too many" in json.dumps(data).lower() or "try again later" in json.dumps(data).lower():
            raise RuntimeError("Okta is throttling this account: "
                               f"{json.dumps(data)[:200]}")
        return data


def describe(data):
    enroll = data.get("currentAuthenticatorEnrollment") or {}
    payload = (enroll.get("value") or {}).get("payload") or {}
    try:
        to = payload["profile"]["email"]
    except Exception:
        to = payload.get("hint") or "?"
    rems = [x.get("name") for x in data.get("remediation", {}).get("value", [])]
    return {"to": to, "channel": payload.get("channel"),
            "awaiting_code": "challenge-authenticator" in rems,
            "remediations": rems}


def main():
    ap = argparse.ArgumentParser(description="Direct HTTP email-verification loop.")
    ap.add_argument("--email", required=True)
    ap.add_argument("--loops", type=int, default=5)
    ap.add_argument("--delay", type=float, default=30)
    ap.add_argument("--jitter", type=float, default=0.2)
    args = ap.parse_args()

    loops = max(1, min(args.loops, 100000000000000000000000000))
    log(f"email={args.email} loops={loops} delay={args.delay}s")

    f = Flow(args.email)
    try:
        f.start()
        f.identify()
        f.select_email()
        log("  selected Email authenticator")

        for i in range(1, loops + 1):
            t0 = time.perf_counter()
            data = f.send_email()
            info = describe(data)
            log(f"  [{i}/{loops}] sent in {time.perf_counter()-t0:.2f}s -> "
                f"{info['to']} (channel={info['channel']}, "
                f"awaiting_code={info['awaiting_code']})")
            if i < loops:
                d = max(0.3, args.delay * (1 + random.uniform(-args.jitter, args.jitter)))
                log(f"  waiting {d:.0f}s ...")
                time.sleep(d)
        return 0
    except Exception as e:
        log(f"ERROR: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

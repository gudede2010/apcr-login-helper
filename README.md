# AP Classroom verification-email helper

Two small Python tools that drive the College Board / Okta sign-in flow on
`apclassroom.collegeboard.org` and request the **"Send me an email"**
verification code N times, with a configurable delay between rounds.

The login was flaky for some accounts — the first code often never arrived, and
requesting it a few more times usually got one through. These scripts automate
exactly that: click through the flow, send the email, go back, repeat.

- **`ap_login_loop.py`** — drives a real Chrome window with Playwright.
- **`direct_send.py`** — same result over plain HTTP, no browser at all.

Nothing here bypasses authentication. It requests a code from College Board the
same way the website does; you still need access to the inbox to finish signing
in. Use it on your own account.

---

## Requirements

| | |
|---|---|
| Python | 3.9 or newer |
| Browser mode | Google Chrome installed (Playwright drives it via `channel="chrome"`) |
| Packages | `playwright`, `requests` |

## Install

```bash
git clone https://github.com/gudede2010/apcr-login-helper.git
cd apcr-login-helper

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install playwright requests
```

If Chrome is not installed, or you prefer Playwright's bundled build:

```bash
python -m playwright install chromium
```

(The scripts ask for `chrome` first; a bundled Chromium works too if you change
`channel="chrome"` in `ap_login_loop.py`.)

---

## Quick start

Browser mode — opens a visible window, ~1.3 s per round:

```bash
python ap_login_loop.py --email you@example.com
```

HTTP mode — no browser, ~0.45 s per round:

```bash
python direct_send.py --email you@example.com
```

Both send **5 emails, 30 seconds apart** by default. For a typical run:

```bash
python ap_login_loop.py --email you@example.com --loops 5 --delay 40
```

### Finish the login (browser mode)

The last screen asks for the code that lands in your inbox. Let the script
prompt you for it and submit it:

```bash
python ap_login_loop.py --email you@example.com --loops 3 --delay 40 --ask-code
```

```
verification code (blank to skip): 123456
  entered code (6 chars)
  signed in -> https://apclassroom.collegeboard.org/...
```

`direct_send.py` sends only — it has no way to read your inbox, so it stops
after the last send.

---

## Options — `ap_login_loop.py`

| Flag | Default | Meaning |
|---|---|---|
| `--email` | *required* | Account email address |
| `--loops` | `5` | How many emails to request |
| `--delay` | `30` | Seconds between rounds |
| `--jitter` | `0.2` | Random ±20 % on the delay, so pacing isn't robotic |
| `--code-page` | `auto` | Post-send page type: `auto` detects it, `field` expects the code input, `link` clicks "Enter a verification code instead" first |
| `--ask-code` | off | After the last send, prompt for the emailed code and submit it |
| `--headless` | off | Run without a visible window |
| `--dry-run` | off | Walk to the Send screen and stop — sends nothing |
| `--keep-open` | off | Leave the browser open when the loop ends |

## Options — `direct_send.py`

| Flag | Default | Meaning |
|---|---|---|
| `--email` | *required* | Account email address |
| `--loops` | `5` | How many emails to request |
| `--delay` | `30` | Seconds between rounds |
| `--jitter` | `0.2` | Random ±20 % on the delay |

### Which one should I use?

| | `ap_login_loop.py` | `direct_send.py` |
|---|---|---|
| Speed | ~1.3 s + delay per round | ~0.45 s + delay per round |
| Needs Chrome | yes | no |
| Can finish the login | yes (`--ask-code`) | no |
| Survives UI changes | mostly (selector driven) | yes (no UI at all) |
| Hits rate limits sooner | no | yes |

Start with the browser version. Reach for `direct_send.py` when you want speed
or a server without a display.

---

## What it actually does

```
apclassroom.collegeboard.org
  → Sign In: type the email → Next
  → "Verify it's you with a security method" → Select (under Email)
  → "Verify with your email" → Send me an email
  → Verify with something else            ← back to the method list
  → wait <delay>
  → Select (under Email) → Send me an email → … (N times)
```

The post-send screen comes in two shapes depending on the account:

- **field** — "We sent you a verification email…", code input right there.
- **link** — "…click the link below to enter the code", where the input only
  appears after clicking **Enter a verification code instead**.

`--code-page auto` (the default) handles both.

### How the browser version stays reliable

- Controls are activated from the **keyboard** (focus + `Enter`) first, so no
  coordinates are involved and neither an overlay nor a shifted layout can
  swallow the action. Falls back to a mouse click, then offset clicks
  (+6/+14/+22 px), then a DOM click. Log lines say which path ran.
- The OneTrust cookie banner loads late and intercepts clicks; it is dismissed
  once and neutralised before clicking.
- If the run dies, a full-page screenshot goes to `errors/<timestamp>-error.png`
  and the URL it was on is logged.

### How the HTTP version works

The sign-in is an Okta hosted widget, so the flow is a handful of JSON calls on
port 443 — no HTML parsing of forms:

| Action | Request |
|---|---|
| bootstrap | `GET account.collegeboard.org/login/login` then `POST mslogin.collegeboard.org/login/auth/url` |
| open the widget | `GET <authUrl>` → HTML containing `"stateToken":"…"` |
| start the flow | `POST /idp/idx/introspect` `{stateToken}` → `stateHandle` |
| submit the email | `POST /idp/idx/identify` `{identifier, stateHandle}` |
| Select (Email) | `POST /idp/idx/challenge` `{authenticator:{id}, stateHandle}` |
| **Send me an email** | `POST /idp/idx/challenge` `{authenticator:{id, methodType:"email"}, stateHandle}` |

Two details that matter if you adapt it:

- The `stateToken` in the HTML is JS-escaped (`\x3D`, `\u003d`). Send it raw and
  Okta answers `401 The session has expired` — unescape it first.
- The `challenge` call returns the **same** `stateHandle`, so every resend after
  the first is that one POST repeated.

---

## Troubleshooting

**"Too many attempts. Try again later."**
Okta is locking the account out. The script keeps going through the banner
(buttons shift down, the click logic compensates) and only stops after 3 rounds
refused in a row, saving a screenshot as `errors/<ts>-throttled.png`. Wait it
out — 5–15 minutes, longer after repeated trips. Running again during the
lockout extends it.

**`HTTP 429` from `direct_send.py`**
Rate limited — it fires rounds far faster than a human. The client waits on
`Retry-After`, otherwise backs off 20 s → 40 s → 80 s (capped at 5 min, 6
attempts) and replays the same call, because the session survives a 429. If it
gives up, raise `--delay` (30–60 s) and let the account cool down.

**The code never appears in the inbox**
That is the problem these scripts exist for: send again after the delay, and
check the newest email — a later send can invalidate an earlier code.

**Nothing is clicked / it fails on a small screen**
Run without `--headless` to watch it. Every action is logged:
`activated: … (keyboard)`, `clicked: …`, `clicked: … (offset +14px)`,
`clicked: … (DOM)`.

**Windows**
The scripts are plain Python and the HTTP version is OS-independent. For the
browser version, the `.venv\Scripts\activate` path is in the install section.

---

## Files

```
ap_login_loop.py   browser automation (Playwright)
direct_send.py     HTTP-only client (requests)
errors/            created on failure — screenshots, git-ignored
README.md
```

## A note on pacing

Every round is a real email from College Board's servers. Keep `--delay` at 30 s
or more and `--loops` modest; the whole point of the delay is to stay under the
mail and attempt limits. The scripts no longer cap `--loops`, so nothing stops a
typo like `--loops 500` except your own judgement — it will simply grind through
the backoff while the account gets throttled. If you find yourself needing more
than a handful of rounds every time, the fix is patience, not volume.

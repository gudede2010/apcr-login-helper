# AP Classroom email-verification loop

Automates the College Board / Okta sign-in flow on
`apclassroom.collegeboard.org` and clicks **Send me an email** N times, with a
configurable delay between rounds.

## The flow it walks

Setup, done once (this part tolerates the two possible entry screens):

```
apclassroom.collegeboard.org
  -> Sign In: type email -> [Next]
  -> "Verify it's you with a security method"   (or "Verify with your password" -> [Forgot password?])
      (the script only clicks Forgot password? if that screen is actually shown)
  -> [Select] under Email
```

Then a fixed loop, repeated N times, with no inspection between rounds:

```
  -> [Send me an email]
  -> [Verify with something else]        <- back to the method list
  -> wait <delay>
  -> [Select] under Email
  -> [Send me an email]
  -> [Verify with something else]
  -> wait <delay>
  ...
```

The post-send screen comes in two shapes, depending on the account:

- **field** — "We sent you a verification email... enter the one-time code",
  with the input right there.
- **link** — "To continue, click the verification link in your email or click
  the link below to enter the code", where the input only appears after
  **Enter a verification code instead**.

`--code-page auto` (the default) handles both: it waits briefly for the input,
and if there isn't one, clicks the link. Use `field` or `link` to force one when
you know which account you're driving.

The email comes from `noreply@myaccount.collegeboard.org`.
Each send issues a fresh code, so after the loop read the newest email — or let
the script do it with `--ask-code`.

## Setup

The venv is already built in `.venv/` (Python 3.13 + Playwright 1.65.3). To use it:

```bash
cd "~/Desktop/code/Random Stuff/apclassroom-auto"
source .venv/bin/activate      # then plain `python` is the venv one
```

Or skip activating and call the interpreter directly: `.venv/bin/python`.

To rebuild it from scratch:

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install playwright
```

It drives your installed Google Chrome (`channel="chrome"`), so no browser
download is needed. If Chrome is missing: `./.venv/bin/python -m playwright install chromium`.

## Usage

```bash
# 5 sends, 30s apart (defaults)
./.venv/bin/python ap_login_loop.py --email you@example.com

# custom loop count and delay
./.venv/bin/python ap_login_loop.py --email you@example.com --loops 4 --delay 45

# watch it happen in a visible window (recommended the first time)
./.venv/bin/python ap_login_loop.py --email you@example.com --loops 3 --delay 40

# send, then paste the code from your inbox to finish signing in
./.venv/bin/python ap_login_loop.py --email you@example.com --loops 3 --delay 40 --ask-code

# walk to the Send button without emailing anything
./.venv/bin/python ap_login_loop.py --email you@example.com --dry-run
```

| flag | default | meaning |
|---|---|---|
| `--email` | required | account email |
| `--loops` | 5 | how many emails to request (capped at 25) |
| `--delay` | 30 | seconds between rounds |
| `--jitter` | 0.2 | random ±20% on the delay so pacing isn't robotic |
| `--headless` | off | run without a visible window |
| `--dry-run` | off | stop at the Send screen, send nothing |
| `--code-page` | `auto` | post-send page type: `auto` detects it, `field` expects the code input directly, `link` clicks "Enter a verification code instead" first |
| `--ask-code` | off | after the last send, prompt for the code and submit it |
| `--keep-open` | off | leave the browser open at the end |

## How it's built

Two phases, deliberately different in style:

- **Setup** (sign in → method list) reads the page a little: it waits for the
  email field, and it clicks `Forgot password?` only when that link exists, so
  the same script works for accounts that land on "Verify with your password"
  and for accounts that go straight to "Verify it's you with a security method".
- **The loop** is a flat sequence of clicks with fixed waits — `Select (Email)`
  → `Send me an email` → `Verify with something else` → sleep. Nothing is
  inspected between rounds; it assumes the pages behave predictably once the
  flow is running.

Nothing is written to disk while the flow runs. If the script dies (exception or
Ctrl+C) it saves one full-page screenshot to `errors/<timestamp>-error.png` and
logs the URL it was on, so a failure can be inspected afterwards. The only other
page-state handling left is the OneTrust
cookie banner, which loads late and otherwise swallows clicks (it is clicked
away / hidden before each click).

## Notes

- This is a UI automation of your own account's normal flow — it doesn't bypass
  anything. Access still requires a code delivered to your inbox.
- Keep `--loops` modest. Each round is a genuine email from College Board's
  servers; spammy pacing can trip their rate limits or mail throttling, which
  is exactly what the delay is for. The flow also has a resend cooldown that the
  script waits out automatically (`wait_send_enabled`).
- The codes are usually short-lived. Read the latest email; older codes may be
  invalidated by the newer send.
- Controls are activated from the **keyboard** by default: the element is
  focused and `Enter` is pressed, so no coordinates are involved and neither an
  overlay nor a shifted layout can swallow the action. If the element isn't
  focusable the script falls back to a mouse click, then to offset clicks
  (+6/+14/+22 px, for the layout shift caused by the attempt banner), then to a
  DOM click. Log lines say which path ran: `(keyboard)`, nothing (mouse),
  `(offset +Npx)`, `(DOM)`.
- If College Board shows **"Too many attempts. Try again later."** the attempt
  banner is injected above the method buttons and pushes them down. The run
  continues through the banner and only stops (exit **2**) after 3 rounds
  refused in a row — the first sighting is screenshotted as
  `errors/<ts>-throttled.png`.
- Requires the `.venv` (Playwright installed inside it) and a GUI session for the
  headed mode; `--headless` works over SSH.

## Two ways to run it

| | browser (`ap_login_loop.py`) | direct HTTP (`direct_send.py`) |
|---|---|---|
| rounds/min | ~25 | ~120 |
| per round | ~1.3 s + delay | ~0.45 s + delay |
| needs Chrome | yes | no |
| code field / `--ask-code` | yes | no (send only) |

### `direct_send.py` — no browser at all

The widget is an Okta hosted login, so the whole flow is five JSON calls to
`prod.idp.collegeboard.org` (port 443, nothing special):

```
GET  https://account.collegeboard.org/login/login
POST https://mslogin.collegeboard.org/login/auth/url   {"signOnPolicy":"DEFAULT"}  -> authUrl
GET  <authUrl>                                          -> HTML holding "stateToken":"..."
POST /idp/idx/introspect   {"stateToken": ...}          -> stateHandle
POST /idp/idx/identify     {"identifier": ..., "stateHandle": ...}
POST /idp/idx/challenge    {"authenticator":{"id": ...}, "stateHandle": ...}                  (Select)
POST /idp/idx/challenge    {"authenticator":{"id": ..., "methodType":"email"}, ...}           (Send)
```

Two things that make it work and are easy to get wrong:

- the `stateToken` in the HTML is JS-escaped (`\x3D`, `\u003d`); send it raw
  and Okta replies `401 The session has expired` — it must be unescaped first.
- the `challenge` step returns the **same** `stateHandle`, so every resend after
  the first is just that one POST repeated.

```bash
./.venv/bin/python direct_send.py --email you@example.com --loops 5 --delay 30
```

Because it is fast, it hits the rate limit more easily than the browser does:
`HTTP 429` means Okta is throttling the challenge endpoint. The response still
carries a valid `stateHandle`, so the client waits out `Retry-After` (or backs
off 20 s, 40 s, 80 s … capped at 5 min for 6 attempts) and replays the same
call instead of aborting. If it gives up it says so — wait a few minutes, or
raise `--delay`.

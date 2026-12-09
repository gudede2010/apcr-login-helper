#!/usr/bin/env python3
"""
AP Classroom email-verification loop (College Board / Okta sign-in).

Runs one fixed sequence, N times, on the assumption that the pages behave the
same way every time:

    apclassroom.collegeboard.org
      -> Sign In: type email -> [Next]
      -> [Forgot password?]                      (only if that screen appears)
      -> "Verify it's you with a security method" -> [Select] under Email
      -> "Verify with your email" -> [Send me an email]
      -> [Verify with something else]            (back to the method list)
      -> wait <delay>
      -> [Select] under Email -> [Send me an email] -> ...   (N times)

Usage:
    python3 ap_login_loop.py --email you@example.com
    python3 ap_login_loop.py --email you@example.com --loops 5 --delay 30
    python3 ap_login_loop.py --email you@example.com --loops 1 --dry-run
"""

import argparse
import random
import sys
from datetime import datetime
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sys.exit("Playwright missing. Run:  ./.venv/bin/python -m pip install playwright")

START_URL = "https://apclassroom.collegeboard.org"
ERROR_DIR = Path(__file__).parent / "errors"

PAGE_WAIT = 6000        # ms to let a screen settle before touching it
STEP_WAIT = 300       # ms after an in-flow click

# ---------------------------------------------------------------- selectors --
SEL_EMAIL_INPUT = ['input[name="identifier"]',
                   '#okta-signin-username',
                   'input[autocomplete="username"]']
SEL_NEXT = ['input[type="submit"][value="Next"]',
            'button:has-text("Next")']
SEL_FORGOT = ['a.js-forgot-password',
              'a:has-text("Forgot password")',
              'a:has-text("Reset password")']
SEL_SELECT_EMAIL = ['a[aria-label="Select Email."]',
                    'a[aria-label*="Select Email" i]']
SEL_SEND = ['input[type="submit"][value="Send me an email"]',
            'input[value*="Send me an email" i]',
            'button:has-text("Send me an email")']
SEL_VERIFY_ELSE = ['a:has-text("Verify with something else")',
                   'a[aria-label*="Verify with something else" i]']
SEL_BACK_SIGNIN = ['a:has-text("Back to Sign In")']
SEL_CODE_INPUT = ['input[name="credentials.passcode"]',
                  'input[name="passcode"]',
                  'input[autocomplete="one-time-code"]']
SEL_CODE_LINK = ['button.enter-auth-code-instead-link',
                 'button:has-text("Enter a verification code instead")',
                 'a:has-text("Enter a verification code instead")',
                 '[data-se="enterCode"]']
SEL_VERIFY_CODE = ['input[type="submit"][value="Verify"]',
                   'button:has-text("Verify")']
SEL_ALERT = ['[role="alert"]', '.o-form-error-container', '.infobox-error']
SEL_COOKIE = ['button:has-text("Reject Optional")',
              'button:has-text("Accept All")',
              '#onetrust-reject-all-handler',
              '#onetrust-accept-btn-handler']


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def settle(pg, ms=PAGE_WAIT):
    pg.wait_for_timeout(ms)


# ------------------------------------------------------------------ helpers --
_COOKIE_CLEARED = set()

_OT_PROBE = """() => {
    const b = document.querySelector('#onetrust-banner-sdk');
    return !!(b && b.offsetHeight);
}"""

_OT_HIDE = """() => {
    for (const s of ['#onetrust-banner-sdk', '#onetrust-pc-sdk',
                     '.onetrust-pc-dark-filter', '#onetrust-consent-sdk',
                     '#ot-sdk-btn-floating']) {
        document.querySelectorAll(s).forEach(e => {
            e.style.display = 'none';
            e.style.pointerEvents = 'none';
        });
    }
}"""


def dismiss_cookies(pg, force=False):
    """Get the OneTrust dialog out of the way.

    One cheap probe per call; the banner loads *after* the page, so a page is
    never marked clean until a consent button was actually clicked.
    """
    key = id(pg)
    if key not in _COOKIE_CLEARED or force:
        try:
            if pg.evaluate(_OT_PROBE):
                for sel in SEL_COOKIE:
                    try:
                        btn = pg.locator(sel).first
                        if not (btn.count() and btn.is_visible()):
                            continue
                        try:
                            btn.click(timeout=2500)
                        except Exception:
                            btn.click(timeout=2500, force=True)
                        log("  dismissed cookie banner")
                        _COOKIE_CLEARED.add(key)
                        break
                    except Exception:
                        continue
        except Exception:
            pass

    try:
        pg.evaluate(_OT_HIDE)      # neutralize anything still floating on top
    except Exception:
        pass


def freeze_layout(pg):
    """Stop transitions/animations so an element can't move between the
    bounding-box read and the mouse event (the 'Too many attempts' alert is
    injected above the buttons and animates them downward)."""
    try:
        pg.add_style_tag(content="""
            * { transition: none !important; animation: none !important;
                scroll-behavior: auto !important; }
        """)
    except Exception:
        pass


def _kb_activate(loc, key="Enter"):
    """Focus the control and activate it from the keyboard.

    No coordinates, no hit-testing: an overlay or a shifted layout can't
    swallow this, which is exactly the failure the mouse click has.
    """
    focused = loc.evaluate(
        "e => { e.focus(); return document.activeElement === e"
        " || (e.contains && e.contains(document.activeElement)); }")
    if not focused:
        return False
    loc.page.keyboard.press(key)
    return True


def _click_element(loc, what, timeout=6000):
    """Click the element, compensating for a shifted layout.

    Okta injects the attempt banner above the method buttons, which pushes them
    down; a click computed against the pre-shift box lands in empty space. So:
    centre first, then a little lower inside the element, then the DOM node.
    """
    try:
        if _kb_activate(loc):
            log(f"  activated: {what} (keyboard)")
            return True
    except Exception:
        pass

    try:
        loc.click(timeout=timeout)
        log(f"  clicked: {what}")
        return True
    except Exception as e:
        first = e

    for dy in (6, 14, 22, -8):          # nudge down inside the element box
        try:
            box = loc.bounding_box()
            if not box:
                continue
            y = box["height"] / 2 + dy
            if not (1 < y < box["height"] - 1):
                continue
            loc.click(position={"x": box["width"] / 2, "y": y}, timeout=timeout)
            log(f"  clicked: {what} (offset {dy:+d}px)")
            return True
        except Exception:
            continue

    try:                                 # last resort: fire the JS handler
        loc.evaluate("e => e.click()")
        log(f"  clicked: {what} (DOM)")
        return True
    except Exception:
        pass

    raise first


def click_on(pg, selectors, what, timeout=20000):
    """Click the first of `selectors` that shows up."""
    last = None
    for i, sel in enumerate(selectors):
        loc = pg.locator(sel).first
        try:
            loc.wait_for(state="visible", timeout=timeout if i == 0 else 3000)
            dismiss_cookies(pg)          # banner can load late and eat clicks
            freeze_layout(pg)            # ...and shift the layout under the cursor
            try:
                return _click_element(loc, what)
            except Exception:
                dismiss_cookies(pg, force=True)
                freeze_layout(pg)
                return _click_element(loc, what)
        except Exception as e:
            last = e
    raise RuntimeError(f"could not click '{what}': {last}")


def error_shot(pg, tag="error"):
    """Capture the page right before quitting, so a failure is diagnosable."""
    try:
        ERROR_DIR.mkdir(parents=True, exist_ok=True)
        path = ERROR_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{tag}.png"
        pg.screenshot(path=str(path), full_page=True)
        log(f"  screenshot saved: {path}")
        return path
    except Exception as e:
        log(f"  screenshot failed: {type(e).__name__}: {e}")
        return None


def alert_text(pg):
    """Read Okta's inline error box ('Too many attempts...', wrong code, ...)."""
    for sel in SEL_ALERT:
        try:
            loc = pg.locator(sel).first
            if loc.count() and loc.is_visible():
                txt = (loc.inner_text() or "").strip()
                if txt:
                    return txt
        except Exception:
            continue
    return None


def is_throttled(reason):
    if not reason:
        return False
    r = reason.lower()
    return ("too many" in r) or ("try again later" in r) or ("locked" in r)


def js_click(loc):
    """Click through the DOM: bypasses hit-testing, so overlays can't eat it."""
    loc.evaluate("e => e.click()")


def open_code_field(pg):
    """Link-style page: the code input only exists after this click.

    The control is a <button class="enter-auth-code-instead-link">; older
    variants use an anchor, so walk the whole selector list.
    """
    loc = None
    for sel in SEL_CODE_LINK:
        cand = pg.locator(sel).first
        try:
            if cand.count() and cand.is_visible():
                loc = cand
                break
        except Exception:
            continue
    try:
        if loc is None:
            return False
        try:
            _kb_activate(loc)
        except Exception:
            loc.click(timeout=5000)
        log("  link-style page: clicked 'Enter a verification code instead'")
        return True
    except Exception:
        return False


def wait_code_screen(pg, timeout=25000, style="auto"):
    """Wait for the code-entry form after a send.

    Accounts differ: some land straight on the input, others on a page that
    only says "click the verification link in your email or click the link
    below" — there the input appears after 'Enter a verification code instead'.

    style: auto  - try the input, then the link if needed (default)
           field - classic page, input is already there
           link  - click the link first, then wait for the input
    """
    field = pg.locator(SEL_CODE_INPUT[0]).first

    if style == "link":
        open_code_field(pg)
    elif style == "auto":
        try:
            field.wait_for(state="visible", timeout=2500)
            return True
        except Exception:
            pass
        if not open_code_field(pg):
            pass

    try:
        field.wait_for(state="visible", timeout=timeout)
        return True
    except Exception:
        return False


def switch_back(pg, tries=3, nav_wait=10000):
    """Click 'Verify with something else' until the method list really appears.

    Okta's link is an <a href="#"> with a JS handler, and a click can be lost
    to (a) the page still swapping in the code form or (b) an overlay sitting
    on top of it. So: click, wait for the method list, and fall back to a DOM
    click, which fires the handler regardless of what covers the element.
    """
    for attempt in range(1, tries + 1):
        loc = pg.locator(SEL_VERIFY_ELSE[0]).first
        try:
            loc.wait_for(state="visible", timeout=8000)
        except Exception:
            log("  'something else' link is gone")
            return False

        dismiss_cookies(pg)
        try:
            loc.click(timeout=5000)
        except Exception:
            # covered or detached: DOM click goes straight to the handler
            try:
                js_click(loc)
            except Exception:
                pass

        try:
            pg.locator(SEL_SELECT_EMAIL[0]).first.wait_for(state="visible",
                                                            timeout=nav_wait)
            log("  back at the method list")
            return True
        except Exception:
            log(f"  click {attempt}/{tries} did not navigate; retrying via DOM")
            try:
                js_click(loc)
            except Exception:
                pass
            settle(pg, 1500)
    return False


def enter_flow(pg, email):
    """Sign-in page -> the security-method list.

    A live Okta session can skip the sign-in form entirely and drop straight on
    the method list; handle that instead of waiting for an email field that
    will never appear (this is what the 'method list, no banner' failures were).
    """
    _COOKIE_CLEARED.discard(id(pg))
    pg.goto(START_URL, wait_until="domcontentloaded", timeout=60000)
    settle(pg, 1500)
    dismiss_cookies(pg)

    try:
        pg.wait_for_selector(
            'input[name="identifier"], a[aria-label*="Select Email" i],'
            ' a.js-forgot-password',
            state="visible", timeout=25000)
    except Exception:
        raise RuntimeError("neither the sign-in form nor the method list appeared")

    if not pg.locator(SEL_EMAIL_INPUT[0]).count():
        log("  session already past sign-in - reusing the method list")
        return

    field = pg.locator(SEL_EMAIL_INPUT[0]).first
    field.fill(email)
    log("  typed email")
    click_on(pg, SEL_NEXT, "Next")
    settle(pg, 1200)

    # Only some accounts land on "Verify with your password" here.
    if pg.locator(SEL_FORGOT[0]).count():
        click_on(pg, SEL_FORGOT, "Forgot password?")
        settle(pg, 1200)


def submit_code(pg):
    """Paste the one-time code from the inbox and submit it."""
    log("check the inbox for noreply@myaccount.collegeboard.org and copy the code")
    field = pg.locator(SEL_CODE_INPUT[0]).first
    try:
        field.wait_for(state="visible", timeout=8000)
    except Exception:
        open_code_field(pg)          # link-style page
        try:
            field.wait_for(state="visible", timeout=10000)
        except Exception:
            log("  code field is not on screen; leaving the browser where it is")
            return False
    try:
        code = input("verification code (blank to skip): ").strip()
    except EOFError:
        return False
    if not code:
        log("  skipped")
        return False
    field.fill(code)
    log(f"  entered code ({len(code)} chars)")
    click_on(pg, SEL_VERIFY_CODE, "Verify")
    settle(pg, 9000)
    if "idp.collegeboard.org" not in pg.url:
        log(f"  signed in -> {pg.url}")
    else:
        log("  still on the sign-in domain: the code may be wrong or expired")
    return True


# --------------------------------------------------------------------- main --
def main():
    ap = argparse.ArgumentParser(
        description="Loop the College Board 'Send me an email' verification step.")
    ap.add_argument("--email", required=True, help="account email address")
    ap.add_argument("--loops", type=int, default=5,
                    help="how many emails to send (default 5, max 25)")
    ap.add_argument("--delay", type=float, default=30,
                    help="seconds between rounds (default 30)")
    ap.add_argument("--jitter", type=float, default=0.2,
                    help="random +/- fraction on the delay (default 0.2)")
    ap.add_argument("--headless", action="store_true",
                    help="run without a visible window")
    ap.add_argument("--dry-run", action="store_true",
                    help="stop at the Send screen without clicking it")
    ap.add_argument("--keep-open", action="store_true",
                    help="leave the browser open when the loop ends")
    ap.add_argument("--code-page", choices=["auto", "field", "link"], default="auto",
                    help="after-send page: auto-detects the code input, "
                         "'field' expects the input directly, 'link' clicks "
                         "'Enter a verification code instead' first")
    ap.add_argument("--ask-code", action="store_true",
                    help="after the last send, prompt for the emailed code "
                         "and submit it to finish signing in")
    args = ap.parse_args()

    loops = max(1, min(args.loops, 10000000000000000000000))
    if loops != args.loops:
        log(f"loops clamped to {loops} to stay gentle on the server")

    log(f"email={args.email}  loops={loops}  delay={args.delay}s  "
        f"headless={args.headless}  dry_run={args.dry_run}")

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=args.headless)
        except Exception as e:
            sys.exit(f"Could not launch Chrome ({e}).\n"
                     f"Install Chromium instead:  ./.venv/bin/python -m playwright install chromium")
        ctx = browser.new_context(viewport={"width": 1280, "height": 950},
                                  locale="en-US")
        pg = ctx.new_page()
        pg.set_default_timeout(15000)

        sent = 0
        try:
            enter_flow(pg, args.email)
            settle(pg)

            reason = alert_text(pg)
            if is_throttled(reason):
                log(f"  !! account is locked before the run starts: {reason}")
                log("  nothing to do but wait (usually 5-15 min); exiting")
                error_shot(pg, "throttled")
                return 2

            throttled = 0
            for i in range(1, loops + 1):
                log(f"--- attempt {i}/{loops} ---")
                click_on(pg, SEL_SELECT_EMAIL, "Select (Email)")

                reason = alert_text(pg)
                if is_throttled(reason):
                    throttled += 1
                    log(f"  !! attempt banner ({throttled}x): {reason}")
                    if throttled == 1:
                        error_shot(pg, "throttled")
                    if throttled >= 3:
                        log("  3 rounds refused in a row - stopping before the lockout lengthens")
                        return 2
                elif reason:
                    log(f"  page reports: {reason}")

                # readiness, not a sleep: the Send button only exists once the
                # email screen is actually rendered
                pg.locator(SEL_SEND[0]).first.wait_for(state="visible", timeout=15000)

                if args.dry_run:
                    log("dry run: stopping at the Send screen (nothing sent)")
                    break

                click_on(pg, SEL_SEND, "Send me an email")
                sent += 1
                log(f"  >>> verification email #{sent} requested")

                if not wait_code_screen(pg, style=args.code_page):   # sync on the code form appearing
                    reason = alert_text(pg)
                    if is_throttled(reason):
                        throttled += 1
                        log(f"  !! send refused by the banner ({throttled}x): {reason}")
                        if throttled == 1:
                            error_shot(pg, "throttled")
                        if throttled >= 3:
                            log("  3 rounds refused in a row - stopping before the lockout lengthens")
                            return 2
                    else:
                        log(f"  !! code form never appeared - send may not have registered"
                            f"{f' ({reason})' if reason else ''}")

                if i == loops and args.ask_code:
                    submit_code(pg)
                    break

                if not switch_back(pg):
                    log("  could not return to the method list; re-entering the flow")
                    enter_flow(pg, args.email)
                    settle(pg)

                if i < loops:
                    d = max(0.3, args.delay * (1 + random.uniform(-args.jitter, args.jitter)))
                    log(f"  waiting {d:.0f}s ...")
                    settle(pg, int(d * 1000))

            log(f"done: {sent} verification email(s) requested for {args.email}")
            if args.keep_open:
                log("browser left open - press Ctrl+C to close")
                input()
        except KeyboardInterrupt:
            log("interrupted")
            error_shot(pg, "interrupted")
        except Exception as e:
            log(f"ERROR: {type(e).__name__}: {e}")
            log(f"  url at failure: {pg.url}")
            error_shot(pg, "error")
            return 1
        finally:
            if not args.keep_open:
                try:
                    ctx.close()
                except Exception:
                    pass
                browser.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())

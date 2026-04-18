"""
NCTS slot-check — navigates the reschedule flow for a specific booking and
reports whether any of the target dates are currently offered at the requested
test centre.

Deterministic Playwright script (no VLM). Designed to be safe to run hourly:
it stops BEFORE selecting any date, so it cannot accidentally reschedule.

One navigation per invocation. Extracts:
  - Primary selected centre and its full list of offered dates.
  - Other suggested centres and their "Next Available Date" (a cheap scan —
    enough to decide if any of them could possibly match before the targets).

Exit codes:
  0 — ran cleanly, one or more target dates AVAILABLE at the primary centre
  1 — ran cleanly, no target date at the primary centre
  2 — error or flow changed unexpectedly
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from playwright.async_api import Page, async_playwright

import notifier

STATE_PATH = Path(__file__).parent / ".state.json"
ERROR_THROTTLE_SECONDS = 6 * 3600  # don't re-email the same error more than every 6h

def _require_env(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        raise SystemExit(
            f"ERROR: required env var {name} is not set. Copy .env.example to .env "
            "and fill in your booking details (see README)."
        )
    return v


# Booking-specific configuration — loaded from environment.
# `.env` beside this script is auto-read via notifier's dotenv helper on import.
REG = _require_env("NCTS_REG")
BOOKING = _require_env("NCTS_BOOKING")
# Comma-separated "DD/MM/YYYY" list. Any match at the primary centre is a hit.
TARGET_DATES = tuple(
    d.strip() for d in _require_env("NCTS_TARGET_DATES").split(",") if d.strip()
)


@dataclass
class SuggestedCentre:
    name: str
    next_available: str | None = None  # "DD/MM/YYYY" or None


@dataclass
class CheckResult:
    primary_centre: str | None = None
    primary_dates: list[str] = field(default_factory=list)
    suggested: list[SuggestedCentre] = field(default_factory=list)
    rescheduled_by_deadline: str | None = None  # e.g. "13/04/2027"
    error: str | None = None

    def hits(self) -> list[str]:
        return [d for d in self.primary_dates if d in TARGET_DATES]


_DATE_SUFFIX_RE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})")
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
)}


def _parse_pretty_date(s: str) -> str | None:
    """'4th Sept 2026' / '31st Aug 2026' -> '04/09/2026'. Returns None if unparseable."""
    m = _DATE_SUFFIX_RE.search(s)
    if not m:
        return None
    day, month_name, year = m.groups()
    month_name = month_name[:3].capitalize()
    # "Sept" is common; map it
    if month_name == "Sep" or month_name == "Set":
        month = 9
    elif month_name in _MONTHS:
        month = _MONTHS[month_name]
    else:
        return None
    try:
        return f"{int(day):02d}/{month:02d}/{int(year)}"
    except ValueError:
        return None


async def _dismiss_cookies(page: Page) -> None:
    for text in ("Accept", "ACCEPT", "Allow all", "Allow"):
        try:
            btn = page.locator(f"button:has-text('{text}')").first
            if await btn.is_visible(timeout=1000):
                await btn.click()
                await page.wait_for_timeout(500)
                return
        except Exception:
            pass


async def _navigate_to_slots(page: Page) -> None:
    await page.goto("https://www.ncts.ie/1098/", wait_until="networkidle", timeout=30000)
    await _dismiss_cookies(page)
    await page.fill("#Registration", REG)
    await page.click("#btnSearchVehicle")
    await page.wait_for_selector("#confirmVehicleYes", timeout=15000)
    await page.check("#agreeChk")
    await page.check("#chkPrivacyRead")
    await page.click("#confirmVehicleYes")
    await page.wait_for_selector("#confirmManageBookingYes", timeout=15000)
    await page.click("#confirmManageBookingYes")
    await page.wait_for_selector("#RescheduleManagedBookingId", timeout=15000)
    await page.fill("#RescheduleManagedBookingId", BOOKING)
    await page.click("input[type='submit'][value='Reschedule Booking']")
    await page.wait_for_selector("#confirmBookingYes", timeout=15000)
    await page.click("#confirmBookingYes")
    await page.wait_for_selector("input[name='SelectedBookingDay']", timeout=30000)


async def _read_primary_centre(page: Page) -> str | None:
    try:
        sel = page.locator("text=SELECTED CENTRE").first
        parent = sel.locator("xpath=..")
        txt = await parent.inner_text(timeout=2000)
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        for i, ln in enumerate(lines):
            if ln.upper().startswith("SELECTED CENTRE") and i + 1 < len(lines):
                return lines[i + 1]
    except Exception:
        return None
    return None


async def _read_primary_dates(page: Page) -> list[str]:
    raw = await page.locator("input[name='SelectedBookingDay']").evaluate_all(
        "els => els.map(e => e.value)"
    )
    out: list[str] = []
    for v in raw:
        d = v.split(" ")[0]
        if d:
            out.append(d)
    return out


async def _read_suggested_centres(page: Page) -> list[SuggestedCentre]:
    """Parse the 'Other Suggested Centre' table: rows of (name, next-available-date)."""
    rows = await page.evaluate(
        """
        () => {
          const header = [...document.querySelectorAll('*')]
            .find(e => /other suggested centre/i.test(e.textContent||''));
          if (!header) return [];
          // Walk ancestors until we find a container with multiple rows beneath it.
          let container = header;
          for (let i = 0; i < 8 && container; i++) {
            container = container.parentElement;
            if (!container) break;
            const rows = container.querySelectorAll('tr, .row, li, div');
            if (rows && rows.length >= 2) break;
          }
          if (!container) return [];
          const items = [];
          const seen = new Set();
          // Heuristic: rows mentioning common centre keywords
          container.querySelectorAll('*').forEach(el => {
            const t = (el.innerText||'').trim();
            if (!t || t.length > 300) return;
            const matches = t.match(/^([A-Za-z][A-Za-z0-9 .'\\-\\(\\)]*?)\\s+(\\d{1,2}(?:st|nd|rd|th)?\\s+[A-Za-z]+\\s+\\d{4})$/m);
            if (matches) {
              const key = matches[1].trim() + '|' + matches[2].trim();
              if (!seen.has(key) && !/selected centre/i.test(matches[1])) {
                seen.add(key);
                items.push({name: matches[1].trim(), next: matches[2].trim()});
              }
            }
          });
          return items;
        }
        """
    )
    out: list[SuggestedCentre] = []
    for r in rows:
        out.append(SuggestedCentre(name=r.get("name", "?"), next_available=_parse_pretty_date(r.get("next", ""))))
    return out


async def _read_reschedule_deadline(page: Page) -> str | None:
    try:
        txt = await page.inner_text("body")
        m = re.search(r"cannot be rescheduled for a date later than\s+\w+\s+(\d{1,2}(?:st|nd|rd|th)?\s+\w+\s+\d{4})", txt, re.I)
        if m:
            return _parse_pretty_date(m.group(1))
    except Exception:
        pass
    return None


async def run_check(headless: bool = True) -> CheckResult:
    res = CheckResult()
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=headless)
            ctx = await browser.new_context(
                viewport={"width": 1280, "height": 900},
                user_agent="Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
            )
            page = await ctx.new_page()
            await _navigate_to_slots(page)
            res.primary_centre = await _read_primary_centre(page)
            res.primary_dates = await _read_primary_dates(page)
            res.suggested = await _read_suggested_centres(page)
            res.rescheduled_by_deadline = await _read_reschedule_deadline(page)
            await browser.close()
    except Exception as e:
        res.error = f"{type(e).__name__}: {e}"
    return res


def _format_report(res: CheckResult) -> str:
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"# NCTS slot check — {ts}",
             f"Booking: {BOOKING}, Reg: {REG}",
             f"Targets: {', '.join(TARGET_DATES)}"]
    if res.error:
        lines.append(f"ERROR: {res.error}")
        return "\n".join(lines)
    lines.append("")
    lines.append(f"Primary: {res.primary_centre or '?'}")
    hits = res.hits()
    if hits:
        lines.append(f"  >>> HIT: {hits}")
    lines.append(f"  dates offered ({len(res.primary_dates)}): earliest {res.primary_dates[0] if res.primary_dates else '-'}, latest {res.primary_dates[-1] if res.primary_dates else '-'}")
    if res.suggested:
        lines.append("")
        lines.append("Other suggested centres:")
        for c in res.suggested:
            lines.append(f"  - {c.name}: next avail {c.next_available or '?'}")
    if res.rescheduled_by_deadline:
        lines.append("")
        lines.append(f"Can reschedule up to: {res.rescheduled_by_deadline}")
    return "\n".join(lines)


def _load_state() -> dict:
    if STATE_PATH.is_file():
        try:
            return json.loads(STATE_PATH.read_text())
        except Exception:
            return {}
    return {}


def _save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state, indent=2))


def _maybe_notify(res: CheckResult, notify: bool) -> str:
    """Return a short action-line for the report, given what (if anything) was emailed."""
    if not notify:
        return "notify disabled"
    state = _load_state()
    now = dt.datetime.now().isoformat(timespec="seconds")

    if res.error:
        last = state.get("last_error_sent_at")
        last_msg = state.get("last_error_msg")
        if last and last_msg == res.error:
            last_ts = dt.datetime.fromisoformat(last)
            if (dt.datetime.now() - last_ts).total_seconds() < ERROR_THROTTLE_SECONDS:
                return f"error re-occurred, throttled (last sent {last})"
        try:
            notifier.send(
                subject=f"[NCTS] check FAILED — {res.error[:80]}",
                body=f"The hourly NCTS slot check errored at {now}.\n\nError: {res.error}\n\nCheck the cron log.",
            )
            state["last_error_sent_at"] = now
            state["last_error_msg"] = res.error
            _save_state(state)
            return "error emailed"
        except Exception as e:
            return f"error email FAILED: {e}"

    hits = res.hits()
    prev_hits = set(state.get("last_hits", []))
    current_hits = set(hits)

    if not current_hits:
        # Clear stale hit state so a future hit emails again.
        if prev_hits:
            state["last_hits"] = []
            state.pop("last_hits_sent_at", None)
            _save_state(state)
        return "no hit"

    if current_hits == prev_hits:
        return f"hit {sorted(current_hits)} already emailed at {state.get('last_hits_sent_at')}"

    subject = f"[NCTS] Slot AVAILABLE — {', '.join(sorted(current_hits))}"
    body_lines = [
        f"A target slot is available at {res.primary_centre}:",
        "",
        *[f"  >>>  {d}" for d in sorted(current_hits)],
        "",
        "Reschedule manually (session tokens can't be pre-filled via URL):",
        "  1. Open  https://www.ncts.ie/1098/",
        f"  2. Enter registration:  {REG}",
        "  3. Tick both boxes, click Yes, click RESCHEDULE BOOKING.",
        f"  4. Enter booking ID:    {BOOKING}",
        "  5. Click through, then pick your slot.",
        "",
        "Session times out after ~10 minutes — act promptly.",
        "",
        f"All dates currently offered at this centre ({len(res.primary_dates)}):",
        *[f"  - {d}" for d in res.primary_dates],
        "",
        f"Checked at: {now}",
    ]
    try:
        notifier.send(subject=subject, body="\n".join(body_lines))
        state["last_hits"] = sorted(current_hits)
        state["last_hits_sent_at"] = now
        _save_state(state)
        return f"emailed hit {sorted(current_hits)}"
    except Exception as e:
        return f"hit email FAILED: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-notify", action="store_true", help="do not send email")
    args = ap.parse_args()

    res = asyncio.run(run_check(headless=not args.headed))
    print(_format_report(res))

    notify_result = _maybe_notify(res, notify=not args.no_notify)
    print(f"\nnotify: {notify_result}")

    if args.json:
        print("\n---JSON---")
        print(json.dumps({
            "primary_centre": res.primary_centre,
            "primary_dates": res.primary_dates,
            "hits": res.hits(),
            "suggested": [{"name": c.name, "next_available": c.next_available} for c in res.suggested],
            "deadline": res.rescheduled_by_deadline,
            "error": res.error,
            "notify": notify_result,
        }, indent=2))

    if res.error:
        sys.exit(2)
    sys.exit(0 if res.hits() else 1)


if __name__ == "__main__":
    main()

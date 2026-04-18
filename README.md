# ncts-playwright

Hourly checker for [National Car Testing Service (Ireland)](https://www.ncts.ie/) reschedule slots.
Drives the `/1098/` reschedule flow with Playwright, compares the offered dates
against your wish list, and emails you (via Gmail SMTP) when a target date
opens up.

It only **reads** — the script stops before any confirm-reschedule button, so
running it on a cron cannot accidentally change your booking.

## Why

NCT reschedule slots at busy centres vanish within minutes of being released.
Manually F5-ing the NCTS form a hundred times a day is tedious. This runs every
hour unattended, only bothers you when a match actually shows up, and tells you
exactly which reg and booking ID to paste into the form when you act.

## What it does

1. Navigates the reschedule flow: registration → vehicle confirmation →
   Terms & Conditions → Reschedule Booking → booking-ID lookup → slots page.
2. Reads every date offered at the centre your booking lives at (stored in
   `input[name='SelectedBookingDay']` on the slots page).
3. Compares against your configured `NCTS_TARGET_DATES`.
4. On a hit: emails you once (with the booking/reg ready to copy-paste) and
   records the hit in `.state.json` so it doesn't re-email every hour.
5. If the hit disappears on a later run, the state is cleared so a *future*
   re-appearance will notify again.
6. On script errors, emails once and throttles repeated identical errors for
   6 hours.

## Requirements

- Python 3.10+
- Chromium (installed via Playwright)
- A Gmail account with 2-Step Verification on + an app password

## Setup

```sh
git clone git@github.com:raoulbia-ai/ncts-playwright.git
cd ncts-playwright

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# OS dependencies for Chromium (GTK/ATK/etc). Needs sudo.
sudo .venv/bin/playwright install-deps chromium
.venv/bin/playwright install chromium

cp .env.example .env
chmod 600 .env
# then edit .env with your booking + Gmail credentials
```

### `.env` fields

| key | value |
|---|---|
| `NCTS_REG` | your vehicle registration, e.g. `12-D-12345` |
| `NCTS_BOOKING` | the 8-digit booking ID from your confirmation email |
| `NCTS_TARGET_DATES` | comma-separated `DD/MM/YYYY` dates you'd accept |
| `GMAIL_USER` | the Gmail address to send from (and to) |
| `GMAIL_APP_PASSWORD` | 16-char password from [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords) |

The script also sends to `GMAIL_USER` by default (you email yourself). If you
need a different recipient, pass `--to other@example.com` to
`notifier.py`.

## Usage

### One-off run

```sh
.venv/bin/python check_slots.py           # prints report; sends email on hit
.venv/bin/python check_slots.py --json    # same, plus JSON dump
.venv/bin/python check_slots.py --headed  # watch the browser live
.venv/bin/python check_slots.py --no-notify  # skip the email
```

Exit codes:

- `0` — clean run, one or more target dates **available**
- `1` — clean run, no match
- `2` — error (network, flow changed, Gmail auth, etc.)

### Hourly cron

```
7 * * * * /path/to/ncts-playwright/.venv/bin/python /path/to/ncts-playwright/check_slots.py >> /path/to/ncts-playwright/check.log 2>&1
```

Minute `:07` so you don't collide with other cron jobs on the hour mark.

### Useful commands

```sh
# tail the log
tail -f check.log

# force the next run to re-notify (e.g. after you've acted on a hit)
rm .state.json

# quickly exercise the hit→email path without waiting for a real hit
python - <<'PY'
import check_slots
from check_slots import CheckResult, _maybe_notify
check_slots.TARGET_DATES = ("01/01/2030",)
fake = CheckResult(primary_centre="TEST CENTRE", primary_dates=["01/01/2030"])
print(_maybe_notify(fake, notify=True))
PY
```

## How the navigation works

The NCTS reschedule flow is a classic ASP.NET antiforgery-token form. The DOM
IDs are static and mercifully clean:

| step | selector(s) |
|---|---|
| enter registration | `#Registration`, `#btnSearchVehicle` |
| vehicle confirm | `#agreeChk`, `#chkPrivacyRead`, `#confirmVehicleYes` |
| choose action | `#confirmManageBookingYes` (reschedule) |
| enter booking ID | `#RescheduleManagedBookingId`, `input[type=submit][value='Reschedule Booking']` |
| final booking confirm | `#confirmBookingYes` |
| slots page | `input[name='SelectedBookingDay']` (one radio per offered day) |

`SelectedBookingDay` values are `"DD/MM/YYYY 00:00:00"` — the script strips the
time and compares the date part.

## Caveats / known limitations

- **No deep-link.** NCTS session tokens (`unc`, `ttt`, `tsid`, CSRF) don't
  survive a fresh browser, and the landing URL ignores pre-fill query params.
  The notification email includes reg + booking ID as copy-paste text.
- **Single centre.** The script reads whichever centre the booking currently
  lives at. "Other suggested centres" (e.g. Northpoint 1 vs 2, Fonthill) are
  visible on the slots page but this version doesn't switch to them.
- **No time-of-day filter.** If you only want a morning or evening on a
  particular date, the script still notifies on the date appearing at all —
  you check the time-of-day manually when you click through.
- **Rate-limit caution.** Back-to-back full navigations within ~1 minute have
  occasionally hit 30s timeouts on step 4 (likely server-side state). Hourly
  is fine.
- **Session lifetime.** Once you receive a hit email, act within ~10 minutes
  or the token on the reschedule page will expire.

## Files

```
check_slots.py   # the full check: navigate, extract dates, dedupe, notify
notifier.py      # Gmail SMTP (port 587 / STARTTLS) sender with dotenv loader
requirements.txt # just: playwright
.env.example     # copy this to .env
.gitignore       # excludes .env, .state.json, check.log, shots/, .venv/, etc.
```

Runtime-only files (auto-created, not tracked):

```
.env          # your secrets — chmod 600
.state.json   # dedupe/throttle state between cron runs
check.log     # appended on every cron run (if you wired it that way)
```

## License

MIT. Do what you want.

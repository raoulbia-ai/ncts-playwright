"""Send notifications via Gmail SMTP (port 587 / STARTTLS).

Credentials are read from environment or a `.env` file next to this script:
  GMAIL_USER         — your Gmail address
  GMAIL_APP_PASSWORD — a 16-char app password from https://myaccount.google.com/apppasswords

2-Step Verification must be enabled on the account before app passwords become
available. Plain account passwords are rejected by Gmail's SMTP endpoint.
"""
from __future__ import annotations

import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip("'").strip('"'))


_load_dotenv(Path(__file__).parent / ".env")


def send(subject: str, body: str, to: str | None = None) -> None:
    """Send a plain-text email. Raises on failure."""
    user = os.environ.get("GMAIL_USER")
    pwd = os.environ.get("GMAIL_APP_PASSWORD")
    if not user or not pwd:
        raise RuntimeError(
            "GMAIL_USER and GMAIL_APP_PASSWORD must be set (in env or .env). "
            "Generate an app password at https://myaccount.google.com/apppasswords"
        )
    recipient = to or user
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)

    ctx = ssl.create_default_context()
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as s:
        s.starttls(context=ctx)
        s.login(user, pwd)
        s.send_message(msg)


if __name__ == "__main__":
    # CLI: subject + body via args, optional --to
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("subject")
    ap.add_argument("body")
    ap.add_argument("--to")
    args = ap.parse_args()
    try:
        send(args.subject, args.body, to=args.to)
        print("sent")
    except Exception as e:
        print(f"FAIL: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)

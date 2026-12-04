"""Email new pa-wrestling.com match results for the recruits in recruits.csv.

Usage: python main.py [--dry-run]
"""
from __future__ import annotations

import csv
import json
import os
import re
import smtplib
import sys
import time
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
ROSTER = ROOT / "recruits.csv"
STATE = ROOT / "state.json"
GROUP_ORDER = ["committed", "2027", "2028", "2029", "2030", "2031"]
SEASON_LINK = re.compile(r"athlete_stats_wrestling\.htm\?athleteid=\d+&seasonid=(\d+)&schoolid=(\d+)&sublevelid=(\d+)")

session = requests.Session()
session.headers["User-Agent"] = "Mozilla/5.0 (recruit-results-check)"


def get(url: str) -> BeautifulSoup:
    for attempt in (1, 2):
        try:
            r = session.get(url, timeout=20)
            r.raise_for_status()
            return BeautifulSoup(r.text, "html.parser")
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(3)


def check(profile_url: str, old: dict | None) -> tuple[list[str], dict]:
    """Return (lines for the email, new state) for one recruit."""
    profile = get(profile_url)

    # Latest season's stats pages (more than one if he wrestled varsity + JV, or transferred).
    links = {}
    for a in profile.find_all("a", href=SEASON_LINK):
        season, school, level = map(int, SEASON_LINK.search(a["href"]).groups())
        links[(season, f"{school}-{level}")] = urljoin(profile_url, a["href"])
    if not links:
        raise ValueError("no season stats links on profile page")
    season = max(s for s, _ in links)

    banner = profile.select_one("td.bioCollege b")
    college = banner.get_text(strip=True) if banner else ""

    seen = old["seen"] if old and old["season"] == season else {}
    lines, new_seen = [], {}
    for (s, key), url in sorted(links.items()):
        if s != season:
            continue
        matches = []
        for tr in get(url).select("table.statsTable tr"):
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(tds) >= 4:
                matches.append(f"  {tds[0]} - {tds[1]} - {tds[2]}: {tds[3]}")
        already = seen.get(key, 0)
        lines += matches[already:]
        new_seen[key] = max(already, len(matches))

    # Announce a commitment only when it changes, not the first time we see this recruit.
    if old is not None and college and college != old.get("college", ""):
        lines.insert(0, f"  ** Now listed as committed to {college} **")

    return lines, {"season": season, "seen": new_seen, "college": college}


def send_email(subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = os.environ["EMAIL_SENDER"]
    msg["To"] = os.environ["EMAIL_RECEIVER"]
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(os.environ["EMAIL_SENDER"], os.environ["EMAIL_PASSWORD"])
        smtp.send_message(msg)


def telegram(text: str) -> None:
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat, "text": text}, timeout=20)
    except requests.RequestException as e:
        print(f"Telegram failed: {type(e).__name__}")


def main() -> int:
    dry_run = "--dry-run" in sys.argv
    with open(ROSTER, newline="") as f:
        roster = list(csv.DictReader(f))
    state = json.loads(STATE.read_text()) if STATE.exists() else {}

    sections: dict[str, list[str]] = {}
    failed = []
    for r in roster:
        name, group, url = r["name"].strip(), r["group"].strip(), r["profile_url"].strip()
        athlete_id = url.split("id=")[-1]
        try:
            lines, state[athlete_id] = check(url, state.get(athlete_id))
        except Exception as e:
            print(f"FAILED {name}: {e}")
            failed.append(name)
            continue
        print(f"{name}: {len(lines)} new")
        if lines:
            sections.setdefault(group, []).append("\n".join([name, *lines]))
        time.sleep(0.3)

    if failed and len(failed) == len(roster):
        telegram("Recruit update FAILED: could not read any recruit pages")
        return 1

    if sections:
        order = sorted(sections, key=lambda g: (GROUP_ORDER.index(g) if g in GROUP_ORDER else 99, g))
        body = "\n\n\n".join(
            f"===== {g.upper()} =====\n\n" + "\n\n".join(sections[g]) for g in order
        )
        if failed:
            body += "\n\n\nCould not check: " + ", ".join(failed)
        subject = f"Recruit Update {date.today():%b} {date.today().day}"
        if dry_run:
            print(f"\n--- DRY RUN, not sent ---\nSubject: {subject}\n\n{body}")
            return 0
        send_email(subject, body)
        telegram("Recruit email sent" + (f" ({len(failed)} could not be checked)" if failed else ""))
    else:
        print("No new results; no email sent.")
        if failed:
            telegram("Recruit update: could not check " + ", ".join(failed))

    if not dry_run:
        STATE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

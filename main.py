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
from collections import Counter
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
ROSTER = ROOT / "recruits.csv"
STATE = ROOT / "state.json"
SEASON_LINK = re.compile(r"athlete_stats_wrestling\.htm\?athleteid=\d+&seasonid=(\d+)")

session = requests.Session()
session.headers["User-Agent"] = "Mozilla/5.0 (recruit-results-check)"


def get(url: str) -> BeautifulSoup:
    for attempt in (1, 2):
        try:
            r = session.get(url, timeout=20)
            r.raise_for_status()
            return BeautifulSoup(r.content, "html.parser")  # bytes: the page declares UTF-8 only in a meta tag
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(3)


def check(profile_url: str, old: dict | None, current: int = 0) -> tuple[list[str], dict]:
    """Return (lines for the email, new state) for one recruit."""
    profile = get(profile_url)

    # Latest season's stats pages (more than one if he wrestled varsity + JV, or transferred).
    links = {}
    for a in profile.find_all("a", href=SEASON_LINK):
        links[urljoin(profile_url, a["href"])] = int(SEASON_LINK.search(a["href"]).group(1))
    if not links:
        raise ValueError("no season stats links on profile page")
    season = max(links.values())

    banner = profile.select_one("td.bioCollege b")
    college = banner.get_text(strip=True) if banner else ""

    matches = []
    for url in sorted(u for u, s in links.items() if s == season):
        for tr in get(url).select("table.statsTable tr"):
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(tds) >= 4:
                matches.append(f"{tds[0]} - {tds[1]} - {tds[2]}: {tds[3]}")

    # New = on the page now but not reported before. Compared by content, so rows the
    # site adds, removes or corrects out of order are still handled.
    seen = old["seen"] if old and old["season"] == season else []
    if old is None and season < current:
        # Newly added and the site has no page for him this season yet: don't email last season.
        seen = matches
    unseen = Counter(matches) - Counter(seen)
    new = []
    for m in matches:
        if unseen[m] > 0:
            unseen[m] -= 1
            new.append(m)
    lines = ["  " + m for m in new]

    # Announce a commitment only when it changes, not the first time we see this recruit.
    if old is not None and college != old.get("college", ""):
        note = f"Now listed as committed to {college}" if college else f"No longer listed as committed to {old['college']}"
        lines.insert(0, f"  ** {note} **")

    # Add to what was seen rather than replace it, so a day when the site serves the
    # page without its results table does not cause the whole season to be re-sent.
    return lines, {"season": season, "seen": seen + new, "college": college}


def send_email(subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = os.environ["EMAIL_SENDER"]
    msg["To"] = os.environ["EMAIL_RECEIVER"]
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(os.environ["EMAIL_SENDER"], os.environ["EMAIL_PASSWORD"])
        smtp.send_message(msg)


def main() -> int:
    dry_run = "--dry-run" in sys.argv
    with open(ROSTER, newline="") as f:
        roster = list(csv.DictReader(f))
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    current = max((v["season"] for v in state.values()), default=0)  # this season's id on the site

    sections: dict[str, list[str]] = {}
    failed = []
    on_roster = set()
    for r in roster:
        name = (r.get("name") or "").strip() or f"roster row {r}"
        try:
            group, url = r["group"].strip(), r["profile_url"].strip()
            athlete_id = re.search(r"[?&]id=(\d+)", url).group(1)
            on_roster.add(athlete_id)
            lines, state[athlete_id] = check(url, state.get(athlete_id), current)
        except Exception as e:
            print(f"FAILED {name}: {e}")
            failed.append(name)
            continue
        print(f"{name}: {len(lines)} new")
        if lines:
            sections.setdefault(group, []).append("\n".join([name, *lines]))
        time.sleep(0.3)

    if failed and len(failed) == len(roster):
        print("Could not read any recruit pages.")
        return 1  # shows as a failed run in GitHub Actions

    parts = []
    for g in sorted(sections, key=lambda g: (g != "committed", g)):  # committed first, then by class
        parts.append(f"===== {g.upper()} =====\n\n" + "\n\n".join(sections[g]))
    if failed:
        parts.append("Could not check: " + ", ".join(failed))

    if not parts:
        print("No new results; no email sent.")
    else:
        subject = f"Recruit Update {date.today():%b} {date.today().day}"
        body = "\n\n\n".join(parts)
        if dry_run:
            print(f"\n--- DRY RUN, not sent ---\nSubject: {subject}\n\n{body}")
            return 0
        send_email(subject, body)
        print("Email sent.")

    if not dry_run:
        if not failed:  # forget removed recruits, but not on a day a roster row was unreadable
            state = {k: v for k, v in state.items() if k in on_roster}
        STATE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

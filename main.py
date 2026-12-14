"""Email new pa-wrestling.com match results for the recruits in recruits.csv.

Usage: python main.py [--dry-run]
"""
from __future__ import annotations

import csv
import html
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
PREVIEW = ROOT / "preview.html"  # written by --dry-run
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


def check(profile_url: str, old: dict | None, current: int = 0) -> tuple[dict, dict]:
    """Return (what to email, new state) for one recruit."""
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

    matches = []  # the text reported and remembered for each match
    details = []  # the same matches, with the links and extras the email shows
    for url in sorted(u for u, s in links.items() if s == season):
        for tr in get(url).select("table.statsTable tr"):
            cells = tr.find_all("td")
            tds = [td.get_text(" ", strip=True) for td in cells]
            if len(tds) < 4:
                continue
            matches.append(f"{tds[0]} - {tds[1]} - {tds[2]}: {tds[3]}")
            event, opponent = cells[0].find("a", href=True), cells[2].find("a", href=True)
            details.append({
                "date": tds[0],
                "weight": tds[1],
                "opponent": tds[2],
                "result": tds[3],
                "event_url": urljoin(url, event["href"]) if event else "",
                # The site links an opponent only if he has a profile (Pennsylvania schools).
                "opponent_name": opponent.get_text(" ", strip=True) if opponent else "",
                "opponent_url": urljoin(url, opponent["href"]) if opponent else "",
                # The opponent's finishes in last season's postseason, one tournament per line on the site.
                "postseason": ", ".join(cells[4].stripped_strings).replace(":,", ":") if len(cells) > 4 else "",
            })

    # New = on the page now but not reported before. Compared by content, so rows the
    # site adds, removes or corrects out of order are still handled.
    seen = old["seen"] if old and old["season"] == season else []
    if old is None and season < current:
        # Newly added and the site has no page for him this season yet: don't email last season.
        seen = matches
    unseen = Counter(matches) - Counter(seen)
    new, new_details = [], []
    for m, d in zip(matches, details):
        if unseen[m] > 0:
            unseen[m] -= 1
            new.append(m)
            new_details.append(d)

    # Announce a commitment only when it changes, not the first time we see this recruit.
    note = ""
    if old is not None and college != old.get("college", ""):
        note = f"Now listed as committed to {college}" if college else f"No longer listed as committed to {old['college']}"

    report = {"url": profile_url, "note": note, "matches": new_details, "season_record": record(details)}
    # Add to what was seen rather than replace it, so a day when the site serves the
    # page without its results table does not cause the whole season to be re-sent.
    return report, {"season": season, "seen": seen + new, "college": college}


def record(matches: list[dict]) -> str:
    """Wins-losses, e.g. "3-1"."""
    wins = sum(m["result"].startswith("W") for m in matches)
    losses = sum(m["result"].startswith("L") for m in matches)
    return f"{wins}-{losses}"


def group_title(group: str) -> str:
    return f"Class of {group}" if group.isdigit() else group.capitalize()


def text_body(sections: dict[str, list[dict]], failed: list[str]) -> str:
    """Plain-text version, shown by mail apps that don't display HTML."""
    parts = []
    for group, recruits in sections.items():
        blocks = []
        for r in recruits:
            lines = [r["name"]]
            if r["note"]:
                lines.append(f"  ** {r['note']} **")
            lines += [f"  {m['date']} - {m['weight']} - {m['opponent']}: {m['result']}" for m in r["matches"]]
            blocks.append("\n".join(lines))
        parts.append(f"===== {group_title(group).upper()} =====\n\n" + "\n\n".join(blocks))
    if failed:
        parts.append("Could not check: " + ", ".join(failed))
    return "\n\n\n".join(parts)


GREEN, RED, GREY = "#1a7f37", "#cf222e", "#6e7781"
LINK = "color:#0969da;text-decoration:none"


def html_body(sections: dict[str, list[dict]], failed: list[str], summary: str) -> str:
    """One card per recruit: name and record on top, then a row per match with W/L colored."""
    e = html.escape
    out = [
        '<div style="max-width:600px;margin:0 auto;font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;'
        'font-size:15px;line-height:1.4;color:#1f2328">',
        f'<p style="margin:0 0 4px;color:{GREY}">{e(summary)}</p>',
    ]
    for group, recruits in sections.items():
        out.append(
            f'<h2 style="margin:22px 0 0;padding-bottom:4px;border-bottom:2px solid #1f2328;font-size:13px;'
            f'letter-spacing:1px;text-transform:uppercase">{e(group_title(group))}</h2>'
        )
        for r in recruits:
            weights = "/".join(dict.fromkeys(m["weight"] for m in r["matches"] if m["weight"]))
            facts = [weights, f"<b>{record(r['matches'])}</b>" if r["matches"] else "", f"season {r['season_record']}"]
            out.append(
                f'<p style="margin:16px 0 4px"><a href="{e(r["url"])}" style="{LINK};font-size:17px;font-weight:bold">'
                f'{e(r["name"])}</a> <span style="color:{GREY}">&nbsp;{" &middot; ".join(f for f in facts if f)}</span></p>'
            )
            if r["note"]:
                out.append(f'<p style="margin:0 0 4px;padding:4px 8px;background:#fff8c5"><b>{e(r["note"])}</b></p>')
            if not r["matches"]:
                continue
            out.append('<table cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;font-size:15px">')
            for m in r["matches"]:
                letter, _, score = m["result"].partition(" ")
                color = {"W": GREEN, "L": RED}.get(letter, GREY)
                if m["opponent_url"]:  # link just his name, as the site does; the school follows it
                    rest = m["opponent"][len(m["opponent_name"]):] if m["opponent"].startswith(m["opponent_name"]) else ""
                    opponent = f'<a href="{e(m["opponent_url"])}" style="{LINK}">{e(m["opponent_name"])}</a>{e(rest)}'
                else:
                    opponent = e(m["opponent"])
                when = f'<a href="{e(m["event_url"])}" style="color:{GREY}">{e(m["date"])}</a>' if m["event_url"] else e(m["date"])
                small = when + (f' &middot; last postseason: {e(m["postseason"])}' if m["postseason"] else "")
                out.append(
                    f'<tr><td style="width:24px;padding:5px 0;vertical-align:top;border-top:1px solid #eaeef2;'
                    f'color:{color};font-weight:bold">{e(letter)}</td>'
                    f'<td style="padding:5px 0;vertical-align:top;border-top:1px solid #eaeef2">'
                    f'<span style="color:{color};font-weight:bold">{e(score)}</span> &nbsp;{opponent}'
                    f'<br><span style="font-size:12px;color:{GREY}">{small}</span></td></tr>'
                )
            out.append("</table>")
    if failed:
        out.append(f'<p style="margin:22px 0 0;color:{RED}">Could not check: {e(", ".join(failed))}</p>')
    out.append("</div>")
    return "\n".join(out)


def send_email(subject: str, body: str, body_html: str) -> None:
    msg = EmailMessage()
    msg["From"] = os.environ["EMAIL_SENDER"]
    msg["To"] = os.environ["EMAIL_RECEIVER"]
    msg["Subject"] = subject
    msg.set_content(body)
    msg.add_alternative(body_html, subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(os.environ["EMAIL_SENDER"], os.environ["EMAIL_PASSWORD"])
        smtp.send_message(msg)


def main() -> int:
    dry_run = "--dry-run" in sys.argv
    with open(ROSTER, newline="") as f:
        roster = list(csv.DictReader(f))
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    current = max((v["season"] for v in state.values()), default=0)  # this season's id on the site

    sections: dict[str, list[dict]] = {}
    failed = []
    last_error = None
    on_roster = set()
    for r in roster:
        name = (r.get("name") or "").strip() or f"roster row {r}"
        try:
            group, url = r["group"].strip(), r["profile_url"].strip()
            athlete_id = re.search(r"[?&]id=(\d+)", url).group(1)
            on_roster.add(athlete_id)
            report, state[athlete_id] = check(url, state.get(athlete_id), current)
        except Exception as e:
            print(f"FAILED {name}: {e}")
            last_error = e
            failed.append(name)
            continue
        print(f"{name}: {len(report['matches'])} new")
        if report["matches"] or report["note"]:
            sections.setdefault(group, []).append({"name": name, **report})
        time.sleep(0.3)

    if failed and len(failed) == len(roster):
        print("Could not read any recruit pages.")
        if not dry_run:
            # Say so by email: otherwise a block by the site looks the same as a quiet day.
            body = (
                f"None of the {len(roster)} recruit pages could be read today, so there is no update.\n\n"
                f"Last error: {last_error}\n\n"
                "A 403 means the site is blocking the script (bot protection); "
                "a timeout or connection error usually means the site is down."
            )
            send_email("Recruit Update: Couldn't reach pa-wrestling.com", body, f"<pre>{html.escape(body)}</pre>")
            print("Email sent.")
        return 1  # shows as a failed run in GitHub Actions

    # Committed first, then by class.
    sections = {g: sections[g] for g in sorted(sections, key=lambda g: (g != "committed", g))}

    if not sections and not failed:
        print("No new results; no email sent.")
    else:
        new = [m for recruits in sections.values() for r in recruits for m in r["matches"]]
        wrestled = sum(bool(r["matches"]) for recruits in sections.values() for r in recruits)
        summary = f"{wrestled} wrestled, {record(new)}" if new else "no new matches"
        subject = f"Recruit Update {date.today():%b} {date.today().day}: {summary}"
        body = text_body(sections, failed)
        body_html = html_body(sections, failed, summary[0].upper() + summary[1:])
        if dry_run:
            PREVIEW.write_text(body_html)
            print(f"\n--- DRY RUN, not sent (HTML version saved to {PREVIEW.name}) ---\nSubject: {subject}\n\n{body}")
            return 0
        send_email(subject, body, body_html)
        print("Email sent.")

    if not dry_run:
        if not failed:  # forget removed recruits, but not on a day a roster row was unreadable
            state = {k: v for k, v in state.items() if k in on_roster}
        STATE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

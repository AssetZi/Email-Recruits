"""Email new FloWrestling match results for the recruits in recruits.csv.

Usage: python main.py [--dry-run]

Flo shows a wrestler's two newest events to everyone and locks the older ones for
subscribers. A check every two or three days only needs the newest, so no login is used.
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
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).parent
ROSTER = ROOT / "recruits.csv"
STATE = ROOT / "state.json"
PREVIEW = ROOT / "preview.html"  # written by --dry-run
SITE = "https://www.flowrestling.org"
PERSON = re.compile(r"flowrestling\.org/people/(([A-Za-z0-9]+)[^/?#\s]*)")
EASTERN = ZoneInfo("America/New_York")
FIRST_LOOK_DAYS = 7  # a newly added recruit gets only his matches from the last week
WIN_TYPES = {"F": "Fall", "DEC": "Dec", "MD": "Maj", "TF": "Tech", "FOR": "Forfeit", "FF": "Forfeit",
             "DEF": "Default", "INJ": "Inj. default", "DQ": "DQ", "MFF": "Med. forfeit"}

session = requests.Session()
session.headers["User-Agent"] = "Mozilla/5.0 (recruit-results-check)"
use_firecrawl = False  # set once Flo refuses a direct request; the rest of the run goes through Firecrawl


def fetch(url: str) -> str:
    """The page's HTML: straight from Flo, or through Firecrawl once Flo has refused us."""
    global use_firecrawl
    key = os.environ.get("FIRECRAWL_API_KEY", "")
    if not use_firecrawl:
        try:
            r = session.get(url, timeout=30)
            r.raise_for_status()
            return r.text
        except requests.RequestException as e:
            if not key:
                raise
            print(f"Direct request failed ({e}); using Firecrawl for the rest of this run.")
            use_firecrawl = True
    for attempt in range(6):
        r = requests.post(
            "https://api.firecrawl.dev/v2/scrape",
            headers={"Authorization": f"Bearer {key}"},
            json={"url": url, "formats": ["rawHtml"], "maxAge": 0},
            timeout=120,
        )
        if r.status_code != 429:
            break
        # Over the plan's requests-per-minute limit (10 on the smallest plan): wait for the minute to roll over.
        wait = int(r.headers.get("Retry-After") or 0) or 20
        print(f"Firecrawl rate limit; waiting {wait}s")
        time.sleep(min(wait, 65))
    r.raise_for_status()
    return r.json()["data"]["rawHtml"]


def results(page: str) -> dict:
    """The results data Flo embeds in the page: {"athlete": ..., "events": [...], "peopleLinks": ...}."""
    # The page is a Next.js app: its data arrives as JS string chunks that join into one stream.
    chunks = re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', page)
    stream = "".join(json.loads(c) for c in chunks)
    start = re.search(r'\{"variant":"[^"]*","athlete":\{', stream)
    if not start:
        raise ValueError("no results data on the page")
    return json.JSONDecoder().raw_decode(stream[start.start():])[0]


def when(iso: str) -> date:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(EASTERN).date()


def result_text(row: dict, clock: str | None) -> str:
    """e.g. "W Tech 17-2", "L Dec 9-5", "W Fall 2:06"."""
    letter = {"win": "W", "loss": "L"}.get(row.get("outcome"), "-")
    label = row.get("winLabel") or ""
    how = WIN_TYPES.get(label, label)
    scores = [row["side1"].get("score"), row["side2"].get("score")]
    if None not in scores:
        how += f" {max(scores)}-{min(scores)}"
    elif clock:
        how += f" {clock}"
    return f"{letter} {how}".strip()


def check(url: str, old: dict | None, today: date) -> tuple[dict, dict]:
    """Return (what to email, new state) for one recruit."""
    data = results(fetch(url))
    people = data.get("peopleLinks") or {}
    seen = set(old["seen"]) if old else set()
    seen_events = set(old["events"]) if old else set()

    matches, locked = [], []
    for ev in data.get("events") or []:
        day = when(ev["date"])
        if ev.get("isLocked"):
            # Results we can't read. Worth a line only if the event is new since we started watching him.
            if old is not None and ev["id"] not in seen_events and (today - day).days <= 30:
                locked.append(f"{ev['name']} ({day:%b} {day.day})")
            seen_events.add(ev["id"])
            continue
        seen_events.add(ev["id"])
        meta = ev.get("boutMeta") or {}
        for row in reversed(ev.get("rows") or []):  # the page lists newest first
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            bout = meta.get(row["id"]) or {}
            bout_day = when(bout["date"]) if bout.get("date") else day
            if old is None and (today - max(day, bout_day)).days > FIRST_LOOK_DAYS:
                continue  # first look at him: remember his older matches without emailing them
            opp = row["side2"]
            matches.append({
                "date": f"{bout_day:%b} {bout_day.day}",
                "sort": (bout.get("date") or ev["date"]),
                "event": ev["name"],
                "event_url": SITE + ev["href"] if ev.get("href") else "",
                "round": row.get("round") or "",
                "weight": row.get("weightClass") or "",
                "opponent": opp.get("name") or "",
                "opponent_team": opp.get("teamAbbr") or "",
                "opponent_url": SITE + people[opp["athleteId"]] if opp.get("athleteId") in people else "",
                "result": result_text(row, bout.get("time")),
                "placement": str(ev.get("placement") or ""),
            })
    matches.sort(key=lambda m: m["sort"])

    name = data.get("athlete") or {}
    report = {
        "url": url.removesuffix("/results"),
        "flo_name": f"{name.get('firstName', '')} {name.get('lastName', '')}".strip(),
        "matches": matches,
        "locked": locked,
    }
    return report, {"seen": sorted(seen), "events": sorted(seen_events)}


def record(matches: list[dict]) -> str:
    """Wins-losses, e.g. "3-1"."""
    wins = sum(m["result"].startswith("W") for m in matches)
    losses = sum(m["result"].startswith("L") for m in matches)
    return f"{wins}-{losses}"


def group_title(group: str) -> str:
    return f"Class of {group}" if group.isdigit() else group.capitalize()


def opponent_text(m: dict) -> str:
    team = f" ({m['opponent_team']})" if m["opponent_team"] else ""
    return (m["opponent"] + team) if m["opponent"] else (m["opponent_team"] or "Unknown")


def ordinal(place: str) -> str:
    """ "2" -> "2nd"; anything that isn't a number is left alone."""
    if not place.isdigit():
        return place
    n = int(place)
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def where_text(m: dict) -> str:
    parts = [m["date"], m["event"], m["round"], f"placed {ordinal(m['placement'])}" if m["placement"] else ""]
    return " · ".join(p for p in parts if p)


def text_body(sections: dict[str, list[dict]], failed: list[str]) -> str:
    """Plain-text version, shown by mail apps that don't display HTML."""
    parts = []
    for group, recruits in sections.items():
        blocks = []
        for r in recruits:
            lines = [r["name"]]
            lines += [f"  {m['result']} - {m['weight']} - {opponent_text(m)} [{where_text(m)}]" for m in r["matches"]]
            lines += [f"  Also wrestled, results locked on Flo: {x}" for x in r["locked"]]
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
            facts = [weights, f"<b>{record(r['matches'])}</b>" if r["matches"] else ""]
            out.append(
                f'<p style="margin:16px 0 4px"><a href="{e(r["url"])}" style="{LINK};font-size:17px;font-weight:bold">'
                f'{e(r["name"])}</a> <span style="color:{GREY}">&nbsp;{" &middot; ".join(f for f in facts if f)}</span></p>'
            )
            if r["matches"]:
                out.append('<table cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;font-size:15px">')
                for m in r["matches"]:
                    letter, _, how = m["result"].partition(" ")
                    color = {"W": GREEN, "L": RED}.get(letter, GREY)
                    team = f" ({e(m['opponent_team'])})" if m["opponent_team"] and m["opponent"] else ""
                    if m["opponent_url"]:
                        opponent = f'<a href="{e(m["opponent_url"])}" style="{LINK}">{e(m["opponent"])}</a>{team}'
                    else:
                        opponent = e(opponent_text(m))
                    small = e(where_text(m))
                    if m["event_url"]:
                        small = f'<a href="{e(m["event_url"])}" style="color:{GREY}">{small}</a>'
                    out.append(
                        f'<tr><td style="width:24px;padding:5px 0;vertical-align:top;border-top:1px solid #eaeef2;'
                        f'color:{color};font-weight:bold">{e(letter)}</td>'
                        f'<td style="padding:5px 0;vertical-align:top;border-top:1px solid #eaeef2">'
                        f'<span style="color:{color};font-weight:bold">{e(how)}</span> &nbsp;{opponent}'
                        f'<br><span style="font-size:12px;color:{GREY}">{small}</span></td></tr>'
                    )
                out.append("</table>")
            for x in r["locked"]:
                out.append(f'<p style="margin:4px 0 0;font-size:12px;color:{GREY}">Also wrestled, results locked on Flo: {e(x)}</p>')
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
    today = datetime.now(EASTERN).date()

    sections: dict[str, list[dict]] = {}
    failed, no_link = [], []
    last_error = None
    on_roster = set()
    for r in roster:
        name = (r.get("name") or "").strip() or f"roster row {r}"
        links = list(dict.fromkeys(PERSON.findall(r.get("profile_url") or "")))  # more than one if Flo split him across profiles
        if not links:
            print(f"SKIPPED {name}: no Flo link")
            no_link.append(name)
            continue
        on_roster.update(person_id for _, person_id in links)
        try:
            group = r["group"].strip()
            report, updates = None, {}
            for slug, person_id in links:
                part, updates[person_id] = check(f"{SITE}/people/{slug}/results", state.get(person_id), today)
                if report is None:
                    report = part  # the first link is the one his name points to in the email
                else:
                    report["matches"] = sorted(report["matches"] + part["matches"], key=lambda m: m["sort"])
                    report["locked"] += part["locked"]
                time.sleep(0.3)
            state.update(updates)  # only once every profile of his was read
        except Exception as e:
            print(f"FAILED {name}: {e}")
            last_error = e
            failed.append(name)
            continue
        flo_name = report["flo_name"]
        mismatch = "" if name.split()[-1].lower() in flo_name.lower() else f"  (Flo calls this profile {flo_name!r}: check the link)"
        print(f"{name}: {len(report['matches'])} new{mismatch}")
        if report["matches"] or report["locked"]:
            sections.setdefault(group, []).append({"name": name, **report})

    checked = len(roster) - len(no_link)
    if failed and len(failed) == checked:
        print("Could not read any recruit pages.")
        if not dry_run:
            # Say so by email: otherwise a block by the site looks the same as a quiet day.
            body = (
                f"None of the {checked} recruit pages could be read today, so there is no update.\n\n"
                f"Last error: {last_error}\n\n"
                "A 403 means Flo is blocking the script. Adding a FIRECRAWL_API_KEY secret to the repo "
                "makes the script read Flo through Firecrawl instead. "
                "A timeout or connection error usually means the site is down."
            )
            send_email("Recruit Update: Couldn't reach FloWrestling", body, f"<pre>{html.escape(body)}</pre>")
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
        subject = f"Recruit Update {today:%b} {today.day}: {summary}"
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

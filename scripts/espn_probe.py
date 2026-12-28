"""One-off ESPN reachability and compatibility probe (design doc §4.8 step 1).

TEMPORARY: deleted in step 10 of docs/design/live-season-refresh.md, together
with .github/workflows/espn-probe.yml (the run history stays in GitHub).

Why this exists: the live-season pipeline uses ESPN's public scoreboard as its
only independent record of which games were played. That endpoint has only
ever been called from a home connection. Before building anything on top of
it, this script answers, from a GitHub Actions runner:

  U1   Can GitHub's servers reach ESPN at all?
  U21  Does ESPN tolerate a season's worth of requests in a burst (one per
       date, ~0.3 s apart, the same pacing the pipeline will use)?
  U25  Which status names does ESPN use (final, postponed, canceled,
       suspended, scheduled, ...)? The pipeline's allowlist is built from this.
  U26  Do ESPN's season types reliably separate preseason and All-Star events
       from the games BigDataBall covers?

It also reports the 30 ESPN team IDs/names (needed for the explicit team map,
pipeline/espn_teams.py) and whether ESPN's `dates=YYYYMMDD` really means the
US Eastern date (the pipeline matches games by Eastern date).

No secrets, no purchased data: it only reads ESPN's public JSON and prints a
Markdown summary (to stdout, and to $GITHUB_STEP_SUMMARY when set). Nothing is
written to disk otherwise. Standard library only, so the workflow needs no
`pip install`.

Usage:
    python scripts/espn_probe.py                 # the full probe (~370 requests)
    python scripts/espn_probe.py --max-days 5    # quick smoke test
"""

import argparse
import gzip
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}"
# Generic client name only -- never personal details (design doc §4.3.6).
USER_AGENT = "courtsplits-espn-probe/1.0"
EASTERN = ZoneInfo("America/New_York")

TIMEOUT_SECONDS = 10
MAX_ATTEMPTS = 3

# 2026 All-Star weekend (Inglewood). Every event on these dates is listed in
# full, so we can see exactly how ESPN labels All-Star events (U26).
ALL_STAR_DATES = [date(2026, 2, 13), date(2026, 2, 14), date(2026, 2, 15), date(2026, 2, 16)]


def daterange(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def fetch(day: date) -> dict:
    """GET one date's scoreboard, with retries. Returns a record of what happened."""
    url = SCOREBOARD_URL.format(day.strftime("%Y%m%d"))
    record = {"date": day, "attempts": 0, "http": [], "latency": None, "json": None, "error": None}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        record["attempts"] = attempt
        request = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip", "Accept": "application/json"}
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                body = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                record["latency"] = time.monotonic() - started
                record["http"].append(response.status)
                record["json"] = json.loads(body)
                record["error"] = None
                return record
        except urllib.error.HTTPError as exc:
            record["http"].append(exc.code)
            record["error"] = f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            record["http"].append(None)
            record["error"] = f"{type(exc).__name__}: {exc}"
        record["latency"] = time.monotonic() - started
        if attempt < MAX_ATTEMPTS:
            time.sleep(2 ** (attempt - 1))  # 1 s, then 2 s
    return record


def parse_events(payload: dict) -> tuple[list[dict], list[str]]:
    """Pull out only the fields the pipeline will rely on. Returns (events, shape problems)."""
    problems = []
    events = payload.get("events")
    if not isinstance(events, list):
        return [], ["top-level `events` missing or not a list"]
    parsed = []
    for ev in events:
        try:
            comp = ev["competitions"][0]
            status = ev["status"]["type"]
            season = ev.get("season") or {}
            teams = []
            for c in comp["competitors"]:
                t = c["team"]
                teams.append({
                    "id": str(t.get("id")),
                    "abbr": t.get("abbreviation"),
                    "name": t.get("displayName"),
                    "home_away": c.get("homeAway"),
                })
            parsed.append({
                "id": ev.get("id"),
                "start": ev.get("date"),
                "name": ev.get("shortName") or ev.get("name"),
                "season_type": season.get("type"),
                "season_slug": season.get("slug"),
                "comp_type": (comp.get("type") or {}).get("abbreviation"),
                "status_name": status.get("name"),
                "status_state": status.get("state"),
                "completed": status.get("completed"),
                "status_detail": status.get("description"),
                "teams": teams,
            })
        except (KeyError, IndexError, TypeError) as exc:
            problems.append(f"event {ev.get('id')!r}: missing {exc!r}")
    return parsed, problems


def eastern_date(iso_start: str | None) -> date | None:
    if not iso_start:
        return None
    try:
        return datetime.fromisoformat(iso_start.replace("Z", "+00:00")).astimezone(EASTERN).date()
    except ValueError:
        return None


def matchup(ev: dict) -> str:
    return " @ ".join(
        t["abbr"] or "?" for t in sorted(ev["teams"], key=lambda t: t["home_away"] != "away")
    )


def run_range(label: str, start: date, end: date, min_interval: float, max_days: int | None) -> dict:
    days = list(daterange(start, end))
    if max_days:
        days = days[:max_days]
    print(f"[{label}] probing {len(days)} dates {days[0]} .. {days[-1]}", file=sys.stderr)
    results = []
    began = time.monotonic()
    last_request = 0.0
    for i, day in enumerate(days, 1):
        wait = min_interval - (time.monotonic() - last_request)
        if wait > 0:
            time.sleep(wait)
        last_request = time.monotonic()
        rec = fetch(day)
        rec["events"], rec["shape_problems"] = parse_events(rec["json"]) if rec["json"] is not None else ([], [])
        rec["json"] = None  # don't keep raw payloads around
        results.append(rec)
        if i % 50 == 0:
            print(f"[{label}] {i}/{len(days)} done", file=sys.stderr)
    return {"label": label, "start": days[0], "end": days[-1], "results": results,
            "wall_seconds": time.monotonic() - began}


def summarize(ranges: list[dict], min_interval: float) -> str:
    out = ["# ESPN probe results", ""]
    out.append(f"Run at {datetime.now(EASTERN):%Y-%m-%d %H:%M %Z}. "
               f"Pacing: at least {min_interval}s between requests, {TIMEOUT_SECONDS}s timeout, "
               f"up to {MAX_ATTEMPTS} attempts per date.")
    out.append("")

    all_results = [r for rng in ranges for r in rng["results"]]
    all_events = [(r["date"], ev) for r in all_results for ev in r["events"]]

    # --- U1 / U21: reachability and throttling ---------------------------------
    out += ["## 1. Reachability and throttling (U1, U21)", "",
            "| Range | Dates | OK | Failed after retries | Needed a retry | Wall time | Latency median / p95 / max |",
            "|---|---|---|---|---|---|---|"]
    for rng in ranges:
        res = rng["results"]
        ok = [r for r in res if r["error"] is None]
        lat = sorted(r["latency"] for r in ok)
        p95 = lat[int(0.95 * (len(lat) - 1))] if lat else 0
        lat_txt = f"{statistics.median(lat):.2f}s / {p95:.2f}s / {lat[-1]:.2f}s" if lat else "n/a"
        out.append(f"| {rng['label']} ({rng['start']}..{rng['end']}) | {len(res)} | {len(ok)} | "
                   f"{len(res) - len(ok)} | {sum(1 for r in res if r['attempts'] > 1)} | "
                   f"{rng['wall_seconds']:.0f}s | {lat_txt} |")
    codes = Counter(c for r in all_results for c in r["http"])
    out += ["", "HTTP responses across all attempts: "
            + ", ".join(f"`{c if c is not None else 'no response'}` × {n}" for c, n in codes.most_common()), ""]
    failed = [r for r in all_results if r["error"] is not None]
    if failed:
        out.append("Dates that failed after all retries:")
        out += [f"- {r['date']}: {r['error']} (attempts: {r['http']})" for r in failed[:40]]
        out.append("")
    throttled = codes.get(429, 0) + codes.get(403, 0)
    out.append(f"**Throttling signals (HTTP 429/403): {throttled}.**")
    out.append("")

    # --- Response shape ---------------------------------------------------------
    shape = [(r["date"], p) for r in all_results for p in r["shape_problems"]]
    out += ["## 2. Response shape", "",
            f"Events parsed: {len(all_events)}. Shape problems: {len(shape)}."]
    out += [f"- {d}: {p}" for d, p in shape[:20]]
    out.append("")

    # --- U25: status names -----------------------------------------------------
    out += ["## 3. Status values seen (U25)", "",
            "| status.type.name | state | completed | count | examples (requested date, matchup, description) |",
            "|---|---|---|---|---|"]
    by_status = defaultdict(list)
    for d, ev in all_events:
        by_status[(ev["status_name"], ev["status_state"], ev["completed"])].append((d, ev))
    for key, evs in sorted(by_status.items(), key=lambda kv: -len(kv[1])):
        ex = "; ".join(f"{d} {matchup(ev)} ({ev['status_detail']})" for d, ev in evs[:3])
        out.append(f"| `{key[0]}` | {key[1]} | {key[2]} | {len(evs)} | {ex} |")
    out.append("")
    today_et = datetime.now(EASTERN).date()
    odd = [(d, ev) for d, ev in all_events
           if d < today_et and ev["status_name"] != "STATUS_FINAL"]
    out.append(f"Events on past dates that are **not** `STATUS_FINAL` ({len(odd)}), "
               "i.e. the postponed/canceled/suspended candidates:")
    out += [f"- {d}: {matchup(ev)}, `{ev['status_name']}` / {ev['status_state']} / completed={ev['completed']} "
            f"— {ev['status_detail']} (season type {ev['season_type']}, event {ev['id']})" for d, ev in odd[:60]]
    final_not_completed = [(d, ev) for d, ev in all_events
                           if ev["status_name"] == "STATUS_FINAL" and ev["completed"] is not True]
    out += ["", f"`STATUS_FINAL` events with `completed` not true: {len(final_not_completed)}.", ""]

    # --- U26: season types -----------------------------------------------------
    out += ["## 4. Season / competition types (U26)", "",
            "| range | season.type | season.slug | competition type | events | final | first date | last date |",
            "|---|---|---|---|---|---|---|---|"]
    for rng in ranges:
        groups = defaultdict(list)
        for r in rng["results"]:
            for ev in r["events"]:
                groups[(ev["season_type"], ev["season_slug"], ev["comp_type"])].append((r["date"], ev))
        for key, evs in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]), str(kv[0][2]))):
            n_final = sum(1 for _, ev in evs if ev["status_name"] == "STATUS_FINAL")
            out.append(f"| {rng['label']} | {key[0]} | {key[1]} | {key[2]} | {len(evs)} | {n_final} | "
                       f"{min(d for d, _ in evs)} | {max(d for d, _ in evs)} |")
    out += ["", "Compare against the committed 2025-26 data: 1,322 games in total "
            "(1,230 regular season including NBA Cup group/knockout, 1 NBA Cup final, 6 play-in, 85 playoffs), "
            "2025-10-21 to 2026-06-13.", ""]

    # All-Star weekend in full
    out += ["### 2026 All-Star weekend, every event", ""]
    for d, ev in all_events:
        if d in ALL_STAR_DATES:
            teams = ", ".join(f"{t['name']} (id {t['id']}, {t['abbr']})" for t in ev["teams"])
            out.append(f"- {d}: {ev['name']} — season type {ev['season_type']} / {ev['season_slug']}, "
                       f"competition type {ev['comp_type']}, `{ev['status_name']}` — {teams}")
    out.append("")

    # --- Teams --------------------------------------------------------------------
    teams = defaultdict(Counter)  # id -> Counter of (abbr, name)
    for _, ev in all_events:
        for t in ev["teams"]:
            teams[t["id"]][(t["abbr"], t["name"])] += 1
    main_teams = {tid: c for tid, c in teams.items() if sum(c.values()) >= 20}
    rare_teams = {tid: c for tid, c in teams.items() if sum(c.values()) < 20}
    out += ["## 5. Teams", "",
            f"{len(main_teams)} team IDs appear in 20+ events (expect exactly 30). "
            "Any ID with more than one name/abbreviation is flagged.", "",
            "| ESPN id | abbreviation | displayName | events |", "|---|---|---|---|"]
    for tid, c in sorted(main_teams.items(), key=lambda kv: kv[1].most_common(1)[0][0][1] or ""):
        (abbr, name), _ = c.most_common(1)[0]
        flag = " ⚠ multiple names: " + "; ".join(f"{a}/{n}" for a, n in c) if len(c) > 1 else ""
        out.append(f"| {tid} | {abbr} | {name}{flag} | {sum(c.values())} |")
    out += ["", f"Other competitors seen in fewer than 20 events ({len(rare_teams)}), e.g. All-Star or "
            "international preseason opponents:"]
    out += [f"- id {tid}: " + "; ".join(f"{a}/{n} ×{k}" for (a, n), k in c.items()) for tid, c in rare_teams.items()]
    out.append("")

    # --- Date semantics -----------------------------------------------------------
    mismatched = [(d, ev) for d, ev in all_events if eastern_date(ev["start"]) not in (None, d)]
    unparsable = [(d, ev) for d, ev in all_events if eastern_date(ev["start"]) is None]
    out += ["## 6. Does `dates=YYYYMMDD` mean the US Eastern date?", "",
            f"Events whose start time, converted to Eastern, falls on a different date than requested: "
            f"**{len(mismatched)}** (of {len(all_events)}). Unparsable start times: {len(unparsable)}."]
    out += [f"- requested {d}, starts {ev['start']} ({matchup(ev)}, `{ev['status_name']}`)" for d, ev in mismatched[:20]]
    out.append("")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--min-interval", type=float, default=0.3,
                        help="minimum seconds between requests (default 0.3, the pipeline's planned pacing)")
    parser.add_argument("--max-days", type=int, default=None,
                        help="only probe the first N dates of each range (for a quick local smoke test)")
    args = parser.parse_args()

    today_et = datetime.now(EASTERN).date()
    ranges = [
        # The whole 2025-26 season: preseason (early Oct) through the Finals, incl. All-Star weekend.
        run_range("2025-26", date(2025, 10, 1), date(2026, 6, 30), args.min_interval, args.max_days),
        # The live season so far, from the 2026-27 preseason through today.
        run_range("2026-27", date(2026, 10, 1), today_et, args.min_interval, args.max_days),
    ]
    report = summarize(ranges, args.min_interval)
    print(report)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")

    # Red run if any date stayed unreachable, so the outcome is visible at a glance.
    failures = sum(1 for rng in ranges for r in rng["results"] if r["error"] is not None)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

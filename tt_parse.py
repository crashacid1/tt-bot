"""Pure parsing helpers for the TT bot.

No network, no environment variables: everything here can be unit-tested
(see test_tt_parse.py).

How a results post is read
--------------------------
* The capper posts one message per slate, with a header such as
  "Thursday 12.03.26 EST", then one line per pick:
      1:30am Adamus K. vs Nowak J. OVER ✅
* Every pick of the message belongs to the header date (matches after midnight
  included). If the header is missing or mistyped (year 2020, month 01...) the
  date the message was posted is used instead. A header that is exactly one day
  away from the post date is accepted: slates are sometimes posted the night
  before.
* A line is recorded as soon as it carries a result emoji (✅ ❌ 💀).
* Lines in the usual shapes keep the exact alert_key the bot has always used, so
  existing rows in Supabase are updated, never duplicated. Lines in any other
  shape are still recorded (flagged ``generic=True``) so a result is never lost
  silently; the bot reports them to the admin channel.
"""
import re
from datetime import date, datetime, timedelta

import pytz

EST = pytz.timezone("US/Eastern")
RESULT_EMOJI = ("✅", "❌", "💀")


# ── Result calculation ────────────────────────────────────────────────────────

def calculate_result(pick_text: str) -> tuple[int, int, int, float]:
    """
    Count wins, losses, voids and net units from pick text.
    Rule: each ✅ = +1U, each ❌ = -1U, each 💀 = void (0U)
    Emojis already reflect correct unit amounts (2U picks show ✅✅ etc.)
    Voids: a 💀 with no ✅ or ❌ in the same component = void
    """
    components = re.split(r"\s+(?:AND|\+)\s+", pick_text, flags=re.IGNORECASE)
    total_wins = 0
    total_losses = 0
    total_voids = 0

    for component in components:
        w = component.count("✅")
        l = component.count("❌")
        v = component.count("💀")
        if v > 0 and w == 0 and l == 0:
            total_voids += v
        else:
            total_wins += w
            total_losses += l

    net_units = float(total_wins - total_losses)
    return total_wins, total_losses, total_voids, net_units


def has_result(pick_text: str) -> bool:
    return any(e in pick_text for e in RESULT_EMOJI)


# ── Dates ─────────────────────────────────────────────────────────────────────

_HEADER_RE = re.compile(
    r"(Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\s+(\d{1,2})\.(\d{1,2})\.(\d{2,4})",
    re.IGNORECASE,
)
_WEEKDAYS = {"mon": 0, "tues": 1, "wednes": 2, "thurs": 3, "fri": 4, "satur": 5, "sun": 6}


def header_date_or_none(text: str, post_date: date) -> date | None:
    """Date the post header names ("Tuesday 12.08.26", MM.DD.YY), or None.

    * The written date is accepted when it is within one day of post_date (slates
      are often posted the night before, so tomorrow's date is normal).
    * If the numbers are mistyped (year 2020, month 01...) the weekday name still
      identifies the day: the post date, the next day or the previous day.
    * Otherwise None: the caller falls back to the post date."""
    m = _HEADER_RE.search(text[:300])
    if not m:
        return None
    weekday = _WEEKDAYS[m.group(1).lower()]
    month, day, year = int(m.group(2)), int(m.group(3)), int(m.group(4))
    if year < 100:
        year += 2000
    try:
        hdr = date(year, month, day)
    except ValueError:
        hdr = None
    if hdr is not None and abs((hdr - post_date).days) <= 1:
        return hdr
    for delta in (0, 1, -1):
        cand = post_date + timedelta(days=delta)
        if cand.weekday() == weekday:
            return cand
    return None


def header_date(text: str, post_date: date) -> date:
    """header_date_or_none, falling back to post_date."""
    return header_date_or_none(text, post_date) or post_date


def resolve_match_time(hour: int, minute: int, pick_date: date, now: datetime,
                       explicit_date: bool = False) -> datetime:
    """EST datetime of a pick line for the alert scanner.

    explicit_date=True: pick_date comes from the post header, so the line belongs
    to exactly that day, at any hour (this covers slates posted the night before).
    Without a header the old guess applies: a post from yesterday with a line
    before 6am means this morning, if that time is still ahead."""
    match_dt = EST.localize(datetime(pick_date.year, pick_date.month, pick_date.day, hour, minute))
    if explicit_date:
        return match_dt
    yesterday = now.date() - timedelta(days=1)
    if hour < 6 and pick_date == yesterday:
        candidate = EST.localize(datetime(now.year, now.month, now.day, hour, minute))
        if candidate > now:
            return candidate
    return match_dt


# ── Line parsing ──────────────────────────────────────────────────────────────

# time at the start of a line (a league emoji or other symbols may come first);
# am/pm is optional and no space is needed after it ("03:30pmJakub ...").
# "1:30am", "01:20 PM", "8;50am", "03.00pm", "1045am", "•730pm", "830 Player ..." (hour:minute with
# ':', ';' or '.', or 3-4 digits followed by am/pm or by a name). A date like "12.03.26" is not a time.
_LINE_RE = re.compile(
    r"^[^\w]*(?P<h>[01]?\d|2[0-3])"
    r"(?:[:;.](?P<m1>\d{2})|(?P<m2>\d{2})(?=\s*[ap]m\b|\s+[A-Za-z]))(?![\d.])"
    r"\s*(?P<ap>[ap]m)?\s*(?P<rest>.*\S)\s*$",
    re.IGNORECASE,
)

# "<p1> vs <p2> OVER ..." (same shapes the bot always accepted)
_P1 = re.compile(
    r"^(.+?)\s+vs\.?\s+(.+?)\s+"
    r"((?:OVER|UNDER|SPLIT|SplitDD|Split\s+DD|\w+\s+-\d+\.?\d*).*)$",
    re.IGNORECASE,
)
# "<p1> -2.5 first set vs <p2> ✅" (spread: the result comes after the opponent)
_P2 = re.compile(
    r"^(\w+(?:\s+\w+)?)\s+(-\d+\.?\d*[^v]+?)\s+vs\s+(\w+(?:\s+\w+)?)(.*)$",
    re.IGNORECASE,
)
# "<p1> first set -2.5 vs <p2> ✅" (the spread wording before the opponent, "first set"/"1st set"/"set 1")
_P3 = re.compile(
    r"^(.+?)\s+((?:(?:first|1st)\s+set\s+|set\s*1\s+)?-\d+\.?\d*(?:\s+(?:first|1st)\s+set|\s+set\s*1)?)"
    r"\s+vs\.?\s+(.+?)\s*((?:✅|❌|💀)+)$",
    re.IGNORECASE,
)
# "<p1> vs <p2> ❌": no pick written at all. By house rule that is an OVER.
_NO_PICK = re.compile(r"^([^\d]+?)\s+vs\.?\s+([^\d]+?)\s*((?:✅|❌)+)$", re.IGNORECASE)  # a bare 💀 stays flagged
_VS_SPLIT = re.compile(r"\s+vs\.?\s+", re.IGNORECASE)
_CUT = re.compile(r"(OVER|UNDER|LIVE|SPLIT|✅|❌|💀)", re.IGNORECASE)


def _slug(name: str) -> str:
    return name.lower().replace(" ", "")


def _safe_slug(text: str) -> str:
    """Slug for generic keys: letters, digits and dots only (safe inside a URL)."""
    return re.sub(r"[^a-z0-9.]", "", text.lower())[:60]


def _strip_emoji(text: str) -> str:
    for e in RESULT_EMOJI:
        text = text.replace(e, "")
    return text.strip()


def _minutes(hour: int, minute: int, ampm: str | None, prev: int | None) -> int | None:
    """Minutes after midnight. Without am/pm the hour is placed after the
    previous line of the post (picks are listed in time order)."""
    if minute > 59 or hour > 23:
        return None
    if ampm:
        ap = ampm.lower()
        if hour > 12 or hour == 0:
            return hour * 60 + minute
        return ((hour % 12) + (12 if ap == "pm" else 0)) * 60 + minute
    if hour == 0 or hour >= 13:
        return hour * 60 + minute
    am = (hour % 12) * 60 + minute
    pm = am + 720
    if prev is None:
        return am
    return am if am >= prev else pm


_LEGEND_LINE = re.compile(r"=\s*(bang|didn|no lines)|didn.?t hit", re.IGNORECASE)
_ENDS_VS = re.compile(r"\bvs\.?\s*$", re.IGNORECASE)
_STARTS_VS = re.compile(r"^\s*vs\.?\b", re.IGNORECASE)
_BARE_PICK = re.compile(r"^\s*(OVER|UNDER|OV|UN)\b", re.IGNORECASE)


def logical_lines(text: str) -> list[str]:
    """Physical lines of a post, with picks the capper wrapped onto two lines joined back into one:
        01:20pm Jakub Glanowski vs        ->  01:20pm Jakub Glanowski vs Michal Minda OVER💀
        Michal Minda OVER💀
    A time-led line absorbs the IMMEDIATELY following line (no blank line between) when that line
    has no time of its own, is not the legend, and either the first ends in "vs", the second starts
    with "vs", or the first has no result yet and the second carries one."""
    raw = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(raw):
        line = raw[i]
        nxt = raw[i + 1] if i + 1 < len(raw) else ""
        after_blank = raw[i + 2] if i + 2 < len(raw) else ""
        if (
            _LINE_RE.match(line) and not has_result(line) and not nxt.strip()
            and _BARE_PICK.match(after_blank) and has_result(after_blank)
        ):
            out.append(line.rstrip() + " " + after_blank.strip())  # "A vs B" / blank / "OVER✅"
            i += 3
            continue
        if (
            _LINE_RE.match(line)
            and nxt.strip()
            and not _LINE_RE.match(nxt)
            and not _LEGEND_LINE.search(nxt)
            and (_ENDS_VS.search(line.strip()) or _STARTS_VS.match(nxt)
                 or (not has_result(line) and has_result(nxt)))
        ):
            out.append(line.rstrip() + " " + nxt.strip())
            i += 2
        else:
            out.append(line)
            i += 1
    return out


def parse_result_lines(text: str, pick_date: date) -> list[dict]:
    """Every pick line of one message, all dated pick_date.

    Returns dicts with: key / alert_key, match_time (EST datetime), match_date,
    player1, player2, pick (text of the line after the opponent/time, result
    emoji included), generic (True when the line needed the fallback reader),
    line (the original text), attached (extra lines folded into this pick).

    Extra bets the capper writes on their own line (Split, DD, Lay, -2.5 first set...) belong to
    the pick of the line above them: their text is appended to that pick ("<pick> + <extra>"),
    so their emojis count as results of the same row. A pick written without a time takes the
    time of the pick above it."""
    rows: list[dict] = []
    seen: set[str] = set()
    prev: int | None = None
    last_row: dict | None = None   # row that extra lines attach to (None: nothing to attach to)

    for raw in logical_lines(text):
        orig = raw.strip()
        m = _LINE_RE.match(raw)
        if not m:
            # Not time-led: an extra bet of the pick above, or a pick whose time was forgotten
            if not (orig and has_result(orig)) or _LEGEND_LINE.search(orig) or prev is None:
                continue
            if re.search(r"\bvs\.?\s", orig, re.IGNORECASE):
                raw = f"{prev // 60}:{prev % 60:02d} {orig}"      # timeless pick: same time as the one above
                m = _LINE_RE.match(raw)
            elif last_row is not None and len(orig) <= 160:
                last_row["pick"] = f"{last_row['pick']} + {orig}" if last_row["pick"] else orig
                last_row.setdefault("attached", []).append(orig)
                continue
            else:
                continue
        hour = int(m.group("h"))
        minute = int(m.group("m1") or m.group("m2"))
        ampm, rest = m.group("ap"), m.group("rest")
        mins = _minutes(hour, minute, ampm, prev)
        if mins is None:
            last_row = None
            continue
        prev = mins
        h24, mm = divmod(mins, 60)

        generic = False
        p1 = _P1.match(rest)
        if p1:
            player1, player2, pick = p1.group(1).strip(), p1.group(2).strip(), p1.group(3).strip()
            slug1, slug2 = _slug(player1), _slug(player2)
        else:
            p2 = _P2.match(rest)
            if p2:
                player1, player2 = p2.group(1).strip(), p2.group(3).strip()
                pick = (p2.group(2) + p2.group(4)).strip()
                slug1, slug2 = _slug(player1), _slug(player2)
            elif _P3.match(rest):
                p3 = _P3.match(rest)
                player1, player2 = p3.group(1).strip(), p3.group(3).strip()
                pick = f"{p3.group(2).strip()}{p3.group(4)}"
                slug1, slug2 = _safe_slug(player1), _safe_slug(player2)
            elif _NO_PICK.match(rest) and not re.search(r"\b(over|under|split|set|live|dd|lay)\b", rest, re.IGNORECASE):
                np_ = _NO_PICK.match(rest)
                player1, player2 = np_.group(1).strip(), np_.group(2).strip()
                pick = f"OVER{np_.group(3)}"
                slug1, slug2 = _safe_slug(player1), _safe_slug(player2)   # same key the generic reader gave it
            elif has_result(rest):
                generic = True
                parts = _VS_SPLIT.split(rest, maxsplit=1)
                if len(parts) == 2:
                    player1 = _strip_emoji(parts[0])
                    cut = _CUT.search(parts[1])
                    player2 = (parts[1][: cut.start()] if cut else parts[1]).strip()
                else:
                    player1, player2 = _strip_emoji(rest), ""
                pick = rest
                slug1, slug2 = _safe_slug(player1), _safe_slug(player2)
            else:
                parts = _VS_SPLIT.split(rest, maxsplit=1)
                if len(parts) != 2:
                    last_row = None
                    continue  # no result yet and not a standard line: nothing to record
                # "A vs B" with no pick text yet: keep it as a pending row so lines written below it
                # (even after blank lines) attach to it. Never saved while it has no result.
                player1, player2, pick = parts[0].strip(), parts[1].strip(), ""
                slug1, slug2 = _slug(player1), _slug(player2)

        key = f"{pick_date:%Y%m%d}-{h24:02d}{mm:02d}-{slug1}v{slug2}"
        if key in seen:
            last_row = None  # the same pick written twice: its extra lines are not counted twice
            continue
        seen.add(key)
        row = {
            "key": key,
            "alert_key": key,
            "match_time": EST.localize(datetime(pick_date.year, pick_date.month, pick_date.day, h24, mm)),
            "match_date": pick_date.isoformat(),
            "player1": player1,
            "player2": player2,
            "pick": pick,
            "generic": generic,
            "line": orig,
            "attached": [],
        }
        rows.append(row)
        last_row = row
    return rows


def results_from_messages(messages: list[dict], since_date: date | None = None) -> dict[str, dict]:
    """alert_key -> row for every pick that already has a result, across the
    given Discord messages (any order). A later message wins when two messages
    carry the same key."""
    dated = []
    for msg in messages:
        if msg.get("author", {}).get("bot"):
            continue
        content = msg.get("content", "")
        if not content.strip():
            continue
        ts = datetime.fromisoformat(msg["timestamp"].replace("Z", "+00:00"))
        dated.append((ts, content))
    dated.sort(key=lambda x: x[0])

    out: dict[str, dict] = {}
    for ts, content in dated:
        post_date = ts.astimezone(EST).date()
        if since_date and post_date < since_date:
            continue
        for row in parse_result_lines(content, header_date(content, post_date)):
            if has_result(row["pick"]):
                out[row["key"]] = row
    return out


_LEGEND = re.compile(r"=\s*(bang|didn|no lines)|didn.?t hit", re.IGNORECASE)


def unparsed_details(messages: list[dict]) -> list[dict]:
    """Every line that carries a result emoji but was NOT read as a pick (legend excluded), with
    the date of its post, the physical line before it (context) and the message id (for a link).
    A non-empty list means a format the parser does not know: a count built from it is too low."""
    out = []
    for msg in sorted(messages, key=lambda m: m["timestamp"]):
        if msg.get("author", {}).get("bot"):
            continue
        content = msg.get("content", "")
        if not content.strip():
            continue
        ts = datetime.fromisoformat(msg["timestamp"].replace("Z", "+00:00"))
        post_date = ts.astimezone(EST).date()
        parsed_rows = parse_result_lines(content, header_date(content, post_date))
        parsed = {r["line"] for r in parsed_rows} | {x for r in parsed_rows for x in r["attached"]}
        logical = logical_lines(content)
        for i, raw in enumerate(logical):
            line = raw.strip()
            if line and has_result(line) and line not in parsed and not _LEGEND.search(line):
                prev = next((p.strip() for p in reversed(logical[:i]) if p.strip()), "")
                out.append({"date": post_date.isoformat(), "line": line, "prev": prev, "message_id": msg.get("id", "")})
    return out


def unparsed_result_lines(messages: list[dict]) -> list[tuple]:
    """(post_date_iso, line) pairs of unparsed_details."""
    return [(d["date"], d["line"]) for d in unparsed_details(messages)]

import asyncio
import aiohttp
import re
import os
from datetime import datetime, date, timedelta
import pytz
from urllib.parse import quote

from tt_stats import build_alltime_text, build_yearly_text, previous_year_range, signed, summarize

from tt_parse import (
    calculate_result,
    has_result,
    header_date_or_none,
    resolve_match_time,
    results_from_messages,
    unparsed_details,
)

# ── Config ──────────────────────────────────────────────────────────────────
TOKEN = os.environ["DISCORD_TOKEN"]
SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
BETSAPI_TOKEN = os.environ.get("BETSAPI_TOKEN")  # Optional — auto-results only work if set
PICKS_CHANNEL_ID = "1466857635746808020"
RESULTS_CHANNEL_ID = "1466857650607100027"
ADMIN_RESULTS_CHANNEL_ID = "1548045193184546816"
TT_SPORT_ID = 92  # BetsAPI sport ID for table tennis
DEFAULT_LINE = 73.5  # Default OVER/UNDER line
EST = pytz.timezone("US/Eastern")
CHECK_INTERVAL = 20
DISCORD_API = "https://discord.com/api/v10"
DISCORD_HEADERS = {"Authorization": f"Bot {TOKEN}", "Content-Type": "application/json"}
SUPABASE_HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
}
SUPABASE_UPSERT_HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=minimal",
}

EST_now = lambda: datetime.now(EST)
TIMEOUT = aiohttp.ClientTimeout(total=10)

# Only these roles receive TT alerts
ALERT_ROLE_IDS = {
    "1535761278151172216",  # TT_Premium
    "1486190812915175465",  # Admin
}

# League emoji mapping
LEAGUE_MAP = {
    "🌐": "TT CUP",
    "🇨🇿": "CZECH",
    "🇵🇱": "ELITE",
    "🇺🇦": "SETKA",
}


def detect_league(text: str) -> str | None:
    """Detect league from emoji in pick line."""
    for emoji, league in LEAGUE_MAP.items():
        if emoji in text:
            return league
    return None


def strip_league_emoji(text: str) -> str:
    """Remove league emojis from text."""
    for emoji in LEAGUE_MAP:
        text = text.replace(emoji, "")
    return text.strip()


# ── Supabase — picks table ────────────────────────────────────────────────────

async def db_get_existing_keys(session: aiohttp.ClientSession, today: date) -> dict:
    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)
    url = (
        f"{SUPABASE_URL}/rest/v1/picks"
        f"?select=alert_key,pick,alert_sent"
        f"&match_date=gte.{yesterday.isoformat()}"
        f"&match_date=lte.{tomorrow.isoformat()}"
    )
    async with session.get(url, headers=SUPABASE_HEADERS) as r:
        if r.status != 200:
            return {}
        rows = await r.json()
        return {row["alert_key"]: row for row in rows}


async def db_insert_pick(session: aiohttp.ClientSession, pick: dict):
    if has_result(pick.get("pick", "")):
        return
    now_utc = datetime.now(pytz.utc)
    match_utc = pick["match_time"].astimezone(pytz.utc)
    if (now_utc - match_utc).total_seconds() > 86400:
        return
    url = f"{SUPABASE_URL}/rest/v1/picks"
    payload = {
        "match_date": pick["match_time"].date().isoformat(),
        "match_time": pick["match_time"].isoformat(),
        "player1": pick["player1"],
        "player2": pick["player2"],
        "pick": pick["pick"],
        "alert_key": pick["alert_key"],
        "alert_sent": False,
        "league": pick.get("league"),
        "posted_to_clients": False,
        "client_message_id": None,
        "discord_message_id": pick.get("discord_message_id"),
    }
    async with session.post(url, headers=SUPABASE_UPSERT_HEADERS, json=payload) as r:
        if r.status not in (200, 201):
            text = await r.text()
            print(f"⚠️ DB insert failed: {r.status} {text}")


async def db_update_pick(session: aiohttp.ClientSession, alert_key: str, new_pick: str):
    url = f"{SUPABASE_URL}/rest/v1/picks?alert_key=eq.{alert_key}"
    async with session.patch(url, headers=SUPABASE_HEADERS, json={"pick": new_pick}) as r:
        if r.status in (200, 204):
            print(f"✏️ Updated pick for {alert_key}")


async def db_get_pending_alerts(session: aiohttp.ClientSession) -> list:
    now_utc = datetime.now(pytz.utc)
    to_utc = now_utc + timedelta(hours=24)
    from_str = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    to_str = to_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    url = (
        f"{SUPABASE_URL}/rest/v1/picks"
        f"?select=*"
        f"&alert_sent=eq.false"
        f"&match_time=gte.{from_str}"
        f"&match_time=lte.{to_str}"
    )
    async with session.get(url, headers=SUPABASE_HEADERS) as r:
        if r.status != 200:
            text = await r.text()
            print(f"⚠️ DB fetch failed: {r.status} {text}")
            return []
        return await r.json()


async def db_mark_alert_sent(session: aiohttp.ClientSession, alert_key: str):
    url = f"{SUPABASE_URL}/rest/v1/picks?alert_key=eq.{alert_key}"
    async with session.patch(url, headers=SUPABASE_HEADERS, json={"alert_sent": True}) as r:
        if r.status not in (200, 204):
            print(f"⚠️ DB mark sent failed: {r.status}")


async def db_cleanup_old_picks(session: aiohttp.ClientSession):
    cutoff = (datetime.now(pytz.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = f"{SUPABASE_URL}/rest/v1/picks?match_time=lt.{cutoff}"
    async with session.delete(url, headers=SUPABASE_HEADERS) as r:
        if r.status in (200, 204):
            print(f"🧹 Old picks cleaned up.")


# ── Supabase — results table ──────────────────────────────────────────────────

async def db_get_existing_result_keys(session: aiohttp.ClientSession, from_date: date) -> set:
    """Fetch alert_keys from results table for the past 7 days."""
    week_ago = from_date - timedelta(days=7)
    url = (
        f"{SUPABASE_URL}/rest/v1/results"
        f"?select=alert_key"
        f"&match_date=gte.{week_ago.isoformat()}"
    )
    async with session.get(url, headers=SUPABASE_HEADERS) as r:
        if r.status != 200:
            return set()
        rows = await r.json()
        return {row["alert_key"] for row in rows}


async def db_insert_result(session: aiohttp.ClientSession, pick: dict):
    """Insert a completed pick into the results table."""
    pick_text = pick.get("pick", "")
    wins, losses, voids, net_units = calculate_result(pick_text)
    url = f"{SUPABASE_URL}/rest/v1/results"
    payload = {
        "match_date": pick["match_time"].date().isoformat() if hasattr(pick["match_time"], "date") else pick["match_date"],
        "match_time": pick["match_time"].isoformat() if hasattr(pick["match_time"], "isoformat") else pick["match_time"],
        "player1": pick["player1"],
        "player2": pick["player2"],
        "pick": pick_text,
        "wins": wins,
        "losses": losses,
        "voids": voids,
        "net_units": net_units,
        "alert_key": pick["alert_key"],
    }
    async with session.post(url, headers=SUPABASE_UPSERT_HEADERS, json=payload) as r:
        if r.status not in (200, 201):
            text = await r.text()
            print(f"⚠️ Results insert failed: {r.status} {text}")
        else:
            print(f"📝 Result saved: {pick['player1']} vs {pick['player2']} ({net_units:+.1f}U)")


async def db_update_result(session: aiohttp.ClientSession, alert_key: str, pick_text: str):
    """Update an existing result with new pick text."""
    wins, losses, voids, net_units = calculate_result(pick_text)
    url = f"{SUPABASE_URL}/rest/v1/results?alert_key=eq.{quote(alert_key, safe='')}"
    payload = {"pick": pick_text, "wins": wins, "losses": losses, "voids": voids, "net_units": net_units}
    async with session.patch(url, headers=SUPABASE_HEADERS, json=payload,
                             timeout=aiohttp.ClientTimeout(total=30)) as r:
        if r.status in (200, 204):
            print(f"✏️ Result updated: {alert_key}")


# ── Pick parsing ─────────────────────────────────────────────────────────────

def parse_picks(text: str, post_date: date, explicit_date: bool = False) -> list[dict]:
    """Parse picks WITHOUT result emojis for alerts.

    explicit_date=True when post_date is the date written in the post header: every
    line then belongs to that day (needed for slates posted the night before)."""
    picks = []
    now = EST_now()
    today = now.date()
    yesterday = today - timedelta(days=1)

    # Process line by line to detect league emoji at start
    lines = text.split("\n")
    cleaned_lines = []
    line_leagues = []
    for line in lines:
        league = detect_league(line)
        cleaned = strip_league_emoji(line)
        cleaned_lines.append(cleaned)
        line_leagues.append(league)
    cleaned_text = "\n".join(cleaned_lines)

    pattern1 = re.compile(
        r"(\d{1,2}:\d{2}\s*(?:am|pm))\s+"
        r"(.+?)\s+vs\s+"
        r"(.+?)\s+"
        r"((?:OVER|UNDER|SPLIT|SplitDD|Split\s+DD|\w+\s+-\d+\.?\d*).*)$",
        re.IGNORECASE | re.MULTILINE,
    )
    pattern2 = re.compile(
        r"(\d{1,2}:\d{2}\s*(?:am|pm))\s+"
        r"(\w+(?:\s+\w+)?)\s+"
        r"(-\d+\.?\d*[^v]+?)\s+vs\s+"
        r"(\w+(?:\s+\w+)?)(.*)$",
        re.IGNORECASE | re.MULTILINE,
    )

    def resolve_match_dt(t, post_date):
        return resolve_match_time(t.hour, t.minute, post_date, now, explicit_date)

    def get_line_league(match_start: int) -> str | None:
        """Get the league for the line containing this match position."""
        pos = 0
        for i, line in enumerate(cleaned_lines):
            if pos <= match_start <= pos + len(line):
                return line_leagues[i]
            pos += len(line) + 1
        return None

    seen_keys = set()
    for m in pattern1.finditer(cleaned_text):
        time_str, player1, player2, pick = m.group(1).strip(), m.group(2).strip(), m.group(3).strip(), m.group(4).strip()
        if has_result(pick):
            continue
        try:
            t = datetime.strptime(time_str.replace(" ", "").upper(), "%I:%M%p")
            match_dt = resolve_match_dt(t, post_date)
        except ValueError:
            continue
        league = get_line_league(m.start())
        alert_key = f"{match_dt.strftime('%Y%m%d')}-{match_dt.strftime('%H%M')}-{player1.lower().replace(' ', '')}v{player2.lower().replace(' ', '')}"
        if alert_key not in seen_keys:
            seen_keys.add(alert_key)
            picks.append({"match_time": match_dt, "player1": player1, "player2": player2, "pick": pick, "alert_key": alert_key, "league": league})

    for m in pattern2.finditer(cleaned_text):
        time_str, player1, pick, player2 = m.group(1).strip(), m.group(2).strip(), m.group(3).strip(), m.group(4).strip()
        if has_result(pick):
            continue
        try:
            t = datetime.strptime(time_str.replace(" ", "").upper(), "%I:%M%p")
            match_dt = resolve_match_dt(t, post_date)
        except ValueError:
            continue
        league = get_line_league(m.start())
        alert_key = f"{match_dt.strftime('%Y%m%d')}-{match_dt.strftime('%H%M')}-{player1.lower().replace(' ', '')}v{player2.lower().replace(' ', '')}"
        if alert_key not in seen_keys:
            seen_keys.add(alert_key)
            picks.append({"match_time": match_dt, "player1": player1, "player2": player2, "pick": pick, "alert_key": alert_key, "league": league})

    return picks


# ── Discord helpers ──────────────────────────────────────────────────────────

def build_alert_message(pick: dict) -> str:
    if isinstance(pick["match_time"], str):
        match_dt = datetime.fromisoformat(pick["match_time"]).astimezone(EST)
    else:
        match_dt = pick["match_time"]
    return (
        f"🏓 **MATCH STARTING IN 60 SECONDS!**\n\n"
        f"{pick['player1']} vs {pick['player2']}\n"
        f"Pick: {pick['pick']}\n"
        f"Date: {match_dt.strftime('%A, %m/%d/%Y')}\n"
        f"Time: {match_dt.strftime('%I:%M %p EDT')}\n\n"
        f"Good luck! 🍀"
    )


async def get_guild_id(session: aiohttp.ClientSession) -> str | None:
    url = f"{DISCORD_API}/channels/{PICKS_CHANNEL_ID}"
    async with session.get(url, headers=DISCORD_HEADERS) as r:
        if r.status != 200:
            return None
        data = await r.json()
        return data.get("guild_id")


async def get_channel_messages(session: aiohttp.ClientSession) -> list:
    url = f"{DISCORD_API}/channels/{PICKS_CHANNEL_ID}/messages?limit=50"
    async with session.get(url, headers=DISCORD_HEADERS) as r:
        if r.status != 200:
            return []
        return await r.json()


async def get_guild_members(session: aiohttp.ClientSession, guild_id: str) -> list:
    members = []
    after = "0"
    while True:
        url = f"{DISCORD_API}/guilds/{guild_id}/members?limit=1000&after={after}"
        async with session.get(url, headers=DISCORD_HEADERS) as r:
            batch = await r.json()
            if not batch or not isinstance(batch, list):
                break
            members.extend(batch)
            if len(batch) < 1000:
                break
            after = batch[-1]["user"]["id"]
    return members


async def send_dm(session: aiohttp.ClientSession, user_id: str, message: str):
    async with session.post(f"{DISCORD_API}/users/@me/channels",
                            headers=DISCORD_HEADERS,
                            json={"recipient_id": user_id}) as r:
        if r.status != 200:
            return
        dm = await r.json()
        dm_channel_id = dm["id"]
    async with session.post(f"{DISCORD_API}/channels/{dm_channel_id}/messages",
                            headers=DISCORD_HEADERS,
                            json={"content": message}) as r:
        if r.status == 429:
            data = await r.json()
            await asyncio.sleep(data.get("retry_after", 1))


FREE_PICK_CHANNEL_ID = "1515735232886607902"
FREE_PICK_EMOJI = "⭐"


async def post_free_pick_alert(session: aiohttp.ClientSession, row: dict, match_dt: datetime):
    """Post the free pick to #waiting-room when the alert fires."""
    pick_text = row.get("pick", "").replace(FREE_PICK_EMOJI, "").strip()
    match_time_str = match_dt.strftime("%I:%M %p EDT")
    match_date_str = match_dt.strftime("%A, %m/%d/%Y")

    message = (
        f"🎁 **FREE PICK OF THE DAY** 🎁\n\n"
        f"{row['player1']} vs {row['player2']}\n"
        f"Pick: {pick_text}\n"
        f"Date: {match_date_str}\n"
        f"Time: {match_time_str}\n\n"
        f"Want more picks like this? Subscribe now:\n"
        f"🔗 https://whop.com/offgrid-edge?a=crashacid"
    )

    url = f"{DISCORD_API}/channels/{FREE_PICK_CHANNEL_ID}/messages"
    async with session.post(url, headers=DISCORD_HEADERS, json={"content": message}) as r:
        if r.status in (200, 201):
            print(f"⭐ Free pick posted to waiting-room.")
        else:
            text = await r.text()
            print(f"⚠️ Failed to post free pick: {r.status} {text}")


# ── Message sync ─────────────────────────────────────────────────────────────

async def sync_picks_from_channel(session: aiohttp.ClientSession):
    messages = await get_channel_messages(session)
    today = EST_now().date()
    yesterday = today - timedelta(days=1)

    existing_picks = await db_get_existing_keys(session, today)
    existing_results = await db_get_existing_result_keys(session, today)

    all_picks = []
    for msg in messages:
        if msg.get("author", {}).get("bot"):
            continue
        post_dt = datetime.fromisoformat(msg["timestamp"].replace("Z", "+00:00")).astimezone(EST)
        post_date = post_dt.date()
        if post_date < yesterday:
            print(f"⏹ Stopping — message posted on {post_date}, too old.")
            break
        if post_date not in (today, yesterday):
            continue
        content = msg.get("content", "")
        if not content.strip():
            continue
        header = header_date_or_none(content, post_date)
        picks = parse_picks(content, header or post_date, explicit_date=header is not None)
        # Attach message ID to each pick so we can edit the message later
        for pick in picks:
            pick["discord_message_id"] = msg["id"]
        print(f"📝 Message from {post_date}: {len(picks)} picks parsed.")
        all_picks.extend(picks)

    inserts = 0
    updates = 0
    results_saved = 0

    for pick in all_picks:
        key = pick["alert_key"]
        pick_text = pick.get("pick", "")

        if has_result(pick_text):
            if key not in existing_results:
                await db_insert_result(session, pick)
                results_saved += 1
            else:
                await db_update_result(session, key, pick_text)
            continue

        if key in existing_picks:
            row = existing_picks[key]
            if not row.get("alert_sent") and row.get("pick") != pick_text:
                await db_update_pick(session, key, pick_text)
                updates += 1
        else:
            await db_insert_pick(session, pick)
            inserts += 1

    if inserts or updates or results_saved:
        print(f"💾 Synced: {inserts} new picks, {updates} updated, {results_saved} results saved.")
    else:
        print(f"✅ No new picks to sync.")


# ── Alert sender ─────────────────────────────────────────────────────────────

alerts_in_progress: set = set()


async def db_get_active_clients(session: aiohttp.ClientSession) -> list:
    """Fetch all active client configs from Supabase."""
    try:
        url = f"{SUPABASE_URL}/rest/v1/clients?select=*&active=eq.true"
        async with session.get(url, headers=SUPABASE_HEADERS) as r:
            if r.status != 200:
                return []  # Table doesn't exist yet or no clients
            return await r.json()
    except Exception:
        return []


async def send_alert_to_client(session: aiohttp.ClientSession, client: dict, alert_msg: str):
    """Send alert DMs to all eligible members in a client's Discord server."""
    guild_id = client["guild_id"]
    role_id = client["alert_role_id"]
    server_name = client["server_name"]

    members = await get_guild_members(session, guild_id)
    eligible = [
        m for m in members
        if not m.get("user", {}).get("bot")
        and role_id in m.get("roles", [])
    ]

    semaphore = asyncio.Semaphore(5)

    async def send_one(member, msg=alert_msg):
        async with semaphore:
            user = member.get("user", {})
            try:
                await asyncio.wait_for(send_dm(session, user["id"], msg), timeout=5)
            except Exception:
                pass

    await asyncio.gather(*[send_one(m) for m in eligible])
    print(f"✅ Alert sent to {len(eligible)} members in {server_name}.")


async def send_alerts(session: aiohttp.ClientSession, guild_id: str, pending: list, now_est: datetime):
    global alerts_in_progress
    alerts_to_send = []
    for row in pending:
        match_dt = datetime.fromisoformat(row["match_time"]).astimezone(EST)
        seconds_until = (match_dt - now_est).total_seconds()
        print(f"⏱ {row['player1']} vs {row['player2']} in {int(seconds_until)}s")
        if seconds_until < 0:
            print(f"⏭ Skipping {row['player1']} vs {row['player2']} — already started.")
            await db_mark_alert_sent(session, row["alert_key"])
            continue
        if 50 <= seconds_until <= 110:
            if row["alert_key"] not in alerts_in_progress:
                alerts_to_send.append(row)

    if not alerts_to_send:
        return

    for row in alerts_to_send:
        alerts_in_progress.add(row["alert_key"])

    # ── Send to Offgrid members ──────────────────────────────────────────────
    members = await get_guild_members(session, guild_id)
    real_members = [
        m for m in members
        if not m.get("user", {}).get("bot")
        and any(role_id in ALERT_ROLE_IDS for role_id in m.get("roles", []))
    ]
    print(f"📨 Sending to {len(real_members)} Offgrid members.")

    # ── Fetch active clients ─────────────────────────────────────────────────
    clients = await db_get_active_clients(session)

    for row in alerts_to_send:
        match_dt = datetime.fromisoformat(row["match_time"]).astimezone(EST)
        print(f"🚨 Sending alert: {row['player1']} vs {row['player2']}")
        alert_msg = build_alert_message({
            "match_time": match_dt,
            "player1": row["player1"],
            "player2": row["player2"],
            "pick": row["pick"],
        })

        semaphore = asyncio.Semaphore(5)

        async def send_one(member, msg=alert_msg):
            async with semaphore:
                user = member.get("user", {})
                if not user.get("bot"):
                    try:
                        await asyncio.wait_for(send_dm(session, user["id"], msg), timeout=5)
                    except asyncio.TimeoutError:
                        pass
                    except Exception:
                        pass

        # Send to Offgrid members
        await asyncio.gather(*[send_one(m) for m in real_members])
        print(f"✅ Offgrid alert sent to {len(real_members)} members.")

        # Send to each active client
        for client in clients:
            await send_alert_to_client(session, client, alert_msg)

        await db_mark_alert_sent(session, row["alert_key"])

        # If this pick is flagged with ⭐ post it to waiting-room too
        if FREE_PICK_EMOJI in row.get("pick", ""):
            await post_free_pick_alert(session, row, match_dt)


# ── Results reconcile (replaces the nightly results sync) ────────────────────
# `results` is a mirror of the picks channel. Every RECONCILE_INTERVAL_SECONDS (and once
# at startup) the last RECONCILE_DAYS days of the channel are read again and the table is
# brought in line: new results are inserted, changed ones updated. Nothing depends on a
# single minute of the day, and results the capper adds or edits hours later are picked
# up on the next pass. Parsing lives in tt_parse.py.
#
#   RECONCILE_DAYS=8              days of channel history to read (set e.g. 40 once to backfill)
#   RECONCILE_INTERVAL_SECONDS=900
#   RECONCILE_PRUNE=              empty = never delete | dry = only list stale rows | delete = remove them
#                                 "stale" = rows inside the window that no longer match any line of
#                                 the channel (for example copies made by the old next-day rule)

RECONCILE_DAYS = int(os.environ.get("RECONCILE_DAYS", "8"))
RECONCILE_INTERVAL_SECONDS = int(os.environ.get("RECONCILE_INTERVAL_SECONDS", "900"))
RECONCILE_PRUNE = os.environ.get("RECONCILE_PRUNE", "").strip().lower()

_reconcile_lock = asyncio.Lock()
_reported_generic_keys: set = set()
_reported_stale_keys: set = set()


async def get_channel_messages_since(session: aiohttp.ClientSession, since_utc: datetime, max_pages: int = 20) -> list:
    """Messages of the picks channel newer than since_utc (newest first, paginated)."""
    messages: list = []
    before = None
    for _ in range(max_pages):
        url = f"{DISCORD_API}/channels/{PICKS_CHANNEL_ID}/messages?limit=100"
        if before:
            url += f"&before={before}"
        async with session.get(url, headers=DISCORD_HEADERS) as r:
            if r.status == 429:
                data = await r.json()
                await asyncio.sleep(min(float(data.get("retry_after", 1)), 10))
                continue
            if r.status != 200:
                raise RuntimeError(f"Discord messages fetch failed: {r.status}")
            batch = await r.json()
        if not batch:
            break
        messages.extend(batch)
        oldest = datetime.fromisoformat(batch[-1]["timestamp"].replace("Z", "+00:00"))
        if oldest < since_utc:
            break
        before = batch[-1]["id"]
    return messages


async def db_get_results_between(session: aiohttp.ClientSession, start: date, end: date) -> list:
    rows: list = []
    offset = 0
    while True:
        url = (
            f"{SUPABASE_URL}/rest/v1/results"
            f"?select=alert_key,pick,wins,losses,voids,match_date"
            f"&match_date=gte.{start.isoformat()}&match_date=lte.{end.isoformat()}"
            f"&order=match_date.asc,alert_key.asc&limit=1000&offset={offset}"
        )
        async with session.get(url, headers=SUPABASE_HEADERS) as r:
            if r.status != 200:
                raise RuntimeError(f"Supabase results fetch failed: {r.status}")
            page = await r.json()
        rows.extend(page)
        if len(page) < 1000:
            return rows
        offset += 1000


async def db_insert_results_bulk(session: aiohttp.ClientSession, picks: list) -> int:
    """Insert many results with one request per 100 rows. Returns rows sent OK."""
    saved = 0
    url = f"{SUPABASE_URL}/rest/v1/results"
    for i in range(0, len(picks), 100):
        chunk = picks[i:i + 100]
        payload = []
        for pick in chunk:
            wins, losses, voids, net_units = calculate_result(pick["pick"])
            payload.append({
                "match_date": pick["match_date"],
                "match_time": pick["match_time"].isoformat(),
                "player1": pick["player1"],
                "player2": pick["player2"],
                "pick": pick["pick"],
                "wins": wins,
                "losses": losses,
                "voids": voids,
                "net_units": net_units,
                "alert_key": pick["alert_key"],
            })
        try:
            async with session.post(url, headers=SUPABASE_UPSERT_HEADERS, json=payload,
                                    timeout=aiohttp.ClientTimeout(total=60)) as r:
                if r.status in (200, 201):
                    saved += len(chunk)
                else:
                    print(f"⚠️ Bulk results insert failed: {r.status} {await r.text()}")
        except Exception as e:
            print(f"⚠️ Bulk results insert error: {type(e).__name__}: {e}")
    return saved


async def db_delete_result(session: aiohttp.ClientSession, alert_key: str) -> bool:
    url = f"{SUPABASE_URL}/rest/v1/results?alert_key=eq.{quote(alert_key, safe='')}"
    async with session.delete(url, headers=SUPABASE_HEADERS, timeout=aiohttp.ClientTimeout(total=30)) as r:
        return r.status in (200, 204)


async def notify_admin(session: aiohttp.ClientSession, text: str):
    url = f"{DISCORD_API}/channels/{ADMIN_RESULTS_CHANNEL_ID}/messages"
    async with session.post(url, headers=DISCORD_HEADERS, json={"content": text[:1900]}) as r:
        if r.status not in (200, 201):
            print(f"⚠️ Admin notice failed: {r.status}")


_admin_once: set = set()


async def notify_admin_once(session: aiohttp.ClientSession, key: str, text: str):
    """Tell the admin channel about a failure ONCE per distinct error (the loop retries every few
    minutes: without this a persistent error would flood the channel, and with only a print the
    error is invisible unless someone reads the Render logs)."""
    if key in _admin_once:
        return
    _admin_once.add(key)
    try:
        await notify_admin(session, text)
    except Exception as e:
        print(f"⚠️ Admin notice failed: {e}")


async def reconcile_results(session: aiohttp.ClientSession, days: int | None = None):
    async with _reconcile_lock:
        days = days or RECONCILE_DAYS
        now = EST_now()
        since_date = now.date() - timedelta(days=days)
        messages = await get_channel_messages_since(session, (now - timedelta(days=days)).astimezone(pytz.utc))
        if not messages:
            print("⚠️ Reconcile: no messages read, skipping.")
            return

        desired = results_from_messages(messages, since_date=since_date)
        existing_rows = await db_get_results_between(
            session, since_date - timedelta(days=1), now.date() + timedelta(days=1)
        )
        existing = {row["alert_key"]: row for row in existing_rows}

        new_rows, changed = [], []
        for key, row in desired.items():
            current = existing.get(key)
            wins, losses, voids, _ = calculate_result(row["pick"])
            if current is None:
                new_rows.append(row)
            elif (int(current["wins"]), int(current["losses"]), int(current["voids"])) != (wins, losses, voids):
                changed.append(row)

        inserted = await db_insert_results_bulk(session, new_rows) if new_rows else 0
        for row in changed:
            await db_update_result(session, row["alert_key"], row["pick"])

        stale_from = (since_date + timedelta(days=1)).isoformat()
        stale = sorted(
            k for k, r in existing.items()
            if k not in desired and r["match_date"] >= stale_from
        )
        deleted = 0
        if stale and RECONCILE_PRUNE in ("dry", "delete") and (RECONCILE_PRUNE == "delete" or set(stale) != _reported_stale_keys):
            _reported_stale_keys.clear()
            _reported_stale_keys.update(stale)
            if RECONCILE_PRUNE == "delete":
                for key in stale:
                    if await db_delete_result(session, key):
                        deleted += 1
            await notify_admin(
                session,
                f"🧹 Results reconcile ({RECONCILE_PRUNE}): {len(stale)} row(s) in `results` match no line of "
                f"the picks channel" + (f", {deleted} deleted." if RECONCILE_PRUNE == "delete" else ".")
                + "\n" + "\n".join(f"`{k}`" for k in stale[:25]) + ("\n…" if len(stale) > 25 else ""),
            )

        odd = [r for r in desired.values() if r["generic"] and r["key"] not in _reported_generic_keys]
        if odd:
            _reported_generic_keys.update(r["key"] for r in odd)
            await notify_admin(
                session,
                "⚠️ Results saved from lines in an unusual format (check the wording):\n"
                + "\n".join(f"`{r['match_date']}` {r['line'][:120]}" for r in odd[:15]),
            )

        print(
            f"🔄 Reconcile ({days}d): {len(desired)} results in channel, {inserted} added, "
            f"{len(changed)} updated, {len(stale)} stale{' (not deleted)' if stale and RECONCILE_PRUNE != 'delete' else ''}."
        )


async def safe_reconcile(session: aiohttp.ClientSession):
    """Never lets a reconcile error stop the alert loop."""
    try:
        await reconcile_results(session)
    except Exception as e:
        print(f"⚠️ Reconcile failed: {e}")


async def report_already_posted(session: aiohttp.ClientSession, title: str, day: date) -> bool:
    """True when the results channel already holds this report from today. Survives restarts."""
    url = f"{DISCORD_API}/channels/{RESULTS_CHANNEL_ID}/messages?limit=30"
    async with session.get(url, headers=DISCORD_HEADERS) as r:
        if r.status != 200:
            return False
        messages = await r.json()
    for m in messages:
        if title in m.get("content", ""):
            posted = datetime.fromisoformat(m["timestamp"].replace("Z", "+00:00")).astimezone(EST).date()
            if posted == day:
                return True
    return False


# ── Weekly report ─────────────────────────────────────────────────────────────

async def fetch_week_results(session: aiohttp.ClientSession, monday: date, sunday: date) -> list:
    # Paginated: a single request is capped by Supabase (1000 rows by default). Raises on failure
    # so the caller retries instead of publishing a report built from nothing.
    return await db_get_results_between(session, monday, sunday)


async def post_weekly_report(session: aiohttp.ClientSession):
    now = EST_now()
    last_monday = now.date() - timedelta(days=7)
    last_sunday = last_monday + timedelta(days=6)

    print(f"📊 Building weekly report for {last_monday} to {last_sunday}...")
    results = await fetch_week_results(session, last_monday, last_sunday)

    if not results:
        print("⚠️ No results found for this week.")
        return

    total_wins = total_losses = total_voids = 0
    daily = {}

    for row in results:
        wins = int(row.get("wins", 0))
        losses = int(row.get("losses", 0))
        voids = int(row.get("voids", 0))
        match_date = row.get("match_date")

        total_wins += wins
        total_losses += losses
        total_voids += voids

        if match_date not in daily:
            daily[match_date] = 0
        daily[match_date] += wins - losses

    week_total = total_wins - total_losses
    sign = "+" if week_total >= 0 else ""

    report = (
        f"🏓 **WEEKLY PERFORMANCE REPORT**\n"
        f"📅 {last_monday.strftime('%b %d')} — {last_sunday.strftime('%b %d, %Y')}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"✅ Wins: **{total_wins}**\n"
        f"❌ Losses: **{total_losses}**\n"
        f"💀 Voids: **{total_voids}**\n"
        f"📊 Week Total: **{sign}{week_total}**\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"**Daily Breakdown:**\n"
    )

    for day_str in sorted(daily.keys()):
        day_date = date.fromisoformat(day_str)
        day_net = daily[day_str]
        sign_d = "+" if day_net >= 0 else ""
        emoji = "🟢" if day_net > 0 else "🔴" if day_net < 0 else "⚪"
        report += f"{emoji} {day_date.strftime('%A %b %d')}: {sign_d}{day_net}\n"

    report += f"\n@everyone"

    url = f"{DISCORD_API}/channels/{RESULTS_CHANNEL_ID}/messages"
    async with session.post(url, headers=DISCORD_HEADERS, json={"content": report}) as r:
        if r.status in (200, 201):
            print(f"✅ Weekly report posted successfully.")
        else:
            text = await r.text()
            print(f"⚠️ Failed to post weekly report: {r.status} {text}")


async def fetch_month_results(session: aiohttp.ClientSession, first_day: date, last_day: date) -> list:
    # Paginated: a month holds ~4,500 rows, far above the 1000-row cap of one Supabase request.
    return await db_get_results_between(session, first_day, last_day)


async def post_monthly_report(session: aiohttp.ClientSession):
    now = EST_now()
    # Previous month
    first_day = (now.date().replace(day=1) - timedelta(days=1)).replace(day=1)
    last_day = now.date().replace(day=1) - timedelta(days=1)

    print(f"📊 Building monthly report for {first_day} to {last_day}...")
    results = await fetch_month_results(session, first_day, last_day)

    if not results:
        print("⚠️ No results found for this month.")
        return

    total_wins = total_losses = total_voids = 0
    weekly = {}

    for row in results:
        wins = int(row.get("wins", 0))
        losses = int(row.get("losses", 0))
        voids = int(row.get("voids", 0))
        match_date = date.fromisoformat(row.get("match_date"))

        total_wins += wins
        total_losses += losses
        total_voids += voids

        # Group by week starting Monday
        week_start = match_date - timedelta(days=match_date.weekday())
        week_end = week_start + timedelta(days=6)
        # Clamp to month boundaries
        week_start_clamped = max(week_start, first_day)
        week_end_clamped = min(week_end, last_day)
        week_key = week_start_clamped.isoformat()

        if week_key not in weekly:
            weekly[week_key] = {"net": 0, "start": week_start_clamped, "end": week_end_clamped}
        weekly[week_key]["net"] += wins - losses

    month_total = total_wins - total_losses
    sign = "+" if month_total >= 0 else ""

    report = (
        f"🏓 **MONTHLY PERFORMANCE REPORT**\n"
        f"📅 {first_day.strftime('%B %Y')}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"✅ Wins: **{total_wins}**\n"
        f"❌ Losses: **{total_losses}**\n"
        f"💀 Voids: **{total_voids}**\n"
        f"📊 Month Total: **{sign}{month_total}**\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"**Weekly Breakdown:**\n"
    )

    for week_key in sorted(weekly.keys()):
        w = weekly[week_key]
        net = w["net"]
        sign_w = "+" if net >= 0 else ""
        emoji = "🟢" if net > 0 else "🔴" if net < 0 else "⚪"
        start_str = w["start"].strftime("%b %d")
        end_str = w["end"].strftime("%b %d")
        report += f"{emoji} Week {start_str}-{end_str}: {sign_w}{net}\n"

    report += f"\n@everyone"

    url = f"{DISCORD_API}/channels/{RESULTS_CHANNEL_ID}/messages"
    async with session.post(url, headers=DISCORD_HEADERS, json={"content": report}) as r:
        if r.status in (200, 201):
            print(f"✅ Monthly report posted successfully.")
        else:
            text = await r.text()
            print(f"⚠️ Failed to post monthly report: {r.status} {text}")


# ── All-time tracker & yearly summary ────────────────────────────────────────

# Defaults to the admin channel (where the bot reports errors) while the system is being tested.
# Set ALLTIME_CHANNEL_ID to another channel id to move it, or to "off" to disable the tracker.
ALLTIME_CHANNEL_ID = os.environ.get("ALLTIME_CHANNEL_ID", "").strip() or ADMIN_RESULTS_CHANNEL_ID
if ALLTIME_CHANNEL_ID.lower() == "off":
    ALLTIME_CHANNEL_ID = ""
ALLTIME_TITLE = "ALL-TIME RECORD"
_bot_user_id: str = ""


async def get_bot_user_id(session: aiohttp.ClientSession) -> str:
    global _bot_user_id
    if not _bot_user_id:
        async with session.get(f"{DISCORD_API}/users/@me", headers=DISCORD_HEADERS) as r:
            if r.status != 200:
                raise RuntimeError(f"Discord /users/@me failed: {r.status}")
            _bot_user_id = (await r.json())["id"]
    return _bot_user_id


async def update_alltime_tracker(session: aiohttp.ClientSession):
    """Keep ONE message in the all-time channel up to date: edit the bot's own tracker message
    if it exists, otherwise post it. Survives restarts (the message is found by title + author)."""
    if not ALLTIME_CHANNEL_ID:
        return
    rows = await db_get_results_between(session, date(2000, 1, 1), EST_now().date())
    if not rows:
        print("⚠️ All-time tracker: results table is empty, nothing to post.")
        return
    text = build_alltime_text(rows, EST_now().strftime("%b %d, %Y %I:%M %p EST"))

    bot_id = await get_bot_user_id(session)
    url = f"{DISCORD_API}/channels/{ALLTIME_CHANNEL_ID}/messages"
    # The channel is shared with error notices, so look back through up to 300 messages
    existing = None
    before = ""
    for _ in range(3):
        page_url = f"{url}?limit=100" + (f"&before={before}" if before else "")
        async with session.get(page_url, headers=DISCORD_HEADERS) as r:
            if r.status != 200:
                raise RuntimeError(f"All-time channel read failed: {r.status}")
            messages = await r.json()
        existing = next(
            (m for m in messages if m.get("author", {}).get("id") == bot_id and ALLTIME_TITLE in m.get("content", "")),
            None,
        )
        if existing or len(messages) < 100:
            break
        before = messages[-1]["id"]
    if existing:
        async with session.patch(f"{url}/{existing['id']}", headers=DISCORD_HEADERS, json={"content": text}) as r:
            if r.status != 200:
                raise RuntimeError(f"All-time tracker edit failed: {r.status} {await r.text()}")
        print("✅ All-time tracker updated.")
    else:
        async with session.post(url, headers=DISCORD_HEADERS, json={"content": text}) as r:
            if r.status not in (200, 201):
                raise RuntimeError(f"All-time tracker post failed: {r.status} {await r.text()}")
        print("✅ All-time tracker posted.")


async def post_yearly_report(session: aiohttp.ClientSession):
    """Issued on January 1st for the previous calendar year."""
    first_day, last_day = previous_year_range(EST_now().date())
    print(f"📊 Building yearly report for {first_day} to {last_day}...")
    rows = await db_get_results_between(session, first_day, last_day)
    if not rows:
        print("⚠️ No results found for last year.")
        return
    report = build_yearly_text(rows, first_day.year)
    url = f"{DISCORD_API}/channels/{RESULTS_CHANNEL_ID}/messages"
    async with session.post(url, headers=DISCORD_HEADERS, json={"content": report}) as r:
        if r.status in (200, 201):
            print("✅ Yearly report posted successfully.")
        else:
            raise RuntimeError(f"Yearly report post failed: {r.status} {await r.text()}")


# ── Full-history backfill ────────────────────────────────────────────────────

BACKFILL = os.environ.get("BACKFILL", "").strip().lower()  # "", "dry" (report only) or "apply"
# Posts before this day (EST) are ignored: the first posts (Jan 30 - Feb 1, 2026) used another format.
# Set BACKFILL_FROM=all to read the whole channel.
_bf = os.environ.get("BACKFILL_FROM", "2026-02-02").strip().lower()
BACKFILL_FROM = None if _bf == "all" else date.fromisoformat(_bf)


def _stats_rows(picks) -> list:
    out = []
    for p in picks:
        w, l, v, _ = calculate_result(p["pick"])
        out.append({"match_date": p["match_date"], "wins": w, "losses": l, "voids": v})
    return out


async def backfill_history(session: aiohttp.ClientSession, mode: str):
    """Read the picks channel from its FIRST message, rebuild every result from the posts and
    compare with `results`. dry: report to the admin channel only. apply: insert missing rows,
    fix changed ones and delete rows that match no post (guarded), then refresh the tracker."""
    async with _reconcile_lock:
        now = EST_now()
        messages = await get_channel_messages_since(session, datetime(2000, 1, 1, tzinfo=pytz.utc), max_pages=600)
        if not messages:
            await notify_admin(session, "⚠️ Backfill: no messages read from the picks channel.")
            return
        first_ts = min(datetime.fromisoformat(m["timestamp"].replace("Z", "+00:00")) for m in messages)
        start = BACKFILL_FROM or date(2000, 1, 1)
        messages = [
            m for m in messages
            if datetime.fromisoformat(m["timestamp"].replace("Z", "+00:00")).astimezone(EST).date() >= start
        ]
        desired = results_from_messages(messages)
        existing_rows = await db_get_results_between(session, start, now.date() + timedelta(days=1))
        existing = {row["alert_key"]: row for row in existing_rows}

        new_rows, changed = [], []
        for key, row in desired.items():
            cur = existing.get(key)
            w, l, v, _ = calculate_result(row["pick"])
            if cur is None:
                new_rows.append(row)
            elif (int(cur["wins"]), int(cur["losses"]), int(cur["voids"])) != (w, l, v):
                changed.append(row)
        stale = sorted(k for k in existing if k not in desired)
        unparsed = unparsed_details(messages)

        disc_year = summarize([r for r in _stats_rows(desired.values()) if r["match_date"].startswith("2026")])
        tab_year = summarize([r for r in existing_rows if str(r["match_date"]).startswith("2026")])
        by_m_d, by_m_t = {}, {}
        for r in _stats_rows(desired.values()):
            by_m_d[r["match_date"][:7]] = by_m_d.get(r["match_date"][:7], 0) + r["wins"] - r["losses"]
        for r in existing_rows:
            k = str(r["match_date"])[:7]
            by_m_t[k] = by_m_t.get(k, 0) + int(r["wins"]) - int(r["losses"])
        months = sorted(set(by_m_d) | set(by_m_t))

        lines = [
            f"📚 **Backfill ({mode})** — {len(messages)} messages counted from {start:%b %d, %Y} "
            f"(channel's first message: {first_ts.astimezone(EST):%b %d, %Y})",
            f"**2026 from Discord:** {disc_year['wins']}W-{disc_year['losses']}L-{disc_year['voids']}V "
            f"= **{signed(disc_year['net'])}** ({disc_year['win_rate']:.1f}%)",
            f"**2026 in `results`:** {tab_year['wins']}W-{tab_year['losses']}L-{tab_year['voids']}V "
            f"= **{signed(tab_year['net'])}**",
            f"Missing in table: {len(new_rows)} · wrong result: {len(changed)} · "
            f"in table but not in Discord: {len(stale)} · unreadable result lines: {len(unparsed)} · "
            f"extra lines folded into the pick above: {sum(len(r.get('attached', [])) for r in desired.values())}",
            "", "`month    discord   table`",
        ]
        for m in months:
            d, t = by_m_d.get(m, 0), by_m_t.get(m, 0)
            lines.append(f"`{m}  {signed(d):>7}  {signed(t):>6}`" + ("" if d == t else " ⚠️"))
        await notify_admin(session, "\n".join(lines))
        if unparsed:
            try:
                guild = await get_guild_id(session)
            except Exception:
                guild = None
            await notify_admin(
                session,
                f"⚠️ **{len(unparsed)} result lines the parser could NOT read** (the count above misses them). "
                "Each: post date (click = open the post), the line, and the line before it. Next messages:",
            )
            chunk, size = [], 0
            for u in unparsed:
                label = f"[{u['date']}](<https://discord.com/channels/{guild}/{PICKS_CHANNEL_ID}/{u['message_id']}>)" if guild and u["message_id"] else f"`{u['date']}`"
                entry = f"{label} `{u['line'][:100]}`" + (f"\n↳ before: `{u['prev'][:70]}`" if u["prev"] and u["prev"] != u["line"] else "")
                if size + len(entry) > 1700 and chunk:
                    await notify_admin(session, "\n".join(chunk))
                    await asyncio.sleep(1.5)  # Discord allows ~5 messages / 5 s per channel
                    chunk, size = [], 0
                chunk.append(entry)
                size += len(entry) + 1
            if chunk:
                await notify_admin(session, "\n".join(chunk))
        if stale:
            # Same time slot (YYYYMMDD-HHMM) as a pick that exists in Discord = the same pick under
            # an older key (harmless: replaced by the new key). No match = orphan (duplicate or stray).
            slots = {k[:13] for k in desired}
            tails = {k[9:] for k in desired}  # HHMM-players: same pick on another date
            rekeyed = [k for k in stale if k[:13] in slots]
            shifted = [k for k in stale if k[:13] not in slots and k[9:] in tails]
            orphans = [k for k in stale if k[:13] not in slots and k[9:] not in tails]
            per_month: dict = {}
            for k in orphans:
                per_month[k[:6]] = per_month.get(k[:6], 0) + 1
            await notify_admin(
                session,
                f"🧹 In `results` but not in Discord: **{len(stale)}**\n"
                f"• {len(rekeyed)} same time slot as a Discord pick (same pick, older key)\n"
                f"• {len(shifted)} same pick on another date (midnight duplicate bug)\n"
                f"• {len(orphans)} match nothing (real orphans)\n"
                + "Orphans by month: " + (", ".join(f"{m[:4]}-{m[4:]}: {n}" for m, n in sorted(per_month.items())) or "none"),
            )
            if orphans:
                await notify_admin(
                    session,
                    "Real orphans (first 25, review before apply):\n"
                    + "\n".join(f"`{k}`" for k in orphans[:25]) + ("\n…" if len(orphans) > 25 else ""),
                )
        if mode != "apply":
            return

        will_delete = bool(stale) and not (len(stale) > 0.2 * max(len(existing), 1))
        await notify_admin(
            session,
            f"⏳ Backfill apply STARTED: inserting {len(new_rows)}, correcting {len(changed)}, "
            f"deleting {len(stale) if will_delete else 0}. It takes a few minutes: do NOT change Render "
            "variables until the ✅ message arrives.",
        )
        inserted = await db_insert_results_bulk(session, new_rows) if new_rows else 0
        await notify_admin(session, f"Backfill: {inserted}/{len(new_rows)} rows inserted. Correcting and deleting next…")
        corrected = update_errors = 0
        for row in changed:
            try:
                await db_update_result(session, row["alert_key"], row["pick"])
                corrected += 1
            except Exception as e:
                update_errors += 1
                print(f"⚠️ Update failed for {row['alert_key']}: {type(e).__name__}: {e}")
        deleted = delete_errors = 0
        if stale and not will_delete:
            await notify_admin(session, f"⛔ Backfill: {len(stale)} stale rows is over 20% of the table — NOT deleting. Review the list first.")
        elif stale:
            for key in stale:
                try:
                    if await db_delete_result(session, key):
                        deleted += 1
                    else:
                        delete_errors += 1
                except Exception as e:
                    delete_errors += 1
                    print(f"⚠️ Delete failed for {key}: {type(e).__name__}: {e}")
        problems = (len(new_rows) - inserted) + update_errors + delete_errors
        await notify_admin(
            session,
            f"✅ Backfill applied: {inserted} inserted, {corrected} corrected, {deleted} deleted."
            + (f" ⚠️ {problems} operations failed (see Render logs): run apply again, it only redoes what is missing."
               if problems else "")
            + (" ⚠️ Stale rows were NOT deleted (over the 20% guard): the table still has duplicates."
               if stale and not will_delete else "")
            + ("" if (problems or (stale and not will_delete)) else " Remove the BACKFILL variable in Render."),
        )
        try:
            await update_alltime_tracker(session)
        except Exception as e:
            print(f"⚠️ Tracker refresh after backfill failed: {e}")


async def safe_backfill(session: aiohttp.ClientSession, mode: str):
    try:
        await backfill_history(session, mode)
    except Exception as e:
        print(f"⚠️ Backfill failed: {type(e).__name__}: {e}")
        await notify_admin(session, f"⚠️ Backfill failed: {type(e).__name__}: {e}")


WELCOME_MESSAGE = """**Welcome to Offgrid Edge!** 🏓

Premium sports picks — Eastern European Table Tennis and more.

**Choose your membership:**
👑 **Full Access** — All channels + TT picks & DM alerts
⚡ **All Sports** — All channels, no TT picks

🔗 https://whop.com/offgrid-edge?a=crashacid

Subscribe on Whop and claim your access there. Let's get it! 🔒"""


async def send_welcome_dm(session: aiohttp.ClientSession, user_id: str):
    """Send welcome DM to a new member."""
    try:
        async with session.post(f"{DISCORD_API}/users/@me/channels",
                                headers=DISCORD_HEADERS,
                                json={"recipient_id": user_id}) as r:
            if r.status != 200:
                return
            dm = await r.json()
            dm_channel_id = dm["id"]
        async with session.post(f"{DISCORD_API}/channels/{dm_channel_id}/messages",
                                headers=DISCORD_HEADERS,
                                json={"content": WELCOME_MESSAGE}) as r:
            if r.status in (200, 201):
                print(f"👋 Welcome DM sent to user {user_id}")
            else:
                print(f"⚠️ Failed to send welcome DM: {r.status}")
    except Exception as e:
        print(f"⚠️ Welcome DM error: {e}")


async def check_new_members(session: aiohttp.ClientSession, guild_id: str, welcomed: set) -> set:
    """Check for new members and send welcome DMs to anyone not yet welcomed."""
    members = await get_guild_members(session, guild_id)
    now_utc = datetime.now(pytz.utc)

    for member in members:
        user = member.get("user", {})
        if user.get("bot"):
            continue
        user_id = user.get("id")
        if user_id in welcomed:
            continue

        # Check if member joined in the last 10 minutes
        joined_at = member.get("joined_at")
        if joined_at:
            joined_dt = datetime.fromisoformat(joined_at.replace("Z", "+00:00"))
            minutes_since_join = (now_utc - joined_dt).total_seconds() / 60
            if minutes_since_join <= 10:
                print(f"👋 New member detected: {user.get('username', user_id)}")
                await send_welcome_dm(session, user_id)
                welcomed.add(user_id)

    return welcomed


# ── BetsAPI result tracking ───────────────────────────────────────────────────

def extract_line(pick_text: str) -> float:
    """Extract the OVER/UNDER line from pick text. Default 73.5."""
    match = re.search(r'(\d+\.?\d+)', pick_text)
    if match:
        val = float(match.group(1))
        if val > 10:  # Ignore small numbers like 2.5 (spread)
            return val
    return DEFAULT_LINE


def is_split_pick(pick_text: str) -> bool:
    """Check if pick contains SPLIT."""
    return bool(re.search(r'\bSPLIT\b', pick_text, re.IGNORECASE))


def is_splitdd_pick(pick_text: str) -> bool:
    """Check if pick contains SPLITDD."""
    return bool(re.search(r'\bSPLITDD\b', pick_text, re.IGNORECASE))


def get_split_player(pick_text: str, player1: str, player2: str) -> str | None:
    """Extract which player is expected to win Set 1 from pick text."""
    match = re.search(r'SPLIT\s+(?:ONLY\s+)?if\s+(\w+)\s+wins', pick_text, re.IGNORECASE)
    if match:
        name_fragment = match.group(1).lower()
        if name_fragment in player1.lower():
            return "home"
        elif name_fragment in player2.lower():
            return "away"
    return None  # No specific player mentioned


async def betsapi_search_event(session: aiohttp.ClientSession, player1: str, player2: str, match_dt: datetime) -> dict | None:
    """Search BetsAPI using last name only for better matching."""
    if not BETSAPI_TOKEN:
        return None
    try:
        def get_last_name(name: str) -> str:
            parts = name.replace(".", "").strip().split()
            surnames = [p for p in parts if len(p) > 1]
            return surnames[0] if surnames else name

        home = get_last_name(player1)
        away = get_last_name(player2)
        time_unix = int(match_dt.timestamp())

        async def do_search(h, a):
            url = (
                f"https://api.betsapi.com/v1/events/search"
                f"?token={BETSAPI_TOKEN}"
                f"&sport_id={TT_SPORT_ID}"
                f"&home={h}"
                f"&away={a}"
                f"&time={time_unix}"
            )
            print(f"Searching BetsAPI: {h} vs {a} at {match_dt.strftime('%H:%M EST')}")
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status != 200:
                    return None
                data = await r.json()
                results = data.get("results", [])
                if results:
                    found_home = results[0].get("home", {}).get("name", "")
                    found_away = results[0].get("away", {}).get("name", "")
                    print(f"BetsAPI found: {found_home} vs {found_away}")
                    return results[0]
                return None

        result = await do_search(home, away)
        if not result:
            print(f"BetsAPI no results for {home} vs {away}")
        return result
    except Exception as e:
        print(f"BetsAPI search error: {e}")
    return None


async def betsapi_get_live_event(session: aiohttp.ClientSession, event_id: str) -> dict | None:
    """Get live event data including set-by-set scores."""
    if not BETSAPI_TOKEN:
        return None
    try:
        url = f"https://api.betsapi.com/v1/event/view?token={BETSAPI_TOKEN}&event_id={event_id}"
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status != 200:
                return None
            data = await r.json()
            results = data.get("results", [])
            return results[0] if results else None
    except Exception as e:
        print(f"BetsAPI live event error: {e}")
    return None


async def betsapi_get_score(session: aiohttp.ClientSession, event_id: str) -> dict | None:
    """Get final set-by-set scores. Returns dict with sets and totals."""
    if not BETSAPI_TOKEN:
        return None
    try:
        event = await betsapi_get_live_event(session, event_id)
        if not event:
            return None
        if event.get("time_status") != "3":
            return None  # Not finished

        scores_data = event.get("scores", {})
        if not scores_data:
            return None

        sets = {}
        for set_num, set_score in scores_data.items():
            try:
                home = int(set_score.get("home", 0))
                away = int(set_score.get("away", 0))
                sets[int(set_num)] = {"home": home, "away": away}
            except (ValueError, TypeError):
                pass

        if not sets:
            return None

        total_home = sum(s["home"] for s in sets.values())
        total_away = sum(s["away"] for s in sets.values())

        return {
            "sets": sets,
            "total_home": total_home,
            "total_away": total_away,
            "total": total_home + total_away,
            "num_sets": len(sets)
        }
    except Exception as e:
        print(f"BetsAPI score error: {e}")
    return None


async def betsapi_get_odds(session: aiohttp.ClientSession, event_id: str) -> dict | None:
    """Get Over/Under odds and line from BetsAPI."""
    if not BETSAPI_TOKEN:
        return None
    try:
        url = (
            f"https://api.b365api.com/v2/event/odds"
            f"?token={BETSAPI_TOKEN}"
            f"&event_id={event_id}"
            f"&odds_market=3"
        )
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status != 200:
                return None
            data = await r.json()
            results = data.get("results", {})
            for market_key, market_data in results.items():
                if "_3" in market_key:
                    odds_list = market_data.get("odds", [])
                    for odds_entry in odds_list:
                        handicap = odds_entry.get("handicap")
                        over_odds = odds_entry.get("home_od")
                        under_odds = odds_entry.get("away_od")
                        if handicap and over_odds:
                            return {
                                "line": float(handicap),
                                "over_odds": float(over_odds),
                                "under_odds": float(under_odds) if under_odds else None
                            }
    except Exception as e:
        print(f"BetsAPI odds error: {e}")
    return None


async def db_get_pending_results(session: aiohttp.ClientSession) -> list:
    """Get OVER/UNDER picks (no SPLIT) that started 15+ min ago with no auto result."""
    now_utc = datetime.now(pytz.utc)
    from_utc = (now_utc - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    to_utc = (now_utc - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = (
        f"{SUPABASE_URL}/rest/v1/picks"
        f"?select=*"
        f"&alert_sent=eq.true"
        f"&auto_result=is.null"
        f"&match_time=gte.{from_utc}"
        f"&match_time=lte.{to_utc}"
    )
    async with session.get(url, headers=SUPABASE_HEADERS) as r:
        if r.status != 200:
            return []
        rows = await r.json()
        # Only pure OVER/UNDER picks — no SPLIT or SPLITDD
        return [row for row in rows if not is_split_pick(row.get("pick", "")) and not is_splitdd_pick(row.get("pick", ""))]


async def db_get_pending_split_results(session: aiohttp.ClientSession) -> list:
    """Get SPLIT/SPLITDD picks that started but have no auto result yet."""
    now_utc = datetime.now(pytz.utc)
    from_utc = (now_utc - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    to_utc = (now_utc - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = (
        f"{SUPABASE_URL}/rest/v1/picks"
        f"?select=*"
        f"&alert_sent=eq.true"
        f"&auto_result=is.null"
        f"&match_time=gte.{from_utc}"
        f"&match_time=lte.{to_utc}"
    )
    async with session.get(url, headers=SUPABASE_HEADERS) as r:
        if r.status != 200:
            return []
        rows = await r.json()
        return [row for row in rows if is_split_pick(row.get("pick", "")) or is_splitdd_pick(row.get("pick", ""))]


async def db_save_auto_result(session: aiohttp.ClientSession, alert_key: str, result: str):
    url = f"{SUPABASE_URL}/rest/v1/picks?alert_key=eq.{alert_key}"
    async with session.patch(url, headers=SUPABASE_HEADERS, json={"auto_result": result}) as r:
        if r.status not in (200, 204):
            print(f"Failed to save auto result: {r.status}")


async def db_save_odds(session: aiohttp.ClientSession, alert_key: str, line: float, over_odds: float, under_odds: float):
    url = f"{SUPABASE_URL}/rest/v1/picks?alert_key=eq.{alert_key}"
    payload = {"betting_line": line, "over_odds": over_odds, "under_odds": under_odds}
    async with session.patch(url, headers=SUPABASE_HEADERS, json=payload) as r:
        if r.status not in (200, 204):
            print(f"Failed to save odds: {r.status}")


def calculate_split_result(score: dict, pick_text: str, player1: str, player2: str) -> str:
    """
    Calculate SPLIT result from set scores.
    SPLIT = Set 1 loser wins Set 2 (comeback).
    """
    sets = score.get("sets", {})
    set1 = sets.get(1)
    set2 = sets.get(2)

    if not set1 or not set2:
        return "💀"  # Incomplete data

    # Who won Set 1?
    set1_home_won = set1["home"] > set1["away"]

    # Who won Set 2?
    set2_home_won = set2["home"] > set2["away"]

    # SPLIT = different winners in Set 1 and Set 2
    if set1_home_won != set2_home_won:
        return "✅"  # Comeback happened
    else:
        return "❌"  # Same player won both


def calculate_splitdd_result(score: dict, pick_text: str, opening_line: float) -> tuple[str, str, str]:
    """
    Calculate SPLITDD result: (over_result, split_result, dd_result)
    OVER = total points vs opening line
    SPLIT = Set 1 loser wins Set 2
    DD = if match goes to Set 3, Sets 1+2 total < 70 (live line at Set 3 start)
         if no Set 3 (sweep), DD is void
    """
    sets = score.get("sets", {})
    total = score.get("total", 0)
    num_sets = score.get("num_sets", 0)

    set1 = sets.get(1)
    set2 = sets.get(2)
    set3 = sets.get(3)

    # OVER result
    is_under = bool(re.search(r'UND+ER', pick_text, re.IGNORECASE))
    if is_under:
        over_result = "✅" if total < opening_line else "❌"
    else:
        over_result = "✅" if total > opening_line else "❌"

    # SPLIT result
    if not set1 or not set2:
        return over_result, "💀", "💀"

    set1_home_won = set1["home"] > set1["away"]
    set2_home_won = set2["home"] > set2["away"]
    split_result = "✅" if set1_home_won != set2_home_won else "❌"

    # DD result
    if num_sets < 3:
        # No Set 3 — match was a sweep, DD is void
        dd_result = "💀"
    else:
        # Set 3 happened — check if Sets 1+2 total < 70
        sets_12_total = set1["home"] + set1["away"] + set2["home"] + set2["away"]
        dd_result = "✅" if sets_12_total < 70 else "❌"

    return over_result, split_result, dd_result


async def post_admin_result(session: aiohttp.ClientSession, pick: dict, score: dict, opening_line: float, result_str: str, match_dt: datetime, roi: float | None = None):
    """Post result to admin-only channel."""
    league = pick.get("league", "")
    league_str = f"{league} — " if league else ""
    total = score.get("total", 0)
    home = score.get("total_home", 0)
    away = score.get("total_away", 0)
    roi_str = f"\nROI: **{'+' if roi and roi > 0 else ''}{roi:.2f}U**" if roi is not None else ""

    # Ensure match_dt is in EST
    if match_dt.tzinfo is None:
        match_dt = EST.localize(match_dt)
    est_dt = match_dt.astimezone(EST)

    message = (
        f"📊 **RESULT: {league_str}{pick['player1']} vs {pick['player2']}**\n"
        f"Pick: **{pick.get('pick', '')}**\n"
        f"Line: {opening_line}\n"
        f"Score: {home}+{away} = **{total} pts** ({score.get('num_sets', 0)} sets)\n"
        f"Time: {est_dt.strftime('%I:%M %p EST')}\n"
        f"Result: {result_str}{roi_str}"
    )

    url = f"{DISCORD_API}/channels/{ADMIN_RESULTS_CHANNEL_ID}/messages"
    async with session.post(url, headers=DISCORD_HEADERS, json={"content": message}) as r:
        if r.status in (200, 201):
            print(f"Admin result posted: {pick['player1']} vs {pick['player2']}")
        else:
            print(f"Failed to post admin result: {r.status}")


async def edit_discord_pick_message(session: aiohttp.ClientSession, message_id: str, player1: str, player2: str, result: str):
    """Find the pick line in a Discord message and append the result emoji."""
    try:
        url = f"{DISCORD_API}/channels/{PICKS_CHANNEL_ID}/messages/{message_id}"
        async with session.get(url, headers=DISCORD_HEADERS) as r:
            if r.status != 200:
                return
            msg = await r.json()

        content = msg.get("content", "")
        lines = content.split("\n")
        updated_lines = []
        edited = False

        for line in lines:
            if player1.lower() in line.lower() and player2.lower() in line.lower():
                if not any(e in line for e in ["✅", "❌", "💀"]):
                    line = line.rstrip() + f" {result}"
                    edited = True
            updated_lines.append(line)

        if edited:
            new_content = "\n".join(updated_lines)
            async with session.patch(url, headers=DISCORD_HEADERS, json={"content": new_content}) as r:
                if r.status in (200, 204):
                    print(f"Discord message updated: {player1} vs {player2}")
                else:
                    print(f"Failed to edit Discord message: {r.status}")
    except Exception as e:
        print(f"Edit message error: {e}")


async def auto_track_results(session: aiohttp.ClientSession):
    """Track OVER/UNDER picks after match ends."""
    if not BETSAPI_TOKEN:
        return

    pending = await db_get_pending_results(session)
    if not pending:
        return

    # Process in chronological order
    pending.sort(key=lambda x: x.get("match_time", ""))
    print(f"Auto-tracking {len(pending)} OVER/UNDER results...")

    for pick in pending:
        try:
            match_dt = datetime.fromisoformat(pick["match_time"]).astimezone(EST)
            event = await betsapi_search_event(session, pick["player1"], pick["player2"], match_dt)
            if not event:
                continue

            event_id = str(event.get("id"))
            odds_data = await betsapi_get_odds(session, event_id)
            if odds_data:
                await db_save_odds(session, pick["alert_key"], odds_data["line"], odds_data["over_odds"], odds_data.get("under_odds", 0))

            score = await betsapi_get_score(session, event_id)
            if not score:
                continue

            pick_text = pick.get("pick", "")
            is_under = bool(re.search(r'UND+ER', pick_text, re.IGNORECASE))
            line = extract_line(pick_text)
            total = score["total"]

            result = "✅" if (total < line if is_under else total > line) else "❌"
            result_str = f"OVER {result}" if not is_under else f"UNDER {result}"

            roi = None
            if odds_data:
                odds = odds_data.get("under_odds") if is_under else odds_data.get("over_odds")
                if odds:
                    roi = round((float(odds) - 1), 2) if result == "✅" else -1.0

            print(f"OVER/UNDER: {pick['player1']} vs {pick['player2']}: {total} pts vs line {line} → {result}")
            await db_save_auto_result(session, pick["alert_key"], result)
            await post_admin_result(session, pick, score, line, result_str, match_dt, roi)

            discord_message_id = pick.get("discord_message_id")
            if discord_message_id:
                await edit_discord_pick_message(session, discord_message_id, pick["player1"], pick["player2"], result)

        except Exception as e:
            print(f"Auto-result error for {pick.get('player1')}: {e}")
        await asyncio.sleep(0.5)


async def auto_track_split_results(session: aiohttp.ClientSession):
    """Track SPLIT/SPLITDD picks after match ends."""
    if not BETSAPI_TOKEN:
        return

    pending = await db_get_pending_split_results(session)
    if not pending:
        return

    # Process in chronological order
    pending.sort(key=lambda x: x.get("match_time", ""))
    print(f"Auto-tracking {len(pending)} SPLIT/SPLITDD results...")

    for pick in pending:
        try:
            match_dt = datetime.fromisoformat(pick["match_time"]).astimezone(EST)
            event = await betsapi_search_event(session, pick["player1"], pick["player2"], match_dt)
            if not event:
                continue

            event_id = str(event.get("id"))
            score = await betsapi_get_score(session, event_id)
            if not score:
                continue  # Match not finished yet

            pick_text = pick.get("pick", "")
            line = extract_line(pick_text)
            odds_data = await betsapi_get_odds(session, event_id)
            if odds_data:
                await db_save_odds(session, pick["alert_key"], odds_data["line"], odds_data["over_odds"], odds_data.get("under_odds", 0))

            has_over = bool(re.search(r'\bOVER\b', pick_text, re.IGNORECASE))

            if is_splitdd_pick(pick_text):
                over_r, split_r, dd_r = calculate_splitdd_result(score, pick_text, line)
                if has_over:
                    result_str = f"OVER {over_r} + SPLIT {split_r} + DD {dd_r}"
                    auto_result = f"{over_r}{split_r}{dd_r}"
                else:
                    result_str = f"SPLIT {split_r} + DD {dd_r}"
                    auto_result = f"{split_r}{dd_r}"
            else:
                # Pure SPLIT
                split_r = calculate_split_result(score, pick_text, pick["player1"], pick["player2"])
                if has_over:
                    is_under = bool(re.search(r'UND+ER', pick_text, re.IGNORECASE))
                    total = score["total"]
                    over_r = "✅" if (total < line if is_under else total > line) else "❌"
                    result_str = f"OVER {over_r} + SPLIT {split_r}"
                    auto_result = f"{over_r}{split_r}"
                else:
                    result_str = f"SPLIT {split_r}"
                    auto_result = split_r

            print(f"SPLIT: {pick['player1']} vs {pick['player2']} → {result_str}")
            await db_save_auto_result(session, pick["alert_key"], auto_result)
            await post_admin_result(session, pick, score, line, result_str, match_dt)

            discord_message_id = pick.get("discord_message_id")
            if discord_message_id:
                await edit_discord_pick_message(session, discord_message_id, pick["player1"], pick["player2"], auto_result)

        except Exception as e:
            print(f"Split auto-result error for {pick.get('player1')}: {e}")
        await asyncio.sleep(0.5)


# ── Main loop ────────────────────────────────────────────────────────────────

async def scanner_loop():
    print("🤖 TT Bot starting...")

    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        guild_id = await get_guild_id(session)
        if guild_id is None:
            print("❌ Could not get guild ID.")
            return
        print(f"✅ Connected to guild ID: {guild_id}")

        last_cleanup_date = None
        weekly_report_sent = None
        last_reconcile = None
        backfill_task = None
        if BACKFILL in ("dry", "apply"):
            backfill_task = asyncio.create_task(safe_backfill(session, BACKFILL))
        reconcile_task = None
        report_retry_at = EST_now()
        monthly_report_sent = None
        yearly_report_sent = None
        alltime_updated = None
        welcomed_members: set = set()
        last_member_check = None
        last_result_check = None

        while True:
            try:
                now_est = EST_now()
                today = now_est.date()
                is_monday = now_est.weekday() == 0
                is_first_of_month = today.day == 1
                print(f"🔍 Scanning at {now_est.strftime('%H:%M:%S')} EST...")

                if last_cleanup_date != today:
                    await db_cleanup_old_picks(session)
                    last_cleanup_date = today

                # Results reconcile — mirrors the picks channel into `results` every 15 minutes
                # (runs in the background so alerts are never delayed)
                if (reconcile_task is None or reconcile_task.done()) and (
                    last_reconcile is None
                    or (now_est - last_reconcile).total_seconds() >= RECONCILE_INTERVAL_SECONDS
                ):
                    reconcile_task = asyncio.create_task(safe_reconcile(session))
                    last_reconcile = now_est

                # Auto-track results via BetsAPI every 5 minutes
                if BETSAPI_TOKEN and (last_result_check is None or (now_est - last_result_check).total_seconds() >= 300):
                    await auto_track_results(session)
                    await auto_track_split_results(session)
                    last_result_check = now_est

                # Check for new members every 5 minutes
                if last_member_check is None or (now_est - last_member_check).total_seconds() >= 300:
                    welcomed_members = await check_new_members(session, guild_id, welcomed_members)
                    last_member_check = now_est

                # Reports — first loop at or after 8:00am EST (not only inside minute 8:00), and
                # only if the results channel does not already hold today's report (restart-safe).
                # Results are reconciled first so the numbers include late edits. A failed attempt
                # is retried after 10 minutes.
                is_report_time = now_est.hour >= 8 and now_est >= report_retry_at

                # Monthly report — 1st of each month
                if is_first_of_month and is_report_time and monthly_report_sent != today:
                    try:
                        if not await report_already_posted(session, "MONTHLY PERFORMANCE REPORT", today):
                            await safe_reconcile(session)
                            await post_monthly_report(session)
                        monthly_report_sent = today
                    except Exception as e:
                        print(f"⚠️ Monthly report failed, retrying in 10 minutes: {e}")
                        report_retry_at = now_est + timedelta(minutes=10)

                # Yearly report — January 1st, for the previous year
                if today.month == 1 and today.day == 1 and is_report_time and yearly_report_sent != today:
                    try:
                        if not await report_already_posted(session, "YEARLY PERFORMANCE REPORT", today):
                            await safe_reconcile(session)
                            await post_yearly_report(session)
                        yearly_report_sent = today
                    except Exception as e:
                        print(f"⚠️ Yearly report failed, retrying in 10 minutes: {e}")
                        report_retry_at = now_est + timedelta(minutes=10)

                # All-time tracker — refreshed once a day after 8:00am EST (needs ALLTIME_CHANNEL_ID)
                if ALLTIME_CHANNEL_ID and is_report_time and alltime_updated != today:
                    try:
                        await update_alltime_tracker(session)
                        alltime_updated = today
                    except Exception as e:
                        print(f"⚠️ All-time tracker failed, retrying in 10 minutes: {e}")
                        report_retry_at = now_est + timedelta(minutes=10)
                        await notify_admin_once(
                            session, f"alltime:{type(e).__name__}:{str(e)[:120]}",
                            f"⚠️ All-time tracker failed ({type(e).__name__}): {str(e)[:300]}\nRetrying every 10 minutes.",
                        )

                # Weekly report — Monday (skip if the monthly report goes out instead)
                if is_monday and not is_first_of_month and is_report_time and weekly_report_sent != today:
                    try:
                        if not await report_already_posted(session, "WEEKLY PERFORMANCE REPORT", today):
                            await safe_reconcile(session)
                            await post_weekly_report(session)
                        weekly_report_sent = today
                    except Exception as e:
                        print(f"⚠️ Weekly report failed, retrying in 10 minutes: {e}")
                        report_retry_at = now_est + timedelta(minutes=10)

                await asyncio.wait_for(
                    sync_picks_from_channel(session),
                    timeout=30
                )

                pending = await db_get_pending_alerts(session)
                print(f"📋 {len(pending)} pending alerts in database.")

                await asyncio.wait_for(
                    send_alerts(session, guild_id, pending, now_est),
                    timeout=60
                )

            except asyncio.TimeoutError:
                print("⚠️ Scan cycle timed out — restarting loop.")
            except Exception as e:
                print(f"❌ Scanner error: {e}")
                await notify_admin_once(
                    session, f"scanner:{type(e).__name__}:{str(e)[:120]}",
                    f"❌ Scanner error ({type(e).__name__}): {str(e)[:300]}\n(reported once; the bot keeps retrying)",
                )

            await asyncio.sleep(CHECK_INTERVAL)


async def main():
    await scanner_loop()


asyncio.run(main())

# ── Multi-client infrastructure ───────────────────────────────────────────────
# Clients table in Supabase stores config for each external Discord server
# Schema:
# CREATE TABLE clients (
#     id SERIAL PRIMARY KEY,
#     server_name TEXT NOT NULL,
#     guild_id TEXT NOT NULL UNIQUE,
#     alert_role_id TEXT NOT NULL,
#     active BOOLEAN DEFAULT TRUE,
#     created_at TIMESTAMPTZ DEFAULT NOW()
# );

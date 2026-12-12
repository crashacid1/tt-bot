"""Pure statistics over `results` rows (no network, no env) for the all-time tracker and the
yearly summary. A row needs: match_date ('YYYY-MM-DD'), wins, losses, voids.

Net = wins - losses (1 unit per play), the same number the weekly and monthly reports use.
"""
from datetime import date, timedelta


def _i(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def summarize(rows: list) -> dict:
    """Totals, per-day nets, best/worst day and streaks. Days with no rows are ignored
    (they neither extend nor break a streak); a day netting exactly 0 breaks both."""
    wins = losses = voids = 0
    daily: dict = {}
    for row in rows:
        w, l, v = _i(row.get("wins")), _i(row.get("losses")), _i(row.get("voids"))
        wins += w
        losses += l
        voids += v
        day = str(row.get("match_date") or "")[:10]
        if not day:
            continue
        daily[day] = daily.get(day, 0) + w - l

    days = sorted(daily)
    best = max(days, key=lambda d: (daily[d], d)) if days else None
    worst = min(days, key=lambda d: (daily[d], d)) if days else None

    longest_win = longest_loss = run_win = run_loss = 0
    for d in days:
        net = daily[d]
        run_win = run_win + 1 if net > 0 else 0
        run_loss = run_loss + 1 if net < 0 else 0
        longest_win = max(longest_win, run_win)
        longest_loss = max(longest_loss, run_loss)

    decided = wins + losses
    return {
        "wins": wins,
        "losses": losses,
        "voids": voids,
        "net": wins - losses,
        "win_rate": (wins / decided * 100.0) if decided else 0.0,
        "days": len(days),
        "winning_days": sum(1 for d in days if daily[d] > 0),
        "losing_days": sum(1 for d in days if daily[d] < 0),
        "first_day": days[0] if days else None,
        "last_day": days[-1] if days else None,
        "best_day": (best, daily[best]) if best else None,
        "worst_day": (worst, daily[worst]) if worst else None,
        "longest_win_streak": longest_win,
        "longest_loss_streak": longest_loss,
        "current_streak": run_win if run_win else -run_loss,  # >0 winning days, <0 losing days
        "daily": daily,
    }


def by_year(rows: list) -> dict:
    """{year: summarize(rows of that year)} in ascending year order."""
    grouped: dict = {}
    for row in rows:
        year = str(row.get("match_date") or "")[:4]
        if year.isdigit():
            grouped.setdefault(int(year), []).append(row)
    return {y: summarize(grouped[y]) for y in sorted(grouped)}


def previous_year_range(today: date) -> tuple:
    year = today.year - 1
    return date(year, 1, 1), date(year, 12, 31)


def signed(n: int) -> str:
    return f"+{n}" if n >= 0 else str(n)


def streak_text(n: int) -> str:
    if n > 0:
        return f"{n} winning day{'s' if n != 1 else ''}"
    if n < 0:
        return f"{-n} losing day{'s' if n != -1 else ''}"
    return "none"


def pretty_day(day: str) -> str:
    d = date.fromisoformat(day)
    return d.strftime("%a %b %d, %Y")


def build_alltime_text(rows: list, updated_label: str) -> str:
    s = summarize(rows)
    years = by_year(rows)
    lines = [
        "🏆 **ALL-TIME RECORD**",
        f"📅 Since {pretty_day(s['first_day'])}" if s["first_day"] else "📅 No results yet",
        "",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"✅ Wins: **{s['wins']}**",
        f"❌ Losses: **{s['losses']}**",
        f"💀 Voids: **{s['voids']}**",
        f"📊 Net units: **{signed(s['net'])}**",
        f"🎯 Win rate: **{s['win_rate']:.1f}%**",
        "━━━━━━━━━━━━━━━━━━━━━",
        "",
        f"📆 Days tracked: **{s['days']}**  (🟢 {s['winning_days']} · 🔴 {s['losing_days']})",
    ]
    if s["best_day"]:
        lines.append(f"🔥 Best day: **{signed(s['best_day'][1])}** — {pretty_day(s['best_day'][0])}")
        lines.append(f"🧊 Worst day: **{signed(s['worst_day'][1])}** — {pretty_day(s['worst_day'][0])}")
        lines.append(f"📈 Longest winning streak: **{s['longest_win_streak']}** days")
        lines.append(f"📉 Longest losing streak: **{s['longest_loss_streak']}** days")
        lines.append(f"➡️ Current streak: **{streak_text(s['current_streak'])}**")
    if len(years) > 1:
        lines += ["", "**By year:**"]
        for y, ys in years.items():
            emoji = "🟢" if ys["net"] > 0 else "🔴" if ys["net"] < 0 else "⚪"
            lines.append(f"{emoji} {y}: {signed(ys['net'])}  ({ys['wins']}W-{ys['losses']}L, {ys['win_rate']:.1f}%)")
    lines += ["", f"_Updated {updated_label}_"]
    return "\n".join(lines)


def build_yearly_text(rows: list, year: int) -> str:
    s = summarize(rows)
    lines = [
        f"🏓 **YEARLY PERFORMANCE REPORT — {year}**",
        f"📅 {pretty_day(s['first_day'])} — {pretty_day(s['last_day'])}" if s["first_day"] else f"📅 {year}",
        "",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"✅ Wins: **{s['wins']}**",
        f"❌ Losses: **{s['losses']}**",
        f"💀 Voids: **{s['voids']}**",
        f"📊 Year Total: **{signed(s['net'])}**",
        f"🎯 Win rate: **{s['win_rate']:.1f}%**",
        "━━━━━━━━━━━━━━━━━━━━━",
        "",
        f"📆 Days tracked: **{s['days']}**  (🟢 {s['winning_days']} · 🔴 {s['losing_days']})",
    ]
    if s["best_day"]:
        lines.append(f"🔥 Best day: **{signed(s['best_day'][1])}** — {pretty_day(s['best_day'][0])}")
        lines.append(f"🧊 Worst day: **{signed(s['worst_day'][1])}** — {pretty_day(s['worst_day'][0])}")
        lines.append(f"📈 Longest winning streak: **{s['longest_win_streak']}** days")
        lines.append(f"📉 Longest losing streak: **{s['longest_loss_streak']}** days")
    lines += ["", f"Thank you for being part of Offgrid Edge in {year}. 🔒", "", "@everyone"]
    return "\n".join(lines)

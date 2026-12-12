"""Tests for tt_stats (all-time tracker and yearly summary). Run: python -m pytest -q"""
from datetime import date

from tt_stats import build_alltime_text, build_yearly_text, by_year, previous_year_range, summarize


def row(day, w, l, v=0):
    return {"match_date": day, "wins": w, "losses": l, "voids": v}


# Real daily nets of Nov 30 - Dec 6 2026 (confirmed by the owner): +14 +7 -7 +2 +2 +9 +8
WEEK = [
    row("2026-11-30", 31, 17, 1), row("2026-12-01", 20, 13, 1), row("2026-12-02", 24, 31, 3),
    row("2026-12-03", 17, 15, 0), row("2026-12-04", 12, 10, 0), row("2026-12-05", 22, 13, 2),
    row("2026-12-06", 23, 15, 1),
]


def test_totals_and_daily_nets():
    s = summarize(WEEK)
    assert [s["daily"][d] for d in sorted(s["daily"])] == [14, 7, -7, 2, 2, 9, 8]
    assert (s["wins"], s["losses"], s["voids"], s["net"]) == (149, 114, 8, 35)
    assert round(s["win_rate"], 1) == 56.7


def test_best_worst_and_streaks():
    s = summarize(WEEK)
    assert s["best_day"] == ("2026-11-30", 14)
    assert s["worst_day"] == ("2026-12-02", -7)
    assert s["longest_win_streak"] == 4          # Dec 3,4,5,6
    assert s["longest_loss_streak"] == 1
    assert s["current_streak"] == 4
    assert (s["winning_days"], s["losing_days"]) == (6, 1)


def test_zero_day_breaks_streak_and_missing_days_do_not():
    rows = [row("2026-01-01", 5, 3), row("2026-01-02", 3, 3), row("2026-01-03", 4, 1),
            row("2026-01-10", 2, 1)]  # gap Jan 4-9 has no rows: does not break the streak
    s = summarize(rows)
    assert s["longest_win_streak"] == 2          # Jan 3 + Jan 10
    assert s["current_streak"] == 2


def test_multiple_rows_same_day_are_summed():
    s = summarize([row("2026-05-01", 1, 0), row("2026-05-01", 0, 1), row("2026-05-01", 1, 0)])
    assert s["daily"] == {"2026-05-01": 1}


def test_empty_and_garbage_rows():
    s = summarize([])
    assert s["net"] == 0 and s["best_day"] is None and s["win_rate"] == 0.0
    s = summarize([{"match_date": None, "wins": None, "losses": "x"}, row("2026-02-02", 1, 0)])
    assert s["wins"] == 1 and s["days"] == 1


def test_by_year_and_previous_year_range():
    rows = [row("2026-12-31", 3, 1), row("2027-01-01", 1, 4)]
    ys = by_year(rows)
    assert list(ys) == [2026, 2027] and ys[2026]["net"] == 2 and ys[2027]["net"] == -3
    assert previous_year_range(date(2027, 1, 1)) == (date(2026, 1, 1), date(2026, 12, 31))


def test_texts_fit_discord_and_contain_numbers():
    big = [row(f"2026-{m:02d}-{d:02d}", 20, 15, 1) for m in range(1, 13) for d in range(1, 29)]
    a = build_alltime_text(big + [row("2027-01-05", 2, 5)], "Jan 06, 2027 08:15 AM EST")
    assert "ALL-TIME RECORD" in a and "By year:" in a and len(a) < 2000
    y = build_yearly_text(big, 2026)
    assert "YEARLY PERFORMANCE REPORT — 2026" in y and "Year Total: **+1680**" in y and len(y) < 2000
    assert "@everyone" in y and "@everyone" not in a


def test_alltime_text_single_year_has_no_by_year_block():
    assert "By year:" not in build_alltime_text(WEEK, "now")

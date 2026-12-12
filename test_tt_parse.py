"""Tests for tt_parse, built from real posts of #table-tennis-picks (Dec 3-4, 2026)
and from the odd lines found in Nov 2026. Run: python -m pytest -q"""
from datetime import date

from datetime import datetime

import pytz

from tt_parse import (
    calculate_result,
    has_result,
    header_date,
    header_date_or_none,
    parse_result_lines,
    resolve_match_time,
    results_from_messages,
)

EST = pytz.timezone("US/Eastern")

HEADER = (
    "{day} {md}.26  🕰️ EST\n\n"
    "(ALL ARE OVER 73.5-76.5 POINTS Unless specified UNDER 74.5-79.5)     @everyone \n"
    "DDs on the low over 🚨\nAll plays are 1 Unit\n\n"
    "✅ =Bang\n❌= Didn’t hit\n💀 = no lines\n\n"
)

THU_AM = HEADER.format(day="Thursday", md="12.03") + """1:30am Adamus K. vs Nowak J. OVER ✅

1:35am Minda M. vs Linek A. OVER❌

2:25am Solilo D. vs Linek A. OVER❌

2:55am Warpas B. vs Wisniewski B. OVER ✅

3:30am Sulava L. vs Pleskot J. OVER✅

4:30am Revay R. vs Wawrosz P. OVER ❌

5:00am Sulkowski B. vs Linek A. OVER ❌

6:00am Sulava L. vs Pleskot J. OVER ✅

7:40am Krupnik J. vs Raska M. OVER ✅

7:45am Sulkowski B. vs Zochniak J. OVER✅

8:15am Sikon M. vs Fira D. OVER ❌

8:35am Minda M. vs Zochniak J. OVER ❌

9:05am Brozek M. vs Vonasek J. OVER ❌

9:10am Adamus K. vs Nowak J. OVER ❌

10:00am Bucko D. vs Guzy K. OVER ✅

10:00am Vejvoda V. vs Klement M. OVER✅

10:55am Kadavy O. vs Flicek T. OVER ❌

11:05am Krcil T. vs Pesout P. OVER ❌

11:30am Postelt T. vs Kanera J. OVER ✅

12:00pm Vavrecka M. vs Prikasky L. OVER ✅"""

THU_PM = HEADER.format(day="Thursday", md="12.03") + """02:00pm Miroslav Sochor vs Ondrej Fiklik OVER❌

03:55pm Michal Machelski vs Jakub Skorupa OVER✅

04:00pm Pavel Fojt vs Tomas Dousa OVER✅

05:05pm Danylo Us vs Dmitriy Kim over ✅and splitDD✅

06:10pm Krzysztof Bladziak vs Arkadiusz Skupinski OVER❌

06:35pm Arkadiusz Mugowski vs Filip Kujawa OVER✅

06:40pm Jacek Zelezik vs Jakub Skorupa OVER✅

08:30pm Jiri Ruzicka vs Richard Wagner OVER❌

08:45pm Marek Tkocz vs Marian Lebek OVER❌

09:55pm Michal Machelski vs Jakub Skorupa OVER❌

11:00pm Adrian Wiecek vs Piotr Cyrnek OVER✅"""

FRI_AM = HEADER.replace("✅ =Bang\n❌= Didn’t hit\n💀 = no lines\n\n", "").format(
    day="Friday", md="12.04"
) + """10:30am Prokupek J. vs Plachy J. OVER ❌

10:30am Heczko M. vs Levicky J. OVER ❌

11:00am Vavrecka R. vs Heczko M. OVER ❌

11:10am Pawlik C. vs Oracz J. OVER ❌

11:30am Szymanski M. vs Guzy K. OVER ✅

11:45am Volny J. vs Baros K. OVER ✅

12:30pm Hasmanda R. vs Stefek M. OVER ❌"""

FRI_PM = HEADER.replace("✅ =Bang\n❌= Didn’t hit\n💀 = no lines\n\n", "").format(
    day="Friday", md="12.04"
) + """01:10pm Vladyslav Mishchenko vs Andrii Hrabskyi OVER❌

01:30pm Blazej Gola vs Krzysztof Zapala UNDER✅

02:00pm Pawel Kos vs Karol Guzy OVER❌

02:00pm Daniel Zelezny vs Jaroslav Dohnal OVER✅

02:30pm Marcel Heczko vs Jakub Levicky OVER❌

03:30pmJakub Levicky vs Samuel Byrtus OVER✅

03:30pm guzy vs Zapala over ❌

03:45pm Ivan Heuman vs Jakub Travnicek OVER❌

04:00pm Samuel Byrtus vs Marcel Heczko OVER✅

04:30pm Matej Becak vs Jakub Levicky OVER✅

05:15pm Ales Cizek vs Jakub Travnicek OVER✅

05:55pm Grzegorz Sawicki vs Robert Szymik -2.5 first set ✅

06:50pm Cezary Pawlik vs Jacek Oracz OVER✅

09:30pm Bayer vs Tuma OVER✅

11:25pm Adrian Eliasz vs Miroslaw Piecowski OVER✅"""


def msg(content, iso, bot=False):
    return {"content": content, "timestamp": iso, "author": {"bot": bot}}


# timestamps are UTC; EST = UTC-5 in December
THU_AM_MSG = msg(THU_AM, "2026-12-03T10:00:54.932000+00:00")
THU_PM_MSG = msg(THU_PM, "2026-12-03T18:31:22.166000+00:00")
FRI_AM_MSG = msg(FRI_AM, "2026-12-04T15:05:55.520000+00:00")
FRI_PM_MSG = msg(FRI_PM, "2026-12-04T17:50:17.760000+00:00")


def totals(rows):
    w = l = v = 0
    for r in rows:
        a, b, c, _ = calculate_result(r["pick"])
        w, l, v = w + a, l + b, v + c
    return w, l, v


def by_date(rows):
    out = {}
    for r in rows:
        out.setdefault(r["match_date"], []).append(r)
    return out


# ── The week of Nov 30 - Dec 6: totals must match what Discord says ───────────

def test_thursday_and_friday_totals_match_discord():
    rows = results_from_messages([THU_AM_MSG, THU_PM_MSG, FRI_AM_MSG, FRI_PM_MSG])
    days = by_date(rows.values())
    assert set(days) == {"2026-12-03", "2026-12-04"}
    assert totals(days["2026-12-03"]) == (17, 15, 0)
    assert totals(days["2026-12-04"]) == (12, 10, 0)  # real Friday is +2


def test_early_morning_picks_stay_on_the_post_date():
    """Bug 1: Thursday's 1:30am-5:00am picks were copied onto Friday."""
    rows = results_from_messages([THU_AM_MSG])
    assert all(k.startswith("20261203-") for k in rows)
    assert "20261203-0130-adamusk.vnowakj." in rows
    assert not any(k.startswith("20261204-") for k in rows)


def test_same_result_whether_message_is_read_today_or_next_day():
    """Reading is stateless: re-reading a post later cannot create new keys."""
    a = results_from_messages([THU_AM_MSG, THU_PM_MSG])
    b = results_from_messages([THU_AM_MSG, THU_PM_MSG, FRI_AM_MSG, FRI_PM_MSG])
    assert set(a) <= set(b)
    assert {k for k in b if k.startswith("20261203-")} == set(a)


def test_keys_stay_compatible_with_rows_already_in_supabase():
    """Keys taken from the real `results` table, so updates hit the old rows."""
    rows = results_from_messages([THU_AM_MSG, THU_PM_MSG, FRI_AM_MSG, FRI_PM_MSG])
    for key in (
        "20261203-0130-adamusk.vnowakj.",
        "20261203-0910-adamusk.vnowakj.",
        "20261203-0135-mindam.vlineka.",
        "20261204-1110-pawlikc.voraczj.",
        "20261204-1850-cezarypawlikvjacekoracz",
    ):
        assert key in rows, key


# ── Bug 3: no space after pm ──────────────────────────────────────────────────

def test_time_glued_to_the_name_is_read():
    rows = parse_result_lines("03:30pmJakub Levicky vs Samuel Byrtus OVER✅", date(2026, 12, 4))
    assert len(rows) == 1
    assert rows[0]["key"] == "20261204-1530-jakublevickyvsamuelbyrtus"
    assert totals(rows) == (1, 0, 0)


# ── Bug 2: result after the opponent in spread picks ─────────────────────────

def test_spread_pick_keeps_its_result():
    rows = results_from_messages([
        msg(
            HEADER.format(day="Saturday", md="12.05")
            + "03:10pm Szymik -2.5 first set vs Michalski ✅\n\n"
            + "07:30pm Szymik -2.5 first set vs Michalski ✅",
            "2026-12-05T18:38:10+00:00",
        )
    ])
    assert sorted(rows) == [
        "20261205-1510-szymikvmichalski",
        "20261205-1930-szymikvmichalski",
    ]
    assert totals(rows.values()) == (2, 0, 0)


def test_pending_spread_pick_is_not_recorded():
    assert results_from_messages([msg("03:10pm Szymik -2.5 first set vs Michalski ", "2026-12-05T18:38:10+00:00")]) == {}


# ── Odd lines found in November: recorded through the fallback, never lost ───

NOV_ODD = [
    ("Duch vs Zapala LIVE✅", (1, 0, 0)),
    ("Rudomina vs Zochniak💀", (0, 0, 1)),
    ("Danylo -2.5 set 4 now +170 ✅", (1, 0, 0)),
    ("Kolodziej K. Kapik K. OVER ✅", (1, 0, 0)),
    ("Mariusz Zwolinski vs Bartlomiej Mrugala pVER💀", (0, 0, 1)),
]


def test_odd_lines_are_recorded_and_flagged():
    for body, expected in NOV_ODD:
        rows = [r for r in parse_result_lines("1:00pm " + body, date(2026, 11, 10)) if has_result(r["pick"])]
        assert len(rows) == 1, body
        assert totals(rows) == expected, body
        assert rows[0]["generic"] is True, body
        assert all(c.isalnum() or c == "." or c == "-" for c in rows[0]["key"]), rows[0]["key"]


def test_missing_ampm_is_placed_after_the_previous_line():
    text = "08:30pm Cermak vs Bayer OVER ✅\n09:45 Hura vs Napirko over❌ and split dd❌❌❌"
    rows = parse_result_lines(text, date(2026, 11, 11))
    assert [r["match_time"].strftime("%H:%M") for r in rows] == ["20:30", "21:45"]
    assert totals(rows) == (1, 4, 0)


def test_lines_without_time_or_result_are_ignored():
    text = HEADER.format(day="Monday", md="11.02") + "Good luck everyone"
    assert parse_result_lines(text, date(2026, 11, 2)) == []


# ── Header dates ──────────────────────────────────────────────────────────────

def test_header_date_rules():
    d = date
    assert header_date("Thursday 12.03.26  🕰️ EST\n...", d(2026, 12, 3)) == d(2026, 12, 3)
    # slate posted the night before: header is one day ahead
    assert header_date("Monday 11.30.26  🕰️ EST", d(2026, 11, 29)) == d(2026, 11, 30)
    # typos seen in the channel: wrong month, wrong year -> post date
    assert header_date("Sunday 01.01.26", d(2026, 11, 1)) == d(2026, 11, 1)
    assert header_date("Monday 11.02.20", d(2026, 11, 2)) == d(2026, 11, 2)
    assert header_date("Friday 13.45.26", d(2026, 12, 4)) == d(2026, 12, 4)  # impossible date
    assert header_date("no header at all", d(2026, 12, 4)) == d(2026, 12, 4)


def test_slate_posted_the_night_before_is_dated_with_its_header():
    body = HEADER.format(day="Monday", md="11.30") + "3:30am Revay R. vs Paril O. OVER ✅"
    rows = results_from_messages([msg(body, "2026-11-30T03:30:00+00:00")])  # Sun 10:30pm EST
    assert list(rows) == ["20261130-0330-revayr.vparilo."]


# ── Other rules ───────────────────────────────────────────────────────────────

def test_bot_messages_and_empty_messages_are_ignored():
    assert results_from_messages([msg(THU_AM, "2026-12-03T10:00:00+00:00", bot=True)]) == {}
    assert results_from_messages([msg("  ", "2026-12-03T10:00:00+00:00")]) == {}


def test_since_date_skips_old_posts():
    rows = results_from_messages([THU_AM_MSG, FRI_AM_MSG], since_date=date(2026, 12, 4))
    assert set(by_date(rows.values())) == {"2026-12-04"}


def test_splitdd_line_counts_both_results():
    rows = parse_result_lines("05:05pm Danylo Us vs Dmitriy Kim over ✅and splitDD✅", date(2026, 12, 3))
    assert totals(rows) == (2, 0, 0)


# ── Slates posted the night before (alert scanner) ───────────────────────────

def est(y, m, d, hh, mm):
    return EST.localize(datetime(y, m, d, hh, mm))


def test_night_before_slate_keeps_every_line_on_the_header_day():
    """Posted Mon Dec 7 at 11pm with the header of Tue Dec 8: lines before AND after
    6am belong to Tuesday, whatever the time of the scan (the 6am cut-off bug)."""
    tuesday = date(2026, 12, 8)
    for now in (est(2026, 12, 7, 23, 30), est(2026, 12, 8, 3, 0), est(2026, 12, 8, 6, 30)):
        for hh, mm in ((0, 25), (1, 30), (5, 55), (6, 0), (7, 40), (10, 0), (21, 15)):
            got = resolve_match_time(hh, mm, tuesday, now, explicit_date=True)
            assert got == est(2026, 12, 8, hh, mm), (now, hh, mm)


def test_without_a_header_the_old_guess_only_covers_the_early_hours():
    """Documents why the header matters: with no header, a line from 6:00am on keeps
    yesterday's date, so it is never alerted."""
    monday = date(2026, 12, 7)
    now = est(2026, 12, 8, 0, 30)
    assert resolve_match_time(1, 30, monday, now) == est(2026, 12, 8, 1, 30)  # early hours: moved to today
    assert resolve_match_time(7, 40, monday, now) == est(2026, 12, 7, 7, 40)  # 6am+: stays on yesterday


def test_header_weekday_rescues_a_mistyped_date():
    d = date
    # posted Monday night, header says Tuesday but the numbers are wrong
    assert header_date_or_none("Tuesday 12.08.20  🕰️ EST", d(2026, 12, 7)) == d(2026, 12, 8)
    assert header_date_or_none("Tuesday 01.08.26", d(2026, 12, 7)) == d(2026, 12, 8)
    # weekday of the post day itself
    assert header_date_or_none("Monday 11.02.20", d(2026, 11, 2)) == d(2026, 11, 2)
    # weekday more than a day away from the post: do not guess
    assert header_date_or_none("Friday 01.01.20", d(2026, 12, 7)) is None
    assert header_date_or_none("no header", d(2026, 12, 7)) is None
    # a correct tomorrow header wins over everything
    assert header_date_or_none("Tuesday 12.08.26", d(2026, 12, 7)) == d(2026, 12, 8)


def test_unparsed_result_lines_flags_unknown_formats_but_not_legend():
    from tt_parse import unparsed_result_lines
    msg = {"author": {}, "timestamp": "2026-03-02T12:00:00+00:00",
           "content": HEADER.format(day="Monday", md="03.02") + "Adamus K. over 74.5 ❌\n1:30am Adamus K. vs Nowak J. OVER ✅\n"}
    out = unparsed_result_lines([msg])   # a result before any pick has nothing to attach to
    assert out == [("2026-03-02", "Adamus K. over 74.5 ❌")]


WRAPPED = HEADER.format(day="Monday", md="09.21") + """01:20pm Jakub Glanowski vs 
Michal Minda OVER💀

01:20 PM Artur Szoltysek vs 
Mariusz Zwolinski OVER💀

02:00pm Roman Dvorak vs Pavel Kral OVER ✅
03:10pm Adam Stanicek vs Jan Pavlik
Split ❌❌. Over ✅✅
04:00pm Tomas Bartos vs Ondrej Kral OVER
"""


def test_picks_wrapped_onto_two_lines_are_joined():
    from tt_parse import unparsed_result_lines
    rows = parse_result_lines(WRAPPED, date(2026, 9, 21))
    by_key = {r["key"]: r for r in rows}
    assert "20260921-1320-jakubglanowskivmichalminda" in by_key
    assert "20260921-1320-artur" + "szoltysekvmariuszzwolinski" in by_key
    assert has_result(by_key["20260921-1320-jakubglanowskivmichalminda"]["pick"])
    assert calculate_result(by_key["20260921-1320-jakubglanowskivmichalminda"]["pick"])[2] == 1  # void
    assert "20260921-1510-adamstanicekvjanpavlik" in by_key       # pick text on the next line
    msg_ok = {"author": {}, "timestamp": "2026-09-21T14:00:00+00:00", "content": WRAPPED}
    saved = results_from_messages([msg_ok])
    assert "20260921-1600-tomasbartosvondrejkral" not in saved   # no result yet: nothing recorded
    assert len(saved) == 4
    msg = {"author": {}, "timestamp": "2026-09-21T14:00:00+00:00", "content": WRAPPED}
    assert unparsed_result_lines([msg]) == []


def test_legend_after_a_pending_pick_is_not_swallowed():
    from tt_parse import logical_lines
    assert logical_lines("01:20pm A B vs C D OVER\n✅ =Bang\n") == ["01:20pm A B vs C D OVER", "✅ =Bang", ""]


def test_unparsed_details_gives_date_context_and_message_id():
    from tt_parse import unparsed_details
    msg = {"id": "123", "author": {}, "timestamp": "2026-07-22T15:00:00+00:00",
           "content": HEADER.format(day="Wednesday", md="07.22") + "Split ✅\n11:30am Radim Urbanec vs Michal Kratochvil OVER\n"}
    out = unparsed_details([msg])
    assert out == [{"date": "2026-07-22", "line": "Split ✅", "prev": "💀 = no lines", "message_id": "123"}]


# ── Lines from the real "unreadable" report (Feb-Sep 2026) ──────────────────────────────────

def _picks(body, day, md, post=date(2026, 3, 1)):
    text = HEADER.format(day=day, md=md) + body
    return {r["key"]: r for r in parse_result_lines(text, post)}


def _net(row):
    return calculate_result(row["pick"])[:3]


def test_extra_bet_on_its_own_line_joins_the_pick_above():
    rows = _picks("01:55pm Baron vs Gumulinski OV 2-3 UNITS✅✅✅\nSPLIT IF GUMU WINS SET 1✅\n", "Sunday", "03.01")
    assert len(rows) == 1 and _net(next(iter(rows.values()))) == (4, 0, 0)


def test_split_with_unmet_condition_is_a_void_not_a_loss():
    rows = _picks("11:15am Veijl vs Makara OVER 77.5✅\nSPLIT IF VEIGL WINS SET 1💀\n", "Tuesday", "02.17", date(2026, 2, 17))
    assert _net(next(iter(rows.values()))) == (1, 0, 1)


def test_several_extras_in_a_row_all_go_to_the_same_pick_even_across_a_blank_line():
    body = "08:45pm oracz vs Fomin -2.5 ❌\nLay ❌\n\nUnder 75.5-78.5❌\n09:00pm Aaa B. vs Ccc D. OVER✅\n"
    rows = _picks(body, "Saturday", "02.28", date(2026, 2, 28))
    first = rows["20260228-2045-oraczvfomin"] if "20260228-2045-oraczvfomin" in rows else list(rows.values())[0]
    assert _net(first) == (0, 3, 0)
    assert _net(list(rows.values())[1]) == (1, 0, 0)       # the next pick is untouched


def test_repeated_pick_does_not_count_its_extras_twice():
    body = "01:10pm A B vs C D OVER ✅\nSplit ✅\n01:10pm A B vs C D OVER ✅\nSplit ✅\n"
    rows = _picks(body, "Monday", "03.02", date(2026, 3, 2))
    assert len(rows) == 1 and _net(next(iter(rows.values()))) == (2, 0, 0)


def test_odd_time_formats():
    for line, key in [
        ("8;50am Kosowski J. Vs Artur Grela. OV ❌", "20260210-0850-"),
        ("03.00pm tuma vs Kadavy OV✅", "20260210-1500-"),
        ("1045am Jurowicz vs Smolka UNDER 75.5❌", "20260210-1045-"),
        ("•730pm Tuma vs Sychra OV ✅", "20260210-1930-"),
        ("1240pm Kowal Split ❌:and DD❌❌", "20260210-1240-"),
        ("1035am Staszczyk vs  Marchlewski 2U SPLIT if March wins first 💀", "20260210-1035-"),
    ]:
        rows = _picks(line + "\n", "Tuesday", "02.10", date(2026, 2, 10))
        assert len(rows) == 1, line
        assert next(iter(rows)).startswith(key), (line, list(rows))


def test_time_without_am_pm_follows_the_pick_above():
    rows = _picks("8:10am Benes R. vs Macurak M. OVER❌\n830 Grzegorz Adamiak vs Karol Strowski OVER ✅\n", "Tuesday", "07.28", date(2026, 7, 28))
    assert any(k.startswith("20260728-0830-") for k in rows)


def test_pick_without_a_time_takes_the_time_of_the_pick_above():
    body = "06:15pm Jaroslaw Rolak vs Dawid Kotwica OVER ❌\nLukasz Pietraszko vs Kamil Kostyk OVER ❌AND SPLITDD❌❌❌\n"
    rows = _picks(body, "Tuesday", "09.15", date(2026, 9, 15))
    keys = list(rows)
    assert all(k.startswith("20260915-1815-") for k in keys) and len(keys) == 2
    assert _net(rows[keys[1]]) == (0, 4, 0)


def test_over_after_a_blank_line_joins_its_pick():
    rows = _picks("11:30am Radim Urbaniec vs Michal Kratochvil\n\nOVER✅\n", "Wednesday", "07.22", date(2026, 7, 22))
    assert len(rows) == 1 and _net(next(iter(rows.values()))) == (1, 0, 0)


def test_dates_and_units_are_not_mistaken_for_times():
    from tt_parse import logical_lines
    for line in ["12.03.26 EST", "75.5-78.5 ✅", "2-3 UNIT SPLIT IF KOMAR WINS FIRST✅✅✅", "2U SPLIT ✅✅", "-2.5 first set ✅", "1U split ✅"]:
        assert parse_result_lines(line + "\n", date(2026, 3, 1)) == [], line


def test_pick_text_after_several_blank_lines_still_joins_the_pick():
    for gap in ("\n", "\n\n", "\n\n\n"):
        rows = _picks("11:30am Radim Urbaniec vs Michal Kratochvil" + gap + "OVER✅\n", "Wednesday", "07.22", date(2026, 7, 22))
        assert list(rows) == ["20260722-1130-radimurbaniecvmichalkratochvil"], gap
        assert _net(rows["20260722-1130-radimurbaniecvmichalkratochvil"]) == (1, 0, 0), gap


def test_pending_pick_without_result_is_not_saved():
    text = HEADER.format(day="Wednesday", md="07.22") + "11:30am Radim Urbaniec vs Michal Kratochvil\n"
    msg = {"author": {}, "timestamp": "2026-07-22T15:00:00+00:00", "content": text}
    assert results_from_messages([msg]) == {}


def test_line_without_pick_is_an_over_and_first_set_spread_is_read():
    rows = parse_result_lines("07:30pm Marian Brunner vs Andrzej Krezel❌", date(2026, 12, 8))
    assert rows[0]["pick"] == "OVER❌" and rows[0]["generic"] is False
    assert totals(rows) == (0, 1, 0)
    rows = parse_result_lines("04:20pm Robert Szymik first set -2.5 vs Jakub Michalski✅", date(2026, 12, 11))
    assert rows[0]["generic"] is False and rows[0]["key"].endswith("-robertszymikvjakubmichalski")
    assert rows[0]["pick"] == "first set -2.5✅" and totals(rows) == (1, 0, 0)
    rows = parse_result_lines("1:00pm Krupnik Sr L. vs Mandrysz F. ✅", date(2026, 11, 10))
    assert rows[0]["pick"] == "OVER✅" and totals(rows) == (1, 0, 0)
    # a bare void without a pick is still flagged for a human to look at
    assert parse_result_lines("1:00pm Rudomina vs Zochniak💀", date(2026, 11, 10))[0]["generic"] is True

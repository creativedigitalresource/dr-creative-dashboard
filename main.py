import asyncio, json, os, re, time, statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import store, basecamp as bc, everhour as eh, email_ops
from parsers import CATEGORIES, CATEGORY_TIMELINE, categorize_todo, parse_est

_cached_data: dict = {}
_sse_clients: list[asyncio.Queue] = []
_refresh_running = False

DESIGNERS = [
    {"name": "Lezly",    "bc_id": 45896266, "eh_id": 1336550,  "color": "#26a9e1", "slack_id": "U070TFVNNSK", "avatar": "/static/img/avatars/45896266.jpg"},
    {"name": "Gaby",     "bc_id": 46567979, "eh_id": 1422085,  "color": "#f6931e", "slack_id": "U07JJEF0KCY", "avatar": "/static/img/avatars/46567979.jpg"},
    {"name": "Odette",   "bc_id": 48051100, "eh_id": 1403017,  "color": "#eab308", "slack_id": "U08LAH3CA12", "avatar": "/static/img/avatars/48051100.jpg"},
    {"name": "Maria C",  "bc_id": 52471282, "eh_id": 1451054,  "color": "#14b8a6", "slack_id": "U0B7JK64NT1", "avatar": "/static/img/avatars/52471282.jpg"},
    {"name": "Melany",   "bc_id": 46905124, "eh_id": 1367774,  "color": "#ef4444", "slack_id": "U07RXRYNEMQ", "avatar": "/static/img/avatars/46905124.jpg"},
    # Added 2026-09-23. Everhour seat (1460616) wired in 2026-10-15 —
    # until then eh_id was None, so Auto Assign skipped the Everhour
    # estimate write and her logged/EST fell back to the whole task's
    # totals (other people's hours counted as hers). Avatar is a temporary
    # placeholder photo, not hers.
    {"name": "Pilar",    "bc_id": 52991964, "eh_id": 1460616,   "color": "#a855f7", "slack_id": "U0C3NT3E4UR", "avatar": "/static/img/avatars/52991964.jpg"},
]


# Former team members (Debi 2026-10-26, Dexter 2026-11-13). Removed from DESIGNERS so they
# drop out of every live view (Team Pulse, To Delegate, alerts,
# Timesheets, suggestions) — but their history isn't deleted: completed
# tasks and logged hours stay in analytics_completions, viewable from
# Analytics > Former team. Their Everhour id stays in CAPACITY_GROUPS so
# past months in the capacity charts still include their hours.
FORMER_DESIGNERS = [
    {"name": "Debi", "bc_id": 52244353, "eh_id": 1445224, "color": "#d5de23",
     "avatar": "/static/img/avatars/52244353.jpg", "left_on": "2026-10-26"},
    {"name": "Dexter", "bc_id": 44800252, "eh_id": 1327353, "color": "#7dcbed",
     "avatar": "/static/img/avatars/44800252.jpg", "left_on": "2026-11-13"},
]

# QA checklist rollout — was Gaby-only for testing; turned on for the
# whole team 2026-09-14. Sunset 2026-11-24 per Richard: off for everyone,
# templates/certificates/endpoints kept so old certificate links still work.
QA_ENABLED_BC_IDS = set()

# Richard's own todos — fetched through the same pipeline as designers for the
# My Stuff tab, but kept out of designers_out so team analytics stay clean
ME = {"name": "Richard", "bc_id": 49482127, "eh_id": 1415584, "color": "#6366f1",
      "avatar": "/static/img/avatars/49482127.jpg"}

# Logged-time-to-Everhour sync rollout — same staged pattern as
# QA_ENABLED_BC_IDS above. Confirmed working for Richard; adding Maria C
# next. Add more bc_ids here as each person's confirmed before turning it
# on for the rest of the team.
# Rolled out to the whole team 2026-10-16 (was Richard + Maria C only as a
# trial). Anyone without an eh_id still falls back to a local override.
LOGGED_SYNC_BC_IDS = {d["bc_id"] for d in DESIGNERS} | {ME["bc_id"]}

# Delegation coverage — lets a designer see the To Delegate queue, everyone's
# capacity, and Team Spotlight on their own page while Richard is out. Remove
# a bc_id here to revoke access at any time.
DELEGATE_ENABLED_BC_IDS = {46567979}  # Gaby

# Team Pulse (whole-team roster + Past Due / At Risk / Needs a Decision) on
# a designer's own page, granted on its own and with an expiry, separate
# from To Delegate. Gaby: 45.5 days from 2026-12-16 (Richard, 2026-12-16).
PULSE_ENABLED_UNTIL = {46567979: datetime(2027, 1, 30, 12, 0, tzinfo=ZoneInfo("America/New_York"))}


def _pulse_enabled(bc_id) -> bool:
    until = PULSE_ENABLED_UNTIL.get(int(bc_id))
    return bool(until) and datetime.now(until.tzinfo) < until

# My Stuff priority roster (2026-08-19, Richard-confirmed) — who a todo is
# "from" groups it for display. Keyed by Basecamp person id, not name
# strings: two different people can have near-identical names (e.g. the
# CMO named "Genesis Suarez" vs "COMGenesis Suarez," the Client Operations
# Manager who actually shows up in Richard's threads — the roster points at
# the latter's id), and matching on id sidesteps that ambiguity entirely.
# Tier 3 has two labeled sub-groups (Managers/HR and Sales) at equal
# priority, shown as separate sections in the UI. Only ever consulted for
# Richard's own todos (see is_me in _fetch_person) — never touches a
# designer's data.
PRIORITY_TIERS = [
    (1, "Shay Berman", {44588291}),
    (2, "Nate Mendenhall", {44609658}),
    (3, "Managers / HR", {
        44415656,  # Melanie Greene
        44609659,  # LeTrice Baugh
        42789152,  # Indiana Montero
        44800237,  # COMGenesis Suarez (Client Operations Manager)
        44609678,  # Candace Antezana
        43893941,  # Jose Diaz
        44800194,  # Julieta Lauria
        44609710,  # Mike Demyan
        44609671,  # Nicole Marasco
    }),
    (3, "Sales", {
        44609674,  # Brice Sullivan
        50021867,  # Anny Kautzky
    }),
    (4, "Account Management", {
        44609675,  # Brooke Winkelmann
        44800193,  # Tiffany Bretana
        45188843,  # Karinna Schultz
        46752532,  # Jackie O'Neill
        46082379,  # Lindsay Berger
        45532726,  # Marcelo Salvatore
        45196786,  # Heidi Klein
        49225846,  # Marisol Draughon
        46677379,  # Jared Uy
        51255199,  # Matteo Richard Schietromo
        52754982,  # Sydney Linthicum
        52886397,  # Jessica Morgan
        49246425,  # Daniel Hernandez Arcila
        49352347,  # Mary Joy Cabanig
        49352010,  # Alejandra Rodriguez
        51537021,  # Yinnel Gonzalez
        51537296,  # Andrea Ebiteh
        45178968,  # Maria Espitia Diaz
        44609679,  # Jacob Rosuck
        44609660,  # Taylor Stobie
    }),
]


def _priority_group_for(sender_id):
    """(tier, label) for a Basecamp person id. Anyone not in the roster —
    or a todo with no other participant at all — lands in tier 5."""
    if sender_id:
        for tier, label, ids in PRIORITY_TIERS:
            if sender_id in ids:
                return tier, label
    return 5, "Everyone Else"


def _resolve_sender(t: dict, self_id: int):
    """Who a todo is really from, walking its comments newest-first and
    skipping self_id's own comments — that's who's actually being waited
    on, whether self_id owes them a reply or vice versa. Falls back to the
    todo's creator when no one else has ever commented. Returns
    (sender_id, sender_name, sender_at, last_author_is_self); the last
    element tells the caller whether self_id already has the most recent
    word (so nothing is currently owed) or someone else does.
    """
    authors = t.get("comment_authors") or []
    last_author_is_self = bool(authors) and authors[-1].get("id") == self_id
    for c in reversed(authors):
        if c.get("id") and c["id"] != self_id:
            return c["id"], c.get("name"), c.get("at"), last_author_is_self
    creator_id, creator_name = t.get("creator_id"), t.get("creator_name")
    if creator_id and creator_id != self_id:
        return creator_id, creator_name, t.get("created_at"), last_author_is_self
    return None, None, None, last_author_is_self


WEEKLY_CAP = 32.5  # 6.5h/day × 5 days (1.5h/day reserved for misc/admin)
WORK_HOURS = 6.5
STALE_HDD_DAYS = 14  # comment-sourced HDDs older than this are abandoned, not late

# Service capacity groups (Everhour user ids). Departed members stay listed —
# they only count toward a month's denominator if they logged time in it.
CAPACITY_GROUPS = {
    "Design": [1327353, 1336550, 1422085, 1451054, 1460616],  # Dexter (left 2026-11-13, kept for past months), Lezly, Gaby, Maria C, Pilar (RJ removed 2026-10-16)
    "Multi":  [1403017],   # Odette
    "IPM":    [1367774],   # Melany
    "Email":  [1445224],   # Debi (left 2026-10-26) — kept so past months' charts keep her hours
}

# Task-title categories → service rollup for the monthly counts table
SERVICE_ROLLUP = {
    "Branding/Logo - Creation/Edits": "Design",
    "Print - Collateral/Packaging": "Design",
    "Web - Sites/Applications/UI": "Design",
    "Web - Maintenance": "Design",
    "LP - New": "Design",
    "LP - Maintenance": "Design",
    "Digital - Banner/Display Ads": "Design",
    "Multi - Photo/Video/Edits": "Multi",
    "IPM - Campaigns/Reports": "IPM",
    "SM - templates/graphics/reels": "IPM",
    "Email - Campaigns/Signatures": "Email",
    "Misc.": "Other",
    "Admin": "Other",
}

# Pipeline forecast (2026-09-10, Richard's call): categories that route
# deterministically to one specific person once assigned — used to
# forecast each person's incoming load from the still-unassigned queue,
# a forward-looking counterpart to their already-assigned weekly_est.
# Every other real category (LP-New/Maintenance, Digital-Banner, Web,
# Print, Branding) is currently a judgment call across the whole 4-person
# Design pool (Lezly/Gaby/Maria C/Pilar) with no fixed assignee — Richard
# chose NOT to force those onto one name, so they're reported as a
# separate design_pool_hours figure instead (see _compute_pipeline_forecast).
# Client-based pre-pick for To Delegate (2026-11-04, Richard): any
# Creative to-do from these Basecamp projects comes in with this designer
# already chosen, ahead of category or capacity. It's only a pre-pick —
# nothing happens in Basecamp until Richard clicks Auto Assign, and he can
# change it in the dropdown. Keyed by Basecamp project (bucket) id.
CLIENT_DESIGNER_ROUTING = {
    "35754079": 45896266,  # iTech Palm Beach -> Lezly
    "35753309": 45896266,  # DebtHelper -> Lezly
    "35756002": 46567979,  # Bagels With Deli -> Gaby
}

CATEGORY_SOLE_ASSIGNEE = {
    "Multi - Photo/Video/Edits": 48051100,     # Odette
    # Email had Debi as sole assignee; since she left (2026-10-26) Richard
    # picks each Email task himself — no automatic suggestion.
    "IPM - Campaigns/Reports": 46905124,       # Melany
    "SM - templates/graphics/reels": 46905124, # Melany
}
DESIGN_POOL_CATEGORIES = {
    "LP - New", "LP - Maintenance", "Digital - Banner/Display Ads",
    "Web - Sites/Applications/UI", "Web - Maintenance",
    "Print - Collateral/Packaging", "Branding/Logo - Creation/Edits",
    "Graphic Design", "Web - Design QA",
}

# Historical per-category EST fallback (2026-09-10, confirmed with Richard
# against real analytics_completions data — mostly the category median,
# with a few deliberate overrides where the median undersells real scope):
#   - Branding/Logo: median was 1.5h but that reflects mostly edits/revisions
#     in the sample, not real logo work, which runs ~2 revision rounds and
#     more steps — Richard set this to 15h explicitly.
#   - Web - Sites/Applications/UI: median was 3h but a real site is an
#     internal page (~5-6h) + homepage (~5-6h) — Richard set this to 12h.
#   - Web - Maintenance: median was 2.5h off a thin n=4 sample — Richard
#     corrected to 1h as the realistic typical case.
# Everything else uses the category median from real completions, which
# Richard confirmed as-is.
CATEGORY_HISTORICAL_EST_HOURS = {
    "Misc.": 2.0,
    "LP - Maintenance": 3.0,
    "Web - Sites/Applications/UI": 12.0,
    "Multi - Photo/Video/Edits": 3.0,
    "LP - New": 3.0,
    "Digital - Banner/Display Ads": 3.0,
    "Email - Campaigns/Signatures": 2.0,
    "Branding/Logo - Creation/Edits": 15.0,
    "IPM - Campaigns/Reports": 3.75,
    "SM - templates/graphics/reels": 2.0,
    "Web - Maintenance": 1.0,
    "Print - Collateral/Packaging": 6.0,
    # Added 2026-10-07 — new general/one-off design catch-all, no real
    # completions data yet to pull a median from, so starting at the same
    # 2h default as the other general-purpose categories (Misc., SM
    # templates) until enough real data exists to correct it.
    "Graphic Design": 2.0,
    # Added 2026-10-08 — pre-launch, page-by-page visual design QA across
    # a whole sitemap (distinct from "Web - Sites/Applications/UI"'s
    # technical/dev QA). Scope varies a lot by site size, so 2h is a rough
    # starting point, not a real median, until real completions correct it.
    "Web - Design QA": 2.0,
}


def _compute_pipeline_forecast(offset: int = 0) -> dict:
    """Hours sitting in the To Delegate queue, due by the end of the target
    week, grouped by where they'll land: a specific person
    (CATEGORY_SOLE_ASSIGNEE) or the shared Design pool
    (DESIGN_POOL_CATEGORIES, no fixed assignee).
    Always cumulative (no lower bound) — an overdue or this-week item
    doesn't stop being real work just because nobody delegated it yet, so
    it stays counted at offset=1 too. offset=0 (default) scopes through
    this Friday — same window currently-assigned capacity already uses,
    so the two numbers are apples-to-apples. offset=1 pushes the window to
    next Friday instead, used when this week's remaining capacity has hit
    zero and the "True Capacity" card rolls forward to next week rather
    than reporting a flat 0% — a strict next-week-only window would have
    silently dropped this week's undelegated backlog. EST comes from
    parse_est() on the title first (rare, but wins when present); real
    queue items almost never carry an EST tag pre-assignment, so this
    falls back to CATEGORY_HISTORICAL_EST_HOURS, the confirmed per-category
    average from real completions."""
    today = date.today()
    week_start = today + timedelta(days=-today.weekday() + offset * 7)
    week_end = (week_start + timedelta(days=4)).isoformat()
    by_person: dict[str, float] = {}
    pool_hours = 0.0
    for t in _cached_data.get("unassigned", []):
        due = t.get("due_on")
        if not due or due > week_end:
            continue
        cat = t.get("category")
        est = parse_est(t.get("title", "")) or CATEGORY_HISTORICAL_EST_HOURS.get(cat) or 0
        if est <= 0:
            continue
        bc_id = CATEGORY_SOLE_ASSIGNEE.get(cat)
        if bc_id:
            by_person[str(bc_id)] = round(by_person.get(str(bc_id), 0) + est, 2)
        elif cat in DESIGN_POOL_CATEGORIES:
            pool_hours += est
    return {"by_person": by_person, "design_pool_hours": round(pool_hours, 1)}


# ---------------------------------------------------------------------------
# To Delegate suggestions — designer/HDD/EST starting points for the Auto
# Assign flow. Always overridable in the UI; a manager's manual pick (an
# override, same table/pattern as category overrides) always wins over the
# computed suggestion. Confirmed with Richard 2026-09-17: capacity-first,
# not expertise-first — DELEGATION_GUIDELINES.md explicitly warns against
# "the same task types always going to the same person," so history only
# breaks ties between designers with similar room this week.
# ---------------------------------------------------------------------------

def _parse_timeline_days(timeline: str | None) -> int:
    """CATEGORY_TIMELINE stores prose ("1-2 days", "3-5 days") — the upper
    bound is the conservative suggested turnaround. Falls back to 2
    business days for a category with no timeline yet (IPM) or that isn't
    a real deliverable (Admin, Misc.)."""
    if not timeline:
        return 2
    nums = [int(n) for n in re.findall(r"\d+", timeline)]
    return max(nums) if nums else 2


def _add_business_days(start: date, days: int) -> date:
    d = start
    added = 0
    while added < days:
        d += timedelta(days=1)
        if d.weekday() < 5:  # Mon-Fri
            added += 1
    return d


def _business_days_between(start: date, end: date) -> int:
    """Business days from start to end (0 if end isn't after start) — the
    inverse of _add_business_days, used to turn a chosen HDD back into a
    day-count comparable with the suggested one for delegation learning."""
    if end <= start:
        return 0
    d, count = start, 0
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            count += 1
    return count


def _categorize_with_learning(title: str) -> str:
    """Checks corrections you've made before (exact title, then a learned
    keyword) before falling back to the static keyword list in
    parsers.categorize_todo. See store.record_category_correction/
    get_learned_category for how those get learned."""
    learned = store.get_learned_category(title)
    return learned or categorize_todo(title)


def _suggested_timeline_days(category: str) -> int:
    """The learned turnaround for this category (median of your past HDD
    corrections, once there are enough of them) beats the static
    CATEGORY_TIMELINE guess — same "learned overrides static" pattern as
    _suggest_est_hours."""
    learned = store.get_learned_category_default(category, "timeline_days", DELEGATION_LEARNING_MIN_N)
    if learned:
        return round(learned["value"])
    return _parse_timeline_days(CATEGORY_TIMELINE.get(category))


def _all_pto() -> dict:
    """Per-person OOO rows plus office-closed days, merged at read time so
    every consumer (capacity math, the delegation strip, suggestions,
    alerts) treats a closed day as OOO for everyone — designers, Richard,
    and anyone added later — without copying a row per person. Closed
    entries are tagged closed=True with their own closure_id so the UI
    can cancel the closure itself rather than a per-person row."""
    out = {k: list(v) for k, v in store.get_all_pto().items()}
    closed = store.get_office_closed()
    if not closed:
        return out
    for bc_id in [d["bc_id"] for d in DESIGNERS] + [ME["bc_id"]]:
        rows = out.setdefault(str(bc_id), [])
        have = {r["date"] for r in rows}
        for c in closed:
            if c["date"] not in have:
                rows.append({"id": None, "closure_id": c["id"], "date": c["date"],
                             "note": c["note"] or "Office closed", "closed": True})
        rows.sort(key=lambda r: r["date"])
    return out


def _is_ooo_today(bc_id, pto: dict) -> bool:
    today_str = date.today().isoformat()
    return any(p.get("date") == today_str for p in pto.get(str(bc_id), []))


def _suggest_designer_bc_id(category: str, pto: dict, designers_cache: dict,
                             history: dict, running_load: dict) -> int | None:
    """A CATEGORY_SOLE_ASSIGNEE category always goes to its one person,
    unless they're OOO today (then no suggestion — there's no backup for
    a sole-assignee category). A shared Design-pool category ranks the
    pool, minus anyone OOO today, by who has the most *adjusted* room
    this week — real remaining capacity (weekly_cap − weekly_est) minus
    running_load, hours this same _attach_unassigned_suggestions pass has
    already tentatively piled onto them — breaking ties by who has
    handled this category least recently (analytics_category_volume).
    Returns None for Admin/Misc./anything outside the formal deliverable
    categories.

    BUG FIX 2026-09-23: previously ranked every row in the queue off the
    same static capacity_pct snapshot, so every row independently
    concluded "the same person has the most room" and suggested them —
    confirmed live, Dexter had 25 suggested tasks (90+ hours) piled onto
    him in one batch, none of it real. running_load (populated by the
    caller as it works through the queue) is what fixes this: each
    person's adjusted room actually decreases as this function keeps
    picking them, so the next task naturally spills over to whoever's
    next most available, same as a human distributing work by hand would.

    The OOO check matters even beyond "don't hand work to someone who's
    out": a designer on extended leave has capacity_pct=0 (zero assigned
    work) precisely because they're out, which the capacity-first ranking
    would otherwise read as "the most available person" and suggest them
    first. Confirmed live 2026-09-17 — Lezly, on maternity leave with
    capacity_pct=0, was being suggested for every open Design-pool task."""
    if category in CATEGORY_SOLE_ASSIGNEE:
        sole = CATEGORY_SOLE_ASSIGNEE[category]
        return None if _is_ooo_today(sole, pto) else sole
    if category not in DESIGN_POOL_CATEGORIES:
        return None
    design_eh_ids = set(CAPACITY_GROUPS.get("Design", []))
    pool = [d for d in DESIGNERS if d.get("eh_id") in design_eh_ids and not _is_ooo_today(d["bc_id"], pto)]
    if not pool:
        return None

    def adjusted_remaining(bc_id) -> float:
        cached = designers_cache.get(str(bc_id), {})
        weekly_cap = cached.get("weekly_cap", WEEKLY_CAP)
        weekly_est = cached.get("weekly_est", 0)
        return (weekly_cap - weekly_est) - running_load.get(str(bc_id), 0)

    cat_history = history.get(category, {})
    pool_sorted = sorted(pool, key=lambda d: (
        -adjusted_remaining(d["bc_id"]),
        cat_history.get(str(d["bc_id"]), 0),
    ))
    return pool_sorted[0]["bc_id"]


def _add_qa_time(hours: float) -> float:
    """Every suggested EST now covers a QA pass at the end, not just the
    creative work — confirmed with Richard 2026-09-22, since QA checklists
    are now a required step: +30min for anything over 2h, +15min for 2h
    and under (the exact boundary wasn't specified; 2h itself falls in the
    smaller-pad bucket, the more conservative reading). Applied once, at
    the very end of _suggest_est_hours, regardless of which branch
    produced the base number — a title-parsed EST, a real logged-hours
    median, a learned correction default, and the static per-category
    fallback all represent "how long the creative work takes" and all
    need the same QA tail added. Deliberately NOT applied to the
    Estimate Guide's own historical medians (main.py's
    _compute_estimate_guide) — those describe what already happened and
    padding them would misrepresent real history."""
    if hours <= 0:
        return hours
    return round(hours + (0.5 if hours > 2 else 0.25), 2)


def _suggest_est_hours(category: str, title: str, designer_bc_id: int | None) -> float:
    """An EST already typed into the title wins (rare pre-assignment, but
    respected everywhere else in this app). Otherwise the suggested
    designer's own historical median for this category, once there's
    enough of their own data (ESTIMATE_GUIDE_MIN_N) — falling back to the
    company-wide median, then your learned correction default (once
    there's enough of it), then the confirmed per-category default.
    Real logged-hours medians rank above the learned-from-corrections
    value on purpose: what actually happened is a stronger signal than a
    quick guess made at delegation time, before the work even starts.
    Whatever the source, _add_qa_time pads the result before it's
    returned."""
    base = _suggest_est_hours_base(category, title, designer_bc_id)
    return _add_qa_time(base)


def _suggest_est_hours_base(category: str, title: str, designer_bc_id: int | None) -> float:
    parsed = parse_est(title)
    if parsed:
        return parsed
    if designer_bc_id:
        entry = _compute_estimate_guide(str(designer_bc_id)).get(category)
        if entry:
            if entry.get("personal_n", 0) >= ESTIMATE_GUIDE_MIN_N and entry.get("personal_median"):
                return entry["personal_median"]
            if entry.get("company_median"):
                return entry["company_median"]
    learned = store.get_learned_category_default(category, "est_hours", DELEGATION_LEARNING_MIN_N)
    if learned:
        return learned["value"]
    return CATEGORY_HISTORICAL_EST_HOURS.get(category, 0) or 0


def _attach_unassigned_suggestions(unassigned: list, overrides: dict):
    """Category (existing behavior) plus suggested_designer_bc_id/
    suggested_hdd/suggested_est, and chosen_* — the suggestion, or the
    manager's manual override when one exists (delegate_designer/
    delegate_hdd/delegate_est overrides, same store.set_override table
    and pattern as category). chosen_* is what Auto Assign actually acts
    on; suggested_* is what the UI resets to if an override is cleared.

    Builds the running-allocation state _suggest_designer_bc_id needs
    once here (designer capacity snapshot + category-history counts),
    then threads it through the whole pass so each successive suggestion
    reflects everything already tentatively assigned earlier in this same
    batch — see that function's docstring for why. A manual override
    still counts against the running total for the rest of the pass
    (it's a real decision, not a guess), which is also why this only
    accumulates AFTER computing chosen_designer_bc_id, not before."""
    today = date.today()
    pto = _all_pto()
    designers_cache = {str(d["bc_id"]): d for d in _cached_data.get("designers", [])}
    history: dict = defaultdict(lambda: defaultdict(int))
    for r in store.get_analytics_category_volume():
        history[r.get("category")][str(r["designer_bc_id"])] += r.get("task_count", 0)
    running_load: dict = defaultdict(float)

    for t in unassigned:
        ov = overrides.get(str(t["id"]), {})
        t["category"] = ov.get("category") or _categorize_with_learning(t.get("title", ""))
        t["overrides"] = list(ov.keys())

        suggested_designer = (CLIENT_DESIGNER_ROUTING.get(str(t.get("bucket_id")))
                              or _suggest_designer_bc_id(t["category"], pto, designers_cache, history, running_load))
        suggested_hdd = _add_business_days(today, _suggested_timeline_days(t["category"])).isoformat()
        suggested_est = _suggest_est_hours(t["category"], t.get("title", ""), suggested_designer)

        t["suggested_designer_bc_id"] = suggested_designer
        t["suggested_hdd"] = suggested_hdd
        t["suggested_est"] = suggested_est

        if "delegate_designer" in ov:
            t["chosen_designer_bc_id"] = int(ov["delegate_designer"]) or None  # "0" = cleared via "— pick —"
        else:
            t["chosen_designer_bc_id"] = suggested_designer
        t["chosen_hdd"] = ov.get("delegate_hdd") or suggested_hdd
        t["chosen_est"] = float(ov["delegate_est"]) if ov.get("delegate_est") else suggested_est

        if t["chosen_designer_bc_id"]:
            running_load[str(t["chosen_designer_bc_id"])] += t["chosen_est"] or 0


# QA checklist templates, one per deliverable service (mirrors CATEGORIES,
# minus Misc./Admin which aren't QA'd). Seeded into the DB once; after that
# the DB copy is authoritative and editable from the QA tab.
# DR Lead Manager (DRLM) form block — the checklist item is one line; the
# "How to" dropdown content below is served separately by /api/qa/item-help
# and matched to the item by its exact text (so editing the item's wording
# in the QA tab detaches its dropdown). Confirmed with Richard 2026-10-09:
# template starts with NO background color (designer matches it to their
# Instapage container), and the real form embed is deliberately NOT in the
# template — pasting a client-specific form ID onto another client's page
# would put the wrong form live.
QA_DRLM_ITEM = "DR Lead Manager form block matches its Instapage container (see instructions)"

QA_DRLM_CODE = """<style>
  /* ===== DESIGNER SETTINGS: edit these values only ===== */
  .dr-form-wrap {
    --box-color: transparent;       /* match the Instapage container above, e.g. #000000 */
    --box-radius: 0px 0px 0px 0px;  /* top-left, top-right, bottom-right, bottom-left. Keep the top two at 0px so it joins the heading container */
    --box-padding: 24px;            /* space between the form and the box edge */
    --box-border: none;             /* e.g. 1px solid #e5e5e5 */
    --box-border-top: none;         /* keep "none" so there's no line at the seam */
    --box-shadow: none;             /* e.g. 0 8px 24px rgba(0,0,0,.08) */
  }
  /* ===== END SETTINGS: don't edit below this line ===== */

  .dr-form-wrap {
    box-sizing: border-box; width: 100%;
    background: var(--box-color); border-radius: var(--box-radius);
    padding: var(--box-padding); border: var(--box-border);
    border-top: var(--box-border-top); box-shadow: var(--box-shadow);
    overflow: hidden;
  }
  .dr-form-wrap iframe { display: block; width: 100%; min-height: 600px; border: none; }
</style>

<div class="dr-form-wrap">
  <!-- ===== PASTE THE DR LEAD MANAGER <iframe> HERE. Not the designer's job. ===== -->
</div>
<!-- ===== PASTE THE FORM'S <script> LINE HERE. Not the designer's job. ===== -->
"""

QA_ITEM_HELP = {
    QA_DRLM_ITEM: {
        "sections": [
            {"title": "Your job", "body": "Match the box color, corners, padding, and border to the container you built in Instapage, and match its width at desktop and mobile. You only edit the values in the DESIGNER SETTINGS block."},
            {"title": "Not your job", "body": "The form code. Leave the placeholder comments in place; the DR Lead Manager <iframe> and <script> get pasted there by whoever owns the form."},
            {"title": "Placement", "body": "Keep the heading and subheading in an Instapage container. Put this HTML block directly underneath it at the same width, with no gap and no visible seam, so the two read as one piece of content."},
            {"title": "Test", "body": "Resize the window on desktop and check on mobile: the form must stay inside the box. Submit the form empty on both and confirm nothing is cut off when the error messages appear."},
        ],
        "code": QA_DRLM_CODE,
        "code_label": "Starter template",
    },
}


DEFAULT_QA_TEMPLATES = {
    "Branding/Logo - Creation/Edits": [
        "Logo is legible and scales cleanly from favicon size to billboard size",
        "Vector source provided (AI/EPS/SVG), no pixelation or artifacts",
        "Files delivered in required formats (SVG, transparent PNG, PDF/EPS as applicable)",
        "Correct color values used, matching approved brand palette / hex codes",
        "Color and single-color (black/white) versions provided if scoped",
        "Clear space and minimum size respected per brand rules",
        "Wordmark spelled correctly, correct font weight/kerning",
        "Matches approved concept/direction from client sign-off",
        "No leftover guides, artboards, or hidden layers in the source file",
    ],
    "Print - Collateral/Packaging": [
        "Correct trim size, bleed (0.125\"), and safe margins set up",
        "Colors set to CMYK, not RGB, for the print-ready file",
        "All images are 300dpi minimum at final size",
        "No spelling or grammar errors in the final copy",
        "Contact info, URLs, and QR codes verified accurate (QR tested to scan)",
        "Fonts outlined or embedded in the final print file",
        "Bleed/crop marks included in the press-ready export",
        "Matches approved layout/design from client sign-off",
        "Required legal/disclaimer text present",
    ],
    "Web - Sites/Applications/UI": [
        "Matches approved mockup/wireframe (spacing, colors, typography)",
        "Responsive check passes on desktop, tablet, and mobile breakpoints",
        "All links, buttons, and CTAs work and point to the correct destination",
        "Forms submit correctly and required-field validation works",
        "No console errors in browser dev tools",
        "Images optimized and have alt text",
        "Cross-browser check done (Chrome + Safari minimum)",
        "Favicon and meta title/description set correctly",
        "No placeholder or lorem ipsum text remaining",
    ],
    "Web - Maintenance": [
        "Requested change implemented exactly as described in the task",
        "No unrelated content or styling broken by the change (spot-check nearby pages)",
        "Change verified live on the actual URL, not just in the CMS editor",
        "Mobile view checked after the change",
        "Links/buttons touched by the change still work",
        "Cache/CDN cleared if needed so the live site reflects the update",
        "No console errors introduced",
    ],
    # Pre-launch, page-by-page visual design QA across a whole sitemap —
    # deliberately NOT a technical/dev review (that's "Web -
    # Sites/Applications/UI" above). Confirmed with Richard 2026-10-08:
    # AI-assisted first pass is a required step, not optional, and the
    # reviewer walks the real sitemap page by page rather than this
    # checklist itemizing each page separately.
    "Web - Design QA": [
        "Ran each page through Go Full Page + Claude for an initial AI visual-design audit, and reviewed those notes before the manual pass",
        "Buttons are consistent in style, sizing, and primary/secondary hierarchy across every page",
        "Spacing within and between sections is consistent — no page feels cramped or unusually loose compared to the others",
        "Every image fits its content and is consistent in style, cropping, and quality with the rest of the site",
        "Heading styles are consistent and used in the correct order on every page",
        "Brand color palette used consistently, text is legible everywhere, and one consistent accent color is used for anything clickable",
        "Layout and alignment are consistent, with equivalent content blocks following the same pattern across pages",
        "Header and footer are identical, and repeated components (cards, testimonials, forms) look the same everywhere they reappear",
        "Layout still looks intentional at mobile/tablet widths — nothing overlaps or looks unfinished",
        "Reassigned the to-do back to the Web team in Basecamp with notes on anything flagged",
    ],
    "Email - Campaigns/Signatures": [
        "Subject line and preview text match approved copy",
        "All links tested and pointing to correct, tracked URLs (UTMs if required)",
        "Personalization/merge tags render correctly on a test send",
        "Renders correctly in Gmail, Outlook, and on mobile",
        "Images have alt text and aren't broken when images are blocked by default",
        "Unsubscribe link and required compliance footer present",
        "No spelling or grammar errors in subject, preheader, or body",
        "Sender name and reply-to address correct",
        "Test email sent and reviewed before scheduling/send",
    ],
    "LP - New": [
        "Design matches the approved mockup",
        "Headline, copy, and CTAs match the approved final copy doc",
        "Form submits successfully and leads route to the correct destination",
        QA_DRLM_ITEM,
        "Thank-you page/redirect works after form submission",
        "Mobile responsive check passes",
        "Phone numbers, click-to-call, and tracking numbers are correct",
        "No broken images, and page loads at a reasonable speed",
        "Meta title/description and favicon set",
        "Tracking pixels/analytics firing correctly",
        "No placeholder text remaining",
    ],
    "LP - Maintenance": [
        "Requested edit implemented exactly as described",
        "Form still submits and routes to the right destination after the edit",
        QA_DRLM_ITEM,
        "Tracking/pixels still firing after the change",
        "Mobile view checked after the change",
        "No unrelated content broken by the edit",
        "Live URL verified post-publish, not just staging/editor",
    ],
    "Digital - Banner/Display Ads": [
        "Correct dimensions/specs for each requested ad size",
        "File size within the target platform's limits",
        "Copy matches approved final copy, no spelling errors",
        "CTA is present and legible at the smallest required size",
        "Brand logo and colors correct",
        "Required legal/disclaimer text included if applicable",
        "Static and/or animated versions delivered as scoped",
        "Correct file format for the platform (JPG/PNG/HTML5/GIF)",
        "Click-through URL verified correct",
    ],
    "Multi - Photo/Video/Edits": [
        "Final export matches requested aspect ratio/resolution/format",
        "Color correction/grading is consistent across clips or photos",
        "Audio levels balanced, no clipping or background noise issues",
        "Captions/subtitles accurate and correctly synced, if included",
        "Branding elements (logo, lower thirds, end card) correct and on-brand",
        "No visible watermarks, stray frames, or export artifacts",
        "File delivered in the requested format/codec",
        "Matches approved storyboard/direction from client sign-off",
    ],
    "IPM - Campaigns/Reports": [
        "Data pulled from the correct date range and correct source/account",
        "Numbers cross-checked against the source platform, no manual entry errors",
        "Charts/graphs labeled correctly and match the underlying data",
        "Client-facing language free of internal jargon and typos",
        "Branding/template matches the current approved report format",
        "Insights/recommendations are specific to this client's data, not generic",
        "File/link shared in the correct, accessible format",
    ],
    "SM - templates/graphics/reels": [
        "Correct dimensions/specs for the target platform (feed, story, reel)",
        "Copy/caption matches approved content, no spelling errors",
        "Branding (logo, colors, fonts) consistent with brand guidelines",
        "Hashtags/mentions correct, if included in the graphic",
        "Video/reel audio levels checked, captions accurate if included",
        "File exported in the requested format and delivered to the correct location",
    ],
}

CAPACITY_HISTORY_START = (2025, 1)
ESTIMATE_GUIDE_MIN_N = 5  # fewer samples than this = "not enough data yet"
# Lower bar than ESTIMATE_GUIDE_MIN_N on purpose: that guide has years of
# real completions behind it already; delegation-correction learning is
# starting from zero, so requiring 5 corrections before it ever kicks in
# would make it feel like it's not working for weeks. 3 still smooths out
# one-off noise without taking forever to activate.
DELEGATION_LEARNING_MIN_N = 3
CACHE_TTL = 300  # 5 minutes


_REVISION_KEYWORDS = ["round 2", "round2", " r2 ", "revision", "revisions", "re-do", "redo"]


def _week_start(d: date = None) -> str:
    d = d or date.today()
    return (d - timedelta(days=d.weekday())).isoformat()


def _is_revision(title: str, step_title: str = "") -> bool:
    t = (title + " " + step_title).lower()
    return any(k in t for k in _REVISION_KEYWORDS)


async def _fresh_task_snapshot(designer_bc_id: str, todo_id: str,
                                fallback_logged: float, fallback_est: float | None
                                ) -> tuple[float, float | None, str | None]:
    """Refetch Everhour at the moment a completion is detected, rather than
    trusting the last tracked snapshot — that snapshot is only as fresh as
    the previous refresh, and a designer can log real time (or have their
    estimate bumped) right up until they're reassigned, between refreshes.
    (Confirmed live: a completion recorded 0.0h logged / 4h EST for a task
    Everhour showed had 8h logged / a real 9h estimate by the time it was
    done.) One fetch covers logged, est, and this task's Basecamp url all
    together — this used to be two separate functions each independently
    re-fetching the exact same Everhour response, which just doubled the
    API calls (and 429 risk) for no benefit.

    Returns (logged, est, url); url is None whenever the live fetch itself
    is unavailable/fails, same fallback posture as the other two fields —
    record_completion() treats a None url as "leave whatever was already
    stored" rather than blanking one out."""
    if not eh.EH_KEY:
        return fallback_logged, fallback_est, None
    designer = next((d for d in DESIGNERS if str(d["bc_id"]) == str(designer_bc_id)), None)
    if not designer or not designer.get("eh_id"):
        return fallback_logged, fallback_est, None
    try:
        fresh = await asyncio.wait_for(eh.get_time_logged(todo_id), timeout=6.0)
        eh_uid = str(designer["eh_id"])
        fresh_logged = fresh.get("user_logged", {}).get(eh_uid)
        fresh_est = fresh.get("user_estimates", {}).get(eh_uid)
        return (
            fresh_logged if fresh_logged is not None else fallback_logged,
            fresh_est if fresh_est is not None else fallback_est,
            fresh.get("url"),
        )
    except Exception as e:
        print(f"[analytics] fresh task snapshot refetch failed for {todo_id}: {e}")
        return fallback_logged, fallback_est, None


async def _record_analytics(designers_out: list, unassigned: list, refresh_ts: float):
    today = date.today()
    week = _week_start(today)
    today_str = today.isoformat()

    # Upsert active todo state and build current ID set
    current_ids: set = set()
    for d in designers_out:
        bc_id = str(d["bc_id"])
        for t in d.get("todos", []):
            tid = str(t["id"])
            current_ids.add((tid, bc_id))
            step = t.get("designer_step") or {}
            store.upsert_todo_tracking(
                todo_id=tid,
                designer_bc_id=bc_id,
                designer_name=d["name"],
                title=t.get("title", ""),
                category=t.get("category", "Misc."),
                client_name=t.get("bucket_name", ""),
                est_hours=t.get("est"),
                logged_hours=t.get("logged", 0),
                hdd=t.get("hdd"),
                due_on=t.get("due_on"),
                had_revision=1 if _is_revision(t.get("title", ""), step.get("title", "")) else 0,
                ts=refresh_ts,
            )

    # Detect completions — tracked todos that didn't appear in this refresh
    for key, row in store.get_all_todo_tracking().items():
        if key not in current_ids:
            hdd = row.get("hdd")
            logged_hours, est_hours, task_url = await _fresh_task_snapshot(
                row["designer_bc_id"], row["todo_id"], row.get("logged_hours", 0), row.get("est_hours"))
            store.record_completion(
                todo_id=row["todo_id"],
                designer_bc_id=row["designer_bc_id"],
                designer_name=row["designer_name"],
                title=row["title"],
                category=row["category"],
                client_name=row["client_name"],
                est_hours=est_hours,
                logged_hours=logged_hours,
                hdd=hdd,
                due_on=row.get("due_on"),
                week_start=week,
                was_hdd_miss=1 if (hdd and hdd < today_str) else 0,
                had_revision=row.get("had_revision", 0),
                url=task_url,
            )
            store.delete_todo_tracking(row["todo_id"], row["designer_bc_id"])
            print(f"[analytics] completion recorded: {row['designer_name']} — {row['title'][:50]} ({logged_hours}h)")

    # Weekly snapshots and category volumes
    for d in designers_out:
        store.record_weekly_snapshot(
            designer_bc_id=str(d["bc_id"]),
            designer_name=d["name"],
            week_start=week,
            weekly_est=d.get("weekly_est", 0),
            weekly_cap=d.get("weekly_cap", WEEKLY_CAP),
            capacity_pct=d.get("capacity_pct", 0),
            active_todo_count=len(d.get("todos", [])),
        )
        counts = Counter(t.get("category", "Misc.") for t in d.get("todos", []))
        for cat, cnt in counts.items():
            store.record_category_volume(
                designer_bc_id=str(d["bc_id"]),
                designer_name=d["name"],
                week_start=week,
                category=cat,
                task_count=cnt,
            )

    _record_queue_tracking(unassigned, refresh_ts)


def _record_queue_tracking(unassigned: list, ts: float):
    """Split out from _record_analytics: unlike completion detection, this
    only ever compares `unassigned` against itself (queue entries/exits),
    never against a designer roster — so it's safe to call standalone from
    a scoped refresh (e.g. the To Delegate tab's own refresh) without the
    incomplete-roster risk completion detection has."""
    current_queue_ids = {str(t["id"]) for t in unassigned}
    for todo_id, row in store.get_all_queue_tracking().items():
        if todo_id not in current_queue_ids:
            store.record_queue_exit(todo_id, row["title"], row["client_name"],
                                    row["first_seen_at"], row["last_seen_at"])
            store.delete_queue_tracking(todo_id)
    for t in unassigned:
        store.upsert_queue_tracking(
            todo_id=str(t["id"]),
            title=t.get("title", ""),
            client_name=t.get("bucket_name", ""),
            ts=ts,
        )
    known = store.get_creative_intake_ids()
    fresh = [t for t in unassigned if str(t["id"]) not in known]
    if fresh:
        asyncio.create_task(_capture_creative_intake(fresh, ts))


# ---------------------------------------------------------------------------
# Creative intake — how many to-dos get handed to Creative per day, by
# category (Analytics > Intake, 2026-11-05). Each to-do is logged once,
# stamped with when the Creative user was first added as an assignee
# (Basecamp assignment_changed event), so the count reflects the day work
# came in, not the day someone happened to open the dashboard.
# ---------------------------------------------------------------------------

_intake_capturing: set = set()


async def _capture_creative_intake(items: list, seen_ts: float):
    for t in items:
        tid = str(t["id"])
        if tid in _intake_capturing:
            continue
        _intake_capturing.add(tid)
        try:
            ev = await bc.get_creative_assignment(tid)
            if ev:
                at, by, src = bc._ts(ev["at"]).timestamp(), ev.get("by", ""), "event"
            else:
                # Event lookup failed or shows no Creative add: fall back to
                # when the poller first saw it in the Creative queue
                at, by, src = seen_ts, "", "first_seen"
            store.add_creative_intake(tid, at, t.get("title", ""), t.get("bucket_name", ""),
                                      t.get("category") or _categorize_with_learning(t.get("title", "")),
                                      by, src, t.get("url", ""))
        except Exception as e:
            print(f"[intake] capture failed for {tid}: {type(e).__name__}: {e}")
        finally:
            _intake_capturing.discard(tid)


INTAKE_BACKFILL_MARKER = "creative_intake_backfill_v1"


async def _backfill_creative_intake():
    """One-time: every to-do the dashboard has ever tracked (completions,
    queue history, designer tracking, completed archive) gets its Basecamp
    events checked, and the ones Creative was assigned on go into
    creative_intake with their real assignment date. To-dos that went
    straight to a designer without passing through Creative are skipped."""
    if store.get_token(INTAKE_BACKFILL_MARKER) or not store.get_token("access_token"):
        return
    cands: dict = {}
    def add(tid, title, client, cat):
        tid = str(tid)
        if tid and tid not in cands:
            cands[tid] = {"title": title or "", "client": client or "", "category": cat or ""}
    for r in store.get_analytics_completions():
        add(r["todo_id"], r.get("title"), r.get("client_name"), r.get("category"))
    for r in store.get_all_todo_tracking().values():
        add(r["todo_id"], r.get("title"), r.get("client_name"), r.get("category"))
    for r in store.get_analytics_queue_time():
        add(r["todo_id"], r.get("title"), r.get("client_name"), "")
    for r in store.get_all_queue_tracking().values():
        add(r["todo_id"], r.get("title"), r.get("client_name"), "")
    with store.get_db() as c:
        for r in c.execute("SELECT todo_id, title, bucket_name, category FROM completed_todos_archive").fetchall():
            add(r["todo_id"], r["title"], r["bucket_name"], r["category"])
    known = store.get_creative_intake_ids()
    todo = [(k, v) for k, v in cands.items() if k not in known]
    print(f"[intake] backfill: checking {len(todo)} to-dos")
    sem = asyncio.Semaphore(3)
    added = failed = 0

    async def one(tid, meta):
        nonlocal added, failed
        async with sem:
            ev = await bc.get_creative_assignment(tid)
            await asyncio.sleep(0.3)
        if ev is None:
            failed += 1
            return
        if not ev:
            return
        async with sem:
            detail = await bc._get(f"/todos/{tid}.json") or {}
        if store.add_creative_intake(tid, bc._ts(ev["at"]).timestamp(), meta["title"],
                                     meta["client"] or (detail.get("bucket") or {}).get("name", ""),
                                     meta["category"] or _categorize_with_learning(meta["title"]),
                                     ev.get("by", ""), "event", detail.get("app_url", "")):
            added += 1

    try:
        await asyncio.gather(*(one(k, v) for k, v in todo))
    except Exception as e:
        print(f"[intake] backfill error: {type(e).__name__}: {e}")
        return
    print(f"[intake] backfill done: {added} added, {failed} lookups failed")
    store.set_token(INTAKE_BACKFILL_MARKER, str(time.time()))


async def _intake_poll_loop():
    """Checks the Creative queue every 15 minutes during the workday so a
    to-do assigned to Creative and delegated before anyone opens the
    dashboard still gets counted. One Basecamp call per tick."""
    await asyncio.sleep(60)
    await _backfill_creative_intake()
    while True:
        try:
            now = _est_now()
            if now.weekday() < 5 and 7 <= now.hour < 21 and store.get_token("access_token"):
                await api_unassigned_refresh()
        except Exception as e:
            print(f"[intake] poll error: {type(e).__name__}: {e}")
        await asyncio.sleep(15 * 60)


# ---------------------------------------------------------------------------
# Data refresh — runs once per manual trigger, not in a loop
# ---------------------------------------------------------------------------

async def _refresh_all():
    global _refresh_running
    if _refresh_running:
        print("[refresh] already running, skipping")
        return
    _refresh_running = True
    try:
        await _do_refresh()
    finally:
        _refresh_running = False


async def _detect_and_archive_completions(designer_bc_id, old_todos: list, new_todos: list):
    """Basecamp's assigned-todos report has no 'completed' filter and
    there's no account-wide 'things this person finished' report at all
    — so the only signal available is a todo dropping out of someone's
    open list between refreshes. Confirmed with Richard 2026-09-30: a
    completed checkbox isn't the bar here — their multi-step handoff
    workflow means a designer's action item is done the moment it's
    reassigned to the next person (reviewer/QA), not only when the whole
    todo is eventually checked off. get_designer_todos already resolves
    both direct-todo and step-based assignment before returning, so if a
    todo genuinely dropped out of new_todos, this designer's part of it
    — whichever form it took — is done. The one real exclusion is a
    trashed/deleted todo, which isn't completed work; a direct detail
    fetch tells the two apart."""
    new_ids = {str(t["id"]) for t in new_todos}
    disappeared = [t for t in old_todos if str(t["id"]) not in new_ids]
    for t in disappeared:
        bucket_id = t.get("bucket_id")
        if not bucket_id:
            continue
        try:
            detail = await asyncio.wait_for(bc.get_todo_detail(bucket_id, str(t["id"])), timeout=8.0)
        except Exception:
            continue
        if not detail:
            continue  # trashed/deleted — no real work product to archive
        store.archive_completed_todo(designer_bc_id, str(t["id"]), {
            "title": t.get("title"), "bucket_name": t.get("bucket_name"),
            "url": t.get("url"), "category": t.get("category"),
            "total_hours": t.get("total_hours"), "logged": t.get("logged"),
            "hdd": t.get("hdd"),
        })


async def _fetch_person(d: dict, overrides: dict, week_end: str) -> dict:
    """Fetch and enrich one person's assigned todos. Used for every designer
    and for Richard's My Stuff view — one pipeline, so the numbers never drift."""
    is_me = d.get("bc_id") == ME["bc_id"]
    todos = await asyncio.wait_for(bc.get_designer_todos(d["bc_id"]), timeout=60.0)
    # Fetch Everhour time for all todos concurrently (max 3 at once)
    eh_sem = asyncio.Semaphore(3)
    async def _eh(tid):
        async with eh_sem:
            try:
                return await asyncio.wait_for(eh.get_time_logged(tid), timeout=6.0)
            except Exception:
                return {"logged": 0.0, "estimate": None}
    eh_data_list = await asyncio.gather(*[_eh(t["id"]) for t in todos]) if eh.EH_KEY else [{"logged": 0.0, "estimate": None}] * len(todos)

    enriched = []
    for t, eh_data in zip(todos, eh_data_list):
        ov = overrides.get(str(t["id"]), {})
        # Step due_on is authoritative — always wins over SQLite overrides and comment-parsed HDD
        designer_step = t.get("designer_step")
        step_due = designer_step.get("due_on") if designer_step else None
        # Priority: step due_on → manual override → comment/title HDD (never the todo due_on)
        hdd    = step_due or ov.get("hdd") or t.get("hdd")
        hdd_src = "step" if step_due else ("override" if ov.get("hdd") else t.get("hdd_source"))
        # A comment deadline weeks in the past is abandoned, not late.
        # Worse, it's often not a real per-task deadline at all — a comment
        # mentioning a date is frequently a shared broadcast action item
        # (e.g. "everyone join this call on X") tagging several people, not
        # a personal HDD for this specific task. Showing it as if it were
        # a real (if overdue) HDD is actively misleading, so once it's
        # stale, treat it exactly like no HDD ever existed rather than a
        # fixable date — the designer sees "HDD needed," not an old date.
        stale_cutoff = (date.today() - timedelta(days=STALE_HDD_DAYS)).isoformat()
        hdd_stale = bool(hdd) and hdd_src == "comment" and hdd < stale_cutoff
        if hdd_stale:
            hdd = None
        pdd    = ov.get("pdd")   or t.get("pdd")
        # EST priority: manual override > Everhour estimate > comment/title-parsed
        # When Everhour's estimate is per-user, that breakdown is authoritative:
        # a designer absent from it has no estimate — never inherit the task
        # total, which may belong to another assignee (e.g. a web dev)
        eh_uid = str(d.get("eh_id") or "")
        if eh_data.get("estimate_type") == "users":
            eh_est = eh_data.get("user_estimates", {}).get(eh_uid) if eh_uid else None
        else:
            eh_est = eh_data.get("estimate")
        # Everhour outranks the local override: dashboard EST edits are
        # written into Everhour, so a local copy is only a fallback for
        # tasks Everhour doesn't know — a stale one must not shadow a
        # later correction made in Everhour itself
        if eh_est is not None:
            est = eh_est
        elif "est" in ov:
            est = float(ov["est"])
        else:
            est = t.get("est")

        # Logged: manual override > per-user Everhour logged. The per-user
        # breakdown is authoritative whenever anyone has logged time — a
        # designer absent from it logged 0, not the task total. Total is
        # the fallback only when no breakdown exists (or no eh_id).
        user_logged = eh_data.get("user_logged", {})
        if eh_uid and (user_logged or not eh_data.get("logged")):
            user_log = user_logged.get(eh_uid, 0.0)
        else:
            user_log = eh_data.get("logged", 0.0)
        logged = float(ov["logged"]) if "logged" in ov else user_log

        revs = 0
        # true_est: manual corrected estimate for capacity math only —
        # never written to Everhour, so EST-vs-actual analytics stay honest
        true_est = float(ov["true_est"]) if "true_est" in ov else None
        eff_est = true_est if true_est is not None else (est or 0)
        # Floor: an estimated task's footprint is never less than hours already logged
        total = max(eff_est, logged) if eff_est > 0 else 0
        over_by = round(max(0, logged - eff_est), 2) if eff_est > 0 else 0

        # Progress: 100% if designer's step is complete, else hours-based
        step_complete = designer_step.get("completed", False) if designer_step else False
        if step_complete:
            progress = 100
        else:
            progress = min(100, round((logged / total * 100) if total > 0 else 0))

        # has_hdd: True only when HDD comes from a real, task-specific source
        # (step due date or a manual override) — never a comment-parsed
        # guess, which is too unreliable to treat as a confirmed deadline
        has_hdd = bool(step_due or ov.get("hdd"))
        # Category: manual override > auto-detected
        category = ov.get("category") or t.get("category", "Misc.")

        # Sender / priority tier: only meaningful for Richard's own My Stuff
        # view ("who's this from"). is_me gates this completely — a
        # designer's todos never run through _resolve_sender, so their
        # data is untouched by this addition.
        sender_id = sender_name = sender_at = priority_tier = priority_label = None
        last_author_is_self = False
        if is_me:
            sender_id, sender_name, sender_at, last_author_is_self = _resolve_sender(t, d["bc_id"])
            priority_tier, priority_label = _priority_group_for(sender_id)

        # Reply Needed: manual override > auto-detected, same precedence
        # pattern as category above. The original manual-only behavior is
        # preserved exactly for designers (auto-detection only ever runs
        # when is_me, so their toggle/capacity behavior can't change).
        # For Richard: someone else holds the last word and hasn't been
        # replied to yet → default on; he can always toggle it off if the
        # guess is wrong, same as any other override.
        if "reply_needed" in ov:
            reply_needed = bool(ov["reply_needed"])
        elif is_me:
            reply_needed = bool(sender_id) and not last_author_is_self
        else:
            reply_needed = False

        enriched.append({
            **t,
            "hdd": hdd, "hdd_stale": hdd_stale,
            "pdd": pdd, "est": est, "true_est": true_est, "revs": revs,
            "total_hours": total,
            "logged": logged, "progress": progress,
            "over_by": over_by,
            "has_hdd": has_hdd,
            "category": category,
            "reply_needed": reply_needed,
            "sender_id": sender_id, "sender_name": sender_name, "sender_at": sender_at,
            "priority_tier": priority_tier, "priority_label": priority_label,
            "is_misc": t.get("is_misc", False),
            "is_complete": t.get("is_complete", False),
            "overrides": list(ov.keys()),
        })
    # Weekly est: sum tasks due within this week. A stale comment-parsed HDD
    # is already nulled out above, so it's naturally excluded here too —
    # no separate hdd_stale check needed.
    weekly_est = sum(
        max(0, t.get("total_hours", 0) - t.get("logged", 0))
        for t in enriched
        if t.get("hdd") and t["hdd"] <= week_end
        and not t.get("is_complete")
        and not t.get("is_misc")
        and not t.get("in_revisions")
        and not t.get("reply_needed"))
    capacity_pct = min(100, round(weekly_est / WEEKLY_CAP * 100))
    return {**d, "todos": enriched,
            "weekly_est": round(weekly_est, 1),
            "weekly_cap": WEEKLY_CAP,
            "capacity_pct": capacity_pct}


def _is_dr_internal(bucket_name: str) -> bool:
    bn = (bucket_name or "").lower()
    return "digital resource" in bn or "dr team" in bn


# ---------------------------------------------------------------------------
# Richard-only Slack alerts (2026-09-25): spotlight tasks with no hours
# logged by 1pm/EOD, HDD due today, past due, needs a decision. Everyone
# but Melany and Lezly works 8:45am-5pm ET; those two work 9am-6pm ET, so
# their Spotlight deadline and end-of-day check both shift later. The
# 1pm midday check is the same for everyone regardless of start time.
# ---------------------------------------------------------------------------
EST = ZoneInfo("America/New_York")


def _est_now() -> datetime:
    return datetime.now(EST)


_ALERT_SCHEDULE_LATE = {"spotlight_deadline": "09:30", "day_end": "18:00"}
_ALERT_SCHEDULE_DEFAULT = {"spotlight_deadline": "08:45", "day_end": "17:00"}
_ALERT_SCHEDULE_LATE_BC_IDS = {46905124, 45896266}  # Melany, Lezly
RICHARD_ALERT_MIDDAY = "13:00"


def _alert_schedule(bc_id: int) -> dict:
    return _ALERT_SCHEDULE_LATE if bc_id in _ALERT_SCHEDULE_LATE_BC_IDS else _ALERT_SCHEDULE_DEFAULT


def _hhmm_passed(hhmm: str, now: datetime) -> bool:
    h, m = map(int, hhmm.split(":"))
    return (now.hour, now.minute) >= (h, m)


def _effective_spotlight_todos(d: dict, todos: list, now: datetime) -> list:
    """Real Spotlight picks if the designer has set any; otherwise, once
    their spotlight deadline has passed for the day, fall back to the
    single highest-priority open task (todos are already _todo_sort_key
    order) as a stand-in. Confirmed with Richard 2026-09-25: this default
    exists purely so the alert pipeline always has something to check
    hours against — it's not a requirement that anyone actually use it."""
    real = [t for t in todos if t.get("is_spotlighted") and not t.get("is_complete")]
    if real:
        return real
    sched = _alert_schedule(d["bc_id"])
    if not _hhmm_passed(sched["spotlight_deadline"], now):
        return []
    eligible = [t for t in todos if not t.get("is_complete") and not t.get("is_misc")
                and not t.get("in_revisions") and not t.get("reply_needed")]
    return eligible[:1]


async def _logged_today_task_ids(eh_id, today: str) -> set:
    """Everhour task ids (format 'b3:<basecamp_todo_id>') with any time
    logged today, straight from the same per-user time-records call the
    Timesheets tab already uses — just narrowed to a single day."""
    if not eh_id:
        return set()
    try:
        records = await asyncio.wait_for(eh.get_user_time_records(eh_id, today, today), timeout=10.0)
    except Exception:
        return set()
    return {r["task"]["id"] for r in records if r.get("task") and (r.get("time") or 0) > 0}


async def _compute_richard_alerts(now: datetime | None = None) -> dict:
    now = now or _est_now()
    today = now.date().isoformat()
    pto = _all_pto()
    designers = _cached_data.get("designers", [])

    logged_sets = await asyncio.gather(*[
        _logged_today_task_ids(d.get("eh_id"), today) for d in designers
    ])

    spotlight_midday, spotlight_eod, hdd_today, past_due, needs_decision = [], [], [], [], []
    due_on_ooo = []
    midday_open = _hhmm_passed(RICHARD_ALERT_MIDDAY, now)
    ooo_horizon = (now.date() + timedelta(days=30)).isoformat()

    for d, logged_ids in zip(designers, logged_sets):
        # Work due on a day this person is out (or the office is closed)
        # can't get done that day — flagged ahead of time so Richard can
        # move the HDD or reassign. Checked before the OOO-today skip
        # below, since someone out today can still have work due today.
        ooo_by_date = {r["date"]: (r.get("note") or ("Office closed" if r.get("closed") else "OOO"))
                       for r in pto.get(str(d["bc_id"]), [])
                       if today <= r["date"] <= ooo_horizon}
        if ooo_by_date:
            for t in d.get("todos", []):
                if t.get("is_complete") or t.get("is_misc"):
                    continue
                if t.get("hdd") in ooo_by_date:
                    due_on_ooo.append({
                        "todo_id": str(t["id"]), "title": t.get("title"), "url": t.get("url"),
                        "bucket_name": t.get("bucket_name"), "hdd": t["hdd"],
                        "ooo_reason": ooo_by_date[t["hdd"]],
                        "designer_bc_id": d["bc_id"], "designer_name": d["name"],
                        "designer_slack_id": d.get("slack_id"),
                    })
        if _is_ooo_today(d["bc_id"], pto):
            continue
        todos = d.get("todos", [])
        sched = _alert_schedule(d["bc_id"])
        eod_open = _hhmm_passed(sched["day_end"], now)

        for t in _effective_spotlight_todos(d, todos, now):
            if f"b3:{t['id']}" in logged_ids:
                continue
            item = {
                "todo_id": str(t["id"]), "title": t.get("title"), "url": t.get("url"),
                "bucket_name": t.get("bucket_name"),
                "designer_bc_id": d["bc_id"], "designer_name": d["name"],
                "designer_slack_id": d.get("slack_id"),
            }
            if midday_open:
                spotlight_midday.append(item)
            if eod_open:
                spotlight_eod.append(item)

        for t in todos:
            if t.get("is_complete") or t.get("is_misc"):
                continue
            base = {
                "todo_id": str(t["id"]), "title": t.get("title"), "url": t.get("url"),
                "bucket_name": t.get("bucket_name"), "hdd": t.get("hdd"),
                "designer_bc_id": d["bc_id"], "designer_name": d["name"],
                "designer_slack_id": d.get("slack_id"),
            }
            reasons = []
            if t.get("reply_needed"):
                reasons.append("reply_needed")
            if t.get("hdd_stale"):
                reasons.append("hdd_stale")
            if t.get("in_revisions"):
                reasons.append("in_revisions")
            if not t.get("total_hours"):
                reasons.append("needs_est")
            if reasons:
                needs_decision.append({**base, "reason": ", ".join(reasons)})
            hdd = t.get("hdd")
            if hdd == today:
                hdd_today.append(base)
            elif hdd and hdd < today:
                past_due.append(base)

    return {
        "spotlight_midday": spotlight_midday,
        "spotlight_eod": spotlight_eod,
        "hdd_today": hdd_today,
        "past_due": past_due,
        "needs_decision": needs_decision,
        "due_on_ooo": due_on_ooo,
    }


def _todo_sort_key(t: dict):
    return (
        1 if _is_dr_internal(t.get("bucket_name", "")) else 0,
        t.get("due_on") or "9999-99-99",
        0 if t.get("has_hdd") else 1,
        t.get("hdd") or "9999-99-99",
    )


async def _do_refresh():
    today = date.today()
    week_start = (today - timedelta(days=today.weekday())).isoformat()
    week_end = (today + timedelta(days=4 - today.weekday())).isoformat()
    start_dates = store.get_all_start_dates()

    overrides = store.get_all_overrides()

    print("[refresh] fetching unassigned...")
    try:
        unassigned = await asyncio.wait_for(bc.get_unassigned_todos(), timeout=25.0)
        print(f"[refresh] unassigned: {len(unassigned)}")
    except asyncio.TimeoutError:
        print("[refresh] unassigned timed out")
        unassigned = _cached_data.get("unassigned", [])
    except Exception as e:
        print(f"[refresh] unassigned error: {type(e).__name__}: {e}")
        unassigned = _cached_data.get("unassigned", [])

    _attach_unassigned_suggestions(unassigned, overrides)

    designers_out = []
    for d in DESIGNERS:
        print(f"[refresh] fetching {d['name']}...")
        old_todos = next((p["todos"] for p in _cached_data.get("designers", [])
                           if p["bc_id"] == d["bc_id"]), [])
        try:
            person = await _fetch_person(d, overrides, week_end)
            designers_out.append(person)
            try:
                await _detect_and_archive_completions(d["bc_id"], old_todos, person["todos"])
            except Exception as e:
                print(f"[refresh] completion-archive error for {d['name']}: {type(e).__name__}: {e}")
            try:
                valid_ids = {str(t["id"]) for t in person["todos"]}
                pruned = store.prune_stale_spotlight(d["bc_id"], valid_ids)
                if pruned:
                    print(f"[refresh] pruned {pruned} stale spotlight row(s) for {d['name']}")
            except Exception as e:
                print(f"[refresh] spotlight-prune error for {d['name']}: {type(e).__name__}: {e}")
            print(f"[refresh] {d['name']}: {len(person['todos'])} todos")
        except asyncio.TimeoutError:
            print(f"[refresh] {d['name']} timed out")
            designers_out.append({**d, "todos": [], "weekly_est": 0,
                                   "weekly_cap": WEEKLY_CAP, "capacity_pct": 0})
        except Exception as e:
            print(f"[refresh] {d['name']} error: {type(e).__name__}: {e}")
            designers_out.append({**d, "todos": [], "weekly_est": 0,
                                   "weekly_cap": WEEKLY_CAP, "capacity_pct": 0})

    # Richard's own todos — same pipeline, never in designers_out
    print("[refresh] fetching Richard (My Stuff)...")
    try:
        me_out = await _fetch_person(ME, overrides, week_end)
        print(f"[refresh] Richard: {len(me_out['todos'])} todos")
        try:
            valid_ids = {str(t["id"]) for t in me_out["todos"]}
            pruned = store.prune_stale_spotlight(ME["bc_id"], valid_ids)
            if pruned:
                print(f"[refresh] pruned {pruned} stale spotlight row(s) for Richard")
        except Exception as e:
            print(f"[refresh] spotlight-prune error for Richard: {type(e).__name__}: {e}")
    except Exception as e:
        print(f"[refresh] Richard error: {type(e).__name__}: {e}")
        me_out = _cached_data.get("me") or {**ME, "todos": [], "weekly_est": 0,
                                            "weekly_cap": WEEKLY_CAP, "capacity_pct": 0}

    # Sort: client work first → due_on → has_hdd → hdd value
    for d in designers_out + [me_out]:
        d["todos"].sort(key=_todo_sort_key)
    unassigned.sort(key=lambda t: t.get("created_at") or "")

    refresh_ts = time.time()
    try:
        await _record_analytics(designers_out, unassigned, refresh_ts)
    except Exception as e:
        print(f"[analytics] error: {type(e).__name__}: {e}")

    _cached_data["unassigned"] = unassigned
    _cached_data["designers"] = designers_out
    _cached_data["me"] = me_out
    _cached_data["last_updated"] = refresh_ts
    print(f"[refresh] done — {len(unassigned)} unassigned, {len(designers_out)} designers")

    msg = f"event: update\ndata: {json.dumps({'ts': _cached_data['last_updated']})}\n\n"
    dead = []
    for q in _sse_clients:
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            dead.append(q)
    for q in dead:
        _sse_clients.remove(q)


def _cache_is_stale() -> bool:
    last = _cached_data.get("last_updated")
    return not last or (time.time() - last) > CACHE_TTL


# ---------------------------------------------------------------------------
# App lifecycle — no background loop
# ---------------------------------------------------------------------------

def _migrate_lp_drlm_qa_item():
    """One-time: seed_qa_templates never overwrites an existing DB
    template (so dashboard edits survive redeploys), so a new default item
    can't reach the live checklists that way. Swaps the earlier one-line
    container check for the DRLM form item in LP - New and adds it to LP -
    Maintenance. Marker-guarded so deleting the item later sticks."""
    marker = "qa_migration_lp_drlm_form_2026_10_09"
    if store.get_token(marker):
        return
    old = "If an HTML block (e.g. a DRLM form) replaces the Instapage form, it stays inside its container when the window is resized on desktop and on mobile"
    templates = store.get_qa_templates()
    for service, after_prefix in (("LP - New", "Form submits successfully"),
                                  ("LP - Maintenance", "Form still submits")):
        items = templates.get(service)
        if items is None or QA_DRLM_ITEM in items:
            continue
        if old in items:
            items[items.index(old)] = QA_DRLM_ITEM
        else:
            at = next((i + 1 for i, t in enumerate(items) if t.startswith(after_prefix)), len(items))
            items.insert(at, QA_DRLM_ITEM)
        store.set_qa_template(service, items)
    store.set_token(marker, "1")


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.init_db()
    store.seed_qa_templates(DEFAULT_QA_TEMPLATES)
    _migrate_lp_drlm_qa_item()
    asyncio.create_task(_intake_poll_loop())
    print("[startup] ready")
    yield


app = FastAPI(lifespan=lifespan)


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@app.get("/auth/login")
async def auth_login():
    return RedirectResponse(bc.auth_url())


@app.get("/auth/designer/{token}/login")
async def auth_designer_login(token: str):
    """A delegate-enabled designer connects their own Basecamp login, so
    what they Auto Assign shows in Basecamp as them (2026-10-19, Gaby).
    The designer token rides along as OAuth state and the callback checks
    the Basecamp account really is that designer before storing it."""
    bc_id = store.resolve_designer_token(token)
    if not bc_id or int(bc_id) not in DELEGATE_ENABLED_BC_IDS:
        return Response(status_code=403)
    return RedirectResponse(bc.auth_url(state=f"designer:{token}"))


@app.get("/auth/callback")
async def auth_callback(code: str, state: str = ""):
    if state.startswith("designer:"):
        token = state.split(":", 1)[1]
        bc_id = store.resolve_designer_token(token)
        if not bc_id or int(bc_id) not in DELEGATE_ENABLED_BC_IDS:
            return Response(status_code=403)
        result = await bc.exchange_code(code, for_bc_id=bc_id)
        if result is not True:
            import html as _h
            msg = result if isinstance(result, str) else "Couldn't connect to Basecamp. Try again."
            return HTMLResponse(f"<h2>{_h.escape(msg)}</h2><p><a href='/my/{_h.escape(token)}'>Back to your dashboard</a></p>",
                                status_code=400)
        return RedirectResponse(f"/my/{token}")
    ok = await bc.exchange_code(code)
    if not ok:
        return HTMLResponse("<h2>Auth failed. Try again.</h2>", status_code=400)
    asyncio.create_task(_refresh_all())
    return RedirectResponse("/")


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@app.get("/api/status")
async def api_status():
    token = store.get_token("access_token")
    return {
        "authenticated": bool(token),
        "last_updated": _cached_data.get("last_updated"),
        "refreshing": _refresh_running,
        "stale": _cache_is_stale(),
    }


@app.get("/api/unassigned")
async def api_unassigned():
    if _cache_is_stale() and not _refresh_running:
        asyncio.create_task(_refresh_all())
    return _cached_data.get("unassigned", [])


@app.get("/api/pipeline-forecast")
async def api_pipeline_forecast(offset: int = 0):
    """Design-pool figure for the To Delegate panel — hours due this week
    (or, with offset=1, next week) in the shared-pool categories (no fixed
    assignee), plus the by-person breakdown for reference. Per-person
    pipeline_hours is also attached directly on /api/designers, /api/me,
    /api/my/{token} (those always use the offset=0 default)."""
    return _compute_pipeline_forecast(offset)


@app.post("/api/unassigned/refresh")
async def api_unassigned_refresh():
    """Refresh just the To Delegate queue — one independent Basecamp call,
    no Everhour and no designer data involved, so it doesn't need the full
    team-wide refresh to serve this tab."""
    overrides = store.get_all_overrides()
    try:
        unassigned = await asyncio.wait_for(bc.get_unassigned_todos(), timeout=25.0)
    except asyncio.TimeoutError:
        return {"ok": False, "error": "timeout"}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    _attach_unassigned_suggestions(unassigned, overrides)
    unassigned.sort(key=lambda t: t.get("created_at") or "")

    _cached_data["unassigned"] = unassigned
    _record_queue_tracking(unassigned, time.time())
    return {"ok": True}


@app.put("/api/unassigned/{todo_id}/delegation")
async def api_set_delegation_choice(todo_id: str, request: Request):
    """Manual override of the suggested designer/HDD/EST for one To
    Delegate row — same store.set_override table/pattern as category.
    Pass null for any field to clear that override back to the computed
    suggestion. Updates the live cache in place so the UI reflects it
    immediately, without waiting on a full refresh."""
    body = await request.json()
    todo = next((t for t in _cached_data.get("unassigned", []) if str(t["id"]) == str(todo_id)), None)
    if not todo:
        return Response(status_code=404)

    if "designer_bc_id" in body:
        val = body["designer_bc_id"]
        if val:
            store.set_override(todo_id, "delegate_designer", str(val))
            todo["chosen_designer_bc_id"] = int(val)
        elif val == 0:
            # "— pick —": explicitly nobody (stored as "0"), so the row
            # stays cleared instead of snapping back to the suggestion.
            store.set_override(todo_id, "delegate_designer", "0")
            todo["chosen_designer_bc_id"] = None
        else:
            store.delete_override(todo_id, "delegate_designer")
            todo["chosen_designer_bc_id"] = todo.get("suggested_designer_bc_id")
    if "hdd" in body:
        val = body["hdd"]
        if val:
            store.set_override(todo_id, "delegate_hdd", str(val))
            todo["chosen_hdd"] = val
        else:
            store.delete_override(todo_id, "delegate_hdd")
            todo["chosen_hdd"] = todo.get("suggested_hdd")
    if "est" in body:
        val = body["est"]
        if val:
            store.set_override(todo_id, "delegate_est", str(val))
            todo["chosen_est"] = float(val)
        else:
            store.delete_override(todo_id, "delegate_est")
            todo["chosen_est"] = todo.get("suggested_est")

    return {"ok": True, "chosen_designer_bc_id": todo.get("chosen_designer_bc_id"),
            "chosen_hdd": todo.get("chosen_hdd"), "chosen_est": todo.get("chosen_est")}


@app.post("/api/unassigned/{todo_id}/auto-assign")
async def api_auto_assign(todo_id: str, as_token: str = ""):
    """as_token = a delegate-enabled designer's page token. If they've
    connected their own Basecamp login, every Basecamp call in this Auto
    Assign (assignment, step, comment) runs as them; if not, it runs as
    the main account like before. No silent fallback once connected — if
    their login can't do it (e.g. no access to that project) it fails
    with a clear message rather than posting under someone else's name."""
    if not as_token:
        return await _auto_assign_impl(todo_id)
    bc_id = store.resolve_designer_token(as_token)
    if not bc_id or int(bc_id) not in DELEGATE_ENABLED_BC_IDS:
        return Response(status_code=403)
    if not bc.has_user_login(bc_id):
        return await _auto_assign_impl(todo_id)
    with bc.acting_as(bc_id):
        res = await _auto_assign_impl(todo_id, poster_bc_id=int(bc_id))
    if isinstance(res, dict) and res.get("ok") is False and "Basecamp" in (res.get("error") or ""):
        name = next((d["name"] for d in DESIGNERS if str(d["bc_id"]) == str(bc_id)), "your")
        res["error"] += (f" This ran with {name}'s own Basecamp login — check that "
                         f"{name} has access to this client's Basecamp project.")
    return res


async def _auto_assign_impl(todo_id: str, poster_bc_id: int | None = None):
    """Delegates a To Delegate row in one action: assigns the parent to-do
    to the designer and moves its due_on to today (the day it's picked up
    — not the real deadline, which lives on the step below), creates a
    Basecamp step with the chosen HDD and assignee, sets the Everhour
    estimate, and posts a heads-up comment with a real @mention.
    Confirmed live 2026-09-21 after Richard caught two gaps in the first
    version: the to-do itself was never assigned (only the step was), and
    the comment's "@Name" was plain text, not a real mention — Basecamp
    actually notify-pings someone only via a <bc-attachment sgid="..."> in
    the rich text, built here from bc.get_person()."""
    todo = next((t for t in _cached_data.get("unassigned", []) if str(t["id"]) == str(todo_id)), None)
    if not todo:
        return {"ok": False, "error": "Task not found in the To Delegate queue — try refreshing."}

    designer_bc_id = todo.get("chosen_designer_bc_id")
    hdd = todo.get("chosen_hdd")
    est = todo.get("chosen_est")
    if not designer_bc_id:
        return {"ok": False, "error": "Pick a designer before Auto Assign."}
    if not hdd:
        return {"ok": False, "error": "Pick a due date before Auto Assign."}
    designer = next((d for d in DESIGNERS if d["bc_id"] == int(designer_bc_id)), None)
    if not designer:
        return {"ok": False, "error": "Unknown designer."}

    # Learning signal, logged here (the moment the values are committed to)
    # regardless of whether the Basecamp/Everhour calls below succeed —
    # what Richard chose is real either way. See store.record_delegation_correction.
    category = todo.get("category") or "Misc."
    if est is not None:
        store.record_delegation_correction(todo_id, category, "est_hours", todo.get("suggested_est"), float(est))
    suggested_hdd = todo.get("suggested_hdd")
    suggested_days = _business_days_between(date.today(), date.fromisoformat(suggested_hdd)) if suggested_hdd else None
    chosen_days = _business_days_between(date.today(), date.fromisoformat(hdd))
    store.record_delegation_correction(todo_id, category, "timeline_days", suggested_days, float(chosen_days))

    assigned = await bc.assign_todo(
        todo["bucket_id"], todo_id, [int(designer_bc_id)], due_on=date.today().isoformat()
    )
    if not assigned:
        return {"ok": False, "error": "Couldn't assign the to-do in Basecamp. Try again."}

    step = await bc.create_step(
        todo["bucket_id"], todo_id, todo.get("category") or "Design",
        due_on=hdd, assignee_ids=[int(designer_bc_id)],
    )
    if not step:
        return {"ok": False, "error": "Couldn't create the step in Basecamp. Try again."}

    # Everhour estimate is best-effort (the Basecamp assignment above already
    # happened), but a failure is reported back so Richard isn't left
    # assuming it saved — confirmed with him 2026-10-16 after Pilar's
    # estimates silently never reached Everhour.
    estimate_warning = None
    if est:
        eh_id = designer.get("eh_id")
        reason = None
        for attempt in range(3):  # Everhour rate-limits under load — same retry pattern used elsewhere
            wrote, reason = await eh.set_user_estimate_detailed(todo_id, eh_id, float(est))
            if wrote or not eh_id or (reason and "not assignable" in reason) or (reason and "isn't in Everhour" in reason):
                break
            await asyncio.sleep(1.5 * (attempt + 1))
        if not wrote:
            print(f"[auto-assign] Everhour estimate write failed for todo {todo_id}: {reason}")
            estimate_warning = (f"Assigned to {designer['name']}, but the {float(est):g}h estimate "
                                f"didn't save to Everhour: {reason}")

    import html
    person = await bc.get_person(int(designer_bc_id))
    sgid = (person or {}).get("attachable_sgid")
    # Falls back to plain text only if the person fetch fails for some
    # reason — every real designer has an sgid, this isn't the normal path.
    mention = f'<bc-attachment sgid="{html.escape(sgid)}"></bc-attachment>' if sgid \
        else f"@{html.escape(designer['name'])}"
    # HDD/EST as separate bold lines below the message rather than buried
    # mid-sentence. Plain bold, no highlight (Richard, 2026-11-17).
    hdd_date = date.fromisoformat(hdd)
    hdd_fmt = f"{hdd_date.month}/{hdd_date.day:02d}"
    est_fmt = f"{float(est):g}" if est else "0"
    # A delegate assigning to herself, posting under her own login, says so
    # instead of "Hey <herself>" (Richard, 2026-12-16).
    if poster_bc_id is not None and poster_bc_id == int(designer_bc_id):
        opener = "Hey team, taking this one myself."
    else:
        opener = (f"Hey {mention}! Sending this one your way. "
                  f"Please let me know if you have any questions before or during the project. Thank you!")
    comment = (
        f"<div>{opener}"
        f"<br><br>"
        f'<strong>HDD: {html.escape(hdd_fmt)}</strong><br>'
        f'<strong>EST: {html.escape(est_fmt)}hrs</strong></div>'
    )
    await bc.post_comment(todo["bucket_id"], todo_id, comment)

    # It's assigned now — out of the queue, and its delegation scratch
    # overrides (not the category override, which is still meaningful)
    # are no longer needed.
    _cached_data["unassigned"] = [t for t in _cached_data.get("unassigned", []) if str(t["id"]) != str(todo_id)]
    store.delete_override(todo_id, "delegate_designer")
    store.delete_override(todo_id, "delegate_hdd")
    store.delete_override(todo_id, "delegate_est")

    # BUG FIX 2026-09-24: without this, the designer's cached todo list
    # (what /api/designers serves, what the capacity strip reads) has no
    # idea this task exists until the next full background refresh —
    # confirmed live, a designer's capacity bar didn't reflect a task
    # assigned minutes earlier. Append a minimal but correctly-shaped
    # entry now so the very next /api/designers fetch already reflects it.
    for cached_designer in _cached_data.get("designers", []):
        if cached_designer.get("bc_id") == int(designer_bc_id):
            cached_designer.setdefault("todos", []).append({
                "id": todo_id, "title": todo.get("title", ""),
                "bucket_name": todo.get("bucket_name", ""), "category": todo.get("category"),
                "hdd": hdd, "due_on": date.today().isoformat(),
                "total_hours": float(est) if est else 0, "logged": 0,
                "is_complete": False, "in_revisions": False, "url": todo.get("url", ""),
            })
            break

    return {"ok": True, "warning": estimate_warning}


@app.get("/api/designers")
async def api_designers():
    designers = _cached_data.get("designers", [])
    pto_map = _all_pto()
    pipeline = _compute_pipeline_forecast()
    for d in designers:
        # Attach PTO so client can calculate real capacity
        d["pto"] = pto_map.get(str(d["bc_id"]), [])
        # Personal dashboard link — lets the manager view (capacity strip
        # avatar, etc.) jump straight to a designer's own /my/{token} page.
        d["link"] = f"/my/{store.ensure_designer_token(d['bc_id'])}"
        # Forecasted hours headed their way from the still-unassigned queue
        # (due this week, deterministic-assignee categories only)
        d["pipeline_hours"] = pipeline["by_person"].get(str(d["bc_id"]), 0)
        # Attach spotlight state so the manager's Team Spotlight tab (and
        # any other manager-side view) can read it straight off this same
        # designer list, same as _public_todos() already does for a
        # designer's own token-scoped page.
        spotlight_ids = set(store.get_spotlight_ids(d["bc_id"]))
        for t in d.get("todos", []):
            t["is_spotlighted"] = str(t["id"]) in spotlight_ids
            t["revisions_waiting_days"] = (_revision_waiting_days(t.get("revisions_since"), d["pto"])
                                           if t.get("in_revisions") else None)
    return designers


# ---------------------------------------------------------------------------
# Designer view — token-scoped, server-enforced. A token resolves to exactly
# one designer; the payload never contains anyone else's data, and True EST
# mechanics are folded into a single working estimate before it leaves.
# ---------------------------------------------------------------------------

def _designer_for_token(token: str):
    bc_id = store.resolve_designer_token(token)
    if not bc_id:
        return None
    for d in _cached_data.get("designers", []):
        if str(d["bc_id"]) == str(bc_id):
            return d
    return None


@app.get("/my/{token}")
async def designer_page(token: str):
    if not store.resolve_designer_token(token):
        return Response(status_code=404)
    return FileResponse("static/designer.html", headers={"Cache-Control": "no-cache, must-revalidate"})


def _revision_waiting_days(revisions_since, pto_rows) -> int | None:
    """Working days a task has sat back-for-revisions with this person:
    days strictly after the day it came back, up to and including today,
    skipping weekends and their OOO / office-closed days. Same day = 0
    ("back for revisions"), next working day = 1. Confirmed with Richard
    2026-10-13: back Fri, Mon a holiday, so Tue is day 1 — not 4."""
    if not revisions_since:
        return None
    try:
        back = datetime.fromisoformat(revisions_since.replace("Z", "+00:00")).astimezone(EST).date()
    except ValueError:
        return None
    off = {r["date"] for r in (pto_rows or [])}
    today = _est_now().date()
    n, d = 0, back + timedelta(days=1)
    while d <= today:
        if d.weekday() < 5 and d.isoformat() not in off:
            n += 1
        d += timedelta(days=1)
    return n


def _public_todos(d: dict) -> list:
    """Client-safe todo projection shared by the designer page and My Stuff."""
    spotlight_order = store.get_spotlight_ids(d["bc_id"])  # already position-ordered
    pto_rows = _all_pto().get(str(d["bc_id"]), [])
    spotlight_ids = set(spotlight_order)
    todos = []
    for t in d.get("todos", []):
        todos.append({
            "id": t["id"], "title": t.get("title"), "bucket_name": t.get("bucket_name"),
            "url": t.get("url"), "due_on": t.get("due_on"), "hdd": t.get("hdd"),
            "has_hdd": t.get("has_hdd"), "hdd_stale": t.get("hdd_stale"),
            "est": t.get("est"), "true_est": t.get("true_est"),
            "logged": t.get("logged", 0), "over_by": t.get("over_by", 0),
            "total_hours": t.get("total_hours", 0),
            "progress": t.get("progress", 0), "category": t.get("category"),
            "reply_needed": t.get("reply_needed", False),
            "sender_name": t.get("sender_name"), "sender_at": t.get("sender_at"),
            "priority_tier": t.get("priority_tier"), "priority_label": t.get("priority_label"),
            "overrides": t.get("overrides", []),
            "in_revisions": t.get("in_revisions", False),
            "revisions_since": t.get("revisions_since"),
            "revisions_waiting_days": _revision_waiting_days(t.get("revisions_since"), pto_rows) if t.get("in_revisions") else None,
            "is_complete": t.get("is_complete", False), "is_misc": t.get("is_misc", False),
            "step_complete": bool((t.get("designer_step") or {}).get("completed")),
            "designer_step": {"completed": bool((t.get("designer_step") or {}).get("completed"))} if t.get("designer_step") else None,
            "is_spotlighted": str(t["id"]) in spotlight_ids,
            "spotlight_position": spotlight_order.index(str(t["id"])) if str(t["id"]) in spotlight_ids else None,
        })
    # Completed-todos archive (last 30 days) — these dropped out of the
    # live open list once finished, so they only exist here, not in
    # d["todos"] above. Same shape as an active todo, just frozen at
    # whatever EST/logged/HDD it had when it was archived, with
    # is_complete always true.
    for a in store.get_completed_todos(d["bc_id"], days=30):
        todos.append({
            "id": a["todo_id"], "title": a["title"], "bucket_name": a["bucket_name"],
            "url": a["url"], "due_on": a["hdd"], "hdd": a["hdd"],
            "has_hdd": bool(a["hdd"]), "hdd_stale": False,
            "est": a["total_hours"], "true_est": None,
            "logged": a["logged"], "over_by": 0,
            "total_hours": a["total_hours"],
            "progress": 100, "category": a["category"],
            "reply_needed": False,
            "sender_name": None, "sender_at": None,
            "priority_tier": None, "priority_label": None,
            "overrides": [],
            "in_revisions": False, "revisions_since": None,
            "is_complete": True, "is_misc": False,
            "step_complete": True, "designer_step": None,
            "is_spotlighted": False,
        })
    return todos


@app.get("/api/me")
async def api_me():
    """Richard's own assigned todos — feeds the My Stuff tab on the main dashboard."""
    if _cache_is_stale() and not _refresh_running:
        asyncio.create_task(_refresh_all())
    me = _cached_data.get("me")
    if not me:
        return {"warming": True}
    pto = _all_pto().get(str(ME["bc_id"]), [])
    pipeline_hours = _compute_pipeline_forecast()["by_person"].get(str(ME["bc_id"]), 0)
    return {"name": me["name"], "color": me["color"], "avatar": me.get("avatar"), "pto": pto,
            "eh_id": ME.get("eh_id"), "pipeline_hours": pipeline_hours,
            "todos": _public_todos(me),
            "last_updated": max(_cached_data.get("last_updated") or 0, _cached_data.get("me_last_updated") or 0)}


@app.post("/api/me/refresh")
async def api_me_refresh():
    """Refresh just Richard's own data — used by the My Stuff tab's refresh.
    Same shape as POST /api/my/{token}/refresh: fetch only this one person,
    never run completion-detection analytics on a partial roster (see that
    endpoint's comment for why — this is the same bug class, avoided the
    same way)."""
    today = date.today()
    week_end = (today + timedelta(days=4 - today.weekday())).isoformat()
    overrides = store.get_all_overrides()
    me = await _fetch_person(ME, overrides, week_end)
    me["todos"].sort(key=_todo_sort_key)
    _cached_data["me"] = me
    _cached_data["me_last_updated"] = time.time()
    return {"ok": True}


@app.get("/api/my/{token}")
async def api_my(token: str):
    # Invalid token is a hard 404; a valid token with a cold cache (fresh
    # deploy) gets a warming signal so the page can wait and retry
    if not store.resolve_designer_token(token):
        return Response(status_code=404)
    if _cache_is_stale() and not _refresh_running:
        asyncio.create_task(_refresh_all())
    d = _designer_for_token(token)
    if not d:
        return {"warming": True}
    pto = _all_pto().get(str(d["bc_id"]), [])
    todos = _public_todos(d)
    today = date.today()
    week_start = (today - timedelta(days=today.weekday())).isoformat()
    msg_at = store.get_token("manager_message_at")
    msg = store.get_token("manager_message")
    manager_message = None
    if msg and msg_at:
        age_days = (time.time() - float(msg_at)) / 86400
        if age_days <= 10:  # stale messages read worse than none
            manager_message = {"text": msg, "at": float(msg_at)}
    pipeline_hours = _compute_pipeline_forecast()["by_person"].get(str(d["bc_id"]), 0)
    return {"name": d["name"], "color": d["color"], "avatar": d.get("avatar"), "pto": pto, "todos": todos,
            "eh_id": d.get("eh_id"), "pipeline_hours": pipeline_hours,
            "planner_order": store.get_planner_order(d["bc_id"]),
            "notes": store.get_designer_note(d["bc_id"]),
            "kudos": store.get_kudos(d["bc_id"], since_ts=str(int(time.time() - 183 * 86400))),
            "manager_message": manager_message,
            "shipped_week": store.count_completions_since(d["bc_id"], week_start),
            "estimate_guide": _compute_estimate_guide(d["bc_id"]),
            "qa_enabled": d["bc_id"] in QA_ENABLED_BC_IDS,
            "delegate_enabled": d["bc_id"] in DELEGATE_ENABLED_BC_IDS,
            "pulse_enabled": _pulse_enabled(d["bc_id"]),
            "email_enabled": email_ops.designer_has_clients(d["bc_id"]) or int(d["bc_id"]) in EMAIL_TEAM_VIEW_BC_IDS,
            "basecamp_connected": d["bc_id"] in DELEGATE_ENABLED_BC_IDS and bc.has_user_login(d["bc_id"]),
            "last_updated": max(
                _cached_data.get("last_updated") or 0,
                _cached_data.get("designer_last_updated", {}).get(str(d["bc_id"])) or 0,
            )}


def _email_people() -> dict:
    return {str(d["bc_id"]): {"name": d["name"], "color": d["color"], "avatar": d.get("avatar")}
            for d in DESIGNERS}


# Email clients (2026-12-01) — campaign tracking against the Email SOP.
# Read-only; see email_ops.py. Cached 15 min; ?refresh=1 forces a re-read.
@app.get("/api/email")
async def api_email(refresh: int = 0):
    data = await email_ops.compute(force=bool(refresh))
    return {**data, "people": _email_people()}


# Designers who can switch to a teammate's Email list (Richard, 2026-12-17).
# They open on their own list; everyone else only ever sees their own.
EMAIL_TEAM_VIEW_BC_IDS = {46567979}


@app.get("/api/my/{token}/email")
async def api_my_email(token: str, refresh: int = 0):
    if not store.resolve_designer_token(token):
        return Response(status_code=404)
    d = _designer_for_token(token)
    if not d:
        return {"warming": True}
    data = await email_ops.compute(force=bool(refresh))
    if int(d["bc_id"]) in EMAIL_TEAM_VIEW_BC_IDS:
        return {**data, "people": _email_people(), "self_bc_id": str(d["bc_id"]), "team_view": True}
    return {**email_ops.for_designer(data, d["bc_id"]), "people": _email_people(), "self_bc_id": str(d["bc_id"])}


@app.post("/api/my/{token}/refresh")
async def api_my_refresh(token: str):
    """Refresh just this one designer's own data — used by the Refresh
    button on their personal page. Fetches only their Basecamp/Everhour
    data (a couple seconds) instead of running the full team-wide
    sequential refresh (~20s), which nobody but this one person needs
    right now."""
    bc_id = store.resolve_designer_token(token)
    if not bc_id:
        return Response(status_code=404)
    d = next((x for x in DESIGNERS if str(x["bc_id"]) == str(bc_id)), None)
    if not d:
        return Response(status_code=404)

    today = date.today()
    week_end = (today + timedelta(days=4 - today.weekday())).isoformat()
    overrides = store.get_all_overrides()
    person = await _fetch_person(d, overrides, week_end)
    person["todos"].sort(key=_todo_sort_key)

    # Only splice into the shared cache if it already holds a full roster —
    # never append/shrink it. A cold cache (fresh deploy, first request ever)
    # means _cached_data["designers"] isn't the full team yet; leave it alone
    # and let the normal _cache_is_stale() lazy full-refresh populate it.
    designers_out = _cached_data.get("designers", [])
    idx = next((i for i, x in enumerate(designers_out) if str(x["bc_id"]) == str(bc_id)), None)
    if idx is not None:
        designers_out[idx] = person
        _cached_data.setdefault("designer_last_updated", {})[str(bc_id)] = time.time()

    # Deliberately NOT running _record_analytics here. Completion detection
    # compares a full current-roster snapshot against all persisted
    # todo_tracking rows — anyone missing from the snapshot reads as
    # "completed". Running it from a single-person fetch (even with the
    # cache spliced above) risks that snapshot being incomplete and mass-
    # marking every OTHER designer's active work as done. Learned this live:
    # an early version of this endpoint did call it, and during a cold-cache
    # window it wrote 76 false completions in one shot. Completion detection
    # stays exclusively _do_refresh's job (full refresh runs automatically
    # whenever the cache goes stale, at most every 5 min).
    return {"ok": True}


@app.put("/api/my/{token}/todos/{todo_id}/fields")
async def api_my_set_fields(token: str, todo_id: str, request: Request):
    """Designer self-service edits — only on their own todos, same field
    rules as the manager endpoint (HDD → Basecamp step, EST → Everhour)."""
    if not store.resolve_designer_token(token):
        return Response(status_code=404)
    d = _designer_for_token(token)
    if not d:
        return Response(status_code=503)  # cache warming after a deploy
    todo = next((t for t in d.get("todos", []) if str(t["id"]) == str(todo_id)), None)
    if not todo:
        # Not in the live open list — may be a completed todo from the
        # archive (e.g. logging hours they missed on something already
        # checked off), which never appears in d["todos"] once finished.
        archived = next((a for a in store.get_completed_todos(d["bc_id"], days=365)
                          if str(a["todo_id"]) == str(todo_id)), None)
        if not archived:
            return Response(status_code=403)
        todo = {"id": archived["todo_id"], "title": archived["title"],
                "bucket_name": archived["bucket_name"], "total_hours": archived["total_hours"],
                "logged": archived["logged"], "hdd": archived["hdd"]}
    body = await request.json()
    return await _apply_todo_fields(str(todo_id), body, todo, d)


@app.put("/api/my/{token}/todos/{todo_id}/spotlight")
async def api_my_set_spotlight(token: str, todo_id: str, request: Request):
    d = _designer_for_token(token)
    if not d:
        return Response(status_code=404 if not store.resolve_designer_token(token) else 503)
    if not any(str(t["id"]) == str(todo_id) for t in d.get("todos", [])):
        return Response(status_code=403)
    body = await request.json()
    return store.set_spotlight(str(d["bc_id"]), str(todo_id), bool(body.get("on")))


@app.put("/api/my/{token}/spotlight/order")
async def api_my_set_spotlight_order(token: str, request: Request):
    """Drag-to-reorder a designer's own Spotlight list."""
    d = _designer_for_token(token)
    if not d:
        return Response(status_code=404 if not store.resolve_designer_token(token) else 503)
    body = await request.json()
    ids = body.get("ids", [])
    if not isinstance(ids, list):
        return {"ok": False, "error": "ids required"}
    store.set_spotlight_order(str(d["bc_id"]), [str(i) for i in ids])
    return {"ok": True}


@app.put("/api/my/{token}/planner-order")
async def api_my_planner_order(token: str, request: Request):
    d = _designer_for_token(token)
    if not d:
        return Response(status_code=404 if not store.resolve_designer_token(token) else 503)
    body = await request.json()
    day, ids = body.get("date"), body.get("ids", [])
    if not day or not isinstance(ids, list):
        return {"ok": False, "error": "date and ids required"}
    store.set_planner_order(d["bc_id"], str(day), [str(i) for i in ids])
    return {"ok": True}


@app.put("/api/my/{token}/notes")
async def api_my_notes(token: str, request: Request):
    bc_id = store.resolve_designer_token(token)
    if not bc_id:
        return Response(status_code=404)
    body = await request.json()
    store.set_designer_note(bc_id, str(body.get("content", ""))[:20000])
    return {"ok": True}


@app.post("/api/kudos")
async def api_add_kudos(request: Request, pin: str = ""):
    """Fed by the daily Slack sync routine — maps mentions to designers."""
    if pin != "1868":
        return Response(status_code=403)
    body = await request.json()
    slack_map = {d.get("slack_id"): d for d in DESIGNERS if d.get("slack_id")}
    added = 0
    for item in body.get("items", []):
        d = slack_map.get(item.get("slack_id"))
        if not d:
            continue
        if store.add_kudos(d["bc_id"], str(item.get("text", ""))[:2000],
                           str(item.get("author", ""))[:120],
                           str(item.get("ts", "")), str(item.get("permalink", ""))[:400]):
            added += 1
    return {"ok": True, "added": added}


@app.post("/api/manager-message")
async def api_manager_message(request: Request, pin: str = ""):
    if pin != "1868":
        return Response(status_code=403)
    body = await request.json()
    store.set_token("manager_message", str(body.get("text", ""))[:2000])
    store.set_token("manager_message_at", str(time.time()))
    return {"ok": True}


@app.get("/api/estimate-guide")
async def api_estimate_guide():
    """Company-wide medians + Richard's goals — no per-designer data, safe
    for the manager Overview panel."""
    return _compute_estimate_guide()


@app.get("/api/at-risk")
async def api_at_risk():
    """Server-side twin of the Overview tab's At Risk rule (shared.js
    _overviewStats/renderAttention: due within 2 days, <50% progress,
    not already caught by a separate 'needs a decision' bucket) — the
    daily Slack-nudge routine can't run the browser's JS, so this mirrors
    it in Python. Returns only items not yet notified today, and claims
    them in the same call so a retry can't double-send.

    Kept intentionally in sync by hand with shared.js rather than shared
    code, since the two run in different languages — if the rule there
    changes, update it here too."""
    today = date.today().isoformat()
    soon = (date.today() + timedelta(days=2)).isoformat()
    candidates = []
    for d in _cached_data.get("designers", []):
        for t in d.get("todos", []):
            if t.get("is_complete") or t.get("is_misc") or t.get("reply_needed"):
                continue
            if t.get("in_revisions") or t.get("hdd_stale"):
                continue
            hdd = t.get("hdd")
            if not hdd or hdd < today or hdd > soon:
                continue
            if (t.get("progress") or 0) >= 50:
                continue
            candidates.append({
                "todo_id": str(t["id"]), "title": t.get("title"), "url": t.get("url"),
                "bucket_name": t.get("bucket_name"), "hdd": hdd,
                "est": t.get("est"), "logged": t.get("logged", 0), "progress": t.get("progress", 0),
                "designer_bc_id": d["bc_id"], "designer_name": d["name"],
                "designer_slack_id": d.get("slack_id"),
            })
    claimed = set(store.claim_at_risk_notifications([c["todo_id"] for c in candidates], today))
    return [c for c in candidates if c["todo_id"] in claimed]


@app.get("/api/richard-alerts")
async def api_richard_alerts(test: int = 0, as_of: str = ""):
    """Fed by the Slack-alert routine that DMs Richard only (never
    designers): five conditions — spotlight task with no hours logged
    today by 1pm/EOD, HDD due today, past due, needs a decision. Each
    item is claimed (deduped) per alert type per day in this same call,
    so a caller that polls every 15-30 min and DMs each result can't
    double-send. Pass test=1 to preview without claiming/consuming the
    daily dedupe. Pass as_of=HH:MM (ET, today) alongside test=1 to preview
    what a later checkpoint (e.g. end of day) would look like right now,
    using today's real live data, without waiting for the clock."""
    now = None
    if as_of:
        try:
            h, m = map(int, as_of.split(":"))
            now = _est_now().replace(hour=h, minute=m, second=0, microsecond=0)
        except ValueError:
            now = None
    raw = await _compute_richard_alerts(now)
    if test:
        return raw
    today = date.today().isoformat()
    out = {}
    for alert_type, items in raw.items():
        ids = [it["todo_id"] for it in items]
        claimed = set(store.claim_richard_alerts(ids, alert_type, today))
        out[alert_type] = [it for it in items if it["todo_id"] in claimed]
    return out


@app.get("/api/priority-todos")
async def api_get_priority_todos():
    return store.get_priority_todos()


@app.post("/api/priority-todos")
async def api_add_priority_todo(request: Request):
    body = await request.json()
    text = str(body.get("text", "")).strip()[:500]
    if not text:
        return Response(status_code=400)
    return store.add_priority_todo(text)


@app.put("/api/priority-todos/order")
async def api_set_priority_todo_order(request: Request):
    body = await request.json()
    ids = body.get("ids", [])
    if not isinstance(ids, list):
        return {"ok": False, "error": "ids required"}
    store.set_priority_todo_order([int(i) for i in ids])
    return {"ok": True}


@app.put("/api/priority-todos/{todo_id}")
async def api_update_priority_todo(todo_id: int, request: Request):
    body = await request.json()
    if "text" in body:
        text = str(body["text"]).strip()[:500]
        if not text:
            return Response(status_code=400)
        row = store.set_priority_todo_text(todo_id, text)
    elif "done" in body:
        row = store.set_priority_todo_done(todo_id, bool(body["done"]))
    else:
        return Response(status_code=400)
    if not row:
        return Response(status_code=404)
    return row


@app.delete("/api/priority-todos/{todo_id}")
async def api_delete_priority_todo(todo_id: int):
    store.delete_priority_todo(todo_id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# QA checklists — per-service templates and completed certificates
# ---------------------------------------------------------------------------

@app.get("/api/qa/item-help")
async def api_get_qa_item_help():
    """Optional "How to" dropdown content for specific checklist items,
    keyed by the item's exact text."""
    return QA_ITEM_HELP


@app.get("/api/qa/templates")
async def api_get_qa_templates():
    templates = store.get_qa_templates()
    # Keep a stable, sensible order in the response (insertion order of
    # DEFAULT_QA_TEMPLATES) rather than whatever SQLite returns.
    ordered = {k: templates[k] for k in DEFAULT_QA_TEMPLATES if k in templates}
    for k, v in templates.items():
        if k not in ordered:
            ordered[k] = v
    return ordered


# :path (not the default str converter) because most real service names
# contain a literal "/" — e.g. "Branding/Logo - Creation/Edits" — which a
# plain {service} segment can't match even URL-encoded; 8 of the 11
# DEFAULT_QA_TEMPLATES keys have this. Same reason on the /items route below.
@app.put("/api/qa/templates/{service:path}")
async def api_set_qa_template(service: str, request: Request, pin: str = ""):
    if pin != "1868":
        return Response(status_code=403)
    body = await request.json()
    items = [str(i).strip() for i in body.get("items", []) if str(i).strip()]
    if not items:
        return {"ok": False, "error": "At least one checklist item is required"}
    store.set_qa_template(service, items)
    return {"ok": True, "items": items}


@app.post("/api/qa/templates/{service:path}/items")
async def api_add_qa_template_item(service: str, request: Request):
    # No PIN — anyone running the checklist (designer or Richard) can add a
    # missing item the moment they notice a gap. Removing an item (below)
    # stays PIN-gated since it's destructive to everyone's checklist.
    body = await request.json()
    item = str(body.get("item", "")).strip()[:300]
    if not item:
        return {"ok": False, "error": "Item text is required"}
    items = store.add_qa_template_item(service, item)
    return {"ok": True, "items": items}


@app.delete("/api/qa/templates/{service:path}/items")
async def api_remove_qa_template_item(service: str, request: Request, pin: str = ""):
    # PIN-gated (unlike adding) — deleting an item affects every designer
    # who uses this checklist going forward, whether the item was a
    # default, added by Richard, or added by a designer via the endpoint
    # above.
    if pin != "1868":
        return Response(status_code=403)
    body = await request.json()
    item = str(body.get("item", "")).strip()
    current = store.get_qa_templates().get(service, [])
    if item not in current:
        return {"ok": False, "error": "That item is no longer on the checklist"}
    if len(current) <= 1:
        return {"ok": False, "error": "A checklist needs at least one item"}
    items = store.remove_qa_template_item(service, item)
    return {"ok": True, "items": items}


@app.get("/api/qa/certificates")
async def api_get_recent_qa_certificates(limit: int = 30):
    # Internal use only (the manager's QA Activity list) — includes the
    # feedback/feedback_seen_at fields that the public cert page never gets.
    return store.get_recent_qa_certificates(limit)


@app.get("/api/qa/feedback/unseen-count")
async def api_qa_feedback_unseen_count():
    return {"count": store.count_unseen_qa_feedback()}


@app.post("/api/qa/certificates/{cert_id}/feedback-seen")
async def api_mark_qa_feedback_seen(cert_id: str):
    cert = store.mark_qa_feedback_seen(cert_id)
    if not cert:
        return Response(status_code=404)
    return {"ok": True}


@app.post("/api/qa/certificates/{cert_id}/archive")
async def api_archive_qa_feedback(cert_id: str):
    cert = store.archive_qa_feedback(cert_id)
    if not cert:
        return Response(status_code=404)
    return {"ok": True}


@app.post("/api/qa/certificates/{cert_id}/unarchive")
async def api_unarchive_qa_feedback(cert_id: str):
    cert = store.unarchive_qa_feedback(cert_id)
    if not cert:
        return Response(status_code=404)
    return {"ok": True}


@app.post("/api/qa/certificates")
async def api_create_qa_certificate(request: Request):
    import secrets
    body = await request.json()
    service = str(body.get("service", "")).strip()
    items = body.get("items", [])
    if not service or not isinstance(items, list) or not items:
        return Response(status_code=400)
    # "na" (not applicable to this stage/creative) satisfies the gate the
    # same as "checked" — only a real "unchecked" item blocks completion.
    if not all(isinstance(i, dict) and i.get("state") in ("checked", "na") for i in items):
        return {"ok": False, "error": "Every checklist item must be checked or marked N/A before completing QA"}
    cert_id = secrets.token_urlsafe(8)
    cert = store.create_qa_certificate(
        cert_id=cert_id,
        service=service,
        task_title=str(body.get("task_title", "")).strip()[:300],
        client_name=str(body.get("client_name", "")).strip()[:200],
        completed_by=str(body.get("completed_by", "")).strip()[:100],
        # Preserve the real per-item state (checked vs na) rather than
        # collapsing everything to checked — the gate above already
        # guarantees only those two values ever reach here.
        items=[{"text": str(i.get("text", "")), "state": i.get("state")} for i in items],
        notes=str(body.get("notes", "")).strip()[:2000],
        feedback=str(body.get("feedback", "")).strip()[:2000],
        # Whoever's browser actually submitted this — "manager" or a
        # designer's own /my/{token} token — captured automatically so "My
        # QA History" can filter reliably, unlike the free-typed
        # completed_by name. Optional so a stray old client can't 400.
        person_key=str(body.get("person_key", "")).strip()[:200] or None,
    )
    # The draft this came from (if any) is now a real certificate — remove it.
    draft_id = str(body.get("draft_id", "")).strip()
    if draft_id:
        store.delete_qa_draft(draft_id)
    return {"ok": True, "id": cert_id, "url": f"/qa/cert/{cert_id}"}


@app.get("/api/qa/certificates/mine")
async def api_get_my_qa_certificates(person_key: str, limit: int = 50):
    # Only certificates submitted after person_key tracking shipped will
    # show up here — see get_qa_certificates_for_person's docstring.
    return store.get_qa_certificates_for_person(person_key, limit)


@app.get("/api/qa/certificates/{cert_id}")
async def api_get_qa_certificate(cert_id: str):
    # Public, unauthenticated (this is the shareable Basecamp link) — strip
    # the internal feedback fields even though the frontend never renders
    # them, so the raw JSON response can't leak them either.
    cert = store.get_qa_certificate(cert_id)
    if not cert:
        return Response(status_code=404)
    cert.pop("feedback", None)
    cert.pop("feedback_seen_at", None)
    cert.pop("archived_at", None)
    cert.pop("person_key", None)
    return cert


@app.get("/qa/cert/{cert_id}")
async def qa_cert_page(cert_id: str):
    # Public, unauthenticated — this is the shareable link posted into Basecamp.
    return FileResponse("static/qa-cert.html", headers={"Cache-Control": "no-cache, must-revalidate"})


# ---------------------------------------------------------------------------
# QA drafts — auto-saved in-progress checklists (see store.py's QA drafts
# section for the full rationale). No PIN: a draft is scoped to whoever's
# person_key it was saved under, same trust level as everything else here.
# ---------------------------------------------------------------------------

@app.get("/api/qa/drafts")
async def api_get_qa_drafts(person_key: str):
    return store.get_qa_drafts_for_person(person_key)


@app.post("/api/qa/drafts")
async def api_create_qa_draft(request: Request):
    import secrets
    body = await request.json()
    person_key = str(body.get("person_key", "")).strip()[:200]
    service = str(body.get("service", "")).strip()
    if not person_key or not service:
        return Response(status_code=400)
    draft_id = secrets.token_urlsafe(8)
    draft = store.create_qa_draft(
        draft_id=draft_id, person_key=person_key, service=service,
        items=body.get("items", []),
        task_title=str(body.get("task_title", "")).strip()[:300],
        client_name=str(body.get("client_name", "")).strip()[:200],
        completed_by=str(body.get("completed_by", "")).strip()[:100],
        notes=str(body.get("notes", "")).strip()[:2000],
        feedback=str(body.get("feedback", "")).strip()[:2000],
    )
    return {"ok": True, "draft": draft}


@app.put("/api/qa/drafts/{draft_id}")
async def api_update_qa_draft(draft_id: str, request: Request):
    body = await request.json()
    draft = store.update_qa_draft(
        draft_id,
        items=body.get("items", []),
        task_title=str(body.get("task_title", "")).strip()[:300],
        client_name=str(body.get("client_name", "")).strip()[:200],
        completed_by=str(body.get("completed_by", "")).strip()[:100],
        notes=str(body.get("notes", "")).strip()[:2000],
        feedback=str(body.get("feedback", "")).strip()[:2000],
    )
    if not draft:
        return Response(status_code=404)
    return {"ok": True}


@app.delete("/api/qa/drafts/{draft_id}")
async def api_delete_qa_draft(draft_id: str):
    store.delete_qa_draft(draft_id)
    return {"ok": True}


@app.put("/api/estimate-goals")
async def api_set_estimate_goal(request: Request, pin: str = ""):
    if pin != "1868":
        return Response(status_code=403)
    body = await request.json()
    category = body.get("category")
    goal = body.get("goal_hours")
    if category not in CATEGORIES or goal is None:
        return {"ok": False, "error": "category and goal_hours required"}
    try:
        goal = float(goal)
    except (TypeError, ValueError):
        return {"ok": False, "error": "goal_hours must be a number"}
    store.set_estimate_goal(category, goal)
    return {"ok": True, "category": category, "goal": goal}


@app.post("/api/analytics/reconcile-logged-hours")
async def api_reconcile_logged_hours(pin: str = "", debug_todo_id: str = ""):
    """One-time-or-repeatable fix for historical completions whose est_hours,
    logged_hours, and/or url were captured from a stale todo_tracking
    snapshot or predate those fields entirely (see _fresh_task_snapshot) —
    re-reads Everhour's current per-designer total, estimate, and Basecamp
    url for each completion and corrects any that no longer match (url
    only ever fills a gap, never overwrites — see update_completion_url).
    One fetch per row covers all three. Rate-limited against Everhour.
    (Endpoint path kept as-is even though it now reconciles more than
    logged hours — not worth breaking the bookmarked URL over a rename.)"""
    if pin != "1868":
        return Response(status_code=403)
    completions = store.get_analytics_completions()

    if debug_todo_id:
        rows = [r for r in completions if r["todo_id"] == debug_todo_id]
        if not rows:
            return {"ok": False, "error": "no completion row for that todo_id"}
        row = rows[0]
        designer = next((d for d in DESIGNERS if str(d["bc_id"]) == str(row["designer_bc_id"])), None)
        out = {"row": row, "designer_match": designer}
        if designer and designer.get("eh_id") and eh.EH_KEY:
            try:
                fresh = await asyncio.wait_for(eh.get_time_logged(debug_todo_id), timeout=10.0)
                out["fresh_everhour_result"] = fresh
                out["fresh_logged_for_this_designer"] = fresh.get("user_logged", {}).get(str(designer["eh_id"]))
                out["fresh_est_for_this_designer"] = fresh.get("user_estimates", {}).get(str(designer["eh_id"]))
                out["fresh_url"] = fresh.get("url")
            except Exception as e:
                out["fetch_error"] = f"{type(e).__name__}: {e}"
        return out
    # Confirmed live: at concurrency 3 Everhour rate-limited most of a 348-row
    # sweep, and get_time_logged() swallows non-200s as "no data" rather than
    # raising — 281/348 rows silently came back empty, not actually unchanged.
    # get_time_logged_strict() raises instead, so slower + real retries here
    # actually work.
    sem = asyncio.Semaphore(2)

    async def _fetch_with_retry(todo_id, attempts=4):
        last_err = None
        for i in range(attempts):
            try:
                return await asyncio.wait_for(eh.get_time_logged_strict(todo_id), timeout=10.0)
            except Exception as e:
                last_err = e
                if i < attempts - 1:
                    await asyncio.sleep(1.5 * (i + 1))
        raise last_err

    async def _check(row):
        designer = next((d for d in DESIGNERS if str(d["bc_id"]) == str(row["designer_bc_id"])), None)
        if not designer or not designer.get("eh_id") or not eh.EH_KEY:
            return {"skipped": True}
        async with sem:
            try:
                fresh = await _fetch_with_retry(row["todo_id"])
            except Exception as e:
                return {"error": True, "todo_id": row["todo_id"], "designer_name": row["designer_name"],
                        "category": row["category"], "reason": f"{type(e).__name__}: {e}"}

        changed_fields = {}
        fresh_logged = fresh.get("user_logged", {}).get(str(designer["eh_id"]))
        old_logged = row.get("logged_hours") or 0
        if fresh_logged is not None and abs(fresh_logged - old_logged) >= 0.01:
            if store.update_completion_logged_hours(row["todo_id"], row["designer_bc_id"], fresh_logged):
                changed_fields["logged_hours"] = {"old": old_logged, "new": fresh_logged}

        fresh_est = fresh.get("user_estimates", {}).get(str(designer["eh_id"]))
        old_est = row.get("est_hours")
        if fresh_est is not None and (old_est is None or abs(fresh_est - old_est) >= 0.01):
            if store.update_completion_est_hours(row["todo_id"], row["designer_bc_id"], fresh_est):
                changed_fields["est_hours"] = {"old": old_est, "new": fresh_est}

        fresh_url = fresh.get("url")
        if fresh_url and not row.get("url"):
            if store.update_completion_url(row["todo_id"], row["designer_bc_id"], fresh_url):
                changed_fields["url"] = {"old": None, "new": fresh_url}

        if not changed_fields:
            return {"unchanged": True}
        return {
            "updated": True, "todo_id": row["todo_id"], "designer_name": row["designer_name"],
            "category": row["category"], "title": row["title"][:60],
            "changes": changed_fields,
        }

    checked = await asyncio.gather(*[_check(r) for r in completions])
    changes = [c for c in checked if c.get("updated")]
    errors = [c for c in checked if c.get("error")]
    unchanged = [c for c in checked if c.get("unchanged")]
    skipped = [c for c in checked if c.get("skipped")]
    by_category = defaultdict(lambda: {"count": 0, "logged_delta": 0.0})
    for c in changes:
        by_category[c["category"]]["count"] += 1
        lg = c["changes"].get("logged_hours")
        if lg:
            by_category[c["category"]]["logged_delta"] += lg["new"] - lg["old"]

    return {
        "ok": True, "total_completions": len(completions), "updated": len(changes),
        "errored": len(errors), "unchanged": len(unchanged), "skipped": len(skipped),
        "by_category": dict(by_category),
        "changes": changes, "errors": errors,
    }


@app.delete("/api/analytics/completions/{todo_id}/{designer_bc_id}")
async def api_delete_completion(todo_id: str, designer_bc_id: str, pin: str = ""):
    """Remove a historical completion recorded in error — the designer was
    unassigned/reassigned but the real deliverable wasn't actually finished."""
    if pin != "1868":
        return Response(status_code=403)
    return {"ok": store.delete_completion(todo_id, designer_bc_id)}


@app.put("/api/analytics/completions/{todo_id}/{designer_bc_id}/category")
async def api_recategorize_completion(todo_id: str, designer_bc_id: str, request: Request, pin: str = ""):
    """Fix a completion's category when the automatic title-keyword matcher
    mistagged it (e.g. a landing page ABOUT a branding service, not actual
    logo/branding creative work)."""
    if pin != "1868":
        return Response(status_code=403)
    body = await request.json()
    category = body.get("category")
    if category not in CATEGORIES:
        return {"ok": False, "error": "invalid category"}
    return {"ok": store.update_completion_category(todo_id, designer_bc_id, category)}


@app.get("/api/designer-links")
async def api_designer_links(pin: str = ""):
    if pin != "1868":
        return Response(status_code=403)
    links = []
    for d in DESIGNERS:
        token = store.ensure_designer_token(d["bc_id"])
        links.append({"name": d["name"], "url": f"/my/{token}"})
    return links


@app.get("/api/pto")
async def get_pto():
    return _all_pto()


@app.post("/api/pto")
async def add_pto(request: Request):
    body = await request.json()
    designer_bc_id = str(body.get("designer_bc_id", ""))
    dates = body.get("dates", [])  # list of ISO date strings
    note = body.get("note", "")
    if not designer_bc_id or not dates:
        return {"ok": False, "error": "missing fields"}
    for date in dates:
        store.add_pto(designer_bc_id, date, note)
    return {"ok": True, "added": len(dates)}


@app.delete("/api/pto/{pto_id}")
async def delete_pto(pto_id: int):
    store.delete_pto(pto_id)
    return {"ok": True}


@app.post("/api/pto/company-holiday")
async def add_company_holiday(request: Request):
    """Office closed: one row per date in office_closed, applied to
    everyone at read time by _all_pto() (see its docstring). Kept at this
    URL because the OOO modal's "apply to entire team" checkbox already
    posts here."""
    body = await request.json()
    dates = body.get("dates", [])
    note = str(body.get("note", "")).strip() or "Office closed"
    if not dates:
        return {"ok": False, "error": "missing dates"}
    for d in dates:
        store.add_office_closed(d, note)
    return {"ok": True, "dates": len(dates)}


@app.delete("/api/office-closed/{closed_id}")
async def delete_office_closed(closed_id: int):
    store.delete_office_closed(closed_id)
    return {"ok": True}


@app.get("/api/calendar")
async def api_calendar():
    start_dates = store.get_all_start_dates()
    events = []
    for d in _cached_data.get("designers", []):
        for t in d.get("todos", []):
            sd = t.get("start_date") or start_dates.get(str(t["id"]))
            hdd = t.get("hdd")
            if not sd or not hdd:
                continue
            events.append({
                "id": str(t["id"]),
                "title": f"{d['name']}: {t['title'][:40]}",
                "start": sd,
                "end": hdd,
                "backgroundColor": d["color"],
                "borderColor": d["color"],
                "extendedProps": {
                    "designer": d["name"],
                    "est": t.get("est"),
                    "revs": t.get("revs"),
                    "logged": t.get("logged"),
                    "progress": t.get("progress"),
                    "url": t.get("url"),
                },
            })
    return events


@app.put("/api/todos/{todo_id}/fields")
async def set_todo_fields(todo_id: str, request: Request):
    """Update todo fields — HDD writes to Basecamp step, EST writes to Everhour."""
    body = await request.json()

    # Find the todo and its person in the cache — designers plus Richard (My Stuff)
    cached_todo = None
    cached_designer = None
    people = list(_cached_data.get("designers", []))
    if _cached_data.get("me"):
        people.append(_cached_data["me"])
    for d in people:
        for t in d.get("todos", []):
            if str(t["id"]) == str(todo_id):
                cached_todo = t
                cached_designer = d
                break

    # Not assigned to anyone yet (To Delegate tab) — only category edits
    # reach here, but still patch the live cache so it doesn't get
    # clobbered by the auto-guessed category until the next full refresh.
    is_unassigned = False
    if cached_todo is None:
        for t in _cached_data.get("unassigned", []):
            if str(t["id"]) == str(todo_id):
                cached_todo = t
                is_unassigned = True
                break

    # Category learning only applies to the To Delegate queue — this is
    # what the delegation-suggestion engine reads (_categorize_with_learning),
    # not a general recategorization of already-assigned work.
    if is_unassigned and cached_todo and "category" in body:
        new_category = body["category"]
        old_category = cached_todo.get("category")
        if new_category and old_category and new_category != old_category:
            store.record_category_correction(cached_todo.get("title", ""), old_category, new_category)

    return await _apply_todo_fields(todo_id, body, cached_todo, cached_designer)


@app.put("/api/todos/{todo_id}/spotlight")
async def set_todo_spotlight(todo_id: str, request: Request):
    """Toggle spotlight on Richard's own My Stuff todos (same cache lookup
    as set_todo_fields, but only 'me' has a spotlight list here — other
    designers' spotlights are only ever touched via their own token page)."""
    body = await request.json()
    me = _cached_data.get("me")
    if not me or not any(str(t["id"]) == str(todo_id) for t in me.get("todos", [])):
        return Response(status_code=404)
    return store.set_spotlight(str(me["bc_id"]), str(todo_id), bool(body.get("on")))


@app.get("/api/my/{token}/pto")
async def api_my_pto(token: str):
    """A designer's own OOO days (deletable) plus office-closed days
    (read-only to them), from today forward."""
    bc_id = store.resolve_designer_token(token)
    if not bc_id:
        return Response(status_code=404)
    today = date.today().isoformat()
    rows = _all_pto().get(str(bc_id), [])
    return [r for r in rows if r["date"] >= today]


@app.post("/api/my/{token}/pto")
async def api_my_add_pto(token: str, request: Request):
    """Designers mark their own OOO days (confirmed with Richard
    2026-10-09). Only ever writes under the token's own designer id."""
    bc_id = store.resolve_designer_token(token)
    if not bc_id:
        return Response(status_code=404)
    body = await request.json()
    dates = [d for d in body.get("dates", []) if isinstance(d, str)]
    note = str(body.get("note", "")).strip()[:200]
    if not dates:
        return {"ok": False, "error": "missing dates"}
    for d in dates:
        try:
            date.fromisoformat(d)
        except ValueError:
            return {"ok": False, "error": "bad date"}
    for d in dates:
        store.add_pto(str(bc_id), d, note)
    return {"ok": True, "added": len(dates)}


@app.delete("/api/my/{token}/pto/{pto_id}")
async def api_my_delete_pto(token: str, pto_id: int):
    bc_id = store.resolve_designer_token(token)
    if not bc_id:
        return Response(status_code=404)
    return {"ok": store.delete_pto_for(str(bc_id), pto_id)}


@app.put("/api/spotlight/order")
async def api_set_spotlight_order(request: Request):
    """Drag-to-reorder Richard's own Spotlight list (My Stuff)."""
    me = _cached_data.get("me")
    if not me:
        return Response(status_code=503)
    body = await request.json()
    ids = body.get("ids", [])
    if not isinstance(ids, list):
        return {"ok": False, "error": "ids required"}
    store.set_spotlight_order(str(me["bc_id"]), [str(i) for i in ids])
    return {"ok": True}


async def _apply_todo_fields(todo_id: str, body: dict, cached_todo, cached_designer):
    """Shared field-update core used by the manager and designer endpoints."""
    allowed = {"hdd", "est", "true_est", "due_on", "logged", "category", "reply_needed"}

    for field, value in body.items():
        if field not in allowed:
            continue

        if field == "hdd" and value:
            # Write to Basecamp step due_on
            designer_step = cached_todo.get("designer_step") if cached_todo else None
            bucket_id = cached_todo.get("bucket_id") if cached_todo else None
            if designer_step and bucket_id:
                step_id = str(designer_step["id"])
                await bc.update_step_due(bucket_id, step_id, str(value), step=designer_step)
            elif bucket_id and cached_todo.get("in_revisions") and cached_designer:
                # Revision limbo: setting an HDD is the moment the revision deadline
                # is decided — create a real Revision step in Basecamp for the designer
                new_step = await bc.create_step(
                    bucket_id, todo_id, "Revision",
                    due_on=str(value),
                    assignee_ids=[int(cached_designer["bc_id"])],
                )
                if new_step:
                    cached_todo["designer_step"] = new_step
                    cached_todo["in_revisions"] = False
                    cached_todo["revisions_since"] = None
                    cached_todo["has_hdd"] = True
            # Also save locally as fallback
            store.set_override(todo_id, field, str(value))

        elif field == "due_on" and value:
            # Write due_on directly to Basecamp todo (content required by BC API)
            bucket_id = cached_todo.get("bucket_id") if cached_todo else None
            title = cached_todo.get("title", "") if cached_todo else ""
            if bucket_id:
                await bc.update_todo_due(bucket_id, todo_id, str(value), title)
            # Update cache and re-sort this designer's list
            if cached_todo:
                cached_todo["due_on"] = str(value)
            if cached_designer:
                cached_designer["todos"].sort(key=lambda t: (
                t.get("due_on") or "9999-99-99",
                0 if t.get("has_hdd") else 1,
                t.get("hdd") or "9999-99-99"
            ))

        elif field == "est" and value is not None and value != "":
            # Write to Everhour estimate for this designer. On success Everhour
            # is the source of truth — remove any local copy so it can't go
            # stale and shadow future corrections. Local override only when
            # the Everhour write isn't possible.
            eh_id = cached_designer.get("eh_id") if cached_designer else None
            wrote = False
            if eh_id:
                wrote = await eh.set_user_estimate(todo_id, eh_id, float(value))
            if wrote:
                store.delete_override(todo_id, field)
            else:
                store.set_override(todo_id, field, str(value))

        elif (field == "logged" and value is not None and value != ""
              and cached_designer and cached_designer.get("bc_id") in LOGGED_SYNC_BC_IDS):
            # Same source-of-truth pattern as est: on a successful Everhour
            # write, drop the local override so the real synced value takes
            # over on the next refresh instead of shadowing it. The typed
            # value is the person's new TOTAL on this task, not a delta —
            # log_user_time() does the current-vs-new diffing against
            # Everhour itself, since Everhour's API only adds/removes.
            eh_id = cached_designer.get("eh_id")
            wrote = False
            if eh_id:
                # Everhour rate-limits under load (already hit this exact
                # 429 live — see commit eabe3c9) and log_user_time() always
                # re-reads current state fresh before deciding what to
                # write, so retrying the whole call from scratch is safe
                # even if a prior attempt got partway through.
                last_err = None
                for attempt in range(3):
                    try:
                        wrote = await eh.log_user_time(todo_id, eh_id, float(value))
                        break
                    except Exception as e:
                        last_err = e
                        if attempt < 2:
                            await asyncio.sleep(1.5 * (attempt + 1))
                if not wrote and last_err:
                    print(f"[logged-sync] Everhour write failed for todo {todo_id} after retries: {type(last_err).__name__}: {last_err}")
            if wrote:
                store.delete_override(todo_id, field)
            else:
                store.set_override(todo_id, field, str(value))

        elif value is None or value == "":
            store.delete_override(todo_id, field)
        else:
            store.set_override(todo_id, field, str(value))
            if field == "start_date":
                store.set_start_date(todo_id, str(value))

    # Patch live cache so UI updates without a full refresh
    if cached_todo:
        ov = store.get_all_overrides().get(str(todo_id), {})
        if "hdd" in body:
            cached_todo["hdd"] = body["hdd"] or cached_todo.get("hdd")
            if body.get("hdd"):
                cached_todo["hdd_stale"] = False
        if "est" in body:          cached_todo["est"]          = float(body["est"]) if body.get("est") else cached_todo.get("est")
        if "true_est" in body:     cached_todo["true_est"]     = float(body["true_est"]) if body.get("true_est") else None
        if "logged" in body:       cached_todo["logged"]       = float(body["logged"]) if body.get("logged") else cached_todo.get("logged", 0)
        true_est = cached_todo.get("true_est")
        eff_est = true_est if true_est is not None else (cached_todo.get("est") or 0)
        logged = cached_todo.get("logged", 0) or 0
        total = max(eff_est, logged) if eff_est > 0 else 0
        designer_step = cached_todo.get("designer_step")
        step_complete = designer_step.get("completed", False) if designer_step else False
        cached_todo["total_hours"] = total
        cached_todo["over_by"] = round(max(0, logged - eff_est), 2) if eff_est > 0 else 0
        cached_todo["progress"] = 100 if step_complete else min(100, round((logged / total * 100) if total > 0 else 0))
        cached_todo["overrides"] = list(ov.keys())

    return {"ok": True}


@app.put("/api/todos/{todo_id}/start-date")
async def set_start_date(todo_id: str, request: Request):
    body = await request.json()
    sd = body.get("start_date", "")
    if sd:
        store.set_start_date(todo_id, sd)
        store.set_override(todo_id, "start_date", sd)
    return {"ok": True}


@app.post("/api/refresh")
async def manual_refresh():
    asyncio.create_task(_refresh_all())
    return {"ok": True, "refreshing": True}


def _compute_estimate_guide(personal_bc_id: str | None = None) -> dict:
    """Per-category estimate guide: company-wide median + Richard's goal,
    plus one designer's own personal median when personal_bc_id is given."""
    completions = store.get_analytics_completions()
    by_cat = defaultdict(list)
    personal_by_cat = defaultdict(list)
    for c in completions:
        hours = c.get("logged_hours")
        if not hours or hours <= 0:
            continue
        cat = c.get("category") or "Misc."
        by_cat[cat].append(hours)
        if personal_bc_id and str(c.get("designer_bc_id")) == str(personal_bc_id):
            personal_by_cat[cat].append(hours)

    goals = store.get_estimate_goals()
    out = {}
    for cat in CATEGORIES:
        vals = by_cat.get(cat, [])
        n = len(vals)
        company_median = round(statistics.median(vals), 1) if n else None
        stored_goal = goals.get(cat)
        goal_stored = stored_goal is not None
        # No explicit goal yet: suggest the company median as a starting
        # point once there's enough history to trust it; otherwise blank —
        # Richard sets the standard himself for a thin-data category
        goal = stored_goal if goal_stored else (
            company_median if n >= ESTIMATE_GUIDE_MIN_N else None)
        entry = {
            "goal": goal, "goal_stored": goal_stored,
            "company_median": company_median, "company_n": n,
            "timeline": CATEGORY_TIMELINE.get(cat),
        }
        if personal_bc_id is not None:
            pvals = personal_by_cat.get(cat, [])
            entry["personal_median"] = round(statistics.median(pvals), 1) if pvals else None
            entry["personal_n"] = len(pvals)
        out[cat] = entry
    return out


def _workdays_in_month(y: int, m: int, upto: date | None = None) -> int:
    d, n = date(y, m, 1), 0
    while d.month == m:
        if upto and d > upto:
            break
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n


async def _compute_capacity_analytics() -> dict:
    from parsers import categorize_todo
    today = date.today()
    y, m = CAPACITY_HISTORY_START
    months = []
    while (y, m) <= (today.year, today.month):
        months.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1

    all_uids = sorted({u for ids in CAPACITY_GROUPS.values() for u in ids})
    recs_by_user = {}
    for uid in all_uids:
        try:
            recs_by_user[uid] = await eh.get_user_time_records(
                uid, f"{CAPACITY_HISTORY_START[0]:04d}-{CAPACITY_HISTORY_START[1]:02d}-01",
                today.isoformat())
        except Exception as e:
            print(f"[capacity] user {uid} fetch error: {e}")
            recs_by_user[uid] = []

    hours = {g: {mo: 0.0 for mo in months} for g in CAPACITY_GROUPS}
    active = {g: {mo: set() for mo in months} for g in CAPACITY_GROUPS}
    tasks_by_month = {mo: {} for mo in months}  # task_id -> task name

    for g, ids in CAPACITY_GROUPS.items():
        for uid in ids:
            for rec in recs_by_user.get(uid, []):
                mo = (rec.get("date") or "")[:7]
                if mo not in hours[g]:
                    continue
                hrs = (rec.get("time") or 0) / 3600
                if hrs <= 0:
                    continue
                hours[g][mo] += hrs
                active[g][mo].add(uid)
                task = rec.get("task") or {}
                tid = str(task.get("id") or "")
                if tid:
                    tasks_by_month[mo][tid] = task.get("name") or ""

    # Former team members only count as available through their last day,
    # so a partial final month (Debi, out 10/26) isn't read as idle time
    left_on = {f["eh_id"]: date.fromisoformat(f["left_on"]) for f in FORMER_DESIGNERS if f.get("eh_id")}

    def month_avail(mo: str, uids) -> float:
        yy, mm = int(mo[:4]), int(mo[5:7])
        upto = today if (yy, mm) == (today.year, today.month) else None
        total = 0
        for uid in uids:
            cut = upto
            if uid in left_on:
                last = left_on[uid] - timedelta(days=1)
                cut = min(cut, last) if cut else last
            if cut and cut < date(yy, mm, 1):
                continue
            total += _workdays_in_month(yy, mm, cut)
        return total * WORK_HOURS

    # Per-month one-person available hours — lets the frontend simulate headcount
    workhours = []
    for mo in months:
        yy, mm = int(mo[:4]), int(mo[5:7])
        upto = today if (yy, mm) == (today.year, today.month) else None
        workhours.append(round(_workdays_in_month(yy, mm, upto) * WORK_HOURS, 1))

    capacity, hours_out, people = {}, {}, {}
    for g in CAPACITY_GROUPS:
        capacity[g], hours_out[g], people[g] = [], [], []
        for mo in months:
            avail = month_avail(mo, active[g][mo])
            capacity[g].append(round(hours[g][mo] / avail * 100, 1) if avail > 0 else None)
            hours_out[g].append(round(hours[g][mo], 1))
            people[g].append(len(active[g][mo]))
    capacity["All"], hours_out["All"], people["All"] = [], [], []
    for i, mo in enumerate(months):
        total_h = sum(hours[g][mo] for g in CAPACITY_GROUPS)
        everyone = set().union(*(active[g][mo] for g in CAPACITY_GROUPS))
        n = len(everyone)
        avail = month_avail(mo, everyone)
        capacity["All"].append(round(total_h / avail * 100, 1) if avail > 0 else None)
        hours_out["All"].append(round(total_h, 1))
        people["All"].append(n)

    services = ["Design", "Multi", "IPM", "Email", "Other"]
    counts = {s: [] for s in services}
    count_totals = []
    for mo in months:
        per = {s: 0 for s in services}
        for tid, name in tasks_by_month[mo].items():
            per[SERVICE_ROLLUP.get(categorize_todo(name or ""), "Other")] += 1
        for s in services:
            counts[s].append(per[s])
        count_totals.append(sum(per.values()))

    return {"months": months, "capacity": capacity, "hours": hours_out,
            "people": people, "workhours": workhours,
            "counts": counts, "count_totals": count_totals,
            "current_month_partial": True, "generated_at": time.time()}


@app.get("/api/analytics/capacity")
async def api_capacity_analytics(refresh: int = 0):
    cached = store.cache_get("capacity_analytics_v3")
    if cached and not refresh:
        return cached
    data = await _compute_capacity_analytics()
    store.cache_set("capacity_analytics_v3", data, ttl_seconds=6 * 3600)
    return data


async def _compute_timesheets(week_offset: int) -> dict:
    """Read-only daily timesheet per designer, Mon-Fri, sourced straight
    from Everhour's own time records (eh.get_user_time_records) — the
    same call already used for the capacity chart, just bucketed by day
    instead of by month. This is deliberately the same ground truth
    Everhour's own Team Timesheet page reads, so the two can never
    actually disagree (confirmed 2026-09-22: an apparent Dexter
    discrepancy turned out to be a different metric entirely — a
    per-task lifetime total, not a per-day total — not a real sync bug).
    A time record's `task` is None for non-task entries (PTO, "Misc",
    "Lunch", etc. logged as a plain comment instead)."""
    monday = date.fromisoformat(_week_start(date.today() + timedelta(weeks=week_offset)))
    friday = monday + timedelta(days=4)
    day_isos = [(monday + timedelta(days=i)).isoformat() for i in range(5)]

    async def fetch_one(d: dict) -> dict:
        records = await eh.get_user_time_records(d["eh_id"], monday.isoformat(), friday.isoformat())
        days = {dt: {"hours": 0.0, "tasks": {}} for dt in day_isos}
        for r in records:
            rdate = r.get("date")
            bucket = days.get(rdate)
            hrs = round((r.get("time") or 0) / 3600, 2)
            if not bucket or hrs <= 0:
                continue
            task = r.get("task")
            label = (task or {}).get("name") or r.get("comment") or "(unlabeled)"
            url = (task or {}).get("url")
            entry = bucket["tasks"].setdefault(label, {"hours": 0.0, "url": url})
            entry["hours"] = round(entry["hours"] + hrs, 2)
            bucket["hours"] = round(bucket["hours"] + hrs, 2)
        for dt in days:
            days[dt]["tasks"] = sorted(
                [{"name": k, **v} for k, v in days[dt]["tasks"].items()],
                key=lambda t: -t["hours"])
        week_total = round(sum(v["hours"] for v in days.values()), 2)
        return {"bc_id": d["bc_id"], "name": d["name"], "avatar": d.get("avatar"),
                "color": d.get("color"), "days": days, "week_total": week_total}

    results = await asyncio.gather(*[fetch_one(d) for d in DESIGNERS])
    return {"week_start": monday.isoformat(), "week_end": friday.isoformat(),
            "days": day_isos, "designers": list(results)}


@app.get("/api/timesheets")
async def api_timesheets(week_offset: int = 0, refresh: int = 0):
    # Cached briefly (Everhour rate-limits under load, same concern
    # documented elsewhere in this app) — short enough to stay close to
    # real-time for a "did they log today" check, long enough that
    # switching tabs or weeks repeatedly doesn't hammer Everhour.
    cache_key = f"timesheets_{week_offset}"
    cached = store.cache_get(cache_key)
    if cached and not refresh:
        return cached
    data = await _compute_timesheets(week_offset)
    store.cache_set(cache_key, data, ttl_seconds=300)
    return data


# Basecamp project names already carry "(tier)(AM initials)" as a suffix —
# e.g. "Franklin Family Dental-TN(1)(BW)" — the same tagging cleanClient()
# in shared.js strips for display. This is a search, not an end anchor, so
# it still finds the tag on the rare name with something trailing after it
# (e.g. "Mirror Lake - GDP (1)(TS) (WF)"). Internal/personal buckets (DR
# Team: Creative, Teammate: X, Marketing: Digital Resource) never match,
# which is exactly how "is this a real client" gets decided below — no
# separate exclusion list needed.
_TIER_AM_RE = re.compile(r"\((\d+\+?)\)\(([A-Z]+)\)")
_CLIENT_SUFFIX_RE1 = re.compile(r"\s*\(\d+\+?\)\([A-Z]+\)\s*$")
_CLIENT_SUFFIX_RE2 = re.compile(r"\s*\(\d+\+?\)\s*$")


def _clean_client_name(bucket_name: str) -> str:
    s = bucket_name or ""
    s = _CLIENT_SUFFIX_RE1.sub("", s)
    s = _CLIENT_SUFFIX_RE2.sub("", s)
    return s.strip()


_BC_URL_PREFIX_RE = re.compile(r"^(.+/buckets/\d+)/todos/\d+")


def _build_client_todo_groups() -> dict[str, dict]:
    """Every real client's todos, grouped and Basecamp-URL-backfilled.
    Shared by /api/analytics/clients (which returns this almost as-is) and
    /api/analytics (which only needs the flat todo_id -> url map out of
    it, for linking Completions table titles).

    Sources one todo-level map first (historical completions, then live
    active/unassigned data overwriting by id) so a task is never counted
    or hour-summed twice even if it briefly appears in both.

    Historical completions never had a Basecamp URL stored (only the live
    active/unassigned data does), so a completed task from a client with
    no currently active work has no way to construct one — those render
    as plain text on the frontend rather than a broken link. For a client
    that DOES still have live work, its bucket_id doesn't change over
    time, so the URL prefix from any one live task is reused to build a
    real, correct link for that client's other, otherwise URL-less,
    completed tasks too."""
    todos_by_id: dict[str, dict] = {}
    for row in store.get_analytics_completions():
        todos_by_id[str(row.get("todo_id"))] = {
            "bucket_name": row.get("client_name"),
            "title": row.get("title"),
            "url": None,
            "hours": row.get("logged_hours") or 0,
        }
    for d in _cached_data.get("designers", []):
        for t in d.get("todos", []):
            todos_by_id[str(t["id"])] = {
                "bucket_name": t.get("bucket_name"),
                "title": t.get("title"),
                "url": t.get("url"),
                "hours": t.get("logged") or 0,
            }
    for t in _cached_data.get("unassigned", []):
        todos_by_id.setdefault(str(t["id"]), {
            "bucket_name": t.get("bucket_name"),
            "title": t.get("title"),
            "url": t.get("url"),
            "hours": 0,
        })

    clients: dict[str, dict] = {}
    for tid, info in todos_by_id.items():
        bn = info["bucket_name"]
        m = _TIER_AM_RE.search(bn or "")
        if not m:
            continue
        name = _clean_client_name(bn)
        c = clients.setdefault(name, {
            "name": name, "tier": m.group(1), "am": m.group(2),
            "hours": 0.0, "project_count": 0, "todos": [],
        })
        c["hours"] += info["hours"] or 0
        c["project_count"] += 1
        c["todos"].append({"id": tid, "title": info["title"], "url": info["url"]})

    for c in clients.values():
        prefix = next((_BC_URL_PREFIX_RE.match(t["url"]).group(1)
                        for t in c["todos"] if t["url"] and _BC_URL_PREFIX_RE.match(t["url"])), None)
        if prefix:
            for t in c["todos"]:
                if not t["url"]:
                    t["url"] = f"{prefix}/todos/{t['id']}"
        c["todos"].sort(key=lambda t: (t["title"] or "").lower())

    return clients


@app.get("/api/analytics/intake")
async def api_analytics_intake(days: int = 0):
    """Every to-do handed to Creative (creative_intake), newest first.
    days=0 means all history. A category you've since corrected on the
    To Delegate row wins over the one logged at intake."""
    since = time.time() - days * 86400 if days > 0 else 0
    overrides = store.get_all_overrides()
    rows = store.get_creative_intake(since)
    for r in rows:
        cat = (overrides.get(r["todo_id"]) or {}).get("category")
        if cat:
            r["category"] = cat
        r["day"] = datetime.fromtimestamp(r["assigned_at"], EST).date().isoformat()
    return {"rows": rows, "backfilled": bool(store.get_token(INTAKE_BACKFILL_MARKER)),
            "categories": CATEGORIES}


@app.get("/api/analytics/clients")
async def api_analytics_clients():
    """Per-client rollup for the Analytics tab: tier + AM (parsed from the
    Basecamp project name), total hours logged, distinct project count,
    and the list of project titles themselves (for the expand-per-client
    view). Spend isn't tracked anywhere in Basecamp or this app's own data
    — it lives in Salesforce/DR Pulse. Richard's call (2026-08-24): ship
    this without it for now and wire spend in later once that's reachable
    again; the column is included as null so the frontend can render it as
    "pending" rather than needing a shape change later."""
    out = [{**c, "hours": round(c["hours"], 1), "spend": None} for c in _build_client_todo_groups().values()]
    out.sort(key=lambda c: c["hours"], reverse=True)
    return out


@app.get("/api/former-team")
async def api_former_team():
    return [{k: d[k] for k in ("name", "bc_id", "color", "avatar", "left_on")} for d in FORMER_DESIGNERS]


def _former_history(bc_id: str) -> list | None:
    if not any(str(d["bc_id"]) == str(bc_id) for d in FORMER_DESIGNERS):
        return None
    rows = [r for r in store.get_analytics_completions() if str(r.get("designer_bc_id")) == str(bc_id)]
    archive_urls = {a["todo_id"]: a["url"] for a in store.get_completed_todos(str(bc_id), days=3650) if a.get("url")}
    out = []
    for r in rows:
        out.append({
            "todo_id": r.get("todo_id"), "title": r.get("title"), "client": r.get("client_name"),
            "category": r.get("category"), "est_hours": r.get("est_hours"),
            "logged_hours": r.get("logged_hours"), "hdd": r.get("hdd"),
            "completed": datetime.fromtimestamp(r["recorded_at"], EST).date().isoformat() if r.get("recorded_at") else None,
            "url": r.get("url") or archive_urls.get(str(r.get("todo_id"))),
        })
    return out


@app.get("/api/former-team/{bc_id}/history")
async def api_former_history(bc_id: str):
    rows = _former_history(bc_id)
    return Response(status_code=404) if rows is None else rows


@app.get("/api/former-team/{bc_id}/history.csv")
async def api_former_history_csv(bc_id: str):
    import csv, io
    rows = _former_history(bc_id)
    if rows is None:
        return Response(status_code=404)
    name = next(d["name"] for d in FORMER_DESIGNERS if str(d["bc_id"]) == str(bc_id))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Completed", "Client", "Task", "Category", "EST hours", "Logged hours", "HDD", "Basecamp link"])
    for r in sorted(rows, key=lambda r: r["completed"] or "", reverse=True):
        w.writerow([r["completed"], r["client"], r["title"], r["category"], r["est_hours"],
                    r["logged_hours"], r["hdd"], r["url"]])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}-task-history.csv"'})


@app.get("/api/analytics")
async def api_analytics():
    completions = store.get_analytics_completions()
    # Every completion's own real Basecamp url now gets captured directly
    # from Everhour at the moment it's detected (see _fresh_task_snapshot)
    # and backfilled for historical rows by /api/analytics/reconcile-
    # logged-hours — that's the real, exact url for that exact task. The
    # client-group borrow-a-sibling's-url trick (_build_client_todo_groups,
    # still used by /api/analytics/clients) is only a fallback here now,
    # for whatever's still missing one (not yet reconciled, or genuinely
    # gone from Everhour with no better source).
    missing = [row for row in completions if not row.get("url")]
    if missing:
        url_by_todo_id = {
            t["id"]: t["url"]
            for c in _build_client_todo_groups().values()
            for t in c["todos"]
        }
        for row in missing:
            row["url"] = url_by_todo_id.get(str(row.get("todo_id")))

    return {
        "completions":       completions,
        "weekly_snapshots":  store.get_analytics_weekly_snapshots(),
        "queue_time":        store.get_analytics_queue_time(),
        "category_volume":   store.get_analytics_category_volume(),
    }


@app.get("/api/test")
async def api_test():
    return {
        "authenticated": bool(store.get_token("access_token")),
        "data_loaded": "designers" in _cached_data,
        "designer_count": len(_cached_data.get("designers", [])),
        "unassigned_count": len(_cached_data.get("unassigned", [])),
        "refreshing": _refresh_running,
        "stale": _cache_is_stale(),
    }


# ---------------------------------------------------------------------------
# SSE — push notification when refresh completes
# ---------------------------------------------------------------------------

@app.get("/api/stream")
async def sse_stream():
    q: asyncio.Queue = asyncio.Queue(maxsize=10)
    _sse_clients.append(q)

    async def generator():
        yield f"event: init\ndata: {json.dumps({'ts': _cached_data.get('last_updated', 0), 'refreshing': _refresh_running})}\n\n"
        try:
            while True:
                msg = await asyncio.wait_for(q.get(), timeout=30)
                yield msg
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        finally:
            if q in _sse_clients:
                _sse_clients.remove(q)

    return StreamingResponse(generator(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------------------
# Frontend
# ---------------------------------------------------------------------------

class NoCacheStaticFiles(StaticFiles):
    """Force revalidation on every request. Without this, browsers apply
    heuristic caching to JS/CSS with no explicit Cache-Control header —
    a tab left open across a deploy silently keeps running stale code
    (this bit us: a shipped feature was invisible until a hard refresh)."""
    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        return resp


app.mount("/static", NoCacheStaticFiles(directory="static"), name="static")


@app.get("/", response_class=HTMLResponse)
async def root():
    with open("static/index.html") as f:
        return HTMLResponse(f.read(), headers={"Cache-Control": "no-cache, must-revalidate"})

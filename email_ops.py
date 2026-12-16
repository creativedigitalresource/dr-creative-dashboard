"""Email clients — campaign tracking against the Email Marketing SOP.

Added 2026-12-01 after Debi left and her email clients were split across
Lezly, Gaby, Maria C and Pilar. Read-only: reads each client's email to-do
lists in Basecamp, figures out where every campaign is from the phase tag in
its title ([PLAN] → [COPY & DESIGN] → [REVIEW] → [REVIEW TEST EMAIL] →
[SEND] → [REPORT]), and works the SOP timeline backwards from the send date.
Never writes to Basecamp.

SOP (Basecamp bucket 35685312, documents/10478175282), counted back from the
target send date:
  - client approval at least 5 days before the send
  - client test due 7–10 business days before approval (we use 7)
  - build due 1 business day before the client test
  - copy + design due 3 business days before the client test
  - report 2 weeks after the send
"""
import asyncio, re, time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import store, basecamp as bc
from parsers import parse_comment_due, parse_comment_send, parse_hdd, hdd_is_current

EST = ZoneInfo("America/New_York")
CACHE_KEY = "email_ops_v4"
CACHE_TTL = 900  # 15 minutes; these lists change a few times a day at most

SOP_URL = "https://app.basecamp.com/5471057/buckets/35685312/documents/10478175282"
TEST_BEFORE_APPROVAL_BD = 7
BUILD_BEFORE_TEST_BD = 1
DESIGN_BEFORE_TEST_BD = 3
START_BEFORE_DESIGN_BD = 5   # when work on the next send should start
DUE_SOON_BD = 2
STALE_DUE_DAYS = 14

# Seeded from each client's handoff brief (Nov 2026). The brief in Basecamp
# stays the source of truth; this is the summary the dashboard shows.
# Send rules:
#   nth_weekday  — e.g. 1st Wednesday (weekday: Mon=0)
#   day_of_month — a fixed day (or "by" day for windows like "first two weeks")
#   last_weekday — last business day of the month
#   series       — a fixed run of dates (drips), tied to one to-do
EMAIL_CLIENTS = [
    {
        "key": "debthelper", "name": "DebtHelper", "bucket": 35753309,
        "designer_bc_id": 45896266, "am": "Tiffany", "esp": "ActiveCampaign",
        "approver": "client", "approval_lead_days": 5, "report_days": 30,
        "brief_todo": 10453379497,
        "lists": [{"id": 9385870802}],
        "sends": [
            {"key": "newsletter", "label": "Newsletter", "match": None,
             "rule": {"type": "nth_weekday", "n": 1, "weekday": 2}, "rule_label": "1st Wednesday"},
        ],
        "rules": [
            "About 32,500 contacts (Monthly Newsletter + DMP Enrolled lists)",
            "Send in 4 batches by engagement, spread across the send day",
            "Client approval about 5 days before the send, earlier around holidays",
            "Report about a month after the send, 4 batches combined into one email",
            "Follow the Do's and Don'ts doc; \"Book an Appointment\" link in the footer",
        ],
    },
    {
        "key": "itech", "name": "iTech Palm Beach", "bucket": 35754079,
        "designer_bc_id": 45896266, "am": "Karinna", "esp": "Mailjet",
        "approver": "client", "approval_lead_days": 5, "report_days": 14,
        "brief_todo": 10476541075,
        "lists": [{"id": 9385905571}],
        "sends": [
            {"key": "usedletter", "label": "Usedletter", "match": r"usedletter",
             "rule": {"type": "nth_weekday", "n": 1, "weekday": 1}, "rule_label": "1st week of the month"},
            {"key": "ty", "label": "TY Email", "match": r"\bty\b|thank you",
             "rule": {"type": "day_of_month", "day": 14}, "rule_label": "First two weeks (list posted on the 1st)",
             "approval_lead_days": 0, "no_client_test": True,
             "actions": {0: "Clean last month's customer list and upload it", 1: "Duplicate last month's TY email and update it"}},
        ],
        "rules": [
            "Device models, specs and prices must match exactly, in text and images",
            "Use the latest price list; computers first",
            "Holiday emails must send before the holiday",
            "West Palm Beach only (other locations closed)",
            "TY Email: Ninoska posts last month's customer list on the 1st; clean it, upload, duplicate last month's email",
        ],
    },
    {
        "key": "bagels", "name": "Bagels With Deli", "bucket": 35756002,
        "designer_bc_id": 46567979, "am": "Matteo", "esp": None,
        "approver": "client", "approval_lead_days": 5, "report_days": 14,
        "brief_todo": None,
        "lists": [{"id": 9287398347}],
        "sends": [
            {"key": "newsletter", "label": "Newsletter", "match": None,
             "rule": {"type": "day_of_month", "day": 8}, "rule_label": "Early month (estimated from past sends)",
             "estimated": True},
        ],
        "rules": [],
    },
    {
        "key": "petplaybook", "name": "Pet Playbook", "bucket": 47626299,
        "designer_bc_id": 46567979, "am": "Jackie", "esp": "Mailchimp",
        "approver": "client", "approval_lead_days": 5, "report_days": 14,
        "brief_todo": 10480006703,
        "lists": [{"id": 10112760160}, {"id": 9974723643}, {"id": 9974723647}, {"id": 9974723664},
                  {"id": 9974723570, "filter": r"newsletter|email|mailchimp"}],
        "sends": [
            {"key": "promo", "label": "Promotional", "match": r"promo",
             "rule": {"type": "day_of_month", "day": 15}, "rule_label": "Monthly (date set with Jackie)",
             "estimated": True},
            {"key": "newsletter", "label": "Newsletter", "match": r"newsletter",
             "rule": {"type": "day_of_month", "day": 15}, "rule_label": "Monthly, starts December",
             "estimated": True, "starts": "2026-12-01"},
        ],
        "rules": [
            "Approvals go through Jackie (founders: Michelle Rosen and Sandy)",
            "Document every approval in Basecamp; this client has reopened approvals before",
            "Automations (Free Trial Welcome, Review Request, Reactivation 1-2) go live after the app connects to Mailchimp",
        ],
    },
    {
        "key": "stretchzone", "name": "Stretch Zone WPB", "bucket": 35755578,
        "designer_bc_id": 52471282, "am": "Matteo", "esp": "MyEmma",
        "approver": "internal", "approver_name": "Matteo", "approval_lead_days": 5, "report_days": 14,
        "brief_todo": 10480293019,
        "lists": [{"id": 8599131643}],
        "sends": [
            {"key": "newsletter", "label": "Newsletter", "match": None,
             "rule": {"type": "day_of_month", "day": 15}, "rule_label": "Monthly (send time from MyEmma Insights)",
             "estimated": True},
        ],
        "rules": [
            "Matteo approves internally; no client test email",
            "Built from a Stretch Zone corporate blog post (DR writes the email, not the blog)",
            "Content reviews copy: PDD 1 business day, HDD 2; no reply by HDD means proceed",
            "Never use the word \"pain\"; say \"tension relief\"",
            "Audience: \"Engaged Audience\"; full WPB segment for promos/holidays; never \"DNR Prospects\"",
            "CTA: \"Book Your Free Stretch\". Shay is a part owner, quality matters more than usual",
        ],
    },
    {
        "key": "drmarketing", "name": "DR Marketing", "bucket": 35687126,
        "designer_bc_id": 52991964, "am": "Richard", "esp": "HubSpot",
        "approver": "internal", "approver_name": "Richard", "approval_lead_days": 5, "report_days": 14,
        "brief_todo": None,
        "lists": [{"id": 7983480255}, {"id": 10484219264}, {"id": 10484218892},
                  {"id": 7983465284}, {"id": 7983454922, "filter": r"list clean"}],
        "sends": [
            {"key": "newsletter", "label": "Above the Scroll newsletter", "match": r"newsletter|above the scroll",
             "rule": {"type": "last_weekday"}, "rule_label": "Monthly, by the end of the month"},
            {"key": "partner_drip", "label": "Partner Drip 2027", "match": None, "todo_id": 10484219610,
             "rule": {"type": "series", "start": "2027-01-08", "end": "2027-06-25", "every_days": 14},
             "rule_label": "13 emails, every other Friday, Jan 8 - Jun 25"},
        ],
        "rules": [
            "Richard approves",
            "Newsletter sections: topic of the month, 2-3 blogs, DR Pulse, DR Command, team/culture",
            "Monthly HubSpot list cleaning (DR HubSpot List Cleaning skill)",
        ],
    },
]

PHASES = ["Plan", "Copy & design", "Internal review", "Client review", "Approved", "Scheduled", "Report"]
_PHASE_ACTION = {
    0: "Plan the topic and write copy (DR Email Builder)",
    1: "Finish copy and design",
    2: "Build and send the review page",
    3: "Follow up on approval",
    4: "Schedule the send",
    5: "Confirm it sent, then move to [REPORT]",
    6: "Pull the report (DR Email Report)",
}

_MONTHS = ["january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december"]
_MONTH_RE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\b", re.I)
_TAG_RE = re.compile(r"\[([^\]]+)\]")
_TARGET_RE = re.compile(r"TARGET SEND DATE[^0-9]{0,40}?(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", re.I)
_TITLE_DATE_RE = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])")
_TEMPLATE_RE = re.compile(r"MM/DD|Campaign Name|\[year\]", re.I)
_HOLD_RE = re.compile(r"PAUSED|ON[- ]HOLD|PENDING (CLIENT )?APP", re.I)


def _today() -> date:
    return datetime.now(EST).date()


# ---- business-day math (weekends only; holidays are a judgment call the
# brief rules already call out) ----
def _add_bd(d: date, n: int) -> date:
    step = 1 if n >= 0 else -1
    left = abs(n)
    while left:
        d += timedelta(days=step)
        if d.weekday() < 5:
            left -= 1
    return d


def _prev_bd(d: date) -> date:
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _bd_between(a: date, b: date) -> int:
    """Business days from a to b (negative when b is before a)."""
    if a == b:
        return 0
    sign = 1 if b > a else -1
    lo, hi = (a, b) if b > a else (b, a)
    n, d = 0, lo
    while d < hi:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return sign * n


def _nearest_year(month: int, day: int = 1, today: date | None = None) -> int:
    today = today or _today()
    best = None
    for y in (today.year - 1, today.year, today.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if best is None or abs((d - today).days) < abs((best - today).days):
            best = d
    return best.year if best else today.year


def _rule_date(rule: dict, year: int, month: int) -> date | None:
    t = rule.get("type")
    if t == "nth_weekday":
        d = date(year, month, 1)
        while d.weekday() != rule["weekday"]:
            d += timedelta(days=1)
        return d + timedelta(weeks=rule.get("n", 1) - 1)
    if t == "day_of_month":
        return _prev_bd(date(year, month, min(rule["day"], 28)))
    if t == "last_weekday":
        nxt = date(year + (month == 12), month % 12 + 1, 1)
        return _prev_bd(nxt - timedelta(days=1))
    return None


def _series_dates(rule: dict) -> list:
    out, d = [], date.fromisoformat(rule["start"])
    end = date.fromisoformat(rule["end"])
    while d <= end:
        out.append(d)
        d += timedelta(days=rule.get("every_days", 14))
    return out


def _milestones(send: date, client: dict, send_cfg: dict | None) -> dict:
    lead = (send_cfg or {}).get("approval_lead_days", client.get("approval_lead_days", 5))
    approval = _prev_bd(send - timedelta(days=lead))
    if (send_cfg or {}).get("no_client_test"):
        test = approval
    else:
        test = _add_bd(approval, -TEST_BEFORE_APPROVAL_BD)
    return {
        "start": _add_bd(_add_bd(test, -DESIGN_BEFORE_TEST_BD), -START_BEFORE_DESIGN_BD).isoformat(),
        "design": _add_bd(test, -DESIGN_BEFORE_TEST_BD).isoformat(),
        "build": _add_bd(test, -BUILD_BEFORE_TEST_BD).isoformat(),
        "test": test.isoformat(),
        "approval": approval.isoformat(),
        "send": send.isoformat(),
        "report": (send + timedelta(days=client.get("report_days", 14))).isoformat(),
    }


def _phase_of(title: str) -> tuple[int | None, str | None]:
    """Most advanced recognised phase among the title's [TAGS]."""
    best, best_tag = None, None
    for raw in _TAG_RE.findall(title):
        tag = raw.upper().strip()
        p = None
        if "REPORT" in tag:
            p = 6
        elif "TEST EMAIL" in tag or "PENDING CLIENT" in tag or "CLIENT REVIEW" in tag:
            p = 3
        elif "SCHEDULED" in tag or tag in ("SEND", "SENT"):
            p = 5
        elif tag.startswith("APPROVED") and "OPEN TO-DO" not in tag:
            p = 4
        elif "REVIEW" in tag or tag == "QA":
            p = 2
        elif any(k in tag for k in ("DESIGN", "COPY", "BUILD")):
            p = 1
        elif tag in ("PLAN", "LIST") or tag.startswith("PLAN"):
            p = 0
        if p is not None and (best is None or p > best):
            best, best_tag = p, raw.strip()
    return best, best_tag


def _month_of(title: str) -> int | None:
    m = _MONTH_RE.search(title)
    return _MONTHS.index(m.group(1).lower()) + 1 if m else None


def _send_for(client: dict, title: str):
    sends = [s for s in client["sends"] if s["rule"]["type"] != "series"]
    for s in sends:
        if s.get("match") and re.search(s["match"], title, re.I):
            return s
    catch_all = [s for s in sends if not s.get("match")]
    return catch_all[0] if catch_all else None


def _parse_date(m, month_hint: int | None, ref: date) -> date | None:
    mo, dy = int(m.group(1)), int(m.group(2))
    yr = m.group(3) if m.lastindex and m.lastindex >= 3 else None
    try:
        if yr:
            yr = int(yr)
            return date(yr + 2000 if yr < 100 else yr, mo, dy)
        return date(_nearest_year(mo, dy, ref), mo, dy)
    except ValueError:
        return None


def _target_send(todo: dict, client: dict, send_cfg, month: int | None, ref: date):
    """(date, source) — description's TARGET SEND DATE, else a date in the
    title, else the client's cadence rule for the month in the title. The
    year comes from when the to-do was created (ref), so last January's
    finished campaign never reads as next January's."""
    desc = re.sub(r"<[^>]+>", " ", todo.get("description") or "")
    m = _TARGET_RE.search(desc)
    if m:
        d = _parse_date(m, month, ref)
        if d:
            return d, "to-do"
    title = todo.get("title") or ""
    for m in _TITLE_DATE_RE.finditer(title):
        before = title[max(0, m.start() - 6):m.start()].upper()
        if "DD" in before:  # "(HDD: 2/3)" is a due date, not the send
            continue
        d = _parse_date(m, month, ref)
        if d:
            return d, "title"
        break
    if month and send_cfg:
        d = _rule_date(send_cfg["rule"], _nearest_year(month, 15, ref), month)
        if d:
            return d, "cadence"
    return None, None


def _clean_title(title: str) -> str:
    """'[review] - December Usedletter - "A Gift" ➡️ (HDD: 11/6)' →
    'December Usedletter: A Gift'. The phase and due date show elsewhere."""
    t = _TAG_RE.sub(" ", title)
    t = re.sub(r"\((?:[HP]DD|EST|REVS?)[^)]*\)", " ", t, flags=re.I)
    t = re.sub(r"[\u2190-\u21ff\u2b00-\u2bff\u2700-\u27bf\ufe0f\U0001F300-\U0001FAFF]", " ", t)
    t = re.sub(r"[\"\u201c\u201d]", "", t)
    parts = [p.strip(" -:|\u2013") for p in re.split(r"\s[-\u2013|]\s", t) if p.strip(" -:|\u2013")]
    t = ": ".join(parts[:2]) + ("" if len(parts) <= 2 else " (" + ", ".join(parts[2:]) + ")")
    return re.sub(r"\s{2,}", " ", t).strip(" -:") or title.strip()


def _person_names(people) -> list:
    return [p.get("name", "").split(" ")[0] for p in (people or [])]


def _status(milestone: date | None, today: date) -> str:
    if not milestone:
        return "no_dates"
    if milestone < today:
        return "behind"
    if _bd_between(today, milestone) <= DUE_SOON_BD:
        return "due_soon"
    return "on_track"


def _build_campaign(todo: dict, client: dict, designer_bc_id: int, today: date) -> dict:
    title = todo.get("title") or ""
    phase, tag = _phase_of(title)
    month = _month_of(title)
    send_cfg = _send_for(client, title)
    # Year reference: open work is current, so nearest to today. A finished
    # one is read relative to when it was finished. (Not created_at: the
    # quarterly campaign to-dos are all created from a template in January.)
    ref = today
    if todo.get("completed"):
        done_at = ((todo.get("completion") or {}).get("created_at") or todo.get("updated_at") or "")[:10]
        if done_at:
            ref = date.fromisoformat(done_at) - timedelta(days=20)
    target, target_src = _target_send(todo, client, send_cfg, month, ref)
    # A send date set or moved in the comments is newer than the brief,
    # the title or the cadence, so it wins (Richard, 2026-12-08: DebtHelper
    # was rescheduled in the thread and still read as unsent).
    if not todo.get("completed"):
        moved, _ = parse_comment_send(todo.get("_comments") or [])
        if moved:
            target, target_src = date.fromisoformat(moved), "comment"
    if month is None and target_src != "to-do" and not (send_cfg and send_cfg.get("match")
                                                       and re.search(send_cfg["match"], title, re.I)):
        # No month, no send date, no send keyword: a call or admin to-do
        # that happens to carry a [TAG], not a campaign.
        phase, tag, target, target_src, send_cfg = None, None, None, None, None
    on_hold = bool(_HOLD_RE.search(title))
    # A send date guessed from past sends isn't a deadline anyone agreed to:
    # nothing is called late or "send passed" off it, only flagged to check.
    date_estimated = bool(target_src == "cadence" and send_cfg and send_cfg.get("estimated"))
    ms = _milestones(target, client, send_cfg) if target else None
    # The to-do's own due_on is never the deadline (it's when the work is
    # scheduled). The real due date is an open sub-task's due date, else a
    # deadline set in the comments (read in context), else an HDD in the title.
    step_dues = [s["due_on"] for s in todo.get("steps") or [] if not s.get("completed") and s.get("due_on")]
    if step_dues:
        due_iso, due_src = min(step_dues), "step"
    else:
        due_iso, _ = parse_comment_due(todo.get("_comments") or [])
        due_src = "comment" if due_iso else None
        if not due_iso:
            due_iso = parse_hdd(title)
            if not hdd_is_current(due_iso, todo.get("_comments") or []):
                due_iso = None
            due_src = "title" if due_iso else None
    # A comment or title date long past belonged to an earlier phase (the
    # copy deadline on a to-do that's now in [REPORT]), not to today's work
    if due_src in ("comment", "title") and (today - date.fromisoformat(due_iso)).days > STALE_DUE_DAYS:
        due_iso, due_src = None, None
    due = date.fromisoformat(due_iso) if due_iso else None
    internal = client.get("approver") == "internal"
    flags = []

    next_label, next_date = None, None
    if phase is not None and ms:
        if phase <= 1:
            next_label, next_date = "Copy + design due", ms["design"]
        elif phase == 2:
            next_label, next_date = ("Review page to " + client.get("approver_name", "AM")) if internal else "Client test due", ms["test"]
        elif phase == 3:
            next_label, next_date = ("%s approval due" % client.get("approver_name")) if internal else "Client approval due", ms["approval"]
        elif phase in (4, 5):
            next_label, next_date = "Send", ms["send"]
        else:
            rep = max(date.fromisoformat(ms["report"]), due) if due else date.fromisoformat(ms["report"])
            next_label, next_date = "Report due", rep.isoformat()
    if not next_date and due:
        next_label, next_date = "Due", due.isoformat()

    nd = date.fromisoformat(next_date) if next_date else None
    status = _status(nd, today)
    if on_hold:
        status = "on_hold"
    elif phase is not None and phase < 5 and target and target < today:
        status = "behind" if date_estimated else "send_passed"
    if _TEMPLATE_RE.search(title):
        flags.append("Template not filled in")
    if not due:
        flags.append("No due date")
    elif (today - due).days > STALE_DUE_DAYS:
        flags.append("Due date is stale (%s)" % due.strftime("%-m/%-d"))
    if phase is not None and phase < 6 and target and ms and due and due > date.fromisoformat(ms["approval"]) and phase < 4:
        flags.append("Due date is after the approval deadline")

    assignee_ids = [p.get("id") for p in todo.get("assignees") or []]
    # An open step assigned to the designer puts the ball with them, even
    # when the parent to-do is assigned to the AM or Richard
    step_ids = [p.get("id") for st in todo.get("steps") or [] if not st.get("completed")
                for p in st.get("assignees") or []]
    if designer_bc_id in step_ids and designer_bc_id not in assignee_ids:
        assignee_ids = assignee_ids + [designer_bc_id]
    steps = []
    for s in todo.get("steps") or []:
        steps.append({"title": s.get("title"), "due_on": s.get("due_on"), "completed": s.get("completed"),
                      "assignees": _person_names(s.get("assignees"))})
    open_steps = [s for s in steps if not s["completed"] and s["due_on"]]
    if phase is None and open_steps and not on_hold:
        s0 = min(open_steps, key=lambda s: s["due_on"])
        next_label, next_date = s0["title"], s0["due_on"]
        status = _status(date.fromisoformat(next_date), today)

    action = ((send_cfg or {}).get("actions") or {}).get(phase, _PHASE_ACTION.get(phase)) if phase is not None else None
    if phase == 3:
        action = ("Waiting on %s's approval" % client.get("approver_name")) if internal else "Waiting on client approval: follow up with " + client["am"]
    if phase == 2 and internal:
        action = "Build and send the review page to " + client.get("approver_name", "the AM")
    names = _person_names(todo.get("assignees"))
    if names and designer_bc_id not in assignee_ids and phase != 3:
        action = "With " + ", ".join(names)
    # Who the ball is with when it isn't the designer: the client (or the
    # internal approver) during review, or whoever the to-do is assigned to.
    waiting_on = None
    if phase == 3:
        waiting_on = client.get("approver_name") if internal else "Client"
    elif names and designer_bc_id not in assignee_ids:
        waiting_on = ", ".join(names)
    if on_hold:
        action = "On hold"
        waiting_on = None
    undated = not next_date and not target
    return {
        "id": todo["id"], "title": title, "url": todo.get("app_url"),
        "client": client["name"], "client_key": client["key"],
        "kind": "campaign" if (phase is not None or (month and send_cfg)) else "task",
        "phase": phase, "phase_label": PHASES[phase] if phase is not None else None, "tag": tag,
        "send_key": send_cfg["key"] if send_cfg else None,
        "send_label": send_cfg["label"] if send_cfg else None,
        "month": month, "target_send": target.isoformat() if target else None, "target_source": target_src,
        "date_estimated": date_estimated,
        "milestones": ms, "due_on": todo.get("due_on"),
        "due": due_iso, "due_source": due_src,
        "next_label": next_label, "next_date": next_date, "status": status, "flags": flags,
        "action": action, "waiting_on": waiting_on,
        "clean_title": ("%s %s (template not filled in)" % (_MONTHS[month - 1].title(), send_cfg["label"] if send_cfg else "email")
                        if _TEMPLATE_RE.search(title) and month else _clean_title(title)),
        "updated_at": (todo.get("updated_at") or "")[:10] or None, "completed": bool(todo.get("completed")),
        "assignees": _person_names(todo.get("assignees")),
        "with_designer": designer_bc_id in assignee_ids,
        "unassigned": not assignee_ids,
        "on_hold": on_hold, "undated": undated,
        "send_ym": target.isoformat()[:7] if target else None,
        "steps": steps,
    }


async def _get_all(path: str, max_pages: int = 3) -> list:
    out = []
    for page in range(1, max_pages + 1):
        res = await bc._get(path, {"page": page} if page > 1 else None)
        if not res:
            break
        out.extend(res)
        if len(res) < 15:
            break
    return out


async def _list_todos(bucket: int, list_id: int) -> list:
    """Open todos plus the most recent page of completed ones, for the list
    and every group inside it (quarters live in groups)."""
    base = f"/buckets/{bucket}/todolists"
    groups = await bc._get(f"{base}/{list_id}/groups.json") or []
    ids = [list_id] + [g["id"] for g in groups]
    results = await asyncio.gather(*(
        [_get_all(f"{base}/{i}/todos.json") for i in ids] +
        [bc._get(f"{base}/{i}/todos.json", {"completed": "true"}) for i in ids]
    ))
    seen, out = set(), []
    for r in results:
        for t in r or []:
            if t["id"] not in seen:
                seen.add(t["id"])
                out.append(t)
    return out


async def _fetch_client(client: dict) -> list:
    lists = await asyncio.gather(*[_list_todos(client["bucket"], l["id"]) for l in client["lists"]])
    out = []
    for cfg, todos in zip(client["lists"], lists):
        for t in todos:
            if cfg.get("filter") and not re.search(cfg["filter"], t.get("title") or "", re.I):
                continue
            out.append(t)
    return out


def _expected_sends(client: dict, campaigns: list, today: date) -> list:
    """Upcoming sends from the cadence for this month and the next two, each
    linked to its campaign to-do when one exists."""
    out = []
    for s in client["sends"]:
        rule = s["rule"]
        if rule["type"] == "series":
            for d in _series_dates(rule):
                if today - timedelta(days=7) <= d <= today + timedelta(days=95):
                    out.append({"client": client["name"], "client_key": client["key"], "send_key": s["key"],
                                "label": s["label"], "date": d.isoformat(), "todo_id": s.get("todo_id"),
                                "estimated": False, "series": True, "status": "linked", "flags": []})
            continue
        for k in range(0, 3):
            y, m = today.year + (today.month - 1 + k) // 12, (today.month - 1 + k) % 12 + 1
            if s.get("starts") and date(y, m, 1) < date.fromisoformat(s["starts"]):
                continue
            d = _rule_date(rule, y, m)
            if not d:
                continue
            match = [c for c in campaigns if c["send_key"] == s["key"]
                     and c["send_ym"] == "%04d-%02d" % (y, m)]
            ms = _milestones(d, client, s)
            row = {"client": client["name"], "client_key": client["key"], "send_key": s["key"],
                   "label": s["label"], "month": m, "date": d.isoformat(), "estimated": bool(s.get("estimated")),
                   "milestones": ms, "flags": [], "series": False}
            if match:
                c = sorted(match, key=lambda c: c["completed"])[0]
                row.update(todo_id=c["id"], todo_url=c["url"], date=c["target_send"] or d.isoformat(),
                           estimated=c["target_source"] == "cadence" and bool(s.get("estimated")),
                           status="done" if c["completed"] or c["phase"] == 6 else "linked")
            else:
                if d < today - timedelta(days=3):
                    continue  # past; nothing to plan any more
                start = date.fromisoformat(ms["start"])
                if today >= date.fromisoformat(ms["design"]):
                    row["status"] = "missing"
                    row["flags"].append("No to-do yet and copy + design was due %s" % date.fromisoformat(ms["design"]).strftime("%-m/%-d"))
                elif today >= start:
                    row["status"] = "missing"
                    row["flags"].append("No to-do yet; work should have started %s" % start.strftime("%-m/%-d"))
                else:
                    row["status"] = "not_started"
            out.append(row)
    return out


async def compute(force: bool = False) -> dict:
    if not force:
        cached = store.cache_get(CACHE_KEY)
        if cached:
            return cached
    today = _today()
    raw = await asyncio.gather(*[_fetch_client(c) for c in EMAIL_CLIENTS])
    # Comment threads for open to-dos, where deadlines get set and moved
    sem = asyncio.Semaphore(4)
    async def _comments(t):
        async with sem:
            try:
                t["_comments"] = await asyncio.wait_for(
                    bc.get_comments(str(t["bucket"]["id"]), str(t["id"]), t.get("comments_count")), timeout=10.0)
            except Exception:
                t["_comments"] = []
    await asyncio.gather(*[_comments(t) for todos in raw for t in todos
                           if not t.get("completed") and t.get("comments_count") and t.get("bucket")])
    clients_out = []
    for client, todos in zip(EMAIL_CLIENTS, raw):
        brief_url = (f"https://app.basecamp.com/5471057/buckets/{client['bucket']}/todos/{client['brief_todo']}"
                     if client.get("brief_todo") else None)
        items = []
        for t in todos:
            title = t.get("title") or ""
            if client.get("brief_todo") and t["id"] == client["brief_todo"]:
                continue
            if re.search(r"handoff|client brief", title, re.I):
                continue
            items.append(_build_campaign(t, client, client["designer_bc_id"], today))
        campaigns = [c for c in items if c["kind"] == "campaign"]
        expected = _expected_sends(client, campaigns, today)
        open_items = [c for c in items if not c["completed"]]
        clients_out.append({
            "key": client["key"], "name": client["name"], "designer_bc_id": client["designer_bc_id"],
            "am": client["am"], "esp": client.get("esp"), "approver": client["approver"],
            "approver_name": client.get("approver_name"),
            "approval_lead_days": client.get("approval_lead_days"),
            "project_url": f"https://3.basecamp.com/5471057/projects/{client['bucket']}",
            "brief_url": brief_url,
            "sends": [{"label": s["label"], "rule_label": s["rule_label"], "estimated": bool(s.get("estimated"))}
                      for s in client["sends"]],
            "sends_per_month": sum(1 for s in client["sends"] if s["rule"]["type"] != "series"),
            "rules": client["rules"],
            "missing": [k for k, v in (("Platform", client.get("esp")), ("Client brief", brief_url or client["approver"] == "internal"),
                                       ("Client rules", client["rules"])) if not v],
            "open": sorted([c for c in open_items if not c["undated"] and not c["on_hold"]],
                           key=lambda c: (c["next_date"] or "9999", c["title"])),
            # Paused work and AM template to-dos with no dates: counted and
            # listed collapsed, so they don't crowd the work plan.
            "parked": [{"id": c["id"], "title": c["title"], "url": c["url"], "on_hold": c["on_hold"]}
                       for c in open_items if c["undated"] or c["on_hold"]],
            "expected": expected,
        })
    data = {"clients": clients_out, "generated_at": time.time(), "today": today.isoformat(), "sop_url": SOP_URL}
    store.cache_set(CACHE_KEY, data, ttl_seconds=CACHE_TTL)
    return data


def for_designer(data: dict, bc_id: int) -> dict:
    return {**data, "clients": [c for c in data["clients"] if c["designer_bc_id"] == bc_id]}


def designer_has_clients(bc_id: int) -> bool:
    return any(c["designer_bc_id"] == bc_id for c in EMAIL_CLIENTS)

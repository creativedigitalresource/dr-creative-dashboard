import re
from datetime import date, datetime, timedelta


def strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()


def parse_date_field(label: str, text: str, year: int | None = None) -> str | None:
    """Extract a date like 'PDD: 6/15' or 'HDD: 6/15' from text. Returns ISO date string."""
    pattern = rf"{label}\s*:?\s*(\d{{1,2}})/(\d{{1,2}})"
    m = re.search(pattern, text, re.IGNORECASE)
    if not m:
        return None
    y = year or date.today().year
    try:
        d = date(y, int(m.group(1)), int(m.group(2)))
        # Roll year forward if the date is more than 6 months in the past
        if (d - date.today()).days < -180:
            d = date(y + 1, int(m.group(1)), int(m.group(2)))
        return d.isoformat()
    except ValueError:
        return None


def parse_hdd(text: str) -> str | None:
    return parse_date_field("HDD", text)


# Deadline language in a comment. A date only counts as this to-do's due
# date when one of these sits right before it — "HDD: 12/15", "due Friday",
# "deadline is Dec 15th", "by EOD 12/10". A bare date anywhere in a comment
# is usually something else (a send date, a call, a quoted task title).
_DEADLINE_KW = (r"(?:\bHDD\b|hard due date|due\s+date|\bdue\b(?!\s+to\b)(?:\s+(?:on|by))?|deadline"
                r"|\bby\s+(?:eod|end of day|cob)\b|\beod\b|end of day|needed by|need (?:it|this) by)")
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_WEEKDAYS = {d: i for i, d in enumerate(["mon", "tue", "wed", "thu", "fri", "sat", "sun"])}
_DATE_TOKEN = (r"(?P<num>\d{1,2})/(?P<day>\d{1,2})(?:/\d{2,4})?"
               r"|(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?P<mday>\d{1,2})(?:st|nd|rd|th)?"
               r"|(?P<wd>mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:rs?|rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)"
               r"|(?P<rel>today|tomorrow)")
_DEADLINE_RE = re.compile(
    # deadline word, up to 4 short filler words ("is", "for copy is", "now
    # set to"), then the date
    rf"(?P<kw>{_DEADLINE_KW})(?:[\s:,\-–]+[a-z']+){{0,4}}?[\s:,\-–]+(?:{_DATE_TOKEN})\b",
    re.IGNORECASE)
# A clause like these is about something other than this to-do's deadline:
# a send/launch date, a meeting, time off, or a quoted task title.
_NOT_A_DEADLINE = re.compile(
    r"\b(?:sent|sending|send date|scheduled|go(?:es)? live|launch|meeting|call|zoom|join|webinar"
    r"|out of (?:the )?office|ooo|off on|vacation|pto|holiday hours)\b|➡|\[[A-Z][A-Z /&-]+\]",
    re.IGNORECASE)


def _resolve_comment_date(m, said_on: date) -> date | None:
    """Turn a matched date token into a real date, read relative to the day
    the comment was written: 'Friday' is the next Friday after that day, and
    '1/5' written in December is next January."""
    try:
        if m.group("rel"):
            return said_on + timedelta(days=1 if m.group("rel").lower() == "tomorrow" else 0)
        if m.group("wd"):
            ahead = (_WEEKDAYS[m.group("wd").lower()[:3]] - said_on.weekday()) % 7
            return said_on + timedelta(days=ahead)
        if m.group("num"):
            month, day = int(m.group("num")), int(m.group("day"))
        else:
            month, day = _MONTHS[m.group("mon").lower()[:3]], int(m.group("mday"))
        d = date(said_on.year, month, day)
        if (d - said_on).days < -60:
            d = date(said_on.year + 1, month, day)
        return d
    except (ValueError, KeyError):
        return None


# How far a deadline may sit before the thread's latest comment and still
# be current. Past that, the conversation has moved on without it.
HDD_GRACE_DAYS = 2


def latest_comment_date(comments: list[dict]) -> date | None:
    days = []
    for c in comments:
        try:
            days.append(date.fromisoformat((c.get("created_at") or "")[:10]))
        except ValueError:
            pass
    return max(days) if days else None


def hdd_is_current(hdd: str | None, comments: list[dict]) -> bool:
    """A stated HDD is only the due date while the thread hasn't moved past
    it: it must land on or after the latest comment (give or take
    HDD_GRACE_DAYS). An HDD from an old comment, followed by weeks of
    later activity, belonged to work that's already been done
    (Richard, 2026-12-08)."""
    if not hdd:
        return False
    latest = latest_comment_date(comments)
    return latest is None or date.fromisoformat(hdd) >= latest - timedelta(days=HDD_GRACE_DAYS)


def parse_comment_due(comments: list[dict]) -> tuple[str | None, dict | None]:
    """Newest deadline set in a comment thread, read in context, and only
    if it's still current (see hdd_is_current).

    Walks newest-first so a renegotiated date beats the original. A date
    counts only when deadline language sits right before it, the sentence
    isn't about a send, a meeting or time off, it doesn't sit inside a
    quoted task title, and it isn't already in the past on the day the
    comment was written (nobody sets a deadline for last week)."""
    hdd, comment = _newest_comment_due(comments)
    return (hdd, comment) if hdd_is_current(hdd, comments) else (None, None)


def _newest_comment_due(comments: list[dict]) -> tuple[str | None, dict | None]:
    for comment in reversed(comments):
        text = strip_html(comment.get("content", ""))
        try:
            said_on = date.fromisoformat((comment.get("created_at") or "")[:10])
        except ValueError:
            said_on = date.today()
        for sentence in re.split(r"(?<=[.!?])\s+|\n", text):
            for m in _DEADLINE_RE.finditer(sentence):
                # Context is the clause the date sits in: back to the last
                # comma/semicolon, at most 40 characters
                start = max(m.start() - 40, sentence.rfind(",", 0, m.start()) + 1,
                            sentence.rfind(";", 0, m.start()) + 1, 0)
                if _NOT_A_DEADLINE.search(sentence[start:m.end()]):
                    continue
                d = _resolve_comment_date(m, said_on)
                if d and d >= said_on - timedelta(days=1):
                    return d.isoformat(), comment
    return None, None


# A send date set or moved in the comments ("scheduled for Friday",
# "rescheduling the send to 12/11", "going out on the 15th" is not matched:
# it needs a real date token). Newest comment wins, like deadlines.
_SEND_KW = (r"(?:re)?schedul(?:ed|ing|e)|send(?:ing)?(?:\s+date)?|sent\s+out|go(?:es|ing)\s+out"
            r"|go(?:es|ing)?\s+live|push(?:ed|ing)?|mov(?:ed|ing)")
_SEND_RE = re.compile(
    rf"(?P<kw>{_SEND_KW})(?:[\s:,\-\u2013]+[a-z']+){{0,5}}?[\s:,\-\u2013]+(?:{_DATE_TOKEN})\b"
    # "Wednesday, Dec 17": the explicit date wins over the weekday
    rf"(?!,?\s+(?:{'|'.join(_MONTHS)})[a-z]*\.?\s+\d|,?\s+\d{{1,2}}/\d)", re.IGNORECASE)
_NOT_A_SEND = re.compile(r"\b(?:HDD|due|deadline|approv\w*|report|meeting|call|zoom|ooo|out of (?:the )?office|pto)\b", re.IGNORECASE)


def parse_comment_send(comments: list[dict]) -> tuple[str | None, dict | None]:
    for comment in reversed(comments):
        text = strip_html(comment.get("content", ""))
        try:
            said_on = date.fromisoformat((comment.get("created_at") or "")[:10])
        except ValueError:
            said_on = date.today()
        for sentence in re.split(r"(?<=[.!?])\s+|\n", text):
            for m in _SEND_RE.finditer(sentence):
                start = max(m.start() - 40, sentence.rfind(",", 0, m.start()) + 1,
                            sentence.rfind(";", 0, m.start()) + 1, 0)
                # ...and forward to the end of the clause ("to Dec 6th for report")
                stop = min([i for i in (sentence.find(",", m.end()), sentence.find(";", m.end())) if i >= 0]
                           + [m.end() + 30])
                if _NOT_A_SEND.search(sentence[start:stop]):
                    continue
                # Unlike deadlines, a past send date still counts: a report
                # saying "Send Date: 11/6" is when it actually went out
                d = _resolve_comment_date(m, said_on)
                if d:
                    return d.isoformat(), comment
    return None, None


def parse_pdd(text: str) -> str | None:
    return parse_date_field("PDD", text)


def parse_est(text: str) -> float | None:
    """Extract EST hours from text like 'EST: 3' or 'EST: 1.5'."""
    m = re.search(r"EST\s*:?\s*(\d+\.?\d*)", text, re.IGNORECASE)
    return float(m.group(1)) if m else None


def parse_revs(text: str) -> float:
    """Extract REVS hours. Returns 0 if not found."""
    m = re.search(r"REV[S]?\s*:?\s*(\d+\.?\d*)", text, re.IGNORECASE)
    return float(m.group(1)) if m else 0.0


CATEGORIES = [
    "Branding/Logo - Creation/Edits",
    "Print - Collateral/Packaging",
    "Web - Sites/Applications/UI",
    "Web - Maintenance",
    "Web - Design QA",
    "Email - Campaigns/Signatures",
    "LP - New",
    "LP - Maintenance",
    "Digital - Banner/Display Ads",
    "Multi - Photo/Video/Edits",
    "IPM - Campaigns/Reports",
    "SM - templates/graphics/reels",
    "Graphic Design",
    "Misc.",
    "Admin",
]

# Turnaround-time reference, sourced from the "Delegation — Task Pull System
# Guidelines" Basecamp doc (bucket 35685312, doc 9980615828). The doc's
# timeline table is broken out by sub-service (e.g. Website Homepage vs.
# Internal Page, Logo Phase 1/2/3) — finer-grained than our CATEGORIES list,
# so each entry here is the min-to-max range across every sub-service that
# falls under that category. Categories the doc doesn't cover (Web
# Maintenance, LP Maintenance, IPM, Misc., Admin) are left unset rather than
# guessed.
CATEGORY_TIMELINE = {
    "Branding/Logo - Creation/Edits": "1-2 days",   # Logo Phase 1/2 1-2d, Phase 3 1d
    "Print - Collateral/Packaging": "1-2 days",     # Brochure 2d, Flyer/Rack Card 1-2d
    "Web - Sites/Applications/UI": "1-2 days",      # Homepage + Internal Page, both 1-2d
    "Web - Maintenance": "1-2 days",                # Richard's call — smaller scope than net-new
    "Email - Campaigns/Signatures": "2 days",
    "LP - New": "2 days",
    "LP - Maintenance": "1-2 days",                 # Richard's call — smaller scope than net-new
    "Digital - Banner/Display Ads": "1-3 days",     # 1st set 2-3d, additional sets 1-2d
    "Multi - Photo/Video/Edits": "3-5 days",        # Photo/Video Edits 3-5d, Video Reel 3-4d
    "SM - templates/graphics/reels": "2 days",      # Social Media Posts
    # IPM - Campaigns/Reports intentionally left unset — no reference yet
}


def categorize_todo(title: str) -> str:
    """Best-guess category from todo title."""
    t = title.lower()

    # Admin — check first, hard skip
    if any(k in t for k in ["meeting hours", "goals", "maternity", "internal tasks",
                              "dr internal", "cowork", "power bi", "check-in"]):
        return "Admin"

    # Misc
    if "misc" in t:
        return "Misc."

    # IPM — must check before email/LP
    if any(k in t for k in ["ipm", "[create outline]", "create outline", "[create to-dos",
                              "create to-dos", "campaign schedule", "campaign calendar",
                              "reporting:"]):
        return "IPM - Campaigns/Reports"

    # Social Media
    if any(k in t for k in ["social media", "[july]", "[june]", "social media content",
                              "birthday/anniversary", "stories"]):
        return "SM - templates/graphics/reels"

    # Video/Multimedia — check before ads
    if any(k in t for k in ["reel", "video", "photo/video", "multimedia", "influencer video",
                              "waiting room video", "voiceover", "careers page video"]):
        return "Multi - Photo/Video/Edits"

    # Digital Ads — check before LP
    if any(k in t for k in ["display", "banner", "programmatic", "pbcso", "ai image",
                              "ai video", "ads request", "creative request", "linkedin ads",
                              "stretch ads", "new video for ads"]):
        return "Digital - Banner/Display Ads"

    # LP - New vs Maintenance
    lp_related = any(k in t for k in ["lp & ty", "lp &amp; ty", " lp ", "landing page",
                                       "lp only", "lp page", "write & design [campaign"])
    if lp_related:
        if any(k in t for k in ["[launch]", "launch -", "write & design", "new lp",
                                  "new emergency", "new general"]):
            return "LP - New"
        return "LP - Maintenance"  # review, edits, revisions

    # Email
    if any(k in t for k in ["email", "newsletter", "[sent]", "[schedule]", "[report] -",
                              "drip", "campaign", "promotion", "signature"]):
        return "Email - Campaigns/Signatures"

    # Web — Sites vs Maintenance
    if any(k in t for k in ["mockup", "hi-fi", "hifi", "wireframe", "sitemap",
                              "sub service page", "aio service page", "[design - phase",
                              "seo –", "seo -"]):
        return "Web - Sites/Applications/UI"

    if any(k in t for k in ["maintenance", "update slug", "cms", "webflow update",
                              "redirect", "revenuewell", "booking widget"]):
        return "Web - Maintenance"

    # Branding/Logo
    if any(k in t for k in ["logo", "brand", "wordmark", "branding", "brand guide",
                              "brand identity", "redesigned logo", "existing logo"]):
        return "Branding/Logo - Creation/Edits"

    # Print
    if any(k in t for k in ["brochure", "rack card", "flyer", "postcard", "print",
                              "collateral", "business card", "mailer"]):
        return "Print - Collateral/Packaging"

    return "Misc."


def parse_todo_fields(title: str, comments: list[dict]) -> dict:
    """
    Extract PDD, HDD, EST from a todo's title and comment thread.
    Comments should be dicts with 'content' and 'creator.name' keys.
    Manager names are checked first (most authoritative source).
    """
    MANAGER_NAMES = {"richard", "richard vargas", "rich", "brittney", "brittney davis"}

    combined_title = strip_html(title)

    pdd = parse_pdd(combined_title)
    est = parse_est(combined_title)

    # HDD: a deadline set in the comment thread beats the title, because
    # that's where dates get renegotiated after the to-do is written. Any
    # author counts; parse_comment_due reads each date in context so a send
    # date, a meeting or a quoted task title doesn't become a deadline.
    hdd, _ = parse_comment_due(comments)
    hdd_source = "comment" if hdd else None
    if hdd is None:
        hdd = parse_hdd(combined_title)
        if not hdd_is_current(hdd, comments):
            hdd = None
        hdd_source = "title" if hdd else None

    # Comments arrive oldest-first; walk newest-first so a renegotiated
    # value beats the original one. Only manager comments carry EST/PDD —
    # designers quoting other task titles must not become estimates.
    for comment in reversed(comments):
        creator = (comment.get("creator") or {}).get("name", "").lower()
        if not any(n in creator for n in MANAGER_NAMES):
            continue
        text = strip_html(comment.get("content", ""))
        if est is None:
            est = parse_est(text)
        if pdd is None:
            pdd = parse_pdd(text)

    return {
        "pdd": pdd,
        "hdd": hdd,
        "hdd_source": hdd_source,
        "est": est,
        "revs": 0,
        "total_hours": est or 0,
    }

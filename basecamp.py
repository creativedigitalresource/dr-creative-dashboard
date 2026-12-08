import httpx, os, time
from contextvars import ContextVar
from store import get_token, set_token

# Whose Basecamp login a request runs as. None = the dashboard's main
# account (Richard). Set to a designer's bc_id via acting_as() so that
# designer's own actions (e.g. Gaby delegating from her To Delegate tab)
# show in Basecamp as made by them. Their tokens live under
# "user:<bc_id>:<name>" keys so they can never overwrite the main login.
_actor: ContextVar[str | None] = ContextVar("bc_actor", default=None)


def _tk(name: str) -> str:
    a = _actor.get()
    return name if a is None else f"user:{a}:{name}"


def _current_token() -> str | None:
    return get_token(_tk("access_token"))


class acting_as:
    """with bc.acting_as(bc_id): ... — Basecamp calls inside run as that
    person's own login."""
    def __init__(self, bc_id):
        self.bc_id = str(bc_id) if bc_id else None
    def __enter__(self):
        self._reset = _actor.set(self.bc_id)
        return self
    def __exit__(self, *exc):
        _actor.reset(self._reset)


def has_user_login(bc_id) -> bool:
    return bool(get_token(f"user:{bc_id}:access_token"))

# Single persistent client — reuses TCP connections like Node's fetch
_http: httpx.AsyncClient | None = None

def get_http() -> httpx.AsyncClient:
    global _http
    if _http is None or _http.is_closed:
        _http = httpx.AsyncClient(timeout=httpx.Timeout(10.0), follow_redirects=True)
    return _http

ACCOUNT_ID = "5471057"
BC_BASE = f"https://3.basecampapi.com/{ACCOUNT_ID}"
AUTH_BASE = "https://launchpad.37signals.com"
CLIENT_ID = os.environ.get("BC_CLIENT_ID", "0ca67e8bd32156d5da352c5c75c85d5dfd20e88c")
CLIENT_SECRET = os.environ.get("BC_CLIENT_SECRET", "2c004a1b98104f5eebb8d5c1c16c85881caa012a")
REDIRECT_URI = os.environ.get("BC_REDIRECT_URI", "http://localhost:8000/auth/callback")
USER_AGENT = "DR Creative Dashboard (richard.vargas@yourdigitalresource.com)"

# 44800196 = "Creative Team" group — todos assigned here need delegation
CREATIVE_TEAM_GROUP_ID = "44800196"
RICHARD_BC_ID = 49482127

def auth_url(state: str | None = None) -> str:
    from urllib.parse import quote
    return (
        f"{AUTH_BASE}/authorization/new"
        f"?type=web_server"
        f"&client_id={CLIENT_ID}"
        f"&redirect_uri={REDIRECT_URI}"
        + (f"&state={quote(state)}" if state else "")
    )


async def exchange_code(code: str, for_bc_id=None) -> bool | str:
    """Main login when for_bc_id is None. Otherwise a designer connecting
    their own account: the token is only kept if Basecamp says it really
    belongs to that designer (so nobody can attach someone else's login,
    and it can never land in the main account's slot). Returns True, or
    an error string for the designer flow."""
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(
            f"{AUTH_BASE}/authorization/token",
            data={
                "type": "web_server",
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "redirect_uri": REDIRECT_URI,
                "code": code,
            },
        )
        if r.status_code != 200:
            return False
        data = r.json()
        if for_bc_id is not None:
            who = await client.get(f"{BC_BASE}/my/profile.json", headers={
                "Authorization": f"Bearer {data['access_token']}", "User-Agent": USER_AGENT})
            pid = who.json().get("id") if who.status_code == 200 else None
            if str(pid) != str(for_bc_id):
                return "That Basecamp account isn't yours — sign in to Basecamp as yourself and try again."
            prefix = f"user:{for_bc_id}:"
        else:
            prefix = ""
        set_token(prefix + "access_token", data["access_token"])
        set_token(prefix + "refresh_token", data["refresh_token"])
        set_token(prefix + "expires_at", str(time.time() + int(data.get("expires_in", 1209600))))
        return True


async def _refresh() -> bool:
    refresh = get_token(_tk("refresh_token"))
    if not refresh:
        return False
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(
            f"{AUTH_BASE}/authorization/token",
            data={
                "type": "refresh",
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "refresh_token": refresh,
            },
        )
        if r.status_code != 200:
            print(f"[bc] refresh failed {r.status_code}: {r.text[:200]}")
            return False
        data = r.json()
        if "access_token" not in data:
            print(f"[bc] refresh response missing access_token: {data}")
            return False
        set_token(_tk("access_token"), data["access_token"])
        if "refresh_token" in data:
            set_token(_tk("refresh_token"), data["refresh_token"])
        set_token(_tk("expires_at"), str(time.time() + int(data.get("expires_in", 1209600))))
        return True


async def _get(path: str, params: dict | None = None) -> dict | list | None:
    token = _current_token()
    if not token:
        return None

    expires_at = get_token(_tk("expires_at"))
    if expires_at and float(expires_at) - time.time() < 300:
        await _refresh()
        token = _current_token()

    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
    }
    client = get_http()
    r = await client.get(f"{BC_BASE}{path}", headers=headers, params=params or {})
    if r.status_code == 401:
        refreshed = await _refresh()
        if not refreshed:
            return None
        token = _current_token()
        headers["Authorization"] = f"Bearer {token}"
        r = await client.get(f"{BC_BASE}{path}", headers=headers, params=params or {})
    if r.status_code == 429:
        import asyncio
        wait = int(r.headers.get("Retry-After", "2"))
        print(f"[bc] 429 rate limit on {path}, waiting {wait}s")
        await asyncio.sleep(wait)
        r = await client.get(f"{BC_BASE}{path}", headers=headers, params=params or {})
    if r.status_code != 200:
        print(f"[bc] {r.status_code} {path} — {r.text[:200]}")
        return None
    return r.json()


async def _get_raw_status(path: str) -> tuple[int, str]:
    token = _current_token()
    if not token:
        return 0, "no token"
    headers = {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}
    r = await get_http().get(f"{BC_BASE}{path}", headers=headers)
    return r.status_code, r.text[:300]


async def _get_reports_assigned(person_id: str | int, page: int = 1) -> list:
    """Fetch one page of the assigned-todos report for a person/group."""
    data = await _get(f"/reports/todos/assigned/{person_id}.json", {"page": page})
    if not data:
        return []
    # Response is either a list or {"todos": [...]}
    if isinstance(data, list):
        return data
    return data.get("todos", [])


async def _get_all_reports_assigned(person_id: str | int, max_pages: int = 2) -> list:
    """Fetch up to max_pages of assigned todos for a person/group.
    The reports endpoint ignores the page param and returns the full set,
    so dedupe by id and stop as soon as a page adds nothing new."""
    results = []
    seen = set()
    for page in range(1, max_pages + 1):
        page_data = await _get_reports_assigned(person_id, page)
        if not page_data:
            break
        new = [t for t in page_data if t.get("id") not in seen]
        if not new:
            break
        seen.update(t.get("id") for t in new)
        results.extend(new)
        if len(page_data) < 50:
            break
    return results


async def get_comments(bucket_id: str, todo_id: str, count: int | None = None) -> list:
    """Comments oldest-first. Basecamp pages them 15 at a time starting from
    the oldest, so page 1 alone misses the newest comments on a long thread,
    which is where deadlines get set or moved. With the to-do's
    comments_count we fetch the last two pages instead."""
    path = f"/buckets/{bucket_id}/recordings/{todo_id}/comments.json"
    pages = [1]
    if count and count > 15:
        last = -(-count // 15)
        pages = [last - 1, last]
    out = []
    for page in pages:
        data = await _get(path, {"page": page} if page > 1 else None)
        if isinstance(data, dict):
            data = data.get("comments", [])
        out.extend(data or [])
    return out


async def get_todo_detail(bucket_id: str, todo_id: str) -> dict | None:
    """Fetch full todo detail including steps (subtasks)."""
    return await _get(f"/buckets/{bucket_id}/todos/{todo_id}.json")


async def get_person(person_id: int | str) -> dict | None:
    """Fetch a Basecamp person record — used for its attachable_sgid, the
    id a real rich-text @mention needs (see post_comment's docstring).
    Global endpoint, not project-scoped: /people/{id}.json."""
    return await _get(f"/people/{person_id}.json")


async def assign_todo(bucket_id: str, todo_id: str, assignee_ids: list, due_on: str | None = None) -> bool:
    """Adds assignee_ids to the todo and removes only the Creative Team
    user (CREATIVE_TEAM_GROUP_ID) — everyone else already assigned (Web,
    other teams) stays. Confirmed with Richard 2026-10-19: this used to
    replace the whole list, so delegating to one designer silently
    unassigned everyone else on the to-do. Optionally sets due_on in the
    same PUT — used by Auto Assign to move the parent to-do's due date to
    today the moment it's delegated (the real deadline lives on the step's
    due_on, which is authoritative over this — see get_designer_todos'
    "HDD priority" comment — so this is a bookkeeping/visibility signal,
    not the actual deadline). One combined PUT rather than a second call
    into update_todo_due, which would instead preserve the old (group)
    assignees — the two functions' field-preservation would fight each
    other if used together here. Basecamp PUT clears any field not
    included, so content AND description are re-sent from a fresh fetch
    to preserve them, same pattern as update_todo_due.

    BUG FIX 2026-09-22: this function preserved content but never
    description, so every Auto Assign silently blanked out the to-do's
    description the entire time this feature existed. Caught when
    Richard reported a real to-do's description got wiped. The identical
    bug also existed in update_todo_due below (present since 2026-06-22,
    hit any time anyone edited a due date via the app's date pill) — both
    are fixed together here.

    BUG FIX 2026-10-02: same blast radius, different field — this never
    preserved completion_subscribers ("when done, notify these people")
    either, so every Auto Assign silently cleared that list too.
    Confirmed live against a real to-do (bucket 43484427/todo
    10156420327): a PUT without completion_subscriber_ids wipes it to
    [], and re-sending the existing subscribers' ids under that exact
    key round-trips correctly. Same fix applied to update_todo_due."""
    token = _current_token()
    if not token:
        return False
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
    }
    detail = await get_todo_detail(bucket_id, todo_id)
    content = (detail or {}).get("content", "")
    description = (detail or {}).get("description", "")
    completion_subscriber_ids = [p["id"] for p in (detail or {}).get("completion_subscribers", []) if p.get("id")]
    import json as _json
    keep = [a["id"] for a in (detail or {}).get("assignees", [])
            if a.get("id") and str(a["id"]) != CREATIVE_TEAM_GROUP_ID]
    if detail is None:
        return False  # can't see current assignees — don't risk wiping them
    new_ids = keep + [i for i in assignee_ids if i not in keep]
    payload = {"content": content, "description": description, "assignee_ids": new_ids}
    if completion_subscriber_ids:
        payload["completion_subscriber_ids"] = completion_subscriber_ids
    if due_on:
        payload["due_on"] = due_on
    r = await get_http().put(
        f"{BC_BASE}/buckets/{bucket_id}/todos/{todo_id}.json",
        headers=headers,
        content=_json.dumps(payload),
    )
    if r.status_code not in (200, 201):
        print(f"[bc] assign_todo failed {r.status_code}: {r.text[:200]}")
    return r.status_code in (200, 201)


async def update_step_due(bucket_id: str, step_id: str, due_on: str, step: dict | None = None) -> bool:
    """Update a step's due date in Basecamp, preserving existing title and assignees."""
    token = _current_token()
    if not token:
        return False
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
    }
    # Basecamp PUT replaces all fields — include existing title/assignees to preserve them
    title = (step or {}).get("title", "") or ""
    assignee_ids = [a["id"] for a in (step or {}).get("assignees", []) if a.get("id")]
    import json as _json
    payload = {"due_on": due_on}
    if title:
        payload["title"] = title
    if assignee_ids:
        payload["assignee_ids"] = assignee_ids
    r = await get_http().put(
        f"{BC_BASE}/buckets/{bucket_id}/card_tables/steps/{step_id}.json",
        headers=headers,
        content=_json.dumps(payload),
    )
    return r.status_code == 200


async def create_step(bucket_id: str, todo_id: str, title: str,
                      due_on: str | None = None, assignee_ids: list | None = None) -> dict | None:
    """Create a step (subtask) on a todo. Steps use the card_tables endpoint even for todos."""
    token = _current_token()
    if not token:
        return None
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
    }
    import json as _json
    payload = {"title": title}
    if due_on:
        payload["due_on"] = due_on
    if assignee_ids:
        payload["assignee_ids"] = assignee_ids
    r = await get_http().post(
        f"{BC_BASE}/buckets/{bucket_id}/card_tables/cards/{todo_id}/steps.json",
        headers=headers,
        content=_json.dumps(payload),
    )
    if r.status_code in (200, 201):
        return r.json()
    print(f"[bc] create_step failed {r.status_code}: {r.text[:200]}")
    return None


async def post_comment(bucket_id: str, recording_id: str, content: str) -> dict | None:
    """Post a comment on any Basecamp recording (a to-do, in this app's
    only current use). content is rich-text HTML — plain text works fine
    wrapped in a <p>. A real @mention is a caller's job to build first:
    <bc-attachment sgid="..."></bc-attachment> using the person's
    attachable_sgid from get_person() (confirmed live 2026-09-21) — see
    main.py's api_auto_assign for the one place that does this."""
    token = _current_token()
    if not token:
        return None
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
    }
    import json as _json
    payload = {"content": content}
    r = await get_http().post(
        f"{BC_BASE}/buckets/{bucket_id}/recordings/{recording_id}/comments.json",
        headers=headers,
        content=_json.dumps(payload),
    )
    if r.status_code in (200, 201):
        return r.json()
    print(f"[bc] post_comment failed {r.status_code}: {r.text[:200]}")
    return None


async def update_todo_due(bucket_id: str, todo_id: str, due_on: str, title: str = "") -> bool:
    """Update a todo's due_on date in Basecamp, preserving existing
    assignees, content, and description.

    BUG FIX 2026-09-22: this preserved assignees and content but never
    description — Basecamp PUT clears any field not included, so every
    call here (this function backs the app's ordinary editable due-date
    pill, used since 2026-06-22) silently blanked out whatever was in
    the to-do's description. Caught via assign_todo's identical bug;
    fixed the same way here.

    BUG FIX 2026-10-02: same blast radius, different field — never
    preserved completion_subscribers ("when done, notify these people")
    either, so every due-date edit silently cleared that list too. Same
    fix as assign_todo: fetch current subscribers, re-send their ids."""
    token = _current_token()
    if not token:
        return False
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
    }
    # Fetch current todo to preserve assignees/description — PUT clears
    # unspecified fields.
    detail = await get_todo_detail(bucket_id, todo_id)
    assignee_ids = [a["id"] for a in (detail or {}).get("assignees", []) if a.get("id")]
    content = title or (detail or {}).get("content", "")
    description = (detail or {}).get("description", "")
    completion_subscriber_ids = [p["id"] for p in (detail or {}).get("completion_subscribers", []) if p.get("id")]
    import json as _json
    payload = {"content": content, "description": description, "due_on": due_on}
    if assignee_ids:
        payload["assignee_ids"] = assignee_ids
    if completion_subscriber_ids:
        payload["completion_subscriber_ids"] = completion_subscriber_ids
    r = await get_http().put(
        f"{BC_BASE}/buckets/{bucket_id}/todos/{todo_id}.json",
        headers=headers,
        content=_json.dumps(payload),
    )
    if r.status_code not in (200, 201):
        print(f"[bc] update_todo_due failed {r.status_code}: {r.text[:200]}")
    return r.status_code in (200, 201)


async def get_unassigned_todos() -> list:
    """Todos assigned to the Creative Team group — these need delegation.
    No title filtering here or in get_designer_todos: Richard wants every
    to-do assigned to Creative (and to each designer) visible,
    including 🔁 recurring, 🚥 dependent, and 🚩 weekly tasks — confirmed
    2026-10-13 after those were found silently hidden, some overdue.
    Fetches page 1 only (50 most recent) to avoid timeouts on large groups."""
    todos = await _get_reports_assigned(CREATIVE_TEAM_GROUP_ID, page=1)
    result = []
    for t in todos:
        if t.get("completed"):
            continue
        bucket = t.get("bucket", {})
        result.append({
            "id": t["id"],
            "title": t["content"],
            "due_on": t.get("due_on"),
            "created_at": t.get("created_at", ""),
            "todolist_name": t.get("parent", {}).get("title", ""),
            "bucket_id": str(bucket.get("id", "")),
            "bucket_name": bucket.get("name", ""),
            "url": t.get("app_url", ""),
        })
    return result


async def get_creative_assignment(todo_id) -> dict | None:
    """When the Creative Team user was first added as an assignee on a
    to-do, from its assignment_changed events (they also cover to-dos
    created already assigned to Creative). Returns {"at": iso, "by": name},
    {} if Creative was never added, or None if the lookup failed."""
    events = await _get(f"/recordings/{todo_id}/events.json")
    if events is None:
        return None
    hits = [e for e in events
            if e.get("action") == "assignment_changed"
            and int(CREATIVE_TEAM_GROUP_ID) in ((e.get("details") or {}).get("added_person_ids") or [])]
    if not hits:
        return {}
    first = min(hits, key=lambda e: _ts(e["created_at"]))
    return {"at": first["created_at"], "by": (first.get("creator") or {}).get("name", "")}


def _ts(iso: str):
    """Basecamp timestamps mix "Z" and "-04:00" offsets, so they can't be
    compared as strings."""
    from datetime import datetime
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


async def get_designer_todos(designer_bc_id: int) -> list:
    """All incomplete todos assigned to a specific designer — no title
    filtering. A keyword skip list (meeting hours, goals, cowork, 🔁, 🚥,
    etc., in place since the first commit) was removed 2026-10-20 at
    Richard's request after it hid real work, e.g. Pilar's "Instapage SOP
    (Claude Cowork)" due that day.
    Fetches comments with a 3-request concurrency limit to get EST/REVS
    without flooding the Basecamp API.
    """
    import asyncio
    from parsers import parse_todo_fields, categorize_todo

    raw = await _get_all_reports_assigned(designer_bc_id)
    active = [t for t in raw
              if not t.get("completed")
              and t.get("type") == "Todo"]

    # Also surface parent todos for open steps assigned to the designer
    # (designer may be on the step but not the parent todo)
    active_ids = {t["id"] for t in active}
    open_steps = [t for t in raw
                  if not t.get("completed")
                  and t.get("type") == "Kanban::Step"]

    sem = asyncio.Semaphore(3)

    async def fetch_parent_todo(step):
        parent = step.get("parent") or {}
        if parent.get("type") != "Todo":
            return None
        parent_id = parent.get("id")
        if not parent_id or parent_id in active_ids:
            return None
        bucket_id = str((step.get("bucket") or {}).get("id", ""))
        if not bucket_id:
            return None
        try:
            async with sem:
                return await asyncio.wait_for(
                    get_todo_detail(bucket_id, str(parent_id)), timeout=8.0
                )
        except Exception:
            return None

    parent_todos = await asyncio.gather(*[fetch_parent_todo(s) for s in open_steps])
    for pt in parent_todos:
        if (pt and not pt.get("completed")
                and pt["id"] not in active_ids):
            active.append(pt)
            active_ids.add(pt["id"])

    if not active:
        return []

    async def fetch_comments_limited(t):
        bucket_id = str((t.get("bucket") or {}).get("id", ""))
        if not bucket_id:
            return []
        try:
            async with sem:
                return await asyncio.wait_for(
                    get_comments(bucket_id, str(t["id"]), t.get("comments_count")), timeout=8.0
                )
        except Exception:
            return []

    all_comments = await asyncio.gather(*[fetch_comments_limited(t) for t in active])

    results = []
    for t, comments in zip(active, all_comments):
        bucket = t.get("bucket", {})
        is_subtask = t.get("parent", {}).get("type") == "Todo"
        fields = parse_todo_fields(t["content"], comments)

        # Raw comment authorship, oldest-to-newest — additive, used only by
        # My Stuff's "who's this from" resolution (main.py's _resolve_sender).
        # Designers' pipeline runs through this same function but never
        # reads these keys, so nothing here changes their behavior.
        comment_authors = [
            {"id": (c.get("creator") or {}).get("id"),
             "name": (c.get("creator") or {}).get("name"),
             "at": c.get("created_at")}
            for c in comments
        ]
        creator = t.get("creator") or {}

        # Computed once, reused below and in the result dict.
        category = categorize_todo(t["content"])

        # Find the active step assigned to this designer — its due_on is the HDD
        steps = t.get("steps", [])
        designer_steps = [s for s in steps
                          if any(a.get("id") == designer_bc_id for a in s.get("assignees", []))]
        designer_step = next((s for s in designer_steps if not s.get("completed")), None)

        # Revision limbo: designer finished all their steps but is still assigned to
        # the parent — the task came back (revisions) and has no real deadline yet.
        # Excludes Admin/Misc. — an ongoing internal container like "Lezly's DR
        # Internal Tasks" (Meeting Hours, Self delegation, etc.) never gets a
        # "next step" by design, so this heuristic falsely flagged it "back for
        # revisions, waiting 55+ days" when it was never sent back for anything.
        # Only real deliverable categories go through an actual review/revision
        # cycle. Confirmed against live data 2026-09-16.
        in_revisions = category not in ("Admin", "Misc.") and bool(designer_steps) and designer_step is None
        revisions_since = None
        if in_revisions:
            completions = [(s.get("completion") or {}).get("created_at")
                           for s in designer_steps]
            completions = [c for c in completions if c]
            handed_off = max(completions, key=_ts) if completions else None
            # Anchor on when it came BACK to the designer, not when they
            # handed it off — the first comment from anyone else after their
            # step was completed (e.g. web's "published, let me know if
            # adjustments are needed"). Confirmed with Richard 2026-10-13: a
            # handoff on Sep 30 that only came back today was showing
            # "waiting 12d". Falls back to the handoff time if nobody has
            # commented since.
            returned = [c.get("created_at") for c in comments
                        if c.get("created_at")
                        and (c.get("creator") or {}).get("id") != designer_bc_id
                        and (handed_off is None or _ts(c["created_at"]) > _ts(handed_off))]
            revisions_since = min(returned, key=_ts) if returned else handed_off

        # HDD priority: step due_on (authoritative) > comment/title HDD. The
        # to-do's own due_on is never the deadline: it's the day the work is
        # scheduled on (Richard, 2026-12-08), so it's not a fallback either.
        step_due = designer_step.get("due_on") if designer_step else None
        # pop so the **fields spread below can't clobber the computed chain
        parsed_hdd = fields.pop("hdd", None)
        parsed_src = fields.pop("hdd_source", None)
        # In revision limbo the old build-phase dates are history, not deadlines
        hdd, hdd_source = None, None
        if not in_revisions:
            if step_due:
                hdd, hdd_source = step_due, "step"
            elif parsed_hdd:
                hdd, hdd_source = parsed_hdd, parsed_src or "title"

        results.append({
            "id": t["id"],
            "title": t["content"],
            "due_on": t.get("due_on"),
            "hdd": hdd,
            "created_at": t.get("created_at", ""),
            "bucket_id": str(bucket.get("id", "")),
            "bucket_name": bucket.get("name", ""),
            "todolist_name": t.get("parent", {}).get("title", ""),
            "url": t.get("app_url", ""),
            "designer_step": designer_step,
            "hdd_source": hdd_source,
            "in_revisions": in_revisions,
            "revisions_since": revisions_since,
            "is_subtask": is_subtask,
            "is_misc": False,
            "is_complete": False,
            "category": category,
            "comment_authors": comment_authors,
            "creator_id": creator.get("id"),
            "creator_name": creator.get("name"),
            **fields,
        })
    return results

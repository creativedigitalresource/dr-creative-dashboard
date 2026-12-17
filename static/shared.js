/* ============================================================
   Shared helpers — loaded by both the manager dashboard (app.js)
   and the designer view (designer.js). Keep capacity logic here
   so the two views can never drift apart.
   ============================================================ */

const WORK_START = 9;   // 9 AM
const WORK_HOURS = 6.5; // hours per day (1.5h reserved for misc/admin)

function getESTHour() {
  return parseInt(new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", hour: "2-digit", hour12: false
  }).format(new Date()));
}

function localISO(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function getWeekBounds(offset = 0) {
  const today = new Date();
  const monday = new Date(today);
  monday.setDate(today.getDate() - ((today.getDay() + 6) % 7) + offset * 7);
  const friday = new Date(monday);
  friday.setDate(monday.getDate() + 4);
  return {
    start: localISO(monday),
    end: localISO(friday),
  };
}

// Shared priority order for "what gets worked on first" — used both by
// calcCapacity's weekly bucket-fill and by _scheduleHoursByDay's per-day
// fill, so the Overview week % and the To Delegate day-by-day bars can
// never disagree about which tasks come first. Client work before
// internal DR work, then soonest due_on, then whichever has a real HDD,
// then soonest HDD. Confirmed with Richard 2026-09-25: work should be
// scheduled ASAP in this same order everywhere capacity is shown.
function _isDRInternal(bn) { const s = (bn || "").toLowerCase(); return s.includes("digital resource") || s.includes("dr team"); }

function _capacityPriorityCompare(a, b) {
  const ia = _isDRInternal(a.bucket_name) ? 1 : 0, ib = _isDRInternal(b.bucket_name) ? 1 : 0;
  if (ia !== ib) return ia - ib;
  const da = (a.due_on || "9999-99-99").localeCompare(b.due_on || "9999-99-99");
  if (da !== 0) return da;
  const ha = a.has_hdd ? 0 : 1, hb = b.has_hdd ? 0 : 1;
  if (ha !== hb) return ha - hb;
  return (a.hdd || "9999-99-99").localeCompare(b.hdd || "9999-99-99");
}

// Greedy day-by-day fill: walk every active todo in priority order
// (overdue/soonest-due first, same order calcCapacity uses) and drop
// each one's remaining hours into the earliest day in the window that
// still has room, capped at WORK_HOURS/day — even work that's already
// overdue rolls into the next open day once today fills up, rather than
// piling onto today past what's realistically achievable. Confirmed with
// Richard 2026-09-25: if it's due Friday and Friday's already full,
// realistically it slides to Monday — the bar should show that forecast,
// not flag Friday red and call it done. If total queued work is bigger
// than the whole window can hold, whatever doesn't fit spills onto the
// last visible day uncapped, so a real backlog still shows as "over"
// there instead of silently vanishing past the edge of the window. Bug
// this replaced: hours were only ever placed on the exact date matching
// a task's HDD, so anything overdue (HDD before the window) or due past
// the 5-day window just disappeared from every bar instead of showing up
// as real workload.
function _scheduleHoursByDay(todos, days, ptoDates) {
  const hoursByDay = {};
  const capacity = {};
  days.forEach(dt => { hoursByDay[dt] = 0; capacity[dt] = ptoDates.has(dt) ? 0 : WORK_HOURS; });
  if (!days.length) return hoursByDay;
  const lastDay = days[days.length - 1];

  const eligible = (todos || []).filter(t =>
    !t.is_complete && !t.is_misc && !t.in_revisions && !t.reply_needed && t.total_hours > 0);
  const sorted = [...eligible].sort(_capacityPriorityCompare);

  for (const t of sorted) {
    let remaining = Math.max(0, t.total_hours - (t.logged || 0));
    if (remaining <= 0) continue;
    for (const dt of days) {
      if (remaining <= 0) break;
      const room = capacity[dt];
      if (room <= 0) continue;
      const take = Math.min(remaining, room);
      hoursByDay[dt] += take;
      capacity[dt] -= take;
      remaining -= take;
    }
    // Doesn't fit anywhere in the window — dump it on the last day
    // uncapped so a genuine backlog overflow still shows red instead of
    // quietly disappearing past the edge of the visible window.
    if (remaining > 0) hoursByDay[lastDay] += remaining;
  }
  return hoursByDay;
}

function calcCapacity(todos, pto, offset = 0) {
  const { start, end } = getWeekBounds(offset);

  let cap;
  if (offset === 0) {
    const today = new Date();
    const dow = today.getDay();
    const rawRemaining = (dow === 0 || dow === 6) ? 0 : 6 - dow;
    const past5pm = getESTHour() >= 17;
    const remainingDays = past5pm ? Math.max(0, rawRemaining - 1) : rawRemaining;
    const todayStr = localISO(today);
    const ptoDaysLeft = (pto || []).filter(p => p.date >= todayStr && p.date <= end).length;
    cap = Math.max(0, (remainingDays - ptoDaysLeft) * WORK_HOURS);
  } else {
    const ptoDays = (pto || []).filter(p => p.date >= start && p.date <= end).length;
    cap = Math.max(0, (5 - ptoDays) * WORK_HOURS);
  }

  const ptoDayCount = offset === 0
    ? (pto || []).filter(p => { const t = localISO(new Date()); return p.date >= t && p.date <= end; }).length
    : (pto || []).filter(p => p.date >= start && p.date <= end).length;

  // Scheduled fill: sort all active todos by priority, fill this week's hours bucket.
  // Tasks due this week always count. Tasks due later fill any remaining capacity,
  // so a designer's free hours are never shown as empty when real work is queued.
  const activeTodos = (todos || []).filter(t => !t.is_complete && !t.is_misc);
  const sorted = [...activeTodos].sort(_capacityPriorityCompare);

  let bucket = cap;
  let weekly_est = 0;
  const scheduledIds = new Set();

  for (const t of sorted) {
    if (t.in_revisions) continue; // unscheduled revisions: no deadline decided yet, 0 capacity
    if (t.reply_needed) continue; // pending reply, not production — doesn't count toward capacity
    if (!t.total_hours) continue;
    const remaining = Math.max(0, t.total_hours - (t.logged || 0));
    if (remaining <= 0) continue;

    const inThisWeek = offset === 0
      ? (t.hdd && t.hdd <= end)
      : (t.hdd && t.hdd >= start && t.hdd <= end);

    if (inThisWeek) {
      weekly_est += remaining;
      bucket = Math.max(0, bucket - remaining);
      scheduledIds.add(t.id);
    } else if (offset === 0 && bucket > 0) {
      // Pull future task forward to fill remaining capacity
      const fill = Math.min(remaining, bucket);
      weekly_est += fill;
      bucket -= fill;
      scheduledIds.add(t.id);
    }
  }

  return {
    weekly_est: Math.round(weekly_est * 10) / 10,
    cap,
    pct: cap > 0 ? Math.min(100, Math.round(weekly_est / cap * 100)) : (weekly_est > 0 ? 100 : 0),
    pto_days: ptoDayCount,
    scheduledIds,
  };
}

async function fetchWithTimeout(url, opts = {}, ms = 15000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), ms);
  try {
    const r = await fetch(url, { ...opts, signal: ctrl.signal });
    clearTimeout(timer);
    return r;
  } catch (e) {
    clearTimeout(timer);
    throw e;
  }
}

function esc(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function truncate(str, n) {
  return str && str.length > n ? str.slice(0, n) + "…" : str;
}

// M/DD — month with no leading zero, day always two digits (the day
// string straight off an ISO date is already zero-padded, so only the
// month needs unpadding). Confirmed as the standard short-date format
// 2026-09-21; formatDue used to show "Sep 21" instead, now unified here.
function fmtDate(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${parseInt(m)}/${d}`;
}

function formatDue(iso) {
  return fmtDate(iso);
}

// Remaining hours on a task (est minus what's already logged), same
// formula the day-planner's own dayHours() uses for the day-header total —
// Team Spotlight should show what's left, not the task's full original
// estimate (which double-counts hours already logged elsewhere).
// Returns null when there's no estimate at all, distinct from a real 0.
function taskRemainingHrs(t) {
  if (t.est == null) return null;
  return Math.max(0, Math.round(((t.est || 0) - (t.logged || 0)) * 10) / 10);
}

function dueCls(iso) {
  if (!iso) return "";
  const today = new Date(); today.setHours(0,0,0,0);
  const due = new Date(iso + "T00:00:00");
  const diff = (due - today) / 86400000;
  if (diff < 0) return "overdue";
  if (diff <= 2) return "due-soon";
  return "";
}

function initialsOf(name) {
  return name.split(/\s+/).filter(Boolean).map(w => w[0]).join("").slice(0, 2).toUpperCase();
}

// Real headshot when we have one (d.avatar, a local /static/img/avatars path),
// falling back to the colored-letter circle for anyone without a photo on file.
function avatarHTML(d, opts = {}) {
  const cls = (opts.cls || "avatar") + (opts.mini ? " mini" : "");
  const titleAttr = opts.title ? ` title="${esc(opts.title)}"` : "";
  if (d.avatar) {
    return `<img class="${cls}" src="${d.avatar}" alt="${esc(d.name)}"${titleAttr} />`;
  }
  // Brand contrast rule: navy text on lime, white everywhere else — the
  // fallback letter circle only shows for a designer with no photo on file,
  // but a lime-colored designer would otherwise get illegible white-on-lime.
  const textColor = d.color && d.color.toLowerCase() === "#d5de23" ? "var(--dr-navy)" : "#fff";
  return `<div class="${cls}" style="background:${d.color};color:${textColor}"${titleAttr}>${initialsOf(d.name)}</div>`;
}

function cleanClient(bucketName) {
  return (bucketName || "")
    .replace(/\s*\(\d+\+?\)\([A-Z]+\)\s*$/, "")
    .replace(/\s*\(\d+\+?\)\s*$/, "")
    .trim();
}

/* ---- Task categories (dropdown) ---- */
const CATEGORIES = [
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
];

/* ---- Inline field editing, shared by both views ----
   The page defines window.__commitField(todoId, field, val) to say where
   the edit is saved and how the local model re-renders. */

function applyFieldLocal(t, field, val) {
  if (field === "est")      t.est = val ? parseFloat(val) : null;
  if (field === "true_est") t.true_est = val ? parseFloat(val) : null;
  if (field === "logged")   t.logged = val ? parseFloat(val) : 0;
  if (field === "category") t.category = val;
  if (field === "reply_needed") t.reply_needed = !!val;
  if (field === "due_on")   t.due_on = val || null;
  if (field === "hdd") {
    t.hdd = val || null;
    if (val) t.hdd_stale = false;
    if (val && t.in_revisions) { t.in_revisions = false; t.revisions_since = null; }
  }
  const effEst = (t.true_est != null ? t.true_est : t.est) || 0;
  t.total_hours = effEst > 0 ? Math.max(effEst, t.logged || 0) : 0;
  t.over_by = effEst > 0 ? Math.max(0, Math.round(((t.logged || 0) - effEst) * 100) / 100) : 0;
  const stepComplete = t.designer_step && t.designer_step.completed;
  t.progress = stepComplete ? 100 : (t.total_hours > 0 ? Math.min(100, Math.round((t.logged || 0) / t.total_hours * 100)) : 0);
  if (!t.overrides) t.overrides = [];
  if (val && !t.overrides.includes(field)) t.overrides.push(field);
  if (!val) t.overrides = t.overrides.filter(f => f !== field);
}

// Accepts "1h", "1hr", "90m", "30min", "1h30m", "1h 30m", or a bare number
// (hours — matches how logged/EST have always been typed, so a plain "2"
// still means 2h). Returns decimal hours rounded to 2 places, or null if
// the input doesn't parse as any of those.
function parseDurationInput(str) {
  const s = String(str || "").trim().toLowerCase().replace(/\s+/g, "");
  if (!s) return null;
  const round = n => Math.round(n * 100) / 100;

  let m = s.match(/^(\d+\.?\d*)h(?:rs?|ours?)?(\d+\.?\d*)m(?:ins?|inutes?)?$/);
  if (m) return round(parseFloat(m[1]) + parseFloat(m[2]) / 60);

  m = s.match(/^(\d+\.?\d*)h(?:rs?|ours?)?$/);
  if (m) return round(parseFloat(m[1]));

  m = s.match(/^(\d+\.?\d*)m(?:ins?|inutes?)?$/);
  if (m) return round(parseFloat(m[1]) / 60);

  m = s.match(/^\d+\.?\d*$/);
  if (m) return round(parseFloat(s));

  return null;
}

function editField(evt, todoId, field, inputType, currentValue) {
  evt.stopPropagation();
  const pill = evt.currentTarget;
  const orig = pill.outerHTML;

  const input = document.createElement("input");
  input.type = inputType === "duration" ? "text" : inputType;
  input.className = "inline-field-input";
  if (inputType === "number") {
    input.step = "0.5"; input.min = "0"; input.style.width = "70px";
  } else if (inputType === "duration") {
    input.style.width = "90px";
    input.placeholder = "1h, 30m…";
  } else {
    input.style.width = "110px";
  }
  input.value = currentValue;

  pill.replaceWith(input);
  input.focus();
  if (inputType === "date" && currentValue) input.value = currentValue;

  // Native date/number inputs can fire blur more than once during a single
  // interaction (e.g. the native date picker closing after Enter, which
  // blurs the field, which then blurs again) — without this guard that
  // meant the commit path could run twice for what looks like one edit,
  // briefly rendering a stale pill alongside the new one until the next
  // full data reload wiped it. Escape needs the same guard so a trailing
  // blur can't still commit a value the user just cancelled.
  let settled = false;
  const commit = async () => {
    if (settled) return;
    settled = true;
    const raw = input.value.trim();
    let val = raw;
    if (inputType === "duration") {
      const parsed = raw === "" ? null : parseDurationInput(raw);
      if (raw !== "" && parsed == null) {
        // Unparseable ("abc") — don't save garbage, just revert like a no-op
        input.insertAdjacentHTML("afterend", orig);
        input.remove();
        return;
      }
      val = parsed == null ? "" : String(parsed);
    }
    if (val !== currentValue) {
      await window.__commitField(todoId, field, val);
    } else {
      input.insertAdjacentHTML("afterend", orig);
      input.remove();
    }
  };
  const cancel = () => {
    if (settled) return;
    settled = true;
    input.insertAdjacentHTML("afterend", orig);
    input.remove();
  };

  input.addEventListener("blur", commit);
  input.addEventListener("keydown", e => {
    if (e.key === "Enter") { e.preventDefault(); input.blur(); }
    if (e.key === "Escape") { cancel(); }
  });
}

function saveCategory(todoId, value) {
  window.__commitField(todoId, "category", value);
}

/* ---- Editable pill builders (one source for both views) ---- */

function pillDate(t) {
  return `<span class="meta-pill date-pill editable" onclick="editField(event,'${t.id}','due_on','date','${t.due_on || ""}')" title="Click to change date — re-sorts the list">${t.due_on ? fmtDate(t.due_on) : "+ Date"}</span>`;
}

function pillHdd(t) {
  const cls = (t.overrides || []).includes("hdd") ? "hdd overridden" : "hdd";
  if (t.in_revisions && !t.hdd) {
    return `<span class="meta-pill revision-hdd editable" onclick="editField(event,'${t.id}','hdd','date','')" title="Task is back for revisions with no deadline yet — picking a date creates a Revision step in Basecamp">+ Revision HDD</span>`;
  }
  return `<span class="meta-pill ${cls} editable" onclick="editField(event,'${t.id}','hdd','date','${t.hdd || ""}')" title="Click to edit — updates Basecamp step due date">${t.hdd ? "HDD " + fmtDate(t.hdd) : "+ HDD"}</span>`;
}

// Reply Needed: a manual-only flag for a to-do that's really a pending
// reply/clarification (an AM comment asking a question, not requesting a
// deliverable) rather than new production work. Stays visible everywhere
// — this is a toggle, not an edit — but its hours drop out of capacity
// math (calcCapacity) once set. Always rendered so there's a way to turn
// it ON in the first place, not just show it once already flagged.
function replyBadgeHTML(t) {
  const on = !!t.reply_needed;
  const title = on
    ? "Marked as Reply Needed — excluded from capacity. Click to unmark."
    : "Mark as Reply Needed — flags this as a pending reply/question, not production work, and excludes it from capacity";
  return `<button class="reply-toggle${on ? " on" : ""}" onclick="event.stopPropagation();toggleReplyNeeded('${t.id}', ${!on})" title="${title}">↩${on ? " Reply Needed" : ""}</button>`;
}

function toggleReplyNeeded(todoId, on) {
  window.__commitField(todoId, "reply_needed", on ? "1" : "");
}

function estimateGuideLink(category) {
  if (!category || ESTIMATE_GUIDE_EXCLUDE.has(category)) return "";
  return `<button class="eg-link" onclick="event.stopPropagation();openEstimateGuidePanel('${esc(category)}')" title="See the estimate guide for ${esc(category)}">guide</button>`;
}

function pillEst(t) {
  const cls = (t.overrides || []).includes("est") ? "est overridden" : "est";
  const pill = `<span class="meta-pill ${cls} editable" onclick="editField(event,'${t.id}','est','number','${t.est ?? ""}')" title="Click to edit — updates Everhour estimate">${t.est != null ? "EST " + t.est + "h" : "+ EST"}</span>`;
  return t.est == null ? pill + estimateGuideLink(t.category) : pill;
}

function pillTrueEst(t, isCompleted = false) {
  const stepDone = t.designer_step && t.designer_step.completed;
  if (t.true_est != null) {
    return `<span class="meta-pill true-est editable" onclick="editField(event,'${t.id}','true_est','number','${t.true_est}')" title="Corrected estimate used for capacity — clear to revert to EST">TRUE ${t.true_est}h</span>`;
  }
  if (!isCompleted && !stepDone && t.est > 0 && (t.logged || 0) >= t.est) {
    return `<span class="meta-pill true-est needed editable" onclick="editField(event,'${t.id}','true_est','number','')" title="Logged hours reached EST but the task is still active, so it counts 0 toward capacity — set a true estimate">+ True EST</span>` + estimateGuideLink(t.category);
  }
  return "";
}

// Best-guess deep link into Everhour's own web app for this task, built on
// the id scheme (b3:{basecamp_todo_id}) everhour.py already uses
// successfully for every real API call this app makes — Everhour's own
// docs don't document a URL format for this, so if it lands on the wrong
// page, this one line is the fix.
//
// CONFIRMED live 2026-08-25 (Richard copied a real URL out of Everhour):
// #/members/{everhour_user_id}/timelog(view:b3:{basecamp_todo_id}) — the
// assignee's own Everhour user id, not just the task id. Every render
// call site threads that person's eh_id down to here; if it's missing
// (shouldn't happen — every designer and Richard both have one — but
// defensively) the button is simply omitted rather than link to a
// half-built URL.
function everhourTaskUrl(ehId, todoId) {
  return `https://app.everhour.com/#/members/${ehId}/timelog(view:b3:${todoId})`;
}

function pillLogged(t, ehId) {
  const logged = t.logged || 0;
  const cls = (t.overrides || []).includes("logged") ? "overridden" : "";
  const loggedPill = `<span class="meta-pill ${cls} editable" onclick="editField(event,'${t.id}','logged','duration','${logged}')" title="Click to log time — try 1h, 30m, 1h30m, or a bare number for hours">${logged > 0 ? logged + "h" : "+ Log"}</span>`;
  const everhourBtn = ehId
    ? `<a class="everhour-btn" href="${everhourTaskUrl(ehId, t.id)}" target="_blank" rel="noopener" onclick="event.stopPropagation()" title="Add time in Everhour"><img src="/static/img/icons/everhour.svg" class="everhour-icon" alt="Everhour" /></a>`
    : "";
  return `<span class="logged-cell">${loggedPill}${everhourBtn}</span>`;
}

// One distinct, legible-as-text color per category (13 total, matching
// parsers.py's CATEGORIES) so the category column/badge is scannable at a
// glance without reading every label. Admin/Misc. get muted greys —
// they're the non-deliverable categories excluded from QA, revisions
// tracking, and delegation suggestions elsewhere in the app, and look the
// part here too. Where a category rolls up to a service that already has
// an established color in the Capacity chart (Multi/IPM/Email — see
// app.js's CAP_SERIES), this reuses that same color for consistency.
const CATEGORY_COLORS = {
  "Branding/Logo - Creation/Edits": "#7c3aed",
  "Print - Collateral/Packaging": "#db2777",
  "Web - Sites/Applications/UI": "#2563eb",
  "Web - Maintenance": "#0891b2",
  "Web - Design QA": "#0ea5e9",
  "Email - Campaigns/Signatures": "#008300",
  "LP - New": "#ea580c",
  "LP - Maintenance": "#b45309",
  "Digital - Banner/Display Ads": "#65a30d",
  "Multi - Photo/Video/Edits": "#1baf7a",
  "IPM - Campaigns/Reports": "#eda100",
  "SM - templates/graphics/reels": "#e11d48",
  "Graphic Design": "#c026d3",
  "Misc.": "#78716c",
  "Admin": "#57534e",
};
function categoryColor(cat) { return CATEGORY_COLORS[cat] || "#78716c"; }

// Light tint background + solid color text/border — same "badge" language
// as .category-badge already used elsewhere, just per-category instead of
// one flat accent color for every category.
function categoryBadgeHTML(cat) {
  const c = categoryColor(cat);
  return `<span class="category-badge" style="background:${c}22;color:${c};border:1px solid ${c}55">${esc(cat || "")}</span>`;
}

function selCategory(t) {
  const catOptions = CATEGORIES.map(c =>
    `<option value="${c}"${c === (t.category || "") ? " selected" : ""}>${c}</option>`
  ).join("");
  const cls = (t.overrides || []).includes("category") ? "category-select overridden" : "category-select";
  const c = categoryColor(t.category);
  return `<select class="${cls}" style="background:${c}22;color:${c};border-color:${c}55"
    onchange="saveCategory('${t.id}', this.value)" title="Task category">${catOptions}</select>`;
}

// Progress against the stable allocation window max(est, true_est) —
// never the moving max(est, logged) capacity floor
function progressBlock(t, color, ehId) {
  const allocTotal = Math.max(t.est ?? 0, t.true_est ?? 0);
  const logged = t.logged || 0;
  const overBy = t.over_by || 0;
  const stepComplete = t.designer_step && t.designer_step.completed;
  const barPct = stepComplete ? 100 : (allocTotal > 0 ? Math.min(100, logged / allocTotal * 100) : 0);
  const loggedEl = pillLogged(t, ehId);
  if (allocTotal <= 0) return `<div class="progress-wrap">${loggedEl}</div>`;
  const barColor = overBy > 0 ? "var(--danger)" : color;
  const overBadge = overBy > 0 ? `<span class="over-budget-badge">+${overBy}h over</span>` : "";
  return `<div class="progress-wrap">
    <div class="progress-bar-outer"><div class="progress-bar-inner" style="width:${barPct}%;background:${barColor}"></div></div>
    <span class="progress-label">${logged}h / ${allocTotal}h ${overBadge}</span>
    ${loggedEl}
  </div>`;
}

function progressCellCompact(t, color) {
  const allocTotal = Math.max(t.est ?? 0, t.true_est ?? 0);
  const logged = t.logged || 0;
  const stepComplete = t.designer_step && t.designer_step.completed;
  const barPct = stepComplete ? 100 : (allocTotal > 0 ? Math.min(100, logged / allocTotal * 100) : 0);
  const overTxt = (t.over_by || 0) > 0 ? ` <span class="ov-over">+${t.over_by}h over</span>` : "";
  if (allocTotal <= 0) return `<span class="ov-muted">${logged ? logged + "h logged" : "&mdash;"}</span>`;
  return `<div class="ov-prog"><div class="ov-prog-track"><div class="ov-prog-fill" style="width:${barPct}%;background:${color}"></div></div><span class="ov-muted">${logged}h / ${allocTotal}h</span>${overTxt}</div>`;
}

// Groups an HDD into the same three buckets Basecamp's own "My Tasks"
// report uses (Due This Week / Due Next Week / Due Later) — only
// meaningful when the table is actually sorted by HDD; a different sort
// would put same-week tasks in scattered positions and the dividers
// would be misleading, so buildTaskTable only calls this when sort.key
// === "hdd".
function _hddWeekLabel(hdd) {
  if (!hdd) return "No HDD";
  const nextMon = getWeekBounds(1).start;
  const afterMon = getWeekBounds(2).start;
  if (hdd < nextMon) return "Due This Week";
  if (hdd < afterMon) return "Due Next Week";
  return "Due Later";
}

// "From" cell for My Stuff's priority-grouped table only (opts.showSender):
// who the task is really from (server-resolved, see main.py's
// _resolve_sender) plus an inline overdue badge — Richard's call was to
// put sender + overdue status on the row itself rather than a separate
// panel. Not used on designer pages/Team Pulse — sender_name is only ever
// populated for Richard's own todos, so this cell would just be empty
// dashes there.
function fromCellHTML(t) {
  if (!t.sender_name) return `<span class="ov-muted">&mdash;</span>`;
  let overdueBadge = "";
  if (t.hdd && t.hdd < localISO(new Date())) {
    const days = Math.max(1, Math.round((new Date(localISO(new Date())) - new Date(t.hdd)) / 86400000));
    overdueBadge = ` <span class="ov-pill late" title="${days} day${days === 1 ? "" : "s"} past HDD">${days}d late</span>`;
  }
  return `<span class="sender-name">${esc(t.sender_name)}</span>${overdueBadge}`;
}

/* ---- Editable task table — the Overview expanded row and the designer
   page render exactly this ---- */
/* Working days a task has been back for revisions — computed server-side
   (revisions_waiting_days: skips weekends, OOO, and office-closed days,
   counted from when it came back to the designer). Same day = 0. */
function revisionWaitingDays(t) {
  if (typeof t.revisions_waiting_days === "number") return t.revisions_waiting_days;
  if (!t.revisions_since) return null;
  return Math.max(0, Math.floor((Date.now() - new Date(t.revisions_since)) / 86400000));
}
function revisionWaitingText(t) {
  const n = revisionWaitingDays(t);
  if (n === null || n === 0) return "";
  return ` · ${n} day${n === 1 ? "" : "s"} waiting`;
}
function revisionPillHTML(t) {
  const n = revisionWaitingDays(t);
  const label = n === 0 ? "back today" : n === null ? "waiting" : `waiting ${n}d`;
  return `<span class="ov-pill revision">&#8617; ${label}</span>`;
}

function buildTaskTable(todos, color, opts = {}) {
  if (!todos.length) return `<div class="attention-empty">No active tasks this week.</div>`;
  const showSpotlight = !!opts.spotlight;
  const showSender = !!opts.showSender;
  const atCap = opts.spotlight && opts.spotlight.atCap;
  const sort = opts.sort || null;
  const sortFn = opts.sortFn || "";
  const th = (label, key, tooltip) => sortableTh(label, key, sort, sortFn, tooltip);
  const groupByHdd = sort && sort.key === "hdd";
  const colCount = (showSpotlight ? 10 : 9) + (showSender ? 1 : 0);
  let lastGroup = null;
  const rowsArr = [];
  todos.forEach(t => {
    if (groupByHdd) {
      const grp = _hddWeekLabel(t.hdd);
      if (grp !== lastGroup) {
        rowsArr.push(`<tr class="ov-week-divider"><td colspan="${colCount}">${grp}</td></tr>`);
        lastGroup = grp;
      }
    }
    let revNote = "";
    if (t.in_revisions) {
      revNote = `<div class="ov-revnote">&#8617; back for revisions${revisionWaitingText(t)}</div>`;
    }
    rowsArr.push(`<tr class="ov-task-row">
      ${showSpotlight ? `<td>${spotlightStarHTML(t, atCap)}</td>` : ""}
      ${showSender ? `<td class="ov-sender">${fromCellHTML(t)}</td>` : ""}
      <td class="ov-client">${esc(cleanClient(t.bucket_name)) || "&mdash;"}</td>
      <td class="ov-title" title="${esc(t.title)}">${t.url
        ? `<a href="${t.url}" target="_blank" onclick="event.stopPropagation()">${esc(truncate(t.title, 52))}</a>`
        : esc(truncate(t.title, 52))} ${replyBadgeHTML(t)}${revNote}</td>
      <td>${pillDate(t)}</td>
      <td>${pillHdd(t)}</td>
      <td>${pillEst(t)}</td>
      <td>${pillTrueEst(t) || `<span class="ov-muted">&mdash;</span>`}</td>
      <td>${pillLogged(t, opts.ehId)}</td>
      <td>${selCategory(t)}</td>
      <td>${progressCellCompact(t, color)}</td>
      <td>${t.url ? `<a href="${t.url}" target="_blank" class="link-btn" title="Open in Basecamp" onclick="event.stopPropagation()">&#8599;</a>` : ""}</td>
    </tr>`);
  });
  const rows = rowsArr.join("");
  return `<table class="ov-table">
    <thead><tr>${showSpotlight ? "<th></th>" : ""}${showSender ? "<th>From</th>" : ""}${th("Client", "client")}${th("Task", "task")}${th("Date", "date")}${th("HDD", "hdd")}${th("EST", "est")}${th("True", "true_est")}${th("Logged", "logged")}${th("Category", "category")}${th("Progress", "progress")}<th></th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

/* ---- Task card, shared by Designer Workload cards and the Spotlight
   section (spotlightOpts = null hides the star entirely) ---- */
function renderTodoItem(t, color, isCompleted = false, pulledForward = false, spotlightOpts = null, ehId = null, draggable = false) {
  const dateStr = pillDate(t);
  const hddStr = pillHdd(t);
  const estStr = pillEst(t);
  const trueEstStr = pillTrueEst(t, isCompleted);
  const progressHtml = progressBlock(t, color, ehId);
  const catStr = selCategory(t);

  const clientName = cleanClient(t.bucket_name);
  const clientLabel = clientName
    ? `<div class="todo-client">${esc(clientName)}</div>`
    : "";

  const pulledBadge = pulledForward
    ? `<div class="pulled-forward-badge">↓ starting this week</div>`
    : "";

  let revisionBadge = "";
  if (t.in_revisions) {
    revisionBadge = `<div class="revision-badge" title="Designer finished their step but the task was sent back — no revision deadline set yet">↩ Revisions${revisionWaitingText(t)}</div>`;
  }

  const spotlightBtn = spotlightOpts ? spotlightStarHTML(t, spotlightOpts.atCap) : "";
  const dragAttrs = draggable
    ? ` draggable="true" data-todo-id="${t.id}"
        ondragstart="_spotlightDragStart(event)" ondragover="_spotlightDragOver(event)"
        ondrop="_spotlightDrop(event)" ondragend="_spotlightDragEnd(event)"`
    : "";
  const dragHandle = draggable ? `<span class="spotlight-drag-handle" title="Drag to reorder">&#8942;&#8942;</span>` : "";

  return `
  <li class="todo-item${isCompleted ? " todo-done" : ""}${pulledForward ? " pulled-forward" : ""}"${dragAttrs} id="todo-${t.id}">
    ${dragHandle}
    <div class="todo-item-left">
      ${clientLabel}
      <div class="todo-item-title" title="${esc(t.title)}">${isCompleted ? `<s>${esc(truncate(t.title, 60))}</s>` : esc(truncate(t.title, 60))} ${replyBadgeHTML(t)}</div>
      <div class="todo-meta">${dateStr}${hddStr}${estStr}${trueEstStr}</div>
      <div class="todo-category">${catStr}${pulledBadge}${revisionBadge}</div>
      ${progressHtml}
    </div>
    <div class="todo-item-actions">
      ${spotlightBtn}
      ${t.url ? `<a href="${t.url}" target="_blank" class="link-btn" title="Open in Basecamp">↗</a>` : ""}
    </div>
  </li>`;
}

/* ---- Spotlight — up to 10 tasks a designer (or Richard, for My Stuff) can
   pin to the top of their own page. Toggled via a star on each task; the
   page defines window.__commitSpotlight(todoId, on) the same way it
   defines window.__commitField. ---- */
const SPOTLIGHT_MAX = 10;

function spotlightStarHTML(t, atCap) {
  const disabled = !t.is_spotlighted && atCap;
  const title = t.is_spotlighted
    ? "Remove from Spotlight"
    : (disabled ? `Spotlight is full (${SPOTLIGHT_MAX}/${SPOTLIGHT_MAX}) — remove one first` : "Add to Spotlight");
  const icon = t.is_spotlighted ? "/static/img/icons/lightbulb-on.png" : "/static/img/icons/lightbulb-off.png";
  return `<button class="spotlight-star${t.is_spotlighted ? " on" : ""}"${disabled ? " disabled" : ""}
    onclick="event.stopPropagation();toggleSpotlight('${t.id}', ${!t.is_spotlighted})" title="${title}"><img src="${icon}" class="spotlight-bulb" alt="" /></button>`;
}

function toggleSpotlight(todoId, on) {
  window.__commitSpotlight(todoId, on);
}

function buildSpotlightSection(todos, color, ehId) {
  const spotlighted = todos
    .filter(t => t.is_spotlighted && !t.is_complete)
    .sort((a, b) => (a.spotlight_position ?? 0) - (b.spotlight_position ?? 0));
  if (!spotlighted.length) return "";
  const draggable = spotlighted.length > 1;
  const items = spotlighted.map(t => renderTodoItem(t, color, false, false, { atCap: false }, ehId, draggable)).join("");
  return `<div class="pulse-panel spotlight-panel">
    <div class="spotlight-head">
      <div class="spotlight-title"><img src="/static/img/icons/lightbulb-on.png" class="spotlight-bulb" alt="" /> Spotlight</div>
      <div class="spotlight-count">${spotlighted.length}/${SPOTLIGHT_MAX}</div>
    </div>
    <ul class="designer-todos spotlight-list">${items}</ul>
  </div>`;
}

/* ---- Spotlight drag-to-reorder — plain HTML5 drag/drop, no library.
   Reorders the <li> elements client-side on drop (instant feedback),
   then commits the new order via window.__commitSpotlightOrder, which
   each page defines (designer.js hits /api/my/{token}/spotlight/order,
   app.js hits /api/spotlight/order for Richard's own My Stuff list) —
   same split as the existing __commitSpotlight star toggle. ---- */
let _spotlightDragId = null;

function _spotlightDragStart(e) {
  _spotlightDragId = e.currentTarget.dataset.todoId;
  e.dataTransfer.effectAllowed = "move";
  e.currentTarget.classList.add("spotlight-dragging");
}

function _spotlightDragOver(e) {
  e.preventDefault(); // required to allow a drop at all
  e.dataTransfer.dropEffect = "move";
}

function _spotlightDragEnd(e) {
  e.currentTarget.classList.remove("spotlight-dragging");
}

function _spotlightDrop(e) {
  e.preventDefault();
  const targetId = e.currentTarget.dataset.todoId;
  const list = e.currentTarget.closest(".spotlight-list");
  if (!list || !_spotlightDragId || _spotlightDragId === targetId) return;
  const items = Array.from(list.children);
  const fromEl = items.find(li => li.dataset.todoId === _spotlightDragId);
  const toEl = items.find(li => li.dataset.todoId === targetId);
  if (!fromEl || !toEl) return;
  const fromIdx = items.indexOf(fromEl), toIdx = items.indexOf(toEl);
  if (fromIdx < toIdx) toEl.after(fromEl); else toEl.before(fromEl);
  const newOrder = Array.from(list.children).map(li => li.dataset.todoId);
  _spotlightDragId = null;
  window.__commitSpotlightOrder(newOrder);
}

/* ---- Sort — client-side only, mirrors the existing By-load/By-availability
   toggle pattern (session state, no persistence). Triggered by clicking a
   column header (see sortableTh below) rather than a separate control, so
   it works the same on mobile as the rest of the already-scrollable table. ---- */
function sortTodos(todos, key, dir = "asc") {
  if (!key) return [...todos];
  const arr = [...todos];
  const mul = dir === "asc" ? 1 : -1;
  const byStr = (a, b) => (a || "").localeCompare(b || "") * mul;
  const byNum = (a, b) => ((a || 0) - (b || 0)) * mul;
  switch (key) {
    case "client":   return arr.sort((a, b) => byStr(cleanClient(a.bucket_name), cleanClient(b.bucket_name)));
    case "task":     return arr.sort((a, b) => byStr(a.title, b.title));
    case "date":     return arr.sort((a, b) => byStr(a.due_on || "9999-99-99", b.due_on || "9999-99-99"));
    case "hdd":      return arr.sort((a, b) => byStr(a.hdd || "9999-99-99", b.hdd || "9999-99-99"));
    case "est":      return arr.sort((a, b) => byNum(a.est, b.est));
    case "true_est": return arr.sort((a, b) => byNum(a.true_est, b.true_est));
    case "logged":   return arr.sort((a, b) => byNum(a.logged, b.logged));
    case "category": return arr.sort((a, b) => byStr(a.category, b.category));
    case "progress": return arr.sort((a, b) => byNum(a.progress, b.progress));
    default:         return arr;
  }
}

// One clickable <th> — label + a direction arrow that only shows once this
// column is the active sort. sortFnName is the page's setXSort(key) global;
// sort (possibly null, meaning "no column picked yet") only affects which
// header shows the active arrow, not whether headers are clickable at all.
function sortableTh(label, key, sort, sortFnName, tooltip) {
  // ⓘ sits to the left of the label so the tooltip triggers on the icon
  // itself, not on hovering the whole (clickable, sortable) header cell.
  // Custom-styled hover box instead of the native title tooltip.
  const icon = tooltip
    ? `<span class="th-info-wrap"><span class="th-info">&#9432;</span><span class="th-tooltip">${esc(tooltip)}</span></span>`
    : "";
  if (!sortFnName) return `<th>${icon}${label}</th>`;
  const active = !!sort && sort.key === key;
  const arrow = active ? (sort.dir === "asc" ? " ▲" : " ▼") : "";
  return `<th class="sortable${active ? " active" : ""}" onclick="${sortFnName}('${key}')">${icon}${label}<span class="sort-arrow">${arrow}</span></th>`;
}

/* ---- To Delegate — shared by the manager's own tab and a delegate-enabled
   designer's own page (both target the same #unassigned-list/#unassigned-count
   ids, so this one implementation drives both). ---- */
let _unassignedData = [];
let _unassignedSort = { key: null, dir: "asc" };
// The full team roster, for the suggested-designer dropdown — fetched once
// (it barely changes) rather than depending on whichever host-specific
// global (app.js's _designerData, designer.js's _pulseDesignerData) happens
// to be loaded, so this component works the same on both pages.
let _delegationRoster = [];

function setUnassignedSort(key) {
  _unassignedSort = _unassignedSort.key === key
    ? { key, dir: _unassignedSort.dir === "asc" ? "desc" : "asc" }
    : { key, dir: "asc" };
  renderUnassigned();
}

async function loadUnassigned() {
  const [todos] = await Promise.all([
    fetchWithTimeout("/api/unassigned").then(r => r.json()).catch(() => []),
    loadDelegationRoster(),
  ]);
  _unassignedData = todos;
  document.getElementById("unassigned-count").textContent = todos.length || "";
  renderUnassigned();
  loadPipelinePoolNote();
}

async function loadDelegationRoster() {
  // BUG FIX 2026-09-24: this used to fetch once per page load and cache
  // forever ("avatars/colors barely change" — true, but this same object
  // also carries each designer's live task list, which changes constantly,
  // especially right after an Auto Assign). Confirmed live: a designer's
  // capacity bar didn't reflect a task assigned minutes earlier because
  // this was never re-fetched. /api/designers is server-cached already
  // (not a live Basecamp hit), so refetching here on every loadUnassigned()
  // call is cheap.
  _delegationRoster = await fetchWithTimeout("/api/designers").then(r => r.json()).catch(() => _delegationRoster);
}

// Design-pool forecast note: hours due this week in categories with no
// fixed assignee (LP/Web/Print/Branding/Digital-Ads — shared across the
// whole Design pool). Per-person forecast for the four deterministic
// categories shows inline on Team Pulse instead (see _pulsePipelineNoteHTML).
async function loadPipelinePoolNote() {
  const el = document.getElementById("pipeline-pool-note");
  if (!el) return;
  const data = await fetchWithTimeout("/api/pipeline-forecast").then(r => r.json()).catch(() => null);
  const hours = data && data.design_pool_hours;
  el.textContent = hours ? `Design pool: +${hours}h due this week (unassigned)` : "";
}

// Live capacity gauge above the table — one column per designer, one bar
// per weekday, filling as Richard actually assigns rows to that person
// (picks them in the Designer dropdown) so he knows when to stop loading
// someone up for a given day. Bar height/color is (that designer's
// existing real workload due that day) + (rows he's explicitly picked
// them for in this session) against the standard 6.5h/day.
//
// BUG FIX 2026-09-23: originally this second part counted EVERY row the
// suggestion engine had defaulted to that person, not just ones Richard
// had actually acted on — so the bar reflected dozens of untouched
// algorithm guesses as if they were real decisions. Confirmed live:
// Dexter showed 33.8h Thursday / 64h Friday from 25 unreviewed queue
// rows, when his real assigned work those days was 2h / 0h. Now only
// counts a row once its "delegate_designer" override actually exists
// (the dropdown's been touched) — an untouched suggestion contributes
// nothing until he decides to act on it.
//
// Deliberately the *inverse* of the day planner's capRing color
// language: there, green means "lots of room"; here, green means "day's
// nicely packed" — the goal of delegating is filling days, not emptying
// them. Confirmed with Richard 2026-09-21: no auto-scheduling anywhere in
// this — purely a read-out to guide manual decisions.
// Rolling 5-business-day window starting today, not the fixed Mon-Fri of
// the calendar week — confirmed with Richard 2026-09-24: on a Thursday he
// wants to see Thursday/Friday then next Monday-Wednesday, not
// Monday-Wednesday days that have already passed. A weekend "today" rolls
// forward to the next Monday naturally (the weekday check just keeps
// skipping Sat/Sun until it finds one). Letters are derived from each
// date's real weekday (not a hardcoded M-T-W-T-F) since the window can
// span two different calendar weeks.
function _rollingBusinessDays(n) {
  const days = [];
  const cursor = new Date();
  cursor.setHours(12, 0, 0, 0); // avoid DST/midnight edge cases
  while (days.length < n) {
    const dow = cursor.getDay(); // 0=Sun..6=Sat
    if (dow !== 0 && dow !== 6) days.push(localISO(cursor));
    cursor.setDate(cursor.getDate() + 1);
  }
  return days;
}

function renderDelegationCapacityStrip() {
  if (!_delegationRoster.length) return "";
  const days = _rollingBusinessDays(5);
  const WEEKDAY_LETTERS = ["S", "M", "T", "W", "T", "F", "S"]; // matches Date.getDay()
  const dayLetters = days.map(dt => WEEKDAY_LETTERS[new Date(dt + "T12:00:00").getDay()]);

  const cards = _delegationRoster.map(d => {
    const ptoDates = new Set((d.pto || []).map(p => p.date));

    // Solid fill = assigned work only; that alone sets the color, the
    // number, and what "full" means (confirmed with Richard 2026-10-19 —
    // picks far down the list were filling bars he was using to decide
    // the row in front of him). Rows he's picked this person for but not
    // yet Auto Assigned show as a grey striped segment stacked on top, so
    // he can see where they'd land without mistaking them for real work.
    // Picked hours = (schedule with picks) - (schedule without), so they
    // land wherever the same scheduler would put them.
    const hoursByDay = _scheduleHoursByDay(d.todos || [], days, ptoDates);
    const picks = _unassignedData
      .filter(t => (t.overrides || []).includes("delegate_designer")
        && t.chosen_designer_bc_id === d.bc_id && t.chosen_hdd && (t.chosen_est || 0) > 0)
      .map(t => ({ bucket_name: t.bucket_name, hdd: t.chosen_hdd, has_hdd: true,
                   total_hours: t.chosen_est, logged: 0, is_complete: false, is_misc: false }));
    const withPicks = picks.length ? _scheduleHoursByDay([...(d.todos || []), ...picks], days, ptoDates) : hoursByDay;

    const bars = days.map((dt, i) => {
      const ooo = ptoDates.has(dt);
      const hrs = hoursByDay[dt];
      const picked = Math.max(0, Math.round(((withPicks[dt] || 0) - hrs) * 10) / 10);
      const pct = Math.min(100, (hrs / WORK_HOURS) * 100);
      const pickPct = Math.min(100 - pct, (picked / WORK_HOURS) * 100);
      // Same thresholds as capacityBarCls, per day against 6.5h; a day
      // with nothing assigned stays the neutral empty track.
      const dayCls = hrs > 0 ? capacityBarCls(hrs, WORK_HOURS) : null;
      const cls = ooo ? "cap-bar-ooo" : !dayCls ? "cap-bar-empty"
        : dayCls === "cap-over" ? "cap-bar-over" : dayCls === "cap-full" ? "cap-bar-full"
        : dayCls === "cap-filling" ? "cap-bar-partial" : "cap-bar-low";
      const tip = ooo ? `${esc(d.name)} — ${dayLetters[i]} ${fmtDate(dt)}: Out of office`
        : `${esc(d.name)} — ${dayLetters[i]} ${fmtDate(dt)}: ${hrs.toFixed(1)}h assigned / ${WORK_HOURS}h`
          + (picked > 0 ? ` + ${picked.toFixed(1)}h picked (not yet assigned)` : "");
      return `
        <div class="cap-bar-cell" title="${tip}">
          <div class="cap-bar-track ${cls}">
            <div class="cap-bar-fill" style="height:${ooo ? 0 : pct}%"></div>
            ${!ooo && picked > 0 ? `<div class="cap-bar-pick" style="height:${pickPct}%"></div>` : ""}
          </div>
          <div class="cap-bar-label">${dayLetters[i]}</div>
          <div class="cap-bar-hours">${ooo ? "OOO" : (hrs > 0 ? Math.round(hrs * 10) / 10 : "–")}</div>
        </div>`;
    }).join("");

    const avatarImg = `<img class="cap-avatar" src="${d.avatar || ""}" alt="${esc(d.name)}" onerror="this.style.visibility='hidden'" />`;
    const avatar = d.link
      ? `<a href="${d.link}" target="_blank" title="Open ${esc(d.name)}'s dashboard">${avatarImg}</a>`
      : avatarImg;

    return `
      <div class="cap-designer-card">
        ${avatar}
        <div class="cap-designer-name">${esc(d.name)}</div>
        <div class="cap-bars-row">${bars}</div>
      </div>`;
  }).join("");

  return `<div class="cap-strip">${cards}</div>`;
}

function renderUnassigned() {
  const root = document.getElementById("unassigned-list");
  const todos = _unassignedData;
  const capMount = document.getElementById("delegation-capacity-mount");
  if (!todos.length) {
    root.innerHTML = `<div class="loading-cell">Fetching from Basecamp — may take up to 60s on first load…</div>`;
    if (capMount) capMount.innerHTML = "";
    return;
  }
  const sorted = sortTodos(todos, _unassignedSort.key, _unassignedSort.dir);
  const th = (label, key, tooltip) => sortableTh(label, key, _unassignedSort.key ? _unassignedSort : null, "setUnassignedSort", tooltip);
  const rows = sorted.map(t => {
    const due = t.due_on ? formatDue(t.due_on) : "";
    const titleHtml = t.url
      ? `<a href="${t.url}" target="_blank">${esc(t.title)}</a>`
      : esc(t.title);
    return `<tr>
      <td>${esc(cleanClient(t.bucket_name))}</td>
      <td><div class="todo-title">${titleHtml}</div></td>
      <td>${selCategory(t)}</td>
      <td><span class="due-date ${dueCls(t.due_on)}">${due}</span></td>
      <td>${selDelegateDesigner(t)}</td>
      <td>${inputDelegateHdd(t)}</td>
      <td>${inputDelegateEst(t)}</td>
      <td><button class="btn btn-primary btn-sm" data-autoassign="${t.id}" onclick="autoAssignUnassigned('${t.id}')">Auto Assign</button></td>
    </tr>`;
  }).join("");
  if (capMount) capMount.innerHTML = renderDelegationCapacityStrip();
  root.innerHTML = `
    <table class="data-table">
    <thead><tr>
      ${th("Client", "client")}
      ${th("Task", "task")}
      ${th("Category", "category")}
      ${th("Due Date", "date")}
      ${th("Designer", null, "Suggested by who has the most room this week — change to override")}
      <th>HDD</th>
      <th>EST</th>
      <th></th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

// Highlights a suggestion that's been manually overridden, same visual
// language as the category dropdown's "overridden" state.
// Flags anyone OOO today right in the option label — the suggestion
// itself already excludes them server-side (see main.py's
// _suggest_designer_bc_id), but a manual override could still pick
// someone out, so this is a visible heads-up rather than a hard block.
function _isRosterOOOToday(d) {
  const today = localISO(new Date());
  return (d.pto || []).some(p => p.date === today);
}

function selDelegateDesigner(t) {
  if (!_delegationRoster.length) return `<span class="loading-cell">…</span>`;
  const chosen = t.chosen_designer_bc_id;
  const overridden = chosen !== t.suggested_designer_bc_id;
  // Always offered, so a stale or wrong pick can be cleared to no one —
  // not just changed to someone else. Value "0" = explicitly nobody.
  const blank = `<option value="0"${chosen ? "" : " selected"}>— pick —</option>`;
  const options = _delegationRoster.map(d =>
    `<option value="${d.bc_id}"${d.bc_id === chosen ? " selected" : ""}>${esc(d.name)}${_isRosterOOOToday(d) ? " (OOO today)" : ""}</option>`
  ).join("");
  return `<select class="category-select${overridden ? " overridden" : ""}"
    onchange="saveDelegateDesigner('${t.id}', this.value)"
    title="Suggested by capacity, excluding anyone OOO today — change to override">${blank}${options}</select>`;
}

async function saveDelegateDesigner(todoId, value) {
  const bcId = parseInt(value, 10) || 0;  // 0 = "— pick —", cleared to nobody
  await fetch(`/api/unassigned/${encodeURIComponent(todoId)}/delegation`, {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ designer_bc_id: bcId }),
  }).catch(() => {});
  const t = _unassignedData.find(x => String(x.id) === String(todoId));
  if (t) t.chosen_designer_bc_id = bcId || null;
  renderUnassigned();
}

function inputDelegateHdd(t) {
  const overridden = t.chosen_hdd !== t.suggested_hdd;
  return `<input type="date" class="priority-input${overridden ? " overridden" : ""}" style="min-width:130px"
    value="${t.chosen_hdd || ""}" onchange="saveDelegateHdd('${t.id}', this.value)" />`;
}

async function saveDelegateHdd(todoId, value) {
  await fetch(`/api/unassigned/${encodeURIComponent(todoId)}/delegation`, {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ hdd: value || null }),
  }).catch(() => {});
  const t = _unassignedData.find(x => String(x.id) === String(todoId));
  if (t) t.chosen_hdd = value || t.suggested_hdd;
  renderUnassigned();
}

function inputDelegateEst(t) {
  const overridden = t.chosen_est !== t.suggested_est;
  const val = t.chosen_est != null ? t.chosen_est : "";
  return `<input type="number" step="0.5" min="0" style="width:64px" class="priority-input${overridden ? " overridden" : ""}"
    value="${val}" onchange="saveDelegateEst('${t.id}', this.value)" />`;
}

async function saveDelegateEst(todoId, value) {
  const num = value === "" ? null : parseFloat(value);
  await fetch(`/api/unassigned/${encodeURIComponent(todoId)}/delegation`, {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ est: num }),
  }).catch(() => {});
  const t = _unassignedData.find(x => String(x.id) === String(todoId));
  if (t) t.chosen_est = num != null ? num : t.suggested_est;
  renderUnassigned();
}

// Creates the Basecamp step (due date + assignee), sets the Everhour
// estimate, and posts the heads-up comment — see api_auto_assign's
// docstring on the backend for exactly what runs.
async function autoAssignUnassigned(todoId) {
  const t = _unassignedData.find(x => String(x.id) === String(todoId));
  if (!t) return;
  if (!t.chosen_designer_bc_id) { alert("Pick a designer before Auto Assign."); return; }
  if (!t.chosen_hdd) { alert("Pick a due date before Auto Assign."); return; }
  const designerName = _delegationRoster.find(d => d.bc_id === t.chosen_designer_bc_id)?.name || "this designer";
  if (!confirm(`Assign "${t.title}" to ${designerName}?\n\nHDD: ${t.chosen_hdd}\nEST: ${t.chosen_est || 0}h\n\nThis creates a step in Basecamp and posts a comment on the to-do.`)) return;

  const btn = document.querySelector(`button[data-autoassign="${CSS.escape(String(todoId))}"]`);
  if (btn) { btn.disabled = true; btn.textContent = "Assigning…"; }
  // A delegate designer's page sets window.__autoAssignQuery so the
  // backend can run this Auto Assign under their own Basecamp login.
  const res = await fetch(`/api/unassigned/${encodeURIComponent(todoId)}/auto-assign${window.__autoAssignQuery || ""}`, { method: "POST" })
    .then(r => r.json()).catch(() => null);
  if (!res || !res.ok) {
    alert(res?.error || "Couldn't auto-assign. Try again.");
    if (btn) { btn.disabled = false; btn.textContent = "Auto Assign"; }
    return;
  }
  _unassignedData = _unassignedData.filter(x => String(x.id) !== String(todoId));
  const countEl = document.getElementById("unassigned-count");
  if (countEl) countEl.textContent = _unassignedData.length || "";
  // BUG FIX 2026-09-24: re-fetch the roster so the just-assigned task's
  // real hours show up in the capacity strip immediately — otherwise the
  // strip keeps using whatever was loaded at page-open, unaware anything
  // happened. Backend patches its own designer cache in the same request
  // this call resolves, so this fetch already sees it.
  await loadDelegationRoster();
  renderUnassigned();
  if (res.warning) alert(res.warning);
}

/* ---- Team Spotlight — replaces Standups (2026-08-20). No posting step,
   no "today" or timestamp: it's just each designer's current pinned focus
   list (up to 4, via the same star used everywhere else). Shared by the
   manager's Team Spotlight tab and a delegate-enabled designer's own page
   (both target #team-spotlight-root). ---- */
async function loadTeamSpotlight() {
  const root = document.getElementById("team-spotlight-root");
  const designers = await fetchWithTimeout("/api/designers").then(r => r.json()).catch(() => null);
  if (!designers) { root.innerHTML = `<div class="loading-card">Couldn't load Team Spotlight.</div>`; return; }
  renderTeamSpotlight(designers);
}

function renderTeamSpotlight(designers) {
  const root = document.getElementById("team-spotlight-root");
  if (!designers.length) { root.innerHTML = `<div class="loading-card">No designers yet.</div>`; return; }

  const taskRows = tasks => tasks.length
    ? tasks.map(t => {
        const rem = taskRemainingHrs(t);
        const title = esc(truncate(t.title, 50));
        const titleHtml = t.url
          ? `<a href="${t.url}" target="_blank" title="Open in Basecamp">${title}</a>`
          : title;
        return `<div class="team-spotlight-task">
        <span class="team-spotlight-task-title">${titleHtml}</span>
        <span class="team-spotlight-task-hrs">${rem != null ? rem + "h left" : "&mdash;"}</span>
      </div>`;
      }).join("")
    : `<div class="team-spotlight-task-empty">Nothing spotlighted right now.</div>`;

  const card = d => {
    const spotlighted = (d.todos || []).filter(t => t.is_spotlighted && !t.is_complete);
    return `<div class="team-spotlight-card">
      <div class="team-spotlight-head">
        ${avatarHTML(d, { cls: "designer-avatar" })}
        <div class="team-spotlight-info">
          <div class="designer-name">${esc(d.name)}</div>
          <div class="team-spotlight-count">${spotlighted.length}/${SPOTLIGHT_MAX} spotlighted</div>
        </div>
      </div>
      <div class="team-spotlight-tasks">${taskRows(spotlighted)}</div>
    </div>`;
  };

  const sorted = [...designers].sort((a, b) => a.name.localeCompare(b.name));
  root.innerHTML = sorted.map(card).join("");
}

/* ---- Team Pulse — the manager Overview tab's expandable roster + Needs
   Attention panel, shared with a delegate-enabled designer's own page.
   Sort/expanded state is keyed by ctx ("manager" default, "delegate" for
   the designer page) so the two pages never collide, even though they're
   the same functions. The manager's existing calls (setPulseSort('load'),
   togglePulseRow(id) — no ctx arg, e.g. from index.html's onclick strings)
   default to "manager" and behave exactly as before. ---- */
const _pulseSort = { manager: "load", delegate: "load" };
const _pulseExpanded = { manager: new Set(), delegate: new Set() };

function setPulseSort(mode, ctx = "manager") {
  _pulseSort[ctx] = mode;
  const navSel = ctx === "manager" ? "#pulse-sort" : "#my-pulse-sort";
  document.querySelectorAll(`${navSel} .sort-btn`).forEach(b =>
    b.classList.toggle("active", b.dataset.sort === mode));
  if (ctx === "manager") renderOverview(); else renderMyPulse();
}

function togglePulseRow(bcId, ctx = "manager") {
  const set = _pulseExpanded[ctx];
  const key = String(bcId);
  if (set.has(key)) set.delete(key); else set.add(key);
  if (ctx === "manager") renderOverview(); else renderMyPulse();
}

// Jumps to the manager's Designer Workload tab for a given designer — a
// no-op on pages that don't have that tab (e.g. a delegate-enabled
// designer's own page), rather than throwing.
function gotoDesigner(bcId) {
  const sel = document.getElementById("workload-filter");
  if (sel) sel.value = String(bcId);
  const tabBtn = document.querySelector('.tab-btn[data-tab="designers"]');
  if (!tabBtn) return;
  tabBtn.click();
  if (typeof onWorkloadFilterChange === "function") onWorkloadFilterChange();
}

function _overviewStats(d, weekOffset = 0) {
  // Capacity reflects the toggled week (same _weekOffset as Designer Workload);
  // Past Due / Needs Attention stay anchored to today regardless of the toggle —
  // "past due" isn't a meaningful idea for a hypothetical future/past week.
  const { weekly_est, cap, pct } = calcCapacity(d.todos, d.pto, weekOffset);
  const today = localISO(new Date());
  const active = (d.todos || []).filter(t => !t.is_complete && !t.is_misc);
  const pastDue = active.filter(t => !t.in_revisions && t.hdd && t.hdd < today);
  const free = Math.round((cap - weekly_est) * 10) / 10;
  // Forecast marker (2026-09-10): a second, forward-looking capacity figure —
  // hours still sitting unassigned in To Delegate that route deterministically
  // to this person (see CATEGORY_SOLE_ASSIGNEE in main.py), on top of what's
  // already assigned. Only meaningful for "this week" (weekOffset 0), same
  // window the backend forecast is scoped to.
  const pipelineHours = weekOffset === 0 ? (d.pipeline_hours || 0) : 0;
  const projectedPct = cap > 0 ? Math.round(((weekly_est + pipelineHours) / cap) * 100) : 0;
  return { weekly_est, cap, pct, active, pastDue, free, pipelineHours, projectedPct, weekOffset };
}

// One color rule for every capacity bar (Overview/Team Pulse, My Week, the
// To Delegate day strip) — confirmed with Richard 2026-10-16: red under
// 50% (needs work), yellow 50-89% (filling up), green 90-100% (full), red
// again over 100% (overloaded — either way something needs fixing). Uses
// raw hours vs capacity, not calcCapacity's display pct, which is capped
// at 100 and so could never show "over".
function capacityBarCls(hours, cap) {
  if (!(cap > 0)) return hours > 0 ? "cap-over" : "cap-none";
  const p = Math.round(hours / cap * 100);
  if (p > 100) return "cap-over";
  if (p >= 90) return "cap-full";
  if (p >= 50) return "cap-filling";
  return "cap-low";
}

// Today, specifically — not "has any PTO on record" — since this drives
// a live "they're out right now" signal, not a historical/future one.
function _isOOOToday(d) {
  const today = localISO(new Date());
  return (d.pto || []).some(p => p.date === today);
}

// For a week other than the current one, the "OOO Today" signal means
// nothing, so the badge describes that week instead (Richard, 2026-12-17).
// The badge names only the person's own days off (an office closure is
// everyone's, so it says nothing about them), but closures still count
// toward graying the avatar when they're out most of the week (3+ days).
function _weekOOO(d, weekOffset) {
  const [y, m, dd] = getWeekBounds(weekOffset).start.split("-").map(Number);
  const days = ["Mon", "Tue", "Wed", "Thu", "Fri"];
  const dates = days.map((_, i) => localISO(new Date(y, m - 1, dd + i)));
  const own = new Set(), closed = new Set();
  for (const p of d.pto || []) (p.closed ? closed : own).add(p.date);
  const ownIdx = dates.map((dt, i) => own.has(dt) ? i : -1).filter(i => i >= 0);
  const outCount = dates.filter(dt => own.has(dt) || closed.has(dt)).length;
  if (!ownIdx.length) return null;
  let label;
  if (ownIdx.length === 5) label = "OOO all week";
  else if (ownIdx.length > 1 && ownIdx[ownIdx.length - 1] - ownIdx[0] === ownIdx.length - 1)
    label = `OOO ${days[ownIdx[0]]}–${days[ownIdx[ownIdx.length - 1]]}`;
  else label = "OOO " + ownIdx.map(i => days[i]).join(", ");
  return { label, mostly: outCount >= 3 };
}

function renderPulseItem(d, s, ctx = "manager") {
  const expanded = _pulseExpanded[ctx].has(String(d.bc_id));
  const freeCls = s.free <= 2 ? "low" : s.free <= 8 ? "mid" : "ok";
  const freeLabel = s.free < 0 ? `${Math.abs(s.free)}h over` : `${s.free}h free`;
  const overdue = s.pastDue.length
    ? `<span class="pulse-overdue">${s.pastDue.length} past due</span>`
    : `<span class="pulse-overdue none">&mdash;</span>`;
  let ooo = null;
  if (s.weekOffset) {
    ooo = _weekOOO(d, s.weekOffset);
  } else if (_isOOOToday(d)) {
    ooo = { label: "OOO Today", mostly: true };
  }
  const dim = ooo && ooo.mostly;
  return `
  <div class="pulse-item${expanded ? " open" : ""}">
    <div class="pulse-row" onclick="togglePulseRow('${d.bc_id}','${ctx}')">
      ${avatarHTML(d, dim ? { cls: "avatar avatar-ooo" } : {})}
      <div class="pulse-name${dim ? " pulse-name-ooo" : ""}">
        ${esc(d.name)}
        ${ooo ? `<span class="ooo-badge">${ooo.label}</span>` : ""}
      </div>
      <div class="pulse-bar-wrap">
        <div class="cap-bar-outer"><div class="cap-bar-inner ${capacityBarCls(s.weekly_est, s.cap)}" style="width:${Math.min(100, s.pct)}%"></div></div>
        <span class="pulse-pct">${s.pct}%</span>
      </div>
      <div class="pulse-tasks">${s.active.length} task${s.active.length === 1 ? "" : "s"}</div>
      <div class="pulse-overdue-cell">${overdue}</div>
      <div class="pulse-free ${freeCls}">${freeLabel}</div>
      <div class="pulse-chevron">&#9662;</div>
    </div>
    ${expanded ? renderPulseDetail(d, s, ctx) : ""}
  </div>`;
}

// Sort state for the expanded per-designer task table inside Team Pulse —
// one shared sort applied to every open row (same idea as _pulseSort's
// by-load/by-availability toggle), kept per ctx so the manager Overview
// tab and a delegate-enabled designer's Team Pulse tab never collide.
// sortableTh's onclick only ever passes one literal arg, so ctx can't be
// threaded through a single function call — hence the two thin wrappers.
const _pulseDetailSort = { manager: { key: "hdd", dir: "asc" }, delegate: { key: "hdd", dir: "asc" } };

function _setPulseDetailSort(key, ctx) {
  const cur = _pulseDetailSort[ctx];
  _pulseDetailSort[ctx] = cur.key === key ? { key, dir: cur.dir === "asc" ? "desc" : "asc" } : { key, dir: "asc" };
  if (ctx === "manager") renderOverview(); else renderMyPulse();
}
function setPulseDetailSort(key) { _setPulseDetailSort(key, "manager"); }
function setDelegatePulseDetailSort(key) { _setPulseDetailSort(key, "delegate"); }

// OOO management is admin-only — never shown on a delegate-enabled
// designer's own Team Pulse coverage view (ctx="delegate"), just the
// manager's own Overview. Reuses the exact same modal (openPtoModal)
// the old Designer Workload card used — that tab is hidden from nav now,
// so this is the only reachable entry point to it.
function _pulseOooBtnHTML(d, ctx) {
  return ctx === "manager"
    ? `<div class="pulse-detail-actions">
         <button class="btn btn-ghost btn-sm" onclick="event.stopPropagation();openPtoModal('${d.bc_id}','${esc(d.name)}')" title="Mark OOO days">OOO</button>
       </div>`
    : "";
}

// Shown only when there's real incoming load to report — a person with
// no forecasted hours this week gets no note, not a "+0h" line.
function _pulsePipelineNoteHTML(s) {
  if (!s.pipelineHours) return "";
  return `<div class="pulse-pipeline-note">+${s.pipelineHours}h incoming this week &rarr; ${s.projectedPct}% projected</div>`;
}

function renderPulseDetail(d, s, ctx = "manager") {
  const oooBtn = _pulseOooBtnHTML(d, ctx);
  const pipelineNote = _pulsePipelineNoteHTML(s);
  if (!s.active.length) {
    return `<div class="pulse-detail">${oooBtn}${pipelineNote}<div class="attention-empty">No active tasks this week.</div></div>`;
  }
  const sort = _pulseDetailSort[ctx];
  const sorted = sortTodos(s.active, sort.key, sort.dir);
  const sortFn = ctx === "manager" ? "setPulseDetailSort" : "setDelegatePulseDetailSort";
  return `<div class="pulse-detail">
    ${oooBtn}
    ${pipelineNote}
    ${buildTaskTable(sorted, d.color, { sort: sort.key ? sort : null, sortFn, ehId: d.eh_id })}
  </div>`;
}

function renderAttention(stats) {
  const today = localISO(new Date());
  const soon = localISO(new Date(Date.now() + 2 * 86400000));
  const pastDue = [], atRisk = [], decisions = [];

  for (const { d, s } of stats) {
    let missEst = 0, missHdd = 0;
    for (const t of s.active) {
      if (t.in_revisions) { decisions.push({ d, t, kind: "revision" }); continue; }
      if (t.est == null) missEst++;
      if (!t.has_hdd) missHdd++;
      if (t.hdd && t.hdd < today) {
        const days = Math.round((new Date(today) - new Date(t.hdd)) / 86400000);
        pastDue.push({ d, t, days });
      } else if (t.hdd && t.hdd <= soon && (t.progress || 0) < 50) {
        atRisk.push({ d, t });
      }
      // Orthogonal to lateness: an active task logged past its EST is invisible to capacity
      const stepDone = t.designer_step && t.designer_step.completed;
      if (!stepDone && t.true_est == null && t.est > 0 && (t.logged || 0) >= t.est) {
        decisions.push({ d, t, kind: "trueest" });
      }
    }
    if (missEst || missHdd) decisions.push({ d, kind: "missing", missEst, missHdd });
  }

  pastDue.sort((a, b) => b.days - a.days);
  atRisk.sort((a, b) => a.t.hdd.localeCompare(b.t.hdd));

  const mini = d => avatarHTML(d, { mini: true, title: d.name });
  const taskRow = (d, t, right) => {
    const inner = `${mini(d)}
      <div class="attn-text">
        <div class="attn-client">${esc(cleanClient(t.bucket_name)) || "&nbsp;"}</div>
        <div class="attn-title">${esc(truncate(t.title, 52))}</div>
      </div>
      <div class="attn-right">${right}</div>`;
    return t.url
      ? `<a class="attn-row" href="${t.url}" target="_blank">${inner}</a>`
      : `<div class="attn-row">${inner}</div>`;
  };

  const capList = (rows, cap = 8) => {
    const shown = rows.slice(0, cap).join("");
    const more = rows.length > cap ? `<div class="attn-more">+${rows.length - cap} more</div>` : "";
    return shown + more;
  };

  const pastDueRows = pastDue.map(({ d, t, days }) =>
    taskRow(d, t, `<span class="ov-pill late">${fmtDate(t.hdd)}</span><span class="attn-days">${days}d late</span>`));
  const atRiskRows = atRisk.map(({ d, t }) =>
    taskRow(d, t, `<span class="ov-pill soon">${fmtDate(t.hdd)}</span><span class="attn-days amber">${t.progress || 0}%</span>`));
  const decisionRows = decisions.map(item => {
    if (item.kind === "revision") {
      const t = item.t;
      return taskRow(item.d, t, revisionPillHTML(t));
    }
    if (item.kind === "trueest") {
      return taskRow(item.d, item.t, `<span class="ov-pill needed">+${item.t.over_by}h · True EST?</span>`);
    }
    const parts = [];
    if (item.missEst) parts.push(`${item.missEst} missing EST`);
    if (item.missHdd) parts.push(`${item.missHdd} missing HDD`);
    return `<div class="attn-row clickable" onclick="gotoDesigner('${item.d.bc_id}')">
      ${mini(item.d)}
      <div class="attn-text">
        <div class="attn-client">${esc(item.d.name)}</div>
        <div class="attn-title">${parts.join(" · ")}</div>
      </div>
      <div class="attn-right"><span class="attn-days amber">fix &rarr;</span></div>
    </div>`;
  });

  const panel = (label, rows, empty) => `
    <div class="attention-panel">
      <div class="attention-head">${label}${rows.length ? ` <span class="attention-count">${rows.length}</span>` : ""}</div>
      ${rows.length ? capList(rows) : `<div class="attention-empty">${empty}</div>`}
    </div>`;

  return panel("Past Due", pastDueRows, "Nothing past due.")
       + panel("At Risk", atRiskRows, "Nothing at risk in the next two days.")
       + panel("Needs a Decision", decisionRows, "No pending decisions.");
}

/* ---- Estimate Guide — shared by the Overview panel (editable goals) and
   the designer page (read-only goal + personal pace). ---- */

function slugCat(cat) {
  return (cat || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/(^-|-$)/g, "");
}

// Misc. and Admin are catch-all buckets with no consistent scope, so a goal
// for them isn't meaningful — Richard's call, keep them out of the guide
const ESTIMATE_GUIDE_EXCLUDE = new Set(["Misc.", "Admin"]);

function buildEstimateGuide(guide, opts = {}) {
  guide = guide || {};
  const rows = CATEGORIES.filter(cat => !ESTIMATE_GUIDE_EXCLUDE.has(cat)).map(cat => {
    const g = guide[cat] || {};
    const slug = slugCat(cat);
    const timelineCell = `<td class="eg-timeline">${g.timeline ? esc(g.timeline) : `<span class="ov-muted">&mdash;</span>`}</td>`;
    let cells;
    if (opts.personal) {
      const pm = g.personal_median;
      const paceCell = pm != null
        ? `${pm}h`
        : `<span class="ov-muted">no data yet</span>`;
      const goalCell = g.goal != null ? `${g.goal}h` : `<span class="ov-muted">not set</span>`;
      let deltaCell = `<span class="ov-muted">&mdash;</span>`;
      if (pm != null && g.goal != null) {
        const diff = Math.round((pm - g.goal) * 10) / 10;
        deltaCell = diff <= 0
          ? `<span class="eg-delta ok">on pace</span>`
          : `<span class="eg-delta over">+${diff}h vs goal</span>`;
      }
      cells = `<td>${goalCell}</td><td>${paceCell}</td><td>${deltaCell}</td>${timelineCell}`;
    } else {
      const companyCell = g.company_n >= 1
        ? `${g.company_median}h <span class="eg-n">(${g.company_n} task${g.company_n === 1 ? "" : "s"})</span>`
        : `<span class="ov-muted">no data yet</span>`;
      const val = g.goal != null ? g.goal : "";
      const goalCell = `<input type="number" step="0.5" min="0" class="eg-goal-input" value="${val}"
        placeholder="set goal"
        onblur="commitEstimateGoal('${esc(cat)}', this.value, this)"
        onkeydown="if(event.key==='Enter'){event.preventDefault();this.blur();}" />`;
      cells = `<td>${companyCell}</td><td>${goalCell}</td>${timelineCell}`;
    }
    return `<tr id="eg-row-${slug}"><td>${esc(cat)}</td>${cells}</tr>`;
  }).join("");
  const head = opts.personal
    ? `<th>Category</th><th>Goal</th><th>Your pace</th><th>vs Goal</th><th>Timeline</th>`
    : `<th>Category</th><th>Team median</th><th>Goal</th><th>Timeline</th>`;
  return `<table class="eg-table"><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table>`;
}

function estimateGuidePanelHTML(bodyHtml, subtitle) {
  return `<div class="pulse-panel eg-panel" id="estimate-guide-panel">
    <div class="eg-head" onclick="toggleEstimateGuidePanel()">
      <div>
        <div class="cap-chart-title">Estimate Guide</div>
        <div class="cap-chart-sub">${subtitle}</div>
      </div>
      <span class="eg-chevron">&#9662;</span>
    </div>
    <div class="eg-body" id="estimate-guide-body">${bodyHtml}</div>
  </div>`;
}

function toggleEstimateGuidePanel() {
  document.getElementById("estimate-guide-panel")?.classList.toggle("open");
}

function openEstimateGuidePanel(category) {
  const panel = document.getElementById("estimate-guide-panel");
  panel?.classList.add("open");
  panel?.scrollIntoView({ behavior: "smooth", block: "start" });
  const row = document.getElementById("eg-row-" + slugCat(category));
  if (row) {
    row.classList.add("eg-flash");
    setTimeout(() => row.classList.remove("eg-flash"), 1600);
  }
}

/* ---- User Guide — reference sections, one collapsible panel each, reusing
   the exact same .eg-panel/.eg-head/.eg-body accordion CSS as the Estimate
   Guide above (no new styles needed). Shared by the manager dashboard and
   each designer's own page — each page owns its own content array (admin
   vs. team-member features are meaningfully different) and calls
   renderGuide(mountId, sections) once; re-renders on toggle reuse whatever
   was passed the first time. ---- */
const _guideContent = {};
const _guideExpanded = new Set();

function renderGuide(mountId, sections) {
  if (sections) _guideContent[mountId] = sections;
  const root = document.getElementById(mountId);
  if (!root) return;
  const list = _guideContent[mountId] || [];
  root.innerHTML = list.map(s => {
    const key = `${mountId}:${s.id}`;
    const open = _guideExpanded.has(key);
    return `<div class="pulse-panel eg-panel${open ? " open" : ""}">
      <div class="eg-head" onclick="toggleGuideSection('${mountId}','${s.id}')">
        <div>
          <div class="cap-chart-title">${esc(s.title)}</div>
          ${s.subtitle ? `<div class="cap-chart-sub">${esc(s.subtitle)}</div>` : ""}
        </div>
        <span class="eg-chevron">&#9662;</span>
      </div>
      <div class="eg-body"><div class="guide-content">${s.body}</div></div>
    </div>`;
  }).join("");
}

function toggleGuideSection(mountId, sectionId) {
  const key = `${mountId}:${sectionId}`;
  if (_guideExpanded.has(key)) _guideExpanded.delete(key);
  else _guideExpanded.add(key);
  renderGuide(mountId);
}

/* ---- QA Checklists — pick a service, check off items, get a shareable
   certificate. Shared by the manager's QA tab and a designer's own page
   (both just need a <div id="qa-root">). Progress auto-saves as a draft —
   see saveQaDraftNow — so a refresh or closed tab never loses it. ---- */

let _qaTemplates = {};
// Optional "How to" dropdown content per checklist item (keyed by exact item
// text), plus which dropdowns are open. Open state is toggled straight in
// the DOM so opening one never re-renders (and scroll-jumps) the checklist.
let _qaItemHelp = {};
const _qaHelpOpen = new Set();
let _qaService = null;
let _qaItems = []; // [{text, state: "unchecked"|"checked"|"na"}]
// Meta/notes/feedback fields live in state (not just the DOM) because
// renderQaChecklistView() fully replaces its innerHTML on every item
// toggle and every "add missing item" — without this, typing feedback
// then checking one more box would silently wipe what was typed.
let _qaMeta = { task_title: "", client_name: "", completed_by: "", notes: "", feedback: "" };
let _qaNewItemText = "";

// Set by the host page before renderQaMount() ever runs: app.js sets
// _qaIsAdmin=true and _qaPersonKey="manager"; designer.js leaves
// _qaIsAdmin false and sets _qaPersonKey=TOKEN. Admin-only controls
// (delete an item, rewrite the whole checklist) never render for a
// designer — they use N/A + Feedback instead of removing anything.
let _qaIsAdmin = false;
let _qaPersonKey = null;

let _qaDraftId = null;          // null until the in-progress checklist is first saved
let _qaDraftCreatePromise = null; // in-flight draft-creation, so rapid clicks can't double-create
let _qaDrafts = [];             // this person's other in-progress checklists
let _qaHistory = [];            // this person's own past certificates
let _qaHistoryOpen = false;

// Entry point that's safe to call on every render of a page that also
// redraws other things over time (e.g. a designer page's 90s poll) — it
// redraws from whatever state already exists instead of always resetting
// to the service grid, so an in-progress checklist survives a background
// refresh instead of losing its checked items.
function renderQaMount() {
  if (!document.getElementById("qa-root")) return;
  if (!Object.keys(_qaTemplates).length) { loadQaServices(); return; }
  if (_qaService) renderQaChecklistView();
  else renderQaServiceGrid();
}

async function loadQaServices() {
  const root = document.getElementById("qa-root");
  const [templates, itemHelp] = await Promise.all([
    fetchWithTimeout("/api/qa/templates").then(r => r.json()).catch(() => null),
    fetchWithTimeout("/api/qa/item-help").then(r => r.json()).catch(() => ({})),
    loadQaDraftsAndHistory(),
  ]);
  _qaItemHelp = itemHelp || {};
  if (!templates) { root.innerHTML = `<div class="loading-card">Couldn't load QA checklists.</div>`; return; }
  _qaTemplates = templates;
  renderQaServiceGrid();
}

async function loadQaDraftsAndHistory() {
  if (!_qaPersonKey) return;
  const key = encodeURIComponent(_qaPersonKey);
  const [drafts, history] = await Promise.all([
    fetchWithTimeout(`/api/qa/drafts?person_key=${key}`).then(r => r.json()).catch(() => []),
    fetchWithTimeout(`/api/qa/certificates/mine?person_key=${key}`).then(r => r.json()).catch(() => []),
  ]);
  _qaDrafts = drafts || [];
  _qaHistory = history || [];
}

function renderQaServiceGrid() {
  const root = document.getElementById("qa-root");
  const services = Object.keys(_qaTemplates);
  if (!services.length) { root.innerHTML = `<div class="loading-card">No QA checklists set up yet.</div>`; return; }
  root.innerHTML = `
    ${qaDraftsPanelHTML()}
    <div class="qa-grid">${services.map(s => `
      <button class="qa-card" data-service="${esc(s)}">
        <span class="qa-card-name">${esc(s)}</span>
        <span class="qa-card-count">${_qaTemplates[s].length} checks</span>
      </button>
    `).join("")}</div>
    ${qaHistoryPanelHTML()}
  `;
  root.querySelectorAll(".qa-card").forEach(btn => {
    btn.addEventListener("click", () => openQaChecklist(btn.dataset.service));
  });
}

function qaDraftsPanelHTML() {
  if (!_qaDrafts.length) return "";
  return `
    <div class="qa-drafts-panel">
      <div class="qa-activity-title">Continue a Draft</div>
      ${_qaDrafts.map(qaDraftCardHTML).join("")}
    </div>
  `;
}

function qaDraftCardHTML(d) {
  const whatLine = [d.client_name, d.task_title].filter(Boolean).join(" — ");
  const doneCount = (d.items || []).filter(i => i.state !== "unchecked").length;
  return `
    <div class="qa-draft-card">
      <div class="qa-draft-card-main" onclick="resumeQaDraft('${d.id}')">
        <div class="qa-draft-card-service">${esc(d.service)}</div>
        ${whatLine ? `<div class="qa-feedback-card-sub">"${esc(whatLine)}"</div>` : ""}
        <div class="qa-feedback-card-sub">${doneCount} / ${(d.items || []).length} checked &middot; updated ${qaRelativeTime(d.updated_at)}</div>
      </div>
      <div class="qa-draft-card-actions">
        <button class="btn btn-primary btn-sm" onclick="resumeQaDraft('${d.id}')">Continue</button>
        <button class="btn btn-ghost btn-sm" onclick="discardQaDraft('${d.id}')">Discard</button>
      </div>
    </div>
  `;
}

function qaRelativeTime(unixSeconds) {
  if (!unixSeconds) return "";
  const mins = Math.max(0, Math.round(Date.now() / 1000 - unixSeconds) / 60);
  if (mins < 1) return "just now";
  if (mins < 60) return `${Math.round(mins)}m ago`;
  const hours = mins / 60;
  if (hours < 24) return `${Math.round(hours)}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

function qaHistoryPanelHTML() {
  if (!_qaHistory.length) return "";
  return `
    <div class="qa-archived-panel">
      <button class="qa-archived-toggle" onclick="toggleQaHistory()">
        <span class="qa-archived-chevron${_qaHistoryOpen ? " open" : ""}">&#9656;</span>
        My QA History (${_qaHistory.length})
      </button>
      <div class="qa-archived-list" ${_qaHistoryOpen ? "" : "hidden"}>
        ${_qaHistory.map(qaHistoryRowHTML).join("")}
      </div>
    </div>
  `;
}

function qaHistoryRowHTML(c) {
  const date = new Date(c.created_at * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
  const whatLine = [c.client_name, c.task_title].filter(Boolean).join(" — ");
  return `
    <a class="qa-history-row" href="/qa/cert/${encodeURIComponent(c.id)}" target="_blank" rel="noopener">
      <span class="qa-history-service">${esc(c.service)}</span>
      <span class="qa-feedback-card-sub">${whatLine ? `"${esc(whatLine)}" &middot; ` : ""}${date}</span>
    </a>
  `;
}

function toggleQaHistory() {
  _qaHistoryOpen = !_qaHistoryOpen;
  renderQaServiceGrid();
}

function resumeQaDraft(draftId) {
  const draft = _qaDrafts.find(d => d.id === draftId);
  if (!draft) return;
  openQaChecklist(draft.service, draft);
}

async function discardQaDraft(draftId) {
  if (!confirm("Discard this draft? Its progress can't be recovered.")) return;
  _qaDrafts = _qaDrafts.filter(d => d.id !== draftId);
  renderQaServiceGrid();
  await fetch(`/api/qa/drafts/${encodeURIComponent(draftId)}`, { method: "DELETE" }).catch(() => {});
}

function openQaChecklist(service, draft) {
  if (draft) {
    _qaDraftId = draft.id;
    _qaService = draft.service;
    _qaItems = draft.items;
    _qaMeta = {
      task_title: draft.task_title || "", client_name: draft.client_name || "",
      completed_by: draft.completed_by || "", notes: draft.notes || "", feedback: draft.feedback || "",
    };
  } else {
    _qaService = service;
    _qaItems = (_qaTemplates[service] || []).map(text => ({ text, state: "unchecked" }));
    _qaMeta = { task_title: "", client_name: "", completed_by: "", notes: "", feedback: "" };
    _qaDraftId = null;
  }
  _qaNewItemText = "";
  renderQaChecklistView();
  if (!draft) saveQaDraftNow(); // create the draft row right away, before any edits
}

// Debounced (text fields) vs immediate (checkbox/item clicks) — see the
// AskUserQuestion decision: autosave is always automatic, never a manual
// "Save Draft" button, since a forgotten manual save wouldn't actually
// fix the "refresh loses progress" problem.
let _qaDraftSaveTimer = null;
function scheduleQaDraftSave() {
  clearTimeout(_qaDraftSaveTimer);
  _qaDraftSaveTimer = setTimeout(saveQaDraftNow, 1000);
}

async function saveQaDraftNow() {
  if (!_qaService || !_qaPersonKey) return;
  const body = {
    person_key: _qaPersonKey, service: _qaService, items: _qaItems,
    task_title: _qaMeta.task_title, client_name: _qaMeta.client_name,
    completed_by: _qaMeta.completed_by, notes: _qaMeta.notes, feedback: _qaMeta.feedback,
  };
  if (_qaDraftId) {
    await fetch(`/api/qa/drafts/${encodeURIComponent(_qaDraftId)}`, {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    }).catch(() => {});
    return;
  }
  // Guards against two rapid saves (e.g. double-clicking Done) both racing
  // to create a separate draft row before either request has resolved.
  if (!_qaDraftCreatePromise) {
    _qaDraftCreatePromise = fetch("/api/qa/drafts", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    }).then(r => r.json()).catch(() => null).then(res => {
      _qaDraftId = res?.draft?.id || null;
      _qaDraftCreatePromise = null;
      return res;
    });
  }
  await _qaDraftCreatePromise;
}

function qaHelpPanelHTML(i, text) {
  const h = _qaItemHelp[text];
  const open = _qaHelpOpen.has(text);
  return `<div class="qa-help-panel${open ? "" : " hidden"}" id="qa-help-${i}">
    ${(h.sections || []).map(sec => `
      <div class="qa-help-section"><div class="qa-help-title">${esc(sec.title)}</div><div>${esc(sec.body)}</div></div>`).join("")}
    ${h.code ? `
      <div class="qa-help-section">
        <div class="qa-help-title">${esc(h.code_label || "Code")}
          <button class="btn btn-ghost btn-sm" style="margin-left:8px" onclick="copyQaHelpCode(${i}, this)">Copy</button></div>
        <pre class="qa-help-code">${esc(h.code)}</pre>
      </div>` : ""}
  </div>`;
}

function toggleQaHelp(i, btn) {
  const text = _qaItems[i] && _qaItems[i].text;
  const panel = document.getElementById(`qa-help-${i}`);
  if (!panel || !text) return;
  const nowOpen = panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !nowOpen);
  btn.classList.toggle("open", nowOpen);
  const chev = btn.querySelector(".qa-archived-chevron");
  if (chev) chev.classList.toggle("open", nowOpen);
  if (nowOpen) _qaHelpOpen.add(text); else _qaHelpOpen.delete(text);
}

async function copyQaHelpCode(i, btn) {
  const h = _qaItemHelp[_qaItems[i] && _qaItems[i].text];
  if (!h || !h.code) return;
  try { await navigator.clipboard.writeText(h.code); btn.textContent = "Copied"; }
  catch (e) { btn.textContent = "Copy failed"; }
  setTimeout(() => { btn.textContent = "Copy"; }, 1500);
}

function renderQaChecklistView() {
  const root = document.getElementById("qa-root");
  // Both "checked" and "na" satisfy an item — only "unchecked" is incomplete.
  const doneCount = _qaItems.filter(i => i.state !== "unchecked").length;
  const allDone = doneCount === _qaItems.length && _qaItems.length > 0;
  root.innerHTML = `
    <div class="qa-checklist-head">
      <button class="btn btn-ghost btn-sm" onclick="backToQaServices()">&larr; All services</button>
      <h3 class="qa-service-title">${esc(_qaService)}</h3>
      <span class="qa-progress">${doneCount} / ${_qaItems.length} checked</span>
    </div>
    <ul class="qa-item-list">
      ${_qaItems.map((item, i) => `
        <li class="qa-item ${item.state !== "unchecked" ? "done" : ""}">
          <span class="qa-item-text">${esc(item.text)}${_qaItemHelp[item.text] ? `
            <button class="qa-help-toggle${_qaHelpOpen.has(item.text) ? " open" : ""}"
              onclick="event.stopPropagation();toggleQaHelp(${i}, this)">How to <span class="qa-archived-chevron${_qaHelpOpen.has(item.text) ? " open" : ""}">&#9656;</span></button>` : ""}</span>
          <div class="qa-item-actions">
            <div class="qa-state-group">
              <button class="qa-state-btn${item.state === "checked" ? " active" : ""}"
                onclick="event.stopPropagation();setQaItemState(${i},'checked')">&#10003; Done</button>
              <button class="qa-state-btn qa-state-na${item.state === "na" ? " active" : ""}"
                onclick="event.stopPropagation();setQaItemState(${i},'na')"
                title="Not applicable to this stage or creative">N/A</button>
            </div>
            ${_qaIsAdmin ? `
            <button class="qa-item-delete" title="Remove this item from the checklist (PIN required)"
              onclick="event.stopPropagation();deleteQaChecklistItem(${i})">&times;</button>
            ` : ""}
          </div>
          ${_qaItemHelp[item.text] ? qaHelpPanelHTML(i, item.text) : ""}
        </li>
      `).join("")}
    </ul>
    <div class="qa-add-item-row">
      <input type="text" id="qa-new-item" class="priority-input" placeholder="Missing a check? Add it to this checklist…"
        value="${esc(_qaNewItemText)}"
        oninput="_qaNewItemText=this.value"
        onkeydown="if(event.key==='Enter'){event.preventDefault();addQaChecklistItem();}" />
      <button class="btn btn-ghost btn-sm" onclick="addQaChecklistItem()">+ Add item</button>
    </div>
    <div class="qa-meta-row">
      <input type="text" id="qa-task-title" class="priority-input" placeholder="Task / project title (optional)"
        value="${esc(_qaMeta.task_title)}" oninput="_qaMeta.task_title=this.value;scheduleQaDraftSave()" />
      <input type="text" id="qa-client-name" class="priority-input" placeholder="Client name (optional)"
        value="${esc(_qaMeta.client_name)}" oninput="_qaMeta.client_name=this.value;scheduleQaDraftSave()" />
    </div>
    <div class="qa-meta-row">
      <input type="text" id="qa-completed-by" class="priority-input" placeholder="Your name"
        value="${esc(_qaMeta.completed_by)}" oninput="_qaMeta.completed_by=this.value;scheduleQaDraftSave()" />
    </div>
    <textarea id="qa-notes" class="qa-notes"
      placeholder="Notes (optional) — anything worth flagging even though everything passed. Shown on the certificate."
      oninput="_qaMeta.notes=this.value;scheduleQaDraftSave()">${esc(_qaMeta.notes)}</textarea>
    <textarea id="qa-feedback" class="qa-notes qa-feedback"
      placeholder="Feedback for Richard (optional) — thoughts on this checklist itself, e.g. an item that doesn't fit or something missing. Internal only, never shown on the certificate."
      oninput="_qaMeta.feedback=this.value;scheduleQaDraftSave()">${esc(_qaMeta.feedback)}</textarea>
    <div class="qa-actions">
      <button class="btn btn-primary btn-lg" ${allDone ? "" : "disabled"} onclick="submitQaCertificate()">
        Complete QA &amp; Get Certificate
      </button>
      ${_qaIsAdmin ? `<button class="btn btn-ghost btn-sm" onclick="editQaTemplate()">Edit this checklist</button>` : ""}
    </div>
    <div class="qa-draft-status" id="qa-draft-status">Progress saves automatically as you go.</div>
    <div id="qa-result"></div>
  `;
}

// Clicking the already-active button reverts to "unchecked" (toggle-off);
// clicking the other one switches directly — no ambiguous 3-way cycling.
function setQaItemState(i, state) {
  _qaItems[i].state = _qaItems[i].state === state ? "unchecked" : state;
  renderQaChecklistView();
  saveQaDraftNow();
}

// No PIN — anyone running the checklist can add a missing item on the
// spot. It's saved to the shared template immediately (so it's there for
// everyone from now on) and added to the in-progress checklist as an
// unchecked item, ready for its own Done/N/A buttons like any other item.
async function addQaChecklistItem() {
  const text = _qaNewItemText.trim();
  if (!text) return;
  const res = await fetch(`/api/qa/templates/${encodeURIComponent(_qaService)}/items`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ item: text }),
  }).then(r => r.json()).catch(() => null);
  if (!res || !res.ok) { alert(res?.error || "Couldn't add that item."); return; }
  _qaTemplates[_qaService] = res.items;
  if (!_qaItems.some(i => i.text === text)) {
    _qaItems.push({ text, state: "unchecked" });
  }
  _qaNewItemText = "";
  renderQaChecklistView();
  saveQaDraftNow();
}

// PIN-gated (unlike adding) and admin-only — removes one item from the
// shared template, whether it's an original default, something Richard
// added, or something a designer added via addQaChecklistItem. Fetches
// the current PIN each call rather than caching it, same pattern as
// editQaTemplate. Never rendered for a designer (see renderQaChecklistView)
// but double-checked here too since the API itself is still PIN-gated
// regardless of who calls it.
async function deleteQaChecklistItem(i) {
  if (!_qaIsAdmin) return;
  const item = _qaItems[i];
  if (!item) return;
  if (!confirm(`Remove "${item.text}" from this checklist for everyone? This can't be undone.`)) return;
  const pin = prompt("Enter PIN to remove this item:");
  if (pin === null) return;
  const res = await fetch(`/api/qa/templates/${encodeURIComponent(_qaService)}/items?pin=${encodeURIComponent(pin)}`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ item: item.text }),
  }).then(r => r.ok ? r.json() : { ok: false, error: r.status === 403 ? "Incorrect PIN." : "Couldn't remove that item." })
    .catch(() => ({ ok: false, error: "Couldn't remove that item." }));
  if (!res.ok) { alert(res.error || "Couldn't remove that item."); return; }
  _qaTemplates[_qaService] = res.items;
  _qaItems.splice(i, 1);
  renderQaChecklistView();
  saveQaDraftNow();
}

// Leaving for the grid doesn't discard the draft — it's already saved —
// but does refresh Drafts/History so the just-parked checklist (and
// anything submitted while it was open) shows up immediately.
async function backToQaServices() {
  _qaService = null;
  _qaItems = [];
  _qaDraftId = null;
  await loadQaDraftsAndHistory();
  renderQaServiceGrid();
}

async function submitQaCertificate() {
  const body = {
    service: _qaService,
    items: _qaItems,
    task_title: _qaMeta.task_title,
    client_name: _qaMeta.client_name,
    completed_by: _qaMeta.completed_by,
    notes: _qaMeta.notes,
    feedback: _qaMeta.feedback,
    person_key: _qaPersonKey,
    draft_id: _qaDraftId,
  };
  const res = await fetch("/api/qa/certificates", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then(r => r.json()).catch(() => null);

  const resultEl = document.getElementById("qa-result");
  if (!res || res.ok === false) {
    resultEl.innerHTML = `<div class="qa-error">${esc(res?.error || "Couldn't create the certificate. Try again.")}</div>`;
    return;
  }
  _qaDraftId = null; // the draft it came from (if any) was already deleted server-side
  const fullUrl = window.location.origin + res.url;
  resultEl.innerHTML = `
    <div class="qa-cert-success">
      <div class="qa-cert-success-title">&#9989; QA certificate created</div>
      <div class="qa-cert-link-row">
        <input type="text" class="priority-input" id="qa-cert-link" value="${esc(fullUrl)}" readonly onclick="this.select()" />
        <button class="btn btn-primary btn-sm" onclick="copyQaCertLink('${fullUrl}')">Copy Link</button>
        <a class="btn btn-ghost btn-sm" href="${res.url}" target="_blank">Open</a>
      </div>
      <div class="qa-cert-hint">Paste this link into the Basecamp to-do as your QA sign-off.</div>
    </div>
  `;
  loadQaDraftsAndHistory(); // background refresh — next visit to the grid reflects this submission
}

function copyQaCertLink(url) {
  navigator.clipboard?.writeText(url);
  const btn = event?.target;
  if (btn) {
    const original = btn.textContent;
    btn.textContent = "Copied!";
    setTimeout(() => { btn.textContent = original; }, 1500);
  }
}

function editQaTemplate() {
  const pin = prompt("Enter PIN to edit this checklist:");
  if (pin !== "1868") { if (pin !== null) alert("Incorrect PIN."); return; }
  const current = (_qaTemplates[_qaService] || []).join("\n");
  const updated = prompt("One checklist item per line:", current);
  if (updated === null) return;
  const items = updated.split("\n").map(s => s.trim()).filter(Boolean);
  if (!items.length) { alert("Need at least one item."); return; }
  fetch(`/api/qa/templates/${encodeURIComponent(_qaService)}?pin=1868`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items }),
  }).then(r => r.json()).then(res => {
    if (!res.ok) { alert(res.error || "Couldn't save."); return; }
    _qaTemplates[_qaService] = items;
    openQaChecklist(_qaService);
  }).catch(() => alert("Couldn't save."));
}

// Feeds .cap-strip's sticky `top` (see style.css) so it parks exactly
// below the real .app-header instead of a hardcoded pixel guess — a
// guess that was wrong once already (57px was a few px short, leaving
// the strip's avatar/name row hidden behind the header while only the
// bars peeked out below it, confirmed live 2026-09-24). Self-corrects if
// the header's content or a responsive breakpoint ever changes its
// actual rendered height. Called once at boot by both app.js and
// designer.js, plus on resize.
function _updateHeaderHeightVar() {
  const header = document.querySelector(".app-header");
  if (!header) return;
  document.documentElement.style.setProperty("--header-height", header.getBoundingClientRect().height + "px");
}
window.addEventListener("resize", _updateHeaderHeightVar);

// ---------------------------------------------------------------------------
// Email clients (2026-12-01) — one renderer for the manager's Email tab
// (mode "admin": every client, designer filter) and a designer's own Email
// tab (mode "designer": their clients only). Layout, in Richard's priority
// order (2026-12-16): Attention needed, then Today, then the month, then
// clients. The manager gets those last three as tabs; a designer gets one
// page, since they only have one or two clients. Data comes from email_ops.py via
// /api/email or /api/my/{token}/email; nothing here writes to Basecamp.
// ---------------------------------------------------------------------------
const _EM_MONTHS = ["January", "February", "March", "April", "May", "June", "July",
  "August", "September", "October", "November", "December"];
const _EM_MANAGER = "Richard";  // admin view splits out what's waiting on the manager
const _EM_STEPS = ["Plan", "Copy & design", "Review", "Approval", "Send", "Report"];
const _EM_PHASE_STEP = [0, 1, 2, 3, 4, 4, 5];  // email_ops phase 0-6 -> stepper step
const _EM_PILL = {
  send_passed: ["Send passed", "em-st-behind"], no_todo: ["No to-do", "em-st-purple"],
  late: ["Late", "em-st-behind"], waiting: ["Waiting", "em-st-soon"],
  due_soon: ["Due soon", "em-st-soon"], on_track: ["On track", "em-st-ok"],
  upcoming: ["Upcoming", "em-st-muted"], none: ["No open work", "em-st-muted"],
};
const _EM_RANK = { send_passed: 0, no_todo: 1, late: 2, waiting: 3, due_soon: 4, on_track: 5, upcoming: 6, none: 7 };
let _emData = null, _emMode = "admin", _emView = null, _emSel = null, _emWeek = null, _emTab = "glance";
let _emRootId = null, _emUrl = null;

function _emDate(iso) {
  if (!iso) return "";
  const d = new Date(iso + "T12:00:00");
  return d.toLocaleDateString("en-US", { weekday: "short", month: "numeric", day: "numeric" });
}

function _emShort(iso) {
  return new Date(iso + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function _emShift(iso, n) {
  const d = new Date(iso + "T12:00:00"); d.setDate(d.getDate() + n);
  return d.toISOString().slice(0, 10);
}

function _emDays(iso, today) {
  return Math.round((new Date(iso + "T12:00:00") - new Date(today + "T12:00:00")) / 864e5);
}

function _emRel(iso, today) {
  const n = _emDays(iso, today);
  if (n === 0) return "today";
  if (n === 1) return "tomorrow";
  if (n === -1) return "1 day late";
  return n > 0 ? `in ${n} days` : `${-n} days late`;
}

function _emPill(st) {
  const [label, cls] = _EM_PILL[st] || [st, "em-st-muted"];
  return `<span class="em-status ${cls}">${esc(label)}</span>`;
}

function _emPerson(data, bcId) {
  const p = (data.people || {})[String(bcId)];
  if (!p) return "";
  return `<span class="em-person" style="--c:${esc(p.color)}">${p.avatar ? `<img src="${esc(p.avatar)}" alt="">` : ""}${esc(p.name)}</span>`;
}

function _emEst(on) {
  return on ? ` <span class="em-est" title="Not in the brief: estimated from past sends">est.</span>` : "";
}

// Everything that needs doing, one row each: each open to-do's next SOP
// milestone, plus sends the cadence says are coming that have no to-do yet.
// cat "move" = the designer acts; "waiting" = the ball is with someone else.
function _emItems(data) {
  const horizon = _emShift(data.today, 14);
  const items = [];
  data.clients.forEach(c => {
    c.open.forEach(o => {
      if (!o.next_date) return;
      const st = o.status === "behind" ? "late" : o.status;
      const task = o.kind !== "campaign";
      items.push({
        date: o.next_date, c, o, st, url: o.url, title: o.clean_title || o.title, raw: o.title,
        // With the client or a teammate it's theirs, even past the send date
        cat: o.waiting_on ? "waiting" : "move", est: o.date_estimated,
        text: task ? (o.next_label && o.next_label !== "Due" ? o.next_label : "Finish this to-do") : (o.action || o.next_label),
        milestone: task ? "" : o.next_label, waiting: o.waiting_on, report: o.phase === 6,
        sendDate: o.kind === "campaign" ? o.target_send : null, flags: o.flags || [],
      });
    });
    c.expected.forEach(e => {
      if (e.series) return;
      const name = `${_EM_MONTHS[e.month - 1]} ${e.label}`;
      const ask = c.am && c.am !== _EM_MANAGER ? ` or ask ${c.am}` : "";
      if (e.status === "missing") {
        items.push({ date: e.milestones.design, c, st: "no_todo", cat: "move", url: c.project_url, title: name,
          text: `No to-do yet: create it in Basecamp${ask}`, milestone: `Send ${_emDate(e.date)}`,
          est: e.estimated, sendDate: e.date, flags: [] });
      } else if (e.status === "not_started" && e.milestones.start <= horizon) {
        items.push({ date: e.milestones.start, c, st: "upcoming", cat: "move", url: c.project_url, title: name,
          text: `Start the ${name}`, milestone: `Copy + design due ${_emDate(e.milestones.design)}`,
          sendDate: e.date, flags: [] });
      }
    });
  });
  return items.sort((a, b) => a.date.localeCompare(b.date) || (_EM_RANK[a.st] ?? 9) - (_EM_RANK[b.st] ?? 9));
}

function _emEvents(data, endIso) {
  const ev = [];
  const push = (date, c, kind, label, url, note) => {
    if (date && date >= data.today && date <= endIso) ev.push({ date, c, kind, label, url, note });
  };
  data.clients.forEach(c => {
    c.open.forEach(o => {
      if (o.kind !== "campaign" || !o.milestones) return;
      const name = o.clean_title || o.send_label || "Email";
      if (o.phase !== null && o.phase < 4) push(o.milestones.approval, c, "approval", name, o.url);
      if (o.phase !== null && o.phase < 6) push(o.milestones.send, c, "send", name, o.url, o.target_source === "cadence" ? "est." : "");
      if (o.phase === 6) push(o.next_date, c, "report", name, o.url);
    });
    c.expected.forEach(e => {
      if (e.status === "linked" || e.status === "done") return;
      const name = e.series ? e.label : `${_EM_MONTHS[e.month - 1]} ${e.label}`;
      push(e.date, c, "send", name, c.project_url, e.status === "missing" ? "no to-do" : e.series ? "" : "not started");
      if (!e.series && e.milestones) push(e.milestones.approval, c, "approval", name, c.project_url, e.status === "missing" ? "no to-do" : "not started");
    });
  });
  return ev.sort((a, b) => a.date.localeCompare(b.date) || a.kind.localeCompare(b.kind));
}

function _emWeeks(data) {
  const dow = (new Date(data.today + "T12:00:00").getDay() + 6) % 7;
  const start = _emShift(data.today, -dow);
  const ev = _emEvents(data, _emShift(start, 41));
  const kinds = [["send", "Send"], ["approval", "Approval"], ["report", "Report"]];
  const rows = [];
  for (let w = 0; w < 6; w++) {
    const a = _emShift(start, w * 7), b = _emShift(a, 6);
    const inWeek = ev.filter(e => e.date >= a && e.date <= b);
    const open = _emWeek === a;
    rows.push(`<tr class="em-week ${open ? "open" : ""} ${inWeek.length ? "" : "empty"}" onclick="toggleEmailWeek('${a}')">
      <td class="em-td-date">${esc(_emShort(a))} &ndash; ${esc(_emShort(b))}</td>
      ${kinds.map(([k, l]) => {
        const n = inWeek.filter(e => e.kind === k).length;
        return `<td>${n ? `<span class="em-count em-count-${k}">${n} ${l}${n === 1 ? "" : "s"}</span>` : `<span class="em-zero">&ndash;</span>`}</td>`;
      }).join("")}
    </tr>`);
    if (open) {
      rows.push(`<tr class="em-week-detail"><td colspan="4">${inWeek.length ? inWeek.map(e => `<div class="em-ev">
        <span class="em-ev-date">${esc(_emDate(e.date))}</span>
        <span class="em-count em-count-${e.kind}">${esc(e.kind)}</span>
        <span class="em-ev-what"><b>${esc(e.c.name)}</b> &middot; <a href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.label)}</a>${e.note ? ` <em>${esc(e.note)}</em>` : ""}</span>
      </div>`).join("") : `<div class="em-task-sub">Nothing this week.</div>`}</td></tr>`);
    }
  }
  return `<table class="em-table em-weeks"><thead><tr><th class="em-c-week">Week of</th><th>Sends</th><th>Approvals</th><th>Reports</th></tr></thead>
    <tbody>${rows.join("")}</tbody></table>
    <div class="em-task-sub em-hint">Click a week to see what's in it.</div>`;
}

function _emStepper(phase, c) {
  if (phase === null || phase === undefined) return "";
  const now = _EM_PHASE_STEP[phase];
  const labels = _EM_STEPS.map((l, i) => i === 3 ? (c.approver === "internal" ? `${c.approver_name} OK` : "Client OK") : l);
  return `<div class="em-stepper">${labels.map((l, i) => `<div class="em-step ${i < now ? "done" : i === now ? "now" : ""}">
    <i>${i < now ? "&#10003;" : i + 1}</i><span>${esc(l)}</span></div>`).join("")}</div>`;
}

// One line per client for the table: worst status, the campaign that
// status comes from, what to do about it, and the next send.
function _emSummary(c, items, today) {
  const mine = items.filter(it => it.c === c);
  const rank = it => it.cat === "waiting" ? "waiting" : it.st;
  const worst = mine.slice().sort((a, b) => _EM_RANK[rank(a)] - _EM_RANK[rank(b)] || a.date.localeCompare(b.date))[0];
  const camp = (worst && worst.o && worst.o.phase !== null ? worst.o : null)
    || c.open.filter(o => o.kind === "campaign" && o.phase !== null && o.phase < 6)[0] || null;
  const sends = c.expected.filter(e => e.status !== "done" && e.date >= today).sort((a, b) => a.date.localeCompare(b.date));
  const next = sends[0];
  return {
    st: worst ? rank(worst) : "none", worst, camp,
    action: worst ? (worst.cat === "waiting" ? `Waiting on ${worst.waiting}` : worst.text) : "Nothing open",
    next, nextName: next ? (next.series ? next.label : `${_EM_MONTHS[next.month - 1]} ${next.label}`) : "",
  };
}

function _emClientTable(data, items, admin) {
  const rows = data.clients.map(c => ({ c, s: _emSummary(c, items, data.today) }))
    .sort((a, b) => _EM_RANK[a.s.st] - _EM_RANK[b.s.st] || ((a.s.next || {}).date || "9").localeCompare((b.s.next || {}).date || "9"));
  return `<table class="em-table em-clients"><thead><tr><th class="em-c-client">Client</th>${admin ? `<th class="em-c-owner">Owner</th>` : ""}<th class="em-c-step">Current step</th><th class="em-c-status">Status</th><th>Next action</th><th class="em-c-send">Next send</th></tr></thead>
    <tbody>${rows.map(({ c, s }) => {
      const step = s.camp ? _EM_PHASE_STEP[s.camp.phase] : null;
      const stepLabel = step === null ? "" : step === 3 ? (c.approver === "internal" ? `${c.approver_name} OK` : "Client OK") : _EM_STEPS[step];
      return `<tr class="em-row-${esc(s.st)} ${_emSel === c.key ? "selected" : ""}" onclick="selectEmailClient('${esc(c.key)}')">
        <td class="em-td-client"><b>${esc(c.name)}</b>${_emSel === c.key ? ` <span class="em-sel-arrow" title="Shown in the panel">&#9654;</span>` : ""}</td>
        ${admin ? `<td data-l="Owner">${_emPerson(data, c.designer_bc_id)}</td>` : ""}
        <td data-l="Step">${step === null ? `<span class="em-zero">&ndash;</span>` : `<span class="em-step-num">${step + 1}</span> ${esc(stepLabel)}`}</td>
        <td data-l="Status">${_emPill(s.st)}</td>
        <td data-l="Next action" class="em-td-action">${esc(s.action)}</td>
        <td data-l="Next send">${s.next ? `<b class="${_emDays(s.next.date, data.today) < 0 ? "em-due-bad" : ""}">${esc(_emShort(s.next.date))}</b>
          <span class="em-task-sub">${esc(_emRel(s.next.date, data.today).replace(" late", " ago"))}</span>${_emEst(s.next.estimated)}
          <div class="em-task-sub">${esc(s.nextName)}</div>` : `<span class="em-zero">&ndash;</span>`}</td>
      </tr>`;
    }).join("")}</tbody></table>`;
}

function _emDetail(c, data, items, admin) {
  const s = _emSummary(c, items, data.today);
  const approval = c.approver === "internal"
    ? `${esc(c.approver_name)} approves (internal)`
    : `Client approves ${c.approval_lead_days} days before send`;
  const camps = c.open.filter(o => o.kind === "campaign");
  const tasks = c.open.filter(o => o.kind !== "campaign");
  const upcoming = c.expected.filter(e => !e.series && e.status !== "linked" && e.status !== "done")
    .sort((a, b) => a.date.localeCompare(b.date)).slice(0, 4);
  const series = c.expected.filter(e => e.series);
  const templates = c.parked.filter(p => !p.on_hold).length;
  return `<div class="em-detail" id="em-detail">
    <div class="em-sel-label">Selected client${data.clients.length > 1 ? ": click any row in Email clients to switch" : ""}</div>
    <div class="em-detail-head">
      <div>
        <h3><a href="${esc(c.project_url)}" target="_blank" rel="noopener">${esc(c.name)} &#8599;</a></h3>
        <div class="em-task-sub">AM ${esc(c.am)} &middot; ${esc(c.esp || "Platform not documented")} &middot; ${approval}</div>
      </div>
      ${admin ? _emPerson(data, c.designer_bc_id) : ""}
    </div>
    <div class="em-detail-top">
      <div class="em-rules-box">
        <div class="em-section-label">Key rules</div>
        <ul>
          ${c.sends.map(x => `<li><b>${esc(x.label)}:</b> ${esc(x.rule_label)}${_emEst(x.estimated)}</li>`).join("")}
          ${c.rules.map(r => `<li>${esc(r)}</li>`).join("")}
        </ul>
        ${c.brief_url ? `<a class="em-brief" href="${esc(c.brief_url)}" target="_blank" rel="noopener">Open the full client brief</a>` : ""}
        ${c.missing.length ? `<div class="em-flags">${c.missing.map(m => `<span class="em-flag">Missing: ${esc(m)}</span>`).join("")}</div>` : ""}
      </div>
      <div class="em-health">
        <div class="em-section-label">Status</div>
        ${_emPill(s.st)}
        <div class="em-health-why">${esc(s.action)}</div>
      </div>
    </div>
    <div class="em-section-label">In progress (${camps.length})</div>
    ${camps.length ? camps.map(o => {
      const st = o.status === "behind" ? "late" : o.status;
      return `<div class="em-camp">
        <div class="em-camp-top">
          <a class="em-task" href="${esc(o.url)}" target="_blank" rel="noopener" title="${esc(o.title)}">${esc(o.clean_title || o.title)}</a>
          ${_emPill(o.waiting_on && st !== "send_passed" ? "waiting" : st)}
        </div>
        ${_emStepper(o.phase, c)}
        <div class="em-task-sub">
          ${o.next_label ? `${esc(o.next_label)}: <b>${esc(_emDate(o.next_date))}</b> (${esc(_emRel(o.next_date, data.today))})` : ""}
          ${o.target_send ? ` &middot; Send ${esc(_emDate(o.target_send))}${_emEst(o.target_source === "cadence")}` : ""}
          &middot; ${o.waiting_on ? `With ${esc(o.waiting_on)}` : o.unassigned ? `<span class="em-warn">Unassigned</span>` : esc(o.action || "")}
        </div>
        ${o.flags.length ? `<div class="em-flags">${o.flags.map(f => `<span class="em-flag">${esc(f)}</span>`).join("")}</div>` : ""}
      </div>`;
    }).join("") : `<div class="em-task-sub">No campaign to-dos open.</div>`}
    ${tasks.length ? `<div class="em-section-label">Other email to-dos</div>${tasks.map(o => `<div class="em-up">
      <a href="${esc(o.url)}" target="_blank" rel="noopener">${esc(o.clean_title || o.title)}</a>
      <span class="em-task-sub">${esc(o.next_label === "Due" ? "Due" : o.next_label || "")} ${esc(_emDate(o.next_date))}${o.waiting_on ? ` &middot; with ${esc(o.waiting_on)}` : ""}</span>
    </div>`).join("")}` : ""}
    ${upcoming.length ? `<div class="em-section-label">Upcoming sends</div>${upcoming.map(e => `<div class="em-up">
      <span><b>${esc(_EM_MONTHS[e.month - 1])} ${esc(e.label)}</b></span>
      <span class="em-task-sub">Send ${esc(_emDate(e.date))}${_emEst(e.estimated)} &middot; start by ${esc(_emDate(e.milestones.start))}</span>
      ${e.status === "missing" ? _emPill("no_todo") : ""}
    </div>`).join("")}` : ""}
    ${series.length ? `<div class="em-section-label">Drip schedule</div><div class="em-task-sub">${series.map(e => esc(_emShort(e.date))).join(" &middot; ")}</div>` : ""}
    ${c.parked.length ? `<details class="em-parked"><summary>${templates ? `${templates} template to-do${templates === 1 ? "" : "s"} (not started)` : ""}${templates && templates < c.parked.length ? ", " : ""}${c.parked.length - templates ? `${c.parked.length - templates} on hold` : ""}</summary>
      <ul>${c.parked.map(p => `<li><a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(truncate(p.title, 90))}</a>${p.on_hold ? " <em>on hold</em>" : ""}</li>`).join("")}</ul>
    </details>` : ""}
  </div>`;
}

// Attention needed: something on us that's behind a real date. Waiting
// items, reports and sends with no to-do yet live in Today instead.
// Every send this month: done, on track, waiting, or at risk.
function _emMonthSends(data, items, month) {
  const out = [];
  data.clients.forEach(c => c.expected.forEach(e => {
    if (e.date.slice(0, 7) !== month) return;
    const name = e.series ? e.label : `${_EM_MONTHS[e.month - 1]} ${e.label}`;
    const o = e.todo_id ? c.open.find(x => String(x.id) === String(e.todo_id)) : null;
    const it = o ? items.find(x => x.o === o) : null;
    let st, label, url = (o && o.url) || e.todo_url || c.project_url;
    if (e.status === "done") [st, label] = ["done", "Sent"];
    else if (e.status === "missing") [st, label] = ["risk", "No to-do"];
    else if (e.status === "not_started") [st, label] = ["ok", "Not started"];
    else if (it && it.cat === "waiting") [st, label] = ["wait", `With ${it.waiting}`];
    else if (it && it.est && it.st === "late") [st, label] = ["warn", "Behind est. date"];
    else if (it && (it.st === "late" || it.st === "send_passed")) [st, label] = ["risk", it.st === "late" ? "Behind" : "Send passed"];
    else [st, label] = ["ok", e.series ? "Scheduled" : "On track"];
    out.push({ date: e.date, c, name, st, label, url, est: e.estimated && !o });
  }));
  return out.sort((a, b) => a.date.localeCompare(b.date));
}

function _emMonthPanel(data, items, admin) {
  const month = data.today.slice(0, 7);
  const sends = _emMonthSends(data, items, month);
  const n = k => sends.filter(x => x.st === k).length;
  const risk = n("risk"), ok = sends.length - risk;
  const seg = [["done", "Sent", "var(--text-muted)"], ["ok", "On track", "var(--success)"], ["wait", "Waiting", "var(--warning)"],
    ["warn", "Check date", "#d97706"], ["risk", "At risk", "var(--danger)"]];
  const pillCls = { done: "em-st-muted", ok: "em-st-ok", wait: "em-st-soon", warn: "em-st-soon", risk: "em-st-behind" };
  const nextMonth = _emShift(month + "-28", 7).slice(0, 7);
  const next = [];
  data.clients.forEach(c => c.expected.forEach(e => {
    if (e.date.slice(0, 7) === nextMonth) next.push({ date: e.date, name: `${c.name} ${e.series ? e.label : e.label}` });
  }));
  next.sort((a, b) => a.date.localeCompare(b.date));
  const monthName = _EM_MONTHS[Number(month.slice(5)) - 1];
  return `<div class="em-panel">
    <h3>${admin ? "" : "My "}${esc(monthName)} sends <span class="em-n">${sends.length}</span></h3>
    ${sends.length ? `<div class="em-mhealth">
      <div class="em-mhealth-n">${ok}<span> / ${sends.length} on track</span></div>
      <div class="em-mhealth-bar">${seg.map(([k, , col]) => n(k) ? `<i style="flex:${n(k)};background:${col}"></i>` : "").join("")}</div>
    </div>
    <div class="em-legend">${seg.filter(([k]) => n(k)).map(([k, l, col]) => `<span><i style="background:${col}"></i><b>${n(k)}</b> ${esc(l)}</span>`).join("")}</div>
    <table class="em-table"><tbody>${sends.map(x => `<tr>
      <td class="em-td-date">${esc(_emShort(x.date))}${_emEst(x.est)}</td>
      <td class="em-td-task"><a class="em-task" href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.name)}</a>
        <div class="em-task-sub"><a href="#" class="em-client-link" onclick="selectEmailClient('${esc(x.c.key)}');return false">${esc(x.c.name)}</a></div></td>
      ${admin ? `<td>${_emPerson(data, x.c.designer_bc_id)}</td>` : ""}
      <td style="text-align:right"><span class="em-status ${pillCls[x.st]}">${esc(x.label)}</span></td>
    </tr>`).join("")}</tbody></table>` : `<div class="attention-empty">No sends this month.</div>`}
    ${next.length ? `<div class="em-group-head" style="margin-top:14px">Coming up in ${esc(_EM_MONTHS[Number(nextMonth.slice(5)) - 1])}</div>
      <div class="em-chips">${next.map(x => `<span class="em-chip"><b>${esc(_emShort(x.date))}</b> ${esc(x.name)}</span>`).join("")}</div>` : ""}
  </div>`;
}

function setEmailView(key) { _emView = key; _emTab = "glance"; _emSel = null; renderEmailView(); }
function setEmailTab(tab) { _emTab = tab; renderEmailView(); }
function toggleEmailFold(id, el) {
  document.getElementById(id)?.classList.toggle("open");
  el.classList.toggle("open");
}
function toggleEmailWeek(iso) { _emWeek = _emWeek === iso ? null : iso; renderEmailView(); }
function selectEmailClient(key) {
  _emSel = key;
  _emTab = "clients";
  renderEmailView();
  const el = document.getElementById("em-detail");
  if (el && window.innerWidth < 1100) el.scrollIntoView({ behavior: "smooth", block: "start" });
}

// At-a-glance layout (Richard, 2026-12-17), modeled on Todoist/Things:
// one status line, then Late / Needs a to-do / Today / Next 7 days, with
// Later and Waiting folded away. Empty sections don't render, so a calm
// day is a short page. Admin sees one row per designer instead.
function _emBuckets(data, bcId) {
  const today = data.today, weekEnd = _emShift(today, 7), month = _EM_MONTHS.map(m => m.slice(0, 3));
  const b = { late: [], todo: [], today: [], week: [], later: [], waiting: [] };
  data.clients.filter(c => String(c.designer_bc_id) === String(bcId)).forEach(c => {
    c.open.forEach(o => {
      const it = { c, title: o.clean_title || o.title, url: o.url, date: o.next_date, tag: o.next_label,
        text: o.kind === "campaign" ? (o.action || o.next_label) : (o.next_label && o.next_label !== "Due" ? o.next_label : "Finish this to-do") };
      if (o.waiting_on) { it.waiting = o.waiting_on; b.waiting.push(it); return; }
      if (!o.next_date) { it.text = "No dates yet"; b.later.push(it); return; }
      const realLate = (o.status === "behind" || o.status === "send_passed") && !o.date_estimated;
      // Reports never turn the page red; an overdue one sits in Today until it's pulled.
      if (o.phase === 6 && o.next_date < today) { it.tag = `Report was due ${_emShort(o.next_date)}`; b.today.push(it); }
      else if (o.next_date < today && realLate) b.late.push(it);
      else if (o.next_date <= today) b.today.push(it);
      else if (o.next_date <= weekEnd) b.week.push(it);
      else b.later.push(it);
    });
    c.expected.forEach(e => {
      if (e.series) return;
      const name = `${month[e.month - 1]} ${e.label}`;
      const base = { c, title: name, url: c.project_url, tag: `Sends ${_emShort(e.date)}` };
      if (e.status === "missing" && e.date >= today && e.milestones.design <= _emShift(today, 14)) {
        b.todo.push({ ...base, date: e.milestones.design, text: `Create the to-do in Basecamp${c.am ? ` or ask ${c.am}` : ""}` });
      } else if (e.status === "not_started" && e.milestones.start > today) {
        b[e.milestones.start <= weekEnd ? "week" : "later"].push({ ...base, date: e.milestones.start, text: `Start the ${name}` });
      }
    });
  });
  for (const k in b) b[k].sort((x, y) => (x.date || "9").localeCompare(y.date || "9"));
  return b;
}

function _emLevel(b) { return b.late.length ? "bad" : b.todo.length ? "warn" : "ok"; }

function _emWhen(it, kind, today) {
  if (!it.date) return `<div class="eg-when">No date</div>`;
  const n = _emDays(it.date, today);
  if (kind === "late") return `<div class="eg-when eg-bad">${-n} day${n === -1 ? "" : "s"} late</div>`;
  if (n <= 0) return `<div class="eg-when eg-today">Today</div>`;
  if (n === 1) return `<div class="eg-when">Tomorrow</div>`;
  return `<div class="eg-when">${esc(_emShort(it.date))}</div>`;
}

function _emRows(list, kind, today) {
  return list.map(it => `<div class="eg-row">${_emWhen(it, kind, today)}
    <div class="eg-main"><a class="eg-t" href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.title)}</a>
      <div class="eg-c"><a href="#" class="em-client-link" onclick="selectEmailClient('${esc(it.c.key)}');return false">${esc(it.c.name)}</a> &middot; ${esc(kind === "waiting" ? "With " + it.waiting : it.text)}</div></div>
    ${it.tag && kind !== "waiting" && it.tag !== it.text ? `<span class="eg-tag">${esc(it.tag)}</span>` : "<span></span>"}</div>`).join("");
}

function _emSection(title, list, kind, today, cls = "") {
  if (!list.length) return "";
  return `<div class="em-panel eg-card ${cls}"><div class="eg-sec"><h3>${title}</h3><span class="em-n">${list.length}</span></div>${_emRows(list, kind, today)}</div>`;
}

function _emFold(id, label, list, kind, today) {
  if (!list.length) return "";
  return `<div class="em-panel eg-card"><div class="eg-fold" onclick="toggleEmailFold('${id}', this)"><span>${label} <span class="em-n">${list.length}</span></span><span class="eg-chev">&#9662;</span></div>
    <div class="eg-foldbody" id="${id}">${_emRows(list, kind, today)}</div></div>`;
}

function _emBucketBody(b, prefix, today) {
  return _emSection("Late", b.late, "late", today, "eg-late")
    + _emSection("Needs a to-do", b.todo, "todo", today, "eg-todo")
    + _emSection("Today", b.today, "today", today)
    + _emSection("Next 7 days", b.week, "week", today)
    + _emFold(`${prefix}-later`, "Later", b.later, "later", today)
    + _emFold(`${prefix}-wait`, "Waiting on others", b.waiting, "waiting", today);
}

function _emStatus(lv, head, counts) {
  const icon = lv === "bad" ? "!" : lv === "warn" ? "&bull;" : "&#10003;";
  return `<div class="eg-status eg-${lv}"><div class="eg-icon">${icon}</div><div>
    <div class="eg-head">${head}</div>
    <div class="eg-counts">${counts.filter(Boolean).map(([l, n]) => `${l} <b>${n}</b>`).join(" &middot; ")}</div></div></div>`;
}

function _emPersonGlance(data, bcId, self) {
  const b = _emBuckets(data, bcId), lv = _emLevel(b), today = data.today;
  const name = (data.people[bcId] || {}).name || "";
  const head = lv === "bad" ? `${b.late.length} late`
    : lv === "warn" ? `On track &middot; ${b.todo.length} send${b.todo.length > 1 ? "s need" : " needs"} a to-do`
    : self ? "You're all set" : `${esc(name)} is all set`;
  const quiet = !b.late.length && !b.todo.length && !b.today.length && !b.week.length;
  return _emStatus(lv, head, [["Today", b.today.length], ["Next 7 days", b.week.length], ["Later", b.later.length],
      b.waiting.length && ["Waiting on others", b.waiting.length]])
    + _emBucketBody(b, `eg-${bcId}`, today)
    + (quiet ? `<div class="em-panel eg-card"><div class="eg-c eg-quiet">Nothing due in the next 7 days.</div></div>` : "");
}

function _emTeamGlance(data, owners) {
  const rows = owners.map(id => ({ id, p: data.people[id] || { name: id }, b: _emBuckets(data, id) }));
  const rank = { bad: 0, warn: 1, ok: 2 };
  rows.sort((x, y) => rank[_emLevel(x.b)] - rank[_emLevel(y.b)] || y.b.week.length - x.b.week.length);
  const sum = k => rows.reduce((n, r) => n + r.b[k].length, 0);
  const late = sum("late"), todo = sum("todo");
  const lateWho = rows.filter(r => r.b.late.length).map(r => esc(r.p.name)).join(", ");
  const lv = late ? "bad" : todo ? "warn" : "ok";
  const head = late ? `${late} late (${lateWho}) &middot; everyone else on track`
    : todo ? `On track &middot; ${todo} send${todo > 1 ? "s need" : " needs"} a to-do` : "Team is all set";
  const num = (v, bad) => `<div class="eg-num${v ? (bad ? " eg-bad" : "") : " eg-zero"}">${v}</div>`;
  return _emStatus(lv, head, [["Today", sum("today")], ["Next 7 days", sum("week")], ["Needs a to-do", todo], ["Waiting on others", sum("waiting")]])
    + `<div class="em-panel eg-team">
      <div class="eg-thead"><div>Designer</div><div>Late</div><div>Today</div><div>Next 7</div><div>Waiting</div><div></div></div>
      ${rows.map(r => `<div class="eg-trow" onclick="toggleEmailFold('egt-${r.id}', this)">
          <div class="eg-who"><span class="eg-dot eg-${_emLevel(r.b)}"></span>${_emPerson(data, r.id)}
            ${r.b.todo.length ? `<span class="eg-tag">${r.b.todo.length} need${r.b.todo.length > 1 ? "" : "s"} a to-do</span>` : ""}</div>
          ${num(r.b.late.length, true)}${num(r.b.today.length)}${num(r.b.week.length)}${num(r.b.waiting.length)}<div class="eg-chev">&#9662;</div></div>
        <div class="eg-foldbody eg-tdetail" id="egt-${r.id}">${_emBucketBody(r.b, `egt-${r.id}`, data.today) || `<div class="eg-c eg-quiet">Nothing open.</div>`}</div>`).join("")}
    </div>
    <div class="panel-hint eg-legend">Click a row to see that person's list. Green: nothing late. Amber: a send coming up has no to-do. Red: something is late.</div>`;
}

function renderEmailView() {
  const root = document.getElementById(_emRootId);
  if (!root || !_emData) return;
  const admin = _emMode === "admin";
  const self = _emData.self_bc_id ? String(_emData.self_bc_id) : null;
  const owners = [...new Set(_emData.clients.map(c => String(c.designer_bc_id)))];
  // Admin opens on the team view; a designer opens on their own list.
  if (_emView === null) _emView = admin ? "admin" : (self || owners[0] || "admin");
  const canSwitch = admin || _emData.team_view;
  const pills = admin ? ["admin", ...owners] : [self, ...owners.filter(id => id !== self)];
  if (!_emData.clients.length && !self) {
    root.innerHTML = `<div class="loading-card">No email clients assigned.</div>`;
    return;
  }
  const teamView = _emView === "admin";
  const data = teamView ? _emData : { ..._emData, clients: _emData.clients.filter(c => String(c.designer_bc_id) === _emView) };
  const updated = new Date(_emData.generated_at * 1000).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  const pillLabel = id => id === "admin" ? "Admin" : esc((_emData.people[id] || {}).name || id);

  let body;
  if (_emTab === "month" || _emTab === "clients") {
    const items = _emItems(data);
    if (!data.clients.some(c => c.key === _emSel)) {
      const sorted = data.clients.map(c => ({ c, s: _emSummary(c, items, data.today) }))
        .sort((a, b) => _EM_RANK[a.s.st] - _EM_RANK[b.s.st]);
      _emSel = sorted.length ? sorted[0].c.key : null;
    }
    const sel = data.clients.find(c => c.key === _emSel);
    body = `<button class="btn btn-ghost btn-sm eg-back" onclick="setEmailTab('glance')">&#9664; Back to today</button>`
      + (_emTab === "month"
        ? `<div class="em-top">${_emMonthPanel(data, items, teamView)}<div class="em-panel"><h3>Next 6 weeks</h3>${_emWeeks(data)}</div></div>`
        : !data.clients.length ? `<div class="loading-card">No email clients assigned.</div>`
        : `<div class="em-bottom">
            <div class="em-panel"><h3>Email clients <span class="em-n">${data.clients.length}</span></h3>${_emClientTable(data, items, teamView)}</div>
            <div class="em-panel em-detail-panel">${_emDetail(sel, data, items, teamView)}</div></div>`);
  } else {
    body = (teamView ? _emTeamGlance(_emData, owners) : _emPersonGlance(data, _emView, _emView === self))
      + (data.clients.length ? `<div class="eg-secondary">
          <button class="btn btn-ghost btn-sm" onclick="setEmailTab('month')">Month plan &#9654;</button>
          <button class="btn btn-ghost btn-sm" onclick="setEmailTab('clients')">Clients &#9654;</button></div>` : "");
  }

  root.innerHTML = `
    <div class="em-toolbar">
      ${canSwitch ? `<div class="pulse-sort">${pills.map(id => `<button class="sort-btn ${_emView === id ? "active" : ""}" onclick="setEmailView('${esc(id)}')">${pillLabel(id)}</button>`).join("")}</div>` : ""}
      <span class="panel-hint">Read from Basecamp ${esc(updated)}. Dates follow the <a href="${esc(_emData.sop_url)}" target="_blank" rel="noopener">Email SOP</a>, counted back from each send.</span>
      <button class="btn btn-ghost btn-sm" onclick="loadEmailView(true)">&#8635; Re-read Basecamp</button>
    </div>
    ${body}`;
}

async function loadEmailView(force) {
  const root = document.getElementById(_emRootId);
  if (!root) return;
  if (!_emData || force) root.innerHTML = `<div class="loading-card">Reading email to-dos from Basecamp…</div>`;
  try {
    const r = await fetch(_emUrl + (force ? (_emUrl.includes("?") ? "&" : "?") + "refresh=1" : ""));
    const data = await r.json();
    if (data.warming) { setTimeout(() => loadEmailView(false), 10000); return; }
    _emData = data;
    renderEmailView();
  } catch (e) {
    root.innerHTML = `<div class="loading-card">Couldn't read the email to-dos. Try Re-read Basecamp.</div>`;
  }
}

function initEmailView(rootId, url, mode) {
  _emRootId = rootId; _emUrl = url; _emMode = mode;
  loadEmailView(false);
}

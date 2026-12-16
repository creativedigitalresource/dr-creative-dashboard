# Graph Report - dr-creative-dashboard  (2026-12-16)

## Corpus Check
- 13 files · ~73,771 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 842 nodes · 1800 edges · 46 communities (41 shown, 5 thin omitted)
- Extraction: 96% EXTRACTED · 4% INFERRED · 0% AMBIGUOUS · INFERRED: 70 edges (avg confidence: 0.8)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `a8532483`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- [[_COMMUNITY_Community 0|Community 0]]
- [[_COMMUNITY_Community 1|Community 1]]
- [[_COMMUNITY_Community 2|Community 2]]
- [[_COMMUNITY_Community 3|Community 3]]
- [[_COMMUNITY_Community 4|Community 4]]
- [[_COMMUNITY_Community 5|Community 5]]
- [[_COMMUNITY_Community 6|Community 6]]
- [[_COMMUNITY_Community 7|Community 7]]
- [[_COMMUNITY_Community 8|Community 8]]
- [[_COMMUNITY_Community 9|Community 9]]
- [[_COMMUNITY_Community 10|Community 10]]
- [[_COMMUNITY_Community 11|Community 11]]
- [[_COMMUNITY_Community 12|Community 12]]
- [[_COMMUNITY_Community 13|Community 13]]
- [[_COMMUNITY_Community 14|Community 14]]
- [[_COMMUNITY_Community 15|Community 15]]
- [[_COMMUNITY_Community 16|Community 16]]
- [[_COMMUNITY_Community 17|Community 17]]
- [[_COMMUNITY_Community 18|Community 18]]
- [[_COMMUNITY_Community 19|Community 19]]
- [[_COMMUNITY_Community 20|Community 20]]
- [[_COMMUNITY_Community 21|Community 21]]
- [[_COMMUNITY_Community 22|Community 22]]
- [[_COMMUNITY_Community 23|Community 23]]
- [[_COMMUNITY_Community 24|Community 24]]
- [[_COMMUNITY_Community 25|Community 25]]
- [[_COMMUNITY_Community 26|Community 26]]
- [[_COMMUNITY_Community 27|Community 27]]
- [[_COMMUNITY_Community 28|Community 28]]
- [[_COMMUNITY_Community 29|Community 29]]
- [[_COMMUNITY_Community 30|Community 30]]
- [[_COMMUNITY_Community 31|Community 31]]
- [[_COMMUNITY_Community 32|Community 32]]
- [[_COMMUNITY_Community 33|Community 33]]
- [[_COMMUNITY_Community 34|Community 34]]
- [[_COMMUNITY_Community 35|Community 35]]
- [[_COMMUNITY_Community 36|Community 36]]
- [[_COMMUNITY_Community 37|Community 37]]
- [[_COMMUNITY_Community 38|Community 38]]
- [[_COMMUNITY_Community 39|Community 39]]
- [[_COMMUNITY_Community 40|Community 40]]
- [[_COMMUNITY_Community 41|Community 41]]
- [[_COMMUNITY_Community 42|Community 42]]
- [[_COMMUNITY_Community 43|Community 43]]
- [[_COMMUNITY_Community 44|Community 44]]
- [[_COMMUNITY_Community 45|Community 45]]

## God Nodes (most connected - your core abstractions)
1. `get_db()` - 89 edges
2. `str` - 61 edges
3. `str` - 50 edges
4. `esc()` - 29 edges
5. `int` - 28 edges
6. `Request` - 26 edges
7. `renderEmailView()` - 19 edges
8. `localISO()` - 18 edges
9. `str` - 17 edges
10. `renderMe()` - 17 edges

## Surprising Connections (you probably didn't know these)
- `exchange_code()` --calls--> `set_token()`  [EXTRACTED]
  basecamp.py → store.py
- `_refresh()` --calls--> `set_token()`  [EXTRACTED]
  basecamp.py → store.py
- `get_designer_todos()` --calls--> `parse_todo_fields()`  [EXTRACTED]
  basecamp.py → parsers.py
- `_compute_pipeline_forecast()` --calls--> `parse_est()`  [EXTRACTED]
  main.py → parsers.py
- `_categorize_with_learning()` --calls--> `categorize_todo()`  [EXTRACTED]
  main.py → parsers.py

## Import Cycles
- 1-file cycle: `main.py -> main.py`
- 2-file cycle: `main.py -> parsers.py -> main.py`

## Communities (46 total, 5 thin omitted)

### Community 0 - "Community 0"
Cohesion: 0.06
Nodes (60): _groupByPriority(), onPlannerDrop(), renderDayPlanner(), renderDesignerCard(), renderMyStuff(), renderMyStuffAttention(), renderOverview(), setMyStuffSort() (+52 more)

### Community 1 - "Community 1"
Cohesion: 0.08
Nodes (60): _add_bd(), _bd_between(), _build_campaign(), _clean_title(), compute(), designer_has_clients(), _expected_sends(), _fetch_client() (+52 more)

### Community 2 - "Community 2"
Cohesion: 0.04
Nodes (27): _capacityPriorityCompare(), CATEGORIES, CATEGORY_COLORS, _delegationRoster, _EM_MONTHS, _EM_PHASE_STEP, _EM_PILL, _EM_RANK (+19 more)

### Community 3 - "Community 3"
Cohesion: 0.09
Nodes (47): acting_as, assign_todo(), auth_url(), create_step(), _current_token(), exchange_code(), _get(), _get_all_reports_assigned() (+39 more)

### Community 4 - "Community 4"
Cohesion: 0.07
Nodes (45): add_pto(), api_add_kudos(), api_add_priority_todo(), api_add_qa_template_item(), api_archive_qa_feedback(), api_create_qa_certificate(), api_create_qa_draft(), api_delete_qa_draft() (+37 more)

### Community 5 - "Community 5"
Cohesion: 0.08
Nodes (42): add_priority_todo(), _conn(), create_qa_draft(), delete_queue_tracking(), delete_todo_tracking(), get_all_overrides(), get_all_pto(), get_all_queue_tracking() (+34 more)

### Community 6 - "Community 6"
Cohesion: 0.05
Nodes (27): _AN_MONTHS, _anFilters, CAP_SERIES, CAP_SIM_MIN, _capSim, _clientsExpanded, _clientsSort, _completedToggleState (+19 more)

### Community 7 - "Community 7"
Cohesion: 0.07
Nodes (30): add_company_holiday(), api_analytics(), api_analytics_clients(), api_at_risk(), api_delete_completion(), api_former_history(), api_former_history_csv(), api_get_qa_item_help() (+22 more)

### Community 8 - "Community 8"
Cohesion: 0.08
Nodes (32): _add_business_days(), api_analytics_intake(), api_auto_assign(), api_capacity_analytics(), api_delete_priority_todo(), api_email(), api_get_my_qa_certificates(), api_get_recent_qa_certificates() (+24 more)

### Community 9 - "Community 9"
Cohesion: 0.09
Nodes (25): add_office_closed(), add_pto(), add_qa_template_item(), archive_qa_feedback(), cache_get(), create_qa_certificate(), delete_override(), delete_qa_draft() (+17 more)

### Community 10 - "Community 10"
Cohesion: 0.11
Nodes (24): _add_qa_time(), api_unassigned_refresh(), _attach_unassigned_suggestions(), _capture_creative_intake(), _categorize_with_learning(), _detect_and_archive_completions(), _do_refresh(), _fresh_task_snapshot() (+16 more)

### Community 11 - "Community 11"
Cohesion: 0.11
Nodes (22): _all_pto(), api_designers(), api_estimate_guide(), api_me(), api_my(), api_my_pto(), api_pipeline_forecast(), _compute_estimate_guide() (+14 more)

### Community 12 - "Community 12"
Cohesion: 0.22
Nodes (20): get_eh_http(), get_time_logged(), get_time_logged_strict(), get_user_time_records(), get_user_weekly_logged(), log_user_time(), _parse_time_logged(), AsyncClient (+12 more)

### Community 13 - "Community 13"
Cohesion: 0.11
Nodes (20): categoryBadgeHTML(), categoryColor(), cleanClient(), estimateGuideLink(), everhourTaskUrl(), fmtDate(), formatDue(), pillDate() (+12 more)

### Community 14 - "Community 14"
Cohesion: 0.10
Nodes (20): add_creative_intake(), add_kudos(), archive_completed_todo(), delete_completion(), delete_pto_for(), bool, Marking done just flips the flag — position stops mattering once an     item lea, Scoped delete for designer self-service: only removes the row if     it actually (+12 more)

### Community 15 - "Community 15"
Cohesion: 0.14
Nodes (18): _emAttention(), _emAttentionPanel(), _emClientTable(), _emEvents(), _emItems(), _emMonthPanel(), _emMonthSends(), _emMoveTable() (+10 more)

### Community 16 - "Community 16"
Cohesion: 0.11
Nodes (18): cache_set(), count_completions_since(), count_unseen_qa_feedback(), delete_office_closed(), delete_priority_todo(), delete_pto(), get_completed_todos(), get_kudos() (+10 more)

### Community 17 - "Community 17"
Cohesion: 0.14
Nodes (17): _anFilterActive(), _filteredCompletions(), initAnalyticsSectionBtns(), loadAnalytics(), _noData(), renderAnalyticsFilters(), renderAnalyticsSection(), renderAnalyticsStats() (+9 more)

### Community 18 - "Community 18"
Cohesion: 0.13
Nodes (17): deleteOfficeClosed(), deletePto(), loadAll(), loadCalendar(), loadDesigners(), loadEstimateGuide(), loadMyStuff(), onCalFilterChange() (+9 more)

### Community 19 - "Community 19"
Cohesion: 0.14
Nodes (17): qaFeedbackCardHTML(), _emDays(), _emDetail(), _emDue(), _emEst(), _emPerson(), _emPill(), _emRel() (+9 more)

### Community 20 - "Community 20"
Cohesion: 0.20
Nodes (15): datetime, _alert_schedule(), api_richard_alerts(), _compute_richard_alerts(), _effective_spotlight_todos(), _est_now(), _hhmm_passed(), _is_dr_internal() (+7 more)

### Community 21 - "Community 21"
Cohesion: 0.15
Nodes (15): closePtoModal(), hide(), onWorkloadFilterChange(), openPtoModal(), populateWorkloadDropdown(), renderDesignerGrid(), renderPtoList(), renderSplitView() (+7 more)

### Community 22 - "Community 22"
Cohesion: 0.17
Nodes (11): Capacity Check Before You Pull, Creative Team — Task Pull System Guidelines, Dashboard Capacity Note (for Richard), How Many to Pull, How to Claim a Task, Pulling a Balanced Set, Rules Summary, What Richard Reviews (+3 more)

### Community 23 - "Community 23"
Cohesion: 0.21
Nodes (12): autoAssignUnassigned(), fetchWithTimeout(), loadDelegationRoster(), loadPipelinePoolNote(), loadUnassigned(), renderDelegationCapacityStrip(), renderUnassigned(), _rollingBusinessDays() (+4 more)

### Community 24 - "Community 24"
Cohesion: 0.20
Nodes (10): api_me_refresh(), api_my_refresh(), _fetch_person(), _priority_group_for(), Fetch and enrich one person's assigned todos. Used for every designer     and fo, (tier, label) for a Basecamp person id. Anyone not in the roster —     or a todo, Who a todo is really from, walking its comments newest-first and     skipping se, Refresh just Richard's own data — used by the My Stuff tab's refresh.     Same s (+2 more)

### Community 25 - "Community 25"
Cohesion: 0.20
Nodes (10): drawIntakeChart(), _intakeTrend(), _intakeTrendLines(), renderIntakeSection(), _renderIntakeTrendSummary(), setIntakeGroup(), setIntakeRange(), setIntakeSort() (+2 more)

### Community 26 - "Community 26"
Cohesion: 0.24
Nodes (10): backToQaServices(), discardQaDraft(), loadQaDraftsAndHistory(), loadQaServices(), qaDraftsPanelHTML(), qaHistoryPanelHTML(), renderQaMount(), renderQaServiceGrid() (+2 more)

### Community 27 - "Community 27"
Cohesion: 0.22
Nodes (8): Anti-references, Domain vocabulary, DR Creative Dashboard, Product purpose, Register, Strategic principles, Tone, Users

### Community 28 - "Community 28"
Cohesion: 0.25
Nodes (9): addPriorityTodo(), deletePriorityTodo(), loadPriorityTodos(), movePriorityTodo(), priorityDrop(), renderPriorityTodos(), savePriorityOrder(), togglePriorityCompleted() (+1 more)

### Community 29 - "Community 29"
Cohesion: 0.25
Nodes (9): adjCapSim(), capSimDelta(), capSimPct(), capSimTotal(), _cumulativeAssignedHours(), drawCapacityChart(), renderCapacitySection(), resetCapSim() (+1 more)

### Community 30 - "Community 30"
Cohesion: 0.25
Nodes (8): FastAPI, _backfill_creative_intake(), _intake_poll_loop(), lifespan(), _migrate_lp_drlm_qa_item(), One-time: seed_qa_templates never overwrites an existing DB     template (so das, One-time: every to-do the dashboard has ever tracked (completions,     queue his, Checks the Creative queue every 15 minutes during the workday so a     to-do ass

### Community 31 - "Community 31"
Cohesion: 0.36
Nodes (8): archiveQaFeedback(), loadQaActivity(), loadQaFeedbackBadge(), markQaFeedbackSeen(), renderQaActivity(), renderQaArchived(), toggleQaArchived(), unarchiveQaFeedback()

### Community 32 - "Community 32"
Cohesion: 0.25
Nodes (8): boot(), connectSSE(), initCalendar(), initTabs(), startClock(), startPolling(), triggerRefresh(), _updateHeaderHeightVar()

### Community 33 - "Community 33"
Cohesion: 0.29
Nodes (8): loadMyPulse(), switchMyTab(), initEmailView(), loadEmailView(), loadTeamSpotlight(), renderGuide(), renderTeamSpotlight(), toggleGuideSection()

### Community 34 - "Community 34"
Cohesion: 0.29
Nodes (6): Bans (project-specific, on top of house rules), Color discipline (agreed July 2026), Component vocabulary, DESIGN.md — DR Creative Dashboard, Motion, Tokens (current — DR brand applied)

### Community 35 - "Community 35"
Cohesion: 0.43
Nodes (7): addQaChecklistItem(), deleteQaChecklistItem(), openQaChecklist(), renderQaChecklistView(), resumeQaDraft(), saveQaDraftNow(), setQaItemState()

### Community 36 - "Community 36"
Cohesion: 0.50
Nodes (5): isWorkDay(), nextWorkDay(), scheduleDesignerEvents(), toTimeStr(), truncate()

### Community 37 - "Community 37"
Cohesion: 0.60
Nodes (3): checklistSummary(), loadCertificate(), renderCertificate()

### Community 38 - "Community 38"
Cohesion: 0.40
Nodes (5): get_creative_intake(), float, Logs an EST/HDD correction and recomputes that category+field's     learned defa, record_delegation_correction(), set_estimate_goal()

### Community 39 - "Community 39"
Cohesion: 0.40
Nodes (5): get_learned_category(), Logs the correction, then re-derives both learned lookups from the     full hist, Exact-title memory wins; otherwise the first learned keyword found     in the ti, record_category_correction(), _significant_words()

### Community 40 - "Community 40"
Cohesion: 0.50
Nodes (3): NoCacheStaticFiles, Force revalidation on every request. Without this, browsers apply     heuristic, StaticFiles

## Knowledge Gaps
- **74 isolated node(s):** `AsyncClient`, `int`, `bool`, `_designerData`, `_completedToggleState` (+69 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **5 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `esc()` connect `Community 19` to `Community 0`, `Community 2`, `Community 35`, `Community 37`, `Community 13`, `Community 15`, `Community 17`, `Community 26`?**
  _High betweenness centrality (0.021) - this node is a cross-community bridge._
- **Why does `localISO()` connect `Community 0` to `Community 2`, `Community 6`, `Community 19`, `Community 23`, `Community 25`?**
  _High betweenness centrality (0.014) - this node is a cross-community bridge._
- **Why does `fetchWithTimeout()` connect `Community 23` to `Community 33`, `Community 2`, `Community 6`, `Community 18`, `Community 26`, `Community 28`, `Community 31`?**
  _High betweenness centrality (0.012) - this node is a cross-community bridge._
- **Are the 7 inferred relationships involving `esc()` (e.g. with `qaFeedbackCardHTML()` and `renderDesignerCard()`) actually correct?**
  _`esc()` has 7 INFERRED edges - model-reasoned connections that need verification._
- **What connects `with bc.acting_as(bc_id): ... — Basecamp calls inside run as that     person's o`, `Main login when for_bc_id is None. Otherwise a designer connecting     their own`, `Fetch one page of the assigned-todos report for a person/group.` to the rest of the system?**
  _198 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Community 0` be split into smaller, more focused modules?**
  _Cohesion score 0.056051587301587304 - nodes in this community are weakly interconnected._
- **Should `Community 1` be split into smaller, more focused modules?**
  _Cohesion score 0.08038075092543628 - nodes in this community are weakly interconnected._
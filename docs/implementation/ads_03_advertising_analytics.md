# ADS-03 — advertising analytics and acceptance

Completed locally and verified on 10 December 2026. Recommendation: **GO for
owner review and an explicitly approved local commit**. This report does not
authorize a commit, delivery enablement or deployment; none was performed.

## Identity and scope

Repository `C:\Users\emman.DESKTOP-CKBHESK\Documents\ClipCash`, branch
`feature/responsive-ui-simplification`, starting HEAD `fb5e1c0`
(`feat(advertising): implement automatic advertisement delivery and playback`).
ADS-01/02 were committed and owner-approved. Initial working tree contained only
`docs/owner-guide/` and `static/videos/`; both are preserved. No other project,
repository or worktree was created. NZOTA was not accessed. No commit, push,
merge or deployment is authorized or performed.

## Architecture reused

Existing organizations, staff-managed advertisers without accounts, campaign and
creative review, revision approval, media grants, private normalized pictures,
local/Bunny video services, delivery leases, session/frequency limits and tenant
permissions remain authoritative. Existing reporting period validation, reporting
permissions, export throttling, formula-safe CSV convention, audit events and D12
small-count privacy are reused. Existing sponsored verified-viewing reports are
retained separately. No second advertising application, frontend framework,
provider integration, Redis, Celery or WebSocket service was introduced.

## Durable events and transactional projections

`AdvertisementPerformanceEvent` is the durable canonical source. Its parent
`AdvertisementPerformance` is a transactional per-delivery projection and
historical attribution snapshot, not an incrementing counter. A selection
creates the snapshot and source event in the same database transaction as the
lease. Later accepted canonical transitions write their source event and update
the one projection timestamp in the delivery transaction. Reports query these
indexed projections. No analytics worker is required for correctness.

`delivery.emit()` records durably before scheduling the existing optional
post-commit signal. A process restart or receiver failure cannot erase an
accepted source event. Progress messages remain bounded coordination hints;
they do not create a durable event stream. At most one of each of seven
canonical event kinds is persisted per delivery. Unique constraints cover
delivery/kind and delivery/sequence; selected is sequence zero, later events
are sequences 1–100. Existing member/session and row locks serialize concurrent
submissions. Replays and refresh acknowledgements do not emit new metrics.

If source-event or projection persistence fails, the entire delivery transition
rolls back and the API returns a bounded 503 response. It does not acknowledge
a transition without its durable record. The player recovers to the original
video through the existing bounded request/failure path. An unaccepted event is
not reconstructed later as an impression. Fixed operational messages omit SQL,
tokens, signed URLs and request bodies. Provider authorization failures and
authorized active leases whose media becomes unavailable can record a failed
state without gaining media access or an impression.

## Historical attribution and privacy

Snapshots preserve advertisement ID/revision/name, campaign ID/name, advertiser
ID/display name, placement, media type, delivery ID and server timestamps.
Renaming, revising, pausing, ending or archiving the live creative does not
rewrite historical attribution. Reports group historical revisions explicitly.
The durable tables deliberately have no FK to temporary delivery/session rows,
so coordination cleanup cannot cascade into analytics history.

Audience is a SHA-256 HMAC of the member account UUID under a dedicated salt and
the existing application secret. It is stable across browser sessions and dates
under that key. Reports never expose the HMAC, account UUID, cookie, IP address,
session key, private media URL or provider ID. Advertiser output and downloaded
files retain D12 suppression of small non-zero counts; derived rates are also
withheld when their operands are suppressed. Charts do not reveal suppressed
point values. Staff with reporting permission can see exact on-screen counts.

No durable-history deletion policy is introduced. Retention and application-key
rotation are owner decisions: rotating the application secret changes future
audience pseudonyms, so cross-key distinct reach requires a separately reviewed
continuity/privacy strategy before rotation. This is not a claim to identify
people across accounts or independently verify human attention.

## Metric definitions and period semantics

| Metric | Definition |
| --- | --- |
| Selections | Distinct server-selected deliveries selected in the requested period; not impressions |
| Impressions | Distinct deliveries with accepted loaded/ready presentation, reported visible document and at least 50% of media in the viewport |
| Unique reach | `COUNT(DISTINCT audience_key)` over qualifying period presentations; never a sum of daily reach |
| Clicks | At most one accepted deliberate CTA interaction per qualifying delivery |
| CTR | Clicked qualifying deliveries / qualifying impressions × 100 |
| Video starts | Distinct video deliveries with accepted presentation and start |
| Video completions | Distinct started video deliveries with accepted completion |
| Completion rate | Completed / started video deliveries × 100 |
| Skips | Distinct started video deliveries with accepted configured skip |
| Skip rate | Skipped / started video deliveries × 100 |
| Failures | Distinct deliveries with an accepted failure transition; classified before/after presentation |
| Failure rate | Failed / distinct deliveries selected or presented in the period × 100 |

Presentation metrics use the presentation cohort: a later accepted click,
completion or skip belongs to the original qualifying presentation date. This
keeps CTR and completion denominators consistent and lets late accepted events
update the correct historical cohort. Selections and failures before presentation
use selection time. Daily trends use qualifying presentation dates. Counts and
denominators share advertiser/campaign/creative/placement/type filters. Zero
denominators yield zero rates without exceptions. Picture rows and picture-only
details display video starts, completions and skips as Not applicable.

Presentation is an authenticated, scope-bound browser report, not independently
verified visibility or attention. Readiness is checked server-side too; the
browser cannot select unpublished content. Visibility signals can be manipulated
by a client and are never used for billing or member rewards. Hidden or failed
before-presentation deliveries do not qualify. No minimum advertising-industry
viewability dwell standard or billable impression is claimed.

## Administration and advertiser interfaces

The existing console Advertising section gains one Advertisement performance
entry, guarded by existing `reports.view_advertising_report`. Exports additionally
require `reports.export_reports`. Organization, campaign and advertisement
management pages link to filtered performance. No extra console shell is added.
The advertiser workspace gains own-organization performance beside its existing
verified-viewing report. Organization resolution occurs before aggregation or
export; foreign routes return 404 and foreign filter choices are rejected.
Restricted staff cannot acquire report/export privileges through management
permissions alone. Management links are shown only when the actor can manage.

The dashboard includes nine main metrics, genuine daily SVG trends and tabular
alternatives, placement/media breakdowns, ranked historical creative revisions,
campaign/advertiser summaries and delivery health. Single-day activity is shown
as a real point, not an invented historical line. Empty activity is distinct from
unavailable coverage and from periods preceding durable collection. Current
scoped-ad eligibility/readiness uses the canonical ADS-02 reason helper; current
published-ad management remains the detailed operational checklist for schedules,
missing pictures, processing, grants, advertiser/campaign state and funding.
Selections without qualifying presentations are not automatically labeled as
technical failures. Failure cause is not invented from an unexplained client event.

Filters: Today, Yesterday, Last 7/30 days, This month, custom period, advertiser,
campaign, advertisement, placement and media type. Existing maximum 366-day
period validation is reused. Boundaries, trends and generated timestamps use
the configured platform timezone, displayed on the report. Custom date controls
are enabled for Custom date range; the server still owns validation. Results are
paginated 25 revisions per page, with filters retained. Campaign/advertiser
summary tables are bounded to 100 groups; exports are capped at 5,000 revision
groups and share the existing per-user export throttle.

## Exports and audit

CSV includes ClipCash branding, period, generation timestamp/timezone, scope,
advertiser/campaign/creative names, revision, translated placement/type, metrics
and concise definitions. Filenames are fixed, date-derived and safe. Existing
formula protection is extended for whitespace-prefixed formulas and newline
prefixes. CSV contains no member identifiers, signed URLs or private provider IDs.
The existing registered `reports.exported` security audit event retains actual
actor, report, dates and row count. Existing management and configuration audits
remain unchanged. These are performance reports, not invoices or billing.
No suitable PDF reporting framework existed in the reporting application; no
large new dependency was added just for PDF output.

## Retention, reconciliation and coverage

`purge_advertisement_sessions --limit 500` still removes only coordination
sessions expired over 30 days ago. Durable source events and projections remain.
There is no asynchronous ingestion dependency to race with cleanup. Durable
events/projections are retained indefinitely until an owner-approved policy is
implemented; no destructive analytics retention is silently enabled.

`reconcile_advertisement_analytics --limit 500 --after <UUID>` rebuilds a bounded
projection batch from canonical events. It is idempotent, transaction-safe per
delivery and accepts a continuation cursor; the limit is bounded 1–5,000.
It never deletes source events or creates historical presentation claims.
Source writes and reconciliation share projection row locking. Backup durable
events and historical snapshots together. Reconcile after restoring a verified
backup; investigate missing source events rather than manufacturing them.

`AdvertisementAnalyticsCoverage` is seeded at forward migration time. Existing
ADS-02 coordination is not backfilled into analytics. A pre-coverage lease cannot
accept a new canonical transition without its original snapshot; playback
recovers safely and future new leases collect normally. Reports show the start
boundary and explicitly flag earlier periods. Coverage metadata absence is
reported as unavailable rather than complete zero history.

## Migrations and financial protection

Forward migrations advertising 0011/0012/0013 add the three analytics tables,
coverage seed, indexed date/scope/revision lookup and canonical-state/sequence
constraints. Previously applied migrations are unchanged. No additional guard
trigger is required; the exact existing inventory remains 154. Migration
acceptance preserves advertiser, campaign, advertisement, video, delivery,
configuration and an actually posted test ledger entry. The combined run found
a missing chart-of-accounts fixture after a preceding flush; the new migration
test now initializes its own idempotent baseline without weakening preservation
assertions or changing production financial behavior.

No analytics code credits rewards, creates wallets/journals, changes balances,
deducts budgets, charges advertisers, bills impressions/clicks, or alters funding
verification, reserves, withdrawals or manual payouts. Previews do not create
analytics. Ordinary library delivery remains separate from verified sponsored
sessions. Financial feature values and .env are untouched. The existing delivery
switch remains OFF on the normal local application database; no hosted settings
were changed or hosted database accessed. Only isolated `test_clipcash` fixtures
enable it.

## Reporting overhead and hosting

Accepted selection adds one snapshot and one canonical event; later canonical
transitions perform a small fixed number of indexed reads/writes. Progress adds
no analytics rows. At most seven source kinds plus one snapshot exist per
delivery; storage depends on name lengths/indexes, roughly a few KiB per delivery.
No expensive report aggregation runs on a playback event. Reporting performs a
bounded number of SQL aggregates, not an event-memory scan or per-row campaign
query. A query-growth test covers the dashboard builder. Scope/date indexes
support global and advertiser/campaign/creative periods and distinct audience.
Reconciliation reads at most seven source rows per delivery and never locks an
unbounded report range. No extra hosting service is mandatory for NetPoa.

## Reward-earning player boundary

ADS-01/02/03 ads still run only in ordinary library playback. The separate
reward-earning sponsored player, heartbeats, timeout, finish logic, reserves and
reward decisions remain unchanged. Advertisement IDs cannot be used as verified
watch-session IDs. Promotion statistics are never combined with verified views.

Expansion into reward-earning playback requires a separate owner-reviewed
integration: server-authorized ad-break state; bounded pause/timeout extensions;
original-position preservation; isolation of ad events from watch evidence;
membership/funding rechecks; reliable native/provider pause/resume; interruption,
seek/refresh/expiry/concurrency tests; and proof that already-earned rewards and
idempotent finishing never depend on completing a promotional ad. None of that
financially sensitive expansion is silently introduced here.

## Verification and browser evidence

Focused regression: 1,362 total, 1,324 passed, 38 skipped, zero failures/errors
(390.526 seconds). Full suite: **2,347 total, 2,266 passed, 81 skipped, zero
failures and zero errors** (830.420 seconds), process exit zero. Skips are
reported separately and are not counted as passes. Earlier
isolated analytics run: 43/43 passed; existing ADS-02 delivery run: 38/38 passed.
The first broader run had one migration-fixture error, corrected
as described above. Intermediate export audit registration and new-page layout
issues were corrected; no baseline assertion or CSS verifier was weakened.
Canonical translation compilation/verification currently matches 4,397 entries.

Focused scope: advertising, administration, reports, videos, viewing, memberships,
earnings, wallets, accounts, configuration, financial feature switches and MariaDB
schema guards. Both focused and full suites use the guarded MariaDB runner and
isolated `test_clipcash`; browser fixtures run sequentially between suites.
The full command is exactly
`.\venv\Scripts\python.exe manage.py test --noinput --verbosity 1`.

Final auxiliary checks: `manage.py check` reports zero issues;
`makemigrations --check --dry-run` reports no changes; canonical
`verify_i18n.py --compile` followed by `verify_i18n.py` both pass; and
`git diff --check` passes. The new CSS has 36 unique selector/condition pairs
and no repeated declarations. The global CSS verifier still fails on the
explicitly documented baseline `.app-nav__link` duplicate in
`static/css/layouts/member.css`; neither that baseline nor the verifier changed.
The populated reporting test uses 201 qualifying projections backed by canonical
events and verifies at most 12 builder queries, rather than claiming a production
load benchmark. New request throttling allows 180 API requests/member/minute
outside the rollback-prone transaction, alongside existing session throttling;
invalid requests cannot avoid that bound by rolling back analytics persistence.

The browser harness reuses ADS-02 actual advertiser/campaign/creative workflows,
real authorized local media, safe provider mocks and strict database identity
checks. Reports are compared with accepted events from actual member playback,
not manually inserted aggregates. It covers both organizations, permissions,
CSV downloads, filter submission, empty/error states, archive history and all
nine required widths. Pagination uses a two-row test adapter over real captured
revision results to exercise Next/Previous while production remains 25/page.
Natural video completion, video mid/post-roll, a second actual eligible account
and simulated durable-store outage recovery are included in final acceptance.

Final browser acceptance passed on 10 December 2026. Actual playback recorded
19 selections, 50 canonical events, 13 qualifying presentations, one clicked
delivery and two distinct eligible accounts. Five video starts produced three
natural completions and two accepted skips. Two failures were accepted before
presentation. UI totals were compared with durable source events. No reward or
financial journal was created. The temporary review server was stopped.

All nine widths passed: 320, 360, 375, 390, 414, 768, 1024, 1366 and 1920 pixels.
The administrator and advertiser reports were exercised at each width. English
and Kiswahili reports, filters, exports, isolation, permissions, empty/error
states and archived history passed. Final mobile/desktop screenshots were
visually inspected for readable controls, hierarchy and internal table scrolling.

- [Administrator desktop](ads03-evidence/performance-admin-1366.png)
- [Administrator mobile](ads03-evidence/performance-admin-390.png)
- [Advertiser desktop](ads03-evidence/performance-advertiser-1366.png)
- [Advertiser mobile](ads03-evidence/performance-advertiser-390.png)
- [Kiswahili desktop](ads03-evidence/performance-sw-1366.png)
- [Kiswahili mobile](ads03-evidence/performance-sw-390.png)
- [Actual browser results](ads03-evidence/browser-results.json)
- [Analytics source comparison](ads03-evidence/analytics-acceptance.json)

## Complete ADS-01/02/03 acceptance matrix

| Workflow | Evidence required / covered |
| --- | --- |
| Register advertiser without login | Actual staff-managed client form; no organization login membership |
| Independent advertiser verification | Separate browser reviewer |
| Promotional campaign creation and review | Actual admin form and independent approval |
| Picture upload and preview | Actual normalized image upload and private preview |
| Placement/dates/duration/priority/frequency | Persistent configuration and regression validation |
| Independent creative review and publish | Separate reviewer, exact revision |
| Member picture delivery | Actual local browser pre/mid/post-roll and banners |
| Genuine analytics | UI totals matched to durable accepted source events |
| Pause prevents new delivery | Actual admin pause and alternative eligible delivery |
| Resume restores availability | Actual admin resume and member picture presentation |
| Video creation/readiness/grants | Existing approved local asset adapter, actual admin selection; unready/grant regressions |
| Video pre-roll and skip | Real local playback plus explicitly mocked provider protocol |
| Video mid/post-roll and completion | Final natural native playback acceptance |
| Rotation and frequency | Two advertisers, actual rotation, server limits and concurrency regressions |
| Advertiser/campaign/creative reports | Real filter submission, current detail and historical revision tables |
| Exports | Real authorized downloads, tenant refusal, D12 and formula-safe tests |
| End/archive retain history | Actual UI permanent actions and unchanged accepted history |
| Reward isolation | Watch-session/journal counts unchanged by playback/reporting; financial regression suite |
| English/Kiswahili and responsive UI | Required widths, both roles, screenshots and catalog verification |

## Outstanding owner-led live Bunny acceptance

No live Bunny promotional upload or live provider availability was tested.
Provider-origin mocks validate this application's adapter, not live service
availability, provider controls or real-device compatibility. Local browser
fixtures use actual WebM sample bytes through existing authorized local streaming;
this does not change production upload-format acceptance. FFmpeg is fixture-only.

After separate authorization, the owner should use an existing approved test
library/credentials and a dedicated non-production advertiser/campaign. Upload
an advertisement-only promotional asset through the existing UI; verify actual
processing/synchronization, independent review, advertiser grant, private preview
and signed-token expiry. Enable delivery only on an explicitly authorized test
environment; test real Bunny playback on desktop Chrome and physical Android/iOS
browsers, autoplay fallback, play/pause/buffering, skip, original position,
mid/post-roll, failure recovery, source/origin validation and accepted analytics.
Compare source events, reports and exports. Test pause/grant revocation and
expiry on subsequent authorization, while recognizing buffered bytes and issued
provider tokens cannot be retroactively revoked. Inspect token-safe logging.
Confirm no watch evidence, rewards, journals or expenditure arise from ads.
Restore delivery OFF and archive test campaigns; external asset deletion also
requires the owner's authorization. Do not add credentials or operate the real
provider as part of this local acceptance.

## Deployment, decisions and recommendation

The three forward migrations were applied to local `clipcash` on 10 December
2026 after verifying both local database identity and delivery OFF. Before/after
hashes of existing advertiser, campaign, creative, video, coordination,
configuration, wallet, earnings, rewards, withdrawal and membership rows matched.
Existing financial switches and the exact 154-trigger inventory matched. No
database permission, environment file or hosted data was changed.

Future NetPoa deployment requires a verified database backup, the existing
MariaDB deployment/migration credentials and runtime access to the new analytics
tables through the established deployment process. Keep the existing MariaDB
timezone-table support required by timezone-aware date aggregation. Run these
commands with the deployment environment's Python executable:

```text
python manage.py migrate --noinput
python manage.py check
python scripts/verify_i18n.py
python manage.py collectstatic --noinput
```

Deploy updated Python, templates, JavaScript, CSS and compiled translation files
together. Existing configurable private image storage and Bunny configuration
remain required; no additional provider credential, queue or service is added.
Migration-time coverage marks the start of collection; do not backfill old leases
or enable delivery as a deployment side effect. Back up durable source/projection
tables together. Retain existing bounded coordination cleanup and use bounded
`reconcile_advertisement_analytics --limit 500` through existing operational
tooling after verified recovery when needed. No destructive durable retention
job is enabled. Hosted migration, permission provisioning and delivery enablement
remain separately authorized deployment work.

Deferred owner decisions: durable analytics retention, pseudonym continuity
during application-secret rotation, any future billable metric definition,
real provider/device acceptance, and promotional breaks in reward-earning videos.
Advertising acceptance does not establish whole-platform production readiness.

**GO for an owner-approved local commit of ADS-03.** Durable analytics,
transaction rollback/recovery, scoped reports/exports and the complete local
ADS-01/02/03 browser workflow passed the verification above. Live Bunny and
physical-device acceptance remain outstanding, and are not grounds to enable
production delivery based on this report. No commit, push, merge or deployment
was made. HEAD remains `fb5e1c0`, on the specified branch. Delivery remains OFF.

## Exact ADS-03 changed-file inventory

Protected pre-existing untracked owner-guide and sample-video directories are excluded.

- `apps/administration/navigation.py`
- `apps/administration/urls.py`
- `apps/administration/views.py`
- `apps/advertising/delivery.py`
- `apps/advertising/delivery_views.py`
- `apps/advertising/management/commands/reconcile_advertisement_analytics.py`
- `apps/advertising/migrations/0011_advertisementanalyticscoverage_and_more.py`
- `apps/advertising/migrations/0012_advertisement_analytics_coverage.py`
- `apps/advertising/migrations/0013_advertisementperformance_ad_perf_org_present_idx_and_more.py`
- `apps/advertising/models.py`
- `apps/advertising/performance.py`
- `apps/advertising/performance_events.py`
- `apps/advertising/performance_views.py`
- `apps/advertising/tests/test_ads03_migrations.py`
- `apps/advertising/tests/test_performance.py`
- `apps/advertising/urls.py`
- `docs/implementation/ads_03_advertising_analytics.md`
- `docs/implementation/ads03-evidence/administration-advertisements-1366.png`
- `docs/implementation/ads03-evidence/administration-advertisements-390.png`
- `docs/implementation/ads03-evidence/analytics-acceptance.json`
- `docs/implementation/ads03-evidence/browser-results.json`
- `docs/implementation/ads03-evidence/performance-admin-1366.png`
- `docs/implementation/ads03-evidence/performance-admin-390.png`
- `docs/implementation/ads03-evidence/performance-advertiser-1366.png`
- `docs/implementation/ads03-evidence/performance-advertiser-390.png`
- `docs/implementation/ads03-evidence/performance-sw-1366.png`
- `docs/implementation/ads03-evidence/performance-sw-390.png`
- `docs/implementation/ads03-evidence/picture-preroll-1366.png`
- `docs/implementation/ads03-evidence/picture-preroll-390.png`
- `docs/implementation/ads03-evidence/sponsored-banner-1366.png`
- `docs/implementation/ads03-evidence/sponsored-banner-390.png`
- `docs/implementation/ads03-evidence/video-preroll-1366.png`
- `docs/implementation/ads03-evidence/video-preroll-390.png`
- `docs/implementation/ads03-evidence/video-preroll-sw-390.png`
- `locale/sw/LC_MESSAGES/django.mo`
- `locale/sw/LC_MESSAGES/django.po`
- `scripts/verify_ads02_browser.py`
- `scripts/verify_ads03_browser.py`
- `static/css/pages/advertising/performance.css`
- `static/js/advertisement-performance.js`
- `static/js/advertisement-player.js`
- `templates/administration/advertisers/detail.html`
- `templates/administration/campaigns/detail.html`
- `templates/advertising/ads/delivery_status.html`
- `templates/advertising/ads/detail.html`
- `templates/advertising/campaign_detail.html`
- `templates/advertising/organization.html`
- `templates/advertising/performance.html`
- `templates/advertising/reports.html`
- `templates/components/advertiser_sidebar.html`

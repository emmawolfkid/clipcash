# SEC-01 — security monitoring and administration accountability

Implementation and browser acceptance are complete. The focused suites passed
57 session/migration tests and 630 account/audit tests (13 skipped); the full
suite passed 2,404 tests (2,323 passed, 81 skipped), with no failures or errors.
Final local-commit recommendation: **GO**, following the owner's authorization
to retain the already-applied migrations and the read-only reconciliation below.
No commit has been made; a separate explicit local-commit approval is still
required.
No commit, push, merge, delivery enablement or deployment has been performed.

## Identity and baseline

Repository: `C:\Users\emman.DESKTOP-CKBHESK\Documents\ClipCash`.
Branch: `feature/responsive-ui-simplification`.
Starting HEAD: `f850cd7`, `feat(advertising): implement durable analytics and advertisement performance reporting`.
HEAD and the clean tracked working tree were verified before implementation. Only
the existing untracked `docs/owner-guide/` and `static/videos/` directories were
present; both are preserved. No other repository, project or worktree was created.
NZOTA and hosted production data were not accessed.

## Recovery and continuation

The handoff contained the existing uncommitted Security Centre, login monitoring,
session tracking/revocation, audit changes, migration `0009`, tests and browser
harness. Its status file recorded browser exit 0 but a failed focused run; the
report itself still marked final verification pending. These changes were
preserved and continued rather than reset or reapplied. Those handoff results are
historical only; the focused, full-suite and browser results below are final
runs against the completed implementation.

During continuation, review found that an already-loaded legacy Django session
without an embedded monitoring reference could save after revocation, and an
expired in-memory session could attempt to extend its expiry. Added migration
`0010_security_session_key_digest` stores a one-way digest of the session key and
backfills existing monitored rows. The session backend now checks that retained
reference under lock, refuses closed/expired/stale-credential writes, and permits
the current password-change request's key rotation without advancing its
credential epoch until the new session hash is saved. Added focused regression
tests for each case and for the migration backfill.

## Functionality completed during continuation

The recovered Security Centre, authentication signals, canonical audit coverage,
role gates, filters/exports, session inventory and UI were preserved and validated.
Continuation work added the retained key-digest tombstone and guarded session-save
logic, explicit tests for missing-reference resurrection, expiry extension,
password-reset writes and migration backfill, plus the final English/Kiswahili
Chromium rerun and this completed implementation report. No alternate login or
audit application was introduced.

## Existing architecture and actual gaps

ClipCash already had phone/email/username authentication, account-aware password
hashes, Django database sessions, account-status middleware, generic public login
errors, atomic database/cache throttling, trusted-proxy resolution, request IDs,
an immutable canonical `AuditEvent` registry and transactional business auditing.
The existing administration security page showed recent audit summaries, while
the Django audit administration provided read-only investigation. Password reset,
account status/roles, finance, membership, advertising, content, support and export
operations already used registered events. Existing audit purge is an explicit
operator command with a minimum 365-day retention and database restrictions.

Gaps: successful login auditing happened during form validation rather than the
actual Django login; logout coverage was specific to one view; there was no
authoritative searchable session inventory, activity tracking or revocation UI;
throttled-login events could repeat indefinitely; direct account/group permission
edits and the inherited administration password-change path needed canonical
audit coverage. Full audit administration IP details were not separately gated.
The new Centre supplies scoped history, exports, account activity and translated
action labels without creating another audit application.

## Session architecture and validity

`accounts.AuthenticatedSession` is a monitoring reference, not an authentication
system. Its random UUID is safe to use in management URLs; it cannot authenticate
a request. A nullable one-to-one reference points to the existing `django_session`
row. Actual keys remain internal database references and never appear in UI,
CSV, audit metadata or operational messages. The record also stores account UUID
and identifier snapshots, creation/observation/activity/expiry times, reported
device labels, resolved IP and deliberate revocation attribution. Account deletion
nulls account FKs while retaining snapshots and the original canonical audit trail.

`User.security_epoch` changes inside the account save transaction, under its row
lock, when the stored password, actual authentication identifier or account status
changes. An unrelated phone edit on an email-bound account does not change its
authentication binding. A stale model save cannot restore a previous epoch.
Supported account/password services continue to use the existing model/backend.
Direct SQL or `QuerySet.update()` credential rewrites are not a supported account
management workflow; privileged database tampering is outside this guarantee.

A valid monitored session requires all of: VALID monitoring state, a real
unexpired Django row, unexpired recorded expiry, ACTIVE account and a matching
credential epoch. The existing authentication backend and Django session auth-hash
validation still decide actual request authentication. SQL classification excludes
old credential/status versions immediately, including suspension followed by
reactivation. Valid counts are not historical login counts.

Display states distinguish Valid session, Inactive but valid, Recently active,
Expired, Logged out, Revoked and No longer valid. Valid does not mean online.
Session expiration and remember-me settings are unchanged. Authenticated HTML
responses use `private, no-store` so ordinary navigation does not reuse protected
pages after server revocation. Already delivered responses and in-flight work
cannot be retroactively withdrawn.

The session engine subclasses Django's database `SessionStore`, retaining its
table, serialization and expiry behavior. Its small save/delete guard serializes
against the monitoring row: a stale request cannot save or rotate a revoked or
closed reference into a new authenticated session. Rotation attaches the existing
reference to its new key. Password/identifier changes preserve only a request's
own correctly authenticated rotated session; old versions remain ineligible.
Normal logout closes the record and deletes the Django row. Switching a member
browser into an administrator login creates a new actual login reference.

## Login history and failed authentication

One Django `user_logged_in` receiver records actual HTTP login success for public,
registration and administration paths. Form-validation success logging was
removed. A single logout receiver covers public and administration logout.
Non-HTTP test helpers do not fabricate browser authentication history. Correlation
uses the existing server-generated request ID. New login monitoring persistence
failure refuses issuance of an unmonitored browser authentication; existing
security-event logging retains its documented best-effort, loudly logged failure
behavior. No new claim of a durable login event is made after such a write failure.

Canonical failed-login records retain keyed attempted-identifier hashes, never
submitted values. Unknown attempts have no invented target account. Known account
state provides a bounded server-known reason; public errors remain generic.
No password, OTP, cookie, reset token, auth header or request body is collected.
Existing login limits and lockout behavior are unchanged.

Failure-log volume uses existing throttling infrastructure: at most 100 accepted
logging opportunities per resolved IP/15 minutes and 2,000 globally/hour, subject
to the existing check/hit counter's small concurrent-worker overshoot. Attempts
continue to be rejected by existing authentication controls even when log volume
is capped. These totals therefore describe recorded attempts, not a guaranteed
count of every incoming attack request. One throttled-login event per identifier
hash/IP window is further protected by canonical audit idempotency; its key uses
a keyed hash and a 15-minute time bucket, never a raw identifier or IP. Existing
cache mode is development only; production's database throttle backend is required
for shared worker limits. Route-denial logging is bounded to 20 per account/IP
per 15 minutes and includes read-route refusals.

## Activity and pre-existing sessions

Recent means an eligible authenticated request recorded in the last five minutes.
Activity writes are throttled to once per session per 60 seconds. Eligible requests
are HTML GET navigations and form/multipart POSTs; static/media/health requests,
JSON player events, heartbeat/progress/poll endpoints do not imply human activity.
Multiple tabs share one reference; separate devices have independent references.
Activity tracking itself does not extend Django expiry or enable save-every-request.

Legacy sessions are discovered on their next authenticated request or by bounded
maintenance. Discovery verifies Django's account/backend/auth hash before import.
Unknown original login times, device and IP remain unknown; first observation
is labeled separately and no successful-login event is manufactured. Discovery
does not force a session save merely to store its internal reference.
The overview is explicitly limited to monitored/discovered authenticated sessions;
unobserved legacy sessions are not falsely counted as authenticated or online.

## Security Centre and permissions

The existing System administration section links Security Centre and its audit
destination. Tabs provide overview, login history, sessions, security events and
audit logs. The member detail page includes a concise permission-aware section;
an account security page supports staff and advertiser identities too. It offers
recent login/activity, valid sessions, recent security events/actions, filtered
history and eligible bulk revocation without duplicating unrelated finances.

| Capability | Required permission |
| --- | --- |
| Summary access | `accounts.view_security_summary`, or existing audit view |
| Login details | `accounts.view_login_history` |
| Session inventory | `accounts.view_authenticatedsession` |
| Security events | `accounts.view_security_events` |
| Canonical audit history | Existing `audit.view_auditevent` (broad historical access) |
| Full IP addresses | `accounts.view_sensitive_ip` |
| CSV export | Appropriate view permission plus `accounts.export_security_records` |
| Revoke sessions | Session view plus `accounts.revoke_authenticatedsession` and target restriction |

All require an ACTIVE staff account. Super Administrators hold permissions through
existing superuser rules; no new permissions are automatically given to content
staff or other roles. A permitted history viewer can enter the common shell, but
overview counters and records are independently gated. Advertisers and members
cannot access global routes or exports. Every endpoint enforces authorization.
The existing Django audit detail form also withholds full IP fields/filter access
unless the additional IP permission is present.

Non-superuser session managers may revoke only MEMBER-role, non-staff,
non-superuser targets. They cannot revoke administrators or content staff. The
current session is excluded from bulk actions, and direct self-session revocation
is refused; existing deliberate Sign out remains the self-termination path.
Revocation requires an explicit GET review, reason, checked confirmation, POST
and CSRF. Account/monitoring locks, actual Django-row deletion and mandatory
`auth.session.revoked` business audit commit together. Audit/database failure
rolls everything back and the UI reports no saved change. Bulk work is bounded
to 500 references; oversized requests require selected revocation first.

## Device/IP handling and security-event semantics

Device parsing uses a bounded allowlist over at most 512 printable UA characters;
only browser/OS/device labels are stored on session references. Existing canonical
audit UA snapshots remain bounded to 256 characters. No fingerprint, precise
location, geolocation service or new parsing dependency is introduced. Values are
reported, not verified facts. Missing legacy values stay Unknown.

Existing `client_ip()` resolution remains authoritative. Direct peers ignore
forwarded headers. Explicitly configured trusted peers use the configured header
or rightmost trusted-proxy count; untrusted direct-origin peers cannot choose
their address with X-Forwarded-For. Masked display/export uses IPv4 /24 or IPv6 /48
unless full-IP permission is granted. Production must validate the actual NetPoa/
Passenger/Cloudflare topology using the existing deployment runbooks and checks;
do not copy proxy counts blindly or attest origin restriction without enforcing it.

The Security events tab shows existing authentication, authorization, account and
configuration records plus actual FAILURE/DENIED events. Successful events are
Informational; denied/throttled events are Warning; other failure outcomes are
Review. These are investigation aids, not compromise detection. Different IPs or
devices do not create an attack/compromise claim. No new auto-suspension, IP block
or lockout policy is added. A missing/expired anonymous cookie is simply refused
by Django; it is not attributed to a person or converted into an invented alert.

## Audit coverage and integrity

| Area | Canonical coverage reused or completed |
| --- | --- |
| Authentication | `auth.login.*`, `auth.logout`, password change/reset; actual-login/logout receivers replace form/view overlap |
| Revocation | New `auth.session.revoked`, actual actor, target, safe UUID reference, reason and bulk indicator; transactional |
| Account administration | Existing account creation, role/status changes and denials; new transactional direct group/user permission audit |
| Admin password setting | Inherited password operation now wrapped with mandatory `auth.password.changed` in the same transaction |
| Configuration | Existing `config.updated`, denied changes and feature-field audit |
| Membership | Plan creation/version/status, manual payment submit/approval/rejection, subscription activation/lifecycle, complimentary grant and denials |
| Finance | Existing funding/deposit verification, ledger posting/reversal, wallet restriction/reconciliation, withdrawal review/approval/rejection/manual payment/payout records |
| Advertising | Advertiser registration/verification, campaign/creative revision and review, media grants/replacement, publication/pause/resume/end/archive and `reports.exported` |
| Content | Video creation/upload/processing/publication/availability and private media authorization events |
| Support/operations | Staff reply/private note/assignment/status/priority, job failures/retries/configuration, report exports |
| Security exports | Existing registered `audit.exported`; no duplicate event storage |

Audit rows remain append-only through ORM guards, read-only administration and
existing database triggers/runtime permissions. Actor/target snapshots survive
account deletion. No ordinary edit/delete API is introduced. Business mutations
keep existing same-transaction auditing; financial mutations and authorizations
are unchanged. No absolute tamper-proof claim against schema owners or compromised
infrastructure is made. No ordinary page-view audit flood is added.

## Search, exports and performance

Histories have bounded platform-timezone dates (existing maximum 366 days), account
search, role/category/action/actor/target/outcome filters and 25-row pagination.
Session search includes name/identifier, role, derived status and recent activity;
its dates mean first observation. Advanced event filters use progressive disclosure.
Canonical codes and request IDs remain visible alongside readable translated
labels. Historical account role snapshots are used where recorded; old failed
records without the newer role/category metadata are not retroactively invented.

CSV uses the same authorized query, dates and filters, existing export throttle
(20/hour/user), 5,000-row ceiling, fixed date-derived filenames, private/no-store
responses and formula protection including whitespace/newline prefixes. It omits
audit metadata, attempted-identifier hashes, raw UA text, session credentials and
unnecessary secrets. Full IP follows the separate permission. No PDF framework
or new reporting dependency is added.

The model adds user/state/activity and state/expiry indexes. Validity is an indexed
SQL join, not decoding/scanning every Django session on a dashboard request.
Paginated sessions select related accounts; canonical history needs no per-row
account query. The populated test checks a 101-session dataset with at most three
list/count queries. Playback, reward calculations and advertising analytics are
not part of this reporting path. No Redis, worker daemon or WebSocket is required.

## Maintenance, storage and recovery

`python manage.py reconcile_security_sessions --limit 500` bounds expiration,
invalidation/discovery and expired Django-session cleanup; valid limits are
1–5,000. It does not delete monitoring, login or canonical audit history. Quiet
invalidation finalization waits five minutes so current password rotation can
finish; effective eligibility is immediate. Expired session deletion serializes
against guarded session saves and rechecks actual expiry. Existing `clearsessions`
also remains compatible, but the new command supplies bounded operational work.
Use existing host cron/operational tooling; no new schedule is installed locally.

Legacy discovery examines a bounded untracked batch. Anonymous/corrupt untracked
rows may occupy that batch; it is not a claim of a complete one-pass import. Active
legacy users are independently discovered on their next request. Operators should
monitor coverage rather than treat unobserved records as zero users.

Storage grows by roughly one small reference per authenticated browser session,
plus existing bounded audit events. Closed references and historical audit data
are retained; a destructive SEC-01 history retention policy is deferred to owner
approval. Existing audit archival/purge restrictions are unchanged. Back up user,
Django session, monitoring and audit tables together and protect backups as
authentication-sensitive data. Restore a consistent database, then run bounded
reconciliation; never invent prior login/device records. Session backups can
restore still-valid credentials, so session invalidation after incident recovery
is an explicit operational decision.

## Migrations, financial and advertising preservation

New forward migrations are `accounts.0009_security_session_monitoring` and
`accounts.0010_security_session_key_digest`. They add the security epoch,
monitoring references, digest/backfill, indexes, state constraints and
least-privilege permissions. Previously committed migrations are unchanged.
No new database trigger is needed; the expected inventory remains exactly 154.
The isolated migration test round-trips the pre-SEC schema, compares
account/role/session/audit/business snapshots, preserves an actually posted test
ledger receipt and durable advertising activity, verifies legacy-session
discovery, and checks migration backfill. Automated and browser acceptance used
the guarded `test_clipcash` database. A final read-only inspection also found
both SEC-01 migration records in normal local `clipcash`, applied at
2026-12-11 18:40:03. This conflicts with the handoff's earlier inspection that
they were unapplied. No migration or DDL command against `clipcash` was run in
this continuation; the cause and actor for those existing records are unknown.
No rollback was attempted. The same read-only verification confirmed
advertisement delivery is OFF and all 154 expected MariaDB guards are present
with no findings. The discrepancy was unresolved and caused the initial NO-GO
recommendation; the final reconciliation below records the owner's later
authorization and the completed read-only checks.

No financial calculation, membership payment rule, wallet/ledger transaction,
manual payout control, ad eligibility/delivery or analytics service is changed.
No financial feature values or `.env` were changed by this work. Current feature
states and the limit on historical before/after claims are recorded below.
Normal local advertisement delivery remains OFF. No external SMS, email,
payment/payout or Bunny operation was performed by acceptance; browser traffic
was restricted to the local server.

## Verification and evidence

The final focused session/migration suite passed **57 tests**. The account and
audit regression suites passed **630 tests**, with **13 existing skips** and zero
failures/errors. The required full suite completed in **946 seconds**:
**2,404 tests, 2,323 passed, 81 skipped, zero failures/errors**. The prior
baseline was 2,347 tests, 2,266 passed and 81 skipped; SEC-01 added 57 passing
tests without changing the existing skip count. All test suites used the guarded
runner and isolated `test_clipcash`.

`manage.py check` passed; `makemigrations --check --dry-run` reported no changes;
translation compile and verification passed with 4,580 Kiswahili entries; and
`git diff --check` passed. The existing numeric example `0712 345 678` remains a
baseline inventory item.

The final Chromium harness uses real forms, independent contexts, actual login
success/failure and an administrative permission-group mutation. It verifies
selected and bulk revocation, subsequent HTTP refusal, a second session
continuing to work, filters/pagination, CSV, restricted staff and advertiser
refusal, empty/error states, all required widths, both languages and zero
page-wide overflow. **108** page/language/width combinations passed: six pages in
English and Kiswahili at 320, 360, 375, 390, 414, 768, 1024, 1366 and 1920px.
Visual inspection confirmed readable layouts at 390px and 1366px; 24 screenshots
are saved beside `browser-results.json`. The run recorded six actual successful
and 28 failed login events, exercised two simultaneous sessions for one account,
and proved revocation refused the selected session while the other remained
authorized. No financial, verified-watch or advertising analytics rows changed.
The documented baseline issue is the duplicate `.app-nav__link` selector in
`static/css/layouts/member.css`; the project-wide CSS verifier limitation remains.
That unrelated file was not changed, no CSS checks were weakened, and the actual
Chromium viewport checks above passed without page-wide horizontal overflow.

Representative captures:

- [English administrator desktop](sec01-evidence/security-overview-en-1366.png)
- [English administrator mobile](sec01-evidence/security-overview-en-390.png)
- [English session inventory mobile](sec01-evidence/security-sessions-en-390.png)
- [English audit history desktop](sec01-evidence/security-audit-en-1366.png)
- [Kiswahili account activity mobile](sec01-evidence/security-account-sw-390.png)

## Final database reconciliation (2026-12-11)

### Migration provenance and disposition

The verified connection is local MariaDB at `127.0.0.1`, database `clipcash`;
the configured isolated test database is `test_clipcash`. The database session
timezone was `+00:00`. `django_migrations.applied` records:

| Migration | Recorded application time (UTC) |
| --- | --- |
| `accounts.0009_security_session_monitoring` | `2026-12-11 18:40:03.085222` |
| `accounts.0010_security_session_key_digest` | `2026-12-11 18:40:03.503430` |

Migration dependencies are satisfied: accounts `0001` through `0010` and the
required session migrations are applied. `migrate --plan` reported no pending
operations across the project.

The local `logs/sec01_apply_local.py` is a guarded migration utility, not proof it
was executed; no saved output from it was found. Its current plan assertion
allows only `accounts.0009` to be pending. Scoped searches of SEC-01 logs,
PowerShell history and available Copilot session history found no reliable
execution record or actor for the two migration rows. No repo-specific migration
command appeared in PowerShell history. **The cause and actor remain unknown**;
the migration timestamps do not identify either. The earlier NO-GO finding is
preserved above as historical evidence. The owner has now explicitly authorized
retaining these valid migrations. This reconciliation issued no migration, DDL,
rollback, permission change or migration-record edit.

### Schema and security-reference integrity

The live schema matches the two migration definitions: `accounts_user.security_epoch`
is a non-null native UUID; `accounts_authenticatedsession` has the declared
monitoring fields and foreign keys; both named activity/expiry indexes and the
`sec_state_valid` and `sec_closed_recorded` constraints exist. `session_id` and
`session_key_digest` are unique. The digest column is nullable `varchar(64)` as
declared by `0010`.

Read-only data checks found 9 users with valid UUID security epochs and 2
monitoring references with valid credential/account UUIDs, allowed states,
consistent closure fields and matching account snapshots. Both digests are
present and well-formed; the one reference still linked to a Django session has
a digest matching the database SHA-256 of that session key. There are no orphan
user/session references or digest mismatches. The required `view_authenticatedsession`
and six SEC-01 permissions are present.

### Current application-data integrity

These are current-state checks, not a before/after preservation claim:

| Area | Read-only result |
| --- | --- |
| Accounts | 9 accounts; no role/flag or status/active inconsistencies |
| Memberships | 4 plans, 4 plan versions, 1 subscription; no invalid periods, foreign-key/plan mismatches or overlapping active/suspended periods |
| Advertising | 1 organization, 11 campaigns, 0 advertisements; the application checks report no delivery-enabled switch |
| Durable advertising analytics | 0 performance rows and 0 source events; projection comparison has no mismatches, but is vacuous for the empty tables |
| Wallets | 1 wallet; the existing reconciliation logic was evaluated with its write-capable discrepancy recorder replaced by an in-memory collector; no findings |
| Ledger | 17 accounts, 0 journal entries and 0 journal lines; 0 account-balance projection mismatches. Entry balancing is vacuous because there are no entries |

The exact 154-guard inventory was verified read-only: 154 expected and no
`guard_findings`. Current `SiteConfiguration` values are registration,
memberships, videos and advertiser features ON; advertisement delivery OFF.
Current effective financial feature states (real-money rewards, live payments,
manual membership payments, withdrawals, withdrawal settlement, referral
rewards and referral settlement) are all OFF.

No persisted output from the local apply utility's proposed before/after snapshot
was available. Therefore these results verify current integrity only; they do
not prove historical row-count or feature-value preservation. The migrations
themselves only add the account security epoch, monitoring table and digest.
No `.env` values were read or changed.

### Final checks, scope and recommendation

`manage.py check` passed; `showmigrations accounts` showed all migrations
applied; `migrate --plan` showed no operations; `makemigrations --check --dry-run`
reported no changes; and `git diff --check` passed with a non-fatal
CRLF-to-LF notice for the Kiswahili PO file. No full-suite rerun was needed
because application code was unchanged.

The complete final SEC-01 changed-file inventory remains in the section below.
This reconciliation changed only this report; no source code, configuration,
database or evidence files were changed. Protected `docs/owner-guide/` and
`static/videos/` remain untouched.

**Final recommendation: GO for a local commit**, subject to separate explicit
local-commit approval. The migration actor remains unknown, but the owner
authorized retaining the existing records after these checks. This is not
deployment approval.

## Deployment and remaining decisions

The normal local database is `clipcash`; its SEC-01 migration records are present
and were authorized for retention after reconciliation. This local authorization
is not NetPoa migration or deployment approval. Future NetPoa deployment needs a verified database backup, the existing
migration account and normal runtime access to the new table through the
established deployment process; no local grants are changed. Apply reviewed
migrations before restarting application workers that reference the new user
field/backend.
Deploy Python, templates, CSS and compiled translations together; run migrate,
Django checks, canonical i18n verification and collectstatic with the host Python.
Keep the database session engine subclass, existing secure cookies, shared
production throttling and actual trusted-proxy configuration. Use bounded
maintenance through existing operational tooling. Do not enable ad delivery as a
deployment side effect. Hosted deployment remains separately authorized work.

Remaining owner decisions: explicit approval for the local commit; any
destructive monitoring-history retention; staff permission assignments;
infrastructure-level incident response/backup invalidation; and real
host/browser/proxy acceptance. The migration actor remains unknown. This phase
is not a claim of protection from every attack or whole-platform production
readiness.

## Exact SEC-01 changed-file inventory

The pre-existing untracked `docs/owner-guide/` and `static/videos/` are preserved
and excluded from the SEC-01 inventory.

- `apps/accounts/admin.py`
- `apps/accounts/apps.py`
- `apps/accounts/forms.py`
- `apps/accounts/management/commands/reconcile_security_sessions.py`
- `apps/accounts/migrations/0009_security_session_monitoring.py`
- `apps/accounts/migrations/0010_security_session_key_digest.py`
- `apps/accounts/models.py`
- `apps/accounts/security_middleware.py`
- `apps/accounts/session_backend.py`
- `apps/accounts/session_security.py`
- `apps/accounts/tests/test_sec01_migration.py`
- `apps/accounts/tests/test_session_security.py`
- `apps/accounts/views.py`
- `apps/core/tests/test_navigation_shell.py`
- `apps/administration/labels.py`
- `apps/administration/navigation.py`
- `apps/administration/security.py`
- `apps/administration/security_labels.py`
- `apps/administration/templatetags/console_labels.py`
- `apps/administration/urls.py`
- `apps/administration/views.py`
- `apps/audit/admin.py`
- `apps/audit/events.py`
- `apps/audit/middleware.py`
- `config/settings.py`
- `docs/implementation/sec01-evidence/browser-results.json`
- `docs/implementation/sec01-evidence/security-account-en-1366.png`
- `docs/implementation/sec01-evidence/security-account-en-390.png`
- `docs/implementation/sec01-evidence/security-account-sw-1366.png`
- `docs/implementation/sec01-evidence/security-account-sw-390.png`
- `docs/implementation/sec01-evidence/security-audit-en-1366.png`
- `docs/implementation/sec01-evidence/security-audit-en-390.png`
- `docs/implementation/sec01-evidence/security-audit-sw-1366.png`
- `docs/implementation/sec01-evidence/security-audit-sw-390.png`
- `docs/implementation/sec01-evidence/security-events-en-1366.png`
- `docs/implementation/sec01-evidence/security-events-en-390.png`
- `docs/implementation/sec01-evidence/security-events-sw-1366.png`
- `docs/implementation/sec01-evidence/security-events-sw-390.png`
- `docs/implementation/sec01-evidence/security-logins-en-1366.png`
- `docs/implementation/sec01-evidence/security-logins-en-390.png`
- `docs/implementation/sec01-evidence/security-logins-sw-1366.png`
- `docs/implementation/sec01-evidence/security-logins-sw-390.png`
- `docs/implementation/sec01-evidence/security-overview-en-1366.png`
- `docs/implementation/sec01-evidence/security-overview-en-390.png`
- `docs/implementation/sec01-evidence/security-overview-sw-1366.png`
- `docs/implementation/sec01-evidence/security-overview-sw-390.png`
- `docs/implementation/sec01-evidence/security-sessions-en-1366.png`
- `docs/implementation/sec01-evidence/security-sessions-en-390.png`
- `docs/implementation/sec01-evidence/security-sessions-sw-1366.png`
- `docs/implementation/sec01-evidence/security-sessions-sw-390.png`
- `docs/implementation/sec_01_security_monitoring.md`
- `locale/sw/LC_MESSAGES/django.mo`
- `locale/sw/LC_MESSAGES/django.po`
- `scripts/verify_sec01_browser.py`
- `static/css/pages/administration/security.css`
- `templates/administration/members/detail.html`
- `templates/administration/security/account_activity.html`
- `templates/administration/security/centre.html`
- `templates/administration/security/revoke.html`

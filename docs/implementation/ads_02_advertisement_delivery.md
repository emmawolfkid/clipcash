# ADS-02 — advertisement delivery

Implemented and verified locally. Awaiting explicit owner approval; no commit or deployment has been performed.

## Repository and authorization

Repository: `C:\Users\emman.DESKTOP-CKBHESK\Documents\ClipCash`.
Branch: `feature/responsive-ui-simplification`. Starting HEAD: `b985373`,
`feat(advertising): implement picture and video advertisement management`.
ADS-01 and UX-R05 were committed before this work. Initially only
`docs/owner-guide/` and `static/videos/` were untracked; both are preserved.
No commit, push, merge, deployment, hosted database operation, or NZOTA access.

## Reused architecture

ADS-01 organizations, staff-managed clients without accounts, campaigns,
independent review, creative revisions, grants, private normalized image storage,
approved video assets, campaign eligibility and financial gates remain the
management authority. There is no second management application or video host.
The member library template retains its existing layout. Existing local Range
streaming is factored into an authorization-independent helper, called only
after either ordinary signed playback authorization or an advertisement lease
has been checked. Bunny playback uses the existing provider signer.

## Feature control

`SiteConfiguration.advertisement_delivery_enabled` defaults to false. The
registry key is `advertisement_delivery`. The existing configuration form,
Super Administrator authorization, version lock and `config.updated`
audit path manage it. No financial switch is changed. Delivery requests read
the current database configuration, so an operator's disable does not wait for
the ordinary configuration cache. Membership, video and advertiser features
must also be enabled. Ordinary playback and sponsored reward sessions work
without an advertising region while delivery is disabled.

Delivery is enabled only inside isolated `test_clipcash` acceptance fixtures.
It has not been enabled on the normal local application database.

## Delivery and selection contract

`creatives.delivery_eligibility()` retains publication, exact revision,
advertiser, parent campaign, media, grants, schedule and applicable funding
checks. It adds delivery availability, current member access to the original
library video, campaign audience and applicable sponsored-campaign membership
restrictions. Promotional campaigns require no unrelated viewing reward.
Video ads require a known duration of 1–300 seconds; this bounds interruption
and authorization lifetime. Media readiness is checked again before bytes or
provider playback authorization are issued.

`delivery.bootstrap`, `delivery.select`, `delivery.event` and the private media
endpoint are separate from management previews. Selection is server controlled:
lower priority first, then never-selected/least-recently-selected, then UUID.
One database mutex per placement provides shared rotation across processes.
Indexed candidates are filtered by publication, approval, schedules, parent
eligibility, membership audience, media state, grants and session frequency.
A maximum of 20 metadata candidates receive final live validation per request;
an unusable batch produces no ad rather than an unbounded scan.

Member, session, placement, campaign and creative locks serialize selection.
Campaign-before-creative order agrees with management. A database unique
constraint allows only one timed lease per original video/placement/context.
Concurrent refreshes and tabs reuse that lease. A failed, completed, skipped or
expired timed lease is never replaced in that context. Banners use increasing
server slots; duplicate requests return the current slot until its duration
has elapsed and its exact cursor is supplied.

A viewing session lasts two hours from first Start video, bound to the signed-in
member and an HMAC of the actual Django browser session key. It spans original
library videos and tabs in that authenticated browser; it is not local storage.
Each selected creative reserves one configured frequency unit, including a
failed selection, conservatively preventing repeated selection abuse. Reused
leases reserve none. Exhausted high-priority ads give way to the next eligible
priority. Limits: 8 newly created sessions/member/hour, 32 video contexts/session,
120 selected leases/session, 120 mutation requests/session/minute, 100 ordered
events/lease and 2 KB JSON payloads. No eligible candidate means ordinary video
continues and the banner region stays hidden.

Existing configuration defaults remain: picture duration 10 seconds (bounded
3–60), priority 100 (0–1000, lower first), rotation enabled, frequency 3 per
creative/session (1–10), and no skip unless explicitly configured. Video skip
thresholds remain 5–60 seconds and must be shorter than the media. Mid-roll
thresholds remain configurable from 30–7200 seconds, additionally constrained
by the original video's usable duration at delivery.

## Authorization and private media

Signed context and event authorization binds the member, browser session and
database lease. Each lease additionally fixes the creative, approved revision,
placement, original context and expiry. JSON carries signed authorization;
application media URLs contain only opaque UUIDs, never signed query tokens.
Media access requires the actual authenticated browser session, a nonterminal,
unexpired lease and fresh eligibility. Cross-user/browser reuse, draft access,
paused/expired creatives, revoked grants and loss of original access are denied.
Responses are private/no-store, nosniff and no-referrer. State mutations retain
Django CSRF protection. Media URLs disclose neither paths nor credentials.

Bunny signing returns the existing provider's short-lived private embed URL
only to an authorized member. It is a provider bearer URL until expiry; the app
cannot revoke previously downloaded/buffered bytes or an already issued provider
token. Application events contain no URL or token. Operational failures log
fixed messages and, where applicable, an opaque delivery ID.

## Player behavior

A user presses Start video. Pre-roll selection completes before original
playback starts. Pictures display the approved normalized image with advertiser,
title, description, deliberate CTA and visible-time countdown. Hidden pages
do not advance picture display time. Images retain their aspect ratio.

Video ads use native video or the supported Bunny Player.js message protocol.
Messages must match both the allowlisted provider origin and the exact iframe
window; no cross-origin DOM access is attempted. Native/supported events drive
play, pause, position and ended. The iframe controls remain provider-owned;
client playback controls cannot provide tamper-proof attention enforcement.
Unsupported/missing events cause bounded failure recovery, never simulated
completion. Reference: [Bunny Player.js documentation](https://docs.bunny.net/stream/playback-api)
and [official embedding documentation](https://github.com/BunnyWay/documentation/blob/main/stream/embedding.mdx).

At most one mid-roll can be selected per original context. The server compares
configured timing with original media position; no page timer triggers it.
Seeking forward across a threshold makes it due while sufficient original
duration remains. Seeking backward does not replay a consumed slot. The same
original player remains mounted and its source is never replaced, preserving
position across interruptions. Refresh can restore the latest server-held
original position hint; it does not create verified progress. Post-roll starts
after native/supported ended and leaves the original ended state intact.

Skip is offered only when configured for video and actual incremental playback
has reached its threshold. Pause, hidden-page time, buffering and large position
jumps do not add to that counter. The server also rejects an instant claimed
skip or completion. These bounds are coordination safeguards, not independent
proof of human attention. An autoplay rejection exposes an explicit playback
button. Missing media, selection errors and stalled/unsupported players recover
into the original video with bounded request/load/stall/total timeouts.

The designated sponsored banner is below the original player; it covers no
controls or financial information. It rotates through the same selection
service using configured visible duration, priority and frequency. Hidden pages
suspend rotation. No animation, popup or automatic navigation is introduced.
CTA links require a click and use `noopener noreferrer nofollow sponsored`.

## Financial and verified-viewing isolation

Ordinary library playback already explicitly awards no viewing reward.
Ads run only there. The separate sponsored player (`#watch-panel`), its script,
heartbeats, timeout, finish, campaign reserves and verified viewing services
remain untouched. No ad event can be routed to ordinary verified progress by
this integration. Client original-ended/position hints coordinate advertising
only and never authorize a reward. No ledger entry, wallet credit, campaign
deduction, billing obligation or verified viewing session is created by an ad.
Applicable existing funding gates still constrain campaign eligibility.

## Management and ADS-03 integration

Existing advertisement list/detail/forms show the switch state and current
delivery eligibility/reason alongside publication, schedule and readiness.
They do not invent impressions, revenue or performance reports. Existing
review, publication, pause/resume, configuration audits and organization
isolation remain unchanged.

The `delivery.delivery_event` signal fires after commit with `delivery_id`,
`advertisement_id`, `revision`, `placement`, `sequence`, and `event` only.
Events: `selected`, `presented`, `started`, `progress`, `completed`, `skipped`,
`click`, `failed`. Selection is not an impression. Duplicate sequences do not
emit twice. Refreshed presentation/start acknowledgements do not emit another
presentation/start. ADS-03 must independently define validated impressions,
deduplication, reporting and retention; client events are not verified attention.
`send_robust` isolates analytics receiver failures from playback. Coordination
rows retain latest state, not a fabricated complete analytics event log.

## Migrations and hosting

Forward migrations add the default-off switch, creative rotation timestamp,
session/context/lease/placement mutex tables, unique timed slots, valid placement
and state checks, expiry checks and selection/maintenance indexes. Existing
applied migrations are unchanged. The ADS-01 migration test now restores the
latest graph in cleanup; its original preservation assertions remain intact.
The exact 154 existing MariaDB trigger inventory is retained.

New models are `AdvertisementSession`, `AdvertisementContext`,
`AdvertisementDelivery` and `AdvertisementRotation`. `Advertisement` adds only
operational `last_selected_at`; its reviewed configuration and lifecycle remain
the ADS-01 authority. Migrations are core `0005`, advertising `0009` and
advertising `0010` (full paths below). Database constraints cover session and
lease expiry, one context per session/original video, valid lease states and
placements, one timed slot per placement/context, and unique banner slots.

No Redis, Celery, WebSockets, frontend framework or production FFmpeg dependency
is introduced. NetPoa deployment requires backup, forward migrations through
the existing migration login, ordinary runtime access to the new tables,
existing private media roots and existing static collection. Keep the delivery
switch off until separately authorized. Existing Bunny credentials and signed
playback configuration remain in their current settings; no new secrets.
Use `purge_advertisement_sessions --limit 500` in existing scheduled maintenance
to remove batches expired over 30 days ago. It touches no financial records.
ADS-03 must arrange durable analytics ingestion before relying on lease cleanup.

## Acceptance results

| Verification | Total | Passed | Skipped | Failures | Errors |
| --- | ---: | ---: | ---: | ---: | ---: |
| Focused advertising, playback, viewing, membership, financial, administration, permission, configuration and guard regressions | 1,252 | 1,214 | 38 | 0 | 0 |
| Full Django suite | 2,300 | 2,219 | 81 | 0 | 0 |

The full suite ran with `.\venv\Scripts\python.exe manage.py test --noinput --verbosity 1`.
Skipped tests are excluded from passed totals. The new migration-preservation,
MariaDB concurrent selection/frequency, audience, media revocation, reward
isolation and exact 154-trigger inventory assertions passed. No existing
assertion was weakened. The explicit feature-default expectation was extended
with the new false-by-default delivery flag.

Django system checks pass; `makemigrations --check --dry-run` reports no changes.
The canonical translation compile and verification both pass with 4,324
Kiswahili entries. `git diff --check` passes. The new stylesheet has 17 unique
selector/condition pairs, no repeated properties, and a verified template
reference. The supplemental global CSS verifier still encounters the existing
`.app-nav__link` duplicate in `static/css/layouts/member.css` (lines 103/187);
that verifier and unrelated baseline styles were not changed.

The final Chromium run passed the complete management/member workflow,
back-navigation recovery and failure handling. Its temporary server was stopped
and port 8782 was confirmed closed. No external uploads, SMS, email, payments,
payouts or advertising expenditure occurred.

Local verification logs: `logs/ads02-regression.log`, `logs/ads02-full.log`,
`logs/ads02-browser-final.log` and `logs/ads02-local-migrations.log`.

## Browser evidence

`scripts/verify_ads02_browser.py` asserts the actual database is `test_clipcash`,
blocks external provider operations, uses isolated media roots, and stops its
temporary server in `finally`. The final run passed. English video and sponsored
banner layouts were checked at 320, 360, 375, 390, 414, 768, 1024, 1366 and 1920
pixels, with actual local video movement, usable controls and no page overflow.
Kiswahili member controls were checked at 390 pixels. Desktop and mobile layouts
were also visually inspected; responsive acceptance was not based on overflow
alone. The administrator created and independently reviewed/published both
picture and video creatives through the actual UI. Pause/resume restored member
availability. Missing media/network failure recovered to the original player.

Local browser fixtures use actual existing WebM sample bytes, remuxed to be
seekable and streamed through the existing local authorized/Range code path.
WebM is used only in the isolated fixture; this is not a production extension
of accepted upload formats. No production FFmpeg dependency is introduced.
The mocked Bunny-origin iframe runs actual native sample playback and supported
protocol messages. It validates this application's adapter, not live Bunny
availability or provider controls. No live upload/provider operation occurred.

Representative screenshots:

- [Picture pre-roll, desktop](ads02-evidence/picture-preroll-1366.png)
- [Picture pre-roll, mobile](ads02-evidence/picture-preroll-390.png)
- [Video advertisement, desktop](ads02-evidence/video-preroll-1366.png)
- [Video advertisement, mobile](ads02-evidence/video-preroll-390.png)
- [Kiswahili advertisement, mobile](ads02-evidence/video-preroll-sw-390.png)
- [Sponsored banner, desktop](ads02-evidence/sponsored-banner-1366.png)
- [Sponsored banner, mobile](ads02-evidence/sponsored-banner-390.png)
- [Administration, desktop](ads02-evidence/administration-advertisements-1366.png)
- [Administration, mobile](ads02-evidence/administration-advertisements-390.png)
- [Browser assertions](ads02-evidence/browser-results.json)

Expected request overhead is one bootstrap on Start video, one selection per
timed placement, bounded mid-roll checks at ten-second original-position
intervals, banner selection at configured rotation intervals, and ordered
presentation/start/terminal events. Video progress hints are sent at twelve-second
intervals. No new original viewing/reward heartbeat is introduced. Selection
query growth was tested with one versus six eligible creatives; it stays bounded
rather than querying all eligible campaigns individually.

Acceptance found and corrected native buffering/seek state handling, so a
`playing` event restores playback state and native end/seek positions are kept
current. Hidden-tab transitions reset the visible picture timer. Test harness
polling respects the existing CSP, and local fixtures respect immutable provider
IDs. Final successful runs supersede those corrected intermediate failures.

## Local migration verification

The guarded local migration operation verified database `clipcash` on a local
host and refused any pending migration outside the three ADS-02 migrations.
Advertising 0009/0010 and core 0005 applied successfully. Before/after row counts
and hashes matched for organizations, campaigns, advertisements, videos,
configuration and journal entries. The normal local database contained one
advertiser, 11 campaigns, seven videos, one configuration row, no advertisements
and no journal entries. Representative existing advertisement preservation was
also proved in the isolated migration test. All 154 expected guards remain
installed. The new delivery switch remains OFF. No database privileges, .env,
financial feature values or hosted data were changed.

## Remaining limitations and recommendation

GO for an owner-approved local commit of ADS-02. No commit, push, merge or
deployment was performed. Both pre-existing untracked directories remain intact.
Automatic advertisement delivery is still OFF on the normal application database
and has not been enabled in production.

ADS-03 analytics/reporting and end-to-end advertising acceptance remain pending.
Coordination events are not verified human attention or billable impressions;
the post-commit signal is not a durable analytics outbox. No automatic advertiser
billing or reward accounting was introduced. The advertising system is not
claimed fully complete before ADS-03 acceptance.

Live Bunny service availability, real provider controls and real external uploads
were not exercised. The iframe test used an explicit provider-origin mock with
actual native sample playback. Provider controls remain provider-owned and
cannot be represented as tamper-proof. Already buffered/downloaded media and
issued provider tokens cannot be retroactively revoked. Chromium desktop/mobile
viewport testing does not claim physical-device Safari/iOS acceptance.

A bounded selection scan may return no ad when its first 20 metadata candidates
fail live media/configuration checks; it never scans every campaign without a
bound. Authorized management shows readiness/reasons so these records can be
corrected. The existing global CSS duplicate is documented separately above.

## Exact changed-file inventory

Preserved pre-existing untracked owner-guide and video directories are excluded.

- `apps/administration/admin.py`
- `apps/advertising/creative_views.py`
- `apps/advertising/creatives.py`
- `apps/advertising/delivery.py`
- `apps/advertising/delivery_views.py`
- `apps/advertising/management/commands/purge_advertisement_sessions.py`
- `apps/advertising/migrations/0009_advertisementrotation_advertisement_last_selected_at_and_more.py`
- `apps/advertising/migrations/0010_advertisement_ad_rotation_order_idx_and_more.py`
- `apps/advertising/models.py`
- `apps/advertising/tests/test_ads01_migrations.py`
- `apps/advertising/tests/test_ads02_migrations.py`
- `apps/advertising/tests/test_delivery.py`
- `apps/advertising/urls.py`
- `apps/core/features.py`
- `apps/core/migrations/0005_siteconfiguration_advertisement_delivery_enabled.py`
- `apps/core/models.py`
- `apps/core/services.py`
- `apps/core/tests/test_features.py`
- `apps/videos/media.py`
- `apps/videos/views.py`
- `docs/implementation/ads_02_advertisement_delivery.md`
- `docs/implementation/ads02-evidence/administration-advertisements-1366.png`
- `docs/implementation/ads02-evidence/administration-advertisements-390.png`
- `docs/implementation/ads02-evidence/browser-results.json`
- `docs/implementation/ads02-evidence/picture-preroll-1366.png`
- `docs/implementation/ads02-evidence/picture-preroll-390.png`
- `docs/implementation/ads02-evidence/sponsored-banner-1366.png`
- `docs/implementation/ads02-evidence/sponsored-banner-390.png`
- `docs/implementation/ads02-evidence/video-preroll-1366.png`
- `docs/implementation/ads02-evidence/video-preroll-390.png`
- `docs/implementation/ads02-evidence/video-preroll-sw-390.png`
- `locale/sw/LC_MESSAGES/django.mo`
- `locale/sw/LC_MESSAGES/django.po`
- `scripts/verify_ads02_browser.py`
- `static/css/components/advertisement-player.css`
- `static/js/advertisement-player.js`
- `templates/advertising/ads/delivery_status.html`
- `templates/advertising/ads/detail.html`
- `templates/advertising/ads/form.html`
- `templates/advertising/ads/list.html`
- `templates/advertising/delivery_player.html`
- `templates/videos/detail.html`

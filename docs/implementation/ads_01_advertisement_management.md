# ADS-01 — Advertisement management and configuration

## Scope and repository

Implemented only in `C:\Users\emman.DESKTOP-CKBHESK\Documents\ClipCash`, on
`feature/responsive-ui-simplification`, starting at `389b914` (UX-R05 advertiser
management and financial disclosures), following `37f2f7c`.
UX-R05 was committed and the only initial untracked paths were
`docs/owner-guide/` and `static/videos/`. Both were preserved.
No commit, push, merge, deployment, hosted migration, financial switch change,
database permission change or NZOTA access was performed.

## Reused foundation

The existing Organization, membership, staff-managed client registration,
legal-identity protections, video grants, Campaign review/scheduling and tenant
permissions remain the owners of their existing responsibilities. Existing
Bunny upload, processing, synchronization, publication and signed playback
services remain the only video media implementation. Existing audit events,
CSRF protection, console shell, advertiser workspace, verified viewing and
funding/reward/ledger services are retained.

## Architecture and persistence

`Advertisement` belongs to one existing campaign. The advertiser is derived
from that campaign, preventing inconsistent advertiser/campaign assignments.
A campaign can have multiple advertisements; each advertisement has exactly
one placement. Separate creatives can be reviewed for different placements.
There is no automatic conversion of existing sponsored campaigns into ads.

Campaigns own advertiser, overall dates, audience, campaign review and existing
reward/funding terms. Advertisements own name/title/description, picture or
authorized video media, placement, narrower dates, destination/CTA and bounded
presentation settings. Advertisement dates cannot extend the parent schedule.
An expired or ineligible parent prevents publication/resumption and future
delivery eligibility, even if the stored advertisement status is Published.

The new `PROMOTIONAL` campaign kind supports advertising without an unrelated
sponsored video or simulated reward amounts. It stores no campaign video and
zero viewing-reward planning amounts. Existing `VIDEO_VIEW` campaigns retain
their video and positive whole-TZS planning constraints. Promotional campaigns
are refused by the existing sponsored verified-viewing eligibility boundary.

New forward migrations:

- `videos/0004_video_advertisement_only`: default False preserves existing media.
- `advertising/0005_advertisement_and_more`: creative model, campaign kind and
  nullable campaign video, with updated campaign/media/approval/date constraints.
- `advertising/0006_alter_advertisement_approved_revision_and_more`: optional
  review fields validate correctly before review.
- `advertising/0007_advertisement_guards`: MariaDB and PostgreSQL lifecycle,
  immutable ownership, frozen reviewed configuration, independent reviewer and
  no-delete guards.
- `advertising/0008_advertisement_adv_creative_names_and_more`: required names,
  required submitted/approved media and campaign-kind/video consistency.

The creative delivery index covers publication status, placement and dates.
Foreign keys protect campaigns, media and actor records. No applied baseline
migration was rewritten. Schema tests exercise forward migration with an
existing approved advertiser, active sponsored campaign and published video.
Rollback after creating promotional campaigns requires an explicit data
conversion plan; the nullable video cannot safely be made required again.

## Lifecycle and authorization

`DRAFT → SUBMITTED → APPROVED → PUBLISHED ⇄ PAUSED → ENDED → ARCHIVED`.
Submitted ads can be rejected with a reason; rejected ads can be edited back
to draft or archived. Submitted, approved and paused ads can be reopened;
reopening increments the revision and removes approval. Unfinished states can
be ended. Ended/archived ads cannot be resumed. Ending and archiving require
explicit confirmation in the interface.

Configuration is editable only in Draft or Changes requested. Changes increase
the revision and clear approval. Review/publication actions accept the exact
revision and status displayed to the actor. Services lock the campaign before
the advertisement and recheck the actual owning organization under the lock.
Conflicting transitions cannot both use the same observed state.

Editors reuse `advertising.manage_campaigns` or active organization membership.
Review, publication and resumption require `advertising.review_campaigns`.
The creator and last configuring actor cannot approve/reject their own revision;
this also applies to super administrators. The database independently prohibits
approvals identifying the creator or last editor as reviewer. Staff moderation
uses the existing campaign review permission. Advertisers cannot approve or
publish. Staff-managed clients need no login or membership account.

Every lookup and private-media request uses authorized querysets. Advertisers
see only their organizations' records; foreign UUIDs return 404. Staff console
access requires the applicable staff permission. Advertiser surfaces also
respect the advertisers feature flag. State changes use POST and CSRF.
Playback preview reloads the authorized persisted record before selecting its
media; caller-modified model relationships cannot obtain another organization's
signed video preview.

## Picture media

Pillow decodes actual JPEG, PNG or WebP content, regardless of the supplied
filename or MIME type. Limits are 5 MiB incoming data, 64–4096 pixels per side,
12 megapixels and a single frame. Malformed images, decompression bombs,
animation, SVG, HTML and executable content are rejected.

Accepted pixels are orientation-corrected and copied into a fresh RGB image,
then encoded as JPEG. Original EXIF, text chunks, profiles and appended bytes
are not retained. UUID-generated filenames contain no client path information.
Pictures are stored under `DJANGO_ADVERTISEMENT_PRIVATE_ROOT`, defaulting to
`<repository>/private_ads`, outside public media/static storage. Authorized
FileResponse previews use private/no-store caching, nosniff and a restrictive
image response CSP. No storage URL or filesystem path is rendered.
New private directories/files request POSIX modes 0700/0600 rather than public
media defaults; HTTP authorization remains mandatory on every supported host.

Replacement commits the new reference before deleting the old file, and
cleanup rechecks all advertisement references. Shared referenced images are
preserved. Invalid replacements preserve the original media. The optional
`cleanup_advertisement_media` command lists normalized orphan images older than
24 hours; `--delete` removes only old, generated-name, still-unreferenced images.
It provides cleanup for process interruptions or an enclosing transaction rollback.

## Video integration

The advertisement form offers existing authorized assets with processing and
publication labels. Its Upload a promotional video link enters the existing
video form with the advertiser context. Staff must also hold video-management
and video-grant permissions. The new video is created as advertisement-only and
authorized for that organization in the same database transaction. Upload,
processing and publication then use the existing video detail workflow.

Advertisement-only videos are excluded from the ordinary library and member
playback authorization. Existing local signed streaming additionally permits
authorized advertisement previews, with tenant and current grant checks.
Video ad submission/approval/publication requires authorized, published, ready
media; Bunny media must also have synchronization confirmation. Replacement
requires reopening and a new independent review. The provider is never called
inside the creative transaction. Credentials and provider IDs are not new
advertisement form fields.

## Configuration defaults

| Setting | Default / bounds | Reason |
| --- | --- | --- |
| New creative | Picture / sponsored banner | Simple initial picture workflow |
| Picture duration | 10 seconds; 3–60 | Readable but bounded timed/rotation configuration |
| Priority | 100; 0–1000 | Neutral default; ADS-02 orders lower values first |
| Rotation | Enabled | Allows future rotation selection; disabled banners fail rotation eligibility |
| Frequency | 3; 1–10 per member session | Conservative configured limit for ADS-02 enforcement |
| Skip | Disabled; optional 5–60 seconds | Video only; must be shorter than known video duration |
| Mid-roll | Empty; required 30–7200 seconds for mid-roll | Avoid meaningless timing on other placements |
| Dates | Parent schedule; narrower dates allowed | UTC-aware storage and existing platform-timezone forms |
| CTA / URL | Empty | Optional; both must be provided together |
| Publication | Draft | No unrestricted status form field |

Pictures support pre-, mid- and post-roll and sponsored banners. Videos support
pre-, mid- and post-roll. Banner/video and picture/skip combinations are refused
on the server. The form progressively discloses relevant media controls and
advanced settings. Dates imported with seconds round the initial start upward
to the next minute so the existing minute-based form cannot predate its parent.

Destination validation permits only HTTP/HTTPS, rejects embedded credentials
and control characters, and makes no network request. External CTA anchors use
`noopener noreferrer nofollow sponsored`; no redirect endpoint, advertiser HTML,
JavaScript or tracking script was added.

## Administration and advertiser workflows

Register a client advertiser → independent advertiser verification → create a
promotional campaign → submit and independently approve the campaign → create
an advertisement → upload/select media → configure → save draft → preview →
submit → independent review → publish. Pause, staff resume, reopen for changes,
end and archive are explicit operations. Existing sponsored campaign workflows
remain available alongside promotional campaigns.

The existing Advertising navigation has one Advertisements entry. Lists support
name/advertiser/campaign search, media type, publication state and schedule
filters, pagination and current media readiness. Advertiser and campaign pages
link to advertisements; campaign pages list their associated advertisements.
Advertiser workspace navigation includes the same own-organization management
surface. Approved legal identity protections are unchanged.

Picture preview shows the actual normalized image, title, description and safe
CTA. Video preview uses the authorized provider player. Banner and timed
previews are labelled separately. Configuration and real actor lifecycle
history appear alongside the preview. Publication is explicitly distinguished
from member delivery, and unavailable tracking is stated without invented metrics.

## Financial and audit boundary

No impression/click billing, expenditure, reward credits, wallets, ledger
entries, viewing sessions or payout operations were introduced. Promotional
campaigns promise no viewing reward. Sponsored campaigns preserve their parent
video eligibility and, when real-money rewards are enabled, verified funding
requirements. Existing reservation, verified viewing, membership and payout
controls remain responsible for their original workflows.

Previews call provider playback directly without the ordinary playback signal
or watch-session creation. Tests check that previews do not create watch
sessions or financial entries. No financial feature-switch values were changed.

Audit category ADVERTISING records `advertisement.created`, `.updated`,
`.media_replaced`, `.submit`, `.approve`, `.reject`, `.publish`, `.pause`,
`.resume`, `.end`, `.archive` and `.reopen`, with the actual actor, target,
observed status and revision. Signed playback URLs, tokens, credentials and
uploaded metadata are excluded from audit data.

## ADS-02 integration contract and limits

`apps.advertising.creatives.delivery_eligibility(item, placement=..., now=...)`
returns a server-side `DeliveryDecision`. It checks the feature, exact approved
revision/publication status, placement, banner rotation flag, creative and
campaign schedules, campaign status, advertiser approval, current parent/video
eligibility, media readiness and applicable funding. Even valid Published ads
return `eligible=False, reason='delivery_not_enabled'` in ADS-01.

ADS-02 must load current records server-side, select by placement and ascending
priority with deterministic rotation, enforce session/member frequency and
campaign audience/membership checks, and recheck eligibility at delivery time.
It must implement timed presentation, skip and mid-roll playback without using
management preview as delivery. ADS-03 owns advertisement impressions, clicks,
playback events and reports. No production member delivery is enabled here.

## Browser evidence and verification

The reproducible `scripts/verify_ads01_browser.py` uses real headless Chromium,
the guarded MariaDB `test_clipcash`, representative populated records, mocked
provider processing and an existing local test video. External browser traffic
is blocked and provider HTTP calls fail the test. No SMS, email delivery,
payment, payout or real video upload occurs. The temporary server is stopped
and the isolated database is removed afterward.
Browser-only tooling used locally is Playwright 1.65.3 with the existing Windows
Chromium installation. It is not a production/runtime requirement.

The actual workflow passed registration without a user account, campaign
creation and independent approval, picture upload/preview/review/publication,
pause/resume, integrated video asset creation and selection, unready-media
refusal, safe sample playback and independent video advertisement publication.
A complete picture create/review/publish workflow and drawer operation also
passed at 390px. Cross-organization records/private media returned 404;
restricted staff received 403.

Eight populated pages (list, advertiser detail, campaign detail, creation,
picture preview, video preview, promotional video creation and pending video
upload) passed 320, 360, 375, 390, 414, 768, 1024, 1366 and 1920px.
Video selection, advanced mid-roll/skip configuration and visible server-side
validation errors also passed at all nine widths. All eight pages also rendered
in Kiswahili at 390 and 1366px. Advanced settings stay open after validation
errors; legacy verified-view limits are hidden for promotional campaigns.
Visual inspection corrected cramped desktop values and ensured screenshots
capture the settled mobile drawer, rather than relying only on zero overflow.

Representative screenshots are in `ads01-evidence/`: desktop/mobile lists,
desktop/mobile creation forms, desktop/mobile actual picture previews, and
the Kiswahili desktop list. `browser-results.json` records the successful checks.
Representative captures: [desktop list](ads01-evidence/advertisements-1366.png),
[mobile list](ads01-evidence/advertisements-390.png),
[desktop picture preview](ads01-evidence/picture-preview-1366.png),
[mobile picture preview](ads01-evidence/picture-preview-390.png), and
[mobile video configuration](ads01-evidence/video-configuration-390.png).
The final capture refresh completed successfully, and a separate socket check
confirmed that the temporary browser server on localhost:8781 was stopped.

## Automated verification

| Check | Result |
| --- | --- |
| Focused advertising, navigation, video, viewing, earnings and wallet regressions | 406 tests; OK, 13 skipped; 320.284 seconds |
| Targeted MariaDB schema/guard inventory regression | 3 tests; OK |
| Final full Django suite | 2,261 tests; OK, 81 skipped; zero failures; 2,795.869 seconds |
| Django system checks | No issues |
| `makemigrations --check --dry-run` | No changes detected |
| Canonical `verify_i18n.py --compile`, followed by `verify_i18n.py` | 4,297 Swahili entries; PO and MO match |
| `git diff --check` | Passed |
| Actual Chromium acceptance | Seven recorded workflow, responsive, language and isolation checks passed |
| New advertisement stylesheet structural check | Passed |
| Local application schema | All five ADS-01 migrations applied to localhost/clipcash; no pending migrations; exact 154-guard inventory |

The full suite includes the later service-level preview-object hardening test.
The initial full run completed 2,261 tests with one failure and 81 skips: its
hard-coded MariaDB inventory still expected 151 triggers. ADS-01 adds three
guards. The test now asserts exactly 154, explicitly requires the three new
names, and retains exact equality against the migration-derived guard set.
No guard assertion was relaxed. The initial log remains available locally as
`logs/ads01-full-suite-initial.log`; the corrected full rerun is recorded above.
The isolated concurrency test proves one winner and one stale refusal for
competing transitions, with one corresponding audit event. The forward
migration test proves an existing advertiser, active sponsored campaign and
published video retain their identity and reviewed/funding configuration.

The optional repository-wide CSS structural verifier still fails on the
pre-existing duplicate `.app-nav__link` selector in unchanged
`static/css/layouts/member.css` (lines 103 and 187). The same duplicate was
confirmed using the file at starting HEAD. ADS-01 did not change that file or
weaken the verifier; the new stylesheet passes its own selector/declaration
checks.

Exact changed and new file paths are listed in
[`ads01-evidence/changed-files.txt`](ads01-evidence/changed-files.txt), excluding
the two preserved pre-existing untracked directories (58 changed/new files).
The branch and starting HEAD remain unchanged. Test logs are retained
locally under `logs/ads01-regression-final.log` and `logs/ads01-full-suite.log`.

## Remaining limits and recommendation

Automatic member delivery and ad-specific impressions/clicks/playback reporting
remain ADS-02/ADS-03 work. Configuration is persisted now; frequency, skip,
rotation and mid-roll presentation are not represented as already running.
Publication alone cannot enable delivery. Real provider uploads were deliberately
not performed during acceptance; ready processing was represented by the
existing safe provider fixtures, and a local sample video loaded in the player.
Only MariaDB migrations and database guards were executed in this environment;
the PostgreSQL alternative is not claimed as separately tested.

**GO for an owner-reviewed local ADS-01 commit.** The management foundation is
implemented and the full Django suite passes. Automatic advertisement delivery
is not complete and remains disabled. No commit, push, merge or deployment is
authorized or performed by this work; stop here for explicit owner approval.

## Local migration verification

The five new migrations were applied only to the existing local MariaDB
`clipcash` database, after the complete test suite passed. A strict noninteractive
verification confirmed the local host/database target, no pending migrations,
all 154 expected guards, no automatically created advertisements, and no
advertisement-only reclassification of existing videos.

The first verification wrapper was interpreted as an interactive console, so
its proposed direct before/after data snapshot did not execute. It is not used
as preservation evidence. The successful migration operations are retained in
`logs/ads01-local-migrations-wrapper.log`; the strict verification is in
`logs/ads01-local-migrations.log`. Existing-record preservation is demonstrated
by the passing isolated forward-migration test, rather than an uncollected
snapshot of the local application database. No database grants or financial
feature values were changed.

## Future NetPoa deployment requirements

Install the updated pinned runtime dependencies, including Pillow 13.0.0;
back up the database and run the new forward migrations with the existing
migration login. Review normal runtime privileges for the new advertisement
table through the deployment's existing database-role process; no privileges
were changed locally. Keep the private image root writable by the application
and excluded from every public web-server alias, static collection and VCS;
include it in private backups. The default path is gitignored.
For NetPoa, configure `DJANGO_ADVERTISEMENT_PRIVATE_ROOT` to a persistent path
such as `/home/<account>/clipcash/private/advertisements`, outside both
`public_html` and the replaceable application release directory. This follows
the existing private payment-evidence and local-video deployment layout.

Run the existing static collection/deployment process for the CSS and scripts.
Retain the existing Bunny credentials, signed playback settings, upload policy,
processing jobs, campaign scheduler and funding controls. No new external
provider credentials, CDN, frontend framework or translation dependency is
required. Optional orphan cleanup may run with the existing maintenance jobs.
Do not enable member ad delivery as part of this deployment; that belongs to
the separately accepted ADS-02 work.

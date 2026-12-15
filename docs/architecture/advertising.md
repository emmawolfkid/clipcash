# Advertising and campaigns (Phase 05)

The advertising foundation was introduced in Phase 05 and has since been
extended by verified viewing, rewards and campaign funding. Member and
advertiser surfaces are gated by the `advertisers` feature flag.

The current campaign format is a sponsored video view using an existing
ClipCash video. It is discovered as a sponsored campaign and watched in its own
verified viewing session; it is not inserted into another video.

## Accounts and tenancy

- **No new platform role.** An advertiser is an ordinary verified, ACTIVE member account linked to an `Organization` through `AdvertiserMembership`, with the role OWNER or MANAGER.
- **Organization membership never changes** the account's platform role, staff flags or status.
- **Staff accounts cannot join an organization.** `advertiser_account_reason` returns `staff_account`. As a result, nobody can review their own advertiser or campaign. The services also check this explicitly as `self_review`.
- **Tenant isolation.** Every advertiser page resolves the organization with `services.organization_for(user, id)`, which only searches the user's own organizations. Campaigns are looked up with `campaign_for(user, org, id)`, inside that organization. Any other ID returns **404**, so there's no way to tell that a foreign record exists. Actions use POST and CSRF.
- **Staff-managed clients.** Advertiser reviewers can edit an organization's contact and public details from the administration console without creating or impersonating an advertiser account. Once approved, legal identity fields remain locked.
- **Joining** happens only through owner invitations. An invitation is bound to an email address, expires after 7 days, and can be accepted only by a verified account with that email. Owners can remove members, a manager can only leave, and the last owner can't be removed.
- **Documents.** Registration number and TIN are optional text fields. There are no file uploads. These fields are shown only to the organization and to advertiser reviewers, and are never written to the audit trail.

## Verification (organizations)

| From | Allowed to | Who |
| --- | --- | --- |
| PENDING (on creation) | APPROVED, REJECTED (reason required) | `advertising.review_advertisers` |
| APPROVED | SUSPENDED (reason required) | reviewer |
| SUSPENDED | APPROVED (reinstate) | reviewer |
| REJECTED | PENDING (resubmitted) | organization owner |

- Each decision records the reviewer, the time and the reason.
- A decision includes the status the reviewer saw. If the status has since changed, the decision is rejected as **stale**. Submitting the same decision twice does nothing.
- Legal name, country, registration number and TIN are fixed once an organization is approved.
- A user can have only one application awaiting review at a time.

## Videos

- Advertisers don't upload media. A Content Manager uploads the video in the Phase 04 console.
- A user with `advertising.manage_advertiser_videos` then authorizes it for the organization (`AdvertiserVideo`). The authorization can be revoked.
- A campaign may only use a video authorized for its own organization.
- A campaign runs only while its video is published and ready (in an active category), with demo videos only where demo mode is allowed.
- **Previews** (`services.preview_playback`) use the same short-lived signed provider URL as member playback. They never expose Bunny credentials, and they don't send the Phase 04 `playback_authorized` signal.

## Delivery boundary

- `Campaign.Kind` currently supports only `VIDEO_VIEW`; a campaign selects an existing `Video` asset. Video upload, provider processing, readiness, thumbnails and signed playback are handled by the video application.
- Active campaigns are shown through the member dashboard and sponsored-video list. Starting playback creates a `WatchSession`; the same server-side eligibility checks are repeated before playback and session start.
- Eligibility checks publication/readiness, authorization, approval, schedule, membership and plan targeting. Paused and expired campaigns are excluded. The per-member view limit is enforced by the viewing-session service.
- There is no campaign picture creative, destination URL, ad-specific placement or duration, pre-roll/mid-roll/post-roll insertion, timed picture overlay, ad countdown/skip control or CTA.
- Session starts and verified viewing outcomes are not ad impressions or clicks. There are no ad-specific impression, click, video-ad-start or video-ad-completion records.

## Campaign lifecycle

```
DRAFT → SUBMITTED → SCHEDULED → ACTIVE ⇄ PAUSED → COMPLETED → ARCHIVED
          ↘ REJECTED (changes requested) → DRAFT
any not-finished state → CANCELLED → ARCHIVED
SCHEDULED / PAUSED → DRAFT (reopen: needs a new review)
```

- **Editing:** only DRAFT and REJECTED campaigns can be edited. Editing a rejected campaign returns it to DRAFT.
- **Revisions:**
  - Every change increases `revision`.
  - An approval records `approved_revision`.
  - A check constraint requires `approved_revision = revision` in SCHEDULED, ACTIVE, PAUSED and COMPLETED.
  - A trigger freezes the reviewed columns outside DRAFT and REJECTED.
  - So an approved campaign can't be changed without a new review. Reviewer decisions include the revision the reviewer saw (stale protection).
- **Approval** needs:
  - the `advertising.review_campaigns` permission;
  - an approved organization;
  - an authorized, available video;
  - an end date in the future.
  The campaign becomes SCHEDULED, and it becomes ACTIVE immediately if its start time has passed.
- **Schedule job:** `advertising.campaign_schedule` runs every 60 s (Phase 02D). It activates due campaigns, but only while all checks pass, and completes ended ones. It uses SKIP LOCKED and is idempotent.
- **Pausing:** a pause by staff (reason required) can only be lifted by staff.
- **Cancelling and archiving** need an explicit confirmation in the UI.
- **Dates:**
  - Stored timezone-aware (UTC); forms use the site timezone.
  - The end must be after the start and in the future, and a campaign can run at most 366 days.
  - A past start is allowed: the campaign starts as soon as it's approved.
- **Database guards** (migration `advertising/0002_integrity`):
  - no deletes, and status transitions are validated;
  - a campaign can't move to another organization;
  - revisions only increase.

## Targeting and eligibility

`services.campaign_eligibility(campaign, member=None, now=None)` returns an
`EligibilityDecision(eligible, reason, demo_only=True, financially_eligible=False)`.
It denies by default, in this order:

| Reason | Meaning |
| --- | --- |
| `feature_disabled` | The `advertisers` feature flag is off. |
| `unsupported_campaign` | The campaign type isn't supported. |
| `campaign_not_active` | The campaign isn't ACTIVE. |
| `not_started` | The start time hasn't passed. |
| `ended` | The end time has passed. |
| `organization_not_approved` | The advertiser isn't approved. |
| `video_not_authorized` | The video's authorization was revoked. |
| `video_unavailable` | The video isn't published and ready. |
| (membership reasons) | Every Phase 03 `check_access` reason, including the video's required entitlement. |
| `plan_not_targeted` | The member's plan isn't one of the campaign's targeted plans. |
| `ok` | Eligible. |

The only targeting is by membership plan; no plans selected means any active
member. Members have no region or demographic data, and Phase 05 collects
none. `services.eligible_campaigns(member)` lists the active campaigns a
member is eligible for.

## Financial firewall

- **Demo planning figures** (`demo_budget_amount`, `demo_reward_per_view`) are whole-TZS values stored with `AmountField`; fractions are rejected. They are not advertiser deposits, campaign allocations or ad-delivery spend.
- **Real TZS reward funding** is separate and implemented in `apps.earnings.funding`: staff record and independently verify deposits, then authorized staff allocate verified funds to an approved campaign. The campaign's `funding_status=VERIFIED` requires its committed ledger entry as evidence. Membership revenue cannot fund advertiser campaigns.
- `Campaign.financially_eligible` is true only when funding is verified and `real_money_rewards` is enabled. In demo-credit mode, content eligibility can be true without campaign funding. When a real TZS reward policy is active, viewing start reserves against verified campaign funds and refuses to start if funds or limits are insufficient.
- `services.request_funding_status()` refuses direct status changes; the verified deposit/allocation workflow is the supported path.
- Funding and reward reservations are tracked separately from advertising delivery. There is no impression- or click-based advertiser charge/spend record.

## Reporting

- `services.organization_report(org)` / `campaign_summary(qs)` produce counts per status and demo-budget totals.
- `viewing.services.campaign_performance(campaigns)` reports watch sessions started, verified views, unique verified viewers, awaiting review and not verified. "Verified" uses the reward engine's server-side definition; revoked views drop out. Only the organization's campaigns are counted and member identities are not disclosed.
- `services.campaign_report(campaign)` adds simulated demo-reward figures separately. These watch-session and reward figures are not impression, click, ad-start or ad-completion metrics.
- The reports have no ad-delivery spend metric. Campaign funding and reward usage are managed/reported separately; they must not be presented as cost per impression or click.
- Owner decision D12 (approved, 5): `DJANGO_ADVERTISING_REPORT_MIN_COUNT` shows non-zero counts below N as "fewer than N" to advertisers (0 = exact). Staff pages always show exact counts.

## Console and interfaces

| Path | Purpose |
| --- | --- |
| `/advertisers/` | Start page: invitations and the user's organizations. |
| `/advertisers/new/` | Onboarding. |
| `/advertisers/<org>/` | Overview and report. |
| `/advertisers/<org>/profile/` | Organization profile. |
| `/advertisers/<org>/team/` | Team and invitations. |
| `/advertisers/<org>/campaigns/` | Campaign list (search, filter, paginate), create, detail with preview, edit, actions. |
| `/manage/advertisers/` | Verification queue (`review_advertisers`), video authorizations (`manage_advertiser_videos`). |
| `/manage/advertisers/<org>/edit/` | Edit client details as an advertiser reviewer; approved legal identity fields stay locked. |
| `/manage/campaigns/` | Review queue and decisions (`review_campaigns`). |

The Django admin has read-only listings. The permissions belong to Super
Administrators; Content Managers get none.

## Audit (category `ADVERTISING`)

| Area | Events |
| --- | --- |
| Organizations | `advertiser.created`, `.updated`, `.resubmitted` |
| Verification | `advertiser.verification.approved`, `.rejected`, `.suspended`, `.reinstated` |
| Team | `advertiser.member.invited`, `.joined`, `.removed`; `advertiser.invitation.declined`, `.revoked` |
| Videos | `advertiser.video.granted`, `.revoked` |
| Campaigns | `campaign.created`, `.updated`, `.submitted`, `.withdrawn`, `.approved`, `.rejected`, `.activated`, `.paused`, `.resumed`, `.completed`, `.cancelled`, `.archived`, `.reopened` |
| Security | `advertiser.action.denied`, `campaign.funding.refused` |

Invitee emails, contact details, TIN and registration numbers are never
recorded.

## Viewing and measurement boundary

- `campaign_eligibility()` is checked again by the viewing-session start path; the member-facing offer query is a display aid, not authorization.
- `Campaign.max_views_per_member` is enforced by the viewing-session service.
- `Campaign.id`, `Campaign.video_id` and `Campaign.revision` identify the reviewed campaign creative.
- Server-verified viewing and reward records exist. Ad impressions, clicks and in-stream ad playback events do not.

## Limitations

- Targeted plans are a many-to-many relation, so the database trigger can't freeze them. The services protect them, because changes only happen in DRAFT.
- Invitations aren't emailed. The invitee sees them after signing in.
- Organization suspension doesn't change campaign statuses. Eligibility, activation and resuming are blocked while it lasts.
- The table owner can disable the triggers. Production should use the non-owner role setup.

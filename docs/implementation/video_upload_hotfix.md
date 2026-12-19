# Video upload hotfix — release baseline 19f1f23

Implemented locally on 16 December 2026. No commit, push, deployment, production database write, or historical-video conversion was performed.

## Confirmed causes

- `create_video()` derived the same slug for duplicate titles, including titles whose records were archived. Model validation stopped creation before any bytes reached local storage.
- The administration create handler committed metadata (and optional advertiser grant) before storing the file. Invalid files redirected to the draft detail; validation responses returned HTML. JavaScript replaced the entire document with that HTML, losing the file input and hiding the useful context.
- The upload script serialized the form after disabling submit controls and depended solely on `event.submitter`. Submission now captures the payload/action first and provides a click fallback.
- The shared favicon include referenced the ICO missing from the reported production manifest. It now uses the existing SVG favicon and Apple touch asset.
- Production error rendering exposed a second fault: the shared footer resolved a `default` filter argument through absent `site_config` when Django rendered its context-free 500 page. `firstof` now provides the same configured branding with a safe ClipCash fallback.
- A partial write was added to the cleanup list only after writing finished. Disk errors during writing could therefore leave partial media. Paths are now registered before writing; failed storage/audit transactions remove their files.

The two historical BUNNY records and empty production directory are supplied production findings. They were not queried remotely. New LOCAL uploads cannot recover remote bytes absent from local storage.

## Changes and transaction behavior

New automatic slugs use a bounded title prefix and full random UUID suffix. Duplicate, archived and non-ASCII titles are safe; existing slugs are not regenerated on edits. Explicit service-level slugs remain supported for historical/import use, with database uniqueness protection.

Normal video forms contain neither slug nor category. Categories are removed from administration navigation, operational list filters/columns, video cards, detail displays, advertiser creative cards and library navigation. Historical categories, relationships and legacy routes remain intact.

The upload form resolves LOCAL mode through the same effective provider selection as the service. AJAX validation/file failures return HTTP 422 and structured exact error messages. The script displays errors in a focused alert, re-enables controls, retains the form/file, and handles HTTP, network, abort and timeout failures without document replacement. Non-JavaScript form handling remains available, though browsers cannot restore a file selection after navigation.

Metadata creation/grant uses its original short database transaction. Media transfer occurs outside it; media attachment and READY state are committed together under a row lock. Publishing and public approvals retain their separate permission checks/transactions. A rejected file leaves an explicitly reported metadata draft without media; a publish failure retains the successfully uploaded draft and reports why. Cleanup covers partial writes and failed media-state/audit transactions.

Public homepage discovery and guest playback retain separate explicit publisher approvals. Member-only routes remain protected, and guest playback does not create reward sessions.

## Verified evidence

Local runtime: MariaDB `clipcash`, effective provider `LOCAL`, configured root `<repository>/private/videos`. Browser acceptance used only `test_clipcash` and `<repository>/private/hotfix-verification/storage`, never production storage.

The genuine 788,493-byte MP4 from https://www.w3schools.com/html/mov_bbb.mp4 was selected through Chromium's file input and submitted through the actual authenticated Upload & Publish page. Browser results confirm:

- LOCAL/READY/PUBLISHED; exact file bytes present on disk.
- Homepage and playback approvals recorded; guest navigated from homepage and decoded/played the MP4 (`currentTime > 0.5`, nonzero video width, no media error).
- Repeated titles uploaded/published independently with distinct URLs.
- Invalid MP4 error displayed verbatim with selected file/title preserved; corrected-file retry published successfully.
- HTTP 413 displayed prominently with selected MP4 retained; mobile viewport had no horizontal overflow.
- Guest media range returned 206; unapproved member-only public-media route returned 404. WatchSession and SessionReward counts remained zero.
- DEBUG=False compressed manifest collectstatic passed: 213 unmodified assets, 604 post-processed files. Favicon resolved to `/static/images/favicon.80dbb46961ad.svg`.
- Actual Django production 400/403/404/500 handlers rendered successfully using that manifest; HTTP 404 rendering also passed.
- Django checks and `git diff --check` passed.

Final clean regression run: **205 tests in 49.243 seconds; OK, one skipped, no failures**. Command:

```powershell
venv/Scripts/python.exe manage.py test apps.videos apps.administration.tests.test_navigation apps.administration.tests.test_console_ui apps.core.tests.test_homepage apps.core.tests.test_design_system apps.core.tests.test_error_page_hotfix --noinput
```

An earlier broader run reused the browser-populated test database and consequently failed count-based assertions. The final run recreated the dedicated database and eliminated those failures. That broader run also exposed `BrandingAndFeedbackTests.test_catalogue_is_current_and_interpolation_safe`: the tracked Swahili MO does not byte-match the verifier's compilation of the tracked PO. The PO, MO and compiler were unchanged by this work; this catalog issue remains outside the hotfix. The clean focused suite above excludes that broader branding-test class.

Machine-readable local evidence is in `private/hotfix-verification/browser-results.json`, `browser-database-results.json`, and `inspection-results.json`; screenshots and logs are beside them. Browser fixtures were subsequently cleared through a fresh dedicated regression test database run. Uploaded fixture files and evidence remain private on disk.

## Deployment requirements — approval required

1. Review/approve this working-tree change; no schema migration or new dependency is required.
2. Deploy the application/templates/JavaScript and run `collectstatic --noinput` in the real production environment with `DJANGO_DEBUG=False`. Ship the complete matching static directory/manifest, then restart Passenger so code and assets agree.
3. Verify `DJANGO_VIDEO_LOCAL_ROOT` is an absolute, persistent directory outside release/static/public roots, writable by Passenger. Verify temporary upload space, quotas and web-server multipart request limits/timeouts support the configured 500 MB application limit (including multipart overhead). Keep the directory private.
4. Repeat the authenticated sample upload on production after approval; check file, provider, READY/PUBLISHED, homepage approvals and guest range playback. Local acceptance does not certify production host/proxy limits.
5. Existing disabled BUNNY records remain unchanged, with their published slugs preserved. Their original media must be recovered/re-uploaded through an approved recovery workflow; enabling a disabled remote provider or changing old record identifiers is outside this hotfix.

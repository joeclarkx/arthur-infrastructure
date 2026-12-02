# Arthur Infrastructure Tasks

## Current Status

Umami is live and self-hosted on Arthur at https://umami.joeclark.photo (deployed 2026-08-03). Migrated off Umami Cloud — starting fresh, no historical data carried over.

**Health check 2026-09-07:** Arthur-side stack is fully healthy — service up 4
days, listening on 3002, Apache proxy OK, cert valid to 2026-11-01, disk 25%,
memory 1.1/3.7Gi, and a synthetic pageview posted to `/api/send` was accepted
(200) and written to `website_event`. Ingest is *not* the problem. Last real
event was 2026-08-17; 20 events total. Cause is client-side: the tracker is never able to report from
joeclark.photo. See Known Issues.

## Completed

✅ Repo structure created
✅ CLAUDE.md with Arthur context
✅ README for quick reference
✅ Architecture documentation (docs/architecture.md)
✅ Umami deployment guide (docs/umami-deployment.md)
✅ Maintenance procedures (docs/maintenance.md)
✅ Copy Umami scripts from lead-pipeline
✅ Config templates (.env.example, Apache vhost)
✅ .gitignore for credentials and builds
✅ Upgraded Umami to v3.5.0 on 2026-11-13 (see CHANGELOG)
✅ Deployed self-hosted Umami v2.20.2 to Arthur (Postgres 16, systemd, Apache reverse proxy, Let's Encrypt)
✅ DNS: `umami.joeclark.photo` A record added by Joe, pointing to 78.47.37.126
✅ Verified full install flow end-to-end on the real box; fixed drift between setup.sh/docs (port, secret env var names) found in the process

## To Do

### send-as-relay (Gmail "Send as" replacement, before January 2027)
Live since 2026-12-01. Runbook: `docs/send-as-relay.md`.
- [x] Gmail app password and studio@ password in `/etc/send-as-relay.env`
- [x] `--check`: Gmail IMAP (Drafts/Sent/Bin found) and Private Email SMTP login OK
- [x] `--test-identities`: studio@, billing@, joe@ all send; SPF, DKIM, DMARC pass
- [x] Dry run from the Android app: marker in **Bcc** is seen over IMAP
- [x] Accidental Send detected in Sent and alerted (seen in dry run)
- [x] Live: two replies sent, threaded in Gmail Sent, drafts removed
- [x] Binned drafts now purged (thread showed "1 message in Bin"); deployed and confirmed 2026-12-01
- [x] Auto marker `as.reply@` (reply from the address the original was sent to): deployed and
      confirmed by Joe 2026-12-01
- [ ] **Per-address signatures in the relay** (replaces Gmail switching signature with the From
      address, which goes with "Send as" in January). The relay appends the identity's HTML
      signature (and a plain-text version) at send time, above the quoted text in replies, so
      it works with `as.reply@` and on the phone. Source: joeclark-prod
      `joeclark.photo/design-system/email-signature.html` (long + simple variants). Waiting on:
      (J) screenshot of Gmail Settings > Signature showing which signature belongs to which address,
      new mail vs replies, and "insert before quoted text". Before January, (J) save copies of the
      current Gmail signatures. On go-live, set Gmail's own signature to "No signature" (web and
      Android app) so mail does not get two.
- [ ] (J) Optional: shorten the delay, e.g. `QUIET_SECONDS=45`, `POLL_SECONDS=10` in
      `/etc/send-as-relay.env`, then restart (command in the 2026-12-01 session; no redeploy needed)
- [ ] (J) Tag the release (this session could not push tags): `git pull && git tag -a send-as-relay-v1.0 -m "send-as-relay v1.0" && git push origin send-as-relay-v1.0`
- [ ] (J) Save the marker contacts in Gmail; live with it for the second half of December
- [ ] (J) In January, once Google removes it, delete the old "Send mail as" entries in Gmail

### Immediate (post-install)
- [ ] Umami MCP: create an API key (Settings -> API keys), then register `https://umami.joeclark.photo/mcp` in Claude Code with header `Authorization: Bearer umami_<key>`. `/mcp` is enabled on the server (401 without a key)
- [ ] v3.5.0 notes the seeded admin password must be changed (Settings -> Security); confirm it is not still `umami`
- [ ] Check a real visit lands in `website_event` after the upgrade (tracker script unchanged, so expected fine)
- [ ] Log into https://umami.joeclark.photo (admin/umami) and change the default password immediately
- [ ] Add joeclark.photo and the CRM frontend as tracked websites in the Umami UI, grab new tracking scripts, deploy them
- [ ] Cancel/downgrade Umami Cloud subscription once tracking is confirmed working on the new sites
- [ ] Note for future reference: port 3001 on Arthur is already used by another app (`/var/www/d...`, likely "diary") — Umami runs on 3002 instead
- [x] **Exclude Picu client galleries from tracking** — guard pasted and live
  2026-09-09. Galleries **were** being tracked: the Umami dashboard shows a
  `/collections/bc4607c2af6bab40/` pageview recorded earlier on 2026-09-09,
  before the guard was pasted. Umami has no server-side path exclusion, so the
  guard has to be client-side. The loader block in the theme's custom head
  content now reads:

  ```html
  <script>
  (function () {
    if (location.pathname.indexOf('/collections/') === 0) return;
    var s = document.createElement('script');
    s.defer = true;
    s.src = 'https://umami.joeclark.photo/script.js';
    s.setAttribute('data-website-id', '86e39abc-34e4-4093-8352-ae2e81afbe5f');
    document.head.appendChild(s);
  })();
  </script>
  ```

  **WPFC cache lag observed 2026-09-09.** After pasting, the plain homepage
  still served the *old* unguarded loader — the cached file dated "September 7,
  2026 @ 9:29 am". Only a cache-busted request (`/?ponytailcachebust=1`, query
  strings skip WPFC) showed the new block. Any head-content edit needs a WPFC
  cache clear before it reaches visitors, and cache-busting with a query string
  is the quick way to check what WordPress is actually rendering.

  Second reason beyond noise: gallery URLs carry `?ident=<token>` (the client's
  access token) and Umami stores the full query string in
  `website_event.url_query` — excluding the path keeps those tokens out of the
  analytics DB. Existing pre-guard rows may already hold one; worth checking and
  deleting if so.

  **Unexplained, left open.** Which template fires the tracker is not pinned
  down. Anonymous fetches on 2026-09-09 showed: the ident URL renders Picu's
  standalone template (`picu-header`, its own bundled jQuery/Backbone) with zero
  "umami" in the HTML; the same URL without `?ident` 302-redirects to the ident
  URL; `/collections/` 404s into the *theme* template, which does carry the
  tracker. None of those paths obviously produces a recorded `url_path` of
  `/collections/<id>/`. Likely the template differs in a state the anonymous
  fetch did not reach — logged-in admin bar, a collection in draft/preview, or a
  different collection status. Does not block the fix: the guard keys on
  `location.pathname`, so it covers every `/collections/*` route regardless of
  which template renders. Only worth chasing if rows keep appearing after the
  WPFC cache is cleared.

  Considered and rejected: the tracker's `data-before-send` attribute. It still
  loads the script and still fires the request; the pathname guard stops it
  earlier for less code. Only worth it if galleries should be counted but with
  the query stripped.

### Multi Gmail MCP (deployed 2026-10-27, see docs/multi-gmail-mcp.md)
- [x] Deploy to https://mail.mcp.joeclark.photo (systemd, Apache, certbot)
- [x] Google Cloud project `multi-gmail-mcp`: Gmail API, OAuth client, redirect URI
- [ ] Confirm Google Auth Platform branding saved and app published (In production), else refresh tokens die after 7 days
- [x] Connect Gmail accounts at /admin (joe-personal, conni-personal, conni-work) and the Claude connector
- [ ] Run acceptance test with SKIP_SEND=1 (list, search both, draft), then restart and repeat to prove tokens persist
- [ ] Back up `/var/lib/multi-gmail-mcp` after accounts are connected
- [x] `get_attachment` tool and `get_email` body parameter (02-get-attachment.patch), verified on the three DB test mails
- [x] `get_attachment_link` (03-attachment-link.patch): signed 1-hour download links instead of save-to-disk. Deployed 2026-10-30, checks passed, APT PDF downloaded via public URL
- [x] `04-unwrapped-body.patch`: body description tells Claude to write one line per paragraph. Claude was hard-wrapping drafts at ~72 chars, which showed as ragged, half-empty lines on narrow screens. Deployed 2026-11-06. Not enough on its own: text-only drafts open in Gmail's plain-text mode, which hard-wraps on send
- [x] `05-html-alternative.patch`: drafts carry an HTML part too, so Gmail opens them in rich-text mode. Verified 2026-11-06: test draft sent from Gmail, paragraph reflows with the window, no hard wraps, special characters shown literally
- [x] `06-invalid-token-401.patch`: expired access tokens get 401, not 500, so Claude refreshes instead of failing. Connector was down 2026-11-27 to 2026-11-30 because of this. Deployed 2026-11-30
- [ ] Confirm the claude.ai connector works again after the 06 fix; if it still errors, disconnect and reconnect it in claude.ai connector settings
- [ ] Try `get_attachment_link` from a fresh claude.ai chat (tool list refreshes per session; may need to toggle it on in the connector's tool settings)
- [ ] Not done from the attachment handoff (optional): per-account switch to disable `send_email`/`create_draft`

### apps.joeclark.photo static site (added 2026-11-04, deploy/apps-site/)
- [x] Home page + privacy policy for the Docs Quick Look OAuth app (Google requires them to publish), vhost on Arthur
- [x] A record `apps` -> 78.47.37.126 at Namecheap, added by Joe 2026-11-04 (overrides the `*.joeclark.photo` wildcard, which points at dave)
- [x] Cert issued by `deploy.sh` 2026-11-04 (expires 2027-02-02, auto-renews); HTTP redirects to HTTPS. Arthur's systemd-resolved cache had to be flushed first (`resolvectl flush-caches`), it held the old wildcard answer
- [x] Google Auth Platform (project `docs-quick-look`): authorised domain joeclark.photo, home page + privacy URLs saved, app published (In production, unverified) 2026-11-04

### Phase 1: Deployment Readiness
- [x] Verify setup.sh runs without errors (fixed npm peer-dep conflict with --legacy-peer-deps, fixed prisma migrate ordering)
- [x] Test full install flow: git clone → setup.sh → service running
- [x] Verify Apache vhost config is syntactically correct
- [x] Test reverse proxy: curl http://localhost:3002 vs https://umami.joeclark.photo
- [x] Document any manual steps still required on Arthur

### Phase 2: Operational Automation
- [ ] Create idempotent deploy script (scripts/umami/deploy.sh)
- [ ] Add health check script (scripts/monitoring/health-check.sh)
- [ ] Implement automated daily backups to local storage
- [ ] Add restore test procedure

### Phase 3: Monitoring & Alerting
- [ ] Prometheus metrics export from Umami (if available)
- [ ] Status page at status.joeclark.photo showing service health
- [ ] Email/Slack alerts on service failure
- [ ] Disk usage monitoring

### Phase 4: Documentation Updates
- [ ] Troubleshooting guide for common issues
- [ ] Runbook for incident response
- [x] Upgrade procedure for Umami updates (docs/umami-deployment.md, re-run scripts/setup.sh)
- [ ] Data retention & archival policy

### Known Issues

- **RESOLVED & CONFIRMED 2026-09-07: WP Fastest Cache's "Combine JS" swallowed
  the Umami tracker, so it could never report.**
  Not a stale cache — an initial read of this as staleness was wrong; purging
  the cache does not fix it and pages cached seconds ago reproduce it.
  Mechanism: WPFC concatenates the remote tracker into
  `/wp-content/cache/wpfc-minified/<hash>/e0hrj.js` (the bundle literally
  contains `// source --> https://umami.joeclark.photo/script.js`) and comments
  out the original tag. The bundled copy cannot work:
    1. Umami reads its site ID from `document.currentScript`'s
       `data-website-id`. The bundle's tag carries only `src` and `type`, and
       the ID `86e39abc-...` appears **0 times** in the bundle. With no site ID
       the tracker's own guard suppresses every event.
    2. The collect URL is derived from `currentScript.src`, so it resolves to
       `joeclark.photo/wp-content/cache/wpfc-minified/api/send` — wrong origin.
  Confirmed by request path, independent of any clock: requests that WPFC
  serves or writes (plain GET, any UA, any cookie) return the commented tag;
  requests that bypass WPFC (POST, or any query string) return it active.
  **Fix (WP Admin, not Arthur):** WP Fastest Cache → Settings → Exclude → add a
  JS exclude rule matching `umami.joeclark.photo/script.js` (or disable
  Combine JS), then delete the cache. Verify:
  ```
  curl -s -L https://joeclark.photo/ | grep -c '<!-- <script defer src="https://umami'
  ```
  `0` means fixed. Then confirm a real hit lands in `website_event`.
  Note: WordPress stamps its cache timestamps in UTC, 2h behind Berlin local.

  **Update 2026-09-07 (later):** the WPFC "Exclude JS → Contains
  umami.joeclark.photo/script.js" rule did NOT resolve it. After adding the
  rule and a manual cache clear, the minified JS bundles disappeared from the
  page (so the exclude had some effect) but WPFC still comments the tag out on
  every cached response. Bypass paths (POST, any query string) remain ACTIVE,
  so WordPress itself still emits the tag correctly.

  **Resolution.** The inline-loader block was pasted into the theme's custom
  head content and the cache cleared. Verified 2026-09-07: the loader survives
  WPFC's pass uncommented on every page sampled (/, /art/, /architecture/,
  /interiors/, /on-running-berlin/, /50hertz/, /art-fairs/), and no
  wpfc-minified bundle absorbs the tracker any more. Wire path is clear too —
  script.js 200 with `Access-Control-Allow-Origin: *`, /api/send preflight 204,
  no CSP on the site.

  **Confirmed working 2026-09-07 09:30 UTC.** A real phone visit (mobile data,
  IP 176.0.28.121) produced the full chain in the Apache log —
  `GET /script.js 200`, `OPTIONS /api/send 204`, `POST /api/send 200` — and
  wrote `website_event` row `/info/` at 09:30:11. Count went 20 -> 21; previous
  event was 2026-08-17. Tracking is live.

  Incidental finding: a headless-Chrome load from Joe's own IP got
  `POST /api/send 200` but recorded nothing. That is Umami's bot filter
  (`isbot(userAgent)` matches "HeadlessChrome" and returns 200 with a decoy
  body, no row) — not `IGNORE_IP`, which returns 403. So headless browsers
  cannot be used to smoke-test ingest; use a real browser or a plain POST with
  a normal UA from an unblocked IP.

  **Blocker undercount (expected, not a bug).** Brave Shields (on by default)
  and uBlock-style lists block `umami.joeclark.photo/script.js` — a host named
  `umami.*` serving `/script.js` matches EasyPrivacy patterns, and being a
  subdomain of the tracked site does not exempt it. A Brave visit from the
  phone on 2026-09-07 reached Arthur with zero requests; the same phone in
  Chrome recorded normally. Umami figures will therefore read low against
  server logs by however large the privacy-conscious share of the audience is.
  Do not read absolute numbers as ground truth. Serving the tracker from a
  same-origin path (e.g. `joeclark.photo/stats/script.js`) would defeat
  list-based blocking, but deliberately overrides a visitor's blocking choice —
  not done, decision deferred to Joe.

  **Durable fix — inject the tag from inline JS instead.** WPFC only rewrites
  static `<script src>` tags in the HTML; a script element created at runtime
  is invisible to its combine/comment pass, so this stops depending on plugin
  settings entirely. Replace the tag in the theme's custom head content with:

  ```html
  <script>
  (function () {
    var s = document.createElement('script');
    s.defer = true;
    s.src = 'https://umami.joeclark.photo/script.js';
    s.setAttribute('data-website-id', '86e39abc-34e4-4093-8352-ae2e81afbe5f');
    document.head.appendChild(s);
  })();
  </script>
  ```

  This keeps `data-website-id` on the real script element, so Umami's
  `document.currentScript` lookup still resolves both the site ID and the
  `/api/send` origin correctly — the two things the bundled copy destroyed.

- Own traffic to joeclark.photo shows up in Umami. `IGNORE_IP` is **deployed
  and verified working** as of 2026-09-07 (`/opt/umami/.env` =
  `95.89.139.176`, matches the current home IP; a probe from that IP is
  correctly rejected with 403 by `hasBlockedIp`). Home IP is dynamic so this
  still needs re-checking periodically. Note the interaction with the cache bug
  above: Joe bypasses the cache when logged in, so he was the only visitor
  getting the live tag — and his hits are dropped by `IGNORE_IP`. That is why
  the dashboard showed *exactly* zero rather than "just Joe". See "Excluding
  Your Own Visits" in `docs/umami-deployment.md`.

### Future Considerations
- CRM API deployment (separate from lead-pipeline)
- Centralized logging (ELK or similar)
- CDN for static assets
- Database replication for high availability

## corneliabaltes.com tracking (checked 2026-11-16)
- Arthur side healthy: umami active, `umami.corneliabaltes.com` proxy resolves to Arthur and serves `script.js` (200), cert valid to 2026-12-31.
- [ ] **Tracking dead since 2026-11-14.** The WPFC cached homepage (built "November 14, 2026 @ 12:13 pm") has the Umami `<script>` inside an HTML comment. The uncached render (`/?cb=<n>`) has it live. Fix: clear the WP Fastest Cache on corneliabaltes.com. Same cache-lag trap as joeclark.photo (see above).

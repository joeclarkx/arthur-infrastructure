# Changelog

## 2026-12-01: send-as-relay live on Arthur

Replaces Gmail's "Send mail as" for studio@, billing@ and joe@joeclark.photo, which Google
removes for non-Google addresses in January 2027. Runbook: `docs/send-as-relay.md`.

- Marked Gmail drafts (`as.studio@`, `as.billing@`, `as.joe@joeclark.photo` in To/Cc/Bcc) are
  sent through Private Email SMTP (587) after 90s unchanged, filed in Gmail Sent, draft purged
- systemd unit `send-as-relay` (user `sendas`, sandboxed), Python standard library only
- Secrets in `/etc/send-as-relay.env` (root, 600, not in git); Gmail via app password
- Verified: identities pass SPF/DKIM/DMARC, Bcc marker seen from the Android app, live replies
  threaded correctly, accidental Send alert fires
- Follow-up same day: binned drafts are purged so threads no longer show "1 message in Bin"

## 2026-11-30: Multi Gmail MCP connector outage fixed (expired token gave 500)

The claude.ai connector failed on every call from 2026-11-27 08:00 UTC (last good call 2026-11-26
15:45); claude.ai showed it as a Cloudflare 502. The service itself was up the whole time.
Cause: `verifyAccessToken` threw a plain `Error` for an expired token, which the SDK's bearer
middleware turns into 500. Claude only refreshes or re-authorises on 401, so once its 1-hour
access token expired it was stuck. New `06-invalid-token-401.patch` throws `InvalidTokenError`.
Verified after deploy: no token and a bogus token both get 401 with
`WWW-Authenticate: Bearer error="invalid_token" ... resource_metadata=.../claude-mcp`.

## 2026-11-13: Umami v2.20.2 -> v3.5.0

Major upgrade, live on https://umami.joeclark.photo. `scripts/setup.sh` now does the whole upgrade
(re-runnable): pre-migration `pg_dump` to `/root/umami-backups/`, checks out the newest `v3.*` tag,
builds with pnpm 12.3.4, applies migrations (through `27_add_error_tracking`), sets `MCP_ENABLED=1`.

- **Own Node 22.23.5** in `/opt/node-umami` (checksum-verified). v3 needs Node >= 20.19; Arthur's apt
  Node 18 is shared with multi-gmail-mcp and pm2, so it was left alone. `umami.service` uses the new Node.
- **2G `/swapfile`** added (in fstab). The first v3 build was OOM-killed at ~2.5GB with no swap. Other
  services (multi-gmail-mcp, crm-api) stayed up throughout.
- Three script fixes found on the way: forced tag checkout (build leaves `next-env.d.ts` modified),
  pnpm instead of npm (v3 is a pnpm workspace), swap.
- Checked: service active, `/api/heartbeat` ok, `script.js` and `/login` 200, `/mcp` 401 without a key
  (enabled), synthetic pageview to `/api/send` accepted and written (then deleted). 1052 events kept.
- Umami was serving the old v2 process until the restart; downtime was the restart only.

## 2026-11-06: Multi Gmail MCP drafts get an HTML alternative

Patch 04 was not enough: a text-only draft opens in Gmail's plain-text mode, which hard-wraps
lines at ~78 characters on send. New `05-html-alternative.patch` makes `create_draft` and
`send_email` build `multipart/alternative` (plain text plus escaped HTML, both base64), so Gmail
opens drafts in rich-text mode. Verified: `check-attachments.sh` all passed; a test draft in
joe-personal reads back with both parts, long paragraph unbroken, `<b>` and `&` escaped in the
HTML. Sent from Gmail by hand: the paragraph reflows with the window, no hard wraps.

## 2026-11-06: Multi Gmail MCP stops hard-wrapped drafts

Drafts from Claude had line breaks at about 72 characters, which show as ragged, half-empty lines
on narrow screens. The server never wrapped anything; Claude put the breaks in the body.
New `04-unwrapped-body.patch` changes the `body` description for `create_draft` and `send_email`
to ask for one line per paragraph. Deployed: service active, patched description in `dist`,
public URL returns 200. Still to check: a fresh draft from a new claude.ai chat.

## 2026-11-04: apps.joeclark.photo static site

New `deploy/apps-site/`: Apache vhost serving `/var/www/apps-joeclark-photo`, holding the home page
and privacy policy for the Docs Quick Look Google OAuth app (macOS Quick Look extension in
`~/repos/ql-gdocs`). Google won't enable "Publish app" (and so ends the 7-day refresh-token expiry)
without them on a Search Console-verified domain; joeclark.photo is verified to joe.clark.x.

- First placed on the server by hand over SSH, then brought under this repo and redeployed with
  `deploy.sh` (same files, same vhost name `apps.joeclark.photo.conf`)
- HTTP only until the `apps` A record exists; `deploy.sh` runs certbot once DNS points at Arthur
- An earlier attempt on dave (the WordPress droplet) was fully rolled back

## 2026-10-30: Multi Gmail MCP allows application/ics

Gmail labels many `.ics` files `application/ics`; `get_attachment` and `get_attachment_link`
rejected them despite promising calendar files. Added `application/ics` and `application/x-ics`
to the allowlist in `02-get-attachment.patch`. Verified: `check-attachments.sh` all passed with a
new case (Rembrandt House ticket, joe-personal `1a15a6a611bcbcdb`), and the live connector returns it.

## 2026-10-30: Multi Gmail MCP gains get_attachment_link

From the save_attachment handoff, adapted because the server runs on Arthur, not the Mac.
New `deploy/multi-gmail-mcp/03-attachment-link.patch`: tool `get_attachment_link` returns
filename, size, sha256 and a signed 1-hour download URL (`/attachments/<token>/<name>`)
instead of base64. Stateless; nothing is written on Arthur.

- Verified: `check-attachments.sh` all passed (link download sha256 matches, bad signature 403)
- Acceptance: `Baltes_APT Global_180226.pdf` (conni-personal, `161d25c446321943`) downloaded
  over the public URL to `~/Downloads`, 192678 bytes, `%PDF-`; flipped signature and
  swapped payload both 403
- Skipped from the handoff: named save roots, `list_save_roots`, `save_all_attachments`

## 2026-10-27: Multi Gmail MCP gains get_attachment

For the Studio Cornelia Baltes bookkeeping. New `deploy/multi-gmail-mcp/02-get-attachment.patch`:
`get_email` gets a `body` parameter and per-attachment `partId`; new read-only tool
`get_attachment` returns one attachment as base64 with sha256. `MemoryMax` raised to
512M for 25 MB attachments. `file-store.patch` renamed `01-file-store.patch`.

- Selects by `partId`: Gmail's `attachmentId` was confirmed to change on every fetch
- `text/plain` added to the handoff's MIME allowlist, because DB sends `.ics` files as it
- Verified with `check-attachments.sh`: all three handoff test messages, sizes exact, sha256 stable

## 2026-10-27: Multi Gmail MCP deployed to Arthur

Self-hosted [multi-gmail-cowork-mcp](https://github.com/reconexus/multi-gmail-cowork-mcp)
at `https://mail.mcp.joeclark.photo`, instead of Google Cloud Run. Runbook: `docs/multi-gmail-mcp.md`.

- systemd unit `multi-gmail-mcp` (user `mgmail`, sandboxed) on port 3003, behind Apache with Let's Encrypt
- Node 22.23.4 in `/opt/node-22` for this service only; system Node 18 untouched
- Upstream pinned at `5d3fcd8` plus `deploy/multi-gmail-mcp/file-store.patch` (file token store in production, atomic mode-600 writes)
- Tokens in `/var/lib/multi-gmail-mcp/.local/`, secrets in `/etc/multi-gmail-mcp.env` (root, 600, not in git)
- DNS: `*.mcp.joeclark.photo` A record to `78.47.37.126` (Namecheap), so later MCP servers need no DNS change
- Admin and consent pages are public behind a 64-character random password (no IP allow-list: home IP can change)
- Verified: smoke test made no outbound connections; port 3003 blocked by ufw from outside

## 2026-08-03 — Self-hosted Umami deployed to Arthur

Migrated off Umami Cloud to a self-hosted instance at `https://umami.joeclark.photo`.

- Installed PostgreSQL 16, created `umami` DB/role
- Cloned Umami v2.20.2 to `/opt/umami`, built and running under systemd (`umami.service`)
- Running on port 3002 (3001 was already in use by another app on the box)
- Apache reverse proxy + Let's Encrypt cert via certbot
- DNS: `umami.joeclark.photo` A record → `78.47.37.126`
- Started fresh (no data imported from Umami Cloud) — websites need to be re-added and tracking scripts redeployed to joeclark.photo and the CRM frontend

Fixed along the way: `scripts/setup.sh` had drifted from the docs/Apache template (port 3000 vs 3001, `HASH_SALT` vs `APP_SECRET`, `umami_user` vs `umami`) — none of it had been run against the real box before. Also needed `--legacy-peer-deps` for `npm install` (react 19 vs `@hello-pangea/dnd`'s react 18 peer requirement) and had to run `prisma migrate deploy` after `npm run build-db` copies the schema in, before the full `npm run build`.

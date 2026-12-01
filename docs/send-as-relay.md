# send-as-relay

Replaces Gmail's "Send mail as" for studio@, billing@ and joe@joeclark.photo. Google removes
"Send as" for non-Google addresses in January 2027, on the web and in the mobile apps.
Code and deploy files: `deploy/send-as-relay/`.

## How Joe uses it

1. Write the mail or reply in Gmail as normal (Android app or browser).
2. Add a marker address to Bcc (To or Cc also work; Bcc is safest, see below):
   `as.studio@joeclark.photo`, `as.billing@joeclark.photo` or `as.joe@joeclark.photo`.
   Or `as.reply@joeclark.photo`: it replies from whichever of the three the original was
   sent to (or sent from, for a follow-up to your own mail), and uses studio@ for new mails or
   when it cannot tell. The log says which it chose and why.
   Save them as Gmail contacts ("Send as studio", "Send as auto" etc.) so typing "send" finds them.
   **Add the marker last.** Gmail autosaves while you type, and a marked draft left alone for
   90 seconds goes out.
3. **Do not press Send.** Leave it in Drafts (back arrow on Android, close the compose window
   on the web).
4. About 90 seconds later it is sent from that address through Private Email. A copy
   appears in Gmail's Sent folder in the same conversation, and the draft is deleted for good
   (moved to the Bin and purged there, so the thread shows no "message in Bin").

Undo: within the 90 seconds, open the draft and remove the marker, or delete the draft. Any
edit restarts the timer.

If Send is pressed by habit, Gmail sends it from gmail.com and the marker address gets a
copy (Bcc hides that from recipients). The relay spots it in Sent and emails an alert.
Failed drafts (two markers, no other recipients, SMTP refusal) also raise an alert and stay
in Drafts.

## How it works

Python standard library only, one process, systemd unit `send-as-relay` (user `sendas`).
It polls Gmail over IMAP every 20s with an app password. Marked drafts are fingerprinted
(sha256 of the raw draft); a fingerprint unchanged for `QUIET_SECONDS` is sent. Outgoing
mail: marker stripped, From set, new Message-ID on joeclark.photo, Bcc removed from the
wire copy, In-Reply-To/References kept. SMTP is `mail.privateemail.com:587` with the
studio@ login (billing@ and joe@ are aliases). The send is written to
`/var/lib/send-as-relay/state.json` before the Sent copy and the draft move, so a crash or
restart finishes the cleanup without sending twice.

Secrets: `/etc/send-as-relay.env` (root, 600, not in git). Template: `env.example`.

## Deploy

```sh
ssh hetzner "cd /opt/arthur-infrastructure && git pull origin main && bash deploy/send-as-relay/deploy.sh"
```

First run creates `/etc/send-as-relay.env` with `DRY_RUN=1`. Fill in `GMAIL_USER`,
`GMAIL_APP_PASSWORD` (Google Account > Security > App passwords, needs 2-Step Verification)
and `SMTP_PASSWORD`, then rerun. The deploy runs the tests, then `--check` (logs in to Gmail
and SMTP and lists marked drafts) before starting the service.

## First-time verification (in this order)

1. Identities (the env file is systemd syntax, not shell: never `source` it):
   `ssh hetzner "systemd-run --quiet --wait --pipe --collect -p User=sendas -p EnvironmentFile=/etc/send-as-relay.env -p StateDirectory=send-as-relay /usr/bin/python3 /opt/send-as-relay/send_as_relay.py --test-identities"`.
   Three test mails arrive in Gmail. In each, Show original: From is right, DKIM and DMARC pass.
   If Private Email refuses billing@ or joe@, they are not set up as aliases that may send.
2. Dry run: with `DRY_RUN=1`, make a marked draft on the phone. `journalctl -u send-as-relay -f`
   should log "seen" then "DRY RUN: would send" with the right From and recipient count.
   If it is never seen with the marker in Bcc, Gmail is not exposing Bcc on drafts over IMAP:
   use Cc instead and update the "How Joe uses it" section.
3. Live: set `DRY_RUN=0`, `systemctl restart send-as-relay`, send a reply to an outside
   address you control (with an attachment). Check: it arrives from the right address, the Sent
   copy sits in the original conversation in Gmail, the draft is gone.
4. Press Send on a marked test draft once to see the alert arrive.

## Operations

```sh
ssh hetzner "systemctl status send-as-relay; journalctl -u send-as-relay -n 50 --no-pager"
```

Logs carry subjects and recipient counts, never bodies or addresses beyond the sender.
Gmail app password revoked or changed: update the env file and restart. Tests run locally
with `cd deploy/send-as-relay && python3 -m unittest test_send_as_relay`.

#!/usr/bin/env python3
"""send-as-relay: send marked Gmail drafts from a custom-domain address.

Replaces Gmail's "Send mail as" (removed for non-Google addresses in January 2027).
Joe writes a mail in Gmail (any client, including the Android app), adds a marker
address such as as.studio@joeclark.photo to To, Cc or Bcc, and leaves it in Drafts.
Once the draft has stayed unchanged for QUIET_SECONDS, this service:

  1. strips the marker, sets From to the matching identity,
  2. sends it through the domain's own SMTP server (Private Email, port 587),
  3. appends the sent copy to Gmail's Sent folder (same thread, Bcc kept),
  4. moves the draft to Trash.

With AUTO_MARKER (e.g. as.reply@joeclark.photo) the From is chosen for you: the identity
the replied-to message was from or addressed to, else AUTO_DEFAULT.

It also watches Gmail's Sent folder: a message there that still carries a marker
means Send was pressed by habit, so it went out from gmail.com. That raises an alert.

Standard library only. Config comes from the environment (see env.example).
  send_as_relay.py               run the service
  send_as_relay.py --check       log in to Gmail and SMTP, list what would be sent, send nothing
  send_as_relay.py --test-identities   send one test mail from each identity to NOTIFY_TO
"""
from __future__ import annotations

import copy
import email
import email.policy
import email.utils
import hashlib
import imaplib
import json
import logging
import os
import re
import smtplib
import socket
import ssl
import sys
import time
from email.message import EmailMessage

log = logging.getLogger("send-as-relay")

ADDRESS_FIELDS = ("To", "Cc", "Bcc")
# Headers that belong to the Gmail draft, not to the outgoing message.
DROP_HEADERS = ("Received", "Return-Path", "Delivered-To", "Sender", "X-Received")
DROP_PREFIXES = ("x-gm-", "x-google-", "x-gmail-")
FETCH_UID_RE = re.compile(rb"UID (\d+)")
LIST_RE = re.compile(rb'^\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$')
KEEP_DAYS = 30


class PermanentFailure(Exception):
    """The draft cannot be sent as it stands. Alert once, do not retry."""


# --------------------------------------------------------------------------- config

class Config:
    def __init__(self, env: dict[str, str]):
        def need(key: str) -> str:
            value = env.get(key, "").strip()
            if not value:
                raise SystemExit(f"send-as-relay: {key} is not set")
            return value

        self.gmail_user = need("GMAIL_USER")
        self.gmail_password = need("GMAIL_APP_PASSWORD").replace(" ", "")
        self.imap_host = env.get("IMAP_HOST", "imap.gmail.com")
        self.smtp_host = env.get("SMTP_HOST", "mail.privateemail.com")
        self.smtp_port = int(env.get("SMTP_PORT", "587"))
        self.smtp_user = need("SMTP_USER")
        self.smtp_password = need("SMTP_PASSWORD")
        self.quiet_seconds = int(env.get("QUIET_SECONDS", "90"))
        self.poll_seconds = int(env.get("POLL_SECONDS", "20"))
        self.notify_to = env.get("NOTIFY_TO", "").strip() or self.gmail_user
        self.state_dir = env.get("STATE_DIRECTORY", env.get("STATE_DIR", "./state"))
        self.dry_run = env.get("DRY_RUN", "").strip().lower() in ("1", "true", "yes")
        self.identities = parse_identities(need("IDENTITIES"))
        # Optional "reply from the address it was sent to" marker, with a fallback identity.
        self.auto_marker = env.get("AUTO_MARKER", "").strip().lower()
        self.default_marker = (env.get("AUTO_DEFAULT", "").strip().lower()
                               or next(iter(self.identities)))
        if self.auto_marker and ("@" not in self.auto_marker or self.auto_marker in self.identities):
            raise SystemExit(f"send-as-relay: bad AUTO_MARKER {self.auto_marker!r}")
        if self.default_marker not in self.identities:
            raise SystemExit(f"send-as-relay: AUTO_DEFAULT {self.default_marker!r} is not a marker")
        self.all_markers = set(self.identities) | ({self.auto_marker} if self.auto_marker else set())


def parse_identities(spec: str) -> dict[str, str]:
    """'as.studio@x=Joe Clark <studio@x>;as.joe@x=Joe Clark <joe@x>' -> {marker: from}."""
    identities: dict[str, str] = {}
    for part in spec.split(";"):
        if not part.strip():
            continue
        marker, sep, from_header = part.partition("=")
        marker = marker.strip().lower()
        from_header = from_header.strip()
        if not sep or "@" not in marker or "@" not in email.utils.parseaddr(from_header)[1]:
            raise SystemExit(f"send-as-relay: bad IDENTITIES entry: {part!r}")
        identities[marker] = from_header
    if not identities:
        raise SystemExit("send-as-relay: IDENTITIES is empty")
    return identities


# --------------------------------------------------------------------------- message logic

def header_addresses(msg: EmailMessage, field: str) -> list[tuple[str, str]]:
    return [(name, addr) for name, addr in
            email.utils.getaddresses([str(h) for h in msg.get_all(field, [])]) if addr]


def markers_in(msg: EmailMessage, markers) -> set[str]:
    found = set()
    for field in ADDRESS_FIELDS:
        for _, addr in header_addresses(msg, field):
            if addr.lower() in markers:
                found.add(addr.lower())
    return found


def build_outgoing(raw: bytes, identities: dict[str, str], auto_marker: str = "",
                   auto_from: str = "") -> tuple[bytes, bytes, str, list[str]]:
    """Turn a marked draft into (wire bytes without Bcc, sent copy with Bcc, envelope from, rcpts).

    auto_from is the From header already chosen for the auto marker, if the draft uses it.
    """
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    markers = set(identities) | ({auto_marker} if auto_marker else set())
    found = markers_in(msg, markers)
    if not found:
        raise PermanentFailure("no marker address found")
    if len(found) > 1:
        raise PermanentFailure("more than one marker address: " + ", ".join(sorted(found)))
    marker = found.pop()
    from_header = auto_from if marker == auto_marker else identities[marker]
    if not from_header:
        raise PermanentFailure("no From address resolved for the auto marker")
    from_addr = email.utils.parseaddr(from_header)[1]

    recipients: list[str] = []
    for field in ADDRESS_FIELDS:
        keep = [(n, a) for n, a in header_addresses(msg, field) if a.lower() not in markers]
        del msg[field]
        if keep:
            msg[field] = ", ".join(email.utils.formataddr(pair) for pair in keep)
            recipients += [a for _, a in keep if a.lower() not in (r.lower() for r in recipients)]
    if not recipients:
        raise PermanentFailure("no recipients besides the marker")

    for name in list(msg.keys()):
        if name in DROP_HEADERS or name.lower().startswith(DROP_PREFIXES):
            del msg[name]
    del msg["From"]
    msg["From"] = from_header
    del msg["Message-ID"]
    msg["Message-ID"] = email.utils.make_msgid(domain=from_addr.split("@", 1)[1])
    del msg["Date"]
    msg["Date"] = email.utils.formatdate(localtime=True)

    sent_copy = msg.as_bytes(policy=email.policy.SMTP)
    wire = copy.deepcopy(msg)
    del wire["Bcc"]
    return wire.as_bytes(policy=email.policy.SMTP), sent_copy, from_addr, recipients


def summary(raw: bytes) -> str:
    """Short description for logs and alerts: subject only, never the body."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    return repr(str(msg.get("Subject", "(no subject)"))[:80])


# --------------------------------------------------------------------------- IMAP helpers

def parse_list(lines: list[bytes]) -> dict[str, str]:
    """Map special-use flags (\\Drafts, \\Sent, \\Trash, \\All) to quoted mailbox names."""
    folders: dict[str, str] = {}
    for line in lines:
        m = LIST_RE.match(line or b"")
        if not m:
            continue
        for flag in m.group("flags").split():
            if flag in (b"\\Drafts", b"\\Sent", b"\\Trash", b"\\All"):
                folders[flag.decode()[1:]] = m.group("name").decode()
    return folders


def parse_fetch(data: list) -> list[tuple[int, bytes]]:
    """imaplib FETCH response -> [(uid, literal bytes)]."""
    out = []
    for item in data:
        if isinstance(item, tuple) and len(item) == 2:
            m = FETCH_UID_RE.search(item[0])
            if m:
                out.append((int(m.group(1)), item[1]))
    return out


# --------------------------------------------------------------------------- state

class State:
    """Survives restarts so a crash between send and cleanup never sends twice."""

    def __init__(self, directory: str):
        os.makedirs(directory, mode=0o700, exist_ok=True)
        self.dir = directory
        self.path = os.path.join(directory, "state.json")
        try:
            with open(self.path) as fh:
                data = json.load(fh)
        except FileNotFoundError:
            data = {}
        self.sent: dict[str, dict] = data.get("sent", {})
        self.failed: dict[str, float] = data.get("failed", {})
        self.alerted: dict[str, float] = data.get("alerted", {})

    def copy_path(self, fp: str) -> str:
        return os.path.join(self.dir, f"sent-{fp[:16]}.eml")

    def save(self) -> None:
        cutoff = time.time() - KEEP_DAYS * 86400
        for table in (self.failed, self.alerted):
            for key in [k for k, ts in table.items() if ts < cutoff]:
                del table[key]
        for key in [k for k, v in self.sent.items() if v.get("done") and v["ts"] < cutoff]:
            del self.sent[key]
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump({"sent": self.sent, "failed": self.failed, "alerted": self.alerted}, fh)
        os.replace(tmp, self.path)


# --------------------------------------------------------------------------- the relay

class Relay:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state = State(cfg.state_dir)
        self.imap: imaplib.IMAP4_SSL | None = None
        self.folders: dict[str, str] = {}
        self.pending: dict[str, float] = {}  # draft fingerprint -> first seen unchanged
        self.last_sent_check = 0.0
        self.dry_logged: set[str] = set()
        self.started = time.time()

    # -- connections

    def connect(self) -> None:
        self.imap = imaplib.IMAP4_SSL(self.cfg.imap_host, 993,
                                      ssl_context=ssl.create_default_context(), timeout=60)
        self.imap.login(self.cfg.gmail_user, self.cfg.gmail_password)
        typ, lines = self.imap.list()
        self.folders = parse_list(lines)
        missing = {"Drafts", "Sent", "Trash"} - set(self.folders)
        if missing:
            raise SystemExit(f"send-as-relay: Gmail folders not found: {sorted(missing)}")
        log.info("IMAP connected, folders %s", self.folders)

    def disconnect(self) -> None:
        if self.imap is not None:
            try:
                self.imap.logout()
            except Exception:
                pass
        self.imap = None

    def smtp_send(self, from_addr: str, rcpts: list[str], data: bytes) -> dict:
        with smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=60) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(self.cfg.smtp_user, self.cfg.smtp_password)
            return smtp.sendmail(from_addr, rcpts, data)

    def alert(self, subject: str, body: str) -> None:
        log.warning("ALERT %s: %s", subject, body.replace("\n", " | "))
        if self.cfg.dry_run:
            return
        msg = EmailMessage()
        from_header = next(iter(self.cfg.identities.values()))
        msg["From"] = from_header
        msg["To"] = self.cfg.notify_to
        msg["Subject"] = f"[send-as-relay] {subject}"
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg["Message-ID"] = email.utils.make_msgid(
            domain=email.utils.parseaddr(from_header)[1].split("@", 1)[1])
        msg.set_content(body + "\n\n-- send-as-relay on Arthur\n")
        try:
            self.smtp_send(email.utils.parseaddr(from_header)[1], [self.cfg.notify_to],
                           msg.as_bytes(policy=email.policy.SMTP))
        except Exception as exc:  # the alert path must never take the loop down
            log.error("could not send alert: %s", exc)

    # -- drafts

    def marked_drafts(self) -> list[tuple[int, bytes]]:
        """UIDs and full bytes of drafts that carry a marker."""
        assert self.imap
        typ, data = self.imap.select(self.folders["Drafts"])
        if typ != "OK" or int(data[0]) == 0:
            return []
        typ, data = self.imap.uid("FETCH", "1:*", "(UID BODY.PEEK[HEADER.FIELDS (TO CC BCC)])")
        candidates = []
        for uid, headers in parse_fetch(data):
            msg = email.message_from_bytes(headers, policy=email.policy.default)
            if markers_in(msg, self.cfg.all_markers):
                candidates.append(uid)
        drafts = []
        for uid in candidates:
            typ, data = self.imap.uid("FETCH", str(uid), "(UID BODY.PEEK[])")
            drafts += parse_fetch(data)
        return drafts

    def process_drafts(self) -> None:
        now = time.time()
        seen = set()
        for uid, raw in self.marked_drafts():
            fp = hashlib.sha256(raw).hexdigest()
            seen.add(fp)
            if fp in self.state.sent:
                self.finish(fp, uid)  # sent before a crash or restart: only clean up
                continue
            if fp in self.state.failed or fp in self.dry_logged:
                continue
            first = self.pending.setdefault(fp, now)
            if first == now:
                log.info("marked draft %s seen, sending in %ss if unchanged",
                         summary(raw), self.cfg.quiet_seconds)
            if now - first >= self.cfg.quiet_seconds:
                self.send_draft(uid, raw, fp)
        # An edited draft gets a new fingerprint, so its timer starts again.
        self.pending = {fp: ts for fp, ts in self.pending.items() if fp in seen}
        # Sent but not filed (draft deleted by hand, or append failed earlier).
        for fp, entry in list(self.state.sent.items()):
            if not entry.get("done") and fp not in seen:
                self.finish(fp, None)

    def send_draft(self, uid: int, raw: bytes, fp: str) -> None:
        desc = summary(raw)
        auto_from = ""
        draft = email.message_from_bytes(raw, policy=email.policy.default)
        if self.cfg.auto_marker and markers_in(draft, {self.cfg.auto_marker}):
            auto_from, why = self.resolve_auto(draft)
            log.info("auto marker on %s: using %s (%s)", desc, email.utils.parseaddr(auto_from)[1], why)
        try:
            wire, sent_copy, from_addr, rcpts = build_outgoing(
                raw, self.cfg.identities, self.cfg.auto_marker, auto_from)
        except PermanentFailure as exc:
            self.fail(fp, desc, str(exc))
            return
        if self.cfg.dry_run:
            log.info("DRY RUN: would send %s from %s to %d recipient(s)", desc, from_addr, len(rcpts))
            self.pending.pop(fp, None)
            self.dry_logged.add(fp)  # memory only, so a real run later still sends it
            return
        try:
            refused = self.smtp_send(from_addr, rcpts, wire)
        except (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError) as exc:
            self.fail(fp, desc, f"SMTP server refused it: {exc}")
            return
        except smtplib.SMTPAuthenticationError as exc:
            self.fail(fp, desc, f"SMTP login failed, check SMTP_PASSWORD: {exc}")
            return
        # Anything else (network, timeout, 4xx) propagates and is retried after reconnecting.
        with open(self.state.copy_path(fp), "wb") as fh:
            fh.write(sent_copy)
        self.state.sent[fp] = {"ts": time.time(), "appended": False, "done": False}
        self.state.save()
        self.pending.pop(fp, None)
        log.info("sent %s from %s to %d recipient(s)", desc, from_addr, len(rcpts))
        if refused:
            self.alert("some recipients refused",
                       f"Draft {desc} was sent, but these addresses were refused:\n"
                       + "\n".join(f"  {a}: {r}" for a, r in refused.items()))
        self.finish(fp, uid)

    def finish(self, fp: str, uid: int | None) -> None:
        """File the sent copy in Gmail Sent, then trash the draft. Each step runs once."""
        assert self.imap
        entry = self.state.sent[fp]
        path = self.state.copy_path(fp)
        if not entry["appended"]:
            with open(path, "rb") as fh:
                typ, _ = self.imap.append(self.folders["Sent"], "(\\Seen)",
                                          imaplib.Time2Internaldate(time.time()), fh.read())
            if typ != "OK":
                raise RuntimeError("APPEND to Sent failed")
            entry["appended"] = True
            self.state.save()
        if uid is not None:
            self.imap.select(self.folders["Drafts"])
            msgid = self.draft_message_id(uid)
            typ, _ = self.imap.uid("MOVE", str(uid), self.folders["Trash"])
            if typ != "OK":
                raise RuntimeError("moving the draft to Trash failed")
            if msgid:
                self.purge_from_trash(msgid)
        entry["done"] = True
        self.state.save()
        try:
            os.remove(path)
        except FileNotFoundError:
            pass

    def resolve_auto(self, draft: EmailMessage) -> tuple[str, str]:
        """Pick the identity the replied-to message was from or sent to. Returns (From, reason)."""
        assert self.imap
        default = self.cfg.identities[self.cfg.default_marker]
        msgid_re = r"<[^<>\s\"\\]+>"
        ids = re.findall(msgid_re, str(draft.get("In-Reply-To", "")))
        ids = ids or re.findall(msgid_re, str(draft.get("References", "")))[-1:]
        if not ids:
            return default, "new message, not a reply"
        if "All" not in self.folders:
            return default, "All Mail folder not found"
        by_addr = {email.utils.parseaddr(f)[1].lower(): f for f in self.cfg.identities.values()}
        try:
            self.imap.select(self.folders["All"], readonly=True)
            typ, data = self.imap.uid("SEARCH", "HEADER", "Message-ID", f'"{ids[0]}"')
            uids = data[0].split() if typ == "OK" and data and data[0] else []
            if not uids:
                return default, "replied-to message not found"
            typ, data = self.imap.uid("FETCH", uids[-1].decode(), "(UID BODY.PEEK[HEADER.FIELDS "
                                      "(FROM TO CC DELIVERED-TO X-ORIGINAL-TO X-FORWARDED-TO)])")
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as exc:
            return default, f"lookup failed: {exc}"
        for _, headers in parse_fetch(data):
            orig = email.message_from_bytes(headers, policy=email.policy.default)
            # From first: a follow-up to your own sent mail keeps its address.
            for field in ("From", "To", "Cc", "Delivered-To", "X-Original-To", "X-Forwarded-To"):
                for _, addr in header_addresses(orig, field):
                    if addr.lower() in by_addr:
                        return by_addr[addr.lower()], f"replied-to message {field}"
        return default, "replied-to message not addressed to any identity"

    def draft_message_id(self, uid: int) -> str:
        assert self.imap
        typ, data = self.imap.uid("FETCH", str(uid), "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        for _, headers in parse_fetch(data):
            msgid = str(email.message_from_bytes(headers, policy=email.policy.default)
                        .get("Message-ID", "")).strip()
            if re.fullmatch(r"<[^<>\s\"\\]+>", msgid):
                return msgid
        return ""

    def purge_from_trash(self, msgid: str) -> None:
        """Delete the binned draft for good, or Gmail shows "1 message in Bin" on the thread."""
        assert self.imap
        try:
            self.imap.select(self.folders["Trash"])
            typ, data = self.imap.uid("SEARCH", "HEADER", "Message-ID", f'"{msgid}"')
            uids = data[0].split() if typ == "OK" and data and data[0] else []
            if uids:
                self.imap.uid("STORE", b",".join(uids).decode(), "+FLAGS", "(\\Deleted)")
                self.imap.expunge()
        except imaplib.IMAP4.error as exc:
            log.warning("draft left in Bin, could not purge it: %s", exc)

    def fail(self, fp: str, desc: str, reason: str) -> None:
        self.state.failed[fp] = time.time()
        self.state.save()
        self.pending.pop(fp, None)
        self.alert("draft NOT sent",
                   f"Draft {desc} was not sent: {reason}\n\n"
                   "It is still in Drafts. Fix it (any edit makes it a new draft) and it will be "
                   "picked up again, or remove the marker and send it another way.")

    # -- accidental sends from gmail.com

    def check_sent_folder(self) -> None:
        assert self.imap
        self.imap.select(self.folders["Sent"], readonly=True)
        since = time.strftime("%d-%b-%Y", time.gmtime(time.time() - 86400))
        typ, data = self.imap.uid("SEARCH", "SINCE", since)
        uids = data[0].split() if typ == "OK" and data and data[0] else []
        if not uids:
            return
        typ, data = self.imap.uid(
            "FETCH", b",".join(uids).decode(),
            "(UID BODY.PEEK[HEADER.FIELDS (TO CC BCC SUBJECT MESSAGE-ID DATE)])")
        for _, headers in parse_fetch(data):
            msg = email.message_from_bytes(headers, policy=email.policy.default)
            if not markers_in(msg, self.cfg.all_markers):
                continue
            key = str(msg.get("Message-ID", "")) or hashlib.sha256(headers).hexdigest()
            if key in self.state.alerted:
                continue
            self.state.alerted[key] = time.time()
            self.state.save()
            self.alert("Send was pressed: mail went out from gmail.com",
                       f"{summary(headers)} ({msg.get('Date', '')}) is in Gmail's Sent folder with "
                       "a marker address still on it, so Gmail sent it from your gmail.com address.\n"
                       "Recipients have it already. Reply from the right address if it matters.")

    # -- main loop

    def poll(self) -> None:
        self.process_drafts()
        if time.time() - self.last_sent_check >= 60:
            self.check_sent_folder()
            self.last_sent_check = time.time()

    def run(self) -> None:
        backoff = 5
        while True:
            try:
                if self.imap is None:
                    self.connect()
                self.poll()
                backoff = 5
                time.sleep(self.cfg.poll_seconds)
            except (imaplib.IMAP4.error, OSError, smtplib.SMTPException, RuntimeError) as exc:
                log.error("%s: %s; reconnecting in %ss", type(exc).__name__, exc, backoff)
                self.disconnect()
                time.sleep(backoff)
                backoff = min(backoff * 2, 600)


# --------------------------------------------------------------------------- CLI

def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    socket.setdefaulttimeout(120)
    cfg = Config(dict(os.environ))
    relay = Relay(cfg)
    if "--check" in argv:
        cfg.dry_run = True
        relay.connect()
        drafts = relay.marked_drafts()
        log.info("%d marked draft(s) in Drafts: %s", len(drafts),
                 ", ".join(summary(raw) for _, raw in drafts) or "-")
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=60) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(cfg.smtp_user, cfg.smtp_password)
        log.info("SMTP login to %s:%s OK", cfg.smtp_host, cfg.smtp_port)
        relay.disconnect()
        return 0
    if "--test-identities" in argv:
        for marker, from_header in cfg.identities.items():
            msg = EmailMessage()
            msg["From"] = from_header
            msg["To"] = cfg.notify_to
            msg["Subject"] = f"send-as-relay test from {email.utils.parseaddr(from_header)[1]}"
            msg["Date"] = email.utils.formatdate(localtime=True)
            msg.set_content(f"Test of the {marker} identity. Check From, and that DKIM and DMARC pass "
                            "(Show original in Gmail).\n")
            relay.smtp_send(email.utils.parseaddr(from_header)[1], [cfg.notify_to],
                            msg.as_bytes(policy=email.policy.SMTP))
            log.info("sent test from %s", from_header)
        return 0
    log.info("starting%s: %d identities%s, quiet %ss, poll %ss",
             " in DRY RUN" if cfg.dry_run else "", len(cfg.identities),
             f", auto marker {cfg.auto_marker}" if cfg.auto_marker else "",
             cfg.quiet_seconds, cfg.poll_seconds)
    relay.run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

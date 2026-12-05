"""Tests for send_as_relay. Run: python3 -m unittest test_send_as_relay (no network used)."""
import email
import email.policy
import os
import re
import smtplib
import tempfile
import unittest
from unittest import mock

import send_as_relay as r

IDS = r.parse_identities(
    "as.studio@joeclark.photo=Joe Clark <studio@joeclark.photo>;"
    "as.billing@joeclark.photo=Joe Clark Billing <billing@joeclark.photo>;"
    "as.joe@joeclark.photo=Joe Clark <joe@joeclark.photo>")

REPLY_DRAFT = (
    b"MIME-Version: 1.0\r\n"
    b"Date: Tue, 1 Dec 2026 10:00:00 +0100\r\n"
    b"References: <orig@client.example>\r\n"
    b"In-Reply-To: <orig@client.example>\r\n"
    b"Message-ID: <draft123@mail.gmail.com>\r\n"
    b"Subject: Re: Shoot on Friday\r\n"
    b"From: Joe <joe.example@gmail.com>\r\n"
    b"To: Client <client@client.example>\r\n"
    b"Cc: Assistant <asst@client.example>\r\n"
    b"Bcc: \"Send as studio\" <AS.Studio@joeclark.photo>, me@elsewhere.example\r\n"
    b"Content-Type: multipart/mixed; boundary=\"b1\"\r\n\r\n"
    b"--b1\r\nContent-Type: text/plain; charset=\"UTF-8\"\r\n\r\nFriday works. Gr\xc3\xbc\xc3\x9fe\r\n"
    b"--b1\r\nContent-Type: application/pdf; name=\"quote.pdf\"\r\n"
    b"Content-Disposition: attachment; filename=\"quote.pdf\"\r\n"
    b"Content-Transfer-Encoding: base64\r\n\r\nJVBERi0xLjQK\r\n--b1--\r\n")


def parse(b):
    return email.message_from_bytes(b, policy=email.policy.default)


class BuildOutgoing(unittest.TestCase):
    def test_reply_with_marker_in_bcc(self):
        wire, sent, frm, rcpts = r.build_outgoing(REPLY_DRAFT, IDS)
        w, s = parse(wire), parse(sent)
        self.assertEqual(frm, "studio@joeclark.photo")
        self.assertEqual(str(w["From"]), "Joe Clark <studio@joeclark.photo>")
        self.assertEqual(rcpts, ["client@client.example", "asst@client.example", "me@elsewhere.example"])
        self.assertIsNone(w["Bcc"])  # Bcc never goes on the wire
        self.assertEqual(str(s["Bcc"]), "me@elsewhere.example")  # but stays on the Sent copy
        self.assertNotIn(b"as.studio", wire.lower())
        self.assertNotIn(b"as.studio", sent.lower())
        self.assertEqual(str(w["In-Reply-To"]), "<orig@client.example>")  # threading kept
        self.assertTrue(str(w["Message-ID"]).endswith("@joeclark.photo>"))
        self.assertIn(b"JVBERi0xLjQK", wire)  # attachment intact
        self.assertIn("Grüße", w.get_body(("plain",)).get_content())
        self.assertTrue(wire.endswith(b"\r\n") and b"\n" not in wire.replace(b"\r\n", b""))

    def test_marker_in_to_only_recipient_fails(self):
        raw = b"From: a@gmail.com\r\nTo: as.joe@joeclark.photo\r\nSubject: x\r\n\r\nhi\r\n"
        with self.assertRaisesRegex(r.PermanentFailure, "no recipients"):
            r.build_outgoing(raw, IDS)

    def test_two_markers_fail(self):
        raw = (b"From: a@gmail.com\r\nTo: x@y.example, as.joe@joeclark.photo\r\n"
               b"Cc: as.billing@joeclark.photo\r\nSubject: x\r\n\r\nhi\r\n")
        with self.assertRaisesRegex(r.PermanentFailure, "more than one"):
            r.build_outgoing(raw, IDS)

    def test_billing_identity_in_cc(self):
        raw = (b"From: a@gmail.com\r\nTo: x@y.example\r\nCc: as.billing@joeclark.photo\r\n"
               b"Subject: Invoice\r\n\r\nhi\r\n")
        wire, _, frm, rcpts = r.build_outgoing(raw, IDS)
        self.assertEqual(frm, "billing@joeclark.photo")
        self.assertEqual(rcpts, ["x@y.example"])
        self.assertIsNone(parse(wire)["Cc"])

    def test_parse_list(self):
        lines = [b'(\\HasNoChildren) "/" "INBOX"',
                 b'(\\Drafts \\HasNoChildren) "/" "[Gmail]/Entw&APw-rfe"',
                 b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"',
                 b'(\\HasNoChildren \\Trash) "/" "[Gmail]/Bin"']
        self.assertEqual(r.parse_list(lines), {"Drafts": '"[Gmail]/Entw&APw-rfe"',
                                               "Sent": '"[Gmail]/Sent Mail"',
                                               "Trash": '"[Gmail]/Bin"'})


class FakeIMAP:
    """Just enough of Gmail's IMAP, with imaplib's response shapes."""

    def __init__(self):
        self.boxes = {"D": {}, "S": {}, "T": {}, "A": {}, "INBOX": {}}
        self.next_uid = 100
        self.selected = None
        self.fail_append = False
        self.deleted = set()
        self.body_fetches = 0

    def login(self, user, password):
        return "OK", [None]

    def logout(self):
        return "BYE", [None]

    def response(self, code):
        return code, [b"7"]

    def expunge(self):
        for box, u in list(self.deleted):
            if box == self.selected:
                self.boxes[box].pop(u, None)
                self.deleted.discard((box, u))
        return "OK", [None]

    def add(self, box, raw):
        self.next_uid += 1
        self.boxes[box][self.next_uid] = raw
        return self.next_uid

    def select(self, name, readonly=False):
        self.selected = {'"D"': "D", '"S"': "S", '"T"': "T", '"A"': "A"}[name]
        return "OK", [str(len(self.boxes[self.selected])).encode()]

    def uid(self, cmd, *args):
        box = self.boxes[self.selected]
        if cmd == "SEARCH":
            if args[0] == "HEADER":
                want = args[2].strip('"')
                return "OK", [b" ".join(str(u).encode() for u, raw in box.items()
                                        if str(parse(raw)["Message-ID"]) == want)]
            return "OK", [b" ".join(str(u).encode() for u in box)]
        if cmd == "STORE":
            self.deleted |= {(self.selected, int(u)) for u in args[0].split(",")}
            return "OK", [None]
        if cmd == "FETCH":
            uids = list(box) if args[0] == "1:*" else [int(u) for u in args[0].split(",")]
            out = []
            for i, u in enumerate(uids):
                raw = box[u]
                self.body_fetches += "BODY.PEEK[]" in args[1]
                if "HEADER.FIELDS" in args[1]:
                    wanted = re.search(r"\(([A-Z -]+)\)\]", args[1]).group(1).split()
                    wanted = ["Message-ID" if w == "MESSAGE-ID" else w for w in wanted]
                    msg = parse(raw)
                    raw = b"".join(f"{k}: {msg[k]}\r\n".encode() for k in wanted if msg[k]) + b"\r\n"
                out += [(f"{i + 1} (UID {u} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
            return "OK", out
        if cmd == "MOVE":
            raw = box.pop(int(args[0]))
            self.add({'"T"': "T"}[args[1]], raw)
            return "OK", [None]
        raise AssertionError(cmd)

    def append(self, name, flags, date, raw):
        if self.fail_append:
            return "NO", [b"fail"]
        self.add(name.strip('"'), raw)
        return "OK", [None]


def make_relay(tmp, **env):
    base = {"GMAIL_USER": "joe.example@gmail.com", "GMAIL_APP_PASSWORD": "abcd efgh",
            "SMTP_USER": "studio@joeclark.photo", "SMTP_PASSWORD": "x", "QUIET_SECONDS": "60",
            "STATE_DIR": tmp, "IDENTITIES": ";".join(f"{k}={v}" for k, v in IDS.items()),
            "AUTO_MARKER": "as.reply@joeclark.photo", "AUTO_DEFAULT": "as.studio@joeclark.photo"}
    base.update(env)
    relay = r.Relay(r.Config(base))
    relay.imap = FakeIMAP()
    relay.folders = {"Drafts": '"D"', "Sent": '"S"', "Trash": '"T"', "All": '"A"'}
    relay.sent_mail = []
    relay.smtp_error = None  # raised by sendmail, after the server took the mail if accepted=True
    relay.smtp_accepted = False
    relay.smtp_login_error = None
    relay.quit_error = None
    relay.smtp_connect = lambda: FakeSMTP(relay)
    return relay


class FakeSMTP:
    def __init__(self, relay):
        if relay.smtp_login_error:
            raise relay.smtp_login_error
        self.relay = relay

    def sendmail(self, frm, rcpts, data):
        error = None if b"[send-as-relay]" in data else self.relay.smtp_error  # alerts always go
        if error and not self.relay.smtp_accepted:
            raise error
        self.relay.sent_mail.append((frm, rcpts, data))
        if error:
            raise error
        return {}

    def quit(self):
        if self.relay.quit_error:
            raise self.relay.quit_error

    def close(self):
        pass


def alerts(relay):
    return [data for _, _, data in relay.sent_mail if b"[send-as-relay]" in data]


class RelayFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.clock = 1000.0
        patcher = mock.patch.object(r.time, "time", lambda: self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_waits_for_quiet_period_then_sends_files_and_trashes(self):
        relay = make_relay(self.tmp)
        imap = relay.imap
        imap.add("D", b"From: a@gmail.com\r\nTo: x@y.example\r\nSubject: unmarked\r\n\r\nhi\r\n")
        imap.add("D", REPLY_DRAFT)
        relay.process_drafts()
        self.assertEqual(relay.sent_mail, [])
        self.clock += 59
        relay.process_drafts()
        self.assertEqual(relay.sent_mail, [])
        self.clock += 2
        relay.process_drafts()
        self.assertEqual(len(relay.sent_mail), 1)
        self.assertEqual(len(imap.boxes["D"]), 1)  # unmarked draft untouched
        self.assertEqual(len(imap.boxes["S"]), 1)
        self.assertEqual(len(imap.boxes["T"]), 0)  # purged, not left in the Bin
        relay.process_drafts()
        self.assertEqual(len(relay.sent_mail), 1)  # never twice

    def test_edit_restarts_timer(self):
        relay = make_relay(self.tmp)
        uid = relay.imap.add("D", REPLY_DRAFT)
        relay.process_drafts()
        self.clock += 50
        del relay.imap.boxes["D"][uid]
        relay.imap.add("D", REPLY_DRAFT.replace(b"Friday works.", b"Friday works well."))
        relay.process_drafts()
        self.clock += 50
        relay.process_drafts()
        self.assertEqual(relay.sent_mail, [])
        self.clock += 11
        relay.process_drafts()
        self.assertEqual(len(relay.sent_mail), 1)

    def test_append_failure_then_restart_does_not_resend(self):
        relay = make_relay(self.tmp)
        relay.imap.add("D", REPLY_DRAFT)
        relay.imap.fail_append = True
        relay.process_drafts()
        self.clock += 61
        with self.assertRaises(RuntimeError):
            relay.process_drafts()
        self.assertEqual(len(relay.sent_mail), 1)
        # Simulate a restart: new process, same state dir and mailbox.
        imap = relay.imap
        imap.fail_append = False
        relay2 = make_relay(self.tmp)
        relay2.imap = imap
        relay2.process_drafts()
        self.assertEqual(relay2.sent_mail, [])
        self.assertEqual(len(imap.boxes["S"]), 1)
        self.assertEqual(len(imap.boxes["D"]), 0)

    def test_dry_run_sends_nothing_and_leaves_no_state(self):
        relay = make_relay(self.tmp, DRY_RUN="1")
        relay.imap.add("D", REPLY_DRAFT)
        relay.process_drafts()
        self.clock += 61
        relay.process_drafts()
        self.assertEqual(relay.sent_mail, [])
        self.assertEqual(len(relay.imap.boxes["D"]), 1)
        self.assertEqual(relay.state.failed, {})

    def test_permanent_failure_alerts_once(self):
        relay = make_relay(self.tmp)
        relay.imap.add("D", b"From: a@gmail.com\r\nTo: as.joe@joeclark.photo\r\nSubject: x\r\n\r\nhi\r\n")
        relay.process_drafts()
        self.clock += 61
        relay.process_drafts()
        relay.process_drafts()
        self.assertEqual(len(relay.sent_mail), 1)  # just the alert
        self.assertIn(b"draft NOT sent", relay.sent_mail[0][2])
        self.assertEqual(relay.sent_mail[0][1], ["joe.example@gmail.com"])

    # -- at most once (fix 1)

    def send_after_quiet(self, relay):
        relay.process_drafts()
        self.clock += 61
        relay.process_drafts()

    def test_quit_failure_after_accepted_mail_counts_as_sent(self):
        relay = make_relay(self.tmp)
        relay.imap.add("D", REPLY_DRAFT)
        relay.quit_error = smtplib.SMTPServerDisconnected("gone")
        self.send_after_quiet(relay)
        relay.process_drafts()
        self.assertEqual(len(relay.sent_mail), 1)
        self.assertEqual(alerts(relay), [])
        self.assertEqual(len(relay.imap.boxes["S"]), 1)
        self.assertEqual(len(relay.imap.boxes["D"]), 0)

    def test_no_answer_after_data_alerts_and_never_retries(self):
        relay = make_relay(self.tmp)
        relay.imap.add("D", REPLY_DRAFT)
        relay.smtp_error, relay.smtp_accepted = TimeoutError("timed out"), True
        self.send_after_quiet(relay)
        self.clock += 3600
        relay.process_drafts()
        relay2 = make_relay(self.tmp)  # and not after a restart either
        relay2.imap = relay.imap
        relay2.process_drafts()
        self.clock += 61
        relay2.process_drafts()
        self.assertEqual(len(relay.sent_mail) - len(alerts(relay)), 1)
        self.assertEqual(relay2.sent_mail, [])
        self.assertIn(b"MAY have been sent", alerts(relay)[0])
        self.assertEqual(len(alerts(relay)), 1)
        self.assertEqual(len(relay.imap.boxes["D"]), 1)  # left for Joe, not filed as sent
        self.assertEqual(len(relay.imap.boxes["S"]), 0)
        self.assertEqual(os.listdir(self.tmp), ["state.json"])

    def test_crash_during_send_alerts_on_restart_and_never_retries(self):
        relay = make_relay(self.tmp)
        relay.imap.add("D", REPLY_DRAFT)
        relay.smtp_error = KeyboardInterrupt()  # the process dies inside sendmail
        with self.assertRaises(KeyboardInterrupt):
            self.send_after_quiet(relay)
        relay2 = make_relay(self.tmp)
        relay2.imap = relay.imap
        relay2.process_drafts()
        self.clock += 61
        relay2.process_drafts()
        self.assertEqual(len(alerts(relay2)), 1)
        self.assertIn(b"MAY have been sent", alerts(relay2)[0])
        self.assertEqual(len(relay2.sent_mail), 1)  # just the alert
        self.assertEqual(len(relay.imap.boxes["D"]), 1)

    def test_temporary_refusal_says_so_and_is_not_retried(self):
        relay = make_relay(self.tmp)
        relay.imap.add("D", REPLY_DRAFT)
        relay.smtp_error = smtplib.SMTPDataError(451, b"try later")
        self.send_after_quiet(relay)
        self.clock += 61
        relay.process_drafts()
        self.assertEqual(len(relay.sent_mail), 1)  # just the alert
        self.assertIn(b"draft NOT sent", alerts(relay)[0])
        self.assertIn(b"(temporary)", alerts(relay)[0])
        self.assertEqual(relay.state.sent, {})

    # -- bodies fetched only to send (fix 3)

    def test_waiting_and_failed_drafts_fetch_headers_only(self):
        relay = make_relay(self.tmp)
        relay.imap.add("D", REPLY_DRAFT)
        relay.imap.add("D", b"From: a@gmail.com\r\nTo: as.joe@joeclark.photo\r\nSubject: x\r\n\r\nhi\r\n")
        relay.process_drafts()
        self.clock += 30
        relay.process_drafts()
        self.assertEqual(relay.imap.body_fetches, 0)
        self.clock += 31
        relay.process_drafts()  # both due: the good one is sent, the bad one fails
        self.assertEqual(relay.imap.body_fetches, 2)
        for _ in range(5):
            self.clock += 20
            relay.process_drafts()
        self.assertEqual(relay.imap.body_fetches, 2)

    # -- SMTP login failure is the service's fault (fix 4)

    def test_smtp_login_failure_marks_nothing_failed_and_sends_later(self):
        relay = make_relay(self.tmp)
        relay.imap.add("D", REPLY_DRAFT)
        relay.smtp_login_error = smtplib.SMTPAuthenticationError(535, b"bad password")
        relay.process_drafts()
        self.clock += 61
        with self.assertRaises(smtplib.SMTPAuthenticationError):
            relay.process_drafts()
        self.assertEqual((relay.state.failed, relay.state.sent), ({}, {}))
        relay.smtp_login_error = None
        relay.process_drafts()
        self.assertEqual(len(relay.sent_mail), 1)

    def test_alert_falls_back_to_inbox_when_smtp_is_down(self):
        relay = make_relay(self.tmp)
        relay.smtp_login_error = smtplib.SMTPAuthenticationError(535, b"bad password")
        imap = relay.imap
        with mock.patch.object(r.imaplib, "IMAP4_SSL", lambda *a, **k: imap):
            relay.alert("test", "body")
        self.assertEqual(len(imap.boxes["INBOX"]), 1)
        self.assertIn(b"[send-as-relay] test", next(iter(imap.boxes["INBOX"].values())))

    # -- failed drafts stay failed while they exist (fix 5)

    def test_failed_draft_kept_while_draft_exists(self):
        relay = make_relay(self.tmp)
        relay.imap.add("D", b"From: a@gmail.com\r\nTo: as.joe@joeclark.photo\r\nSubject: x\r\n\r\nhi\r\n")
        self.send_after_quiet(relay)
        imap = relay.imap
        for _ in range(4):  # 160 days of daily-ish polling, with restarts
            self.clock += 40 * 86400
            relay = make_relay(self.tmp)
            relay.imap = imap
            relay.process_drafts()
            self.clock += 61
            relay.process_drafts()
            relay.state.save()
        self.assertEqual(len(relay.state.failed), 1)
        self.assertEqual(relay.sent_mail, [])  # never sent, no second alert

    # -- liveness (fix 6)

    def test_down_alert_once_after_15_minutes_then_recovery_and_heartbeat(self):
        relay = make_relay(self.tmp, HEARTBEAT_URL="https://hc.example/ping")
        relay.connect = relay.disconnect = lambda: None
        good_poll = relay.poll
        relay.poll = mock.Mock(side_effect=OSError("network down"))
        with mock.patch.object(r.urllib.request, "urlopen") as ping:
            waits = []
            for _ in range(9):  # 5 + 10 + ... + 320 s: the 9th tick is past 15 minutes
                waits.append(relay.tick())
                self.clock += waits[-1]
            self.assertEqual(waits[:4], [5, 10, 20, 40])
            self.assertEqual(len(alerts(relay)), 1)
            self.assertIn(b"relay is DOWN", alerts(relay)[0])
            ping.assert_not_called()
            relay.poll = good_poll
            self.assertEqual(relay.tick(), relay.cfg.poll_seconds)
            self.assertIn(b"working again", alerts(relay)[1])
            ping.assert_called_once()
            relay.tick()
            self.clock += 61
            relay.tick()
            self.assertEqual(ping.call_count, 2)  # at most one ping a minute
        self.assertEqual(len(alerts(relay)), 2)

    def test_accidental_send_is_flagged_once(self):
        relay = make_relay(self.tmp)
        relay.imap.add("S", REPLY_DRAFT)  # Gmail sent it with the marker still on
        relay.imap.add("S", b"From: a@gmail.com\r\nTo: x@y.example\r\nSubject: fine\r\n\r\nhi\r\n")
        relay.check_sent_folder()
        relay.check_sent_folder()
        self.assertEqual(len(relay.sent_mail), 1)
        self.assertIn(b"Send was pressed", relay.sent_mail[0][2])


def reply_draft(to_id, marker="as.reply@joeclark.photo"):
    return (f"From: me@gmail.com\r\nTo: client@client.example\r\nBcc: {marker}\r\n"
            f"In-Reply-To: {to_id}\r\nReferences: <older@x> {to_id}\r\n"
            "Message-ID: <d1@mail.gmail.com>\r\nSubject: Re: Invoice\r\n\r\nThanks\r\n").encode()


class AutoMarker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.clock = 1000.0
        patcher = mock.patch.object(r.time, "time", lambda: self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, relay, raw):
        relay.imap.add("D", raw)
        relay.process_drafts()
        self.clock += 91
        relay.process_drafts()
        self.assertEqual(len(relay.sent_mail), 1)
        return relay.sent_mail[0]

    def test_reply_to_forwarded_mail_sent_to_billing(self):
        relay = make_relay(self.tmp)
        relay.imap.add("A", b"From: Client <client@client.example>\r\n"
                            b"To: Joe <Billing@joeclark.photo>\r\n"
                            b"Delivered-To: me@gmail.com\r\nMessage-ID: <inv1@client.example>\r\n"
                            b"Subject: Invoice\r\n\r\nx\r\n")
        frm, rcpts, wire = self.send(relay, reply_draft("<inv1@client.example>"))
        self.assertEqual(frm, "billing@joeclark.photo")
        self.assertEqual(rcpts, ["client@client.example"])
        self.assertNotIn(b"as.reply", wire)
        self.assertEqual(len(relay.imap.boxes["S"]), 1)
        self.assertNotIn(b"as.reply", next(iter(relay.imap.boxes["S"].values())))

    def test_follow_up_to_own_sent_mail_keeps_its_address(self):
        relay = make_relay(self.tmp)
        relay.imap.add("A", b"From: Joe Clark <joe@joeclark.photo>\r\nTo: client@client.example\r\n"
                            b"Message-ID: <mine@joeclark.photo>\r\nSubject: Hi\r\n\r\nx\r\n")
        frm, _, _ = self.send(relay, reply_draft("<mine@joeclark.photo>"))
        self.assertEqual(frm, "joe@joeclark.photo")

    def test_new_message_falls_back_to_default(self):
        relay = make_relay(self.tmp)
        raw = (b"From: me@gmail.com\r\nTo: new@client.example\r\nCc: as.reply@joeclark.photo\r\n"
               b"Subject: Hello\r\n\r\nx\r\n")
        frm, rcpts, _ = self.send(relay, raw)
        self.assertEqual((frm, rcpts), ("studio@joeclark.photo", ["new@client.example"]))

    def test_unknown_original_falls_back_to_default(self):
        relay = make_relay(self.tmp)
        frm, _, _ = self.send(relay, reply_draft("<gone@client.example>"))
        self.assertEqual(frm, "studio@joeclark.photo")

    def test_original_to_gmail_only_falls_back_to_default(self):
        relay = make_relay(self.tmp)
        relay.imap.add("A", b"From: a@b.example\r\nTo: me@gmail.com\r\n"
                            b"Message-ID: <p@b.example>\r\nSubject: s\r\n\r\nx\r\n")
        frm, _, _ = self.send(relay, reply_draft("<p@b.example>"))
        self.assertEqual(frm, "studio@joeclark.photo")

    def test_explicit_marker_wins_and_auto_plus_explicit_fails(self):
        relay = make_relay(self.tmp)
        frm, _, _ = self.send(relay, reply_draft("<x@y>", marker="as.joe@joeclark.photo"))
        self.assertEqual(frm, "joe@joeclark.photo")
        raw = reply_draft("<x@y>").replace(b"Bcc: as.reply", b"Cc: as.joe@joeclark.photo\r\nBcc: as.reply")
        with self.assertRaisesRegex(r.PermanentFailure, "more than one"):
            r.build_outgoing(raw, IDS, "as.reply@joeclark.photo", "x <studio@joeclark.photo>")

    def test_accidental_send_with_auto_marker_is_flagged(self):
        relay = make_relay(self.tmp)
        relay.imap.add("S", reply_draft("<x@y>"))
        relay.check_sent_folder()
        self.assertIn(b"Send was pressed", relay.sent_mail[0][2])

    def test_auto_marker_off_by_default(self):
        cfg = r.Config({"GMAIL_USER": "u", "GMAIL_APP_PASSWORD": "p", "SMTP_USER": "s",
                        "SMTP_PASSWORD": "p", "IDENTITIES": "as.a@x=A <a@x>"})
        self.assertEqual((cfg.auto_marker, cfg.all_markers), ("", {"as.a@x"}))


if __name__ == "__main__":
    unittest.main()

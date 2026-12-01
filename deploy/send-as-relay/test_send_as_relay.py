"""Tests for send_as_relay. Run: python3 -m unittest test_send_as_relay (no network used)."""
import email
import email.policy
import re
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
        self.boxes = {"D": {}, "S": {}, "T": {}}
        self.next_uid = 100
        self.selected = None
        self.fail_append = False
        self.deleted = set()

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
        self.selected = {'"D"': "D", '"S"': "S", '"T"': "T"}[name]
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
            "STATE_DIR": tmp, "IDENTITIES": ";".join(f"{k}={v}" for k, v in IDS.items())}
    base.update(env)
    relay = r.Relay(r.Config(base))
    relay.imap = FakeIMAP()
    relay.folders = {"Drafts": '"D"', "Sent": '"S"', "Trash": '"T"'}
    relay.sent_mail = []
    relay.smtp_send = lambda frm, rcpts, data: relay.sent_mail.append((frm, rcpts, data)) or {}
    return relay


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

    def test_accidental_send_is_flagged_once(self):
        relay = make_relay(self.tmp)
        relay.imap.add("S", REPLY_DRAFT)  # Gmail sent it with the marker still on
        relay.imap.add("S", b"From: a@gmail.com\r\nTo: x@y.example\r\nSubject: fine\r\n\r\nhi\r\n")
        relay.check_sent_folder()
        relay.check_sent_folder()
        self.assertEqual(len(relay.sent_mail), 1)
        self.assertIn(b"Send was pressed", relay.sent_mail[0][2])


if __name__ == "__main__":
    unittest.main()

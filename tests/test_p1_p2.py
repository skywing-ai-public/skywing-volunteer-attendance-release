import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from sva.app import Attendance, create_app
from sva.production import valid_admin_password

UTC = timezone.utc


class ConstructionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "attendance.sqlite3"
        self.now = datetime(2026, 11, 29, 1, 0, tzinfo=UTC)
        self.replies = []
        self.service = Attendance(self.db, channel_secret=b"secret",
                                  reply=lambda token, text: self.replies.append((token, text)),
                                  clock=lambda: self.now)
        self.volunteer_id = self.service.add_volunteer("Test Volunteer")
        with closing(self.service.connect()) as db:
            db.execute("UPDATE volunteers SET line_user_id='U-test' WHERE id=?", (self.volunteer_id,))

    def tearDown(self):
        self.tmp.cleanup()

    def event(self, eid, action="checkin", **extra):
        return {"type": "postback", "webhookEventId": eid, "replyToken": "r-"+eid,
                "mode": "active", "timestamp": int(self.now.timestamp()*1000),
                "source": {"type": "user", "userId": "U-test"},
                "postback": {"data": action}, **extra}

    def send(self, events):
        body = json.dumps({"events": events}).encode()
        sig = base64.b64encode(hmac.digest(b"secret", body, "sha256")).decode()
        app = create_app(db_path=self.db, channel_secret=b"secret", reply=self.service.reply, clock=lambda: self.now)
        return TestClient(app).post("/webhook", content=body, headers={"X-Line-Signature": sig})

    def test_roster_binding_concurrent_and_normalized(self):
        vid = self.service.add_volunteer("示例義工", child_class="305", seat="12")
        barrier = threading.Barrier(2)
        outcomes = []
        def claim(index):
            barrier.wait()
            _, reply = self.service.process_event(self.event(f"bind-{index}", type="message",
                source={"type":"user", "userId":f"U-claim-{index}"},
                message={"type":"text", "text":" 示例義工　３０５　０１２ "}))
            outcomes.append(reply)
        threads = [threading.Thread(target=claim, args=(index,)) for index in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertEqual(sum(reply.startswith("LINE 帳號綁定成功") for reply in outcomes), 1)
        with closing(self.service.connect()) as db:
            self.assertTrue(db.execute("SELECT line_user_id FROM volunteers WHERE id=?", (vid,)).fetchone()[0])

    def test_roster_binding_rejects_ambiguous_disabled_and_mismatch(self):
        self.service.add_volunteer("測試甲", child_class="305", seat="12")
        with closing(self.service.connect()) as db:
            db.execute("DROP TRIGGER roster_identity_insert")
        self.service.add_volunteer("測試甲", child_class="305", seat="12")
        self.service.initialize()
        disabled = self.service.add_volunteer("測試乙", child_class="305", seat="13")
        self.service.set_active(disabled, False)
        for i, value in enumerate(("測試甲 305 12", "測試乙 305 13", "測試丙 305 14")):
            _, reply = self.service.process_event(self.event(f"reject-{i}", type="message",
                source={"type":"user", "userId":"U-new"}, message={"type":"text", "text":value}))
            self.assertIn("無法完成", reply)

    def test_signed_binding_matches_chinese_and_english_roster_once(self):
        fixtures = (
            ("測試甲", "測試甲　０３０５　０１２"),
            ("Synthetic Person", "  synthetic  PERSON  0305  012 "),
        )
        for index, (name, message) in enumerate(fixtures):
            event = self.event(f"bind-{index}", type="message",
                source={"type": "user", "userId": f"U-synthetic-{index}"},
                message={"type": "text", "text": message})
            self.assertEqual(self.send([event]).status_code, 200)
            self.assertIn("無法完成", self.replies[-1][1])
            self.service.add_volunteer(name, child_class="305", seat="12")
            event["webhookEventId"] += "-retry"
            self.assertEqual(self.send([event, event]).status_code, 200)
            self.assertTrue(self.replies[-1][1].startswith("LINE 帳號綁定成功。"))
        self.assertEqual(len(self.replies), 4)

    def test_signed_binding_guidance_and_already_bound_messages(self):
        stranger = {"type": "user", "userId": "synthetic-stranger"}
        follow = self.event("follow-guide", type="follow", source=stranger)
        missing = self.event("postback-guide", source=stranger)
        self.assertEqual(self.send([follow, missing]).status_code, 200)
        for _, reply in self.replies:
            self.assertIn("姓名 空格 班級 空格 座號", reply)
            self.assertIn("示例義工 104 17", reply)
            self.assertIn("義工出勤", reply)
        malformed = self.event("no-spaces", type="message", source=stranger,
                               message={"type": "text", "text": "合成10417"})
        self.assertEqual(self.send([malformed]).status_code, 200)
        self.assertIn("格式不正確", self.replies[-1][1])
        already = self.event("already-bound", type="message", message={"type": "text", "text": "你好"})
        self.assertEqual(self.send([already]).status_code, 200)
        self.assertIn("已綁定", self.replies[-1][1])
        self.assertIn("義工出勤", self.replies[-1][1])

    def test_group_default_consistency_and_open_checkout_after_disable_or_group_change(self):
        with self.assertRaises(ValueError): self.service.add_volunteer("Bad", ["reading"], "reading")
        self.service.set_group_enabled("reading", True)
        self.service.set_active(self.volunteer_id, False)
        self.service.process_event(self.event("disabled-checkin"))
        with closing(self.service.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)
        self.service.set_active(self.volunteer_id, True)
        self.service.set_memberships(self.volunteer_id, ["administration", "reading"], "administration")
        self.service.process_event(self.event("open"))
        self.service.set_memberships(self.volunteer_id, ["administration", "reading"], "reading")
        self.service.set_active(self.volunteer_id, False)
        self.now += timedelta(minutes=1)
        _, reply = self.service.process_event(self.event("out", "checkout"))
        self.assertIn("簽退成功", reply)
        with closing(self.service.connect()) as db:
            row = db.execute("SELECT group_id,status,duration_seconds FROM sessions").fetchone()
            self.assertEqual(tuple(row), ("administration", "complete", 60))

    def test_signature_active_guard_malformed_and_empty_verify(self):
        app = create_app(db_path=self.db, channel_secret=b"secret", clock=lambda: self.now)
        c = TestClient(app)
        self.assertEqual(c.post("/webhook", content=b'{"events":[]}', headers={"X-Line-Signature":"bad"}).status_code, 403)
        body = b'{"events":[]}'
        signature = base64.b64encode(hmac.digest(b"secret", body, "sha256")).decode()
        headers = {"X-Line-Signature":signature}
        self.assertEqual(c.post("/webhook", content=body, headers=headers).status_code, 200)
        bad_signature = base64.b64encode(hmac.digest(b"secret", b"[", "sha256")).decode()
        self.assertEqual(c.post("/webhook", content=b"[", headers={"X-Line-Signature":bad_signature}).status_code, 400)
        standby = self.event("standby", mode="standby")
        self.send([standby])
        with closing(self.service.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT outcome FROM webhook_events WHERE event_id='standby'").fetchone()[0], "inactive_mode")
        malformed = {"type":"postback","webhookEventId":"malformed-shape","mode":"active",
                     "timestamp":int(self.now.timestamp()*1000),"source":[],"postback":[]}
        self.assertEqual(self.send([malformed]).status_code, 200)

    def test_true_concurrent_first_checkins_and_duplicate_event(self):
        barrier, errors = threading.Barrier(2), []
        def run(eid):
            try:
                barrier.wait()
                self.service.process_event(self.event(eid))
            except Exception as exc: errors.append(exc)
        threads = [threading.Thread(target=run, args=(f"race-{i}",)) for i in range(2)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.service.process_event(self.event("dupe"))
        self.service.process_event(self.event("dupe"))
        with closing(self.service.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions WHERE status='open'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM webhook_events WHERE event_id='dupe'").fetchone()[0], 1)
        self.assertEqual(errors, [])

    def test_delayed_future_out_of_order_events_and_month_boundaries(self):
        self.service.process_event(self.event("in"))
        old = self.event("old-out", "checkout", timestamp=int((self.now-timedelta(minutes=11)).timestamp()*1000))
        self.service.process_event(old)
        future = self.event("future-out", "checkout", timestamp=int((self.now+timedelta(minutes=6)).timestamp()*1000))
        self.service.process_event(future)
        self.now += timedelta(minutes=2)
        reverse = self.event("reverse-out", "checkout", timestamp=int((self.now-timedelta(minutes=3)).timestamp()*1000))
        self.service.process_event(reverse)
        with closing(self.service.connect()) as db:
            self.assertEqual(db.execute("SELECT outcome FROM webhook_events WHERE event_id='reverse-out'").fetchone()[0], "out_of_order")
            self.assertEqual(db.execute("SELECT status,checked_out_at FROM sessions").fetchone()[:], ("open", None))
        self.now += timedelta(days=1)
        self.service.process_event(self.event("next-day"))
        with closing(self.service.connect()) as db:
            rows = db.execute("SELECT status,checked_out_at,duration_seconds,exception_detected_at FROM sessions ORDER BY id").fetchall()
            self.assertEqual(rows[0][0], "overnight_exception")
            self.assertIsNone(rows[0][1]); self.assertIsNone(rows[0][2]); self.assertIsNotNone(rows[0][3])
            self.assertEqual(rows[1][0], "open")

    def test_checkout_exact_seconds_monthly_exclusive_bound(self):
        self.service.process_event(self.event("in"))
        self.now += timedelta(hours=1, seconds=37)
        _, reply = self.service.process_event(self.event("out", "checkout"))
        self.assertIn("1.01", reply)
        month_end = datetime(2026, 12, 1, 0, 0, tzinfo=self.service.zone).astimezone(UTC)
        with closing(self.service.connect()) as db:
            self.assertEqual(self.service.monthly_seconds(db, self.volunteer_id, (month_end-timedelta(seconds=1)).astimezone(self.service.zone)), 3637)
            db.execute("INSERT INTO sessions(volunteer_id,group_id,checked_in_at,checked_out_at,duration_seconds,status) VALUES(?,?,?,?,?,'complete')",
                       (self.volunteer_id, "administration", (month_end-timedelta(hours=1)).isoformat(), month_end.isoformat(), 99))
            self.assertEqual(self.service.monthly_seconds(db, self.volunteer_id, (month_end-timedelta(seconds=1)).astimezone(self.service.zone)), 3637)

    def test_reply_failure_does_not_replay_mutation(self):
        def fail(_token, _text): raise RuntimeError("offline")
        event = self.event("reply-failure")
        app = create_app(db_path=self.db, channel_secret=b"secret", reply=fail, clock=lambda: self.now)
        client = TestClient(app)
        body = json.dumps({"events":[event]}).encode(); sig = base64.b64encode(hmac.digest(b"secret", body, "sha256")).decode()
        headers = {"X-Line-Signature":sig}
        self.assertEqual(client.post("/webhook", content=body, headers=headers).status_code, 200)
        self.assertEqual(client.post("/webhook", content=body, headers=headers).status_code, 200)
        with closing(self.service.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions WHERE status='open'").fetchone()[0], 1)

    def test_p1_schema_migration_preserves_and_reclassifies_old_exception(self):
        old_db = Path(self.tmp.name) / "old.sqlite3"
        with closing(sqlite3.connect(old_db)) as db:
            db.executescript("""
                CREATE TABLE groups(id TEXT PRIMARY KEY,name TEXT NOT NULL,enabled INTEGER NOT NULL);
                CREATE TABLE volunteers(id INTEGER PRIMARY KEY,name TEXT NOT NULL,active INTEGER NOT NULL,
                  line_user_id TEXT UNIQUE,default_group TEXT NOT NULL,created_at TEXT NOT NULL);
                CREATE TABLE sessions(id INTEGER PRIMARY KEY,volunteer_id INTEGER NOT NULL,group_id TEXT NOT NULL,
                  checked_in_at TEXT NOT NULL,checked_out_at TEXT,duration_seconds INTEGER,
                  status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','complete','overnight_exception')),
                  CHECK ((status='open' AND checked_out_at IS NULL AND duration_seconds IS NULL)
                    OR (status='complete' AND checked_out_at IS NOT NULL AND duration_seconds>=0)
                    OR (status='overnight_exception' AND checked_out_at IS NOT NULL AND duration_seconds IS NULL)));
                CREATE UNIQUE INDEX one_open_session_per_volunteer ON sessions(volunteer_id) WHERE status='open';
                INSERT INTO groups VALUES('administration','Administration',1);
                INSERT INTO volunteers VALUES(1,'Legacy volunteer',1,NULL,'administration','2026-11-01T00:00:00+00:00');
                INSERT INTO sessions VALUES(1,1,'administration','2026-11-01T00:00:00+00:00','2026-11-02T00:00:00+00:00',NULL,'overnight_exception');
            """)
        Attendance(old_db, clock=lambda: self.now)
        with closing(sqlite3.connect(old_db)) as db:
            row = db.execute("SELECT status,checked_out_at,exception_detected_at,duration_seconds FROM sessions").fetchone()
            self.assertEqual(row, ("overnight_exception", None, "2026-11-02T00:00:00+00:00", None))

    def test_future_overlap_and_preserve_historical_group(self):
        def backfill(start, end, session_id=None):
            return self.service.backfill_session(volunteer_id=self.volunteer_id, group_id="reading" if session_id else "administration",
                started_at=start, ended_at=end, actor="test", reason="synthetic check", session_id=session_id)
        with self.assertRaises(ValueError):
            backfill(self.now, self.now + timedelta(seconds=1))
        session = backfill(self.now - timedelta(hours=2), self.now - timedelta(hours=1))
        with self.assertRaises(ValueError):
            backfill(self.now - timedelta(minutes=90), self.now)
        backfill(self.now - timedelta(hours=2), self.now - timedelta(minutes=58), session)
        with closing(self.service.connect()) as db:
            self.assertEqual(db.execute("SELECT group_id FROM sessions WHERE id=?", (session,)).fetchone()[0], "administration")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0], 2)

    def test_secure_cookie_and_production_https_only(self):
        self.assertFalse(valid_admin_password("Ab123"))
        self.assertFalse(valid_admin_password("abcdef"))
        self.assertFalse(valid_admin_password("123456"))
        self.assertTrue(valid_admin_password("Ab1234"))
        with patch.dict(os.environ, {"SVA_ENV":"production", "SVA_ADMIN_USER":"test", "SVA_ADMIN_PASSWORD":"Synthetic-password-123"}):
            with self.assertRaises(RuntimeError):
                create_app(db_path=self.db, channel_secret=b"", reply=lambda *_: None)
            app = create_app(db_path=self.db, channel_secret=b"secret", reply=lambda *_: None)
            self.assertEqual(TestClient(app).get("/admin").status_code, 403)
            client = TestClient(app, base_url="https://testserver")
            self.assertEqual(client.get("/admin/export.xlsx").status_code, 401)
            first_page = client.get("/admin")
            for _ in range(9):
                page = client.get("/admin")
                self.assertEqual(page.status_code, 200)
                self.assertNotIn("WWW-Authenticate", page.headers)
                self.assertNotIn("新增義工", page.text)
            csrf = re.search(r'name="csrf" value="([^"]+)"', first_page.text)[1]
            attempt = re.search(r'name="attempt" value="([^"]+)"', first_page.text)[1]
            payload = {"username": "test", "password": "Synthetic-password-123", "csrf": csrf, "attempt": attempt}
            missing_cookie = TestClient(app, base_url="https://testserver")
            rejected = missing_cookie.post("/admin/login", data=payload)
            self.assertEqual(rejected.status_code, 403)
            self.assertIn("未送出登入 Cookie", rejected.text)
            rejected = client.post("/admin/login", data={**payload, "csrf": "bad"})
            self.assertEqual(rejected.status_code, 403)
            self.assertIn("表單已失效", rejected.text)
            with self.assertLogs("uvicorn.error", level="INFO") as trace:
                login = client.post("/admin/login", data=payload, follow_redirects=False)
                redirect = login.headers["location"]
                dashboard = client.get(redirect)
            self.assertEqual(login.status_code, 303)
            reference = first_page.headers["x-sva-login-reference"]
            self.assertIn(f"ref={reference} stage=submit csrf=pass auth=match status=303 issued=yes", trace.output[0])
            self.assertIn(f"ref={reference} stage=redirect session_present=yes session_valid=yes dashboard=yes", trace.output[1])
            cookie = next(c for c in login.headers.get_list("set-cookie") if c.startswith("sva_admin_session="))
            for flag in ("Secure", "HttpOnly", "SameSite=strict"):
                self.assertIn(flag, cookie)
            self.assertIn("新增義工", dashboard.text)
            self.assertIn("未送出登入 Cookie", missing_cookie.get(redirect).text)
            stale = missing_cookie.get(redirect, headers={"Cookie": "sva_admin_session=stale"})
            self.assertIn("登入已失效", stale.text)
            self.assertNotIn("新增義工", stale.text)
            self.assertEqual(client.get("/admin/export.xlsx").status_code, 200)
            csrf = re.search(r'name="csrf" value="([^"]+)"', dashboard.text)[1]
            self.assertEqual(client.post("/admin/logout", data={"csrf": csrf}, follow_redirects=False).status_code, 303)
            self.assertEqual(client.get("/admin/export.xlsx").status_code, 401)
            page = client.get("/admin")
            for expected in [401] * 8 + [429]:
                csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
                page = client.post("/admin/login", data={**payload, "password": "invalid", "csrf": csrf})
                self.assertEqual(page.status_code, expected)
                self.assertNotIn("WWW-Authenticate", page.headers)

    def test_invalid_standby_and_non_ascii_signature(self):
        self.assertFalse(self.service.signature_valid(b"{}", "é"))
        self.assertEqual(self.service.process_event(self.event("standby-invalid", mode="standby", timestamp="bad")), (False, ""))
        no_reply = self.event("no-token")
        del no_reply["replyToken"]
        self.assertEqual(self.send([no_reply]).status_code, 200)
        with closing(self.service.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions WHERE status='open'").fetchone()[0], 1)

    def test_snapshot_stays_stable_across_a_concurrent_writer(self):
        with closing(self.service.connect()) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)
            self.service.process_event(self.event("concurrent-writer"))
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)
        with closing(self.service.connect()) as reader:
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)

    def test_admin_page_csrf_audit_and_exact_four_reconciled_sheets(self):
        os.environ["SVA_ADMIN_USER"] = "admin-test"; os.environ["SVA_ADMIN_PASSWORD"] = "long-admin-password"
        try:
            app = create_app(db_path=self.db, channel_secret=b"secret", clock=lambda: self.now)
            client = TestClient(app); auth = ("admin-test", "long-admin-password")
            self.assertEqual(client.get("/admin").status_code, 401)
            page = client.get("/admin", auth=auth); self.assertEqual(page.status_code, 200)
            csrf = page.text.split('name="csrf" value="',1)[1].split('"',1)[0]
            add = client.post("/admin", auth=auth, data={"csrf":csrf,"action":"add","name":"=Formula","child_class":"305","seat":"12","default_group":"administration","groups":"administration"})
            self.assertEqual(add.status_code, 200)
            vid = 2
            correction = client.post("/admin", auth=auth, data={"csrf":csrf,"action":"correct","volunteer_id":str(vid),"group_id":"administration","started_at":"2026-11-29T07:00","ended_at":"2026-11-29T08:00","reason":"test backfill","activity":"cleanup","shift":"morning"})
            self.assertEqual(correction.status_code, 200)
            app.state.attendance.process_event(self.event("bind-before-edit", type="message",
                source={"type":"user","userId":"U-new"}, message={"type":"text","text":"=Formula 305 12"}))
            self.assertEqual(client.post("/admin",auth=auth,data={"csrf":csrf,"action":"roster","id":"2","child_class":"306","seat":"18"}).status_code, 200)
            with closing(self.service.connect()) as db:
                self.assertEqual(db.execute("SELECT line_user_id FROM volunteers WHERE id=2").fetchone()[0], "U-new")
            with closing(self.service.connect()) as db:
                audit = db.execute("SELECT action,actor,reason FROM audit_log WHERE action='backfill' ORDER BY id DESC LIMIT 1").fetchone()
                self.assertEqual(tuple(audit), ("backfill","admin-test","test backfill"))
            book = load_workbook(BytesIO(client.get("/admin/export.xlsx",auth=auth).content), read_only=True)
            self.assertEqual(book.sheetnames,["組別統計","個人統計","服務明細","異常紀錄"])
            person = next(row for row in book["個人統計"].values if row[0] == "'=Formula")
            self.assertEqual(person[3:], (3600, 1))
            self.assertEqual(book.worksheets[2]["E2"].value,3600)
            self.assertEqual(book["組別統計"]["D2"].value,3600)
            prior = load_workbook(BytesIO(client.get("/admin/export.xlsx?month=2026-10",auth=auth).content))
            person = next(row for row in prior["個人統計"].values if row[0] == "'=Formula")
            self.assertEqual(person[3], 0)
            self.assertEqual(prior["服務明細"].max_row,1)
            bad = client.post("/admin",auth=auth,data={"csrf":"wrong","action":"add","name":"x"})
            self.assertEqual(bad.status_code,403)
        finally:
            os.environ.pop("SVA_ADMIN_USER",None); os.environ.pop("SVA_ADMIN_PASSWORD",None)


if __name__ == "__main__":
    unittest.main()

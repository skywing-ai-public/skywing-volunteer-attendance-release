import re
import sqlite3
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from deploy.backup import copy
from sva.app import create_app
from sva.line_login import ISSUER, LineLogin

ORIGIN = "https://attendance.example.org"
CALLBACK = ORIGIN + "/admin/line/callback"

NOW = datetime(2026, 11, 30, 3, tzinfo=timezone.utc)
MASTER = ("synthetic-owner", "SyntheticOwner123!")
LEADER = "U" + "1" * 32


def make_app(path):
    return create_app(db_path=path, channel_secret=b"synthetic-key", reply=lambda *_: None,
                      clock=lambda: NOW, organization="合成測試家長會", line_login=LineLogin("12345", "synthetic-only", ORIGIN))


@pytest.fixture
def test_directory():
    with tempfile.TemporaryDirectory() as directory:
        yield Path(directory)


@pytest.fixture
def app(test_directory):
    with patch.dict("os.environ", {"SVA_ENV": "production", "SVA_ADMIN_USER": MASTER[0],
                                  "SVA_ADMIN_PASSWORD": MASTER[1]}):
        app = make_app(test_directory / "attendance.sqlite3")
        app.state.attendance.set_group_enabled("reading", True)
        yield app


def token(page, name="csrf"):
    return re.search(rf'name="{name}" value="([^"]+)"', page.text)[1]


def login(app, who=MASTER):
    client = TestClient(app, base_url="https://testserver")
    page = client.get("/admin")
    response = client.post("/admin/login", data={"username": who[0], "password": who[1],
                          "csrf": token(page), "attempt": token(page, "attempt")})
    assert response.status_code == 200 and "義工出勤管理" in response.text
    return client


def write(client, action, **data):
    return client.post("/admin", data={"csrf": token(client.get("/admin")), "action": action, **data},
                       follow_redirects=False)


def add(client, name, child_class="104", seat="17", **data):
    return write(client, "add", name=name, child_class=child_class, child_seat=seat, **data)


def oauth(app, subject, *, claims=None):
    client = TestClient(app, base_url="https://testserver")
    redirect = client.get("/admin/line/start", follow_redirects=False)
    query = parse_qs(urlsplit(redirect.headers["Location"]).query)
    assert query["scope"] == ["openid"] and query["redirect_uri"] == [CALLBACK]
    assert query["code_challenge_method"] == ["S256"]
    verified = {"iss": ISSUER, "aud": "12345", "exp": 4102444800, "sub": subject, "nonce": query["nonce"][0]}
    with patch("sva.line_login.post", side_effect=[{"id_token": "synthetic-token"}, {**verified, **(claims or {})}]) as provider:
        response = client.get("/admin/line/callback", params={"state": query["state"][0], "code": "synthetic"},
                              follow_redirects=False)
        assert provider.call_count == 2
        assert provider.call_args_list[0].args[1]["code_verifier"]
    return client, response, query["state"][0]


def test_manual_prg_group_validation_and_concurrent_identity(app):
    client = login(app)
    assert add(client, "Reading fixture", groups="reading").status_code == 303
    assert add(client, "Reading fixture", "０１０４", "０１７", groups="reading").status_code == 400
    assert add(client, "Another parent", groups="administration").status_code == 303
    assert add(client, "No group").status_code == 400
    assert add(client, "Wrong default", groups="reading", default_group="administration").status_code == 400
    assert add(client, "Must choose default", groups=["reading", "administration"]).status_code == 400
    assert add(client, "Multi group", groups=["reading", "administration"], default_group="reading").status_code == 303
    attendance = app.state.attendance
    gate = threading.Barrier(2)

    def insert():
        gate.wait()
        try:
            attendance.add_volunteer("Concurrent fixture", child_class="104", seat="19")
            return "inserted"
        except sqlite3.IntegrityError as exc:
            return str(exc)

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: insert(), range(2))) == ["duplicate_roster_identity", "inserted"]
    with closing(attendance.connect()) as db:
        reading = db.execute("SELECT id,default_group FROM volunteers WHERE name='Reading fixture'").fetchone()
        assert reading["default_group"] == "reading"
        assert [row[0] for row in db.execute("SELECT group_id FROM memberships WHERE volunteer_id=?", (reading["id"],))] == ["reading"]
    for _ in range(2):
        assert "Reading fixture" in client.get("/admin?view=roster").text
    reader = str(reading["id"])
    assert write(client, "edit", id=reader, name="Another parent", child_class="104", child_seat="17",
                 groups="reading").status_code == 400


def test_post_with_invalid_session_or_csrf_has_no_write(app):
    client = login(app)
    payload = {"csrf": token(client.get("/admin")), "action": "add", "name": "Never stored",
               "child_class": "104", "child_seat": "18", "groups": "reading"}
    assert client.post("/admin", data={**payload, "csrf": "invalid"}).status_code == 403
    restarted = make_app(Path(app.state.attendance.db_path))
    client = TestClient(restarted, base_url="https://testserver", cookies=client.cookies)
    assert "登入已失效" in client.get("/admin").text
    response = client.post("/admin", data=payload)
    assert response.status_code == 401 and "本次提交未執行" in response.text
    assert "text/html" in response.headers["content-type"]
    assert client.get("/admin/export.xlsx").status_code == 401
    with closing(app.state.attendance.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM volunteers").fetchone()[0] == 0


def test_import_template_preview_validation_atomic_apply_and_replay(app):
    client = login(app)
    blob = BytesIO(client.get("/admin/template.xlsx").content)
    book = load_workbook(blob)
    assert list(book.active.values) == [("姓名", "班級", "座號")]
    book.active.append(("試算表義工", 104, 17))
    output = BytesIO()
    book.save(output)

    def preview(paste="", file=None):
        multipart = [("csrf", (None, token(client.get("/admin")))), ("groups", (None, "reading")),
                     ("paste", (None, paste))]
        if file is not None:
            multipart.append(("file", ("synthetic.xlsx", file, "application/octet-stream")))
        return client.post("/admin/import/preview", files=multipart)

    result = preview(file=output.getvalue())
    assert result.status_code == 200 and "試算表義工" in result.text
    batch = token(result, "batch")
    assert "試算表義工" not in client.get("/admin").text
    assert write(client, "import", batch=batch).status_code == 303
    assert write(client, "import", batch=batch).status_code == 400
    result = preview("姓名\t班級\t座號\n試算表義工\t０１０４\t０１７\n貼上義工\t104\t18")
    assert "重複，略過" in result.text
    assert write(client, "import", batch=token(result, "batch")).status_code == 303
    invalid = preview("格式不對\t班級\t0")
    assert "格式錯誤" in invalid.text and 'name="batch"' not in invalid.text
    pending = preview("有衝突\t104\t19\n不應寫入\t104\t20")
    assert add(client, "有衝突", seat="19", groups="administration").status_code == 303
    assert write(client, "import", batch=token(pending, "batch")).status_code == 400
    assert "不應寫入" not in client.get("/admin").text
    conflict = preview("有衝突\t104\t19")
    assert "組別衝突" in conflict.text and 'name="batch"' not in conflict.text


def test_leader_scopes_roster_attendance_all_workbook_sheets_and_writes(app):
    owner = login(app)
    service = app.state.attendance
    multi = service.add_volunteer("Shared fixture", ["reading", "administration"], "reading", child_class="981", seat="23")
    only = service.add_volunteer("Private fixture", child_class="982", seat="24")
    with closing(service.connect()) as db:
        db.execute("UPDATE volunteers SET line_user_id=? WHERE id=?", (LEADER, multi))
    assert write(owner, "appointment", slot="reading", volunteer_id=str(multi), confirm="yes", reason="合成任命").status_code == 303
    leader, response, _ = oauth(app, LEADER)
    assert response.headers["location"] == "/admin"
    for vid, group, start, end in ((multi, "reading", 0, 1), (multi, "administration", 1, 2),
                                   (only, "administration", 1, 2)):
        service.backfill_session(volunteer_id=vid, group_id=group, started_at=NOW.replace(hour=2, minute=start),
                                 ended_at=NOW.replace(hour=2, minute=end),
                                 actor=MASTER[0], reason="合成補登")
    roster = leader.get("/admin").text
    assert "Shared fixture" in roster and "Private fixture" not in roster
    assert "981" not in roster and "班級／座號" not in roster and "新增義工" not in roster
    for path in ("/admin?view=exceptions&record=1", "/admin?view=settings", "/admin/template.xlsx",
                 "/admin?view=attendance&group=administration", "/admin/export.xlsx?group=administration"):
        assert leader.get(path).status_code == 403
    assert leader.post("/admin/import/preview").status_code == 403
    assert write(leader, "edit", id=str(multi)).status_code == 403
    assert write(leader, "correct", session_id="2").status_code == 403
    scope = "start=2026-11-30&end=2026-11-30&name=Shared&status=complete"
    screen = leader.get("/admin?view=attendance&" + scope).text
    assert "共 1 筆" in screen and "1 分 00 秒（0.02 小時）" in screen
    book = load_workbook(BytesIO(leader.get("/admin/export.xlsx?" + scope).content))
    all_cells = [cell for sheet in book for row in sheet.values for cell in row]
    assert "Private fixture" not in all_cells and "行政" not in all_cells and "981" not in all_cells
    assert book["服務明細"].max_row == 2 and book["組別統計"]["D2"].value == 60
    assert write(owner, "edit", id=str(multi), name="Shared fixture", child_class="981", child_seat="23",
                 groups="administration").status_code == 303
    assert "<td>Shared fixture</td>" not in leader.get("/admin").text
    assert "共 1 筆" in leader.get("/admin?view=attendance&" + scope).text
    assert "服務組別" in owner.get("/admin?view=settings").text


def test_legacy_migration_archive_preserves_rows_and_rollback_backup(app, test_directory):
    service = app.state.attendance
    bound = service.add_volunteer("合成重複名冊", child_class="104", seat="17")
    with closing(service.connect()) as db:
        db.execute("DROP TRIGGER roster_identity_insert")
        db.execute("DROP TRIGGER roster_identity_update")
        db.execute("DROP TRIGGER invalidate_appointment_session")
        db.execute("DROP TABLE appointments")
        db.execute("DROP INDEX roster_identity")
        db.execute("ALTER TABLE volunteers DROP COLUMN archived")
        db.execute("PRAGMA user_version=3")
        db.execute("UPDATE volunteers SET line_user_id='synthetic-bound' WHERE id=?", (bound,))
        db.execute("""INSERT INTO volunteers(name,default_group,created_at,match_name,child_class,child_seat)
            SELECT name,default_group,created_at,match_name,child_class,child_seat FROM volunteers WHERE id=?""", (bound,))
        duplicate = db.execute("SELECT max(id) FROM volunteers").fetchone()[0]
        db.execute("INSERT INTO memberships VALUES(?,'administration')", (duplicate,))
        db.execute("""INSERT INTO sessions(volunteer_id,group_id,checked_in_at,checked_out_at,duration_seconds,status)
            VALUES(?,'administration','2026-11-29T12:00:00+00:00','2026-11-29T12:01:00+00:00',60,'complete')""", (bound,))
    backup, restored = test_directory / "before.sqlite", test_directory / "restore.sqlite"
    copy(Path(service.db_path), backup)
    copy(backup, restored)
    service.initialize()
    owner = login(app)
    assert "重複資料" in owner.get("/admin").text
    assert write(owner, "archive", id=str(bound), reason="合成備註", confirm="yes").status_code == 400
    assert write(owner, "archive", id=str(duplicate), reason="合成備註").status_code == 400
    assert write(owner, "archive", id=str(duplicate), reason="合成備註", confirm="yes").status_code == 303
    with closing(service.connect()) as db:
        assert [tuple(row) for row in db.execute("SELECT archived,line_user_id FROM volunteers ORDER BY id")] == [
            (0, "synthetic-bound"), (1, None)]
        assert tuple(db.execute("SELECT volunteer_id,group_id,duration_seconds FROM sessions").fetchone()) == (bound, "administration", 60)
        assert db.execute("SELECT action FROM audit_log").fetchone()[0] == "archive_duplicate"
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    with closing(sqlite3.connect(restored)) as previous:
        assert previous.execute("PRAGMA user_version").fetchone()[0] == 3
        assert previous.execute("SELECT count(*) FROM volunteers").fetchone()[0] == 2
        assert previous.execute("SELECT sum(duration_seconds) FROM sessions").fetchone()[0] == 60
        assert previous.execute("PRAGMA foreign_key_check").fetchall() == []


def test_line_roles_revocation_replay_and_claim_validation(app):
    owner = login(app)
    service = app.state.attendance
    slots = ("administration", "reading", "traffic_guidance", "eq", "president")
    for i, slot in enumerate(slots):
        person = service.add_volunteer(f"Synthetic role {i}", child_class="104", seat=str(i+1))
        subject = "U" + str(i) * 32
        with closing(service.connect()) as db:
            db.execute("UPDATE volunteers SET line_user_id=? WHERE id=?", (subject, person))
        assert write(owner, "appointment", slot=slot, volunteer_id=str(person), reason="合成").status_code == 400
        assert write(owner, "appointment", slot=slot, volunteer_id=str(person), confirm="yes", reason="合成").status_code == 303
        user, response, state = oauth(app, subject)
        assert response.headers["location"] == "/admin"
        for group in slots[:-1]:
            expected = 200 if slot in (group, "president") else 403
            assert user.get("/admin?view=attendance&group=" + group).status_code == expected
        assert write(user, "appointment", slot=slot, confirm="yes", reason="合成").status_code == 403
        assert user.get("/admin/line/callback", params={"state": state, "code": "replay"},
                        follow_redirects=False).headers["location"].endswith("expired")
        assert write(owner, "appointment", slot=slot, confirm="yes", reason="合成解除").status_code == 303
        assert user.get("/admin/export.xlsx").status_code == 401
    person = service.add_volunteer("Ordinary fixture", child_class="104", seat="9")
    ordinary = "U" + "8" * 32
    with closing(service.connect()) as db:
        db.execute("UPDATE volunteers SET line_user_id=? WHERE id=?", (ordinary, person))
    assert oauth(app, ordinary)[1].headers["location"].endswith("denied")
    assert oauth(app, "U" + "9" * 32)[1].headers["location"].endswith("denied")
    for claims in ({"nonce": "wrong"}, {"aud": "wrong"}, {"exp": 1}):
        assert oauth(app, LEADER, claims=claims)[1].headers["location"].endswith("failed")
    browser = TestClient(app, base_url="https://testserver")
    start = browser.get("/admin/line/start", follow_redirects=False)
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    foreign = TestClient(app, base_url="https://testserver")
    for client, value in ((foreign, state), (browser, "wrong")):
        assert client.get("/admin/line/callback", params={"state": value, "code": "synthetic"},
                          follow_redirects=False).headers["location"].endswith("expired")


def test_replacement_disabled_unbound_and_expired_line_roles(app):
    owner, service = login(app), app.state.attendance
    ids = [service.add_volunteer(f"Replacement {i}", child_class="104", seat=str(i+1)) for i in range(2)]
    subjects = ["U" + digit * 32 for digit in ("a", "b")]
    for index in range(2):
        assert oauth(app, subjects[index])[1].headers["location"].endswith("denied")
        with closing(service.connect()) as db:
            db.execute("UPDATE volunteers SET line_user_id=? WHERE id=?", (subjects[index], ids[index]))
        assert write(owner, "appointment", slot="reading", volunteer_id=str(ids[index]), confirm="yes",
                     reason="合成任命").status_code == 303
        if index == 0:
            previous, response, _ = oauth(app, subjects[index])
            assert response.headers["location"] == "/admin"
            assert write(owner, "appointment", slot="eq", volunteer_id=str(ids[index]), confirm="yes",
                         reason="合成測試").status_code == 400
    assert previous.get("/admin/export.xlsx").status_code == 401
    current, response, _ = oauth(app, subjects[1])
    assert response.headers["location"] == "/admin"
    service.set_active(ids[1], False)
    assert oauth(app, subjects[1])[1].headers["location"].endswith("denied")
    service.set_active(ids[1], True)
    assert current.get("/admin/export.xlsx").status_code == 401
    browser = TestClient(app, base_url="https://testserver")
    with patch("sva.admin.time.monotonic", return_value=100):
        start = browser.get("/admin/line/start", follow_redirects=False)
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    with patch("sva.admin.time.monotonic", return_value=401), patch("sva.line_login.post") as api:
        response = browser.get("/admin/line/callback", params={"state": state, "code": "synthetic"}, follow_redirects=False)
    assert response.headers["location"].endswith("expired")
    api.assert_not_called()


@pytest.mark.parametrize("slot", ["administration", "reading", "traffic_guidance", "eq", "president"])
def test_appointment_requires_binding_and_does_not_follow_binding_changes(app, slot):
    service, owner = app.state.attendance, login(app)
    person = service.add_volunteer("Synthetic binding regression", child_class="104", seat="81")
    original, replacement = "U" + "c" * 32, "U" + "d" * 32
    form = {"slot": slot, "volunteer_id": str(person), "confirm": "yes", "reason": "Synthetic account checked"}
    page = owner.get("/admin")
    assert f'<option value="{person}">' not in page.text.split("<h2>職務任命</h2>", 1)[1]
    assert write(owner, "appointment", **form).status_code == 400

    def event(subject, key, action):
        service.process_event({"webhookEventId": key, "mode": "active", "timestamp": int(NOW.timestamp() * 1000),
                               "source": {"type": "user", "userId": subject}, **action})

    def bind(subject, key):
        event(subject, key, {"type": "message", "message": {"type": "text",
                             "text": "Synthetic binding regression 104 81"}})

    bind(original, "synthetic-first-bind")
    assert oauth(app, original)[1].headers["location"].endswith("denied")
    assert write(owner, "appointment", **form).status_code == 303
    old, response, _ = oauth(app, original)
    assert response.headers["location"] == "/admin"
    with closing(service.connect()) as db:
        prior = tuple(db.execute("SELECT * FROM appointments").fetchone())
        db.execute("UPDATE volunteers SET line_user_id=line_user_id WHERE id=?", (person,))
        assert tuple(db.execute("SELECT * FROM appointments").fetchone()) == prior
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE volunteers SET line_user_id=? WHERE id=?", (replacement, person))
        assert db.execute("SELECT count(*) FROM appointments").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM audit_log WHERE action='appointment_revoked'").fetchone()[0] == 1
        db.rollback()
        assert tuple(db.execute("SELECT * FROM appointments").fetchone()) == prior
        assert db.execute("SELECT count(*) FROM audit_log WHERE action='appointment_revoked'").fetchone()[0] == 0
    assert old.get("/admin/export.xlsx").status_code == 200

    if slot == "president":
        with closing(service.connect()) as db:
            db.execute("UPDATE volunteers SET line_user_id=? WHERE id=?", (replacement, person))
    else:
        assert write(owner, "reset", id=str(person), reason="Synthetic binding reset").status_code == 303
        bind(replacement, "synthetic-second-bind")
    for subject in (original, replacement):
        client, response, _ = oauth(app, subject)
        assert response.headers["location"].endswith(("denied", "unbound"))
        assert client.get("/admin/export.xlsx").status_code == 401
        assert '<h1>出勤查詢</h1>' not in client.get("/admin?view=attendance").text
    assert old.get("/admin/export.xlsx").status_code == 401
    with closing(service.connect()) as db:
        assert db.execute("SELECT count(*) FROM appointments").fetchone()[0] == 0
        audit = db.execute("SELECT * FROM audit_log WHERE action='appointment_revoked'").fetchone()
        assert (audit["actor"], audit["entity_type"], audit["entity_id"], audit["reason"]) == (
            "system", "appointment", slot, "LINE 綁定已變更")
        assert audit["occurred_at"] and "Synthetic binding regression" in audit["before_json"]
        assert all(value not in audit["before_json"] for value in (original, replacement, "child_class", "child_seat"))
        assert audit["after_json"] == "{}"
    event(replacement, "synthetic-checkin", {"type": "postback", "postback": {"data": "checkin"}})
    with closing(service.connect()) as db:
        assert db.execute("SELECT volunteer_id FROM sessions").fetchone()[0] == person
    assert write(owner, "appointment", **form).status_code == 303
    assert oauth(app, replacement)[0].get("/admin/export.xlsx").status_code == 200
    assert old.get("/admin/export.xlsx").status_code == 401


def test_legacy_unbound_appointment_migration_is_bounded_and_idempotent(app):
    service = app.state.attendance
    people = [service.add_volunteer(f"Synthetic legacy {i}", child_class="104", seat=str(i+90)) for i in range(3)]
    with closing(service.connect()) as db:
        db.execute("UPDATE volunteers SET line_user_id=? WHERE id=?", ("U" + "e" * 32, people[0]))
        db.executemany("INSERT INTO appointments VALUES(?,?,?)",
                       [("reading", people[0], "bound-grant"), ("eq", people[1], "unbound-grant"),
                        ("president", people[2], "unbound-grant")])
        # The trigger covers a binding set on a legacy row before migration runs.
        db.execute("UPDATE volunteers SET line_user_id=? WHERE id=?", ("U" + "f" * 32, people[2]))
    service.initialize()
    service.initialize()
    with closing(service.connect()) as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM appointments")] == [
            ("reading", people[0], "bound-grant")]
        assert [tuple(row) for row in db.execute(
            "SELECT actor,entity_id,reason FROM audit_log WHERE action='appointment_revoked' ORDER BY id")] == [
            ("system", "president", "LINE 綁定已變更"), ("system", "eq", "安全遷移：原任命未綁定 LINE")]

"""Local-first LINE attendance core for SVA P1."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sqlite3
import re
import unicodedata
import logging
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException, Request, Response


from .config import Labels

UTC = timezone.utc
GROUPS = ("administration", "reading", "traffic_guidance", "eq")
MENU_GUIDE = "請點下方「義工出勤」選單，使用簽到、簽退或我的服務時數。"
logger = logging.getLogger("sva")


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed.astimezone(UTC)


def roster_key(name: str, child_class: str, seat: str) -> tuple[str, str, str]:
    name = " ".join(unicodedata.normalize("NFKC", name).split()).casefold()
    child_class = unicodedata.normalize("NFKC", child_class).strip()
    seat = unicodedata.normalize("NFKC", seat).strip()
    if not name or len(name) > 120 or not re.fullmatch(r"[0-9]{1,6}", child_class) or not re.fullmatch(r"[0-9]{1,3}", seat) or not int(seat):
        raise ValueError("請輸入有效的姓名、班級與座號")
    return name, str(int(child_class)), str(int(seat))


class Attendance:
    def __init__(self, db_path: str | Path, *, organization: str = "Volunteer Organization",
                 timezone_name: str = "Asia/Taipei", channel_secret: bytes = b"",
                 reply: Callable[[str, str], None] | None = None,
                 clock: Callable[[], datetime] | None = None):
        self.db_path = str(db_path)
        self.organization = organization
        self.labels = Labels.from_environment()
        self.zone = ZoneInfo(timezone_name)
        self.channel_secret = channel_secret
        self.reply = reply or (lambda _token, _text: None)
        self.clock = clock or (lambda: datetime.now(UTC))
        self.initialize()

    def connect(self):
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 10000")
        return db

    def initialize(self):
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS organization (
                    id INTEGER PRIMARY KEY CHECK (id = 1), name TEXT NOT NULL,
                    timezone TEXT NOT NULL, display_rounding_minutes INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS groups (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1))
                );
                CREATE TABLE IF NOT EXISTS volunteers (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
                    line_user_id TEXT UNIQUE, default_group TEXT NOT NULL REFERENCES groups(id),
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS memberships (
                    volunteer_id INTEGER NOT NULL REFERENCES volunteers(id), group_id TEXT NOT NULL REFERENCES groups(id),
                    PRIMARY KEY (volunteer_id, group_id)
                );
                CREATE TABLE IF NOT EXISTS binding_codes (
                    code_hash BLOB PRIMARY KEY, volunteer_id INTEGER NOT NULL REFERENCES volunteers(id),
                    expires_at TEXT NOT NULL, consumed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY, volunteer_id INTEGER NOT NULL REFERENCES volunteers(id),
                    group_id TEXT NOT NULL REFERENCES groups(id), checked_in_at TEXT NOT NULL,
                    checked_out_at TEXT, duration_seconds INTEGER, status TEXT NOT NULL DEFAULT 'open'
                        CHECK(status IN ('open','complete','overnight_exception')),
                    exception_detected_at TEXT, activity TEXT, shift TEXT,
                    CHECK ((status = 'open' AND checked_out_at IS NULL AND duration_seconds IS NULL)
                        OR (status = 'complete' AND checked_out_at IS NOT NULL AND duration_seconds >= 0)
                        OR (status = 'overnight_exception' AND checked_out_at IS NULL AND duration_seconds IS NULL))
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_open_session_per_volunteer
                    ON sessions(volunteer_id) WHERE status = 'open';
                CREATE TABLE IF NOT EXISTS webhook_events (
                    event_id TEXT PRIMARY KEY, received_at TEXT NOT NULL, outcome TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
                    entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, occurred_at TEXT NOT NULL,
                    reason TEXT NOT NULL, before_json TEXT NOT NULL, after_json TEXT NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 5:
                raise RuntimeError("unsupported database version")
            self._migrate_sessions(db)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(volunteers)")}
            for column in ("match_name", "child_class", "child_seat"):
                if column not in columns:
                    db.execute(f"ALTER TABLE volunteers ADD COLUMN {column} TEXT")
            if "archived" not in columns:
                db.execute("ALTER TABLE volunteers ADD COLUMN archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1))")
            # Existing duplicates survive. Any new identity must be unique among non-archived rows.
            db.execute("""CREATE INDEX IF NOT EXISTS roster_identity
                ON volunteers(match_name, child_class, child_seat) WHERE archived=0""")
            for operation, changed, other_row in (
                ("INSERT", "", ""),
                ("UPDATE OF match_name, child_class, child_seat, archived",
                 """AND (NEW.match_name IS NOT OLD.match_name OR NEW.child_class IS NOT OLD.child_class
                       OR NEW.child_seat IS NOT OLD.child_seat OR NEW.archived IS NOT OLD.archived)""",
                 "AND v.id<>OLD.id"),
            ):
                suffix = operation.split()[0].lower()
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS roster_identity_{suffix}
                    BEFORE {operation} ON volunteers
                    WHEN NEW.archived=0 AND NEW.match_name IS NOT NULL {changed}
                    AND EXISTS (SELECT 1 FROM volunteers v WHERE v.archived=0 {other_row}
                        AND (v.match_name,v.child_class,v.child_seat)=(NEW.match_name,NEW.child_class,NEW.child_seat))
                    BEGIN SELECT RAISE(ABORT,'duplicate_roster_identity'); END""")
            db.execute("""CREATE TABLE IF NOT EXISTS binding_attempts (
                identity BLOB PRIMARY KEY, window_at TEXT NOT NULL, attempts INTEGER NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS appointments (
                slot TEXT PRIMARY KEY CHECK(slot IN ('administration','reading','traffic_guidance','eq','president')),
                volunteer_id INTEGER NOT NULL UNIQUE REFERENCES volunteers(id), grant TEXT NOT NULL
            )""")
            db.execute("DROP TRIGGER IF EXISTS invalidate_appointment_session")
            db.execute("""CREATE TRIGGER invalidate_appointment_session
                AFTER UPDATE OF active, archived, line_user_id ON volunteers
                WHEN NEW.active IS NOT OLD.active OR NEW.archived IS NOT OLD.archived OR NEW.line_user_id IS NOT OLD.line_user_id
                BEGIN
                    INSERT INTO audit_log(actor,action,entity_type,entity_id,occurred_at,reason,before_json,after_json)
                    SELECT 'system','appointment_revoked','appointment',slot,
                        strftime('%Y-%m-%dT%H:%M:%f+00:00','now'),'LINE 綁定已變更',
                        json_object('name',OLD.name,'volunteer_id',OLD.id),'{}'
                    FROM appointments WHERE volunteer_id=OLD.id AND NEW.line_user_id IS NOT OLD.line_user_id;
                    DELETE FROM appointments WHERE volunteer_id=OLD.id AND NEW.line_user_id IS NOT OLD.line_user_id;
                    UPDATE appointments SET grant=lower(hex(randomblob(16))) WHERE volunteer_id=NEW.id;
                END""")
            # Legacy releases allowed appointments before binding. Remove only those unsafe rows.
            unbound = db.execute("""SELECT a.slot,v.id,v.name FROM appointments a
                JOIN volunteers v ON v.id=a.volunteer_id WHERE v.line_user_id IS NULL OR v.line_user_id=''""").fetchall()
            for row in unbound:
                db.execute("DELETE FROM appointments WHERE slot=?", (row["slot"],))
                self._audit(db, "system", "appointment_revoked", "appointment", row["slot"],
                            "安全遷移：原任命未綁定 LINE", {"name": row["name"], "volunteer_id": row["id"]}, {})
            db.execute("PRAGMA user_version=5")
            db.commit()
            db.execute("""INSERT INTO organization(id,name,timezone) VALUES(1,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,timezone=excluded.timezone""",
                       (self.organization, str(self.zone)))
            labels = (
                ("SVA_GROUP_ADMINISTRATION", "行政"),
                ("SVA_GROUP_READING", "書香"),
                ("SVA_GROUP_TRAFFIC_GUIDANCE", "導護"),
                ("SVA_GROUP_EQ", "EQ"),
            )
            for group_id, (env_key, default_label) in zip(GROUPS, labels):
                label = os.environ.get(env_key, default_label)
                db.execute("INSERT OR IGNORE INTO groups(id,name,enabled) VALUES(?,?,?)",
                           (group_id, label, int(group_id == "administration")))

    @staticmethod
    def _migrate_sessions(db):
        columns = {row["name"] for row in db.execute("PRAGMA table_info(sessions)")}
        if "exception_detected_at" in columns and "activity" in columns and "shift" in columns:
            return
        db.execute("ALTER TABLE sessions RENAME TO sessions_legacy")
        db.execute("DROP INDEX IF EXISTS one_open_session_per_volunteer")
        db.execute("""CREATE TABLE sessions (
                id INTEGER PRIMARY KEY, volunteer_id INTEGER NOT NULL REFERENCES volunteers(id),
                group_id TEXT NOT NULL REFERENCES groups(id), checked_in_at TEXT NOT NULL,
                checked_out_at TEXT, duration_seconds INTEGER,
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','complete','overnight_exception')),
                exception_detected_at TEXT, activity TEXT, shift TEXT,
                CHECK ((status='open' AND checked_out_at IS NULL AND duration_seconds IS NULL)
                    OR (status='complete' AND checked_out_at IS NOT NULL AND duration_seconds >= 0)
                    OR (status='overnight_exception' AND checked_out_at IS NULL AND duration_seconds IS NULL))
            );
        """)
        legacy_cols = {row["name"] for row in db.execute("PRAGMA table_info(sessions_legacy)")}
        detect = "checked_out_at" if "checked_out_at" in legacy_cols else "NULL"
        db.execute(f"""INSERT INTO sessions(id,volunteer_id,group_id,checked_in_at,checked_out_at,
            duration_seconds,status,exception_detected_at)
            SELECT id,volunteer_id,group_id,checked_in_at,
              CASE WHEN status='overnight_exception' THEN NULL ELSE checked_out_at END,
              duration_seconds,status,
              CASE WHEN status='overnight_exception' THEN {detect} ELSE NULL END
            FROM sessions_legacy""")
        db.execute("DROP TABLE sessions_legacy")
        db.execute("CREATE UNIQUE INDEX one_open_session_per_volunteer ON sessions(volunteer_id) WHERE status='open'")

    def add_volunteer(self, name: str, groups: list[str] | tuple[str, ...] = ("administration",),
                      default_group: str = "administration", *, now: datetime | None = None,
                      child_class: str = "", seat: str = "", actor: str | None = None) -> int:
        key = roster_key(name, child_class, seat) if child_class or seat or actor else (None, None, None)
        now = (now or self.clock()).astimezone(UTC).isoformat()
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            volunteer_id = self.insert_volunteer(db, name, groups, default_group, key, now, actor)
            db.commit()
            return volunteer_id

    def insert_volunteer(self, db, name, groups, default_group, key, now, actor):
        groups, default_group = self.selected_groups(db, groups, default_group)
        if not name.strip():
            raise ValueError("請填寫義工姓名")
        cur = db.execute("""INSERT INTO volunteers(name,default_group,created_at,match_name,child_class,child_seat)
            VALUES(?,?,?,?,?,?)""", (name.strip(), default_group, now, *key))
        volunteer_id = int(cur.lastrowid)
        db.executemany("INSERT INTO memberships VALUES(?,?)", [(volunteer_id, g) for g in groups])
        if actor:
            self._audit(db, actor, "create", "volunteer", volunteer_id, "新增名冊", {},
                        {"name": name, "groups": list(groups), "default_group": default_group})
        return volunteer_id

    @staticmethod
    def selected_groups(db, groups, default, *, retained=()):
        enabled = {row[0] for row in db.execute("SELECT id FROM groups WHERE enabled=1")}
        groups = tuple(dict.fromkeys(groups))
        if not groups or not set(groups) <= enabled.union(retained):
            raise ValueError("請選擇至少一個已啟用的組別")
        if len(groups) == 1 and not default:
            default = groups[0]
        if default not in groups or default not in enabled:
            raise ValueError("請從所選的已啟用組別中指定預設組別")
        return groups, default

    def set_group_enabled(self, group_id: str, enabled: bool):
        if group_id not in GROUPS:
            raise ValueError("unknown group")
        with closing(self.connect()) as db:
            db.execute("UPDATE groups SET enabled=? WHERE id=?", (int(enabled), group_id))

    def set_active(self, volunteer_id: int, active: bool):
        with closing(self.connect()) as db:
            db.execute("UPDATE volunteers SET active=? WHERE id=?", (int(active), volunteer_id))

    def set_memberships(self, volunteer_id: int, groups: list[str], default_group: str, *, actor: str | None = None,
                        reason: str = "Membership/default group changed"):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self.update_roster(db, volunteer_id, actor, memberships=groups, default_group=default_group, reason=reason)
            db.commit()

    def update_roster(self, db, volunteer_id, actor, *, identity=None, memberships=None,
                      default_group="", reason="更新名冊"):
        row = db.execute("SELECT * FROM volunteers WHERE id=? AND archived=0", (volunteer_id,)).fetchone()
        if row is None:
            raise ValueError("找不到可編輯的義工")
        before = dict(row)
        before["groups"] = [r[0] for r in db.execute(
            "SELECT group_id FROM memberships WHERE volunteer_id=? ORDER BY group_id", (volunteer_id,))]
        changed = dict(before)
        if identity is not None:
            name, child_class, seat = identity
            key = roster_key(name, child_class, seat)
            if (name.strip(), *key) != tuple(before[k] for k in ("name", "match_name", "child_class", "child_seat")):
                db.execute("UPDATE volunteers SET name=?,match_name=?,child_class=?,child_seat=? WHERE id=?",
                           (name.strip(), *key, volunteer_id))
                changed.update(zip(("name", "match_name", "child_class", "child_seat"), (name.strip(), *key)))
                if key != tuple(before[k] for k in ("match_name", "child_class", "child_seat")):
                    changed["identity_updated"] = True
        if memberships is not None:
            # Preserve disabled legacy memberships when selected, and keep an unchanged default.
            if set(memberships) != set(before["groups"]) or default_group != before["default_group"]:
                groups, primary = self.selected_groups(db, memberships, default_group, retained=before["groups"])
                db.execute("DELETE FROM memberships WHERE volunteer_id=?", (volunteer_id,))
                db.executemany("INSERT INTO memberships VALUES(?,?)", [(volunteer_id, g) for g in groups])
                db.execute("UPDATE volunteers SET default_group=? WHERE id=?", (primary, volunteer_id))
                changed.update(groups=sorted(groups), default_group=primary)
        if actor and before != changed:
            self._audit(db, actor, "roster_update" if identity is not None else "memberships",
                        "volunteer", volunteer_id, reason, before, changed)

    def archive_duplicate(self, db, volunteer_id, actor, reason):
        row = db.execute("SELECT * FROM volunteers WHERE id=? AND archived=0", (volunteer_id,)).fetchone()
        if not row or row["line_user_id"] or not db.execute("""SELECT 1 FROM volunteers WHERE archived=0 AND id<>?
                AND (match_name,child_class,child_seat)=(?,?,?)""",
                (volunteer_id, row["match_name"], row["child_class"], row["child_seat"])).fetchone():
            raise ValueError("只可封存已有另一筆同身分名冊的未綁定義工")
        db.execute("UPDATE volunteers SET archived=1,active=0 WHERE id=?", (volunteer_id,))
        self._audit(db, actor, "archive_duplicate", "volunteer", volunteer_id, reason, row,
                    {**dict(row), "active": 0, "archived": 1})

    def _audit(self, db, actor, action, entity_type, entity_id, reason, before, after, when=None):
        before, after = dict(before), dict(after)
        for snapshot in (before, after):
            for field in ("match_name", "child_class", "child_seat"):
                snapshot.pop(field, None)
            if "line_user_id" in snapshot:
                snapshot["line_user_id"] = "[bound]" if snapshot["line_user_id"] else None
        db.execute("""INSERT INTO audit_log(actor,action,entity_type,entity_id,occurred_at,reason,before_json,after_json)
            VALUES(?,?,?,?,?,?,?,?)""", (actor, action, entity_type, str(entity_id),
            (when or self.clock()).astimezone(UTC).isoformat(), reason.strip(),
            json.dumps(before, ensure_ascii=False, sort_keys=True),
            json.dumps(after, ensure_ascii=False, sort_keys=True)))

    def backfill_session(self, *, volunteer_id: int, group_id: str, started_at: datetime,
                         ended_at: datetime, actor: str, reason: str, session_id: int | None = None,
                         activity: str | None = None, shift: str | None = None):
        start, end = started_at.astimezone(UTC), ended_at.astimezone(UTC)
        seconds = int((end - start).total_seconds())
        if end < start or end > self.clock().astimezone(UTC) or group_id not in GROUPS or not reason.strip() or not actor:
            raise ValueError("valid interval, group, actor and reason are required")
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            person = db.execute("SELECT archived FROM volunteers WHERE id=?", (volunteer_id,)).fetchone()
            if not person or (person["archived"] and session_id is None):
                raise ValueError("找不到可補登的義工")
            before = None
            if session_id is not None:
                row = db.execute("SELECT * FROM sessions WHERE id=? AND volunteer_id=?",
                                 (session_id, volunteer_id)).fetchone()
                if not row:
                    raise ValueError("session not found")
                before = dict(row)
                group_id = row["group_id"]
            overlap = db.execute("""SELECT 1 FROM sessions WHERE volunteer_id=? AND id IS NOT ?
                AND checked_in_at < ? AND
                ((status='complete' AND checked_out_at > ?) OR status='open')""",
                (volunteer_id, session_id, end.isoformat(), start.isoformat())).fetchone()
            if overlap:
                raise ValueError("服務時間與既有紀錄重疊")
            if session_id is not None:
                db.execute("""UPDATE sessions SET group_id=?,checked_in_at=?,checked_out_at=?,duration_seconds=?,
                    status='complete',exception_detected_at=NULL,activity=?,shift=? WHERE id=?""",
                    (group_id, start.isoformat(), end.isoformat(), seconds, activity or None, shift or None, session_id))
                entity_id = session_id
            else:
                cur = db.execute("""INSERT INTO sessions(volunteer_id,group_id,checked_in_at,checked_out_at,
                    duration_seconds,status,activity,shift) VALUES(?,?,?,?,?,'complete',?,?)""",
                    (volunteer_id, group_id, start.isoformat(), end.isoformat(), seconds, activity or None, shift or None))
                entity_id = cur.lastrowid
            after = dict(db.execute("SELECT * FROM sessions WHERE id=?", (entity_id,)).fetchone())
            self._audit(db, actor, "correct" if before else "backfill", "session", entity_id, reason,
                        before or {}, after)
            db.commit()
            return int(entity_id)

    def signature_valid(self, body: bytes, signature: str) -> bool:
        if not self.channel_secret:
            return False
        expected = base64.b64encode(hmac.digest(self.channel_secret, body, "sha256")).decode("ascii")
        return signature.isascii() and hmac.compare_digest(expected, signature)

    def process_event(self, event: dict) -> tuple[bool, str]:
        """Persist idempotency and state transition atomically; return whether to reply."""
        event_id = event.get("webhookEventId")
        if not isinstance(event_id, str) or not event_id or len(event_id) > 128 or not event_id.isascii():
            return False, ""
        source = event.get("source")
        line_id = source.get("userId") if isinstance(source, dict) and source.get("type") == "user" else None
        if not isinstance(line_id, str) or not line_id or len(line_id) > 128 or not line_id.isascii():
            line_id = None
        postback = event.get("postback")
        action = postback.get("data") if isinstance(postback, dict) and isinstance(postback.get("data"), str) else None
        reply_text = ""
        received_at = self.clock().astimezone(UTC)
        timestamp = event.get("timestamp")
        try:
            event_at = datetime.fromtimestamp(timestamp / 1000, UTC) if type(timestamp) is int else None
        except (OverflowError, OSError, ValueError):
            event_at = None
        time_ok = event_at is not None and received_at - timedelta(minutes=10) <= event_at <= received_at + timedelta(minutes=5)
        now = event_at if time_ok else received_at
        local_now = now.astimezone(self.zone)
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM webhook_events WHERE event_id=?", (event_id,)).fetchone():
                db.rollback()
                return False, ""
            outcome = "ignored"
            mode = event.get("mode")
            kind = event.get("type")
            if mode != "active":
                outcome = "inactive_mode"
            elif not time_ok and isinstance(line_id, str):
                outcome, reply_text = "invalid_event_time", "事件時間無法安全確認，請重試或洽管理員。"
            elif kind == "follow" and isinstance(line_id, str):
                reply_text = self.binding_help()
            elif kind == "message" and isinstance(line_id, str):
                message = event.get("message")
                if isinstance(message, dict) and message.get("type") == "text":
                    if db.execute("SELECT 1 FROM volunteers WHERE line_user_id=?", (line_id,)).fetchone():
                        reply_text, outcome = f"您的 LINE 帳號已綁定。{MENU_GUIDE}", "already_bound_help"
                    else:
                        reply_text, outcome = self.bind_roster(db, line_id, message.get("text"), received_at)
                else:
                    reply_text = self.binding_help() if not db.execute(
                        "SELECT 1 FROM volunteers WHERE line_user_id=?", (line_id,)).fetchone() else MENU_GUIDE
            elif kind == "postback" and isinstance(line_id, str) and action in ("checkin", "checkout", "my_hours"):
                row = db.execute("SELECT * FROM volunteers WHERE line_user_id=?", (line_id,)).fetchone()
                if not row:
                    reply_text = self.binding_help()
                else:
                    volunteer_id = row["id"]
                    open_row = db.execute("SELECT * FROM sessions WHERE volunteer_id=? AND status='open'",
                                          (volunteer_id,)).fetchone()
                    if action != "checkout" and not row["active"]:
                        reply_text = "帳號目前停用，請洽管理員。"
                    elif action != "checkout":
                        group = db.execute("""SELECT g.enabled FROM groups g JOIN memberships m
                          ON m.group_id=g.id AND m.volunteer_id=? WHERE g.id=?""",
                                           (volunteer_id, row["default_group"])).fetchone()
                        if not group or not group[0]:
                            reply_text = "預設組別目前未啟用，請洽管理員。"
                    if reply_text:
                        outcome = "action_rejected"
                    elif open_row and parse_time(open_row["checked_in_at"]).astimezone(self.zone).date() < local_now.date():
                        db.execute("UPDATE sessions SET status='overnight_exception',exception_detected_at=? WHERE id=?",
                                   (received_at.isoformat(), open_row["id"]))
                        open_row = None
                        outcome = "overnight_exception"
                    if not reply_text and action == "checkin":
                        latest = db.execute("""SELECT MAX(ts) FROM (SELECT checked_in_at ts FROM sessions WHERE volunteer_id=?
                            UNION ALL SELECT checked_out_at FROM sessions WHERE volunteer_id=? AND checked_out_at IS NOT NULL)""",
                                            (volunteer_id, volunteer_id)).fetchone()[0]
                        if latest and now < parse_time(latest):
                            outcome, reply_text = "out_of_order", "簽到時間順序異常，未變更紀錄，請洽管理員。"
                        elif open_row:
                            outcome, reply_text = "already_open", "已有一筆進行中的服務。"
                        else:
                            group_id = row["default_group"]
                            db.execute("INSERT INTO sessions(volunteer_id,group_id,checked_in_at) VALUES(?,?,?)",
                                       (volunteer_id, group_id, now.isoformat()))
                            outcome, reply_text = "checked_in", "簽到成功。"
                    elif not reply_text and action == "checkout":
                        if not open_row:
                            outcome, reply_text = "no_open_session", "目前沒有進行中的服務。"
                        elif now < parse_time(open_row["checked_in_at"]):
                            outcome, reply_text = "out_of_order", "簽退時間早於簽到，未變更紀錄，請洽管理員。"
                        else:
                            seconds = int((now - parse_time(open_row["checked_in_at"])).total_seconds())
                            db.execute("UPDATE sessions SET status='complete',checked_out_at=?,duration_seconds=? WHERE id=?",
                                       (now.isoformat(), seconds, open_row["id"]))
                            total = self.monthly_seconds(db, volunteer_id, local_now)
                            outcome, reply_text = "checked_out", f"簽退成功。本次 {self._hours(seconds)} 小時，本月 {self._hours(total)} 小時。"
                    elif not reply_text and action == "my_hours":
                        total = self.monthly_seconds(db, volunteer_id, local_now)
                        outcome, reply_text = "hours", f"本月服務時數 {self._hours(total)} 小時。"
            db.execute("INSERT INTO webhook_events(event_id,received_at,outcome) VALUES(?,?,?)",
                       (event_id, received_at.isoformat(), outcome))
            db.commit()
        return bool(reply_text), reply_text

    def binding_help(self):
        privacy = os.environ.get("SVA_PRIVACY_URL", "")
        return (f"{self.organization}義工綁定：請用一則訊息輸入「{' 空格 '.join(self.labels.fields)}」，"
                f"三項之間必須有空格，例如：示例義工 104 17。資料須與管理員預載的名冊相同。成功後，{MENU_GUIDE}"
                + (f"\n個人資料使用說明：{privacy}" if privacy else ""))

    def bind_roster(self, db, line_id, message, now):
        rejected = "無法完成綁定，請與管理員核對名冊。"
        identity = hmac.digest(self.channel_secret, line_id.encode(), "sha256")
        threshold = (now - timedelta(minutes=15)).isoformat()
        db.execute("DELETE FROM binding_attempts WHERE window_at <= ?", (threshold,))
        attempt = db.execute("SELECT attempts FROM binding_attempts WHERE identity=?", (identity,)).fetchone()
        if attempt and attempt[0] >= 5:
            return f"嘗試過多，請稍候再試。{self.binding_help()}", "binding_throttled"
        db.execute("""INSERT INTO binding_attempts VALUES(?,?,1)
            ON CONFLICT(identity) DO UPDATE SET attempts=attempts+1""", (identity, now.isoformat()))
        try:
            if not isinstance(message, str) or len(message) > 150:
                raise ValueError
            parts = unicodedata.normalize("NFKC", message).rsplit(None, 2)
            key = roster_key(*parts)
        except (TypeError, ValueError):
            return f"格式不正確。{self.binding_help()}", "binding_format"
        matches = db.execute("""SELECT id,active,line_user_id FROM volunteers
            WHERE archived=0 AND match_name=? AND child_class=? AND child_seat=? LIMIT 2""", key).fetchall()
        if (len(matches) != 1 or not matches[0]["active"] or matches[0]["line_user_id"]
                or db.execute("SELECT 1 FROM volunteers WHERE line_user_id=?", (line_id,)).fetchone()):
            return f"{rejected}{self.binding_help()}", "binding_rejected"
        db.execute("UPDATE volunteers SET line_user_id=? WHERE id=?", (line_id, matches[0]["id"]))
        return f"LINE 帳號綁定成功。{MENU_GUIDE}", "bound"

    def monthly_seconds(self, db, volunteer_id: int, local_when: datetime) -> int:
        month_start, end = self.month_bounds(local_when)
        return db.execute("""SELECT COALESCE(SUM(duration_seconds),0) FROM sessions
            WHERE volunteer_id=? AND status='complete' AND checked_out_at>=? AND checked_out_at<?""",
                          (volunteer_id, month_start.isoformat(), end.isoformat())).fetchone()[0]

    def monthly_group_seconds(self, db, group_id: str, local_when: datetime) -> int:
        month_start, end = self.month_bounds(local_when)
        return db.execute("""SELECT COALESCE(SUM(duration_seconds),0) FROM sessions
            WHERE group_id=? AND status='complete' AND checked_out_at>=? AND checked_out_at<?""",
                          (group_id, month_start.isoformat(), end.isoformat())).fetchone()[0]

    def month_bounds(self, local_when: datetime) -> tuple[datetime, datetime]:
        local_when = local_when.astimezone(self.zone)
        month_start = local_when.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if local_when.month == 12:
            next_month = local_when.replace(year=local_when.year + 1, month=1, day=1,
                                            hour=0, minute=0, second=0, microsecond=0)
        else:
            next_month = local_when.replace(month=local_when.month + 1, day=1,
                                            hour=0, minute=0, second=0, microsecond=0)
        return month_start.astimezone(UTC), next_month.astimezone(UTC)

    @staticmethod
    def _hours(seconds: int) -> str:
        return f"{seconds / 3600:.2f}"

    async def webhook(self, request: Request, x_line_signature: str = Header(default="")):
        body = await request.body()
        if len(body) > 64 * 1024:
            raise HTTPException(413)
        if not self.signature_valid(body, x_line_signature):
            raise HTTPException(403)
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            raise HTTPException(400)
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise HTTPException(400)
        for event in payload["events"]:
            if not isinstance(event, dict):
                continue
            should_reply, text = self.process_event(event)
            reply_token = event.get("replyToken")
            if should_reply and isinstance(reply_token, str) and reply_token:
                try:
                    self.reply(reply_token, text)
                except Exception:
                    logger.warning("Reply failed after event commit; event remains deduplicated")
        return Response(status_code=200)


def create_app(*, db_path: str | Path | None = None, organization: str | None = None,
               timezone_name: str | None = None, channel_secret: bytes | None = None,
               reply: Callable[[str, str], None] | None = None,
               clock: Callable[[], datetime] | None = None, line_login=None) -> FastAPI:
    selected_db = Path(db_path or os.environ.get("SVA_DB_PATH", "data/sva.sqlite3"))
    production = os.environ.get("SVA_ENV") == "production"
    secure_cookie = os.environ.get("SVA_COOKIE_SECURE", "1" if production else "0") == "1"
    secret = channel_secret if channel_secret is not None else os.environ.get("LINE_CHANNEL_SECRET", "").encode()
    if production:
        if not secret:
            raise RuntimeError("production requires a LINE channel secret")
        root = Path(__file__).resolve().parents[1]
        if not selected_db.is_absolute() or selected_db.resolve().is_relative_to(root):
            raise RuntimeError("production SVA_DB_PATH must be absolute and outside the repository")
        if reply is None:
            raise RuntimeError("production requires an explicit LINE Reply API implementation")
        from .production import valid_admin_password
        if not os.environ.get("SVA_ADMIN_USER") or not valid_admin_password(os.environ.get("SVA_ADMIN_PASSWORD", "")):
            raise RuntimeError("production requires an administrator password with at least six characters, a letter, and a digit")
        if not secure_cookie:
            raise RuntimeError("production admin cookies require Secure")
    attendance = Attendance(selected_db,
                            organization=organization or os.environ.get("SVA_ORGANIZATION", "Volunteer Organization"),
                            timezone_name=timezone_name or os.environ.get("SVA_TIMEZONE", "Asia/Taipei"),
                            channel_secret=secret,
                            reply=reply, clock=clock)
    app = FastAPI(title="Volunteer Attendance", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.attendance = attendance

    @app.post("/webhook")
    async def webhook(request: Request, x_line_signature: str = Header(default="")):
        return await attendance.webhook(request, x_line_signature)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    from .admin import install_admin
    install_admin(app, attendance, secure_cookie=secure_cookie, production=production, line_login=line_login)

    return app

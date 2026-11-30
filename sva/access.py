"""Resolve LINE identities against current roster appointments."""

import secrets
from contextlib import closing
from dataclasses import dataclass, field

from .app import GROUPS

SLOTS = (*GROUPS, "president")


@dataclass(frozen=True)
class Principal:
    name: str
    groups: frozenset[str] | None = None
    slot: str | None = None
    grant: str | None = field(default=None, repr=False)
    subject: str | None = field(default=None, repr=False)

    @property
    def master(self):
        return self.groups is None


def roster_principal(attendance, subject):
    with closing(attendance.connect()) as db:
        row = db.execute("""SELECT v.name,a.slot,a.grant FROM volunteers v
            JOIN appointments a ON a.volunteer_id=v.id
            WHERE v.line_user_id=? AND v.active=1 AND v.archived=0""", (subject,)).fetchone()
    if row is None:
        return None
    return Principal(row["name"], frozenset(GROUPS if row["slot"] == "president" else (row["slot"],)),
                     row["slot"], row["grant"], subject)


def appoint(db, attendance, slot, volunteer_id, actor, reason):
    if slot not in SLOTS:
        raise ValueError("請選擇有效職務")
    before = db.execute("""SELECT v.id,v.name FROM appointments a JOIN volunteers v ON v.id=a.volunteer_id
                         WHERE a.slot=?""", (slot,)).fetchone()
    if volunteer_id is None:
        if before:
            db.execute("DELETE FROM appointments WHERE slot=?", (slot,))
            attendance._audit(db, actor, "appointment", "appointment", slot, reason, {"name": before["name"]}, {})
        return
    person = db.execute("""SELECT name FROM volunteers WHERE id=? AND active=1 AND archived=0
                        AND line_user_id IS NOT NULL AND line_user_id<>''""",
                        (volunteer_id,)).fetchone()
    if not person:
        raise ValueError("請選擇已綁定 LINE、已啟用且未封存的義工")
    if before and before["id"] == volunteer_id:
        return
    if db.execute("SELECT 1 FROM appointments WHERE volunteer_id=?", (volunteer_id,)).fetchone():
        raise ValueError("該義工已有職務，請先解除原任命")
    db.execute("""INSERT INTO appointments(slot,volunteer_id,grant) VALUES(?,?,?)
                 ON CONFLICT(slot) DO UPDATE SET volunteer_id=excluded.volunteer_id,grant=excluded.grant""",
               (slot, volunteer_id, secrets.token_hex(16)))
    attendance._audit(db, actor, "appointment", "appointment", slot, reason,
                      {"name": before["name"]} if before else {}, {"name": person["name"]})

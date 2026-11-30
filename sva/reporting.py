"""Shared server-side attendance scope for the screen and four-sheet workbook."""

from datetime import date, datetime, time, timedelta
from io import BytesIO
import re
import unicodedata

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from .app import UTC, parse_time

STATUS = {"complete": "已完成", "open": "進行中", "exception": "跨日異常"}


def safe_cell(value):
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def placeholders(values):
    return ",".join("?" for _ in values)


def visible_groups(db, principal):
    rows = db.execute("SELECT * FROM groups ORDER BY rowid").fetchall()
    return [row for row in rows if principal.master or row["id"] in principal.groups]


def roster(db, principal):
    if principal.master:
        return db.execute("SELECT * FROM volunteers ORDER BY archived,name,id").fetchall()
    groups = tuple(sorted(principal.groups))
    return db.execute(f"""SELECT v.id,v.name,v.active FROM volunteers v WHERE v.archived=0 AND EXISTS
        (SELECT 1 FROM memberships m WHERE m.volunteer_id=v.id AND m.group_id IN ({placeholders(groups)}))
        ORDER BY v.name,v.id""", groups).fetchall()


def membership_map(db, allowed, *, include_archived=True):
    groups = tuple(allowed)
    result = {}
    for person, group in db.execute(f"""SELECT volunteer_id,group_id FROM memberships
            JOIN volunteers v ON v.id=volunteer_id
            WHERE group_id IN ({placeholders(groups)}) AND (? OR v.archived=0) ORDER BY group_id""",
            (*groups, include_archived)):
        result.setdefault(person, []).append(group)
    return result


def local_stamp(value, zone):
    return parse_time(value).astimezone(zone).replace(tzinfo=None) if value else None


def session_status(row, now, zone):
    if row["status"] == "overnight_exception" or (
            row["status"] == "open" and local_stamp(row["checked_in_at"], zone).date() < now.date()):
        return "exception"
    return row["status"]


def attendance_scope(db, attendance, principal, params):
    groups = visible_groups(db, principal)
    allowed = {row["id"]: row["name"] for row in groups}
    now = attendance.clock().astimezone(attendance.zone)
    filters = {key: params.get(key, "") for key in ("month", "start", "end", "group", "name", "status")}
    filters["month"] = filters["month"] or now.strftime("%Y-%m")
    if filters["group"] and filters["group"] not in allowed:
        raise PermissionError("無權查詢該組別")
    try:
        if filters["start"] or filters["end"]:
            dates = [date.fromisoformat(filters[key]) for key in ("start", "end")]
            if dates[0] > dates[1]:
                raise ValueError
            start, end = (datetime.combine(d, time.min, attendance.zone).astimezone(UTC)
                          for d in (dates[0], dates[1] + timedelta(days=1)))
        else:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", filters["month"]):
                raise ValueError
            month = datetime.strptime(filters["month"], "%Y-%m").replace(tzinfo=attendance.zone)
            start, end = attendance.month_bounds(month)
    except (ValueError, OverflowError):
        raise ValueError("請輸入有效月份，或起迄日期皆填寫且起日不晚於迄日。") from None
    if filters["status"] not in ("", *STATUS) or len(filters["name"]) > 120:
        raise ValueError("請確認姓名長度及出勤狀態")
    selected = (filters["group"],) if filters["group"] else tuple(allowed)
    rows = db.execute(f"""SELECT s.*,v.name AS volunteer_name,g.name AS group_name FROM sessions s
        JOIN volunteers v ON v.id=s.volunteer_id JOIN groups g ON g.id=s.group_id
        WHERE s.group_id IN ({placeholders(selected)}) AND COALESCE(s.checked_out_at,s.checked_in_at)>=?
        AND COALESCE(s.checked_out_at,s.checked_in_at)<? ORDER BY s.checked_in_at DESC,s.id DESC""",
        (*selected, start.isoformat(), end.isoformat())).fetchall()
    name = unicodedata.normalize("NFKC", filters["name"]).casefold().strip()

    def matches_name(value):
        return not name or name in unicodedata.normalize("NFKC", value).casefold()

    rows = [row for row in rows if matches_name(row["volunteer_name"]) and (
        not filters["status"] or session_status(row, now, attendance.zone) == filters["status"])]
    memberships = membership_map(db, selected, include_archived=False)
    people = {p["id"]: (p["name"], p["active"]) for p in roster(db, principal)
              if p["id"] in memberships and matches_name(p["name"])}
    # A historical session remains visible to its group even after a membership change.
    for row in rows:
        people.setdefault(row["volunteer_id"], (row["volunteer_name"], None))
    return filters, {group: allowed[group] for group in selected}, memberships, people, rows


def workbook(scope, attendance):
    _, groups, memberships, people, rows = scope
    now = attendance.clock().astimezone(attendance.zone)
    book = Workbook()
    groups_ws = book.active
    groups_ws.title = "組別統計"
    people_ws = book.create_sheet("個人統計")
    detail_ws = book.create_sheet("服務明細")
    exception_ws = book.create_sheet("異常紀錄")
    groups_ws.append(["組別", "名冊人數", "完成服務筆數", "秒數", "時數"])
    people_ws.append(["姓名", "所屬組別", "完成服務筆數", "秒數", "時數"])
    detail_ws.append(["姓名", "組別", "簽到", "簽退", "秒數", "狀態", "活動", "班次"])
    exception_ws.append(["姓名", "組別", "簽到", "發現時間", "狀態"])
    group_totals = dict.fromkeys(groups, (0, 0))
    person_totals = dict.fromkeys(people, (0, 0))
    for row in rows:
        state = session_status(row, now, attendance.zone)
        label, name = safe_cell(row["group_name"]), safe_cell(row["volunteer_name"])
        start = local_stamp(row["checked_in_at"], attendance.zone)
        detail_ws.append([name, label, start, local_stamp(row["checked_out_at"], attendance.zone),
                          row["duration_seconds"], STATUS[state], safe_cell(row["activity"]), safe_cell(row["shift"])])
        if state == "complete":
            for totals, key in ((group_totals, row["group_id"]), (person_totals, row["volunteer_id"])):
                count, seconds = totals[key]
                totals[key] = count + 1, seconds + row["duration_seconds"]
        if state == "exception":
            exception_ws.append([name, label, start,
                                 local_stamp(row["exception_detected_at"], attendance.zone), STATUS[state]])
    for group, label in groups.items():
        count, seconds = group_totals[group]
        groups_ws.append([safe_cell(label), sum(group in memberships.get(p, ()) for p in people),
                          count, seconds, seconds / 3600])
    for person, (name, _) in people.items():
        count, seconds = person_totals[person]
        labels = ", ".join(groups[group] for group in memberships.get(person, ()))
        people_ws.append([safe_cell(name), safe_cell(labels), count, seconds, seconds / 3600])
    for sheet in book:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="234B6B")
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = min(38, max(12, max(len(str(c.value or "")) for c in column) + 2))
    for sheet in (groups_ws, people_ws):
        for row in range(2, sheet.max_row + 1):
            sheet.cell(row, 5).number_format = "0.00"
    output = BytesIO()
    book.save(output)
    return output.getvalue()

"""Traditional Chinese views for the attendance office."""

import html
import json
from urllib.parse import urlencode

from .access import SLOTS
from .reporting import STATUS, local_stamp, session_status

VIEWS = {"roster": "義工名冊", "attendance": "出勤查詢", "exceptions": "異常與補登",
         "reports": "統計報表", "settings": "系統設定"}


def e(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def option(value, label, selected=""):
    return f'<option value="{e(value)}"{" selected" if value == selected else ""}>{e(label)}</option>'


def hidden(name, value):
    return f'<input type="hidden" name="{e(name)}" value="{e(value)}">'


def fields(token, action, view, **values):
    return "".join(hidden(k, v) for k, v in {"csrf": token, "action": action, "view": view, **values}.items())


def group_fields(groups, selected=(), primary=""):
    checks, options = [], [option("", "單組自動指定／多組請選擇", primary)]
    for group in groups:
        gid, label = group["id"], group["name"]
        if group["enabled"] or gid in selected:
            checked = " checked" if gid in selected else ""
            label += "" if group["enabled"] else "（已停用）"
            checks.append(f'<label class="choice"><input type="checkbox" name="groups" value="{e(gid)}"{checked}> {e(label)}</label>')
        if group["enabled"] or gid == primary:
            options.append(option(gid, label, primary))
    return (f'<fieldset><legend>所屬組別</legend>{"".join(checks)}</fieldset>'
            f'<label>預設組別 <select name="default_group">{"".join(options)}</select></label>')


def identity_fields(labels, person=None):
    row = person or {}
    return "".join(f'<label>{e(label)} <input name="{name}" value="{e(row[name] if person else "")}" '
                   f'maxlength="{limit}"{mode} required></label>' for label, name, limit, mode in (
                       (labels.name, "name", 120, ""), (labels.section, "child_class", 6, ' inputmode="numeric"'),
                       (labels.number, "child_seat", 3, ' inputmode="numeric"')))


def table(labels, rows, empty):
    if not rows:
        return f'<p class="empty">{e(empty)}</p>'
    return ('<div class="scroll"><table><thead><tr>' + "".join(f"<th>{e(label)}</th>" for label in labels)
            + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
                                              for row in rows) + "</tbody></table></div>")


def layout(organization, principal, view, content, token, production, labels, notice=""):
    links = "".join(f'<a href="/admin?view={key}"{" aria-current=page" if key == view else ""}>{label}</a>'
                    for key, label in VIEWS.items() if principal.master or key in ("roster", "attendance", "reports"))
    logout = (f'<form action="/admin/logout" method="post">{hidden("csrf", token)}<button>登出</button></form>'
              if production else "")
    alert = f'<p class="notice" role="status">{e(notice)}</p>' if notice else ""
    role = "管理員" if principal.master else (f"{e(labels.president)} · 唯讀" if principal.slot == "president" else f"{e(labels.leader)} · 唯讀")
    return f'''<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{VIEWS[view]} · {e(organization)}</title>
<style>
:root{{color-scheme:light;--ink:#192c30;--muted:#4d676c;--line:#d6e2df;--accent:#07574d}}
*{{box-sizing:border-box}}body{{margin:0;background:#f1f6f4;color:var(--ink);font:16px/1.55 system-ui,sans-serif}}
.wrap{{max-width:1120px;margin:auto;padding:0 1.25rem}}header{{background:#103e38;color:white;padding:1.25rem 0 .8rem}}
.top{{display:flex;align-items:center;justify-content:space-between;gap:1rem;flex-wrap:wrap}}.brand{{font-size:1.3rem;font-weight:700}}
header small{{color:#d0e7e2}}header button{{background:#edf8f4;color:#17443d}}nav{{display:flex;flex-wrap:wrap;gap:.4rem;margin-top:.75rem}}
nav a{{color:white;padding:.5rem .75rem;text-decoration:none;border-radius:.4rem}}nav a[aria-current]{{background:#d7f0e8;color:#103e38;font-weight:700}}
main{{padding:1.2rem 0 3rem}}h1{{margin:0 0 .75rem;font-size:1.8rem}}h2{{font-size:1.15rem;margin:.2rem 0 .75rem}}
section{{background:white;border:1px solid var(--line);border-radius:.65rem;padding:1rem 1.15rem;margin-bottom:1rem}}
.scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;text-align:left}}th,td{{padding:.65rem .65rem;border-bottom:1px solid var(--line);vertical-align:top}}
th{{color:var(--muted);background:#f1f7f5;white-space:nowrap}}tr:last-child td{{border-bottom:0}}form.grid{{display:flex;flex-wrap:wrap;gap:.7rem 1rem;align-items:end}}
label{{display:inline-flex;flex-direction:column;gap:.2rem}}.choice{{display:inline-flex;flex-direction:row;margin-right:.7rem}}
input,select,textarea,button{{font:inherit;color:inherit;border:1px solid #a8bfba;border-radius:.35rem;padding:.35rem .55rem}}
input[type=checkbox]{{accent-color:var(--accent)}}input[type=file]{{max-width:100%}}input[type=number]{{max-width:8rem}}
textarea{{width:100%;min-height:6rem}}button,.button{{background:var(--accent);color:white;border:0;border-radius:.35rem;padding:.45rem .8rem;text-decoration:none;cursor:pointer}}
fieldset{{border:1px solid var(--line);border-radius:.35rem;padding:.2rem .6rem .4rem;margin:0}}legend{{padding:0 .25rem}}details{{margin:.35rem 0}}
summary{{cursor:pointer;color:var(--accent);font-weight:650}}details form{{margin:.6rem 0}}.notice,.total,.empty{{padding:.75rem;background:#e1f3ec;border-radius:.4rem}}
.warning{{color:#8d3024}}.muted{{color:var(--muted)}}.stack>*{{margin-right:.5rem}}a{{color:var(--accent)}}.wide{{width:100%}}
</style></head><body>
<header><div class="wrap"><div class="top"><div><div class="brand">{e(organization)}</div><small>義工出勤管理</small></div>
<div class="stack"><small>{role} · {e(principal.name)}</small>{logout}</div></div><nav aria-label="功能">{links}</nav></div></header>
<main><div class="wrap"><h1>{VIEWS[view]}</h1>{alert}{content}</div></main></body></html>'''


def roster_view(people, memberships, groups, principal, token, duplicate_ids, appointments, labels):
    names = {row["id"]: row["name"] for row in groups}
    slots = {pid: slot for slot, pid in appointments.items()}
    rows = []
    for person in people:
        vid = person["id"]
        assigned = memberships.get(vid, ())
        member_labels = "、".join(names[group] for group in assigned)
        state = "啟用" if person["active"] else "停用"
        slot = slots.get(vid)
        role = f"★★★★ {e(labels.president)}" if slot == "president" else f"★ {e(names[slot])} {e(labels.leader)}" if slot in names else "—"
        if not principal.master:
            rows.append([e(person["name"]), e(member_labels), state, role])
            continue
        binding = "已綁定" if person["line_user_id"] else "未綁定"
        if person["archived"]:
            state = "已封存"
        elif vid in duplicate_ids:
            state += ' <span class="warning">重複資料</span>'
        controls = ""
        if not person["archived"]:
            safe_ids = fields(token, "edit", "roster", id=vid)
            controls = f'''<details><summary>編輯</summary>
<form method="post" action="/admin" class="grid">{safe_ids}{identity_fields(labels, person)}
{group_fields(groups, assigned, person["default_group"])}<button>儲存名冊</button></form>
<form method="post" action="/admin">{fields(token, "set_active", "roster", id=vid, enabled=1-person["active"])}
<button>{"停用" if person["active"] else "啟用"}義工</button></form>'''
            if person["line_user_id"]:
                controls += f'''<form method="post" action="/admin">{fields(token, "reset", "roster", id=vid)}
<label>解除綁定原因 <input name="reason" maxlength="500" required></label> <button>解除 LINE 綁定</button></form>'''
            elif vid in duplicate_ids:
                controls += f'''<form method="post" action="/admin">{fields(token, "archive", "roster", id=vid)}
<p>封存將保留出勤與稽核，該筆名冊不再參與 LINE 綁定。</p>
<label>封存原因 <input name="reason" maxlength="500" required></label>
<label class="choice"><input type="checkbox" name="confirm" value="yes" required> 確認封存此重複名冊</label>
<button>封存重複名冊</button></form>'''
            controls += "</details>"
        rows.append([e(person["name"]), e(member_labels), e(names[person["default_group"]]), state, role, binding,
                     e(f'{person["child_class"] or "—"} / {person["child_seat"] or "—"}'), controls])
    headings = (labels.name, "所屬組別", "預設組別", "狀態", "職務", "LINE", f"{labels.section}／{labels.number}", "操作") if principal.master else (
        labels.name, "所屬組別", "狀態", "職務")
    content = f'<section>{table(headings, rows, "目前沒有義工名冊。")}</section>'
    if not principal.master:
        return content
    appointments_forms = []
    for slot in SLOTS:
        holder = appointments.get(slot, "")
        label = f"★★★★ {labels.president}" if slot == "president" else f"★ {names[slot]} {labels.leader}"
        choices = option("", "無／解除任命") + "".join(
            option(person["id"], person["name"] + ("（目前無法登入）" if not person["active"] or person["archived"] else ""),
                   holder) for person in people if person["line_user_id"] and
            (person["id"] == holder or (person["active"] and not person["archived"])))
        appointments_forms.append(f'''<form action="/admin" method="post" class="grid">
{fields(token, "appointment", "roster", slot=slot)}
<label>{e(label)} <select name="volunteer_id">{choices}</select></label>
<label>原因 <input name="reason" maxlength="500" required></label>
<label class="choice"><input type="checkbox" name="confirm" value="yes" required> 確認</label>
<button>儲存任命</button></form>''')
    return content + f'''<section><h2>新增義工</h2><form method="post" action="/admin" class="grid">
{fields(token, "add", "roster")}{identity_fields(labels)}{group_fields(groups)}<button>新增義工</button></form></section>
<section><h2>批次匯入</h2><p><a href="/admin/template.xlsx">下載 Excel 範本</a>。每批最多 250 筆，共用組別設定。
依「{e("、".join(labels.fields))}」三欄排列，先預覽，再確認寫入。</p>
<form method="post" action="/admin/import/preview" enctype="multipart/form-data" class="grid">
{hidden("csrf", token)}{group_fields(groups)}
<label>上傳 Excel <input type="file" name="file" accept=".xlsx"></label>
<label class="wide">或從試算表貼上三欄資料 <textarea name="paste" maxlength="40000"></textarea></label>
<button>預覽匯入</button></form></section>
<section><h2>職務任命</h2><p>任命前請向本人核對已綁定的 LINE 帳號。任命只授予唯讀權限，LINE 綁定變更會撤銷任命。</p>
{"".join(appointments_forms)}</section>'''


def import_view(results, group_labels, primary, token, batch_id, labels):
    states = {"new": "新增", "repeat": "重複，略過", "invalid": "格式錯誤，請修正",
              "conflict": "與現有名冊或組別衝突，請先人工核對"}
    rows = [(str(index), e(name), e(key[1]) if key else "—", e(key[2]) if key else "—", states[state])
            for index, name, key, state in results]
    confirm = (f'<form method="post" action="/admin">{fields(token, "import", "roster", batch=batch_id)}'
               '<button>確認寫入名冊</button></form>') if batch_id else '<p class="warning">修正錯誤後請重新預覽。</p>'
    return (f'<section><h2>匯入預覽</h2><p>所屬組別：{e(group_labels)}。預設組別：{e(primary)}。</p>'
            f'{table(("列", *labels.fields, "結果"), rows, "沒有可匯入的資料。")}'
            f'{confirm}<a href="/admin?view=roster">返回義工名冊</a></section>')


def duration(seconds):
    if seconds is None:
        return "—"
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} 分 {rest:02d} 秒（{seconds / 3600:.2f} 小時）"


def stamp(value, zone):
    local = local_stamp(value, zone)
    return local.isoformat(" ", timespec="seconds") if local else "—"


def attendance_view(scope, groups, attendance, principal, view):
    filters, group_names, _, people, rows = scope
    options = option("", "全部授權組別") + "".join(option(g["id"], g["name"], filters["group"]) for g in groups)
    statuses = option("", "全部狀態") + "".join(option(k, v, filters["status"]) for k, v in STATUS.items())
    export_query = urlencode({key: value for key, value in filters.items() if value})
    now = attendance.clock().astimezone(attendance.zone)
    total = sum(row["duration_seconds"] or 0 for row in rows)
    form = f'''<section><form action="/admin" class="grid">{hidden("view", view)}
<label>月份 <input type="month" name="month" value="{e(filters["month"])}"></label>
<label>起日 <input type="date" name="start" value="{e(filters["start"])}"></label>
<label>迄日 <input type="date" name="end" value="{e(filters["end"])}"></label>
<label>組別 <select name="group">{options}</select></label>
<label>義工姓名 <input name="name" maxlength="120" value="{e(filters["name"])}"></label>
<label>狀態 <select name="status">{statuses}</select></label><button>查詢</button>
</form><p class="muted">填寫起日與迄日時，以日期範圍為準。已完成紀錄按簽退時間歸屬，其餘按簽到時間。</p></section>
<section><p class="total">共 {len(rows)} 筆 · 完成服務 {duration(total)}</p>
<p><a class="button" href="/admin/export.xlsx?{e(export_query)}">下載此範圍 Excel</a></p>'''
    if view == "reports":
        entries = []
        for group, label in group_names.items():
            done = [row for row in rows if row["group_id"] == group and row["status"] == "complete"]
            entries.append([e(label), str(len(done)), duration(sum(row["duration_seconds"] for row in done))])
        return form + table(("組別", "完成筆數", "服務合計"), entries, "沒有符合條件的資料。") + "</section>"
    entries = []
    for row in rows:
        status = STATUS[session_status(row, now, attendance.zone)]
        action = f' · <a href="/admin?view=exceptions&amp;record={row["id"]}">處理紀錄</a>' if principal.master else ""
        entries.append([e(row["volunteer_name"]), e(row["group_name"]), stamp(row["checked_in_at"], attendance.zone),
                        stamp(row["checked_out_at"], attendance.zone), duration(row["duration_seconds"]), status + action])
    return form + table(("姓名", "服務組別", "簽到", "簽退", "服務時間", "狀態"), entries,
                        "沒有符合條件的出勤紀錄。") + "</section>"


def adjustment_fields(zone, row=None):
    def value(key):
        return e(row[key]) if row else ""
    start = local_stamp(row["checked_in_at"], zone).isoformat(timespec="seconds") if row else ""
    end = local_stamp(row["checked_out_at"], zone).isoformat(timespec="seconds") if row and row["checked_out_at"] else ""
    return f'''<label>簽到 <input type="datetime-local" name="started_at" step="1" value="{start}" required></label>
<label>簽退 <input type="datetime-local" name="ended_at" step="1" value="{end}" required></label>
<label>活動 <input name="activity" maxlength="120" value="{value("activity")}"></label>
<label>班次 <input name="shift" maxlength="120" value="{value("shift")}"></label>
<label>原因 <input name="reason" maxlength="500" required></label>'''


def exceptions_view(rows, people, groups, token, attendance):
    now = attendance.clock().astimezone(attendance.zone)
    zone = attendance.zone
    entries = []
    for row in rows:
        state = session_status(row, now, zone)
        operation = f'''<details><summary>修正或補簽退</summary><form action="/admin" method="post" class="grid">
{fields(token, "correct", "exceptions", session_id=row["id"])}
{adjustment_fields(zone, row)}<button>儲存修正</button></form>'''
        if state == "exception" and row["status"] == "open":
            operation += f'''<form action="/admin" method="post">{fields(token, "resolve", "exceptions", id=row["id"])}
<label>原因 <input name="reason" maxlength="500" required></label> <button>標記跨日異常</button></form>'''
        entries.append([e(row["volunteer_name"]), e(row["group_name"]), stamp(row["checked_in_at"], zone),
                        stamp(row["checked_out_at"], zone), STATUS[state], operation + "</details>"])
    volunteers = option("", "請選擇義工") + "".join(option(row["id"], f'{row["name"]}（{row["child_class"] or "—"}/{row["child_seat"] or "—"}）')
        for row in people if not row["archived"])
    options = option("", "請選擇組別") + "".join(option(row["id"], row["name"]) for row in groups)
    listing = table(("姓名", "服務組別", "簽到", "簽退", "狀態", "操作"), entries, "沒有待處理的出勤異常。")
    return f'''<section><h2>出勤紀錄</h2>{listing}<p><a href="/admin?view=attendance">查詢其他紀錄</a></p></section>
<section><h2>補登服務</h2><p>請使用服務時區（{e(zone)}）的當地時間。</p><form action="/admin" method="post" class="grid">
{fields(token, "correct", "exceptions")}<label>義工 <select name="volunteer_id" required>{volunteers}</select></label>
<label>服務組別 <select name="group_id" required>{options}</select></label>
{adjustment_fields(zone)}<button>儲存補登</button></form></section>'''


def settings_view(groups, audit_rows, token, zone):
    actions = {"create": "新增名冊", "roster_update": "更新名冊", "memberships": "調整組別", "enable": "啟用義工",
               "disable": "停用義工", "identity_reset": "解除綁定", "group_update": "組別設定",
               "archive_duplicate": "封存重複名冊", "correct": "修正出勤", "backfill": "補登服務", "exception": "標記異常",
               "appointment": "調整職務", "appointment_revoked": "撤銷職務"}
    choices = {group["id"]: group["name"] for group in groups}
    audit_labels = {"name": "名稱", "active": "義工狀態", "enabled": "組別狀態", "default_group": "預設組別", "groups": "所屬組別",
                    "group_id": "服務組別", "checked_in_at": "簽到", "checked_out_at": "簽退", "duration_seconds": "服務時間",
                    "status": "狀態", "line_user_id": "LINE", "bound": "LINE", "archived": "封存",
                    "activity": "活動", "shift": "班次", "exception_detected_at": "發現異常",
                    "identity_updated": "已調整名冊核對資料"}

    def human(key, value):
        if key in ("default_group", "group_id"):
            return choices.get(value, "—")
        if key == "groups":
            return "、".join(choices.get(group, "—") for group in value)
        if key.endswith("_at"):
            return stamp(value, zone)
        if key == "duration_seconds":
            return duration(value)
        if key == "status":
            return STATUS.get("exception" if value == "overnight_exception" else value, "—")
        if key in ("bound", "line_user_id"):
            return "已綁定" if value else "未綁定"
        if key in ("active", "enabled", "archived", "identity_updated"):
            return "是" if value else "否"
        return value or "—"

    edits = []
    for row in audit_rows:
        before, after = (json.loads(row[key]) for key in ("before_json", "after_json"))
        changes = "".join(f'<li>{label}：{e(human(k, before[k])) if k in before else "—"} → '
                          f'{e(human(k, after[k])) if k in after else "—"}</li>' for k, label in audit_labels.items()
                          if before.get(k) != after.get(k))
        subject = after.get("name") or row["subject_name"] or before.get("name") or ""
        edits.append([stamp(row["occurred_at"], zone), e(row["actor"]), e(actions.get(row["action"], "資料修改")),
                      e(subject), e(row["reason"]), f'<details><summary>查看變更</summary><ul>{changes}</ul></details>' if changes else "—"])
    group_forms = "".join(f'''<form action="/admin" method="post" class="grid">{fields(token, "group", "settings", group_id=row["id"])}
<label>組別名稱 <input name="name" value="{e(row["name"])}" maxlength="80" required></label>
<label>狀態 <select name="enabled">{option("1", "啟用", str(row["enabled"]))}{option("0", "停用", str(row["enabled"]))}</select></label>
<button>儲存組別</button></form>''' for row in groups)
    audit = table(("時間", "管理員", "操作", "對象", "原因", "內容"), edits, "尚無異動紀錄。")
    return f'''<section><h2>組別設定</h2>{group_forms}</section><section><h2>稽核紀錄</h2>{audit}</section>
<section><h2>技術支援</h2><p>登入或儲存遇到問題時，請將畫面顯示的參考碼提供給系統維護人員。</p></section>'''

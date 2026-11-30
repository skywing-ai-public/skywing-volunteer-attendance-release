"""Protected administration and four-sheet export."""

from __future__ import annotations

import base64
import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from email import policy
from email.parser import BytesParser
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from .access import Principal, appoint, roster_principal
from .admin_views import (VIEWS, attendance_view, e, exceptions_view, import_view, layout,
                          roster_view, settings_view)
from .app import GROUPS, UTC, roster_key
from .reporting import attendance_scope, membership_map, roster, session_status, visible_groups, workbook
from .roster_import import MAX_UPLOAD, evaluate, read_rows, template

login_log = logging.getLogger("uvicorn.error")


def install_admin(app: FastAPI, attendance, *, secure_cookie, production, line_login):
    failures = {}
    sessions = {}
    csrf_key = secrets.token_bytes(32)
    diagnostic_key = secrets.token_bytes(32)
    session_age = 3600
    batches = {}
    notices = {}
    line_flows = {}
    line_messages = {
        "expired": "LINE 登入已過期或使用過，請從此頁重新開始。",
        "cancelled": "LINE 登入未完成，您可以重新開始。",
        "denied": "此 LINE 帳號目前沒有後台權限。請向部署單位管理員確認名冊綁定及任命。",
        "failed": "無法驗證 LINE 登入，請稍後重試或聯絡管理員。",
    }

    def require_https(request):
        if production and request.url.scheme != "https":
            raise HTTPException(403, "管理後台僅接受 HTTPS")

    def authenticate(request, username, password, *, challenge=False):
        require_https(request)
        now = time.monotonic()
        peer = request.headers.get("cf-connecting-ip", "loopback") if production else "local"
        if len(peer) > 64:
            peer = "unknown"
        for key in list(failures):
            if failures[key][0] <= now:
                del failures[key]
        until, count = failures.get(peer, (now + 300, 0))
        global_until, global_count = failures.get(None, (now + 300, 0))

        if count >= 8 or global_count >= 80:
            remaining = [expiry - now for total, cap, expiry in
                         ((count, 8, until), (global_count, 80, global_until)) if total >= cap]
            retry = str(int(max(remaining)) + 1)
            raise HTTPException(429, "登入嘗試過多，請稍候再試。", headers={"Retry-After": retry})
        expected_user = os.environ.get("SVA_ADMIN_USER", "")
        expected_password = os.environ.get("SVA_ADMIN_PASSWORD", "")
        user_matches = hmac.compare_digest(username.encode(), expected_user.encode())
        password_matches = hmac.compare_digest(password.encode(), expected_password.encode())
        principal = (Principal(expected_user) if expected_user and expected_password and user_matches and password_matches
                     else None)
        if principal is None:
            failures[peer] = (until, count + 1)
            failures[None] = (global_until, global_count + 1)
            headers = {"WWW-Authenticate": 'Basic realm="SVA Admin"'} if challenge else None
            raise HTTPException(401, "帳號或密碼不正確，請確認鍵盤與自動填入的內容。", headers=headers)
        return principal

    def session_actor(request):
        require_https(request)
        session = sessions.get(request.cookies.get("sva_admin_session"))
        if session and session[1] > time.monotonic():
            prior = session[0]
            if prior.master:
                return prior
            actual = roster_principal(attendance, prior.subject)
            if actual and actual.grant == prior.grant:
                return actual
            sessions.pop(request.cookies.get("sva_admin_session"), None)
        return None

    def credentials(request: Request) -> Principal:
        if production:
            actor = session_actor(request)
            if actor is None:
                raise HTTPException(401, "需要管理員登入", headers={"Cache-Control": "no-store"})
            return actor
        raw = request.headers.get("authorization", "")
        if not raw:
            raise HTTPException(401, "需要管理員登入", headers={"WWW-Authenticate": 'Basic realm="SVA Admin"'})
        try:
            scheme, encoded = raw.split(" ", 1)
            if scheme.lower() != "basic":
                raise ValueError
            username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
        except (ValueError, UnicodeError):
            username = password = ""
        return authenticate(request, username, password, challenge=True)

    def csrf_token(nonce: str) -> str:
        return hmac.new(csrf_key, nonce.encode(), hashlib.sha256).hexdigest()

    def validate_csrf(request: Request, form: dict):
        nonce = request.cookies.get("sva_admin_nonce", "")
        supplied = form.get("csrf", "")
        if not nonce or not hmac.compare_digest(supplied.encode(), csrf_token(nonce).encode()):
            raise HTTPException(403, "CSRF validation failed")

    def protect(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def admin_cookie(response, key, value, *, samesite="strict"):
        response.set_cookie(key, value, httponly=True, secure=secure_cookie,
                            samesite=samesite, path="/admin", max_age=session_age)

    def diagnostic_token(reference, purpose):
        proof = hmac.new(diagnostic_key, f"{purpose}:{reference}".encode(), hashlib.sha256).hexdigest()
        return f"{reference}.{proof}"

    def diagnostic_reference(token, purpose):
        if re.fullmatch(r"[0-9a-f]{16}\.[0-9a-f]{64}", token or ""):
            reference = token.split(".", 1)[0]
            if hmac.compare_digest(token, diagnostic_token(reference, purpose)):
                return reference
        return None

    def login_page(request, reference, message="", status_code=200, headers=None):
        nonce = request.cookies.get("sva_admin_nonce", "")
        new_nonce = not re.fullmatch(r"[A-Za-z0-9_-]{32}", nonce)
        if new_nonce:
            nonce = secrets.token_urlsafe(24)
        line_entry = ('<p><a href="/admin/line/start">使用 LINE 登入（電腦可掃描 QR 碼）</a></p>'
                      if line_login else '<p>LINE 登入目前無法使用。</p>')
        body = f'''<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>義工出勤管理員登入</title>
<style>body{{font:16px system-ui;max-width:24rem;margin:3rem auto;padding:0 1rem}}
label{{display:block;margin:1rem 0}}input,button{{font:inherit;padding:.5rem}}
input:not([type=hidden]){{display:block;width:100%;box-sizing:border-box}}</style>
<h1>義工出勤管理員登入</h1><p>{e(attendance.organization)}</p>{f'<p role="alert">{e(message)}</p>' if message else ''}
{line_entry}<p><a href="/privacy">個人資料使用說明</a></p><h2>管理員密碼登入</h2>
<form action="/admin/login" method="post">
<input type="hidden" name="csrf" value="{csrf_token(nonce)}">
<input type="hidden" name="attempt" value="{diagnostic_token(reference, 'form')}">
<label>帳號 <input name="username" autocomplete="username" required></label>
<label>密碼 <input name="password" type="password" autocomplete="current-password" required></label>
<button>登入</button></form><small>登入參考碼 {reference}</small></html>'''
        response = protect(Response(body, media_type="text/html", status_code=status_code, headers=headers))
        response.headers["X-SVA-Login-Reference"] = reference
        if new_nonce:
            admin_cookie(response, "sva_admin_nonce", nonce)
        return response

    async def bounded_body(request, limit):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise HTTPException(413)
            body.extend(chunk)
        return bytes(body)

    async def form_values(request, *, limit=16 * 1024, fields=32):
        body = await bounded_body(request, limit)
        try:
            return parse_qs(body.decode(), keep_blank_values=True, max_num_fields=fields)
        except (UnicodeError, ValueError):
            raise HTTPException(400, "表單格式無效")

    def issue_session(request, actor, destination):
        now = time.monotonic()
        for token, (_, expires) in list(sessions.items()):
            if expires <= now:
                del sessions[token]
        sessions.pop(request.cookies.get("sva_admin_session"), None)
        if len(sessions) >= 128:
            del sessions[next(iter(sessions))]
        token = secrets.token_urlsafe(32)
        sessions[token] = (actor, now + session_age)
        response = protect(RedirectResponse(destination, status_code=303))
        admin_cookie(response, "sva_admin_session", token, samesite="strict" if actor.master else "lax")
        admin_cookie(response, "sva_admin_nonce", secrets.token_urlsafe(24))
        return response

    @app.get("/privacy", response_class=Response)
    async def privacy():
        labels = attendance.labels
        fields = '、'.join(e(value) for value in labels.fields)
        body = f"""<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>義工出勤個人資料使用說明</title>
<h1>{e(attendance.organization)}義工出勤個人資料使用說明</h1>
<p>本服務使用{fields}核對預載名冊，並以 LINE 識別碼綁定義工身分。
簽到、簽退、所屬服務組別與服務時間用於出勤管理、補登稽核與服務報表。</p>
<p>部署單位授權的管理員可管理名冊及出勤。指定{e(labels.leader)}與{e(labels.president)}可依職務查閱出勤及報表，
其畫面和匯出不包含核對欄位或原始 LINE 識別碼。</p>
<p>{e(labels.retention)}</p><p>{e(labels.contact)}</p>
<p><a href="/admin">返回登入</a></p></html>"""
        return protect(Response(body, media_type="text/html"))

    if production:
        @app.get("/admin/line/start")
        async def line_start(request: Request):
            require_https(request)
            if not line_login:
                return login_page(request, secrets.token_hex(8), "LINE 登入目前無法使用。", 503)
            previous = request.cookies.get("sva_line_browser")
            if previous:
                for state, flow in list(line_flows.items()):
                    if flow[0] == previous:
                        line_flows.pop(state, None)
            browser, state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(4))
            temporary(line_flows, state, (browser, nonce, verifier, time.monotonic() + 300), limit=256, ttl=300)
            response = protect(RedirectResponse(line_login.authorize(state, nonce, verifier), status_code=303))
            response.set_cookie("sva_line_browser", browser, max_age=300, path="/admin/line", secure=True,
                                httponly=True, samesite="lax")
            return response

        @app.get("/admin/line/callback")
        async def line_callback(request: Request):
            require_https(request)
            state = request.query_params.get("state", "")
            code = request.query_params.get("code", "")
            flow = line_flows.get(state)
            browser = request.cookies.get("sva_line_browser", "")
            result = "expired"
            response = None
            if line_login and flow and browser.isascii() and hmac.compare_digest(browser, flow[0]):
                line_flows.pop(state, None)
                if time.monotonic() < flow[3]:
                    if not code or not code.isascii() or len(code) > 2048 or "error" in request.query_params:
                        result = "cancelled"
                    else:
                        try:
                            subject = await asyncio.to_thread(line_login.subject, code, flow[1], flow[2])
                        except (OSError, ValueError):
                            result = "failed"
                        else:
                            actor = roster_principal(attendance, subject)
                            result = "denied"
                            if actor:
                                response = issue_session(request, actor, "/admin")
            if response is None:
                response = protect(RedirectResponse(f"/admin?line_result={result}", status_code=303))
            response.delete_cookie("sva_line_browser", path="/admin/line", secure=True, httponly=True, samesite="lax")
            return response

        @app.post("/admin/login")
        async def login(request: Request):
            require_https(request)
            try:
                values = await form_values(request, limit=4096, fields=4)
            except HTTPException as exc:
                reference = secrets.token_hex(8)
                login_log.info("sva_admin ref=%s stage=submit csrf=unchecked auth=unchecked status=%d issued=no",
                               reference, exc.status_code)
                return login_page(request, reference, "無法讀取登入表單，請重新輸入。", exc.status_code)
            form = {key: entries[-1] for key, entries in values.items()}
            reference = diagnostic_reference(form.get("attempt"), "form") or secrets.token_hex(8)
            try:
                validate_csrf(request, form)
            except HTTPException:
                has_nonce = bool(request.cookies.get("sva_admin_nonce"))
                login_log.info("sva_admin ref=%s stage=submit csrf=%s auth=unchecked status=403 issued=no",
                               reference, "mismatch" if has_nonce else "missing_cookie")
                message = ("登入表單已失效，請在此頁重新輸入。" if has_nonce else
                           "瀏覽器未送出登入 Cookie，請允許此網站的 Cookie 後重試。")
                return login_page(request, reference, message, 403)
            try:
                actor = authenticate(request, form.get("username", ""), form.get("password", ""))
            except HTTPException as exc:
                login_log.info("sva_admin ref=%s stage=submit csrf=pass auth=%s status=%d issued=no",
                               reference, "throttled" if exc.status_code == 429 else "mismatch", exc.status_code)
                message = exc.detail
                if exc.status_code == 429:
                    message = f"登入嘗試過多，請等候 {exc.headers['Retry-After']} 秒後再試。"
                return login_page(request, reference, message, exc.status_code, exc.headers)
            response = issue_session(request, actor, f"/admin?login_attempt={diagnostic_token(reference, 'redirect')}")
            login_log.info("sva_admin ref=%s stage=submit csrf=pass auth=match status=303 issued=yes", reference)
            return response

    def nonce_for(request):
        return request.cookies.get("sva_admin_nonce") or secrets.token_urlsafe(24)

    def show(request, principal, view, content, *, notice="", status_code=200, nonce=None):
        nonce = nonce or nonce_for(request)
        body = layout(attendance.organization, principal, view, content, csrf_token(nonce), production, attendance.labels, notice)
        response = protect(Response(body, media_type="text/html", status_code=status_code))
        admin_cookie(response, "sva_admin_nonce", nonce)
        return response

    def render(request, principal, view, *, notice="", status_code=200):
        nonce = nonce_for(request)
        token = csrf_token(nonce)
        with closing(attendance.connect()) as db:
            db.execute("BEGIN")
            groups = visible_groups(db, principal)
            if view == "roster":
                people = roster(db, principal)
                memberships = membership_map(db, tuple(row["id"] for row in groups))
                duplicates = set()
                if principal.master:
                    duplicates = {row[0] for row in db.execute("""SELECT v.id FROM volunteers v
                        WHERE v.archived=0 AND EXISTS (SELECT 1 FROM volunteers other
                        WHERE other.archived=0 AND other.id<>v.id AND
                        (other.match_name,other.child_class,other.child_seat)=(v.match_name,v.child_class,v.child_seat))""")}
                appointments = {row["slot"]: row["volunteer_id"] for row in db.execute(
                    "SELECT slot,volunteer_id FROM appointments")}
                content = roster_view(people, memberships, groups, principal, token, duplicates, appointments, attendance.labels)
            elif view == "exceptions":
                record = request.query_params.get("record")
                if record is not None and not re.fullmatch(r"[0-9]{1,18}", record):
                    raise ValueError("找不到該出勤紀錄")
                rows = db.execute("""SELECT s.*,v.name volunteer_name,g.name group_name FROM sessions s
                    JOIN volunteers v ON v.id=s.volunteer_id JOIN groups g ON g.id=s.group_id
                    WHERE s.id=? OR (? IS NULL AND s.status<>'complete') ORDER BY s.checked_in_at DESC""",
                    (record, record)).fetchall()
                content = exceptions_view(rows, roster(db, principal), groups, token, attendance)
            elif view == "settings":
                audits = db.execute("""SELECT a.*,v.name AS subject_name FROM audit_log a
                    LEFT JOIN sessions s ON a.entity_type='session' AND a.entity_id=CAST(s.id AS TEXT)
                    LEFT JOIN volunteers v ON (a.entity_type='volunteer' AND a.entity_id=CAST(v.id AS TEXT))
                        OR v.id=s.volunteer_id ORDER BY a.id DESC LIMIT 50""").fetchall()
                content = settings_view(groups, audits, token, attendance.zone)
            else:
                scope = attendance_scope(db, attendance, principal, request.query_params)
                content = attendance_view(scope, groups, attendance, principal, view)
        return show(request, principal, view, content, notice=notice, status_code=status_code, nonce=nonce)

    def expired(request, reference, *, download=False):
        message = "登入已失效，請重新登入。"
        if not download:
            message += "本次提交未執行；若之前已提交，請先確認名冊或出勤紀錄，再決定是否重試。"
        return login_page(request, reference, message, 401)

    def request_view(request, principal):
        view = request.query_params.get("view", "roster")
        if view not in VIEWS:
            raise ValueError("找不到該功能")
        if not principal.master and view in ("exceptions", "settings"):
            raise PermissionError("此帳號只可查詢授權組別")
        return view

    @app.get("/admin", response_class=Response)
    async def admin_get(request: Request):
        redirect_reference = diagnostic_reference(request.query_params.get("login_attempt"), "redirect")
        reference = redirect_reference or secrets.token_hex(8)
        present = bool(request.cookies.get("sva_admin_session"))
        principal = session_actor(request) if production else credentials(request)
        if principal is not None:
            try:
                view = request_view(request, principal)
                notice_entry = notices.get(request.query_params.get("saved"))
                notice = notice_entry[1] if notice_entry and notice_entry[0] == principal else ""
                response = render(request, principal, view, notice=notice)
            except (PermissionError, ValueError) as exc:
                code = 403 if isinstance(exc, PermissionError) else 400
                response = show(request, principal, "roster", "", notice=str(exc), status_code=code)
        else:
            message = line_messages.get(request.query_params.get("line_result"), "")
            if present:
                message = message or "登入已失效或職務權限已變更，請重新登入。"
            elif request.query_params.get("login_attempt"):
                message = "瀏覽器未送出登入 Cookie，請允許此網站的 Cookie 後重新登入。"
            response = login_page(request, reference, message)
        if production:
            login_log.info("sva_admin ref=%s stage=%s session_present=%s session_valid=%s dashboard=%s status=%d",
                           reference, "redirect" if redirect_reference else "get", "yes" if present else "no",
                           "yes" if principal else "no", "yes" if principal and response.status_code == 200 else "no",
                           response.status_code)
        return response

    if production:
        @app.post("/admin/logout")
        async def logout(request: Request):
            principal = session_actor(request)
            if not principal:
                return expired(request, secrets.token_hex(8))
            values = await form_values(request, limit=4096, fields=1)
            try:
                validate_csrf(request, {key: entries[-1] for key, entries in values.items()})
            except HTTPException:
                return show(request, principal, "roster", "", notice="表單已失效，請重新開啟頁面。", status_code=403)
            sessions.pop(request.cookies.get("sva_admin_session"), None)
            response = protect(RedirectResponse("/admin", status_code=303))
            for key in ("sva_admin_session", "sva_admin_nonce"):
                response.delete_cookie(key, path="/admin", secure=secure_cookie, httponly=True, samesite="strict")
            return response

    def principal_for(request):
        return session_actor(request) if production else credentials(request)

    def temporary(entries, identifier, value, *, limit, ttl):
        if len(entries) >= limit:
            entries.pop(next(iter(entries)))
        entries[identifier] = value
        asyncio.get_running_loop().call_later(ttl, entries.pop, identifier, None)

    def workbook_response(blob, filename):
        return protect(Response(blob, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                headers={"Content-Disposition": f'attachment; filename="{filename}"'}))

    @app.get("/admin/template.xlsx")
    async def download_template(request: Request):
        principal = principal_for(request)
        if not principal:
            return expired(request, secrets.token_hex(8), download=True)
        if not principal.master:
            return show(request, principal, "roster", "", notice="此帳號無法匯入名冊。", status_code=403)
        return workbook_response(template(attendance.labels.fields), "sva-roster-template.xlsx")

    async def uploaded_form(request):
        content_type = request.headers.get("content-type", "")
        if (not content_type.lower().startswith("multipart/form-data;") or len(content_type) > 200
                or "\r" in content_type or "\n" in content_type):
            raise ValueError("請使用名冊頁面的匯入表單")
        body = await bounded_body(request, MAX_UPLOAD + 128 * 1024)
        envelope = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + body)
        parts = list(envelope.iter_parts())
        if not 1 <= len(parts) <= 8 or envelope.defects:
            raise ValueError("無法讀取匯入表單")
        values, upload = {}, b""
        for part in parts:
            key = part.get_param("name", header="content-disposition")
            if part.is_multipart() or key not in ("file", "csrf", "paste", "groups", "default_group"):
                raise ValueError("匯入表單格式不正確")
            data = part.get_payload(decode=True) or b""
            if key == "file":
                if upload or len(data) > MAX_UPLOAD or (data and not (part.get_filename() or "").lower().endswith(".xlsx")):
                    raise ValueError("請上傳不超過 256 KB 的 .xlsx 檔案")
                upload = data
            else:
                values.setdefault(key, []).append(data.decode("utf-8"))
        return values, upload

    @app.post("/admin/import/preview")
    async def preview(request: Request):
        principal = principal_for(request)
        reference = secrets.token_hex(8)
        if not principal:
            return expired(request, reference)
        if not principal.master:
            return show(request, principal, "roster", "", notice="此帳號無法匯入名冊。", status_code=403)
        try:
            values, upload = await uploaded_form(request)
            if principal_for(request) != principal:
                return expired(request, reference)
            form = {key: entries[-1] for key, entries in values.items()}
            validate_csrf(request, form)
            pasted = form.get("paste", "")
            if len(pasted) > 40000:
                raise ValueError("貼上資料過長")
            rows = read_rows(upload, pasted, attendance.labels.fields)
            with closing(attendance.connect()) as db:
                db.execute("BEGIN")
                groups, primary = attendance.selected_groups(db, values.get("groups", []), form.get("default_group", ""))
                results = evaluate(db, rows, groups, primary)
                labels = {row["id"]: row["name"] for row in visible_groups(db, principal)}
        except (ValueError, UnicodeError, HTTPException) as exc:
            if isinstance(exc, HTTPException):
                message = "表單已失效，請返回名冊頁重新預覽。" if exc.status_code == 403 else "匯入表單過大或格式不正確。"
                code = exc.status_code
            else:
                message = "請使用 UTF-8 文字及 Excel 範本。" if isinstance(exc, UnicodeError) else str(exc)
                code = 400
            return show(request, principal, "roster", '<p><a href="/admin?view=roster">返回義工名冊</a></p>',
                        notice=message, status_code=code)
        batch_id = ""
        if all(state in ("new", "repeat") for _, _, _, state in results):
            batch_id = secrets.token_urlsafe(24)
            session = request.cookies.get("sva_admin_session")
            temporary(batches, batch_id, (principal, session, rows, groups, primary), limit=16, ttl=600)
        nonce = nonce_for(request)
        content = import_view(results, "、".join(labels[group] for group in groups), labels[primary],
                              csrf_token(nonce), batch_id, attendance.labels)
        return show(request, principal, "roster", content, nonce=nonce)

    def apply_batch(request, db, principal, key, now):
        batch = batches.get(key)
        if not batch or batch[:2] != (principal, request.cookies.get("sva_admin_session")):
            raise ValueError("匯入預覽已失效或已確認，請核對名冊後重新預覽。")
        _, _, rows, groups, primary = batch
        groups, primary = attendance.selected_groups(db, groups, primary)
        results = evaluate(db, rows, groups, primary)
        if any(state not in ("new", "repeat") for _, _, _, state in results):
            raise ValueError("名冊已有變更，未寫入任何資料。請重新預覽並處理衝突。")
        added = 0
        for _, name, identity, state in results:
            if state == "new":
                attendance.insert_volunteer(db, name, groups, primary, identity, now, principal.name)
                added += 1
        return f"匯入完成：新增 {added} 筆，略過 {len(results) - added} 筆重複資料。"

    def reason_for(form):
        reason = form.get("reason", "").strip()
        if not reason or len(reason) > 500:
            raise ValueError("請填寫 500 字以內的原因")
        return reason

    def correct(form, actor):
        reason = reason_for(form)
        start, end = (datetime.fromisoformat(form[key]) for key in ("started_at", "ended_at"))
        if start.tzinfo or end.tzinfo:
            raise ValueError("請依服務時區填寫簽到與簽退時間")
        activity, shift = (form.get(key, "").strip() for key in ("activity", "shift"))
        if max(len(activity), len(shift)) > 120:
            raise ValueError("活動或班次不可超過 120 字")
        session_id = int(form["session_id"]) if form.get("session_id") else None
        if session_id is not None:
            with closing(attendance.connect()) as db:
                row = db.execute("SELECT volunteer_id,group_id FROM sessions WHERE id=?", (session_id,)).fetchone()
            if not row:
                raise ValueError("找不到該出勤紀錄")
            vid, group = row
        else:
            vid, group = int(form["volunteer_id"]), form.get("group_id", "")
        attendance.backfill_session(volunteer_id=vid, group_id=group, started_at=start.replace(tzinfo=attendance.zone),
            ended_at=end.replace(tzinfo=attendance.zone), actor=actor, reason=reason, session_id=session_id,
            activity=activity, shift=shift)
        return "已儲存出勤紀錄及稽核。"

    def mutate(request, principal, action, form, values):
        actor = principal.name
        now = attendance.clock().astimezone(UTC)
        if action == "correct":
            return correct(form, actor)
        groups = values.get("groups", [])
        primary = form.get("default_group", "")
        notice = "已儲存。"
        with closing(attendance.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if action == "add":
                key = roster_key(form["name"], form["child_class"], form["child_seat"] if "child_seat" in form else form["seat"])
                attendance.insert_volunteer(db, form["name"], groups, primary, key, now.isoformat(), actor)
                notice = "已新增義工。"
            elif action == "import":
                notice = apply_batch(request, db, principal, form["batch"], now.isoformat())
            elif action in ("edit", "memberships", "roster"):
                vid = int(form["id"])
                key = None
                if action != "memberships":
                    current = db.execute("SELECT name FROM volunteers WHERE id=?", (vid,)).fetchone()
                    if not current:
                        raise ValueError("找不到該義工")
                    key = (form.get("name", current["name"]), form["child_class"], form.get("child_seat", form.get("seat", "")))
                attendance.update_roster(db, vid, actor, identity=key,
                    memberships=groups if action != "roster" else None, default_group=primary)
            elif action in ("set_active", "reset", "archive"):
                vid = int(form["id"])
                before = db.execute("SELECT * FROM volunteers WHERE id=? AND archived=0", (vid,)).fetchone()
                if not before:
                    raise ValueError("找不到可修改的義工")
                if action == "archive":
                    if form.get("confirm") != "yes":
                        raise ValueError("請確認封存此重複名冊")
                    attendance.archive_duplicate(db, vid, actor, reason_for(form))
                    notice = "已封存未綁定的重複名冊。出勤及稽核均保留。"
                elif action == "set_active":
                    enabled = form.get("enabled")
                    if enabled not in ("0", "1"):
                        raise ValueError("請選擇有效狀態")
                    if before["active"] != int(enabled):
                        db.execute("UPDATE volunteers SET active=? WHERE id=?", (int(enabled), vid))
                        attendance._audit(db, actor, "enable" if enabled == "1" else "disable", "volunteer", vid,
                                          "調整名冊狀態", before, {**dict(before), "active": int(enabled)}, now)
                else:
                    reason = reason_for(form)
                    if not before["line_user_id"]:
                        raise ValueError("該義工尚未綁定 LINE")
                    db.execute("UPDATE volunteers SET line_user_id=NULL WHERE id=?", (vid,))
                    attendance._audit(db, actor, "identity_reset", "volunteer", vid, reason,
                                      {"bound": True}, {"bound": False}, now)
            elif action == "group":
                gid, enabled, name = form.get("group_id"), form.get("enabled"), form.get("name", "").strip()
                if gid not in GROUPS or enabled not in ("0", "1") or (gid == "administration" and enabled == "0") or not 1 <= len(name) <= 80:
                    raise ValueError("請確認組別名稱及狀態。行政組須維持啟用。")
                before = db.execute("SELECT * FROM groups WHERE id=?", (gid,)).fetchone()
                db.execute("UPDATE groups SET enabled=?,name=? WHERE id=?", (int(enabled), name, gid))
                attendance._audit(db, actor, "group_update", "group", gid, "調整組別設定", before,
                                  {**dict(before), "enabled": int(enabled), "name": name}, now)
            elif action == "resolve":
                sid, reason = int(form["id"]), reason_for(form)
                before = db.execute("SELECT * FROM sessions WHERE id=? AND status='open'", (sid,)).fetchone()
                if not before or session_status(before, now.astimezone(attendance.zone), attendance.zone) != "exception":
                    raise ValueError("僅可標記前一日或更早的未簽退紀錄")
                db.execute("UPDATE sessions SET status='overnight_exception',exception_detected_at=? WHERE id=?",
                           (now.isoformat(), sid))
                attendance._audit(db, actor, "exception", "session", sid, reason, before,
                                  {**dict(before), "status": "overnight_exception", "exception_detected_at": now.isoformat()}, now)
            elif action == "appointment":
                if form.get("confirm") != "yes":
                    raise ValueError("請確認職務任命或解除")
                holder = int(form["volunteer_id"]) if form.get("volunteer_id") else None
                appoint(db, attendance, form.get("slot"), holder, actor, reason_for(form))
                notice = "已更新職務及查閱權限。"
            db.commit()
        if action == "import":
            batches.pop(form["batch"], None)
        return notice

    action_views = dict.fromkeys(("add", "import", "edit", "memberships", "roster", "set_active", "reset", "archive"), "roster")
    action_views.update(group="settings", resolve="exceptions", correct="exceptions")
    action_views["appointment"] = "roster"

    @app.post("/admin", response_class=Response)
    async def admin_post(request: Request):
        reference = secrets.token_hex(8)
        principal = principal_for(request)
        present = bool(request.cookies.get("sva_admin_session"))

        def log(stage, status, action="none", committed=False, valid=None):
            if production:
                login_log.info("sva_admin ref=%s stage=mutation session_present=%s session_valid=%s csrf=%s action=%s committed=%s status=%d",
                    reference, "yes" if present else "no", "yes" if (bool(principal) if valid is None else valid) else "no",
                    stage, action, "yes" if committed else "no", status)

        if not principal:
            log("unchecked", 401)
            return expired(request, reference)
        if not principal.master:
            log("unchecked", 403)
            return show(request, principal, "roster", "", notice="此帳號只可查詢，沒有編輯權限。", status_code=403)
        try:
            values = await form_values(request)
        except HTTPException as exc:
            log("unchecked", exc.status_code)
            return show(request, principal, "roster", "", notice="無法讀取表單，本次提交未執行。", status_code=exc.status_code)
        if production and session_actor(request) != principal:
            log("unchecked", 401, valid=False)
            return expired(request, reference)
        form = {key: entries[-1] for key, entries in values.items()}
        action = form.get("action")
        view = action_views.get(action, "roster")
        try:
            validate_csrf(request, form)
        except HTTPException:
            log("fail", 403, action if action in action_views else "unknown")
            return render(request, principal, view, notice=f"表單已失效，本次提交未執行。參考碼 {reference}。", status_code=403)
        if action not in action_views:
            log("pass", 400, "unknown")
            return render(request, principal, view, notice="操作不適用。", status_code=400)
        try:
            notice = mutate(request, principal, action, form, values)
        except (KeyError, ValueError, OverflowError, sqlite3.IntegrityError) as exc:
            log("pass", 400, action)
            if isinstance(exc, sqlite3.IntegrityError) and str(exc) == "duplicate_roster_identity":
                message = "這組名冊身分已在名冊中，沒有新增或覆寫資料。請核對現有名冊。"
            elif isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) and any(ord(char) > 127 for char in str(exc)[:1]):
                message = str(exc)
            else:
                message = "請檢查必填欄位、組別或時間範圍；未寫入資料。"
            return render(request, principal, view, notice=message, status_code=400)
        except sqlite3.OperationalError:
            log("pass", 503, action)
            return show(request, principal, view, "", notice=f"本次無法儲存。請先核對資料再重試。參考碼 {reference}。",
                        status_code=503)
        temporary(notices, reference, (principal, notice), limit=120, ttl=120)
        log("pass", 303, action, committed=True)
        return protect(RedirectResponse(f"/admin?view={view}&saved={reference}", status_code=303))

    @app.get("/admin/export.xlsx")
    async def export(request: Request):
        principal = principal_for(request)
        if not principal:
            return expired(request, secrets.token_hex(8), download=True)
        try:
            with closing(attendance.connect()) as db:
                db.execute("BEGIN")
                scope = attendance_scope(db, attendance, principal, request.query_params)
        except (PermissionError, ValueError) as exc:
            return show(request, principal, "reports", "", notice=str(exc),
                        status_code=403 if isinstance(exc, PermissionError) else 400)
        return workbook_response(workbook(scope, attendance), "sva-attendance.xlsx")

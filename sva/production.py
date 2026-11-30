"""Production app factory and LINE Reply API client."""

import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .app import create_app
from .config import credentials_dir, public_origin
from .line_login import load_config


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def line_api(token, path, method="GET", payload=None, *, image=False):
    host = "api-data.line.me" if image else "api.line.me"
    data = payload if image else json.dumps(payload).encode() if payload is not None else None
    request = Request(f"https://{host}/v2/bot{path}", data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "image/png" if image else "application/json",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=5) as response:
            body = response.read()
            return response.status, json.loads(body) if body else {}
    except HTTPError as exc:
        exc.close()
        return exc.code, {}
    except (URLError, OSError):
        return 0, {}


def credential(name):
    return (credentials_dir() / name).read_text(encoding="utf-8").strip()


def valid_admin_password(password):
    common_weak = {"123456", "password1", "qwerty1", "abc123", "letmein1"}
    return (len(password) >= 6 and re.search(r"[A-Za-z]", password)
            and re.search(r"[0-9]", password) and password.casefold() not in common_weak)


def check_channel(token):
    expected = os.environ.get("SVA_EXPECTED_BOT", "")
    if not re.fullmatch(r"@[A-Za-z0-9_.-]{1,40}", expected):
        raise RuntimeError("Set SVA_EXPECTED_BOT to the dedicated bot Basic ID")
    if not token:
        raise RuntimeError("Messaging API credential is empty")
    status, info = line_api(token, "/info")
    if status != 200 or info.get("basicId") != expected:
        raise RuntimeError("LINE account verification failed")
    status, _ = line_api(token, "/message/validate/reply", "POST", {
        "messages": [{"type": "text", "text": "義工出勤"}],
    })
    if status != 200:
        raise RuntimeError("LINE Reply message validation failed")


def build():
    os.environ["SVA_ENV"] = "production"
    origin = public_origin()
    for setting in ("SVA_ORGANIZATION", "SVA_DB_PATH", "SVA_PRIVACY_RETENTION", "SVA_PRIVACY_CONTACT"):
        if not os.environ.get(setting, "").strip():
            raise RuntimeError(f"Set {setting} before production startup")
    os.environ["SVA_PRIVACY_URL"] = origin + "/privacy"
    username = credential("admin-user")
    if not username or not username.isprintable():
        raise RuntimeError("Administrator username is empty or invalid")
    os.environ["SVA_ADMIN_USER"] = username
    password = credential("admin-password")
    if len(password) < 16 or not valid_admin_password(password):
        raise RuntimeError("Use a unique administrator password of 16 or more characters with an English letter and digit")
    os.environ["SVA_ADMIN_PASSWORD"] = password
    token = credential("line-access-token")
    secret = credential("line-channel-secret").encode()
    if not secret:
        raise RuntimeError("Messaging API channel secret is empty")
    config_path = credentials_dir() / "line-login"
    line_login = load_config(config_path, origin) if config_path.is_dir() else None
    check_channel(token)

    def reply(reply_token, text):
        status, _ = line_api(token, "/message/reply", "POST", {
            "replyToken": reply_token, "messages": [{"type": "text", "text": text}],
        })
        if status != 200:
            raise RuntimeError("LINE Reply rejected")

    return create_app(channel_secret=secret, reply=reply, line_login=line_login)

"""Independent deployment checks. All identifiers and keys are synthetic."""

import base64
import hmac
import json
import tempfile
from contextlib import closing
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from sva.config import public_origin
from sva.production import build
from tools.menu_image import render
from tools.release_bundle import verify_png

ORIGIN = "https://example-volunteer.example.org"


@pytest.mark.parametrize("value", ("http://example.org", "https://example.org.attacker/path",
                                   "https://user@example.org", "https://example.org:1234",
                                   "https://example.org#other", "https://example.org\\@example.net"))
def test_origin_requires_operator_configured_exact_https(value):
    with patch.dict("os.environ", {"SVA_PUBLIC_ORIGIN": value}):
        with pytest.raises(RuntimeError):
            public_origin()


def test_independent_production_factory_and_reconfigurable_labels():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        creds = root / "private"
        login = creds / "line-login"
        login.mkdir(parents=True)
        files = {"admin-user": "isolated-admin", "admin-password": "SyntheticFixtureOnly123",
                 "line-access-token": "synthetic", "line-channel-secret": "synthetic-hook"}
        for name, value in files.items():
            (creds / name).write_text(value, encoding="utf-8")
        (login / "channel-id").write_text("12345", encoding="utf-8")
        (login / "channel-secret").write_text("SyntheticSecretForTestingOnly", encoding="utf-8")
        settings = {
            "SVA_PUBLIC_ORIGIN": ORIGIN, "SVA_CREDENTIAL_DIR": str(creds),
            "SVA_DB_PATH": str(root / "isolated.sqlite3"), "SVA_EXPECTED_BOT": "@synthetic",
            "SVA_ORGANIZATION": "Synthetic Independent Instance", "SVA_TIMEZONE": "Pacific/Auckland",
            "SVA_NAME_LABEL": "參與者", "SVA_SECTION_LABEL": "區段", "SVA_NUMBER_LABEL": "編號",
            "SVA_LEADER_LABEL": "區段協調員", "SVA_PRESIDENT_LABEL": "全域協調員",
            "SVA_PRIVACY_RETENTION": "Synthetic retention statement",
            "SVA_PRIVACY_CONTACT": "private-contact@example.org", "SVA_GROUP_READING": "Synthetic Reading",
        }
        with patch.dict("os.environ", settings), patch("sva.production.line_api") as provider:
            provider.side_effect = [(200, {"basicId": "@synthetic"}), (200, {}), (200, {})]
            app = build()
            svc = app.state.attendance
            assert str(svc.zone) == "Pacific/Auckland" and svc.organization == settings["SVA_ORGANIZATION"]
            with closing(svc.connect()) as db:
                assert db.execute("SELECT COUNT(*) FROM volunteers").fetchone()[0] == 0
                assert db.execute("SELECT name FROM groups WHERE id='reading'").fetchone()[0] == "Synthetic Reading"
            client = TestClient(app, base_url=ORIGIN)
            assert client.get("/health").json() == {"status": "ok"}
            page = client.get("/admin")
            import re
            csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
            response = client.post("/admin/login", data={"username": files["admin-user"],
                                    "password": files["admin-password"], "csrf": csrf})
            assert response.status_code == 200 and "全域協調員" in response.text
            template = load_workbook(BytesIO(client.get("/admin/template.xlsx").content))
            assert list(template.active.values) == [("參與者", "區段", "編號")]
            template.close()
            assert settings["SVA_PRIVACY_CONTACT"] in client.get("/privacy").text
            # Deliberately send a different Host. Callback still uses the configured exact origin.
            redirect = client.get("/admin/line/start", headers={"Host": "untrusted.example.net"}, follow_redirects=False)
            params = parse_qs(urlsplit(redirect.headers["Location"]).query)
            assert params["redirect_uri"] == [ORIGIN + "/admin/line/callback"]
            body = json.dumps({"events": [{"type": "follow", "mode": "active", "replyToken": "synthetic",
                    "source": {"type": "user", "userId": "synthetic-test-only"}, "webhookEventId": "follow",
                    "timestamp": int(svc.clock().timestamp() * 1000)}]}).encode()
            sig = base64.b64encode(hmac.digest(files["line-channel-secret"].encode(), body, "sha256")).decode()
            assert client.post("/webhook", content=body).status_code == 403
            assert client.post("/webhook", content=body, headers={"X-Line-Signature": sig}).status_code == 200
            assert client.post("/webhook", content=body, headers={"X-Line-Signature": sig}).status_code == 200
            method = provider.call_args.args[1]
            assert method == "/message/reply" and provider.call_count == 3
            assert "參與者 空格 區段 空格 編號" in provider.call_args.args[3]["messages"][0]["text"]


def test_original_art_meets_menu_constraints_without_metadata():
    png = render()
    verify_png(png)
    assert png[16:24] == bytes.fromhex("000009c40000034b")
    assert len(png) < 1024 * 1024

"""LINE Login v2.1 client. OAuth credentials and tokens stay on the server."""

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ISSUER = "https://access.line.me"
API = "https://api.line.me/oauth2/v2.1/"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post(endpoint, fields):
    try:
        request = Request(API + endpoint, data=urlencode(fields).encode(),
                          headers={"Content-Type": "application/x-www-form-urlencoded"})
        with build_opener(NoRedirect()).open(request, timeout=6) as response:
            result = json.loads(response.read(32769))
            if isinstance(result, dict):
                return result
    except (URLError, OSError, ValueError):
        pass
    raise ValueError("LINE login verification failed")


@dataclass(frozen=True)
class LineLogin:
    channel_id: str
    secret: str = field(repr=False)
    origin: str

    @property
    def callback(self):
        return self.origin + "/admin/line/callback"

    def authorize(self, state, nonce, verifier):
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        return ISSUER + "/oauth2/v2.1/authorize?" + urlencode({
            "response_type": "code", "client_id": self.channel_id, "redirect_uri": self.callback,
            "state": state, "scope": "openid", "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256",
        })

    def subject(self, code, nonce, verifier):
        tokens = post("token", {
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.callback,
            "client_id": self.channel_id, "client_secret": self.secret, "code_verifier": verifier,
        })
        token = tokens.get("id_token")
        if not isinstance(token, str) or not 1 <= len(token) <= 8192:
            raise ValueError("Missing LINE ID token")
        claims = post("verify", {"id_token": token, "client_id": self.channel_id, "nonce": nonce})
        received_nonce, subject, expiry = (claims.get(key) for key in ("nonce", "sub", "exp"))
        if (claims.get("iss") != ISSUER or claims.get("aud") != self.channel_id
                or type(expiry) is not int or expiry <= time.time()
                or not isinstance(received_nonce, str) or not received_nonce.isascii()
                or not hmac.compare_digest(received_nonce, nonce)
                or not isinstance(subject, str) or not re.fullmatch(r"U[0-9a-fA-F]{32}", subject)):
            raise ValueError("Invalid LINE ID token claims")
        return subject


def load_config(path, origin):
    directory = Path(path)
    try:
        channel = (directory / "channel-id").read_text(encoding="utf-8").strip()
        secret = (directory / "channel-secret").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise RuntimeError("LINE Login credential files unavailable") from exc
    if not re.fullmatch(r"[0-9]{1,32}", channel) or not re.fullmatch(r"[A-Za-z0-9]{16,128}", secret):
        raise RuntimeError("Invalid LINE Login credential format")
    return LineLogin(channel, secret, origin)

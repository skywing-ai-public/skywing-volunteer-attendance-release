"""Deployment settings supplied by the operator."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


def public_origin():
    value = os.environ.get("SVA_PUBLIC_ORIGIN", "")
    expected = urlsplit(value)
    host = expected.hostname or ""
    if (not re.fullmatch(r"https://[a-z0-9.-]+", value) or not expected.netloc == host
            or "." not in host or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
                                         for label in host.split("."))):
        raise RuntimeError("SVA_PUBLIC_ORIGIN must be a bare HTTPS DNS origin")
    return value


def credentials_dir():
    value = os.environ.get("SVA_CREDENTIAL_DIR")
    if not value or not Path(value).is_absolute():
        raise RuntimeError("Set SVA_CREDENTIAL_DIR to an absolute private directory")
    return Path(value)


@dataclass(frozen=True)
class Labels:
    name: str = "姓名"
    section: str = "班級"
    number: str = "座號"
    leader: str = "組長"
    president: str = "會長"
    retention: str = "請向部署者確認資料及備份的保留期限。"
    contact: str = "請透過部署者提供的聯絡管道聯繫。"

    @classmethod
    def from_environment(cls):
        defaults = cls()
        keys = {"name": "SVA_NAME_LABEL", "section": "SVA_SECTION_LABEL", "number": "SVA_NUMBER_LABEL",
                "leader": "SVA_LEADER_LABEL", "president": "SVA_PRESIDENT_LABEL",
                "retention": "SVA_PRIVACY_RETENTION", "contact": "SVA_PRIVACY_CONTACT"}
        values = {field: os.environ.get(key, getattr(defaults, field)).strip() for field, key in keys.items()}
        if (any(not value or len(value) > (400 if key in ("retention", "contact") else 40)
                or any(ord(c) < 32 for c in value) for key, value in values.items())
                or len({values[k] for k in ("name", "section", "number")}) != 3):
            raise ValueError("Invalid labels or privacy settings")
        return cls(**values)

    @property
    def fields(self):
        return self.name, self.section, self.number

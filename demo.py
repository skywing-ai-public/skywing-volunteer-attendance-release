"""Start an isolated synthetic instance on loopback. No LINE calls are made."""

import argparse
import os
import secrets
import tempfile
from pathlib import Path

import uvicorn

from sva.app import create_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", action="store_true", help="Add one synthetic roster row")
    parser.add_argument("--port", type=int, default=8093)
    args = parser.parse_args()
    os.environ["SVA_ENV"] = "development"
    os.environ["SVA_COOKIE_SECURE"] = "0"
    os.environ["SVA_ADMIN_USER"] = "demo-admin"
    os.environ["SVA_ADMIN_PASSWORD"] = secrets.token_urlsafe(24) + "A1"
    with tempfile.TemporaryDirectory(prefix="attendance-demo-") as directory:
        app = create_app(db_path=Path(directory) / "attendance.sqlite3",
                         organization="Synthetic Example Association",
                         channel_secret=secrets.token_bytes(32), reply=lambda *_: None)
        if args.sample:
            app.state.attendance.add_volunteer("示例義工", child_class="104", seat="17")
        print(f"Local demo http://127.0.0.1:{args.port}/admin "
              f"(Basic Auth demo-admin / {os.environ['SVA_ADMIN_PASSWORD']})", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=args.port, http="h11",
                    proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()

"""Verify and publish the SVA default menu using the existing credential."""

import argparse
from pathlib import Path

from sva.config import public_origin
from sva.production import check_channel, credential, line_api

SIZE = {"width": 2500, "height": 843}
BUTTONS = [(0, 0, 1250, 605, "簽到", "checkin"),
           (1250, 0, 1250, 605, "簽退", "checkout"),
           (0, 605, 2500, 238, "我的服務時數", "my_hours")]
MENU = {
    "size": SIZE, "selected": True, "name": "SVA Attendance", "chatBarText": "義工出勤",
    "areas": [{
        "bounds": dict(zip(("x", "y", "width", "height"), (x, y, width, height))),
        "action": {"type": "postback", "label": label, "data": data},
    } for x, y, width, height, label, data in BUTTONS],
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["verify", "publish", "restore"])
    parser.add_argument("state", type=Path)
    parser.add_argument("--image", type=Path)
    args = parser.parse_args()
    if args.action == "publish" and not args.image:
        parser.error("publish requires --image with a licensed 2500x843 PNG")
    image_bytes = args.image.read_bytes() if args.action == "publish" else b""
    if args.action == "publish" and (len(image_bytes) > 1024 * 1024 or image_bytes[:8] != b"\x89PNG\r\n\x1a\n"
                        or image_bytes[12:24] != b"IHDR\x00\x00\x09\xc4\x00\x00\x03\x4b"):
        parser.error("expected a 2500x843 PNG of at most 1 MiB")
    token = credential("line-access-token")
    check_channel(token)
    status, endpoint = line_api(token, "/channel/webhook/endpoint")
    if status != 200 or not endpoint.get("active") or endpoint.get("endpoint") != public_origin() + "/webhook":
        raise SystemExit("Unexpected LINE webhook settings")
    path = "/user/all/richmenu"
    if args.action == "restore":
        previous = args.state.read_text().strip()
        status, _ = line_api(token, f"{path}/{previous}", "POST") if previous else line_api(token, path, "DELETE")
        if status != 200:
            raise SystemExit(f"Menu restore returned HTTP {status}")
        return
    status, _ = line_api(token, "/richmenu/validate", "POST", MENU)
    if status != 200:
        raise SystemExit(f"Menu validation returned HTTP {status}")
    if args.action == "verify":
        print("LINE account, active webhook, Reply validation and Rich Menu definition verified")
        return
    status, previous = line_api(token, path)
    if status not in (200, 404):
        raise SystemExit(f"Default menu read returned HTTP {status}")
    with args.state.open("x") as state:
        state.write(previous["richMenuId"] if status == 200 else "")
    status, result = line_api(token, "/richmenu", "POST", MENU)
    if status != 200:
        raise SystemExit(f"Menu creation returned HTTP {status}")
    menu_id = result["richMenuId"]
    status, _ = line_api(token, f"/richmenu/{menu_id}/content", "POST",
                         image_bytes, image=True)
    if status != 200:
        raise SystemExit(f"Menu image upload returned HTTP {status}")
    status, _ = line_api(token, f"{path}/{menu_id}", "POST")
    confirmed, result = line_api(token, path)
    if status != 200 or confirmed != 200 or result.get("richMenuId") != menu_id:
        raise SystemExit("Default menu activation not verified; restore previous menu")
    print("Active volunteer attendance Rich Menu verified")


if __name__ == "__main__":
    main()

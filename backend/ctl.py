#!/usr/bin/env python3
"""Admin CLI for the self device monitor backend (run on Orange Pi).

Usage:
    python ctl.py devices
    python ctl.py detail <device_id>
    python ctl.py locations <device_id>
    python ctl.py usage <device_id>
    python ctl.py notify <device_id> <title> [body...]
    python ctl.py screenshot <device_id> [--wait SECONDS]
    python ctl.py shot-file <screenshot_id> <output_path>
    python ctl.py questions | messages
    python ctl.py del-question <id> | del-message <id>
    python ctl.py cleanup
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("MONITOR_BASE", "http://127.0.0.1:8000")


def load_token() -> str:
    token = os.environ.get("MONITOR_ADMIN_TOKEN", "").strip()
    if token:
        return token
    env = Path(__file__).resolve().parent / ".env"
    if env.is_file():
        for line in env.read_text().splitlines():
            if line.startswith("MONITOR_ADMIN_TOKEN="):
                return line.split("=", 1)[1].strip()
    return ""


TOKEN = load_token()


def api(method: str, path: str, payload: dict | None = None, raw: bool = False):
    url = BASE + path
    data = None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=150) as resp:
        body = resp.read()
        if raw:
            return body
        return json.loads(body.decode())


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("devices")
    for name in ("detail", "locations", "usage", "screenshots", "heartbeats"):
        sp = sub.add_parser(name)
        sp.add_argument("device_id", type=int)
    sp = sub.add_parser("notify")
    sp.add_argument("device_id", type=int)
    sp.add_argument("title")
    sp.add_argument("body", nargs="*")
    sp = sub.add_parser("screenshot")
    sp.add_argument("device_id", type=int)
    sp.add_argument("--wait", type=float, default=15)
    sp = sub.add_parser("shot-file")
    sp.add_argument("screenshot_id", type=int)
    sp.add_argument("output")
    sp = sub.add_parser("request")
    sp.add_argument("request_id", type=int)
    sub.add_parser("questions")
    sub.add_parser("messages")
    sp = sub.add_parser("del-question")
    sp.add_argument("question_id", type=int)
    sp = sub.add_parser("del-message")
    sp.add_argument("message_id", type=int)
    sub.add_parser("cleanup")
    args = p.parse_args()

    if args.cmd == "devices":
        print(json.dumps(api("GET", "/api/v1/admin/devices"), ensure_ascii=False, indent=2))
    elif args.cmd == "detail":
        print(json.dumps(api("GET", f"/api/v1/admin/devices/{args.device_id}"), ensure_ascii=False, indent=2))
    elif args.cmd in ("locations", "usage", "screenshots", "heartbeats"):
        print(json.dumps(api("GET", f"/api/v1/admin/devices/{args.device_id}/{args.cmd}"), ensure_ascii=False, indent=2))
    elif args.cmd == "notify":
        body = " ".join(args.body)
        print(json.dumps(api("POST", f"/api/v1/admin/devices/{args.device_id}/notify", {"title": args.title, "body": body}), ensure_ascii=False, indent=2))
    elif args.cmd == "screenshot":
        res = api("POST", f"/api/v1/admin/devices/{args.device_id}/screenshot", {})
        rid = res["request_id"]
        print(f"request {rid} sent", file=sys.stderr)
        deadline = time.time() + args.wait
        while time.time() < deadline:
            st = api("GET", f"/api/v1/admin/screenshot-requests/{rid}")
            if st["status"] in ("done", "failed"):
                print(json.dumps(st, ensure_ascii=False, indent=2))
                sys.exit(0 if st["status"] == "done" else 1)
            time.sleep(1)
        print(json.dumps(api("GET", f"/api/v1/admin/screenshot-requests/{rid}"), ensure_ascii=False, indent=2))
        sys.exit(2)
    elif args.cmd == "request":
        print(json.dumps(api("GET", f"/api/v1/admin/screenshot-requests/{args.request_id}"), ensure_ascii=False, indent=2))
    elif args.cmd == "shot-file":
        data = api("GET", f"/api/v1/admin/screenshots/{args.screenshot_id}/file", raw=True)
        Path(args.output).write_bytes(data)
        print(f"saved {len(data)} bytes to {args.output}")
    elif args.cmd == "questions":
        print(json.dumps(api("GET", "/api/v1/admin/questions"), ensure_ascii=False, indent=2))
    elif args.cmd == "messages":
        print(json.dumps(api("GET", "/api/v1/admin/messages"), ensure_ascii=False, indent=2))
    elif args.cmd == "del-question":
        print(json.dumps(api("DELETE", f"/api/v1/admin/questions/{args.question_id}"), ensure_ascii=False, indent=2))
    elif args.cmd == "del-message":
        print(json.dumps(api("DELETE", f"/api/v1/admin/messages/{args.message_id}"), ensure_ascii=False, indent=2))
    elif args.cmd == "cleanup":
        print(json.dumps(api("POST", "/api/v1/admin/cleanup", {}), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}: {e.read().decode(errors='replace')}", file=sys.stderr)
        sys.exit(1)

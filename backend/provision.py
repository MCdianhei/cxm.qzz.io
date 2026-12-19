#!/usr/bin/env python3
"""Provision a device token (run on the Orange Pi).

Usage:
    python provision.py "我的手机"
"""

import json
import os
import secrets
import sqlite3
import sys
import time
from pathlib import Path

DB_PATH = os.environ.get("MONITOR_DB", str(Path(__file__).resolve().parent / "data" / "monitor.db"))


def main() -> None:
    name = " ".join(sys.argv[1:]).strip() or "device"
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            token TEXT NOT NULL UNIQUE,
            config_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL,
            last_seen REAL
        )"""
    )
    token = secrets.token_urlsafe(24)
    cur = conn.execute(
        "INSERT INTO devices(name, token, config_json, created_at) VALUES(?,?,?,?)",
        (name, token, "{}", time.time()),
    )
    conn.commit()
    print(json.dumps({"id": cur.lastrowid, "name": name, "token": token}, ensure_ascii=False))
    print(f"\n在 App 中填写：\n  设备令牌: {token}", file=sys.stderr)


if __name__ == "__main__":
    main()

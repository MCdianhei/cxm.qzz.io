"""Self device monitor backend.

Device agents (Android / desktop) authenticate with a per-device token and push
location, app-usage, heartbeats and screenshots. A controller (girlfriend UI,
personal website, CLI) uses the admin/viewer token to query data and send
commands over a WebSocket long connection to the device.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import hmac
import json
import os
import secrets
import sqlite3
import ssl
import threading
import urllib.request
import time
import zipfile
import io
import shutil
from xml.sax.saxutils import escape as xml_escape
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

DB_PATH = os.environ.get("MONITOR_DB", str(Path(__file__).resolve().parent.parent / "data" / "monitor.db"))
DATA_DIR = Path(os.environ.get("MONITOR_DATA_DIR", str(Path(DB_PATH).resolve().parent)))
ADMIN_TOKEN = os.environ.get("MONITOR_ADMIN_TOKEN", "")
VIEWER_TOKEN = os.environ.get("MONITOR_VIEWER_TOKEN", "")
CONSOLE_PASSWORD_HASH = os.environ.get("MONITOR_CONSOLE_PASSWORD_HASH", "")
ENV_FILE = os.environ.get("MONITOR_ENV_FILE", str(Path(__file__).resolve().parent.parent / ".env"))
SCREENSHOT_DIR = DATA_DIR / "screenshots"
RETENTION_DAYS = int(os.environ.get("MONITOR_RETENTION_DAYS", "90"))
GISCUS_REPO = os.environ.get("MONITOR_GISCUS_REPO", "")
GISCUS_REPO_ID = os.environ.get("MONITOR_GISCUS_REPO_ID", "")
GISCUS_CATEGORY = os.environ.get("MONITOR_GISCUS_CATEGORY", "General")
CF_API_TOKEN = os.environ.get("MONITOR_CF_API_TOKEN", "")
CF_ACCOUNT_ID = os.environ.get("MONITOR_CF_ACCOUNT_ID", "08b060f8ec5289e26485b1c7323b9b07")
CF_SITE_TAG = os.environ.get("MONITOR_CF_SITE_TAG", "08d5ab1339c940bd853982470f6863eb")
CF_AI_TOKEN = os.environ.get("MONITOR_CF_AI_TOKEN", "")
CF_API_KEY = os.environ.get("MONITOR_CF_API_KEY", "")
CF_AUTH_EMAIL = os.environ.get("MONITOR_CF_AUTH_EMAIL", "")
CF_AI_MODEL = os.environ.get("MONITOR_CF_AI_MODEL", "@cf/meta/llama-3.1-8b-instruct")
SCREENSHOT_RETENTION_DAYS = int(os.environ.get("MONITOR_SCREENSHOT_RETENTION_DAYS", "30"))
GITHUB_TOKEN = os.environ.get("MONITOR_GITHUB_TOKEN", "")
GISCUS_WEBHOOK_SECRET = os.environ.get("MONITOR_GISCUS_WEBHOOK_SECRET", "")
GISCUS_POLL_INTERVAL = int(os.environ.get("MONITOR_GISCUS_POLL_INTERVAL", "300"))
PAIRING_TTL_SEC = int(os.environ.get("MONITOR_PAIRING_TTL", "600"))
TURNSTILE_SECRET_KEY = os.environ.get("MONITOR_TURNSTILE_SECRET_KEY", "")
CAPTCHA_REQUIRED = os.environ.get("MONITOR_CAPTCHA_REQUIRED", "1").strip().lower() not in ("0", "false", "no", "off")
CAPTCHA_POW_DIFFICULTY = int(os.environ.get("MONITOR_CAPTCHA_POW_DIFFICULTY", "3"))
SITE_URL = os.environ.get("MONITOR_SITE_URL", "https://cxm.qzz.io").rstrip("/")
SITE_LANGS = ("zh", "en", "fr", "es", "ru", "ar")
LANG_NAMES = {
    "en": "English", "fr": "French", "es": "Spanish",
    "ru": "Russian", "ar": "Arabic",
}
BACKUP_DIR = DATA_DIR / "backups"

DEFAULT_CONFIG: dict[str, Any] = {
    "moving_interval_sec": 30,
    "stationary_interval_sec": 300,
    "stationary_radius_m": 50,
    "share_timeout_sec": 600,
    "report_usage": True,
}

_db_lock = threading.Lock()
_conn: sqlite3.Connection | None = None
_ws_connections: dict[int, WebSocket] = {}
_public_ssl = ssl.create_default_context()
_geo_cache: dict[str, tuple[float, dict[str, str]]] = {}
_geo_lock = threading.Lock()
_giscus_cache: dict[str, Any] = {"ts": 0.0, "data": None}
_giscus_lock = threading.Lock()
_visits_cache: dict[str, Any] = {"ts": 0.0, "days": 0, "data": None}
_visits_lock = threading.Lock()
_server_cache: dict[str, Any] = {"ts": 0.0, "data": None}
_server_lock = threading.Lock()
_ws_lock = asyncio.Lock()
_main_loop: asyncio.AbstractEventLoop | None = None


def now() -> float:
    return time.time()


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _init_schema(_conn)
    return _conn


def _init_schema(conn: sqlite3.Connection) -> None:
    existed = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            token TEXT NOT NULL UNIQUE,
            config_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL,
            last_seen REAL
        );
        CREATE TABLE IF NOT EXISTS heartbeats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            ts REAL NOT NULL,
            battery INTEGER,
            charging INTEGER,
            network TEXT,
            screen_on INTEGER,
            sharing_active INTEGER,
            app_version TEXT,
            last_error TEXT,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            ts REAL NOT NULL,
            lat REAL NOT NULL,
            lon REAL NOT NULL,
            accuracy REAL,
            altitude REAL,
            speed REAL,
            bearing REAL,
            provider TEXT,
            battery INTEGER,
            charging INTEGER,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS usage_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            ts REAL NOT NULL,
            package TEXT NOT NULL,
            app_name TEXT,
            event TEXT NOT NULL DEFAULT 'foreground',
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS screenshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            request_id INTEGER,
            ts REAL NOT NULL,
            filename TEXT NOT NULL,
            size INTEGER NOT NULL,
            width INTEGER,
            height INTEGER,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS screenshot_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT,
            created_at REAL NOT NULL,
            completed_at REAL
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            delivered INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            ack_at REAL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS site_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            type TEXT NOT NULL DEFAULT 'text',
            eyebrow TEXT NOT NULL DEFAULT '',
            heading TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            data_json TEXT NOT NULL DEFAULT '{}',
            sort_order INTEGER NOT NULL DEFAULT 0,
            visible INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS site_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS likes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ip_hash TEXT NOT NULL,
            day TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS translations (
            entity_type TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            field TEXT NOT NULL,
            lang TEXT NOT NULL DEFAULT 'en',
            source_hash TEXT NOT NULL,
            translated TEXT NOT NULL,
            provider TEXT NOT NULL DEFAULT '',
            updated_at REAL NOT NULL,
            PRIMARY KEY (entity_type, entity_id, field, lang)
        );
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            summary TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            published INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            published_at REAL
        );
        CREATE TABLE IF NOT EXISTS photos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            album TEXT NOT NULL DEFAULT '',
            filename TEXT NOT NULL,
            thumb_filename TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS pairing_codes (
            code TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            platform TEXT NOT NULL DEFAULT 'android',
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            used_at REAL,
            device_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS app_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            link TEXT NOT NULL DEFAULT '',
            ref_type TEXT,
            ref_id INTEGER,
            dedup_key TEXT,
            count INTEGER NOT NULL DEFAULT 1,
            read_at REAL,
            pushed_at REAL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS geofences (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            lat REAL NOT NULL,
            lon REAL NOT NULL,
            radius_m REAL NOT NULL DEFAULT 150,
            public_label INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS geofence_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            geofence_id INTEGER,
            name TEXT NOT NULL DEFAULT '',
            event TEXT NOT NULL,
            lat REAL,
            lon REAL,
            ts REAL NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_type TEXT NOT NULL,
            target_id INTEGER NOT NULL,
            author TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            approved INTEGER NOT NULL DEFAULT 1,
            reply TEXT,
            replied_at REAL,
            ip_hash TEXT,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS used_challenges (
            token TEXT PRIMARY KEY,
            used_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS remote_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            kind TEXT NOT NULL DEFAULT 'location',
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT,
            result_json TEXT,
            created_at REAL NOT NULL,
            completed_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_locations_device_ts ON locations(device_id, ts DESC);
        CREATE INDEX IF NOT EXISTS idx_usage_device_ts ON usage_events(device_id, ts DESC);
        CREATE INDEX IF NOT EXISTS idx_heartbeats_device_ts ON heartbeats(device_id, ts DESC);
        CREATE INDEX IF NOT EXISTS idx_screenshots_device_ts ON screenshots(device_id, ts DESC);
        CREATE INDEX IF NOT EXISTS idx_likes_ip_day ON likes(ip_hash, day);
        CREATE INDEX IF NOT EXISTS idx_comments_target ON comments(target_type, target_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_app_notif_created ON app_notifications(created_at DESC);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_app_notif_dedup ON app_notifications(dedup_key) WHERE dedup_key IS NOT NULL AND dedup_key != '';
        """
    )
    cols = [r[1] for r in conn.execute("PRAGMA table_info(heartbeats)").fetchall()]
    if "last_error" not in cols:
        conn.execute("ALTER TABLE heartbeats ADD COLUMN last_error TEXT")
    hb_new_cols = {
        "idle_seconds": "REAL",
        "media_title": "TEXT",
        "media_artist": "TEXT",
        "media_playing": "INTEGER",
        "media_source": "TEXT",
        "manual_status": "TEXT",
        "storage_total_gb": "REAL",
        "storage_free_gb": "REAL",
        "storage_percent": "REAL",
        "screen_usage_min": "INTEGER",
        "signal": "TEXT",
        "steps": "INTEGER",
        "paused": "INTEGER NOT NULL DEFAULT 0",
    }
    for col, ctype in hb_new_cols.items():
        if col not in cols:
            conn.execute(f"ALTER TABLE heartbeats ADD COLUMN {col} {ctype}")
    dev_cols = [r[1] for r in conn.execute("PRAGMA table_info(devices)").fetchall()]
    dev_new_cols = {
        "platform": "TEXT NOT NULL DEFAULT ''",
        "is_owner": "INTEGER NOT NULL DEFAULT 0",
        "revoked": "INTEGER NOT NULL DEFAULT 0",
        "client_version": "TEXT NOT NULL DEFAULT ''",
        "paired_at": "REAL",
    }
    for col, ctype in dev_new_cols.items():
        if col not in dev_cols:
            conn.execute(f"ALTER TABLE devices ADD COLUMN {col} {ctype}")
    if "platform" not in dev_cols:
        # Existing owner phone gets owner-App endpoints; PC stays a plain device.
        conn.execute("UPDATE devices SET platform='android', is_owner=1 WHERE id=2")
        conn.execute("UPDATE devices SET platform='pc' WHERE id=3")
    post_cols = [r[1] for r in conn.execute("PRAGMA table_info(posts)").fetchall()]
    post_new_cols = {
        "source": "TEXT NOT NULL DEFAULT 'console'",
        "client_uid": "TEXT NOT NULL DEFAULT ''",
        "device_id": "INTEGER",
    }
    for col, ctype in post_new_cols.items():
        if col not in post_cols:
            conn.execute(f"ALTER TABLE posts ADD COLUMN {col} {ctype}")
    if post_cols:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_client_uid ON posts(device_id, client_uid) "
            "WHERE client_uid IS NOT NULL AND client_uid != ''"
        )
    photo_cols2 = [r[1] for r in conn.execute("PRAGMA table_info(photos)").fetchall()]
    for col, ctype in {"source": "TEXT NOT NULL DEFAULT 'console'", "device_id": "INTEGER"}.items():
        if photo_cols2 and col not in photo_cols2:
            conn.execute(f"ALTER TABLE photos ADD COLUMN {col} {ctype}")
    msg_cols = [r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()]
    if "reply" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN reply TEXT")
    if "replied_at" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN replied_at REAL")
    if "approved" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN approved INTEGER NOT NULL DEFAULT 0")
    q_cols = [r[1] for r in conn.execute("PRAGMA table_info(questions)").fetchall()]
    if "answer" not in q_cols:
        conn.execute("ALTER TABLE questions ADD COLUMN answer TEXT")
    if "answered_at" not in q_cols:
        conn.execute("ALTER TABLE questions ADD COLUMN answered_at REAL")
    if "is_public" not in q_cols:
        conn.execute("ALTER TABLE questions ADD COLUMN is_public INTEGER NOT NULL DEFAULT 0")
    photo_cols = [r[1] for r in conn.execute("PRAGMA table_info(photos)").fetchall()]
    if photo_cols and "album" not in photo_cols:
        conn.execute("ALTER TABLE photos ADD COLUMN album TEXT NOT NULL DEFAULT ''")
    if photo_cols and "thumb_filename" not in photo_cols:
        conn.execute("ALTER TABLE photos ADD COLUMN thumb_filename TEXT NOT NULL DEFAULT ''")
    if "site_cards" not in existed:
        _seed_default_site_cards(conn)
    conn.commit()


def _seed_default_site_cards(conn: sqlite3.Connection) -> None:
    ts = now()
    profile_data = {
        "items": [
            {"label": "证书", "value": "NCRE 三级 · Linux 应用与开发技术", "action": "cert:/assets/cert/ncre-redacted.jpg", "hint": "查看"},
            {"label": "Telegram", "value": "@MCdianhei", "action": "https://t.me/MCdianhei"},
            {"label": "Email", "value": "mcdianhei@qq.com", "action": "mailto:mcdianhei@qq.com"},
            {"label": "QQ", "value": "2937498939", "action": "copy:2937498939", "hint": "点击复制"},
            {"label": "GitHub", "value": "MCdianhei", "action": "https://github.com/MCdianhei"},
            {"label": "Bilibili", "value": "MCdianhei", "action": "https://space.bilibili.com/1017760896"},
        ],
        "images": [
            {"label": "微信收款码", "src": "/assets/cert/wechat-pay.jpg"},
            {"label": "Telegram 二维码", "src": "/assets/cert/telegram-qr.png"},
        ],
    }
    cards = [
        ("介绍", "intro", "HELLO", "你好，我是\nMCdianhei。", "这里记录一些服务器、网络和日常折腾中的技巧与经验。写得很慢，但尽量写清楚。", {"tags": ["自托管", "Linux", "网络", "小工具"], "birthday": "2011-10-12"}, 0),
        ("此刻", "status", "NOW", "此刻", "仅展示城市级位置与约 20km 范围，不公开精确坐标。", {}, 1),
        ("文章", "posts", "BLOG", "文章", "随手写的一些笔记和碎碎念。", {}, 2),
        ("关于", "profile", "ABOUT", "关于", "平时喜欢研究自托管服务、Linux 和网络上的各种小工具，偶尔把踩过的坑整理成笔记。这个站点是一个安静的角落，不追热点，也不做推荐。", profile_data, 3),
        ("问答", "qa", "Q&A", "公开问答", "这里会展示站主公开回复的提问。", {}, 4),
        ("留言", "guestbook", "GUESTBOOK", "留言", "路过可以留句话。", {}, 5),
        ("提问", "ask", "ASK", "匿名提问", "想问什么都可以，匿名发送，只有站主能看到。", {}, 6),
        ("照片", "gallery", "GALLERY", "照片墙", "一些随手拍的照片。", {}, 7),
    ]
    for title, ctype, eyebrow, heading, body, data, order in cards:
        conn.execute(
            "INSERT INTO site_cards(title, type, eyebrow, heading, body, data_json, sort_order, visible, created_at, updated_at) VALUES(?,?,?,?,?,?,?,1,?,?)",
            (title, ctype, eyebrow, heading, body, json.dumps(data, ensure_ascii=False), order, ts, ts),
        )


def q(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with _db_lock:
        return db().execute(sql, params).fetchall()


def q1(sql: str, params: tuple = ()) -> sqlite3.Row | None:
    with _db_lock:
        return db().execute(sql, params).fetchone()


def execute(sql: str, params: tuple = ()) -> int:
    with _db_lock:
        conn = db()
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid


def device_to_dict(row: sqlite3.Row, online: bool | None = None) -> dict[str, Any]:
    config = dict(DEFAULT_CONFIG)
    try:
        config.update(json.loads(row["config_json"] or "{}"))
    except Exception:
        pass
    last_seen = row["last_seen"]
    if online is None:
        online = bool(last_seen and now() - last_seen < 15 and row["id"] in _ws_connections)
    keys = row.keys()
    return {
        "id": row["id"],
        "name": row["name"],
        "config": config,
        "created_at": row["created_at"],
        "created_at_iso": iso(row["created_at"]),
        "last_seen": last_seen,
        "last_seen_iso": iso(last_seen),
        "online": online,
        "platform": (row["platform"] if "platform" in keys else "") or "",
        "is_owner": bool(row["is_owner"]) if "is_owner" in keys else False,
        "revoked": bool(row["revoked"]) if "revoked" in keys else False,
        "client_version": (row["client_version"] if "client_version" in keys else "") or "",
    }


def require_admin(authorization: str | None = Header(default=None)) -> None:
    token = _bearer(authorization)
    if token and ADMIN_TOKEN and secrets.compare_digest(token, ADMIN_TOKEN):
        return
    if _session_valid(token):
        return
    raise HTTPException(401, "invalid admin token")


def require_viewer(authorization: str | None = Header(default=None)) -> None:
    token = _bearer(authorization)
    ok = False
    if token and ADMIN_TOKEN and secrets.compare_digest(token, ADMIN_TOKEN):
        ok = True
    if token and VIEWER_TOKEN and secrets.compare_digest(token, VIEWER_TOKEN):
        ok = True
    if _session_valid(token):
        ok = True
    if not ok:
        raise HTTPException(401, "invalid token")


def _device_token_from_headers(x_device_token: str | None, authorization: str | None) -> str:
    token = x_device_token or ""
    if not token and authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    return token


def get_device(
    x_device_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> sqlite3.Row:
    token = _device_token_from_headers(x_device_token, authorization)
    if not token:
        raise HTTPException(401, "device token required")
    row = q1("SELECT * FROM devices WHERE token = ?", (token,))
    if row is None or (row["revoked"] if "revoked" in row.keys() else 0):
        raise HTTPException(401, "invalid device token")
    return row


def get_owner_device(
    x_device_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> sqlite3.Row:
    """Owner-facing App endpoints: paired device tokens with owner permission."""
    token = _device_token_from_headers(x_device_token, authorization)
    if not token:
        raise HTTPException(401, "owner device token required")
    row = q1("SELECT * FROM devices WHERE token = ?", (token,))
    if row is None or not row["is_owner"] or row["revoked"]:
        raise HTTPException(403, "owner device permission required")
    return row


def get_device_config(device: sqlite3.Row) -> dict[str, Any]:
    config = dict(DEFAULT_CONFIG)
    try:
        config.update(json.loads(device["config_json"] or "{}"))
    except Exception:
        pass
    return config


async def ws_send(device_id: int, payload: dict[str, Any]) -> bool:
    ws = _ws_connections.get(device_id)
    if ws is None:
        return False
    try:
        await ws.send_text(json.dumps(payload, ensure_ascii=False))
        return True
    except Exception:
        _ws_connections.pop(device_id, None)
        return False


def _reverse_geo(lat: float, lon: float) -> dict[str, str]:
    key = f"{round(lat, 1):.1f},{round(lon, 1):.1f}"
    with _geo_lock:
        cached = _geo_cache.get(key)
        if cached and now() - cached[0] < 12 * 3600:
            return dict(cached[1])
    result = {"province": "", "city": ""}
    try:
        url = (
            "https://api.bigdatacloud.net/data/reverse-geocode-client"
            f"?latitude={lat}&longitude={lon}&localityLanguage=zh"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "home-monitor/1.0"})
        with urllib.request.urlopen(req, timeout=6, context=_public_ssl) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        result = {
            "province": str(data.get("principalSubdivision") or ""),
            "city": str(data.get("city") or data.get("locality") or ""),
        }
    except Exception:
        try:
            url = (
                "https://nominatim.openstreetmap.org/reverse?format=jsonv2"
                f"&lat={lat}&lon={lon}&accept-language=zh-CN&zoom=10"
            )
            req = urllib.request.Request(url, headers={"User-Agent": "home-monitor/1.0"})
            with urllib.request.urlopen(req, timeout=6, context=_public_ssl) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            addr = data.get("address") or {}
            result = {
                "province": str(addr.get("state") or ""),
                "city": str(addr.get("city") or addr.get("town") or addr.get("county") or ""),
            }
        except Exception:
            pass
    with _geo_lock:
        _geo_cache[key] = (now(), result)
    return dict(result)


_rate_lock = threading.Lock()
_rate_last: dict[str, float] = {}
_session_lock = threading.Lock()
_sessions: dict[str, tuple[str, float]] = {}
_login_fail_lock = threading.Lock()
_login_fails: dict[str, list[float]] = {}
SESSION_TTL = 7 * 24 * 3600


def _bearer(authorization: str | None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _session_valid(token: str) -> bool:
    if not token:
        return False
    with _session_lock:
        entry = _sessions.get(token)
        if not entry:
            return False
        role, exp = entry
        if exp < now():
            _sessions.pop(token, None)
            return False
        return role == "admin"


def _verify_console_password(password: str) -> bool:
    stored = CONSOLE_PASSWORD_HASH.strip()
    if not stored:
        return False
    try:
        algo, iters, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = bytes.fromhex(salt_hex)
        calc = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iters)).hex()
        return hmac.compare_digest(calc, hash_hex)
    except Exception:
        return False


def _client_ip(request: Request) -> str:
    cf = request.headers.get("cf-connecting-ip")
    if cf:
        return cf.strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_rate(kind: str, request: Request, min_interval: float = 12.0) -> None:
    key = f"{kind}:{_client_ip(request)}"
    with _rate_lock:
        last = _rate_last.get(key, 0.0)
        if now() - last < min_interval:
            raise HTTPException(429, "发送太频繁，请稍后再试")
        _rate_last[key] = now()


def cleanup_old_data() -> dict[str, int]:
    """Delete records/screenshots older than the configured retention window."""
    now_ts = now()
    data_cutoff = now_ts - RETENTION_DAYS * 86400
    shot_cutoff = now_ts - SCREENSHOT_RETENTION_DAYS * 86400
    counts: dict[str, int] = {}
    rows = q("SELECT id, filename FROM screenshots WHERE ts < ? OR created_at < ?", (shot_cutoff, shot_cutoff))
    data_root = DATA_DIR.resolve()
    files = 0
    with _db_lock:
        conn = db()
        for row in rows:
            try:
                path = (DATA_DIR / row["filename"]).resolve()
                if path.is_file() and str(path).startswith(str(data_root)):
                    path.unlink()
                    files += 1
            except OSError:
                pass
        counts["screenshots"] = conn.execute(
            "DELETE FROM screenshots WHERE ts < ? OR created_at < ?", (shot_cutoff, shot_cutoff)
        ).rowcount
        counts["screenshot_requests"] = conn.execute(
            "DELETE FROM screenshot_requests WHERE created_at < ?", (shot_cutoff,)
        ).rowcount
        for table in ("locations", "usage_events", "heartbeats", "notifications", "app_notifications", "geofence_events", "remote_requests", "used_challenges"):
            counts[table] = conn.execute(
                f"DELETE FROM {table} WHERE created_at < ?", (data_cutoff,)
            ).rowcount
        conn.commit()
    counts["files"] = files
    return counts


async def _retention_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(cleanup_old_data)
        except Exception:
            pass
        await asyncio.sleep(6 * 3600)


TELEGRAM_CONFIG_PATH = Path(os.environ.get("MONITOR_MALIKCLAW_CONFIG", "/home/cui/.malikclaw/config.json"))


def _telegram_settings() -> tuple[str, list[str], str]:
    token = os.environ.get("MONITOR_TELEGRAM_BOT_TOKEN", "").strip()
    chats = [x.strip() for x in os.environ.get("MONITOR_TELEGRAM_CHAT_IDS", "").split(",") if x.strip()]
    proxy = os.environ.get("MONITOR_TELEGRAM_PROXY", "").strip()
    if token and chats:
        return token, chats, proxy
    try:
        cfg = json.loads(TELEGRAM_CONFIG_PATH.read_text(encoding="utf-8"))
        tg = (cfg.get("channels") or {}).get("telegram") or {}
        token = str(tg.get("token") or "").strip()
        chats = [str(x).strip() for x in (tg.get("allow_from") or []) if str(x).strip()]
        proxy = str(tg.get("proxy") or "").strip()
    except Exception:
        pass
    return token, chats, proxy


def _telegram_push(text: str) -> bool:
    token, chats, proxy = _telegram_settings()
    if not token or not chats:
        return False
    handlers = [urllib.request.HTTPSHandler(context=_public_ssl)]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    ok = False
    for chat_id in chats:
        try:
            data = urlencode({"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": "true"}).encode()
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=data,
                headers={"User-Agent": "home-monitor/1.0"},
            )
            with opener.open(req, timeout=8) as resp:
                if resp.status == 200:
                    ok = True
        except Exception:
            pass
    return ok


def _notify_telegram_async(text: str) -> None:
    try:
        threading.Thread(target=_telegram_push, args=(text,), daemon=True).start()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Unified notification center + owner device push (no FCM, WS + polling)
# ---------------------------------------------------------------------------


def _notif_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    d["read"] = d.get("read_at") is not None
    return d


def _unread_notifications() -> int:
    row = q1("SELECT COUNT(*) AS c FROM app_notifications WHERE read_at IS NULL")
    return int(row["c"]) if row else 0


def _owner_device_ids() -> list[int]:
    return [int(r["id"]) for r in q("SELECT id FROM devices WHERE is_owner = 1 AND revoked = 0")]


def _push_ws_threadsafe(device_ids: list[int], payload: dict[str, Any]) -> int:
    loop = _main_loop
    if loop is None or not loop.is_running():
        return 0
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    sent = 0
    for did in device_ids:
        if did not in _ws_connections:
            continue
        try:
            if running is loop:
                asyncio.create_task(ws_send(did, payload))
                sent += 1
            else:
                fut = asyncio.run_coroutine_threadsafe(ws_send(did, payload), loop)
                if fut.result(timeout=2):
                    sent += 1
        except Exception:
            pass
    return sent


def _push_owner_notification(notif: dict[str, Any]) -> int:
    payload = {
        "type": "owner_notification",
        "notification": notif,
        "unread": _unread_notifications(),
    }
    return _push_ws_threadsafe(_owner_device_ids(), payload)


def _add_app_notification(
    ntype: str,
    title: str,
    body: str = "",
    link: str = "",
    ref_type: str = "",
    ref_id: int | None = None,
    dedup_key: str = "",
    aggregate: bool = False,
    push_interval_sec: float = 0.0,
) -> dict[str, Any]:
    """Insert (or aggregate) a notification and push it to owner devices over WS.

    High-frequency events (e.g. likes) pass aggregate=True + dedup_key so a single
    row per day is updated and phone pushes are throttled by push_interval_sec.
    """
    ts = now()
    should_push = True
    with _db_lock:
        conn = db()
        existing = None
        if dedup_key:
            existing = conn.execute("SELECT * FROM app_notifications WHERE dedup_key = ?", (dedup_key,)).fetchone()
        if existing is not None and aggregate:
            last_push = float(existing["pushed_at"] or 0)
            should_push = push_interval_sec <= 0 or ts - last_push >= push_interval_sec
            new_count = int(existing["count"] or 1) + 1
            new_body = body.replace("{count}", str(new_count)) if "{count}" in body else body
            conn.execute(
                "UPDATE app_notifications SET count = ?, body = ?, updated_at = ?, "
                "pushed_at = CASE WHEN ? THEN ? ELSE pushed_at END WHERE id = ?",
                (new_count, new_body, ts, 1 if should_push else 0, ts, existing["id"]),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM app_notifications WHERE id = ?", (existing["id"],)).fetchone()
        elif existing is not None:
            row = existing
            should_push = False
        else:
            cur = conn.execute(
                "INSERT INTO app_notifications(type, title, body, link, ref_type, ref_id, dedup_key, pushed_at, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    ntype, title, body, link, ref_type or None, ref_id, dedup_key or None,
                    ts if should_push else None, ts, ts,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM app_notifications WHERE id = ?", (cur.lastrowid,)).fetchone()
    notif = _notif_dict(row)
    assert notif is not None
    if should_push:
        try:
            _push_owner_notification(notif)
        except Exception:
            pass
    return notif


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class HeartbeatIn(BaseModel):
    battery: int | None = None
    charging: bool | None = None
    network: str | None = None
    screen_on: bool | None = None
    sharing_active: bool | None = None
    app_version: str | None = None
    last_error: str | None = None
    ts: float | None = None
    platform: str | None = None
    paused: bool | None = None
    idle_seconds: float | None = None
    media_title: str | None = Field(default=None, max_length=200)
    media_artist: str | None = Field(default=None, max_length=200)
    media_playing: bool | None = None
    media_source: str | None = Field(default=None, max_length=80)
    manual_status: str | None = Field(default=None, max_length=80)
    storage_total_gb: float | None = None
    storage_free_gb: float | None = None
    storage_percent: float | None = None
    screen_usage_min: int | None = None
    signal: str | None = Field(default=None, max_length=40)
    steps: int | None = None


class PairCreateIn(BaseModel):
    name: str = Field(default="我的手机", max_length=64)
    platform: str = Field(default="android", max_length=20)


class PairIn(BaseModel):
    code: str = Field(min_length=4, max_length=64)
    name: str = Field(default="", max_length=64)
    platform: str = Field(default="android", max_length=20)
    app_version: str = Field(default="", max_length=40)


class DeviceRenameIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class DraftIn(BaseModel):
    title: str = Field(default="", max_length=120)
    slug: str = Field(default="", max_length=80)
    summary: str = Field(default="", max_length=300)
    content: str = Field(default="", max_length=60000)
    client_uid: str = Field(default="", max_length=80)


class NotificationReadIn(BaseModel):
    ids: list[int] = Field(default_factory=list)
    all: bool = False


class GeofenceIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    radius_m: float = Field(default=150, ge=20, le=5000)
    public_label: bool = False


class GeofenceEventIn(BaseModel):
    geofence_id: int | None = None
    name: str = Field(default="", max_length=60)
    event: str = Field(default="arrive", max_length=20)
    lat: float | None = None
    lon: float | None = None
    ts: float | None = None


class LocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    accuracy: float | None = None
    altitude: float | None = None
    speed: float | None = None
    bearing: float | None = None
    provider: str | None = None
    battery: int | None = None
    charging: bool | None = None
    ts: float | None = None


class UsageIn(BaseModel):
    package: str
    app_name: str | None = None
    event: str = "foreground"
    ts: float | None = None


class DeviceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class ConfigPatch(BaseModel):
    config: dict[str, Any]


class NotifyIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(default="", max_length=1000)


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class MessageIn(BaseModel):
    name: str = Field(default="", max_length=30)
    content: str = Field(min_length=1, max_length=500)
    website: str = Field(default="", max_length=100)
    captcha_token: str = Field(default="", max_length=2000)
    captcha_nonce: str = Field(default="", max_length=200)
    turnstile_token: str = Field(default="", max_length=4000)


class QuestionIn(BaseModel):
    content: str = Field(min_length=1, max_length=500)
    website: str = Field(default="", max_length=100)
    captcha_token: str = Field(default="", max_length=2000)
    captcha_nonce: str = Field(default="", max_length=200)
    turnstile_token: str = Field(default="", max_length=4000)


class MessageReplyIn(BaseModel):
    reply: str = Field(default="", max_length=500)


class MessageApproveIn(BaseModel):
    approved: bool = True


class CommentIn(BaseModel):
    target_type: str = Field(default="post", max_length=10)
    target_id: int | None = None
    author: str = Field(default="", max_length=30)
    content: str = Field(min_length=1, max_length=1000)
    website: str = Field(default="", max_length=100)
    captcha_token: str = Field(default="", max_length=2000)
    captcha_nonce: str = Field(default="", max_length=200)
    turnstile_token: str = Field(default="", max_length=4000)


class CommentApproveIn(BaseModel):
    approved: bool = True


class CommentReplyIn(BaseModel):
    reply: str = Field(default="", max_length=1000)


class QuestionUpdateIn(BaseModel):
    answer: str = Field(default="", max_length=1000)
    is_public: bool = False


class CardIn(BaseModel):
    title: str = Field(min_length=1, max_length=30)
    type: str = Field(default="text", max_length=20)
    eyebrow: str = Field(default="", max_length=40)
    heading: str = Field(default="", max_length=120)
    body: str = Field(default="", max_length=3000)
    data: dict[str, Any] = Field(default_factory=dict)
    sort_order: int = 0
    visible: bool = True


class PostIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    slug: str = Field(default="", max_length=80)
    summary: str = Field(default="", max_length=300)
    content: str = Field(default="", max_length=60000)
    published: bool = True


class PhotoIn(BaseModel):
    title: str = Field(default="", max_length=80)
    description: str = Field(default="", max_length=300)
    album: str = Field(default="", max_length=60)
    image_base64: str = Field(min_length=10)
    thumb_base64: str = Field(default="", max_length=8 * 1024 * 1024)


class RailLink(BaseModel):
    label: str = Field(default="", max_length=40)
    value: str = Field(default="", max_length=80)
    url: str = Field(default="", max_length=500)


class RailIn(BaseModel):
    name: str = Field(default="MCdianhei", max_length=40)
    subtitle: str = Field(default="PERSONAL SITE", max_length=60)
    bio: str = Field(default="", max_length=500)
    posts_title: str = Field(default="最近文章", max_length=40)
    links: list[RailLink] = Field(default_factory=list)


class SiteConfigIn(BaseModel):
    name: str = Field(default="My Site", max_length=60)
    tagline: str = Field(default="个人站点", max_length=80)
    tagline_en: str = Field(default="Personal site", max_length=80)
    tagline_fr: str = Field(default="", max_length=80)
    tagline_es: str = Field(default="", max_length=80)
    tagline_ru: str = Field(default="", max_length=80)
    tagline_ar: str = Field(default="", max_length=80)
    description: str = Field(default="", max_length=300)
    description_en: str = Field(default="", max_length=300)
    description_fr: str = Field(default="", max_length=300)
    description_es: str = Field(default="", max_length=300)
    description_ru: str = Field(default="", max_length=300)
    description_ar: str = Field(default="", max_length=300)
    footer: str = Field(default="", max_length=150)
    footer_en: str = Field(default="", max_length=150)
    footer_fr: str = Field(default="", max_length=150)
    footer_es: str = Field(default="", max_length=150)
    footer_ru: str = Field(default="", max_length=150)
    footer_ar: str = Field(default="", max_length=150)
    cf_beacon_token: str = Field(default="", max_length=80)
    giscus_repo: str = Field(default="", max_length=120)
    giscus_repo_id: str = Field(default="", max_length=80)
    giscus_category: str = Field(default="General", max_length=80)
    turnstile_site_key: str = Field(default="", max_length=100)
    theme: dict[str, Any] = Field(default_factory=dict)


class SetupIn(BaseModel):
    password: str = Field(min_length=6, max_length=128)
    site_name: str = Field(default="My Site", max_length=60)
    site_description: str = Field(default="", max_length=300)


class PhotoMetaIn(BaseModel):
    title: str = Field(default="", max_length=80)
    description: str = Field(default="", max_length=300)
    album: str = Field(default="", max_length=60)


app = FastAPI(title="Self Device Monitor", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


_retention_task: asyncio.Task | None = None
_giscus_task: asyncio.Task | None = None


@app.on_event("startup")
async def startup() -> None:
    global _main_loop, _retention_task, _giscus_task
    db()
    _main_loop = asyncio.get_running_loop()
    _retention_task = asyncio.create_task(_retention_loop())
    _giscus_task = asyncio.create_task(_giscus_poll_loop())


@app.on_event("shutdown")
async def shutdown() -> None:
    if _retention_task is not None:
        _retention_task.cancel()
    if _giscus_task is not None:
        _giscus_task.cancel()


# ---------------------------------------------------------------------------
# Console auth (password -> short-lived admin session)
# ---------------------------------------------------------------------------


@app.post("/api/v1/auth/login")
def auth_login(payload: LoginIn, request: Request) -> dict[str, Any]:
    ip = _client_ip(request)
    with _login_fail_lock:
        recent = [t for t in _login_fails.get(ip, []) if now() - t < 600]
        _login_fails[ip] = recent
        if len(recent) >= 5:
            raise HTTPException(429, "尝试次数过多，请稍后再试")
    if not _verify_console_password(payload.password):
        with _login_fail_lock:
            _login_fails.setdefault(ip, []).append(now())
        raise HTTPException(401, "密码错误")
    with _login_fail_lock:
        _login_fails.pop(ip, None)
    token = secrets.token_urlsafe(32)
    exp = now() + SESSION_TTL
    with _session_lock:
        _sessions[token] = ("admin", exp)
    return {"ok": True, "token": token, "role": "admin", "expires_at": exp}


@app.post("/api/v1/auth/logout")
def auth_logout(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    token = _bearer(authorization)
    if token:
        with _session_lock:
            _sessions.pop(token, None)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Device endpoints (authenticated by X-Device-Token)
# ---------------------------------------------------------------------------


@app.post("/api/v1/device/heartbeat")
def device_heartbeat(payload: HeartbeatIn, device: sqlite3.Row = Depends(get_device)) -> dict[str, Any]:
    ts = payload.ts or now()
    execute(
        """INSERT INTO heartbeats(device_id, ts, battery, charging, network, screen_on, sharing_active,
               app_version, last_error, created_at, paused, idle_seconds, media_title, media_artist,
               media_playing, media_source, manual_status, storage_total_gb, storage_free_gb,
               storage_percent, screen_usage_min, signal, steps)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            device["id"],
            ts,
            payload.battery,
            None if payload.charging is None else int(payload.charging),
            payload.network,
            None if payload.screen_on is None else int(payload.screen_on),
            None if payload.sharing_active is None else int(payload.sharing_active),
            payload.app_version,
            payload.last_error,
            now(),
            1 if payload.paused else 0,
            payload.idle_seconds,
            payload.media_title,
            payload.media_artist,
            None if payload.media_playing is None else int(payload.media_playing),
            payload.media_source,
            payload.manual_status,
            payload.storage_total_gb,
            payload.storage_free_gb,
            payload.storage_percent,
            payload.screen_usage_min,
            payload.signal,
            payload.steps,
        ),
    )
    platform = (payload.platform or "").strip()[:20]
    version = (payload.app_version or "").strip()[:40]
    execute(
        "UPDATE devices SET last_seen = ?, platform = CASE WHEN ? != '' THEN ? ELSE platform END, "
        "client_version = CASE WHEN ? != '' THEN ? ELSE client_version END WHERE id = ?",
        (now(), platform, platform, version, version, device["id"]),
    )
    return {"ok": True, "server_time": now(), "config": get_device_config(device)}


@app.post("/api/v1/device/location")
def device_location(payload: LocationIn, device: sqlite3.Row = Depends(get_device)) -> dict[str, Any]:
    ts = payload.ts or now()
    execute(
        """INSERT INTO locations(device_id, ts, lat, lon, accuracy, altitude, speed, bearing, provider, battery, charging, created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            device["id"],
            ts,
            payload.lat,
            payload.lon,
            payload.accuracy,
            payload.altitude,
            payload.speed,
            payload.bearing,
            payload.provider,
            payload.battery,
            None if payload.charging is None else int(payload.charging),
            now(),
        ),
    )
    execute("UPDATE devices SET last_seen = ? WHERE id = ?", (now(), device["id"]))
    return {"ok": True}


@app.post("/api/v1/device/usage")
def device_usage(payload: UsageIn, device: sqlite3.Row = Depends(get_device)) -> dict[str, Any]:
    ts = payload.ts or now()
    execute(
        "INSERT INTO usage_events(device_id, ts, package, app_name, event, created_at) VALUES(?,?,?,?,?,?)",
        (device["id"], ts, payload.package, payload.app_name, payload.event, now()),
    )
    execute("UPDATE devices SET last_seen = ? WHERE id = ?", (now(), device["id"]))
    return {"ok": True}


@app.post("/api/v1/device/screenshot")
async def device_screenshot(
    request: Request,
    request_id: int | None = Query(default=None),
    captured_at: float | None = Query(default=None),
    width: int | None = Query(default=None),
    height: int | None = Query(default=None),
    device: sqlite3.Row = Depends(get_device),
) -> dict[str, Any]:
    body = await request.body()
    if not body:
        raise HTTPException(400, "empty image body")
    if len(body) > 20 * 1024 * 1024:
        raise HTTPException(413, "image too large")
    ts = captured_at or now()
    folder = SCREENSHOT_DIR / str(device["id"])
    folder.mkdir(parents=True, exist_ok=True)
    filename = f"{int(ts * 1000)}_{request_id or 'push'}.jpg"
    path = folder / filename
    path.write_bytes(body)
    rel = str(path.relative_to(DATA_DIR))
    sid = execute(
        """INSERT INTO screenshots(device_id, request_id, ts, filename, size, width, height, created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (device["id"], request_id, ts, rel, len(body), width, height, now()),
    )
    if request_id is not None:
        execute(
            "UPDATE screenshot_requests SET status='done', completed_at=?, error=NULL WHERE id=? AND device_id=?",
            (now(), request_id, device["id"]),
        )
    execute("UPDATE devices SET last_seen = ? WHERE id = ?", (now(), device["id"]))
    return {"ok": True, "screenshot_id": sid}


@app.get("/api/v1/device/config")
def device_config(device: sqlite3.Row = Depends(get_device)) -> dict[str, Any]:
    return {"config": get_device_config(device)}


@app.websocket("/api/v1/device/ws")
async def device_ws(ws: WebSocket, token: str | None = Query(default=None)) -> None:
    token = token or ws.headers.get("x-device-token") or ""
    if not token and ws.headers.get("authorization", "").lower().startswith("bearer "):
        token = ws.headers["authorization"][7:].strip()
    row = q1("SELECT * FROM devices WHERE token = ?", (token,)) if token else None
    if row is None:
        await ws.close(code=4401)
        return
    device_id = row["id"]
    await ws.accept()
    async with _ws_lock:
        old = _ws_connections.get(device_id)
        _ws_connections[device_id] = ws
    if old is not None:
        try:
            await old.close(code=4000)
        except Exception:
            pass
    execute("UPDATE devices SET last_seen = ? WHERE id = ?", (now(), device_id))
    try:
        await ws.send_text(json.dumps({"type": "hello", "device_id": device_id, "server_time": now()}))
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            mtype = msg.get("type")
            if mtype in ("pong", "ack"):
                ts = msg.get("ts") or now()
                if mtype == "ack" and msg.get("ref_type") == "notify" and msg.get("id"):
                    execute(
                        "UPDATE notifications SET ack_at=?, delivered=1 WHERE id=? AND device_id=?",
                        (ts, msg["id"], device_id),
                    )
                continue
            if mtype == "command_result":
                rid = msg.get("id")
                kind = str(msg.get("kind") or "screenshot")
                if rid:
                    ok = bool(msg.get("ok"))
                    error = None if ok else str(msg.get("error") or "failed")
                    if kind == "location":
                        data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
                        execute(
                            "UPDATE remote_requests SET status=?, error=?, result_json=?, completed_at=? WHERE id=? AND device_id=?",
                            (
                                "done" if ok else "failed",
                                error,
                                json.dumps(data, ensure_ascii=False) if ok else None,
                                now(),
                                rid,
                                device_id,
                            ),
                        )
                        if ok:
                            try:
                                lat = float(data.get("lat"))
                                lon = float(data.get("lon"))
                                execute(
                                    "INSERT INTO locations(device_id, ts, lat, lon, accuracy, altitude, speed, bearing, provider, battery, charging, created_at) "
                                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                    (
                                        device_id, now(), lat, lon, data.get("accuracy"), data.get("altitude"),
                                        data.get("speed"), data.get("bearing"), "remote", None, None, now(),
                                    ),
                                )
                            except Exception:
                                pass
                        else:
                            _add_app_notification(
                                "device", "位置请求被拒绝", error or "",
                                link="/monitor/#devices", ref_type="device", ref_id=device_id,
                            )
                    else:
                        execute(
                            "UPDATE screenshot_requests SET status=?, error=?, completed_at=? WHERE id=? AND device_id=?",
                            ("done" if ok else "failed", error, now(), rid, device_id),
                        )
                        if not ok:
                            _add_app_notification(
                                "device", "截图请求未完成", error or "",
                                link="/monitor/#devices", ref_type="device", ref_id=device_id,
                            )
                continue
            execute("UPDATE devices SET last_seen = ? WHERE id = ?", (now(), device_id))
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        async with _ws_lock:
            if _ws_connections.get(device_id) is ws:
                _ws_connections.pop(device_id, None)


# ---------------------------------------------------------------------------
# Admin endpoints
# ---------------------------------------------------------------------------


@app.post("/api/v1/admin/devices", dependencies=[Depends(require_admin)])
def admin_create_device(payload: DeviceCreate) -> dict[str, Any]:
    token = secrets.token_urlsafe(24)
    did = execute(
        "INSERT INTO devices(name, token, config_json, created_at) VALUES(?,?,?,?)",
        (payload.name, token, "{}", now()),
    )
    row = q1("SELECT * FROM devices WHERE id = ?", (did,))
    assert row is not None
    out = device_to_dict(row, online=False)
    out["token"] = token  # only returned once at creation
    return out


@app.get("/api/v1/admin/devices", dependencies=[Depends(require_viewer)])
def admin_list_devices() -> dict[str, Any]:
    rows = q("SELECT * FROM devices ORDER BY id")
    out = []
    for r in rows:
        d = device_to_dict(r)
        hb = q1("SELECT battery, charging, network, paused, screen_on FROM heartbeats WHERE device_id=? ORDER BY ts DESC LIMIT 1", (r["id"],))
        if hb is not None:
            d["battery"] = hb["battery"]
            d["charging"] = bool(hb["charging"]) if hb["charging"] is not None else None
            d["network"] = hb["network"]
            d["paused"] = bool(hb["paused"])
        out.append(d)
    return {"devices": out}


@app.post("/api/v1/admin/pairing-codes", dependencies=[Depends(require_admin)])
def admin_create_pairing(payload: PairCreateIn) -> dict[str, Any]:
    ts = now()
    code = secrets.token_hex(4).upper()  # 8 hex chars, one-time, short-lived
    expires = ts + PAIRING_TTL_SEC
    execute(
        "INSERT INTO pairing_codes(code, name, platform, created_at, expires_at) VALUES(?,?,?,?,?)",
        (code, payload.name.strip() or "我的手机", payload.platform.strip()[:20] or "android", ts, expires),
    )
    return {"ok": True, "code": code, "expires_at": expires, "expires_at_iso": iso(expires), "ttl_sec": PAIRING_TTL_SEC}


@app.post("/api/v1/pair")
def device_pair(payload: PairIn, request: Request) -> dict[str, Any]:
    _check_rate("pair", request, min_interval=3.0)
    code = payload.code.strip().upper()
    row = q1("SELECT * FROM pairing_codes WHERE code = ?", (code,))
    if row is None:
        raise HTTPException(400, "配对码无效")
    if row["used_at"] is not None:
        raise HTTPException(400, "配对码已使用，请在控制台重新生成")
    if float(row["expires_at"]) < now():
        raise HTTPException(400, "配对码已过期，请在控制台重新生成")
    ts = now()
    token = secrets.token_urlsafe(24)
    name = (payload.name.strip() or row["name"] or "我的手机")[:64]
    platform = (payload.platform.strip() or row["platform"] or "android")[:20]
    did = execute(
        "INSERT INTO devices(name, token, config_json, created_at, platform, is_owner, client_version, paired_at) "
        "VALUES(?,?,?,?,?,1,?,?)",
        (name, token, "{}", ts, platform, payload.app_version.strip()[:40], ts),
    )
    execute("UPDATE pairing_codes SET used_at = ?, device_id = ? WHERE code = ?", (ts, did, code))
    return {
        "ok": True,
        "device_id": did,
        "name": name,
        "token": token,
        "role": "owner",
        "platform": platform,
    }


@app.get("/api/v1/owner/me")
def owner_me(device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    d = device_to_dict(device)
    d["role"] = "owner"
    return d


@app.get("/api/v1/owner/dashboard")
def owner_dashboard(device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    pending_row = q1("SELECT COUNT(*) AS c FROM messages WHERE approved = 0")
    likes_row = q1("SELECT COUNT(*) AS c FROM likes")
    drafts_row = q1("SELECT COUNT(*) AS c FROM posts WHERE published = 0")
    latest_q = q1("SELECT id, content, created_at FROM questions ORDER BY id DESC LIMIT 1")
    latest_m = q1("SELECT id, name, content, created_at FROM messages ORDER BY id DESC LIMIT 1")
    latest_n = q1("SELECT * FROM app_notifications ORDER BY id DESC LIMIT 1")
    visits_total = 0
    try:
        v = public_visits(days=7)
        visits_total = int(v.get("total_visits") or 0)
        visits_points = v.get("points") or []
        today_visits = int(visits_points[-1]["visits"]) if visits_points else 0
    except Exception:
        today_visits = 0
        visits_points = []
    hb = q1("SELECT * FROM heartbeats WHERE device_id=? ORDER BY ts DESC LIMIT 1", (device["id"],))
    return {
        "unread_notifications": _unread_notifications(),
        "pending_messages": int(pending_row["c"]) if pending_row else 0,
        "total_likes": int(likes_row["c"]) if likes_row else 0,
        "drafts": int(drafts_row["c"]) if drafts_row else 0,
        "visits_7d": visits_total,
        "visits_today": today_visits,
        "visits_points": visits_points,
        "latest_question": dict(latest_q) if latest_q else None,
        "latest_message": dict(latest_m) if latest_m else None,
        "latest_notification": _notif_dict(latest_n),
        "sharing": {
            "online": bool(device["id"] in _ws_connections),
            "paused": bool(hb["paused"]) if hb is not None else False,
            "last_seen": device["last_seen"],
            "battery": hb["battery"] if hb is not None else None,
        },
        "updated_at": now(),
    }


@app.patch("/api/v1/admin/devices/{device_id}", dependencies=[Depends(require_admin)])
def admin_rename_device(device_id: int, payload: DeviceRenameIn) -> dict[str, Any]:
    row = q1("SELECT * FROM devices WHERE id = ?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    execute("UPDATE devices SET name = ? WHERE id = ?", (payload.name.strip(), device_id))
    row2 = q1("SELECT * FROM devices WHERE id = ?", (device_id,))
    assert row2 is not None
    return {"ok": True, "device": device_to_dict(row2)}


@app.post("/api/v1/admin/devices/{device_id}/rotate-token", dependencies=[Depends(require_admin)])
async def admin_rotate_device_token(device_id: int) -> dict[str, Any]:
    row = q1("SELECT * FROM devices WHERE id = ?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    token = secrets.token_urlsafe(24)
    execute("UPDATE devices SET token = ?, revoked = 0 WHERE id = ?", (token, device_id))
    ws = _ws_connections.get(device_id)
    if ws is not None:
        try:
            await ws.close(code=4401)
        except Exception:
            pass
    return {"ok": True, "token": token, "device_id": device_id}


@app.post("/api/v1/admin/devices/{device_id}/revoke", dependencies=[Depends(require_admin)])
async def admin_revoke_device(device_id: int) -> dict[str, Any]:
    row = q1("SELECT * FROM devices WHERE id = ?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    token = secrets.token_urlsafe(24)
    execute("UPDATE devices SET token = ?, revoked = 1 WHERE id = ?", (token, device_id))
    ws = _ws_connections.get(device_id)
    if ws is not None:
        try:
            await ws.close(code=4401)
        except Exception:
            pass
    return {"ok": True, "revoked": True}


@app.delete("/api/v1/admin/devices/{device_id}", dependencies=[Depends(require_admin)])
async def admin_delete_device(device_id: int) -> dict[str, Any]:
    row = q1("SELECT * FROM devices WHERE id = ?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    ws = _ws_connections.get(device_id)
    if ws is not None:
        try:
            await ws.close(code=4401)
        except Exception:
            pass
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


@app.get("/api/v1/admin/devices/{device_id}", dependencies=[Depends(require_viewer)])
def admin_device_detail(device_id: int) -> dict[str, Any]:
    row = q1("SELECT * FROM devices WHERE id = ?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    out = device_to_dict(row)
    hb = q1("SELECT * FROM heartbeats WHERE device_id=? ORDER BY ts DESC LIMIT 1", (device_id,))
    loc = q1("SELECT * FROM locations WHERE device_id=? ORDER BY ts DESC LIMIT 1", (device_id,))
    usage = q1("SELECT * FROM usage_events WHERE device_id=? ORDER BY ts DESC LIMIT 1", (device_id,))
    shot = q1("SELECT * FROM screenshots WHERE device_id=? ORDER BY ts DESC LIMIT 1", (device_id,))
    out["latest_heartbeat"] = dict(hb) if hb else None
    out["latest_location"] = dict(loc) if loc else None
    out["latest_usage"] = dict(usage) if usage else None
    out["latest_screenshot"] = dict(shot) if shot else None
    out["geofences"] = [dict(r) for r in q("SELECT * FROM geofences WHERE device_id=? ORDER BY id", (device_id,))]
    out["recent_geofence_events"] = [dict(r) for r in q("SELECT * FROM geofence_events WHERE device_id=? ORDER BY ts DESC LIMIT 10", (device_id,))]
    return out


@app.patch("/api/v1/admin/devices/{device_id}/config", dependencies=[Depends(require_admin)])
def admin_patch_config(device_id: int, payload: ConfigPatch) -> dict[str, Any]:
    row = q1("SELECT * FROM devices WHERE id = ?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    cfg = get_device_config(row)
    for k, v in payload.config.items():
        if k in DEFAULT_CONFIG:
            cfg[k] = v
    execute("UPDATE devices SET config_json=? WHERE id=?", (json.dumps(cfg, ensure_ascii=False), device_id))
    return {"ok": True, "config": cfg}


@app.get("/api/v1/admin/devices/{device_id}/locations", dependencies=[Depends(require_viewer)])
def admin_locations(
    device_id: int,
    limit: int = Query(default=100, ge=1, le=5000),
    hours: int | None = Query(default=None, ge=1, le=24 * 30),
) -> dict[str, Any]:
    if hours is not None:
        rows = q(
            "SELECT * FROM locations WHERE device_id=? AND ts >= ? ORDER BY ts DESC LIMIT ?",
            (device_id, now() - hours * 3600, limit),
        )
    else:
        rows = q("SELECT * FROM locations WHERE device_id=? ORDER BY ts DESC LIMIT ?", (device_id, limit))
    return {"locations": [dict(r) for r in reversed(rows)]}


@app.get("/api/v1/admin/devices/{device_id}/usage", dependencies=[Depends(require_viewer)])
def admin_usage(device_id: int, limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
    rows = q("SELECT * FROM usage_events WHERE device_id=? ORDER BY ts DESC LIMIT ?", (device_id, limit))
    return {"usage": [dict(r) for r in reversed(rows)]}


@app.get("/api/v1/admin/devices/{device_id}/screenshots", dependencies=[Depends(require_viewer)])
def admin_screenshots(device_id: int, limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    rows = q("SELECT * FROM screenshots WHERE device_id=? ORDER BY ts DESC LIMIT ?", (device_id, limit))
    return {"screenshots": [dict(r) for r in rows]}


@app.get("/api/v1/admin/devices/{device_id}/heartbeats", dependencies=[Depends(require_viewer)])
def admin_heartbeats(device_id: int, limit: int = Query(default=100, ge=1, le=1000)) -> dict[str, Any]:
    rows = q("SELECT * FROM heartbeats WHERE device_id=? ORDER BY ts DESC LIMIT ?", (device_id, limit))
    return {"heartbeats": [dict(r) for r in reversed(rows)]}


@app.get("/api/v1/admin/devices/{device_id}/battery", dependencies=[Depends(require_viewer)])
def admin_battery(
    device_id: int,
    hours: int = Query(default=24, ge=1, le=24 * 30),
    max_points: int = Query(default=240, ge=20, le=1000),
) -> dict[str, Any]:
    since = now() - hours * 3600
    rows = q(
        "SELECT ts, battery, charging FROM heartbeats WHERE device_id=? AND ts >= ? AND battery IS NOT NULL AND battery >= 0 ORDER BY ts ASC",
        (device_id, since),
    )
    pts = [{"ts": r["ts"], "battery": r["battery"], "charging": bool(r["charging"])} for r in rows]
    if len(pts) > max_points:
        step = (len(pts) + max_points - 1) // max_points
        sampled = pts[::step]
        if sampled[-1] != pts[-1]:
            sampled.append(pts[-1])
        pts = sampled
    return {"points": pts, "hours": hours, "latest": pts[-1]["battery"] if pts else None}


@app.get("/api/v1/admin/screenshots/{screenshot_id}/file", dependencies=[Depends(require_viewer)])
def admin_screenshot_file(screenshot_id: int) -> FileResponse:
    row = q1("SELECT * FROM screenshots WHERE id=?", (screenshot_id,))
    if row is None:
        raise HTTPException(404, "screenshot not found")
    path = (DATA_DIR / row["filename"]).resolve()
    if not path.is_file():
        raise HTTPException(404, "file missing")
    return FileResponse(path, media_type="image/jpeg", filename=path.name)


@app.post("/api/v1/admin/devices/{device_id}/notify", dependencies=[Depends(require_viewer)])
async def admin_notify(device_id: int, payload: NotifyIn) -> dict[str, Any]:
    row = q1("SELECT * FROM devices WHERE id = ?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    nid = execute(
        "INSERT INTO notifications(device_id, title, body, created_at) VALUES(?,?,?,?)",
        (device_id, payload.title, payload.body, now()),
    )
    sent = await ws_send(device_id, {"type": "notify", "id": nid, "title": payload.title, "body": payload.body})
    if sent:
        execute("UPDATE notifications SET delivered=1 WHERE id=?", (nid,))
    return {"ok": True, "notification_id": nid, "delivered": sent}


@app.post("/api/v1/admin/devices/{device_id}/screenshot", dependencies=[Depends(require_viewer)])
async def admin_request_screenshot(device_id: int) -> dict[str, Any]:
    row = q1("SELECT * FROM devices WHERE id = ?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    if device_id not in _ws_connections:
        raise HTTPException(409, "device offline")
    rid = execute(
        "INSERT INTO screenshot_requests(device_id, status, created_at) VALUES(?,?,?)",
        (device_id, "pending", now()),
    )
    sent = await ws_send(device_id, {"type": "screenshot_request", "id": rid})
    if not sent:
        execute("UPDATE screenshot_requests SET status='failed', error='send failed', completed_at=? WHERE id=?", (now(), rid))
        raise HTTPException(409, "device offline")
    execute("UPDATE screenshot_requests SET status='sent' WHERE id=?", (rid,))
    return {"ok": True, "request_id": rid, "status": "sent"}


@app.get("/api/v1/admin/screenshot-requests/{request_id}", dependencies=[Depends(require_viewer)])
def admin_request_status(request_id: int) -> dict[str, Any]:
    row = q1("SELECT * FROM screenshot_requests WHERE id=?", (request_id,))
    if row is None:
        raise HTTPException(404, "request not found")
    out = dict(row)
    shot = q1("SELECT * FROM screenshots WHERE request_id=? ORDER BY id DESC LIMIT 1", (request_id,))
    out["screenshot"] = dict(shot) if shot else None
    return out


@app.get("/api/v1/admin/devices/{device_id}/notifications", dependencies=[Depends(require_viewer)])
def admin_notifications(device_id: int, limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    rows = q("SELECT * FROM notifications WHERE device_id=? ORDER BY id DESC LIMIT ?", (device_id, limit))
    return {"notifications": [dict(r) for r in rows]}


def _public_app_category(pkg: str | None, name: str | None = None) -> str | None:
    """Coarse public category; exact package / window stays console-only."""
    p = (pkg or "").lower()
    n = (name or "").lower()
    if not p and not n:
        return None
    if p == "__hidden__" or n == "已隐藏":
        return "hidden"
    joined = p + " " + n
    if any(k in joined for k in ("wechat", "tencent.mm", "qq", "telegram", "discord", "whatsapp", "weibo", "twitter", "x.com", "bilibili", "instagram", "line", "signal", "mail", "dingtalk", "feishu", "lark")):
        return "social"
    if any(k in joined for k in ("firefox", "chrome", "chromium", "edge", "safari", "browser", "via", "quark", "opera")):
        return "browser"
    if any(k in joined for k in ("music", "spotify", "netease", "cloudmusic", "kugou", "qqmusic", "podcast", "video", "youtube", "bilibili", "player", "vlc", "mpv", "douyin", "tiktok", "iqiyi", "youku")):
        return "media"
    if any(k in joined for k in ("code", "vscode", "jetbrain", "idea", "pycharm", "android-studio", "terminal", "kitty", "alacritty", "wezterm", "konsole", "bash", "zsh", "neovim", "vim", "emacs", "github")):
        return "dev"
    if any(k in joined for k in ("reader", "kindle", "books", "notion", "obsidian", "note", "docs", "office", "word", "excel", "pdf", "anki")):
        return "reading"
    if any(k in joined for k in ("game", "steam", "minecraft", "genshin")):
        return "game"
    return "other"


def _pick_phone_pc_devices() -> tuple[sqlite3.Row | None, sqlite3.Row | None]:
    devices = q("SELECT * FROM devices WHERE revoked = 0 ORDER BY id")
    phone = None
    pc = None
    phone_ts = -1.0
    pc_ts = -1.0
    for d in devices:
        plat = (d["platform"] or "").lower()
        seen = float(d["last_seen"] or 0)
        if d["id"] == 3 or plat in ("pc", "linux", "windows", "macos", "desktop"):
            if pc is None or seen > pc_ts:
                pc, pc_ts = d, seen
        elif d["id"] == 2 or plat in ("android", "ios", "phone"):
            # prefer an explicitly paired Android device, else legacy id 2
            score = seen + (1e9 if plat in ("android", "ios", "phone") else 0)
            if phone is None or score > phone_ts:
                phone, phone_ts = d, score
    if phone is None:
        phone = q1("SELECT * FROM devices WHERE id = 2")
    if pc is None:
        pc = q1("SELECT * FROM devices WHERE id = 3")
    return phone, pc


def _device_public_state(device: sqlite3.Row | None, kind: str) -> dict[str, Any]:
    if device is None:
        return {"id": None, "name": None, "online": False, "last_seen": None, "battery": None,
                "charging": None, "platform": None, "client_version": None, "paused": False,
                "network": None, "activity": "offline", "state": "offline", "listening": None,
                "app_category": None, "storage_percent": None, "screen_usage_min": None,
                "screen_on": None}
    did = int(device["id"])
    hb = q1("SELECT * FROM heartbeats WHERE device_id=? ORDER BY ts DESC LIMIT 1", (did,))
    use = q1("SELECT * FROM usage_events WHERE device_id=? ORDER BY ts DESC LIMIT 1", (did,))
    online = did in _ws_connections
    paused = bool(hb["paused"]) if hb is not None and "paused" in hb.keys() else False
    state = "offline"
    activity = "offline"
    listening = None
    if hb is not None:
        screen_on = hb["screen_on"]
        if paused:
            state = "paused"
            activity = "paused"
        elif online and screen_on == 0:
            state = "resting"
            activity = "resting"
        elif online and hb["charging"] == 1:
            state = "charging"
            activity = "charging"
        elif online:
            state = "active"
            activity = "active"
        if not paused and "media_playing" in hb.keys() and hb["media_playing"] == 1 and hb["media_title"]:
            listening = {
                "title": hb["media_title"],
                "artist": hb["media_artist"] or "",
                "source": hb["media_source"] or "",
            }
        manual = (hb["manual_status"] or "").strip() if "manual_status" in hb.keys() else ""
        if manual and not paused:
            activity = manual
    return {
        "id": did,
        "name": None,
        "kind": kind,
        "online": online,
        "last_seen": device["last_seen"],
        "last_seen_iso": iso(device["last_seen"]),
        "battery": hb["battery"] if hb is not None else None,
        "charging": (bool(hb["charging"]) if hb is not None and hb["charging"] is not None else None),
        "platform": device["platform"] or ("android" if kind == "phone" else "pc"),
        "client_version": device["client_version"] or (hb["app_version"] if hb is not None else None) or None,
        "paused": paused,
        "network": hb["network"] if hb is not None else None,
        "screen_on": (bool(hb["screen_on"]) if hb is not None and hb["screen_on"] is not None else None),
        "activity": activity,
        "state": state,
        "listening": listening,
        "app_category": _public_app_category(use["package"], use["app_name"]) if use is not None else None,
        "storage_percent": hb["storage_percent"] if hb is not None else None,
        "screen_usage_min": hb["screen_usage_min"] if hb is not None else None,
    }


@app.get("/api/v1/public/summary")
def public_summary() -> dict[str, Any]:
    """Curated, read-only summary for the public personal homepage."""
    phone_dev, pc_dev = _pick_phone_pc_devices()
    phone_id = int(phone_dev["id"]) if phone_dev is not None else 2
    loc = q1("SELECT * FROM locations WHERE device_id=? ORDER BY ts DESC LIMIT 1", (phone_id,))
    phone_state = _device_public_state(phone_dev, "phone")
    pc_state = _device_public_state(pc_dev, "pc")
    out: dict[str, Any] = {
        "province": None,
        "city": None,
        "approx_lat": None,
        "approx_lon": None,
        "radius_km": 20,
        "altitude": None,
        "location_updated_at": None,
        "phone_battery": phone_state["battery"],
        "phone_charging": phone_state["charging"],
        "phone_app": phone_state["app_category"],
        "pc_app": pc_state["app_category"],
        "phone_online": phone_state["online"],
        "pc_online": pc_state["online"],
        "phone_paused": phone_state["paused"],
        "phone_state": phone_state["state"],
        "phone_activity": phone_state["activity"],
        "phone_network": phone_state["network"],
        "phone_version": phone_state["client_version"],
        "phone_screen_on": phone_state["screen_on"],
        "phone_storage_percent": phone_state["storage_percent"],
        "phone_screen_usage_min": phone_state["screen_usage_min"],
        "phone_last_seen": phone_state["last_seen"],
        "listening": phone_state["listening"],
        "activity": phone_state["activity"],
        "devices": [phone_state, pc_state],
        "updated_at": now(),
    }
    if loc is not None:
        lat = float(loc["lat"])
        lon = float(loc["lon"])
        geo = _reverse_geo(lat, lon)
        out.update(
            {
                "province": geo["province"] or None,
                "city": geo["city"] or None,
                "approx_lat": round(lat, 1),
                "approx_lon": round(lon, 1),
                "altitude": loc["altitude"],
                "location_updated_at": loc["ts"],
            }
        )
    return out


@app.get("/api/v1/public/messages")
def public_messages(limit: int = Query(default=20, ge=1, le=50)) -> dict[str, Any]:
    rows = q(
        "SELECT id, name, content, created_at, reply, replied_at FROM messages WHERE approved = 1 ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    return {"messages": [dict(r) for r in rows]}


@app.get("/api/v1/public/qa")
def public_qa(limit: int = Query(default=20, ge=1, le=50)) -> dict[str, Any]:
    rows = q(
        "SELECT id, content, answer, answered_at FROM questions WHERE is_public = 1 AND answer IS NOT NULL AND trim(answer) != '' ORDER BY answered_at DESC, id DESC LIMIT ?",
        (limit,),
    )
    return {"items": [dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# Translation (Cloudflare Workers AI, cached in SQLite)
# ---------------------------------------------------------------------------


def _norm_lang(lang: str) -> str:
    code = str(lang or "").lower().strip().split("-")[0][:2]
    return code if code in SITE_LANGS else "zh"


def _is_en(lang: str) -> bool:
    return _norm_lang(lang) == "en"


def _is_translatable(lang: str) -> bool:
    return _norm_lang(lang) != "zh"


def _cf_ai_headers() -> dict[str, str] | None:
    if CF_AI_TOKEN:
        return {"Authorization": "Bearer " + CF_AI_TOKEN}
    if CF_API_KEY and CF_AUTH_EMAIL:
        return {"X-Auth-Email": CF_AUTH_EMAIL, "X-Auth-Key": CF_API_KEY}
    return None


def _ai_translate_call(text: str, lang: str = "en") -> str | None:
    headers = _cf_ai_headers()
    if not headers or not text.strip():
        return None
    lang_code = _norm_lang(lang)
    if lang_code == "zh":
        return text
    target_name = LANG_NAMES.get(lang_code, "English")
    model = CF_AI_MODEL
    if "m2m100" in model:
        m2m_map = {"en": "english", "fr": "french", "es": "spanish", "ru": "russian", "ar": "arabic"}
        payload = {"text": text, "source_lang": "chinese", "target_lang": m2m_map.get(lang_code, "english")}
    else:
        payload = {
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"You are a precise Chinese-to-{target_name} translator for a personal website. "
                        f"Translate the user's Chinese text into natural, fluent {target_name}. If the text contains no "
                        "Chinese characters (for example a name, handle, URL, label like GitHub or a short English "
                        "phrase), return it exactly unchanged. Preserve Markdown formatting, headings, lists, links, "
                        "inline code, placeholders and HTML tags exactly. Do not add explanations. Output only the "
                        "translated text."
                    ),
                },
                {"role": "user", "content": text},
            ],
            "max_tokens": 2048,
        }
    try:
        req = urllib.request.Request(
            f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/{model}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                **headers,
                "Content-Type": "application/json",
                "User-Agent": "home-monitor/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60, context=_public_ssl) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        result = data.get("result") or {}
        if isinstance(result, dict):
            if "m2m100" in model:
                out = result.get("translated_text")
            elif isinstance(result.get("choices"), list) and result["choices"]:
                msg = (result["choices"][0] or {}).get("message") or {}
                out = msg.get("content")
            else:
                out = result.get("response")
        else:
            out = result
        if not isinstance(out, str):
            return None
        out = out.strip()
        if not out:
            return None
        # Strip accidental outer code fences added by the model.
        if out.startswith("```") and out.endswith("```") and not text.strip().startswith("```"):
            lines = out.split("\n")
            if len(lines) >= 2:
                out = "\n".join(lines[1:-1]).strip()
        return out
    except Exception:
        return None


def _ai_translate_plain(text: str, limit: int = 1500, lang: str = "en") -> str:
    blocks = [b for b in re.split(r"\n\n+", text) if b.strip()]
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for b in blocks:
        if len(b) > limit:
            if cur:
                chunks.append("\n\n".join(cur)); cur = []; cur_len = 0
            lines = b.split("\n")
            small: list[str] = []
            small_len = 0
            for line in lines:
                if small and small_len + len(line) > limit:
                    chunks.append("\n".join(small)); small = []; small_len = 0
                small.append(line); small_len += len(line) + 1
            if small:
                chunks.append("\n".join(small))
            continue
        if cur and cur_len + len(b) > limit:
            chunks.append("\n\n".join(cur)); cur = []; cur_len = 0
        cur.append(b); cur_len += len(b) + 2
    if cur:
        chunks.append("\n\n".join(cur))
    out_parts = []
    for chunk in chunks:
        tr = _ai_translate_call(chunk, lang)
        out_parts.append(tr if tr else chunk)
    return "\n\n".join(out_parts)


def _ai_translate_full(text: str, lang: str = "en") -> str | None:
    if not _cf_ai_headers() or not text.strip():
        return None
    # Protect fenced code blocks from the translator.
    parts = re.split(r"(```[\s\S]*?```)", text)
    out = []
    for part in parts:
        if not part:
            continue
        if part.startswith("```"):
            out.append(part)
        else:
            out.append(_ai_translate_plain(part, lang=lang))
    result = "".join(out)
    return result if result.strip() else None


def _tr(entity_type: str, entity_id: int, field: str, text: str, lang: str) -> str:
    lang_code = _norm_lang(lang)
    if lang_code == "zh" or not isinstance(text, str) or not text.strip():
        return text
    if not re.search(r"[\u4e00-\u9fff]", text):
        return text
    h = hashlib.sha256(text.encode("utf-8")).hexdigest()
    row = q1(
        "SELECT source_hash, translated FROM translations WHERE entity_type=? AND entity_id=? AND field=? AND lang=?",
        (entity_type, entity_id, field, lang_code),
    )
    if row is not None and row["source_hash"] == h and row["translated"]:
        return row["translated"]
    translated = _ai_translate_full(text, lang_code)
    if translated:
        execute(
            "INSERT INTO translations(entity_type, entity_id, field, lang, source_hash, translated, provider, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(entity_type, entity_id, field, lang) DO UPDATE SET "
            "source_hash=excluded.source_hash, translated=excluded.translated, provider=excluded.provider, updated_at=excluded.updated_at",
            (entity_type, entity_id, field, lang_code, h, translated, "cf-" + CF_AI_MODEL, now()),
        )
        return translated
    return text


def _translate_card_dict(card: dict[str, Any], lang: str) -> dict[str, Any]:
    if not _is_translatable(lang):
        return card
    cid = int(card.get("id") or 0)
    out = dict(card)
    for key in ("title", "heading", "body", "eyebrow"):
        val = out.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = _tr("card", cid, key, val, lang)
    data = dict(out.get("data") or {}) if isinstance(out.get("data"), dict) else {}
    if isinstance(data.get("tags"), list):
        tags = []
        for i, t in enumerate(data["tags"]):
            tags.append(_tr("card", cid, f"data.tags.{i}", str(t), lang) if isinstance(t, str) else t)
        data["tags"] = tags
    if isinstance(data.get("items"), list):
        items = []
        for i, item in enumerate(data["items"]):
            if not isinstance(item, dict):
                items.append(item); continue
            it = dict(item)
            for k in ("label", "value", "hint"):
                if isinstance(it.get(k), str) and it[k].strip():
                    it[k] = _tr("card", cid, f"data.items.{i}.{k}", it[k], lang)
            items.append(it)
        data["items"] = items
    if isinstance(data.get("images"), list):
        images = []
        for i, img in enumerate(data["images"]):
            if not isinstance(img, dict):
                images.append(img); continue
            im = dict(img)
            if isinstance(im.get("label"), str) and im["label"].strip():
                im["label"] = _tr("card", cid, f"data.images.{i}.label", im["label"], lang)
            images.append(im)
        data["images"] = images
    out["data"] = data
    return out


def _translate_post_dict(post: dict[str, Any], lang: str, with_content: bool = True) -> dict[str, Any]:
    if not _is_translatable(lang):
        return post
    pid = int(post.get("id") or 0)
    out = dict(post)
    for key in ("title", "summary"):
        if isinstance(out.get(key), str) and out[key].strip():
            out[key] = _tr("post", pid, key, out[key], lang)
    if with_content and isinstance(out.get("content"), str) and out["content"].strip():
        out["content"] = _tr("post", pid, "content", out["content"], lang)
    return out


@app.get("/api/v1/public/site")
def public_site(lang: str = Query(default="zh")) -> dict[str, Any]:
    rows = q("SELECT * FROM site_cards WHERE visible = 1 ORDER BY sort_order, id")
    out = []
    for r in rows:
        try:
            data = json.loads(r["data_json"] or "{}")
        except Exception:
            data = {}
        card = {
            "id": r["id"],
            "title": r["title"],
            "type": r["type"],
            "eyebrow": r["eyebrow"],
            "heading": r["heading"],
            "body": r["body"],
            "data": data if isinstance(data, dict) else {},
            "sort_order": r["sort_order"],
        }
        out.append(_translate_card_dict(card, lang))
    return {"cards": out}


@app.post("/api/v1/public/messages")
def public_message_create(payload: MessageIn, request: Request) -> dict[str, Any]:
    content = payload.content.strip()
    name = payload.name.strip()[:30]
    if not content:
        raise HTTPException(400, "留言内容不能为空")
    if payload.website.strip():
        return {"ok": True, "id": 0, "created_at": now()}
    _verify_captcha(payload.captcha_token, payload.captcha_nonce, payload.turnstile_token, request)
    _check_rate("message", request)
    ts = now()
    mid = execute(
        "INSERT INTO messages(name, content, created_at) VALUES(?,?,?)",
        (name or "匿名", content, ts),
    )
    _notify_telegram_async(f"新留言（待审核） · {name or '匿名'}\n{content}\n\n管理：https://cxm.qzz.io/monitor/")
    _add_app_notification(
        "message", f"新留言 · {name or '匿名'}", content[:500],
        link="/monitor/#messages", ref_type="message", ref_id=mid,
    )
    return {"ok": True, "id": mid, "created_at": ts, "pending": True}


@app.post("/api/v1/public/questions")
def public_question_create(payload: QuestionIn, request: Request) -> dict[str, Any]:
    content = payload.content.strip()
    if not content:
        raise HTTPException(400, "问题不能为空")
    if payload.website.strip():
        return {"ok": True, "id": 0, "created_at": now()}
    _verify_captcha(payload.captcha_token, payload.captcha_nonce, payload.turnstile_token, request)
    _check_rate("question", request)
    ts = now()
    qid = execute("INSERT INTO questions(content, created_at) VALUES(?,?)", (content, ts))
    _notify_telegram_async(f"新匿名提问\n{content}\n\n管理：https://cxm.qzz.io/monitor/")
    _add_app_notification(
        "question", "新匿名提问", content[:500],
        link="/monitor/#messages", ref_type="question", ref_id=qid,
    )
    return {"ok": True, "id": qid, "created_at": ts}


def _comment_target_info(target_type: str, target_id: int) -> dict[str, Any] | None:
    if target_type == "photo":
        row = q1("SELECT id, title FROM photos WHERE id=?", (target_id,))
        if row is None:
            return None
        return {"type": "photo", "id": int(row["id"]), "title": row["title"] or "照片", "path": f"/photos/{int(row['id'])}"}
    if target_type == "post":
        row = q1("SELECT id, title, slug FROM posts WHERE id=? AND published=1", (target_id,))
        if row is None:
            return None
        return {"type": "post", "id": int(row["id"]), "title": row["title"] or "文章", "slug": row["slug"], "path": f"/posts/{row['slug']}"}
    return None


def _comment_dict(row: sqlite3.Row, with_meta: bool = False) -> dict[str, Any]:
    out = {
        "id": row["id"],
        "target_type": row["target_type"],
        "target_id": row["target_id"],
        "author": row["author"] or "匿名",
        "content": row["content"],
        "approved": bool(row["approved"]),
        "reply": row["reply"],
        "replied_at": row["replied_at"],
        "created_at": row["created_at"],
    }
    if with_meta:
        info = _comment_target_info(row["target_type"], int(row["target_id"])) or {}
        out["target_title"] = info.get("title") or ("文章已删除" if row["target_type"] == "post" else "照片已删除")
        out["target_path"] = info.get("path") or ""
    return out


@app.get("/api/v1/public/comments")
def public_comments(
    target_type: str = Query(default="post"),
    target_id: int = Query(..., ge=1),
    limit: int = Query(default=100, ge=1, le=300),
) -> dict[str, Any]:
    if target_type not in ("post", "photo"):
        raise HTTPException(400, "invalid target type")
    rows = q(
        "SELECT * FROM comments WHERE target_type=? AND target_id=? AND approved=1 ORDER BY id ASC LIMIT ?",
        (target_type, target_id, limit),
    )
    return {"comments": [_comment_dict(r) for r in rows], "total": len(rows)}


@app.post("/api/v1/public/comments")
def public_comment_create(payload: CommentIn, request: Request) -> dict[str, Any]:
    target_type = payload.target_type.strip().lower()
    content = payload.content.strip()
    if target_type not in ("post", "photo") or not payload.target_id:
        raise HTTPException(400, "评论目标无效")
    if not content:
        raise HTTPException(400, "评论内容不能为空")
    if payload.website.strip():
        return {"ok": True, "id": 0, "created_at": now(), "pending": False}
    _verify_captcha(payload.captcha_token, payload.captcha_nonce, payload.turnstile_token, request)
    _check_rate("comment", request, min_interval=5.0)
    target = _comment_target_info(target_type, int(payload.target_id))
    if target is None:
        raise HTTPException(404, "评论目标不存在或文章未公开")
    ts = now()
    author = payload.author.strip()[:30] or "匿名"
    ip_hash = hashlib.sha256(("home-monitor-comment|" + _client_ip(request)).encode("utf-8")).hexdigest()[:32]
    cid = execute(
        "INSERT INTO comments(target_type, target_id, author, content, approved, ip_hash, created_at) VALUES(?,?,?,?,1,?,?)",
        (target_type, int(payload.target_id), author, content, ip_hash, ts),
    )
    kind_label = "文章" if target_type == "post" else "照片"
    _notify_telegram_async(f"新评论 · {kind_label}「{target['title']}」 · {author}\n{content}\n\n管理：https://cxm.qzz.io/monitor/#comments")
    try:
        _add_app_notification(
            "comment", f"新评论 · {kind_label}「{target['title']}」", f"{author}：{content[:400]}",
            link="/monitor/#comments", ref_type="comment", ref_id=cid,
        )
    except Exception:
        pass
    row = q1("SELECT * FROM comments WHERE id=?", (cid,))
    assert row is not None
    return {"ok": True, "comment": _comment_dict(row)}


@app.get("/api/v1/admin/comments", dependencies=[Depends(require_admin)])
def admin_comments(limit: int = Query(default=200, ge=1, le=500)) -> dict[str, Any]:
    rows = q("SELECT * FROM comments ORDER BY id DESC LIMIT ?", (limit,))
    out = [_comment_dict(r, with_meta=True) for r in rows]
    return {"comments": out, "total": len(out)}


@app.put("/api/v1/admin/comments/{comment_id}/approve", dependencies=[Depends(require_admin)])
def admin_comment_approve(comment_id: int, payload: CommentApproveIn) -> dict[str, Any]:
    row = q1("SELECT id FROM comments WHERE id=?", (comment_id,))
    if row is None:
        raise HTTPException(404, "comment not found")
    execute("UPDATE comments SET approved=? WHERE id=?", (1 if payload.approved else 0, comment_id))
    return {"ok": True, "approved": bool(payload.approved)}


@app.put("/api/v1/admin/comments/{comment_id}/reply", dependencies=[Depends(require_admin)])
def admin_comment_reply(comment_id: int, payload: CommentReplyIn) -> dict[str, Any]:
    row = q1("SELECT id FROM comments WHERE id=?", (comment_id,))
    if row is None:
        raise HTTPException(404, "comment not found")
    reply = payload.reply.strip()
    execute("UPDATE comments SET reply=?, replied_at=? WHERE id=?", (reply or None, now() if reply else None, comment_id))
    return {"ok": True, "reply": reply or None}


@app.delete("/api/v1/admin/comments/{comment_id}", dependencies=[Depends(require_admin)])
def admin_comment_delete(comment_id: int) -> dict[str, Any]:
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM comments WHERE id=?", (comment_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


@app.get("/api/v1/admin/questions", dependencies=[Depends(require_admin)])
def admin_questions(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    rows = q("SELECT * FROM questions ORDER BY id DESC LIMIT ?", (limit,))
    return {"questions": [dict(r) for r in rows]}


@app.get("/api/v1/admin/messages", dependencies=[Depends(require_admin)])
def admin_messages(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    rows = q("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,))
    return {"messages": [dict(r) for r in rows]}


@app.put("/api/v1/admin/messages/{message_id}/reply", dependencies=[Depends(require_admin)])
def admin_message_reply(message_id: int, payload: MessageReplyIn) -> dict[str, Any]:
    reply = payload.reply.strip()
    row = q1("SELECT id FROM messages WHERE id=?", (message_id,))
    if row is None:
        raise HTTPException(404, "message not found")
    execute(
        "UPDATE messages SET reply=?, replied_at=? WHERE id=?",
        (reply or None, now() if reply else None, message_id),
    )
    return {"ok": True, "reply": reply or None}


@app.put("/api/v1/admin/messages/{message_id}/approve", dependencies=[Depends(require_admin)])
def admin_message_approve(message_id: int, payload: MessageApproveIn) -> dict[str, Any]:
    row = q1("SELECT id FROM messages WHERE id=?", (message_id,))
    if row is None:
        raise HTTPException(404, "message not found")
    execute("UPDATE messages SET approved=? WHERE id=?", (1 if payload.approved else 0, message_id))
    return {"ok": True, "approved": bool(payload.approved)}


@app.delete("/api/v1/admin/messages/{message_id}", dependencies=[Depends(require_admin)])
def admin_message_delete(message_id: int) -> dict[str, Any]:
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM messages WHERE id=?", (message_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


@app.put("/api/v1/admin/questions/{question_id}", dependencies=[Depends(require_admin)])
def admin_question_update(question_id: int, payload: QuestionUpdateIn) -> dict[str, Any]:
    answer = payload.answer.strip()
    row = q1("SELECT id FROM questions WHERE id=?", (question_id,))
    if row is None:
        raise HTTPException(404, "question not found")
    execute(
        "UPDATE questions SET answer=?, answered_at=?, is_public=? WHERE id=?",
        (answer or None, now() if answer else None, 1 if (answer and payload.is_public) else 0, question_id),
    )
    return {"ok": True, "answer": answer or None, "is_public": bool(answer and payload.is_public)}


@app.delete("/api/v1/admin/questions/{question_id}", dependencies=[Depends(require_admin)])
def admin_question_delete(question_id: int) -> dict[str, Any]:
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM questions WHERE id=?", (question_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


# ---------------------------------------------------------------------------
# Site cards management (console)
# ---------------------------------------------------------------------------

CARD_TYPES = {"intro", "text", "status", "profile", "ask", "guestbook", "qa", "posts", "gallery"}


def _card_dict(row: sqlite3.Row) -> dict[str, Any]:
    try:
        data = json.loads(row["data_json"] or "{}")
    except Exception:
        data = {}
    return {
        "id": row["id"],
        "title": row["title"],
        "type": row["type"],
        "eyebrow": row["eyebrow"],
        "heading": row["heading"],
        "body": row["body"],
        "data": data if isinstance(data, dict) else {},
        "sort_order": row["sort_order"],
        "visible": bool(row["visible"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@app.get("/api/v1/admin/cards", dependencies=[Depends(require_admin)])
def admin_cards() -> dict[str, Any]:
    rows = q("SELECT * FROM site_cards ORDER BY sort_order, id")
    return {"cards": [_card_dict(r) for r in rows]}


@app.post("/api/v1/admin/cards", dependencies=[Depends(require_admin)])
def admin_card_create(payload: CardIn) -> dict[str, Any]:
    if payload.type not in CARD_TYPES:
        raise HTTPException(400, "unknown card type")
    ts = now()
    cid = execute(
        "INSERT INTO site_cards(title, type, eyebrow, heading, body, data_json, sort_order, visible, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            payload.title.strip(),
            payload.type,
            payload.eyebrow.strip(),
            payload.heading.strip(),
            payload.body.strip(),
            json.dumps(payload.data, ensure_ascii=False),
            payload.sort_order,
            1 if payload.visible else 0,
            ts,
            ts,
        ),
    )
    row = q1("SELECT * FROM site_cards WHERE id=?", (cid,))
    assert row is not None
    return {"ok": True, "card": _card_dict(row)}


@app.put("/api/v1/admin/cards/{card_id}", dependencies=[Depends(require_admin)])
def admin_card_update(card_id: int, payload: CardIn) -> dict[str, Any]:
    if payload.type not in CARD_TYPES:
        raise HTTPException(400, "unknown card type")
    row = q1("SELECT id FROM site_cards WHERE id=?", (card_id,))
    if row is None:
        raise HTTPException(404, "card not found")
    execute(
        "UPDATE site_cards SET title=?, type=?, eyebrow=?, heading=?, body=?, data_json=?, sort_order=?, visible=?, updated_at=? WHERE id=?",
        (
            payload.title.strip(),
            payload.type,
            payload.eyebrow.strip(),
            payload.heading.strip(),
            payload.body.strip(),
            json.dumps(payload.data, ensure_ascii=False),
            payload.sort_order,
            1 if payload.visible else 0,
            now(),
            card_id,
        ),
    )
    row2 = q1("SELECT * FROM site_cards WHERE id=?", (card_id,))
    assert row2 is not None
    return {"ok": True, "card": _card_dict(row2)}


@app.delete("/api/v1/admin/cards/{card_id}", dependencies=[Depends(require_admin)])
def admin_card_delete(card_id: int) -> dict[str, Any]:
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM site_cards WHERE id=?", (card_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


@app.post("/api/v1/admin/cleanup", dependencies=[Depends(require_admin)])
def admin_cleanup() -> dict[str, Any]:
    return {"ok": True, "deleted": cleanup_old_data()}


# ---------------------------------------------------------------------------
# Blog posts / photos / comments config
# ---------------------------------------------------------------------------

import re as _re


def _slugify(title: str) -> str:
    base = _re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff_-]+", "-", title.strip()).strip("-")[:60]
    return base or ("post-" + str(int(now())))


def _unique_slug(conn: sqlite3.Connection, slug: str, exclude_id: int | None = None) -> str:
    candidate = slug
    i = 2
    while True:
        row = conn.execute("SELECT id FROM posts WHERE slug=?", (candidate,)).fetchone()
        if row is None or (exclude_id is not None and row[0] == exclude_id):
            return candidate
        candidate = f"{slug}-{i}"
        i += 1


def _post_dict(row: sqlite3.Row, with_content: bool = True) -> dict[str, Any]:
    keys = row.keys()
    out = {
        "id": row["id"],
        "title": row["title"],
        "slug": row["slug"],
        "summary": row["summary"],
        "published": bool(row["published"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "published_at": row["published_at"],
        "source": (row["source"] if "source" in keys else "console") or "console",
        "device_id": row["device_id"] if "device_id" in keys else None,
        "client_uid": (row["client_uid"] if "client_uid" in keys else "") or "",
    }
    if with_content:
        out["content"] = row["content"]
    return out


@app.get("/api/v1/public/posts")
def public_posts(limit: int = Query(default=50, ge=1, le=200), lang: str = Query(default="zh")) -> dict[str, Any]:
    rows = q(
        "SELECT * FROM posts WHERE published=1 ORDER BY COALESCE(published_at, created_at) DESC, id DESC LIMIT ?",
        (limit,),
    )
    return {"posts": [_translate_post_dict(_post_dict(r, with_content=False), lang, False) for r in rows]}


@app.get("/api/v1/public/posts/{slug}")
def public_post(slug: str, lang: str = Query(default="zh")) -> dict[str, Any]:
    row = q1("SELECT * FROM posts WHERE published=1 AND slug=?", (slug,))
    if row is None:
        raise HTTPException(404, "post not found")
    orig = _post_dict(row)
    out = _translate_post_dict(orig, lang, True)
    if _is_translatable(lang):
        changed = any(out.get(k) != orig.get(k) for k in ("title", "summary", "content"))
        if changed:
            out["translated"] = True
            out["original_title"] = orig["title"]
            out["original_summary"] = orig["summary"]
            out["original_content"] = orig["content"]
            out["translation_provider"] = "Cloudflare Workers AI"
    return {"post": out}


@app.get("/api/v1/admin/posts", dependencies=[Depends(require_admin)])
def admin_posts() -> dict[str, Any]:
    rows = q("SELECT * FROM posts ORDER BY COALESCE(published_at, created_at) DESC, id DESC")
    return {"posts": [_post_dict(r) for r in rows]}


@app.post("/api/v1/admin/posts", dependencies=[Depends(require_admin)])
def admin_post_create(payload: PostIn) -> dict[str, Any]:
    ts = now()
    with _db_lock:
        conn = db()
        slug = _unique_slug(conn, payload.slug.strip() or _slugify(payload.title))
        cur = conn.execute(
            "INSERT INTO posts(title, slug, summary, content, published, created_at, updated_at, published_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                payload.title.strip(), slug, payload.summary.strip(), payload.content,
                1 if payload.published else 0, ts, ts, ts if payload.published else None,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM posts WHERE id=?", (cur.lastrowid,)).fetchone()
    return {"ok": True, "post": _post_dict(row)}


@app.put("/api/v1/admin/posts/{post_id}", dependencies=[Depends(require_admin)])
def admin_post_update(post_id: int, payload: PostIn) -> dict[str, Any]:
    old = q1("SELECT * FROM posts WHERE id=?", (post_id,))
    if old is None:
        raise HTTPException(404, "post not found")
    ts = now()
    with _db_lock:
        conn = db()
        slug = payload.slug.strip() or old["slug"] or _slugify(payload.title)
        slug = _unique_slug(conn, slug, exclude_id=post_id)
        published_at = old["published_at"]
        if payload.published and published_at is None:
            published_at = ts
        conn.execute(
            "UPDATE posts SET title=?, slug=?, summary=?, content=?, published=?, updated_at=?, published_at=? WHERE id=?",
            (
                payload.title.strip(), slug, payload.summary.strip(), payload.content,
                1 if payload.published else 0, ts, published_at, post_id,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    return {"ok": True, "post": _post_dict(row)}


@app.delete("/api/v1/admin/posts/{post_id}", dependencies=[Depends(require_admin)])
def admin_post_delete(post_id: int) -> dict[str, Any]:
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM posts WHERE id=?", (post_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


@app.post("/api/v1/admin/posts/{post_id}/publish", dependencies=[Depends(require_admin)])
def admin_post_publish(post_id: int) -> dict[str, Any]:
    old = q1("SELECT * FROM posts WHERE id=?", (post_id,))
    if old is None:
        raise HTTPException(404, "post not found")
    ts = now()
    published_at = old["published_at"] or ts
    execute("UPDATE posts SET published=1, published_at=?, updated_at=? WHERE id=?", (published_at, ts, post_id))
    row = q1("SELECT * FROM posts WHERE id=?", (post_id,))
    assert row is not None
    return {"ok": True, "post": _post_dict(row)}


# ---- owner App drafts (articles only; no short-moment cards) ----


def _draft_title(title: str, content: str) -> str:
    t = title.strip()
    if t:
        return t[:120]
    first = next((ln.strip() for ln in content.splitlines() if ln.strip()), "")
    return (first[:40] if first else "未命名草稿")


@app.get("/api/v1/owner/drafts")
def owner_drafts(device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    rows = q("SELECT * FROM posts WHERE published=0 ORDER BY updated_at DESC, id DESC")
    return {"drafts": [_post_dict(r) for r in rows]}


@app.post("/api/v1/owner/drafts")
def owner_draft_create(payload: DraftIn, device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    client_uid = payload.client_uid.strip()
    if client_uid:
        existing = q1(
            "SELECT * FROM posts WHERE device_id=? AND client_uid=? AND published=0",
            (device["id"], client_uid),
        )
        if existing is not None:
            return {"ok": True, "post": _post_dict(existing), "duplicate": True}
    ts = now()
    with _db_lock:
        conn = db()
        slug = _unique_slug(conn, payload.slug.strip() or _slugify(_draft_title(payload.title, payload.content)))
        cur = conn.execute(
            "INSERT INTO posts(title, slug, summary, content, published, created_at, updated_at, published_at, source, client_uid, device_id) "
            "VALUES(?,?,?,?,0,?,?,NULL,?,?,?)",
            (
                _draft_title(payload.title, payload.content), slug, payload.summary.strip(), payload.content,
                ts, ts, "android" if (device["platform"] or "android") == "android" else (device["platform"] or "android"),
                client_uid, device["id"],
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM posts WHERE id=?", (cur.lastrowid,)).fetchone()
    return {"ok": True, "post": _post_dict(row)}


@app.put("/api/v1/owner/drafts/{post_id}")
def owner_draft_update(post_id: int, payload: DraftIn, device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    old = q1("SELECT * FROM posts WHERE id=?", (post_id,))
    if old is None:
        raise HTTPException(404, "draft not found")
    if old["published"]:
        raise HTTPException(400, "已发布文章请在网页控制台编辑")
    ts = now()
    with _db_lock:
        conn = db()
        slug = payload.slug.strip() or old["slug"] or _slugify(_draft_title(payload.title, payload.content))
        slug = _unique_slug(conn, slug, exclude_id=post_id)
        conn.execute(
            "UPDATE posts SET title=?, slug=?, summary=?, content=?, updated_at=? WHERE id=?",
            (_draft_title(payload.title, payload.content), slug, payload.summary.strip(), payload.content, ts, post_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    return {"ok": True, "post": _post_dict(row)}


@app.delete("/api/v1/owner/drafts/{post_id}")
def owner_draft_delete(post_id: int, device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    old = q1("SELECT * FROM posts WHERE id=?", (post_id,))
    if old is None:
        raise HTTPException(404, "draft not found")
    if old["published"]:
        raise HTTPException(400, "不能删除已发布文章")
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM posts WHERE id=? AND published=0", (post_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


# ---- photos ----
PHOTO_DIR = DATA_DIR / "photos"
PHOTO_TYPES = {
    b"\xff\xd8\xff": ("jpg", "image/jpeg"),
    b"\x89PNG\r\n\x1a\n": ("png", "image/png"),
    b"RIFF": ("webp", "image/webp"),
}


def _photo_media_type(filename: str) -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(ext, "application/octet-stream")


@app.get("/api/v1/public/photos")
def public_photos(limit: int = Query(default=100, ge=1, le=300), lang: str = Query(default="zh")) -> dict[str, Any]:
    rows = q("SELECT id, title, description, album, created_at FROM photos ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        p = dict(r)
        if _is_translatable(lang):
            pid = int(p["id"])
            if p.get("title"):
                p["title"] = _tr("photo", pid, "title", p["title"], lang)
            if p.get("description"):
                p["description"] = _tr("photo", pid, "description", p["description"], lang)
        out.append(p)
    return {"photos": out}


@app.get("/api/v1/public/photos/{photo_id}/thumb")
def public_photo_thumb(photo_id: int) -> FileResponse:
    row = q1("SELECT * FROM photos WHERE id=?", (photo_id,))
    if row is None:
        raise HTTPException(404, "photo not found")
    rel = row["thumb_filename"] or row["filename"]
    path = (DATA_DIR / rel).resolve()
    root = DATA_DIR.resolve()
    if not str(path).startswith(str(root)) or not path.is_file():
        raise HTTPException(404, "file missing")
    return FileResponse(path, media_type=_photo_media_type(path.name), headers={"Cache-Control": "public, max-age=604800"})


@app.get("/api/v1/public/photos/{photo_id}/file")
def public_photo_file(photo_id: int) -> FileResponse:
    row = q1("SELECT * FROM photos WHERE id=?", (photo_id,))
    if row is None:
        raise HTTPException(404, "photo not found")
    path = (DATA_DIR / row["filename"]).resolve()
    root = DATA_DIR.resolve()
    if not str(path).startswith(str(root)) or not path.is_file():
        raise HTTPException(404, "file missing")
    return FileResponse(path, media_type=_photo_media_type(path.name), headers={"Cache-Control": "public, max-age=604800"})


@app.get("/api/v1/admin/photos", dependencies=[Depends(require_admin)])
def admin_photos() -> dict[str, Any]:
    rows = q("SELECT * FROM photos ORDER BY id DESC")
    return {"photos": [dict(r) for r in rows]}


def _decode_image(data: str) -> tuple[bytes, str]:
    raw = data.strip()
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[1] if "," in raw else raw
    bytes_ = base64.b64decode(raw, validate=False)
    if len(bytes_) > 10 * 1024 * 1024:
        raise HTTPException(413, "图片太大（最大 10MB）")
    if len(bytes_) < 4:
        raise HTTPException(400, "图片无效")
    ext = None
    for magic, (e, _m) in PHOTO_TYPES.items():
        if bytes_.startswith(magic):
            ext = e
            break
    if magic_webp := (bytes_[:4] == b"RIFF" and bytes_[8:12] == b"WEBP"):
        ext = "webp"
    if ext is None:
        raise HTTPException(400, "仅支持 JPEG / PNG / WebP 图片")
    return bytes_, ext


def _create_photo(payload: PhotoIn, source: str = "console", device_id: int | None = None) -> dict[str, Any]:
    bytes_, ext = _decode_image(payload.image_base64)
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    ts = now()
    filename = f"photos/{int(ts * 1000)}_{secrets.token_hex(3)}.{ext}"
    (DATA_DIR / filename).write_bytes(bytes_)
    thumb_filename = ""
    if payload.thumb_base64.strip():
        tbytes, text = _decode_image(payload.thumb_base64)
        thumb_filename = f"photos/thumb_{int(ts * 1000)}_{secrets.token_hex(3)}.{text}"
        (DATA_DIR / thumb_filename).write_bytes(tbytes)
    pid = execute(
        "INSERT INTO photos(title, description, album, filename, thumb_filename, created_at, source, device_id) VALUES(?,?,?,?,?,?,?,?)",
        (payload.title.strip(), payload.description.strip(), payload.album.strip(), filename, thumb_filename, ts, source, device_id),
    )
    row = q1("SELECT * FROM photos WHERE id=?", (pid,))
    return dict(row)


@app.post("/api/v1/admin/photos", dependencies=[Depends(require_admin)])
def admin_photo_create(payload: PhotoIn) -> dict[str, Any]:
    return {"ok": True, "photo": _create_photo(payload, "console")}


@app.post("/api/v1/owner/photos")
def owner_photo_create(payload: PhotoIn, device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    platform = (device["platform"] or "android")[:20] or "android"
    return {"ok": True, "photo": _create_photo(payload, platform, int(device["id"]))}


@app.put("/api/v1/admin/photos/{photo_id}", dependencies=[Depends(require_admin)])
def admin_photo_update(photo_id: int, payload: PhotoMetaIn) -> dict[str, Any]:
    row = q1("SELECT id FROM photos WHERE id=?", (photo_id,))
    if row is None:
        raise HTTPException(404, "photo not found")
    execute(
        "UPDATE photos SET title=?, description=?, album=? WHERE id=?",
        (payload.title.strip(), payload.description.strip(), payload.album.strip(), photo_id),
    )
    return {"ok": True}


@app.delete("/api/v1/admin/photos/{photo_id}", dependencies=[Depends(require_admin)])
def admin_photo_delete(photo_id: int) -> dict[str, Any]:
    row = q1("SELECT * FROM photos WHERE id=?", (photo_id,))
    if row is None:
        raise HTTPException(404, "photo not found")
    root = DATA_DIR.resolve()
    for rel in (row["filename"], row["thumb_filename"] or ""):
        if not rel:
            continue
        path = (DATA_DIR / rel).resolve()
        if str(path).startswith(str(root)) and path.is_file():
            try:
                path.unlink()
            except OSError:
                pass
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM photos WHERE id=?", (photo_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


# ---- site config ----
DEFAULT_THEME: dict[str, Any] = {
    "preset": "default",
    "accent": "#5b7fd6",
    "accent_deep": "#3f5fa8",
    "pink": "#e88ab5",
    "blue": "#7fb2ec",
    "bg": "#faf7fb",
    "bg_dark": "#0d1019",
    "card_radius": 26,
    "bg_style": "gradient",
}


def _sanitize_theme(theme: Any) -> dict[str, Any]:
    out = dict(DEFAULT_THEME)
    if isinstance(theme, dict):
        color_re = re.compile(r"^#[0-9a-fA-F]{6}$")
        for k in ("accent", "accent_deep", "pink", "blue", "bg", "bg_dark"):
            v = theme.get(k)
            if isinstance(v, str):
                v = v.strip()
                if color_re.match(v):
                    out[k] = v.lower()
        preset = str(theme.get("preset") or "").strip()[:30]
        if preset:
            out["preset"] = preset
        try:
            out["card_radius"] = max(8, min(40, int(theme.get("card_radius", out["card_radius"]))))
        except Exception:
            pass
        style = str(theme.get("bg_style") or "").strip()
        if style in ("gradient", "plain", "mesh"):
            out["bg_style"] = style
    return out


DEFAULT_SITE_CONFIG: dict[str, Any] = {
    "name": "My Site",
    "tagline": "个人站点",
    "tagline_en": "Personal site",
    "tagline_fr": "",
    "tagline_es": "",
    "tagline_ru": "",
    "tagline_ar": "",
    "description": "",
    "description_en": "",
    "description_fr": "",
    "description_es": "",
    "description_ru": "",
    "description_ar": "",
    "footer": "",
    "footer_en": "",
    "footer_fr": "",
    "footer_es": "",
    "footer_ru": "",
    "footer_ar": "",
    "cf_beacon_token": "",
    "giscus_repo": "",
    "giscus_repo_id": "",
    "giscus_category": "General",
    "turnstile_site_key": "",
    "theme": dict(DEFAULT_THEME),
}


def _get_site_config() -> dict[str, Any]:
    row = q1("SELECT value FROM site_settings WHERE key='site_config'")
    if row is not None:
        try:
            data = json.loads(row["value"])
            if isinstance(data, dict):
                out = dict(DEFAULT_SITE_CONFIG)
                out.update(data)
                out["theme"] = _sanitize_theme(out.get("theme"))
                return out
        except Exception:
            pass
    return dict(DEFAULT_SITE_CONFIG)


@app.get("/api/v1/public/site-config")
def public_site_config() -> dict[str, Any]:
    return _get_site_config()


@app.get("/api/v1/admin/site-config", dependencies=[Depends(require_admin)])
def admin_site_config_get() -> dict[str, Any]:
    return _get_site_config()


@app.put("/api/v1/admin/site-config", dependencies=[Depends(require_admin)])
def admin_site_config_put(payload: SiteConfigIn) -> dict[str, Any]:
    data = payload.model_dump()
    for key in data:
        if isinstance(data[key], str):
            data[key] = data[key].strip()
    if not data.get("giscus_category"):
        data["giscus_category"] = "General"
    data["theme"] = _sanitize_theme(data.get("theme"))
    with _db_lock:
        conn = db()
        conn.execute(
            "INSERT INTO site_settings(key, value) VALUES('site_config', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(data, ensure_ascii=False),),
        )
        conn.commit()
    with _giscus_lock:
        _giscus_cache["data"] = None
        _giscus_cache["ts"] = 0
    return {"ok": True, "config": data}


# ---- human verification (free: Cloudflare Turnstile optional, built-in PoW fallback) ----


def _captcha_mode() -> tuple[str, str]:
    cfg = _get_site_config()
    site_key = (cfg.get("turnstile_site_key") or "").strip()
    if site_key and TURNSTILE_SECRET_KEY:
        return "turnstile", site_key
    return "pow", ""


def _captcha_hmac(raw: str) -> str:
    key = hashlib.sha256(("home-monitor-captcha|" + (ADMIN_TOKEN or "local")).encode()).hexdigest()
    return hmac.new(key.encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]


@app.get("/api/v1/public/captcha/config")
def public_captcha_config() -> dict[str, Any]:
    mode, site_key = _captcha_mode()
    if not CAPTCHA_REQUIRED:
        return {"provider": "none", "required": False}
    if mode == "turnstile":
        return {"provider": "turnstile", "site_key": site_key, "required": True}
    ts = int(now())
    rand = secrets.token_urlsafe(12)
    raw = f"{ts}.{rand}"
    challenge = f"{raw}.{_captcha_hmac(raw)}"
    return {"provider": "pow", "difficulty": CAPTCHA_POW_DIFFICULTY, "challenge": challenge, "expires_in": 600, "required": True}


def _verify_captcha(token: str, nonce: str, turnstile_token: str, request: Request) -> None:
    if not CAPTCHA_REQUIRED:
        return
    mode, _site_key = _captcha_mode()
    if mode == "turnstile":
        if not turnstile_token.strip():
            raise HTTPException(400, "请完成人机验证")
        try:
            data = urlencode({
                "secret": TURNSTILE_SECRET_KEY,
                "response": turnstile_token.strip(),
                "remoteip": _client_ip(request),
            }).encode()
            req = urllib.request.Request(
                "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                data=data,
                headers={"User-Agent": "home-monitor/1.0"},
            )
            with urllib.request.urlopen(req, timeout=10, context=_public_ssl) as resp:
                res = json.loads(resp.read().decode("utf-8", errors="replace"))
            if not res.get("success"):
                raise HTTPException(400, "人机验证失败，请重试")
            return
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(400, "人机验证服务暂时不可用，请稍后再试")
    token = ticket = (token or "").strip()
    nonce = (nonce or "").strip()
    if not ticket or not nonce or len(nonce) > 64:
        raise HTTPException(400, "请完成人机验证")
    parts = ticket.split(".")
    if len(parts) != 3:
        raise HTTPException(400, "人机验证无效，请刷新页面重试")
    try:
        ts = int(parts[0])
        if abs(now() - ts) > 900:
            raise HTTPException(400, "人机验证已过期，请刷新页面重试")
        if not hmac.compare_digest(parts[2], _captcha_hmac(parts[0] + "." + parts[1])):
            raise HTTPException(400, "人机验证无效，请刷新页面重试")
        digest = hashlib.sha256(f"{ticket}:{nonce}".encode()).hexdigest()
        if not digest.startswith("0" * max(1, CAPTCHA_POW_DIFFICULTY)):
            raise HTTPException(400, "人机验证未通过，请重试")
        with _db_lock:
            conn = db()
            try:
                conn.execute("INSERT INTO used_challenges(token, used_at) VALUES(?,?)", (ticket, now()))
                conn.commit()
            except sqlite3.IntegrityError:
                raise HTTPException(400, "人机验证已使用，请刷新页面重试")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "人机验证失败，请刷新页面重试")


# ---- giscus comments config ----
@app.get("/api/v1/public/comments-config")
def public_comments_config() -> dict[str, Any]:
    site_cfg = _get_site_config()
    repo = (site_cfg.get("giscus_repo") or GISCUS_REPO).strip()
    repo_id = (site_cfg.get("giscus_repo_id") or "").strip()
    category_name = (site_cfg.get("giscus_category") or GISCUS_CATEGORY or "General").strip()
    if repo and not repo_id:
        if repo == GISCUS_REPO and GISCUS_REPO_ID:
            repo_id = GISCUS_REPO_ID
        else:
            try:
                gh = urllib.request.Request(
                    "https://api.github.com/repos/" + repo,
                    headers={"User-Agent": "home-monitor/1.0", "Accept": "application/vnd.github+json"},
                )
                with urllib.request.urlopen(gh, timeout=8, context=_public_ssl) as r:
                    repo_id = str(json.loads(r.read().decode("utf-8", errors="replace")).get("node_id") or "")
            except Exception:
                repo_id = ""
    cache_key = f"{repo}|{repo_id}|{category_name}"
    with _giscus_lock:
        cached = _giscus_cache.get("data")
        if cached is not None and _giscus_cache.get("key") == cache_key and now() - float(_giscus_cache.get("ts", 0)) < 3600:
            return cached
    result: dict[str, Any] = {
        "provider": "giscus",
        "repo": repo,
        "repo_id": repo_id,
        "category": None,
        "category_id": None,
        "ready": False,
    }
    try:
        if repo:
            url = "https://giscus.app/api/discussions/categories?repo=" + quote(repo, safe="")
            req = urllib.request.Request(url, headers={"User-Agent": "home-monitor/1.0"})
            with urllib.request.urlopen(req, timeout=8, context=_public_ssl) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            cats = data if isinstance(data, list) else (data.get("categories") if isinstance(data, dict) else None)
            if isinstance(cats, list) and cats:
                cat = next((c for c in cats if str(c.get("name", "")).lower() == category_name.lower()), cats[0])
                cid = cat.get("id")
                if cid and repo_id:
                    result.update(
                        {
                            "category": cat.get("name") or category_name,
                            "category_id": str(cid),
                            "ready": True,
                        }
                    )
    except Exception:
        pass
    if result.get("ready"):
        with _giscus_lock:
            _giscus_cache["ts"] = now()
            _giscus_cache["key"] = cache_key
            _giscus_cache["data"] = result
    return result


DEFAULT_RAIL: dict[str, Any] = {
    "name": "MCdianhei",
    "subtitle": "PERSONAL SITE",
    "bio": "这里记录一些服务器、网络和日常折腾中的技巧与经验。",
    "posts_title": "最近文章",
    "links": [
        {"label": "GitHub", "value": "MCdianhei", "url": "https://github.com/MCdianhei"},
        {"label": "Telegram", "value": "@MCdianhei", "url": "https://t.me/MCdianhei"},
        {"label": "Bilibili", "value": "MCdianhei", "url": "https://space.bilibili.com/1017760896"},
        {"label": "Email", "value": "mcdianhei@qq.com", "url": "mailto:mcdianhei@qq.com"},
    ],
}


def _get_rail() -> dict[str, Any]:
    row = q1("SELECT value FROM site_settings WHERE key='rail'")
    if row is not None:
        try:
            data = json.loads(row["value"])
            if isinstance(data, dict):
                out = dict(DEFAULT_RAIL)
                out.update(data)
                if not isinstance(out.get("links"), list):
                    out["links"] = []
                return out
        except Exception:
            pass
    return dict(DEFAULT_RAIL)


@app.get("/api/v1/public/rail")
def public_rail(lang: str = Query(default="zh")) -> dict[str, Any]:
    rail = _get_rail()
    if not _is_translatable(lang):
        return rail
    out = dict(rail)
    for key in ("subtitle", "bio", "posts_title"):
        if isinstance(out.get(key), str) and out[key].strip():
            out[key] = _tr("rail", 0, key, out[key], lang)
    links = []
    for i, l in enumerate(out.get("links") or []):
        if not isinstance(l, dict):
            links.append(l); continue
        item = dict(l)
        for k in ("label", "value"):
            if isinstance(item.get(k), str) and item[k].strip():
                item[k] = _tr("rail", 0, f"links.{i}.{k}", item[k], lang)
        links.append(item)
    out["links"] = links
    return out


@app.get("/api/v1/admin/rail", dependencies=[Depends(require_admin)])
def admin_rail_get() -> dict[str, Any]:
    return _get_rail()


@app.put("/api/v1/admin/rail", dependencies=[Depends(require_admin)])
def admin_rail_put(payload: RailIn) -> dict[str, Any]:
    data = {
        "name": payload.name.strip(),
        "subtitle": payload.subtitle.strip(),
        "bio": payload.bio.strip(),
        "posts_title": payload.posts_title.strip() or "最近文章",
        "links": [
            {"label": l.label.strip(), "value": l.value.strip(), "url": l.url.strip()}
            for l in payload.links
            if l.label.strip() or l.value.strip() or l.url.strip()
        ],
    }
    with _db_lock:
        conn = db()
        conn.execute(
            "INSERT INTO site_settings(key, value) VALUES('rail', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(data, ensure_ascii=False),),
        )
        conn.commit()
    return {"ok": True, "rail": data}


# ---------------------------------------------------------------------------
# Public likes / visits / server status
# ---------------------------------------------------------------------------


@app.get("/api/v1/public/likes")
def public_likes() -> dict[str, Any]:
    row = q1("SELECT COUNT(*) AS c FROM likes")
    return {"total": int(row["c"]) if row else 0}


@app.post("/api/v1/public/likes")
def public_like_create(request: Request) -> dict[str, Any]:
    ip = _client_ip(request)
    ip_hash = hashlib.sha256(("home-monitor-like|" + ip).encode("utf-8")).hexdigest()[:32]
    day = time.strftime("%Y-%m-%d", time.localtime())
    row = q1("SELECT COUNT(*) AS c FROM likes WHERE ip_hash=? AND day=?", (ip_hash, day))
    used = int(row["c"]) if row else 0
    if used >= 20:
        raise HTTPException(429, "今天的点赞次数已用完，明天再来吧")
    execute("INSERT INTO likes(ip_hash, day, created_at) VALUES(?,?,?)", (ip_hash, day, now()))
    total = q1("SELECT COUNT(*) AS c FROM likes")
    total_likes = int(total["c"]) if total else 0
    try:
        _add_app_notification(
            "like", "收到新的点赞", f"今天共收到 {{count}} 个赞（累计 {total_likes}）",
            link="/monitor/", ref_type="likes", dedup_key=f"likes:{day}",
            aggregate=True, push_interval_sec=1800,
        )
    except Exception:
        pass
    return {"ok": True, "total": total_likes, "liked_today": used + 1, "remaining": 19 - used}


@app.get("/api/v1/public/visits")
def public_visits(days: int = Query(default=7, ge=1, le=31)) -> dict[str, Any]:
    if not CF_API_TOKEN:
        return {"ready": False, "days": days, "points": [], "total_visits": 0, "total_pageviews": 0}
    with _visits_lock:
        cached = _visits_cache.get("data")
        if cached is not None and _visits_cache.get("days") == days and now() - float(_visits_cache.get("ts", 0)) < 600:
            return cached
    query = """query($accountTag:String!,$siteTag:String!,$since:Time!,$until:Time!){
      viewer { accounts(filter:{accountTag:$accountTag}) {
        rumPageloadEventsAdaptiveGroups(limit:100, filter:{siteTag:$siteTag, datetime_geq:$since, datetime_leq:$until}) {
          count
          sum { visits }
          dimensions { date }
        }
      }}
    }"""
    end_ts = now()
    payload = {
        "query": query,
        "variables": {
            "accountTag": CF_ACCOUNT_ID,
            "siteTag": CF_SITE_TAG,
            "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(end_ts - (days - 1) * 86400)),
            "until": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(end_ts)),
        },
    }
    result: dict[str, Any] = {"ready": False, "days": days, "points": [], "total_visits": 0, "total_pageviews": 0}
    try:
        req = urllib.request.Request(
            "https://api.cloudflare.com/client/v4/graphql",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + CF_API_TOKEN,
                "Content-Type": "application/json",
                "User-Agent": "home-monitor/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15, context=_public_ssl) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        groups = (((data.get("data") or {}).get("viewer") or {}).get("accounts") or [{}])[0].get("rumPageloadEventsAdaptiveGroups") or []
        by_date: dict[str, dict[str, int]] = {}
        for g in groups:
            d = str((g.get("dimensions") or {}).get("date") or "")
            if not d:
                continue
            by_date[d] = {
                "pageviews": int(g.get("count") or 0),
                "visits": int(((g.get("sum") or {}).get("visits")) or 0),
            }
        points = []
        end_date = time.gmtime(end_ts)
        for i in range(days - 1, -1, -1):
            d = time.strftime("%Y-%m-%d", time.gmtime(end_ts - i * 86400))
            rec = by_date.get(d, {"pageviews": 0, "visits": 0})
            points.append({"date": d, "visits": rec["visits"], "pageviews": rec["pageviews"]})
        result = {
            "ready": True,
            "days": days,
            "points": points,
            "total_visits": sum(p["visits"] for p in points),
            "total_pageviews": sum(p["pageviews"] for p in points),
        }
        with _visits_lock:
            _visits_cache.update({"ts": now(), "days": days, "data": result})
    except Exception:
        pass
    return result


@app.get("/api/v1/public/server-status")
def public_server_status() -> dict[str, Any]:
    with _server_lock:
        if _server_cache.get("data") is not None and now() - float(_server_cache.get("ts", 0)) < 5:
            return _server_cache["data"]
    result: dict[str, Any] = {
        "uptime_sec": None,
        "load1": None,
        "load5": None,
        "load15": None,
        "cpu_temp_c": None,
        "cores": os.cpu_count(),
        "mem_total_mb": None,
        "mem_used_mb": None,
        "mem_percent": None,
        "disk_total_gb": None,
        "disk_used_gb": None,
        "disk_percent": None,
    }
    try:
        with open("/proc/uptime", "r") as f:
            result["uptime_sec"] = int(float(f.read().split()[0]))
    except Exception:
        pass
    try:
        with open("/proc/loadavg", "r") as f:
            parts = f.read().split()
            result["load1"], result["load5"], result["load15"] = float(parts[0]), float(parts[1]), float(parts[2])
    except Exception:
        pass
    try:
        import glob as _glob
        for path in sorted(_glob.glob("/sys/class/thermal/thermal_zone*/temp")):
            try:
                raw = int(open(path).read().strip())
                temp = raw / 1000.0 if raw > 1000 else float(raw)
                if -20 < temp < 150:
                    result["cpu_temp_c"] = round(temp, 1)
                    break
            except Exception:
                continue
    except Exception:
        pass
    try:
        mem: dict[str, int] = {}
        with open("/proc/meminfo", "r") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0].rstrip(":") in ("MemTotal", "MemAvailable"):
                    mem[parts[0].rstrip(":")] = int(parts[1])
        if "MemTotal" in mem and "MemAvailable" in mem:
            total = mem["MemTotal"]
            used = max(0, total - mem["MemAvailable"])
            result["mem_total_mb"] = round(total / 1024, 1)
            result["mem_used_mb"] = round(used / 1024, 1)
            result["mem_percent"] = round(used * 100.0 / total, 1) if total else None
    except Exception:
        pass
    try:
        st = os.statvfs("/")
        total_b = st.f_blocks * st.f_frsize
        free_b = st.f_bfree * st.f_frsize
        used_b = total_b - free_b
        result["disk_total_gb"] = round(total_b / (1024 ** 3), 1)
        result["disk_used_gb"] = round(used_b / (1024 ** 3), 1)
        result["disk_percent"] = round(used_b * 100.0 / total_b, 1) if total_b else None
    except Exception:
        pass
    with _server_lock:
        _server_cache.update({"ts": now(), "data": result})
    return result


# ---------------------------------------------------------------------------
# Unified notification center (admin + owner App)
# ---------------------------------------------------------------------------


def _comments_source() -> dict[str, Any]:
    if GISCUS_WEBHOOK_SECRET:
        src = "webhook"
    elif GITHUB_TOKEN:
        src = "polling"
    else:
        src = "none"
    return {
        "source": src,
        "webhook_configured": bool(GISCUS_WEBHOOK_SECRET),
        "polling_configured": bool(GITHUB_TOKEN),
        "note": "评论通知支持 GitHub Webhook（需配置 MONITOR_GISCUS_WEBHOOK_SECRET 并在仓库设置 Webhook）"
                "或 GitHub API 轮询（配置 MONITOR_GITHUB_TOKEN）；未配置时仍接收留言、提问、点赞和设备通知。",
    }


@app.get("/api/v1/admin/notifications", dependencies=[Depends(require_admin)])
def admin_notifications_list(
    limit: int = Query(default=50, ge=1, le=200),
    unread: bool = Query(default=False),
) -> dict[str, Any]:
    if unread:
        rows = q("SELECT * FROM app_notifications WHERE read_at IS NULL ORDER BY id DESC LIMIT ?", (limit,))
    else:
        rows = q("SELECT * FROM app_notifications ORDER BY id DESC LIMIT ?", (limit,))
    return {
        "notifications": [_notif_dict(r) for r in rows],
        "unread_count": _unread_notifications(),
        "comments": _comments_source(),
    }


@app.post("/api/v1/admin/notifications/read", dependencies=[Depends(require_admin)])
def admin_notifications_read(payload: NotificationReadIn) -> dict[str, Any]:
    ts = now()
    with _db_lock:
        conn = db()
        if payload.all:
            conn.execute("UPDATE app_notifications SET read_at = ? WHERE read_at IS NULL", (ts,))
        elif payload.ids:
            marks = ",".join("?" for _ in payload.ids)
            conn.execute(
                f"UPDATE app_notifications SET read_at = ? WHERE read_at IS NULL AND id IN ({marks})",
                (ts, *[int(i) for i in payload.ids]),
            )
        conn.commit()
    return {"ok": True, "unread_count": _unread_notifications()}


@app.delete("/api/v1/admin/notifications/{notif_id}", dependencies=[Depends(require_admin)])
def admin_notification_delete(notif_id: int) -> dict[str, Any]:
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM app_notifications WHERE id = ?", (notif_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


@app.delete("/api/v1/admin/notifications", dependencies=[Depends(require_admin)])
def admin_notifications_clear() -> dict[str, Any]:
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM app_notifications WHERE read_at IS NOT NULL")
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


@app.get("/api/v1/owner/notifications")
def owner_notifications_list(
    device: sqlite3.Row = Depends(get_owner_device),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    rows = q("SELECT * FROM app_notifications ORDER BY id DESC LIMIT ?", (limit,))
    return {
        "notifications": [_notif_dict(r) for r in rows],
        "unread_count": _unread_notifications(),
        "comments": _comments_source(),
    }


@app.post("/api/v1/owner/notifications/read")
def owner_notifications_read(payload: NotificationReadIn, device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    ts = now()
    with _db_lock:
        conn = db()
        if payload.all:
            conn.execute("UPDATE app_notifications SET read_at = ? WHERE read_at IS NULL", (ts,))
        elif payload.ids:
            marks = ",".join("?" for _ in payload.ids)
            conn.execute(
                f"UPDATE app_notifications SET read_at = ? WHERE read_at IS NULL AND id IN ({marks})",
                (ts, *[int(i) for i in payload.ids]),
            )
        conn.commit()
    return {"ok": True, "unread_count": _unread_notifications()}


# ---------------------------------------------------------------------------
# Giscus comment notifications (webhook + optional GitHub API polling)
# ---------------------------------------------------------------------------


@app.post("/api/v1/giscus/webhook")
async def giscus_webhook(request: Request) -> dict[str, Any]:
    if not GISCUS_WEBHOOK_SECRET:
        raise HTTPException(503, "giscus webhook secret not configured")
    body = await request.body()
    sig = request.headers.get("x-hub-signature-256", "")
    calc = "sha256=" + hmac.new(GISCUS_WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
    if not sig or not hmac.compare_digest(sig, calc):
        raise HTTPException(401, "invalid signature")
    event = request.headers.get("x-github-event", "")
    try:
        data = json.loads(body.decode("utf-8", errors="replace") or "{}")
    except Exception:
        raise HTTPException(400, "invalid json")
    action = str(data.get("action") or "")
    if action != "created":
        return {"ok": True, "ignored": True}
    if event == "discussion_comment":
        c = data.get("comment") or {}
        d = data.get("discussion") or {}
        key = f"giscus:comment:{c.get('id') or c.get('node_id') or ''}"
        author = str(((c.get("user") or {}).get("login")) or "GitHub 用户")
        text = str(c.get("body") or "")[:300]
        title = f"新评论 · {d.get('title') or '评论区'}"
        _add_app_notification(
            "comment", title,
            f"{author}：{text}",
            link=str(d.get("html_url") or "/monitor/#posts"),
            ref_type="comment", dedup_key=key,
        )
        _notify_telegram_async(f"{title}\n{author}：{text[:200]}")
    elif event == "discussion":
        d = data.get("discussion") or {}
        key = f"giscus:discussion:{d.get('id') or d.get('node_id') or ''}"
        author = str(((d.get("user") or {}).get("login")) or "GitHub 用户")
        text = str(d.get("body") or "")[:300]
        title = f"新评论串 · {d.get('title') or '讨论'}"
        _add_app_notification(
            "comment", title,
            f"{author}：{text}",
            link=str(d.get("html_url") or "/monitor/#posts"),
            ref_type="comment", dedup_key=key,
        )
    return {"ok": True}


def _giscus_repo_name() -> str:
    try:
        cfg = _get_site_config()
        repo = (cfg.get("giscus_repo") or GISCUS_REPO or "").strip()
    except Exception:
        repo = (GISCUS_REPO or "").strip()
    return repo


def _poll_giscus_once() -> int:
    """Optional GitHub GraphQL polling; needs MONITOR_GITHUB_TOKEN."""
    if not GITHUB_TOKEN:
        return 0
    repo = _giscus_repo_name()
    if "/" not in repo:
        return 0
    owner, name = repo.split("/", 1)
    query = (
        "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
        "discussions(last:10,orderBy:{field:UPDATED_AT,direction:DESC}){nodes{number title url "
        "comments(last:30){nodes{databaseId body author{login} createdAt}}}}}}"
    )
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": {"owner": owner, "name": name}}).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + GITHUB_TOKEN,
            "Content-Type": "application/json",
            "User-Agent": "home-monitor/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15, context=_public_ssl) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    nodes = ((((data.get("data") or {}).get("repository") or {}).get("discussions") or {}).get("nodes")) or []
    comments: list[dict[str, Any]] = []
    for d in nodes:
        for c in (((d.get("comments") or {}).get("nodes")) or []):
            if c.get("databaseId"):
                comments.append({**c, "discussion_title": d.get("title") or "", "discussion_url": d.get("url") or ""})
    comments.sort(key=lambda c: int(c["databaseId"]))
    if not comments:
        return 0
    last_row = q1("SELECT value FROM site_settings WHERE key='giscus_poll_last'")
    last_id = int(last_row["value"]) if last_row and str(last_row["value"]).isdigit() else 0
    max_id = max(int(c["databaseId"]) for c in comments)
    created = 0
    if last_id == 0:
        # First run: record baseline, do not flood with historical comments.
        with _db_lock:
            conn = db()
            conn.execute(
                "INSERT INTO site_settings(key, value) VALUES('giscus_poll_last', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(max_id),),
            )
            conn.commit()
        return 0
    for c in comments:
        cid = int(c["databaseId"])
        if cid <= last_id:
            continue
        author = str(((c.get("author") or {}).get("login")) or "GitHub 用户")
        body = str(c.get("body") or "")[:300]
        _add_app_notification(
            "comment", f"新评论 · {c.get('discussion_title') or '评论区'}",
            f"{author}：{body}",
            link=str(c.get("discussion_url") or "/monitor/#posts"),
            ref_type="comment", dedup_key=f"giscus:comment:{cid}",
        )
        created += 1
    with _db_lock:
        conn = db()
        conn.execute(
            "INSERT INTO site_settings(key, value) VALUES('giscus_poll_last', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(max_id),),
        )
        conn.commit()
    if created:
        _notify_telegram_async(f"GitHub 评论区有新评论（{created} 条）")
    return created


async def _giscus_poll_loop() -> None:
    await asyncio.sleep(20)
    while True:
        try:
            if GITHUB_TOKEN:
                await asyncio.to_thread(_poll_giscus_once)
        except Exception:
            pass
        await asyncio.sleep(max(60, GISCUS_POLL_INTERVAL))


# ---------------------------------------------------------------------------
# Geofences (owner App + console read/simple manage) and geofence events
# ---------------------------------------------------------------------------


def _geofence_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "device_id": row["device_id"],
        "name": row["name"],
        "lat": row["lat"],
        "lon": row["lon"],
        "radius_m": row["radius_m"],
        "public_label": bool(row["public_label"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@app.get("/api/v1/owner/geofences")
def owner_geofences(device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    rows = q("SELECT * FROM geofences WHERE device_id=? ORDER BY id", (device["id"],))
    return {"geofences": [_geofence_dict(r) for r in rows]}


@app.post("/api/v1/owner/geofences")
def owner_geofence_create(payload: GeofenceIn, device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    ts = now()
    fid = execute(
        "INSERT INTO geofences(device_id, name, lat, lon, radius_m, public_label, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (device["id"], payload.name.strip(), payload.lat, payload.lon, payload.radius_m, 1 if payload.public_label else 0, ts, ts),
    )
    row = q1("SELECT * FROM geofences WHERE id=?", (fid,))
    assert row is not None
    return {"ok": True, "geofence": _geofence_dict(row)}


@app.put("/api/v1/owner/geofences/{fence_id}")
def owner_geofence_update(fence_id: int, payload: GeofenceIn, device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    row = q1("SELECT * FROM geofences WHERE id=? AND device_id=?", (fence_id, device["id"]))
    if row is None:
        raise HTTPException(404, "geofence not found")
    execute(
        "UPDATE geofences SET name=?, lat=?, lon=?, radius_m=?, public_label=?, updated_at=? WHERE id=?",
        (payload.name.strip(), payload.lat, payload.lon, payload.radius_m, 1 if payload.public_label else 0, now(), fence_id),
    )
    row2 = q1("SELECT * FROM geofences WHERE id=?", (fence_id,))
    assert row2 is not None
    return {"ok": True, "geofence": _geofence_dict(row2)}


@app.delete("/api/v1/owner/geofences/{fence_id}")
def owner_geofence_delete(fence_id: int, device: sqlite3.Row = Depends(get_owner_device)) -> dict[str, Any]:
    row = q1("SELECT * FROM geofences WHERE id=? AND device_id=?", (fence_id, device["id"]))
    if row is None:
        raise HTTPException(404, "geofence not found")
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM geofences WHERE id=?", (fence_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


@app.get("/api/v1/owner/geofence-events")
def owner_geofence_events(device: sqlite3.Row = Depends(get_owner_device), limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    rows = q("SELECT * FROM geofence_events WHERE device_id=? ORDER BY ts DESC LIMIT ?", (device["id"], limit))
    return {"events": [dict(r) for r in rows]}


@app.post("/api/v1/device/geofence-event")
def device_geofence_event(payload: GeofenceEventIn, device: sqlite3.Row = Depends(get_device)) -> dict[str, Any]:
    fid = payload.geofence_id
    name = payload.name.strip()
    if fid:
        fence = q1("SELECT * FROM geofences WHERE id=? AND device_id=?", (fid, device["id"]))
        if fence is None:
            raise HTTPException(404, "geofence not found")
        name = name or fence["name"]
    event = payload.event if payload.event in ("arrive", "leave") else "arrive"
    ts = payload.ts or now()
    eid = execute(
        "INSERT INTO geofence_events(device_id, geofence_id, name, event, lat, lon, ts, created_at) VALUES(?,?,?,?,?,?,?,?)",
        (device["id"], fid, name, event, payload.lat, payload.lon, ts, now()),
    )
    execute("UPDATE devices SET last_seen=? WHERE id=?", (now(), device["id"]))
    return {"ok": True, "id": eid}


@app.get("/api/v1/admin/devices/{device_id}/geofences", dependencies=[Depends(require_viewer)])
def admin_geofences(device_id: int) -> dict[str, Any]:
    rows = q("SELECT * FROM geofences WHERE device_id=? ORDER BY id", (device_id,))
    return {"geofences": [_geofence_dict(r) for r in rows]}


@app.post("/api/v1/admin/devices/{device_id}/geofences", dependencies=[Depends(require_admin)])
def admin_geofence_create(device_id: int, payload: GeofenceIn) -> dict[str, Any]:
    row = q1("SELECT id FROM devices WHERE id=?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    ts = now()
    fid = execute(
        "INSERT INTO geofences(device_id, name, lat, lon, radius_m, public_label, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (device_id, payload.name.strip(), payload.lat, payload.lon, payload.radius_m, 1 if payload.public_label else 0, ts, ts),
    )
    frow = q1("SELECT * FROM geofences WHERE id=?", (fid,))
    assert frow is not None
    return {"ok": True, "geofence": _geofence_dict(frow)}


@app.delete("/api/v1/admin/geofences/{fence_id}", dependencies=[Depends(require_admin)])
def admin_geofence_delete(fence_id: int) -> dict[str, Any]:
    with _db_lock:
        conn = db()
        cur = conn.execute("DELETE FROM geofences WHERE id=?", (fence_id,))
        conn.commit()
    return {"ok": True, "deleted": cur.rowcount}


@app.get("/api/v1/admin/devices/{device_id}/geofence-events", dependencies=[Depends(require_viewer)])
def admin_geofence_events(device_id: int, limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    rows = q("SELECT * FROM geofence_events WHERE device_id=? ORDER BY ts DESC LIMIT ?", (device_id, limit))
    return {"events": [dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# Remote requests: location request (screenshot flow stays compatible)
# ---------------------------------------------------------------------------


@app.post("/api/v1/admin/devices/{device_id}/location-request", dependencies=[Depends(require_viewer)])
async def admin_request_location(device_id: int) -> dict[str, Any]:
    row = q1("SELECT * FROM devices WHERE id=?", (device_id,))
    if row is None:
        raise HTTPException(404, "device not found")
    if device_id not in _ws_connections:
        raise HTTPException(409, "device offline")
    rid = execute(
        "INSERT INTO remote_requests(device_id, kind, status, created_at) VALUES(?,?,?,?)",
        (device_id, "location", "pending", now()),
    )
    sent = await ws_send(device_id, {"type": "location_request", "id": rid})
    if not sent:
        execute("UPDATE remote_requests SET status='failed', error='send failed', completed_at=? WHERE id=?", (now(), rid))
        raise HTTPException(409, "device offline")
    execute("UPDATE remote_requests SET status='sent' WHERE id=?", (rid,))
    return {"ok": True, "request_id": rid, "status": "sent"}


@app.get("/api/v1/admin/remote-requests/{request_id}", dependencies=[Depends(require_viewer)])
def admin_remote_request_status(request_id: int) -> dict[str, Any]:
    row = q1("SELECT * FROM remote_requests WHERE id=?", (request_id,))
    if row is None:
        raise HTTPException(404, "request not found")
    out = dict(row)
    try:
        out["result"] = json.loads(row["result_json"] or "null")
    except Exception:
        out["result"] = None
    return out


@app.get("/api/v1/admin/devices/{device_id}/remote-requests", dependencies=[Depends(require_viewer)])
def admin_remote_requests(device_id: int, limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    rows = q("SELECT * FROM remote_requests WHERE device_id=? ORDER BY id DESC LIMIT ?", (device_id, limit))
    return {"requests": [dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# Admin data dashboard + backup export/import + SEO sitemap
# ---------------------------------------------------------------------------


def _dir_size(path: Path) -> tuple[int, int]:
    total = 0
    count = 0
    if path.exists():
        for f in path.rglob("*"):
            if f.is_file():
                try:
                    total += f.stat().st_size
                    count += 1
                except OSError:
                    pass
    return total, count


@app.get("/api/v1/admin/dashboard", dependencies=[Depends(require_admin)])
def admin_dashboard() -> dict[str, Any]:
    out: dict[str, Any] = {"updated_at": now()}
    # visits (14 days chart, 7-day summary)
    try:
        v = public_visits(days=14)
    except Exception:
        v = {"ready": False, "points": [], "total_visits": 0, "total_pageviews": 0}
    points = v.get("points") or []
    out["visits"] = {
        "ready": bool(v.get("ready")),
        "points": points,
        "total_14d": int(v.get("total_visits") or 0),
        "pageviews_14d": int(v.get("total_pageviews") or 0),
        "today": int(points[-1]["visits"]) if points else 0,
        "last7": sum(int(p.get("visits") or 0) for p in points[-7:]),
        "last7_pageviews": sum(int(p.get("pageviews") or 0) for p in points[-7:]),
    }
    # likes by day
    day_rows = q("SELECT day, COUNT(*) AS c FROM likes GROUP BY day ORDER BY day DESC LIMIT 14")
    likes_map = {str(r["day"]): int(r["c"]) for r in day_rows}
    day_keys = []
    now_ts = now()
    for i in range(13, -1, -1):
        day_keys.append(time.strftime("%Y-%m-%d", time.localtime(now_ts - i * 86400)))
    out["likes"] = {
        "total": int((q1("SELECT COUNT(*) AS c FROM likes") or {"c": 0})["c"]),
        "today": likes_map.get(time.strftime("%Y-%m-%d", time.localtime(now_ts)), 0),
        "by_day": [{"day": d, "count": likes_map.get(d, 0)} for d in day_keys],
    }
    msg_total = int(q1("SELECT COUNT(*) AS c FROM messages")["c"])
    msg_pending = int(q1("SELECT COUNT(*) AS c FROM messages WHERE approved=0")["c"])
    q_total = int(q1("SELECT COUNT(*) AS c FROM questions")["c"])
    q_public = int(q1("SELECT COUNT(*) AS c FROM questions WHERE is_public=1 AND answer IS NOT NULL AND trim(answer)!=''")["c"])
    out["content"] = {
        "messages_total": msg_total,
        "messages_pending": msg_pending,
        "messages_approved": msg_total - msg_pending,
        "questions_total": q_total,
        "questions_public": q_public,
        "posts_total": int(q1("SELECT COUNT(*) AS c FROM posts")["c"]),
        "posts_published": int(q1("SELECT COUNT(*) AS c FROM posts WHERE published=1")["c"]),
        "posts_drafts": int(q1("SELECT COUNT(*) AS c FROM posts WHERE published=0")["c"]),
        "photos_total": int(q1("SELECT COUNT(*) AS c FROM photos")["c"]),
        "albums": int(q1("SELECT COUNT(DISTINCT album) AS c FROM photos WHERE album != ''")["c"]),
        "notifications_unread": _unread_notifications(),
        "geofence_events": int(q1("SELECT COUNT(*) AS c FROM geofence_events")["c"]),
        "comments_total": int(q1("SELECT COUNT(*) AS c FROM comments")["c"]),
        "comments_hidden": int(q1("SELECT COUNT(*) AS c FROM comments WHERE approved=0")["c"]),
    }
    out["devices"] = {
        "total": int(q1("SELECT COUNT(*) AS c FROM devices WHERE revoked=0")["c"]),
        "online": sum(1 for r in q("SELECT id FROM devices WHERE revoked=0") if int(r["id"]) in _ws_connections),
        "list": [device_to_dict(r) for r in q("SELECT * FROM devices WHERE revoked=0 ORDER BY id")],
    }
    storage: dict[str, Any] = {"db_bytes": 0, "photos_bytes": 0, "photos_files": 0,
                               "screenshots_bytes": 0, "screenshots_files": 0,
                               "backups_bytes": 0, "backups_files": 0}
    try:
        if Path(DB_PATH).is_file():
            storage["db_bytes"] = Path(DB_PATH).stat().st_size
    except OSError:
        pass
    pb, pc = _dir_size(DATA_DIR / "photos")
    sb, sc = _dir_size(DATA_DIR / "screenshots")
    bb, bc = _dir_size(BACKUP_DIR)
    storage.update({"photos_bytes": pb, "photos_files": pc, "screenshots_bytes": sb,
                    "screenshots_files": sc, "backups_bytes": bb, "backups_files": bc})
    out["storage"] = storage
    out["comments"] = _comments_source()
    # recent activity feed
    activity: list[dict[str, Any]] = []
    for r in q("SELECT id, name, content, created_at, approved FROM messages ORDER BY id DESC LIMIT 5"):
        activity.append({"type": "message", "title": f"留言 · {r['name'] or '匿名'}", "body": r["content"][:80],
                         "created_at": r["created_at"], "meta": "已展示" if r["approved"] else "待审核"})
    for r in q("SELECT id, content, created_at, answer FROM questions ORDER BY id DESC LIMIT 5"):
        activity.append({"type": "question", "title": "匿名提问", "body": r["content"][:80],
                         "created_at": r["created_at"], "meta": "已回答" if r["answer"] else "未回答"})
    for r in q("SELECT id, title, body, created_at, type FROM app_notifications ORDER BY id DESC LIMIT 5"):
        activity.append({"type": r["type"], "title": r["title"], "body": (r["body"] or "")[:80],
                         "created_at": r["created_at"], "meta": "通知"})
    activity.sort(key=lambda x: float(x.get("created_at") or 0), reverse=True)
    out["activity"] = activity[:12]
    return out


def _backup_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [str(r[0]) for r in rows if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(r[0]))]


@app.post("/api/v1/admin/backup/export", dependencies=[Depends(require_admin)])
def admin_backup_export() -> FileResponse:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = now()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(ts))
    filename = f"backup-{stamp}.zip"
    path = BACKUP_DIR / filename
    with _db_lock:
        conn = db()
        tables = _backup_tables(conn)
        snapshot: dict[str, list[dict[str, Any]]] = {}
        for t in tables:
            rows = conn.execute(f'SELECT * FROM "{t}"').fetchall()
            snapshot[t] = [dict(r) for r in rows]
    zi = zipfile.ZipInfo("manifest.json")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("manifest.json", json.dumps({
            "format": "cxm-home-monitor-backup",
            "version": 1,
            "created_at": ts,
            "created_at_iso": iso(ts),
            "site_url": SITE_URL,
            "tables": {t: len(snapshot[t]) for t in snapshot},
        }, ensure_ascii=False, indent=2))
        zf.writestr("database.json", json.dumps(snapshot, ensure_ascii=False))
        for sub in ("photos", "screenshots"):
            base = DATA_DIR / sub
            if base.exists():
                for f in base.rglob("*"):
                    if f.is_file():
                        rel = f.relative_to(DATA_DIR).as_posix()
                        try:
                            zf.write(f, "files/" + rel)
                        except OSError:
                            pass
    # keep the newest 10 backups
    try:
        backups = sorted(BACKUP_DIR.glob("backup-*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)
        for old in backups[10:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    return FileResponse(path, media_type="application/zip", filename=filename)


@app.get("/api/v1/admin/backup/list", dependencies=[Depends(require_admin)])
def admin_backup_list() -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    if BACKUP_DIR.exists():
        for f in sorted(BACKUP_DIR.glob("backup-*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
            try:
                st = f.stat()
                items.append({"name": f.name, "size": st.st_size, "created_at": st.st_mtime})
            except OSError:
                pass
    return {"backups": items}


@app.get("/api/v1/admin/backup/download/{name}", dependencies=[Depends(require_admin)])
def admin_backup_download(name: str) -> FileResponse:
    if not re.match(r"^backup-[0-9A-Za-z_-]+\.zip$", name):
        raise HTTPException(400, "invalid backup name")
    root = BACKUP_DIR.resolve()
    path = (BACKUP_DIR / name).resolve()
    if not str(path).startswith(str(root) + os.sep) or not path.is_file():
        raise HTTPException(404, "backup not found")
    return FileResponse(path, media_type="application/zip", filename=name)


@app.post("/api/v1/admin/backup/import", dependencies=[Depends(require_admin)])
async def admin_backup_import(request: Request) -> dict[str, Any]:
    body = await request.body()
    if not body:
        raise HTTPException(400, "备份文件为空")
    if len(body) > 400 * 1024 * 1024:
        raise HTTPException(413, "备份文件太大")
    try:
        zf = zipfile.ZipFile(io.BytesIO(body))
    except Exception:
        raise HTTPException(400, "不是有效的 zip 备份文件")
    with zf:
        try:
            snapshot = json.loads(zf.read("database.json").decode("utf-8"))
        except Exception:
            raise HTTPException(400, "备份中缺少有效的 database.json")
        if not isinstance(snapshot, dict):
            raise HTTPException(400, "备份数据格式错误")
        restored: dict[str, int] = {}
        with _db_lock:
            conn = db()
            existing = set(_backup_tables(conn))
            conn.execute("PRAGMA foreign_keys=OFF")
            try:
                for table, rows in snapshot.items():
                    if table not in existing or not isinstance(rows, list):
                        continue
                    cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
                    conn.execute(f'DELETE FROM "{table}"')
                    count = 0
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        keys = [k for k in row.keys() if k in cols]
                        if not keys:
                            continue
                        marks = ",".join("?" for _ in keys)
                        col_sql = ",".join(f'"{k}"' for k in keys)
                        conn.execute(f'INSERT INTO "{table}" ({col_sql}) VALUES ({marks})', tuple(row[k] for k in keys))
                        count += 1
                    restored[table] = count
                conn.commit()
            except Exception as e:
                conn.rollback()
                raise HTTPException(400, f"导入失败：{e}")
            finally:
                conn.execute("PRAGMA foreign_keys=ON")
        files = 0
        root = DATA_DIR.resolve()
        for name in zf.namelist():
            if not name.startswith("files/"):
                continue
            rel = name[len("files/"):]
            if not (rel.startswith("photos/") or rel.startswith("screenshots/")):
                continue
            if ".." in rel.split("/") or rel.startswith("/"):
                continue
            target = (DATA_DIR / rel).resolve()
            if not str(target).startswith(str(root) + os.sep):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            files += 1
    with _giscus_lock:
        _giscus_cache["data"] = None
        _giscus_cache["ts"] = 0
    with _visits_lock:
        _visits_cache["data"] = None
        _visits_cache["ts"] = 0
    return {"ok": True, "tables": restored, "files": files}


@app.get("/sitemap.xml")
def sitemap_xml() -> Response:
    langs = ["zh", "en", "fr", "es", "ru", "ar"]
    static_routes = [
        ("", 1.0, "daily"), ("now", 0.8, "hourly"), ("posts", 0.9, "daily"),
        ("photos", 0.8, "weekly"), ("about", 0.6, "monthly"), ("guestbook", 0.6, "weekly"),
        ("qa", 0.6, "weekly"), ("ask", 0.5, "monthly"),
    ]
    paths: list[tuple[str, str, list[str]]] = []
    for route, prio, freq in static_routes:
        rels = []
        for lang in langs:
            prefix = "" if lang == "zh" else f"/{lang}"
            rels.append(f"{prefix}/{route}".replace("//", "/"))
        paths.append((rels[0], prio, rels))
    for r in q("SELECT slug, updated_at, published_at FROM posts WHERE published=1 ORDER BY id DESC"):
        rels = []
        for lang in langs:
            prefix = "" if lang == "zh" else f"/{lang}"
            rels.append(f"{prefix}/posts/{quote(str(r['slug']))}".replace("//", "/"))
        paths.append((rels[0], 0.7, rels))
    for r in q("SELECT id FROM photos ORDER BY id DESC LIMIT 500"):
        rels = []
        for lang in langs:
            prefix = "" if lang == "zh" else f"/{lang}"
            rels.append(f"{prefix}/photos/{int(r['id'])}".replace("//", "/"))
        paths.append((rels[0], 0.5, rels))
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">']
    for _first, prio, rels in paths:
        for i, rel in enumerate(rels):
            loc = SITE_URL + (rel if rel != "/" else "/")
            alts = "".join(
                f'<xhtml:link rel="alternate" hreflang="{langs[j]}" href="{xml_escape(SITE_URL + (r if r != "/" else "/"))}"/>'
                for j, r in enumerate(rels)
            )
            parts.append(
                f"<url><loc>{xml_escape(loc)}</loc><lastmod>{time.strftime('%Y-%m-%d', time.localtime())}</lastmod>"
                f"<changefreq>{'daily' if prio >= 0.9 else 'weekly' if prio >= 0.6 else 'monthly'}</changefreq>"
                f"<priority>{prio:.1f}</priority>{alts}</url>"
            )
    parts.append("</urlset>")
    return Response(content="\n".join(parts), media_type="application/xml; charset=utf-8")


@app.post("/api/v1/admin/translate-all", dependencies=[Depends(require_admin)])
def admin_translate_all(langs: str = Query(default="all")) -> dict[str, Any]:
    if langs.strip().lower() in ("", "all", "*"):
        lang_list = [l for l in SITE_LANGS if l != "zh"]
    else:
        lang_list = [l for l in (_norm_lang(x) for x in langs.split(",")) if l != "zh"]
        lang_list = list(dict.fromkeys(lang_list))
    translated = 0
    for lang in lang_list:
        for r in q("SELECT * FROM site_cards ORDER BY id"):
            try:
                _translate_card_dict(_card_dict(r), lang)
                translated += 1
            except Exception:
                pass
        for r in q("SELECT * FROM posts ORDER BY id"):
            try:
                _translate_post_dict(_post_dict(r), lang, True)
                translated += 1
            except Exception:
                pass
        try:
            rail = _get_rail()
            for key in ("subtitle", "bio", "posts_title"):
                if isinstance(rail.get(key), str) and rail[key].strip():
                    _tr("rail", 0, key, rail[key], lang)
            for i, l in enumerate(rail.get("links") or []):
                if isinstance(l, dict):
                    for k in ("label", "value"):
                        if isinstance(l.get(k), str) and l[k].strip():
                            _tr("rail", 0, f"links.{i}.{k}", l[k], lang)
        except Exception:
            pass
        for r in q("SELECT id, title, description FROM photos ORDER BY id"):
            try:
                pid = int(r["id"])
                if r["title"]:
                    _tr("photo", pid, "title", r["title"], lang)
                if r["description"]:
                    _tr("photo", pid, "description", r["description"], lang)
                translated += 1
            except Exception:
                pass
    return {"ok": True, "items": translated, "langs": lang_list, "token_configured": bool(_cf_ai_headers()), "model": CF_AI_MODEL}


def _hash_console_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    iterations = 260000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations).hex()
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest}"


def _setup_configured() -> bool:
    return bool(ADMIN_TOKEN.strip() and CONSOLE_PASSWORD_HASH.strip())


def _write_env_updates(updates: dict[str, str]) -> None:
    path = Path(ENV_FILE)
    lines = path.read_text().splitlines() if path.exists() else []
    keys = set(updates.keys())
    out = []
    seen = set()
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in keys:
                out.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        out.append(line)
    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={value}")
    path.write_text("\n".join(out) + "\n")
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


@app.get("/api/v1/setup/status")
def setup_status() -> dict[str, Any]:
    return {"configured": _setup_configured()}


@app.post("/api/v1/setup")
def setup_install(payload: SetupIn) -> dict[str, Any]:
    global ADMIN_TOKEN, VIEWER_TOKEN, CONSOLE_PASSWORD_HASH
    if _setup_configured():
        raise HTTPException(400, "站点已经初始化过了")
    admin = secrets.token_urlsafe(24)
    viewer = secrets.token_urlsafe(24)
    pw_hash = _hash_console_password(payload.password)
    try:
        _write_env_updates(
            {
                "MONITOR_ADMIN_TOKEN": admin,
                "MONITOR_VIEWER_TOKEN": viewer,
                "MONITOR_CONSOLE_PASSWORD_HASH": pw_hash,
            }
        )
    except Exception:
        raise HTTPException(500, "无法写入 .env，请检查 backend 目录权限")
    ADMIN_TOKEN = admin
    VIEWER_TOKEN = viewer
    CONSOLE_PASSWORD_HASH = pw_hash

    site = _get_site_config()
    site["name"] = payload.site_name.strip() or "My Site"
    site["tagline"] = "个人站点"
    site["tagline_en"] = "Personal site"
    site["description"] = payload.site_description.strip()
    with _db_lock:
        conn = db()
        conn.execute(
            "INSERT INTO site_settings(key, value) VALUES('site_config', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(site, ensure_ascii=False),),
        )
        conn.commit()
    return {
        "ok": True,
        "admin_token": admin,
        "viewer_token": viewer,
        "note": "已写入服务器 .env；admin_token 可用于 CLI/设备配置，viewer_token 可用于监看端。",
    }


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "time": now(), "devices": len(q("SELECT id FROM devices"))}

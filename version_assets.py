#!/usr/bin/env python3
"""Deploy helper: hash-version CSS/JS, sync language entries and bump the SW cache.

Usage: python3 version_assets.py
Run this after editing index.html / style.css / i18n.js / config.js, before deploying.
"""
import hashlib
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
LANGS = ["en", "fr", "es", "ru", "ar"]


def short_hash(rel: str) -> str:
    data = (ROOT / rel).read_bytes()
    return hashlib.sha256(data).hexdigest()[:10]


def main() -> None:
    v_css = short_hash("assets/style.css")
    v_i18n = short_hash("assets/i18n.js")
    v_cfg = short_hash("assets/config.js")

    index = (ROOT / "index.html").read_text()
    index = re.sub(r'(href="/assets/style\.css\?v=)[^"]+', lambda m: m.group(1) + v_css, index)
    index = re.sub(r'(src="/assets/i18n\.js\?v=)[^"]+', lambda m: m.group(1) + v_i18n, index)
    index = re.sub(
        r'(src="/assets/config\.js)(?:\?v=[^"]*)?(")',
        lambda m: m.group(1) + "?v=" + v_cfg + m.group(2),
        index,
    )
    (ROOT / "index.html").write_text(index)

    for lang in LANGS:
        d = ROOT / lang
        d.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / "index.html", d / "index.html")
    shutil.copyfile(ROOT / "index.html", ROOT / "404.html")

    # SW cache version derives from index + all hashed assets
    ver_src = (index + "\n" + v_css + "\n" + v_i18n + "\n" + v_cfg).encode()
    version = hashlib.sha256(ver_src).hexdigest()[:12]

    sw_path = ROOT / "sw.js"
    sw = sw_path.read_text()
    sw = re.sub(r"const CACHE = '[^']+';", f"const CACHE = 'cxm-shell-{version}';", sw, count=1)
    sw = re.sub(r"/assets/style\.css\?v=[A-Za-z0-9]+", f"/assets/style.css?v={v_css}", sw)
    sw = re.sub(r"/assets/i18n\.js\?v=[A-Za-z0-9]+", f"/assets/i18n.js?v={v_i18n}", sw)
    sw = re.sub(r"/assets/config\.js(?:\?v=[A-Za-z0-9]+)?", f"/assets/config.js?v={v_cfg}", sw)
    sw_path.write_text(sw)

    print(f"style.css -> v={v_css}")
    print(f"i18n.js   -> v={v_i18n}")
    print(f"config.js -> v={v_cfg}")
    print(f"index.html synced to en/fr/es/ru/ar + 404.html")
    print(f"sw.js cache -> cxm-shell-{version}")


if __name__ == "__main__":
    main()

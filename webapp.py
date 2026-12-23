"""Telegram Mini App: дашборд трат внутри Telegram.

Безопасность
------------
* Страница сама по себе данных не содержит. Данные отдаёт POST /api/data, и только если запрос
  несёт initData — строку, которую Telegram подписывает токеном бота. Сервер проверяет подпись
  (HMAC-SHA256, как в документации Telegram) и возраст (не старше суток). Подделать её без токена нельзя.
* Из initData берётся Telegram ID, дальше — та же проверка доступа, что у бота (список
  TELEGRAM_ALLOWED_USERS / группы, не нажат ли /stop).
* Каждый получает только свою базу bot_data/<id>.db, открытую только для чтения.
* Сервер слушает только 127.0.0.1 — из локальной сети к нему не подключиться.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import parse_qsl

ROOT = Path(__file__).parent
STATIC = ROOT / "webapp"
MAX_AGE = 24 * 3600                      # initData старше суток не принимаем

log = logging.getLogger("kaspi_bot")


def check_init_data(init_data: str, bot_token: str, max_age: int = MAX_AGE) -> dict | None:
    """Проверяет подпись Telegram. -> данные пользователя ({'id': ..., 'first_name': ...}) или None."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = pairs.pop("hash", "")
    if not received:
        return None
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        return None
    try:
        if time.time() - int(pairs.get("auth_date", "0")) > max_age:
            return None
        user = json.loads(pairs.get("user", "null"))
    except ValueError:
        return None
    return user if isinstance(user, dict) and isinstance(user.get("id"), int) else None


def user_payload(db_path: Path, lang: str = "en") -> dict:
    """Всё для дашборда из базы одного пользователя. Имена людей — настоящие: это его собственные данные.
    lang — язык бота у человека (en / ru): на нём подписаны категории (в базе они по-русски)."""
    from finagent import Pseudonymizer
    from i18n import cat

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        info = dict(conn.execute("SELECT key, value FROM statement_info"))
        ps = Pseudonymizer(conn)
        rows = conn.execute("SELECT id, date, amount, op, counterparty, is_person, category, tag, pending "
                            "FROM tx ORDER BY date DESC, id").fetchall()
    finally:
        conn.close()
    return {
        "lang": lang,
        "period": [info.get("period_start"), info.get("period_end")],
        "opening": float(info.get("opening_balance") or 0),
        "closing": float(info.get("closing_balance") or 0),
        "tx": [{"id": i, "date": d, "amount": a, "op": op, "name": ps.reveal(cp), "person": bool(p),
                "category": cat(category, lang), "tag": tag or "", "pending": bool(pend)}
               for i, d, a, op, cp, p, category, tag, pend in rows],
    }


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": ("default-src 'self'; script-src 'self' https://telegram.org; "
                                "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'"),
}


def make_web_app(bot_token: str, db_path_for: Callable[[int], Path],
                 can_use: Callable[[int], Awaitable[bool]],
                 chosen_lang: Callable[[int], str | None] = lambda uid: None):
    import asyncio

    from aiohttp import web

    @web.middleware
    async def headers(request, handler):
        resp = await handler(request)
        resp.headers.update(SECURITY_HEADERS)
        return resp

    async def page(request):
        name = request.match_info.get("name") or "index.html"
        if name not in ("index.html", "app.js", "style.css"):
            raise web.HTTPNotFound()
        return web.FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})

    async def data(request):
        init_data = request.headers.get("Authorization", "").removeprefix("tma ").strip()
        user = check_init_data(init_data, bot_token)
        if user is None:
            return web.json_response({"error": "auth"}, status=401)
        uid = user["id"]
        lang = chosen_lang(uid) or "en"
        if not await can_use(uid):
            return web.json_response({"error": "forbidden", "uid": uid, "lang": lang}, status=403)
        path = db_path_for(uid)
        if not path.exists():
            return web.json_response({"error": "no_statement", "lang": lang}, status=404,
                                     headers={"Cache-Control": "no-store"})
        payload = await asyncio.to_thread(user_payload, path, lang)
        log.info("📊 [%s] Mini App: %d операций", uid, len(payload["tx"]))
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    app = web.Application(middlewares=[headers], client_max_size=64 * 1024)
    app.router.add_get("/", page)
    app.router.add_get("/{name}", page)
    app.router.add_post("/api/data", data)
    return app


async def start_server(app, port: int):
    """Запускает сервер в цикле событий бота. -> runner (для остановки)."""
    from aiohttp import web

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner

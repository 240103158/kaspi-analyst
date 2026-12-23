"""Общая база пользователей бота: bot_data/users.db.

Схема
-----
    users       (id PK = Telegram ID, имя, username, язык, статус, даты)
       │ 1
       │
       │ N
    statements  (id PK, user_id FK → users.id ON DELETE CASCADE, файл базы, период, язык, ...)
       │
       └── db_file → bot_data/<Telegram ID>.db   (операции, метки, имена — отдельный файл на человека)
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY,                -- Telegram ID
    first_name  TEXT,
    username    TEXT,
    language    TEXT,                               -- язык приложения Telegram (ru, kk, en, ...)
    ui_lang     TEXT,                               -- язык бота, выбранный в /language (en / ru); пусто — английский
    status      TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'stopped')),
    created_at  TEXT NOT NULL,
    last_active TEXT NOT NULL,
    questions   INTEGER NOT NULL DEFAULT 0          -- сколько вопросов задал (без текста вопросов)
);

CREATE TABLE IF NOT EXISTS statements (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    db_file      TEXT NOT NULL UNIQUE,              -- bot_data/<id>.db с операциями этого человека
    source       TEXT NOT NULL CHECK (source IN ('pdf', 'demo', 'unknown')),
    lang         TEXT,                              -- язык выписки: kk / ru / en
    period_start TEXT,
    period_end   TEXT,
    tx_count     INTEGER,
    loaded_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS statements_user ON statements(user_id);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


_KEEP = object()        # «аргумент не передан»: отличает «оставить как есть» от «записать пусто (None)»


class UsersDB:
    """Потокобезопасная обёртка: бот обращается к базе и из основного цикла, и из потоков."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys = ON")       # в SQLite внешние ключи выключены по умолчанию
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(users)")}
        if "ui_lang" not in cols:                           # база, созданная до команды /language
            self.conn.execute("ALTER TABLE users ADD COLUMN ui_lang TEXT")
            self.conn.commit()
        self.lock = threading.Lock()

    # --- пользователи ---
    def touch(self, uid: int, first_name=_KEEP, username=_KEEP, language=_KEEP) -> None:
        """Регистрирует пользователя при первом сообщении, дальше обновляет время активности и данные из Telegram.

        Что передали — записывается как есть, в том числе None: человек убрал username или Telegram не
        прислал язык — в базе тоже пусто. Чего не передали (touch(uid)) — остаётся как было.
        Язык Telegram только записывается (для статистики): язык бота от него не зависит, см. ui_lang()."""
        now = _now()
        sets, args = ["last_active = ?"], [now]
        if first_name is not _KEEP:
            sets.append("first_name = ?")
            args.append(first_name)
        if username is not _KEEP:
            sets.append("username = ?")
            args.append(username)
        if language is not _KEEP:
            sets.append("language = ?")
            args.append(language)
        with self.lock, self.conn:
            self.conn.execute("INSERT OR IGNORE INTO users (id, created_at, last_active) VALUES (?, ?, ?)",
                              (uid, now, now))
            self.conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", (*args, uid))

    def ui_lang(self, uid: int) -> str | None:
        """Язык, выбранный командой /language, или None — тогда бот отвечает по-английски."""
        with self.lock:
            row = self.conn.execute("SELECT ui_lang FROM users WHERE id = ?", (uid,)).fetchone()
        return row[0] if row and row[0] in ("en", "ru") else None

    def set_ui_lang(self, uid: int, lang: str) -> None:
        now = _now()
        with self.lock, self.conn:
            self.conn.execute("INSERT INTO users (id, ui_lang, created_at, last_active) VALUES (?, ?, ?, ?) "
                              "ON CONFLICT(id) DO UPDATE SET ui_lang = excluded.ui_lang", (uid, lang, now, now))

    def count_question(self, uid: int) -> None:
        with self.lock, self.conn:
            self.conn.execute("UPDATE users SET questions = questions + 1 WHERE id = ?", (uid,))

    def set_status(self, uid: int, status: str) -> None:
        self.touch(uid)
        with self.lock, self.conn:
            self.conn.execute("UPDATE users SET status = ? WHERE id = ?", (status, uid))

    def is_stopped(self, uid: int) -> bool:
        with self.lock:
            row = self.conn.execute("SELECT status FROM users WHERE id = ?", (uid,)).fetchone()
        return bool(row and row[0] == "stopped")

    # --- выписки ---
    def add_statement(self, uid: int, db_file: str, source: str, lang: str | None,
                      period: tuple[str, str] | None, tx_count: int | None) -> None:
        """У человека одна текущая выписка: старая запись заменяется новой."""
        self.touch(uid)
        p0, p1 = period or (None, None)
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM statements WHERE user_id = ?", (uid,))
            self.conn.execute(
                "INSERT INTO statements (user_id, db_file, source, lang, period_start, period_end, "
                "tx_count, loaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (uid, db_file, source, lang, p0, p1, tx_count, _now()))

    def remove_statements(self, uid: int) -> None:
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM statements WHERE user_id = ?", (uid,))

    def forget(self, uid: int) -> None:
        """/stop: стереть всё о человеке — имя, username, язык, счётчик, даты, записи о выписках
        (каскадом, ON DELETE CASCADE). Остаётся только «id + stopped», чтобы бот молчал до /start;
        после /start имя и язык снова запишутся из Telegram."""
        now = _now()
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM users WHERE id = ?", (uid,))
            self.conn.execute("INSERT INTO users (id, status, created_at, last_active) VALUES (?, 'stopped', ?, ?)",
                              (uid, now, now))

    def migrate_existing(self, data_dir: Path) -> int:
        """Регистрирует базы bot_data/<id>.db, созданные до появления users.db."""
        added = 0
        for f in Path(data_dir).glob("*.db"):
            if not f.stem.isdigit():
                continue
            uid = int(f.stem)
            with self.lock:
                known = self.conn.execute("SELECT 1 FROM statements WHERE db_file = ?", (f.name,)).fetchone()
            if known:
                continue
            info, n = {}, None
            try:
                c = sqlite3.connect(f)
                info = dict(c.execute("SELECT key, value FROM statement_info"))
                n = c.execute("SELECT COUNT(*) FROM tx").fetchone()[0]
                c.close()
            except sqlite3.Error:
                pass
            self.add_statement(uid, f.name, "unknown", info.get("language"),
                               (info.get("period_start"), info.get("period_end")), n)
            added += 1
        for flag in Path(data_dir).glob("*.stopped"):           # старые флажки /stop -> статус в базе
            if flag.stem.isdigit():
                self.set_status(int(flag.stem), "stopped")
                flag.unlink()
        return added

    def report(self) -> list[tuple]:
        with self.lock:
            return self.conn.execute(
                "SELECT u.id, u.first_name, u.username, u.status, u.questions, u.last_active, "
                "s.source, s.lang, s.period_start, s.period_end, s.tx_count, s.db_file "
                "FROM users u LEFT JOIN statements s ON s.user_id = u.id ORDER BY u.last_active DESC").fetchall()


if __name__ == "__main__":
    db = UsersDB(Path(__file__).parent / "bot_data" / "users.db")
    rows = db.report()
    print(f"Пользователей: {len({r[0] for r in rows})}\n")
    for (uid, name, username, status, q, last, src, lang, p0, p1, n, f) in rows:
        who = f"{name or ''} @{username}" if username else (name or "")
        st = f"{src}, {lang}, {p0} … {p1}, {n} операций → {f}" if f else "выписки нет"
        print(f"{uid}  {who:<25} {status:<8} вопросов: {q:<4} был: {last}\n    выписка: {st}")

"""Telegram-бот Kaspi-аналитика.

    python bot.py

Нужно в .env:
    GOOGLE_API_KEY=...            ключ Gemini
    TELEGRAM_BOT_TOKEN=...        токен от @BotFather
    TELEGRAM_ALLOWED_USERS=123    ваш Telegram ID (через запятую, если несколько)

Бот работает, пока запущен этот скрипт (компьютер включён). Боту могут писать только
пользователи из TELEGRAM_ALLOWED_USERS: он тратит ваш ключ API и видит ваши траты.
Чужим он отвечает только их ID.

Что умеет:
  * принимает PDF-выписку Kaspi Gold (kk/ru/en) или /demo — синтетическую выписку;
  * отвечает на вопросы о тратах (агент из finagent.py);
  * перед тем как поставить метку, спрашивает кнопками «Да / Нет»;
  * /tags — метки и категории: сколько их и сколько потрачено; по нажатию — все операции
    по страницам, с настоящими именами (без LLM).
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import sqlite3
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).parent
DATA_DIR = ROOT / "bot_data"            # базы пользователей: bot_data/<telegram_id>.db
TG_LIMIT = 4000                         # Telegram режет сообщения длиннее 4096 символов

log = logging.getLogger("kaspi_bot")

from i18n import (BUTTONS, COMMANDS as COMMANDS_BY_LANG, MENU_LAYOUT, MONTHS, MONTHS_FULL,  # noqa: E402
                  OP_NAMES as OP_NAMES_BY_LANG, QUESTIONS, TOOLS, cat, tr, upto)

COMMANDS = COMMANDS_BY_LANG["en"]          # английский — по умолчанию; русский — тем, кто выбрал его в /language


def load_env() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            key, _, value = line.strip().partition("=")
            if key and not key.startswith("#"):
                os.environ.setdefault(key.strip(), value.strip())


# ---------------------------------------------------------------------------
# Форматирование для Telegram (HTML)
# ---------------------------------------------------------------------------

def md_to_html(text: str) -> str:
    """Простой Markdown из ответа LLM -> HTML, который понимает Telegram."""
    t = html.escape(text)
    t = re.sub(r"^#{1,6}\s*(.+)$", r"<b>\1</b>", t, flags=re.M)          # заголовки
    t = re.sub(r"^(\s*)[-*]\s+", r"\1• ", t, flags=re.M)                 # списки
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t, flags=re.S)            # **жирный**
    t = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", t)  # *курсив*
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    return t


def money(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ") + " ₸"


def split_message(text: str, limit: int = TG_LIMIT) -> list[str]:
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > 0 else limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return parts + [text]


def format_answer(res: dict, lang: str = "en") -> str:
    """Ответ: заголовок, пустая строка, пункты, пустая строка, вывод, пустая строка, как считал."""
    labels = TOOLS[lang]
    tools = list(dict.fromkeys(labels.get(c["name"], c["name"])
                               for m in res["trace"] for c in m.get("tool_calls", [])))
    text = re.sub(r"\n{3,}", "\n\n", (res["answer"] or "").strip())
    body = md_to_html(text) if text else tr(lang, "no_answer")
    if res["error"]:
        body += f"\n\n⚠️ <i>{html.escape(res['error'][:300])}</i>"
    how = " → ".join(tools) if tools else tr(lang, "no_tools")
    return f"{body}\n\n<i>{html.escape(tr(lang, 'how', tools=how, n=res['llm_calls']))}</i>"


def format_confirm(payload: dict, lang: str = "en") -> str:
    lines = [f"{d[8:]}.{d[5:7]}  {money(a):>12}  {c}" for _, d, a, c in payload["rows"]]
    return tr(lang, "confirm", tag=html.escape(payload["tag"]), n=len(payload["rows"]),
              table=html.escape("\n".join(lines)), total=money(payload["total"]))


# ---------------------------------------------------------------------------
# Короткий лог шагов агента для терминала
# ---------------------------------------------------------------------------

MODEL_NAME = os.environ.get("MODEL", "gemini")


def _short(text: str, n: int = 70) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def describe_tool(call: dict, result: str) -> str:
    """Одна строка на вызов инструмента: что за действие (SELECT / GET / UPDATE) и чем кончилось."""
    name, args = call["name"], call.get("args", {})
    bad = result.startswith(("ERROR", "EMPTY"))
    outcome = "✗ " + _short(result, 60) if bad else None
    if name == "sql_query":
        q = " ".join(str(args.get("query", "")).split())
        verb = q.split(" ", 1)[0].upper() if q else "SQL"
        rows = max(len(result.splitlines()) - 1, 0)
        return f"   🗄  {verb:<6} tx            → {outcome or f'{rows} строк'}   [{_short(q, 60)}]"
    if name == "exchange_rate":
        what = f"{args.get('currency', '?')} {args.get('date_iso', '?')}"
        return f"   🌐 GET    nationalbank.kz → {outcome or _short(result, 50)}   [{what}]"
    if name == "find_recurring":
        n = max(len(result.splitlines()) - 1, 0)
        return f"   🗄  SELECT tx (регулярные) → {outcome or f'{n} платежей'}"
    if name == "tag_transactions":
        ids = args.get("transaction_ids", [])
        return f"   ✏️  UPDATE tx.tag «{args.get('tag', '')}» ({len(ids)} операц.) → {outcome or _short(result, 50)}"
    if name == "forecast_month":
        m = re.search(r"ПРОГНОЗ остатка на конец месяца: ~(-?\d+)", result)
        user = f" · доход со слов: {args['expected_income']:.0f}" if args.get("expected_income") is not None else ""
        need = " · ⚠️ доход не найден, спросит" if "NEED_INCOME" in result else ""
        return (f"   🧮 CALC   прогноз месяца → "
                f"{outcome or (f'остаток ~{m.group(1)} ₸' if m else _short(result, 50))}{user}{need}")
    if name == "set_category":
        return (f"   ✏️  UPDATE tx.category {args.get('counterparty', '')} → {args.get('category', '')}"
                f"   {outcome or '✓'}")
    return f"   🔧 {name} → {outcome or _short(result, 60)}"


def trace_lines(data: dict, model: str) -> list[str]:
    """Трейс агента -> короткие строки: вызовы LLM, инструменты, самопроверка."""
    lines, queue, fails = [], [], 0
    for m in data["trace"]:
        if m["type"] == "ai":
            calls = m.get("tool_calls") or []
            if calls:
                lines.append(f"   🤖 POST   {model} → вызвать: {', '.join(c['name'] for c in calls)}")
                queue.extend(calls)
            else:
                lines.append(f"   🤖 POST   {model} → ответ ({len(m['content'])} симв.)")
        elif m["type"] == "tool":
            call = queue.pop(0) if queue else {"name": m.get("tool", "?"), "args": {}}
            lines.append(describe_tool(call, m["content"]))
        elif m["type"] == "human" and m["content"].startswith("[Самопроверка]"):
            fails += 1
            lines.append(f"   🔎 самопроверка: не принят → повтор  [{_short(m['content'][32:], 60)}]")
    if data["checks"] > fails:
        lines.append("   🔎 самопроверка: ответ принят")
    return lines


# ---------------------------------------------------------------------------
# Логика бота без Telegram (её можно проверить отдельно)
# ---------------------------------------------------------------------------

class BotCore:
    def __init__(self, llm, data_dir: Path = DATA_DIR):
        self.llm = llm
        self.data_dir = data_dir
        self.data_dir.mkdir(exist_ok=True)
        self.conns: dict[int, sqlite3.Connection] = {}
        self.history: dict[int, tuple[str, str]] = {}     # последний вопрос и ответ — для уточнений
        from users_db import UsersDB
        self.users = UsersDB(self.data_dir / "users.db")    # кто пользуется ботом и какие выписки загружены
        self.users.migrate_existing(self.data_dir)

    def db_path(self, uid: int) -> Path:
        return self.data_dir / f"{uid}.db"

    def conn(self, uid: int) -> sqlite3.Connection | None:
        if uid not in self.conns and self.db_path(uid).exists():
            self.conns[uid] = sqlite3.connect(self.db_path(uid), check_same_thread=False)
        return self.conns.get(uid)

    def is_stopped(self, uid: int) -> bool:
        return self.users.is_stopped(uid)

    def stop(self, uid: int) -> None:
        """/stop: забыть всё о пользователе (выписка, метки, история вопросов, имя и username
        в users.db) и молчать до /start."""
        self.reset(uid)
        self.users.forget(uid)

    def resume_user(self, uid: int) -> None:
        if self.users.is_stopped(uid):
            self.users.set_status(uid, "active")

    def reset(self, uid: int) -> None:
        self.history.pop(uid, None)
        self.users.remove_statements(uid)
        if uid in self.conns:
            self.conns.pop(uid).close()
        self.db_path(uid).unlink(missing_ok=True)

    def load_statement(self, uid: int, pdf_path: str, source: str = "pdf", lang: str = "en") -> str:
        """Разбирает PDF, строит базу пользователя, категоризирует. Возвращает HTML-сводку."""
        from finagent import build_db, categorize_all
        from kaspi_parser import parse_statement

        st = parse_statement(pdf_path)                      # ValueError, если это не выписка Kaspi
        # Новая база строится во временном файле: если категоризация упадёт (ошибка API LLM),
        # старая выписка останется нетронутой. Старую удаляем, только когда новая готова.
        new_path = self.data_dir / f"{uid}.new.db"          # не <цифры>.db — migrate_existing её пропустит
        new_path.unlink(missing_ok=True)
        conn = None
        try:
            conn = build_db(st, str(new_path))
            categorize_all(conn, self.llm)
        except BaseException:
            if conn is not None:
                conn.close()
            new_path.unlink(missing_ok=True)
            raise
        conn.close()
        self.reset(uid)
        os.replace(new_path, self.db_path(uid))
        conn = sqlite3.connect(self.db_path(uid), check_same_thread=False)
        self.conns[uid] = conn
        self.users.add_statement(uid, self.db_path(uid).name, source, st["lang"], st["period"],
                                 len(st["transactions"]))
        spend = -sum(t["amount"] for t in st["transactions"] if t["amount"] < 0)
        income = sum(t["amount"] for t in st["transactions"] if t["amount"] > 0)
        top = conn.execute("SELECT category, -SUM(amount) s FROM tx WHERE amount < 0 "
                           "GROUP BY category ORDER BY s DESC LIMIT 3").fetchall()
        end = date.fromisoformat(st["period"][1])
        return tr(lang, "loaded", language=tr(lang, "lang_" + st["lang"]), start=st["period"][0], end=st["period"][1],
                  n=len(st["transactions"]), check=tr(lang, "check_ok" if st["checks"]["ok"] else "check_bad"),
                  spent=money(spend), income=money(income),
                  top=", ".join(f"{html.escape(cat(c, lang))} {money(s)}" for c, s in top),
                  tip=tr(lang, "tip_full" if (end + timedelta(days=1)).day == 1 else "tip_partial"))

    def start(self, uid: int, question: str, lang: str = "en"):
        """-> ('confirm', html, session) или ('done', html, None)."""
        from finagent import PRIVATE_REFUSAL, about_other_user, build_agent, start_question

        if about_other_user(question):                   # явно про другого пользователя — без LLM
            log.info("🔒 [%s] вопрос о чужих данных — отказ без LLM", uid)
            return "done", html.escape(PRIVATE_REFUSAL[lang], quote=False), None
        conn = self.conn(uid)
        session = start_question(build_agent(self.llm, conn, "full"), conn, question,
                                 history=self.history.get(uid))
        session["uid"] = uid
        session["lang"] = lang
        self.users.count_question(uid)
        session["cfg"]["tags"] = ["telegram"]
        session["cfg"]["metadata"]["telegram_user"] = uid
        log.info("▶  [%s] %s", uid, question[:100])
        return self._step(session, None)

    def resume(self, session: dict, reply: str):
        return self._step(session, reply)

    def _step(self, session, reply):
        from finagent import advance

        t0 = time.time()
        status, data = advance(session, reply)
        session["seconds"] = session.get("seconds", 0) + time.time() - t0
        if status == "confirm":
            log.info("   ⏸  ждёт кнопку «Да/Нет»: метка «%s» на %d операц.", data["tag"], len(data["rows"]))
            return "confirm", format_confirm(data, session.get("lang", "en")), session
        log.info("◀  [%s] шаги агента:\n" + "\n".join(trace_lines(data, MODEL_NAME))
                 + "\n   ✔  %.1f с · LLM: %d · инструментов: %d%s", session.get("uid", "?"),
                 session["seconds"], data["llm_calls"], data["tool_calls"],
                 f" · ОШИБКА: {data['error'][:120]}" if data["error"] else "")
        if data["answer"] and not data["error"] and "uid" in session:
            self.history[session["uid"]] = (data["question"], data["answer"])
        return "done", format_answer(data, session.get("lang", "en")), None

    PAGE = 20                                            # операций на одной странице

    def groups(self, uid: int) -> dict[str, list[tuple]]:
        """Метки пользователя и категории: (название, операций, потрачено, получено)."""
        conn = self.conn(uid)
        if conn is None:
            return {"t": [], "c": []}
        sql = ("SELECT {col}, COUNT(*), -SUM(CASE WHEN amount < 0 THEN amount ELSE 0 END), "
               "SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END) FROM tx WHERE {col} != '' "
               "GROUP BY {col} ORDER BY 3 DESC, 4 DESC")
        return {"t": conn.execute(sql.format(col="tag")).fetchall(),
                "c": conn.execute(sql.format(col="category")).fetchall()}

    def groups_summary(self, uid: int, g: dict, lang: str = "en") -> str:
        tags_spent = sum(x[2] for x in g["t"])
        cats_spent = sum(x[2] for x in g["c"])
        tags_line = (tr(lang, "tags_line", n=len(g["t"]), spent=money(tags_spent)) if g["t"]
                     else tr(lang, "tags_none"))
        return tr(lang, "groups", tags=tags_line, n=len(g["c"]), spent=money(cats_spent))

    def group_page(self, uid: int, kind: str, name: str, page: int = 0, lang: str = "en") -> tuple[str, int]:
        """Операции метки (kind='t') или категории (kind='c') — одна страница, с настоящими именами.

        LLM не нужна: это обычный запрос к локальной базе. -> (html, число страниц)."""
        from finagent import Pseudonymizer

        conn = self.conn(uid)
        ps = Pseudonymizer(conn)
        col = "tag" if kind == "t" else "category"
        rows = conn.execute(f"SELECT date, amount, counterparty FROM tx WHERE {col} = ? ORDER BY date DESC, id",
                            (name,)).fetchall()
        pages = max(1, -(-len(rows) // self.PAGE))
        page = min(max(page, 0), pages - 1)
        chunk = rows[page * self.PAGE:(page + 1) * self.PAGE]
        # узко, чтобы строка помещалась на экран телефона без переноса
        w = max((len(money(a)) for _, a, _ in chunk), default=0)
        lines = [f"{d[8:]}.{d[5:7]} {money(a):>{w}} {_short(ps.reveal(c), 18)}" for d, a, c in chunk]
        spent = -sum(a for _, a, _ in rows if a < 0)
        got = sum(a for _, a, _ in rows if a > 0)
        totals = " · ".join(x for x in (tr(lang, "spent", x=money(spent)) if spent else "",
                                        tr(lang, "received", x=money(got)) if got else "") if x)
        icon = "🏷" if kind == "t" else "📂"
        title = ps.reveal(name) if kind == "t" else cat(name, lang)
        return (f"{icon} <b>{html.escape(title)}</b>\n\n"
                f"{tr(lang, 'ops_count', n=len(rows))} · {totals}\n\n"
                f"<pre>{html.escape(chr(10).join(lines))}</pre>"
                + (f"\n{tr(lang, 'page', p=page + 1, pages=pages)}" if pages > 1 else "")), pages

    def export(self, uid: int, lang: str = "en") -> list[tuple[str, bytes]] | None:
        """/export: CSV-файлы (имя, содержимое). Без LLM — прямо из базы пользователя."""
        conn = self.conn(uid)
        return export_csv(conn, lang) if conn is not None else None

    def chart(self, uid: int, lang: str = "en") -> tuple[bytes, str] | None:
        """/chart: картинка PNG с тратами и подпись. Без LLM — прямо из базы пользователя."""
        conn = self.conn(uid)
        return spending_chart(conn, lang=lang) if conn is not None else None


# ---------------------------------------------------------------------------
# Выгрузка в CSV для /export (без LLM)
# ---------------------------------------------------------------------------

def _csv_number(x: float, lang: str = "ru") -> str:
    """Число для Excel: без пробелов; дробная часть через запятую (русский Excel) или точку (английский)."""
    if abs(x - round(x)) < 0.005:
        return f"{x:.0f}"
    return f"{x:.2f}".replace(".", ",") if lang == "ru" else f"{x:.2f}"


def export_csv(conn: sqlite3.Connection, lang: str = "en") -> list[tuple[str, bytes]]:
    """Два файла:
    * operations_<период>.csv — все операции: дата, сумма, тип, получатель, категория, метка;
    * summary_<период>.csv    — итог: траты по категориям и месяцам, строки «Итого» и «Поступления».
    Формат под Excel: UTF-8 с BOM (кириллица открывается без кракозябр); разделитель «;» и дробная
    часть через запятую для русского Excel, «,» и точка — для английского."""
    import csv
    import io

    from finagent import Pseudonymizer

    ps = Pseudonymizer(conn)                             # имена — настоящие: это данные самого пользователя
    info = dict(conn.execute("SELECT key, value FROM statement_info"))
    period = f"{info['period_start']}_{info['period_end']}"

    def to_bytes(rows: list[list]) -> bytes:
        buf = io.StringIO()
        csv.writer(buf, delimiter=";" if lang == "ru" else ",", lineterminator="\r\n").writerows(rows)
        return buf.getvalue().encode("utf-8-sig")

    num = lambda x: _csv_number(x, lang)                # noqa: E731
    op_names = OP_NAMES_BY_LANG[lang]
    ops = [list(tr(lang, "csv_ops"))]
    for d, a, op, cp, category, tag, pend in conn.execute(
            "SELECT date, amount, op, counterparty, category, tag, pending FROM tx ORDER BY date, id"):
        ops.append([d, num(a), op_names.get(op, op), ps.reveal(cp), cat(category, lang), tag or "",
                    tr(lang, "csv_yes") if pend else ""])

    months = [m for (m,) in conn.execute("SELECT DISTINCT substr(date, 1, 7) FROM tx ORDER BY 1")]
    spent = {(m, c): s for m, c, s in conn.execute(
        "SELECT substr(date, 1, 7), category, -SUM(amount) FROM tx WHERE amount < 0 GROUP BY 1, 2")}
    income = dict(conn.execute("SELECT substr(date, 1, 7), SUM(amount) FROM tx WHERE amount > 0 GROUP BY 1"))
    cats = sorted({c for _, c in spent}, key=lambda c: -sum(spent.get((m, c), 0) for m in months))
    end = date.fromisoformat(info["period_end"])
    partial = (end + timedelta(days=1)).day != 1
    head = [f"{MONTHS_FULL[lang][int(m[5:]) - 1]} {m[:4]}"
            + (upto(lang, end.day) if partial and m == info["period_end"][:7] else "") for m in months]
    summary = [[tr(lang, "csv_cat"), *head, tr(lang, "csv_total")]]
    for c in cats:
        row = [spent.get((m, c), 0) for m in months]
        summary.append([cat(c, lang), *map(num, row), num(sum(row))])
    totals = [sum(spent.get((m, c), 0) for c in cats) for m in months]
    summary.append([tr(lang, "csv_total_spent"), *map(num, totals), num(sum(totals))])
    inc = [income.get(m, 0) for m in months]
    summary.append([tr(lang, "csv_income"), *map(num, inc), num(sum(inc))])
    return [(f"summary_{period}.csv", to_bytes(summary)), (f"operations_{period}.csv", to_bytes(ops))]


# ---------------------------------------------------------------------------
# График трат для /chart (matplotlib, без LLM)
# ---------------------------------------------------------------------------

CHART_OTHER = "#b3b3b3"                                 # «Остальное» — сумма мелких, серым
CHART_BLUE, CHART_BLUE_LIGHT = "#257de0", "#84b9f3"     # один цвет: величина, а не разные серии
CHART_TEXT, CHART_TEXT_2, CHART_GRID = "#191919", "#666666", "#e6e6e6"
CHART_TOP = 7                                           # категорий на графике; остальные — в «Остальное»


def spending_chart(conn: sqlite3.Connection, months: int = 6, lang: str = "en") -> tuple[bytes, str] | None:
    """Две панели одна под другой (удобно на телефоне):
    сверху — траты последнего месяца выписки по категориям, снизу — траты по месяцам.
    -> (PNG, подпись в HTML) или None, если расходов нет."""
    import io

    import matplotlib
    matplotlib.use("Agg")                               # без окна: бот рисует в памяти
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    by_month = conn.execute("SELECT substr(date, 1, 7) m, -SUM(amount) FROM tx WHERE amount < 0 "
                            "GROUP BY m ORDER BY m").fetchall()[-months:]
    if not by_month:
        return None
    info = dict(conn.execute("SELECT key, value FROM statement_info"))
    end = date.fromisoformat(info["period_end"])
    last = by_month[-1][0]
    partial = last == end.isoformat()[:7] and (end + timedelta(days=1)).day != 1   # месяц ещё идёт

    cats = conn.execute("SELECT category, -SUM(amount) s FROM tx WHERE amount < 0 AND date LIKE ? "
                        "GROUP BY category ORDER BY s DESC", (last + "%",)).fetchall()
    if len(cats) > CHART_TOP:
        cats = cats[:CHART_TOP - 1] + [("Остальное", sum(s for _, s in cats[CHART_TOP - 1:]))]

    def month_name(ym: str, with_year: bool = False) -> str:
        y, m = ym.split("-")
        return f"{MONTHS_FULL[lang][int(m) - 1]} {y}" if with_year else MONTHS[lang][int(m) - 1]

    def short_money(x: float) -> str:
        return f"{x / 1000:,.0f}k".replace(",", " ") if x >= 10_000 else f"{x:,.0f}".replace(",", " ")

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 12, "text.color": CHART_TEXT,
                         "axes.labelcolor": CHART_TEXT_2, "xtick.color": CHART_TEXT_2,
                         "ytick.color": CHART_TEXT})
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8, 10), dpi=150,
                                   gridspec_kw={"height_ratios": [max(len(cats), 3), 4], "hspace": 0.45})
    for ax in (ax1, ax2):
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(CHART_GRID)
        ax.tick_params(length=0)
        ax.set_axisbelow(True)

    # 1. Категории последнего месяца: горизонтальные столбцы, самая большая сверху
    names = [cat(c, lang) for c, _ in cats][::-1]
    values = [s for _, s in cats][::-1]
    ax1.barh(names, values, height=0.62,
             color=[CHART_OTHER if c == "Остальное" else CHART_BLUE for c, _ in cats[::-1]])
    ax1.grid(axis="x", color=CHART_GRID, linewidth=1)
    ax1.xaxis.set_major_formatter(FuncFormatter(lambda x, _: short_money(x)))
    for y, v in enumerate(values):
        ax1.text(v, y, f"  {money(v)}", va="center", fontsize=11, color=CHART_TEXT)
    ax1.set_xlim(0, max(values) * 1.32)                 # место для подписей справа
    title = tr(lang, "chart_title", month=month_name(last, True)) + (upto(lang, end.day) if partial else "")
    ax1.set_title(title, loc="left", fontsize=16, fontweight="bold", pad=14)

    # 2. По месяцам: вертикальные столбцы; незаконченный месяц — светлее и подписан
    labels = [month_name(m) for m, _ in by_month]
    totals = [s for _, s in by_month]
    colors = [CHART_BLUE] * len(totals)
    if partial:
        colors[-1] = CHART_BLUE_LIGHT
        labels[-1] += "\n" + upto(lang, end.day).strip()
    ax2.bar(labels, totals, color=colors, width=0.6)
    ax2.grid(axis="y", color=CHART_GRID, linewidth=1)
    ax2.yaxis.set_major_formatter(FuncFormatter(lambda x, _: short_money(x)))
    ax2.tick_params(axis="y", colors=CHART_TEXT_2)
    for x, v in enumerate(totals):
        ax2.text(x, v, short_money(v), ha="center", va="bottom", fontsize=11, color=CHART_TEXT)
    ax2.set_ylim(0, max(totals) * 1.15)
    ax2.set_title(tr(lang, "chart_months"), loc="left", fontsize=16, fontweight="bold", pad=14)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor="white", bbox_inches="tight", pad_inches=0.35)
    plt.close(fig)

    top_cat, top_sum = cats[0]
    caption = (f"📈 <b>{html.escape(title)}: {money(sum(s for _, s in cats))}</b>\n"
               + html.escape(tr(lang, "chart_top", cat=cat(top_cat, lang), sum=money(top_sum))))
    if len(by_month) > 1 and not partial:
        prev = by_month[-2][1]
        diff = by_month[-1][1] - prev
        caption += "\n" + tr(lang, "chart_vs", sign="+" if diff >= 0 else "−", diff=money(abs(diff)),
                              pct=f"{abs(diff) / prev * 100:.0f}")
    return buf.getvalue(), caption


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------

# Кнопка под полем ввода -> действие (кнопки узнаются на обоих языках)
BUTTON_ACTIONS = {text: action for texts in BUTTONS.values() for action, text in texts.items()}
BUTTON_ACTIONS["🏷 Метки"] = "tags"                      # старая кнопка у тех, кто не открывал меню заново


def build_app(token: str, core: BotCore, allowed: set[int]):
    from telegram import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonCommands,
                          MenuButtonWebApp, ReplyKeyboardMarkup, ReplyKeyboardRemove, Update, WebAppInfo)
    from telegram.constants import ChatAction, ParseMode
    from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                              MessageHandler, filters)

    menus = {lang: ReplyKeyboardMarkup([[BUTTONS[lang][a] for a in row] for row in MENU_LAYOUT], resize_keyboard=True)
             for lang in BUTTONS}

    def L(update: Update) -> str:
        """Язык бота для человека: выбранный в /language, иначе английский (язык Telegram не учитывается)."""
        u = update.effective_user
        if u is None:
            return "en"
        return core.users.ui_lang(u.id) or "en"

    async def set_app_button(bot, chat_id: int, lang: str):
        """Кнопка Mini App слева от поля ввода — на языке человека."""
        if not web_url:
            return
        try:
            await bot.set_chat_menu_button(chat_id=chat_id,
                                           menu_button=MenuButtonWebApp(BUTTONS[lang]["app"], WebAppInfo(web_url)))
        except Exception as e:
            log.warning("Не удалось поставить кнопку Mini App: %s", e)

    menu_button_set: dict[int, str] = {}                    # кому на каком языке поставили «📊 Открыть»
    allowed_users = {x for x in allowed if x > 0}           # Telegram ID людей
    allowed_groups = {x for x in allowed if x < 0}          # ID групп: пускаем всех их участников
    access_cache: dict[int, tuple[bool, float]] = {}        # uid -> (есть доступ, до какого времени верить)
    from voice import SpeechToText
    stt = SpeechToText() if SpeechToText.available() else None   # нет faster-whisper — голосовые выключены

    async def has_access(bot, uid: int) -> bool:
        """Человек в списке или состоит в одной из разрешённых групп (спрашиваем у Telegram, кэш 10 мин)."""
        if uid in allowed_users:
            return True
        cached = access_cache.get(uid)
        if cached and cached[1] > time.time():
            return cached[0]
        ok = False
        for gid in allowed_groups:
            try:
                m = await bot.get_chat_member(gid, uid)
            except Exception as e:                           # бота нет в группе, неверный ID и т.п.
                log.warning("Не могу проверить участника группы %s: %s", gid, e)
                continue
            if m.status in ("creator", "administrator", "member") or (
                    m.status == "restricted" and getattr(m, "is_member", False)):
                ok = True
                break
        access_cache[uid] = (ok, time.time() + (600 if ok else 60))   # вышел из группы — доступ пропадёт за ≤10 мин
        return ok

    async def send(update: Update, text: str, **kw):
        for part in split_message(text):
            await update.effective_chat.send_message(part, parse_mode=ParseMode.HTML, **kw)

    async def guard(update: Update) -> bool:
        uid = update.effective_user.id
        chat = update.effective_chat
        if chat.type != "private":                          # выписки и траты — только в личке, не при всех
            me = await update.get_bot().get_me()
            await chat.send_message(tr(L(update), "private_only", bot=me.username))
            return False
        access = await has_access(update.get_bot(), uid)
        if access and core.is_stopped(uid):
            await update.effective_chat.send_message(tr(L(update), "is_stopped"), reply_markup=ReplyKeyboardRemove())
            return False
        if access:
            u = update.effective_user
            core.users.touch(uid, u.first_name, u.username, u.language_code)
            lang_now = L(update)
            if menu_button_set.get(uid) != lang_now:         # кнопка Mini App — на языке человека; сменился язык — ставим заново
                menu_button_set[uid] = lang_now
                await set_app_button(update.get_bot(), chat.id, lang_now)
            return True
        lang = L(update)
        await update.effective_chat.send_message(
            tr(lang, "closed", uid=uid, group=tr(lang, "closed_group") if allowed_groups else ""),
            parse_mode=ParseMode.HTML)
        return False

    async def groupid(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Работает и в группе: показывает ID чата, чтобы вписать его в .env."""
        chat = update.effective_chat
        what = tr(L(update), "groupid_group" if chat.type != "private" else "groupid_private")
        await chat.send_message(f"{what}: <code>{chat.id}</code>", parse_mode=ParseMode.HTML)

    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
        core.resume_user(update.effective_user.id)          # после /stop — снова как новый
        if await guard(update):
            lang = L(update)
            await update.message.reply_text(tr(lang, "hello") + tr(lang, "help"), parse_mode=ParseMode.HTML,
                                            reply_markup=menus[lang])

    async def language(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/language: выбрать язык бота вручную (если Telegram сообщает не тот язык)."""
        if await guard(update):
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("🇬🇧 English", callback_data="lang:en"),
                                        InlineKeyboardButton("🇷🇺 Русский", callback_data="lang:ru")]])
            await update.message.reply_text(tr(L(update), "lang_pick"), reply_markup=kb)

    async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await guard(update):
            await send(update, tr(L(update), "help"), reply_markup=menus[L(update)])

    async def load(update: Update, pdf_path: str, source: str = "pdf"):
        lang = L(update)
        msg = await update.message.reply_text(tr(lang, "parsing"))
        try:
            summary = await asyncio.to_thread(core.load_statement, update.effective_user.id, pdf_path, source, lang)
            await msg.edit_text(summary, parse_mode=ParseMode.HTML)
        except Exception as e:                      # не выписка Kaspi, битый PDF и т.п.
            log.warning("Не удалось разобрать выписку: %s", e)
            await msg.edit_text(tr(lang, "parse_failed", err=html.escape(str(e)[:200])), parse_mode=ParseMode.HTML)

    async def demo(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await guard(update):
            demo_pdf = f"statement_{'ru' if L(update) == 'ru' else 'en'}.pdf"      # декабрь ещё идёт
            await load(update, str(ROOT / "data" / "december" / demo_pdf), "demo")

    async def document(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await guard(update):
            return
        doc = update.message.document
        if not (doc.file_name or "").lower().endswith(".pdf"):
            await update.message.reply_text(tr(L(update), "send_pdf"))
            return
        with tempfile.TemporaryDirectory() as tmp:          # PDF удаляется сразу после разбора
            path = os.path.join(tmp, "statement.pdf")
            await (await doc.get_file()).download_to_drive(path)
            await load(update, path)

    async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await guard(update):
            return
        core.stop(update.effective_user.id)
        context.user_data.clear()
        await update.message.reply_text(
            tr(L(update), "stopped"),
            parse_mode=ParseMode.HTML, reply_markup=ReplyKeyboardRemove())

    async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await guard(update):
            core.reset(update.effective_user.id)
            context.user_data.clear()
            await update.message.reply_text(tr(L(update), "reset_done"))

    def groups_keyboard(uid: int, g: dict, lang: str):
        from finagent import Pseudonymizer
        ps = Pseudonymizer(core.conn(uid))

        def label(icon, name, n, spent, got):
            amount = money(spent) if spent else "+" + money(got)
            return f"{icon} {_short(name, 22)} · {amount}"
        rows = [[InlineKeyboardButton(label("🏷", ps.reveal(x[0]), *x[1:]), callback_data=f"g:t:{i}:0")]
                for i, x in enumerate(g["t"])]
        cats = [InlineKeyboardButton(label("", cat(x[0], lang), *x[1:]).strip(), callback_data=f"g:c:{i}:0")
                for i, x in enumerate(g["c"])]
        rows += [cats[i:i + 2] for i in range(0, len(cats), 2)]
        return InlineKeyboardMarkup(rows)

    async def tags(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await guard(update):
            return
        uid, lang = update.effective_user.id, L(update)
        if core.conn(uid) is None:
            await update.message.reply_text(tr(lang, "need_statement"))
            return
        g = core.groups(uid)
        context.user_data["groups"] = {k: [x[0] for x in v] for k, v in g.items()}
        await update.message.reply_text(core.groups_summary(uid, g, lang), parse_mode=ParseMode.HTML,
                                        reply_markup=groups_keyboard(uid, g, lang))

    async def voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Голосовое -> текст локально (voice.py) -> тот же путь, что у текстового вопроса."""
        if not await guard(update):
            return
        if stt is None:
            await update.message.reply_text(tr(L(update), "voice_off"))
            return
        from voice import MAX_SECONDS
        media = update.message.voice or update.message.audio
        if (media.duration or 0) > MAX_SECONDS:
            await update.message.reply_text(tr(L(update), "voice_long", sec=MAX_SECONDS))
            return
        msg = await update.message.reply_text(tr(L(update), "listening"))
        with tempfile.TemporaryDirectory() as tmp:          # аудио удаляется сразу после распознавания
            path = os.path.join(tmp, "voice")
            await (await media.get_file()).download_to_drive(path)
            text, lang = await asyncio.to_thread(stt.transcribe, path)
        if not text:
            await msg.edit_text(tr(L(update), "voice_unclear"))
            return
        log.info("🎤 [%s] распознано (%s): %s", update.effective_user.id, lang, text[:100])
        await ask_agent(update, context, text, msg)          # «Слушаю…» → «Думаю…» → ответ, без расшифровки

    async def send_chart(update: Update):
        uid, lang = update.effective_user.id, L(update)
        if core.conn(uid) is None:
            await update.message.reply_text(tr(lang, "need_statement"))
            return
        await update.effective_chat.send_action(ChatAction.UPLOAD_PHOTO)
        result = await asyncio.to_thread(core.chart, uid, lang)
        if result is None:
            await update.message.reply_text(tr(lang, "no_spending"))
            return
        png, caption = result
        await update.message.reply_photo(png, caption=caption, parse_mode=ParseMode.HTML, reply_markup=menus[lang])

    async def send_export(update: Update):
        uid, lang = update.effective_user.id, L(update)
        if core.conn(uid) is None:
            await update.message.reply_text(tr(lang, "need_statement"))
            return
        await update.effective_chat.send_action(ChatAction.UPLOAD_DOCUMENT)
        files = await asyncio.to_thread(core.export, uid, lang)
        captions = {0: tr(lang, "export_summary"), 1: tr(lang, "export_ops")}
        for i, (name, data) in enumerate(files):
            await update.message.reply_document(data, filename=name, caption=captions.get(i),
                                                parse_mode=ParseMode.HTML)

    async def export(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await guard(update):
            await send_export(update)

    async def chart(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await guard(update):
            await send_chart(update)

    async def open_group(query, context, uid: int, data: str, lang: str):
        """g:list — вернуться к списку; g:<t|c>:<номер>:<страница> — операции группы."""
        g = core.groups(uid)
        if data == "g:list" or core.conn(uid) is None:
            context.user_data["groups"] = {k: [x[0] for x in v] for k, v in g.items()}
            await query.edit_message_text(core.groups_summary(uid, g, lang), parse_mode=ParseMode.HTML,
                                          reply_markup=groups_keyboard(uid, g, lang))
            return
        _, kind, idx, page = data.split(":")
        names = context.user_data.get("groups") or {k: [x[0] for x in v] for k, v in g.items()}
        if int(idx) >= len(names.get(kind, [])):
            await query.edit_message_text(tr(lang, "list_stale"))
            return
        text, pages = core.group_page(uid, kind, names[kind][int(idx)], int(page), lang)
        page = min(int(page), pages - 1)
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("◀️", callback_data=f"g:{kind}:{idx}:{page - 1}"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton("▶️", callback_data=f"g:{kind}:{idx}:{page + 1}"))
        kb = [nav] if nav else []
        kb.append([InlineKeyboardButton(tr(lang, "back_to_list"), callback_data="g:list")])
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb))

    async def text(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await guard(update):
            return
        q = update.message.text.strip()
        action = BUTTON_ACTIONS.get(q)
        if action == "tags":
            return await tags(update, context)
        if action == "help":
            return await help_cmd(update, context)
        if action == "chart":
            return await send_chart(update)
        if action == "export":
            return await send_export(update)
        if action == "app":
            return await open_app(update, context)
        await ask_agent(update, context, QUESTIONS[L(update)].get(action, q))

    async def ask_agent(update: Update, context: ContextTypes.DEFAULT_TYPE, q: str, msg=None):
        """msg — уже отправленное сообщение-статус (у голосовых «🎤 Слушаю…»): его и меняем."""
        uid, lang = update.effective_user.id, L(update)

        async def say(text):
            await (msg.edit_text(text) if msg else update.message.reply_text(text))

        if core.conn(uid) is None:
            return await say(tr(lang, "need_statement"))
        if context.user_data.get("session"):
            return await say(tr(lang, "answer_first"))
        if msg:
            await msg.edit_text(tr(lang, "thinking"))
        else:
            msg = await update.message.reply_text(tr(lang, "thinking"))
        await update.effective_chat.send_action(ChatAction.TYPING)
        status, body, session = await asyncio.to_thread(core.start, uid, q, lang)
        await show(update, context, msg, status, body, session)

    def menu_command(action: str):
        async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
            if await guard(update):
                await ask_agent(update, context, QUESTIONS[L(update)][action])
        return handler

    async def show(update, context, msg, status, body, session):
        if status == "confirm":
            context.user_data["session"] = session
            lang = L(update)                                  # ответ агенту — всегда «да»/«нет»
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(tr(lang, "yes"), callback_data="confirm:да"),
                                        InlineKeyboardButton(tr(lang, "no"), callback_data="confirm:нет")]])
            await msg.edit_text(body, parse_mode=ParseMode.HTML, reply_markup=kb)
        else:
            parts = split_message(body)
            await msg.edit_text(parts[0], parse_mode=ParseMode.HTML)
            for p in parts[1:]:
                await update.effective_chat.send_message(p, parse_mode=ParseMode.HTML)

    async def button(update: Update, context: ContextTypes.DEFAULT_TYPE):
        query, lang = update.callback_query, L(update)
        access = await has_access(update.get_bot(), update.effective_user.id)
        if not access or core.is_stopped(update.effective_user.id):
            await query.answer(tr(lang, "btn_stopped" if access else "btn_no_access"))
            return
        await query.answer()
        if query.data.startswith("g:"):
            await open_group(query, context, update.effective_user.id, query.data, lang)
            return
        if query.data in ("lang:en", "lang:ru"):
            new = query.data[5:]
            core.users.set_ui_lang(update.effective_user.id, new)
            await query.edit_message_text(tr(new, "lang_set"))
            await set_app_button(update.get_bot(), update.effective_chat.id, new)
            menu_button_set[update.effective_user.id] = new
            await send(update, tr(new, "help"), reply_markup=menus[new])     # новые кнопки внизу — сразу
            return
        kind, _, value = query.data.partition(":")
        session = context.user_data.pop("session", None)
        if session is None:
            await query.edit_message_reply_markup(None)
            return
        await query.edit_message_text(query.message.text_html + "\n\n" + tr(lang, "confirmed" if value == "да" else "cancelled"),
                                      parse_mode=ParseMode.HTML)
        msg = await update.effective_chat.send_message(tr(lang, "continuing"))
        status, body, session = await asyncio.to_thread(core.resume, session, value)
        await show(update, context, msg, status, body, session)

    async def on_error(update, context: ContextTypes.DEFAULT_TYPE):
        from telegram.error import BadRequest
        if isinstance(context.error, BadRequest) and "not modified" in str(context.error):
            return
        log.exception("Ошибка при обработке сообщения", exc_info=context.error)
        if isinstance(update, Update) and update.effective_chat:
            if context.user_data:
                context.user_data.pop("session", None)
            await update.effective_chat.send_message(tr(L(update), "error", err=type(context.error).__name__))

    web_url = os.environ.get("WEBAPP_URL", "").strip()
    web_url = web_url if web_url.startswith("https://") else ""   # Telegram открывает Mini App только по HTTPS
    web_state: dict = {}

    async def web_can_use(uid: int) -> bool:
        """Тот же доступ, что у бота: список/группа и не нажат /stop."""
        return await has_access(app.bot, uid) and not core.is_stopped(uid)

    async def open_app(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await guard(update):
            return
        if not web_url:
            await update.message.reply_text(tr(L(update), "app_off"))
            return
        lang = L(update)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(BUTTONS[lang]["app"], web_app=WebAppInfo(web_url))]])
        await update.message.reply_text(tr(lang, "app_open"), reply_markup=kb)

    async def post_init(application: Application):
        for gid in allowed_groups:                           # сразу видно, если бота нет в группе
            try:
                chat = await application.bot.get_chat(gid)
                print(f"Доступ по группе: «{chat.title}» ({gid})")
            except Exception as e:
                print(f"⚠️  Группа {gid} недоступна боту ({e}). Добавьте бота в группу и перезапустите.")
        if stt is None:
            print("🎤 Голосовые выключены: pip install faster-whisper")
        else:                                                 # первый запуск — скачивание модели (~480 МБ)
            print(f"🎤 Загружаю Whisper ({stt.model_name}) для голосовых…")
            print(f"🎤 Whisper готов за {await asyncio.to_thread(stt.load):.0f} с.")
        # Mini App: сервер на 127.0.0.1, наружу — через туннель с HTTPS-адресом WEBAPP_URL
        if web_url:
            from webapp import make_web_app, start_server
            port = int(os.environ.get("WEBAPP_PORT", "8080"))
            web = make_web_app(token, core.db_path, web_can_use, core.users.ui_lang)
            web_state["runner"] = await start_server(web, port)
            print(f"📊 Mini App: http://127.0.0.1:{port} → {web_url}")
        elif os.environ.get("WEBAPP_URL"):
            print("⚠️  WEBAPP_URL должен начинаться с https:// — Mini App выключен.")
        # Слева от поля ввода: кнопка Mini App, если она настроена, иначе список команд
        # Меню команд: английское по умолчанию, русское — тем, у кого Telegram на русском
        await application.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS_BY_LANG["en"]])
        await application.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS_BY_LANG["ru"]], language_code="ru")
        await application.bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(BUTTONS["en"]["app"], WebAppInfo(web_url)) if web_url else MenuButtonCommands())

    async def post_shutdown(application: Application):
        if web_state.get("runner"):
            await web_state["runner"].cleanup()

    app = Application.builder().token(token).post_init(post_init).post_shutdown(post_shutdown).build()
    app.add_handler(CommandHandler("app", open_app))
    app.add_handler(CommandHandler("forecast", menu_command("forecast")))
    app.add_handler(CommandHandler("spending", menu_command("spending")))
    app.add_handler(CommandHandler("subscriptions", menu_command("subscriptions")))
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("groupid", groupid))
    app.add_handler(CommandHandler("stop", stop))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("language", language))
    app.add_handler(CommandHandler("demo", demo))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("tags", tags))
    app.add_handler(CommandHandler("chart", chart))
    app.add_handler(CommandHandler("export", export))
    app.add_handler(MessageHandler(filters.Document.ALL, document))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, voice))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text))
    app.add_handler(CallbackQueryHandler(button))
    app.add_error_handler(on_error)
    return app


def main() -> None:
    # Технические сообщения библиотек (и URL с токеном бота) — только при ошибках; наш лог — подробно
    logging.basicConfig(format="%(asctime)s %(message)s", datefmt="%H:%M:%S", level=logging.WARNING)
    log.setLevel(logging.INFO)
    load_env()
    missing = [k for k in ("GOOGLE_API_KEY", "TELEGRAM_BOT_TOKEN") if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"В .env не хватает: {', '.join(missing)}")
    # Люди (положительные ID) и группы (отрицательные, вида -100…): в TELEGRAM_ALLOWED_USERS
    # или отдельно в TELEGRAM_ALLOWED_GROUPS
    raw = os.environ.get("TELEGRAM_ALLOWED_USERS", "") + "," + os.environ.get("TELEGRAM_ALLOWED_GROUPS", "")
    allowed = {int(x) for x in re.findall(r"-?\d+", raw)}
    if not allowed:
        print("TELEGRAM_ALLOWED_USERS пуст: напишите боту /start — он пришлёт ваш ID, "
              "добавьте его в .env и перезапустите бота.")

    from chat import langsmith_status, make_llm
    global MODEL_NAME
    tracing = langsmith_status()
    llm, MODEL_NAME = make_llm()
    app = build_app(os.environ["TELEGRAM_BOT_TOKEN"], BotCore(llm), allowed)
    print(f"Бот запущен (модель {MODEL_NAME}). Остановить — Ctrl+C.")
    print(f"LangSmith: {tracing}")
    app.run_polling()


if __name__ == "__main__":
    main()

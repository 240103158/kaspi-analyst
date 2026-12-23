# %% [markdown]
# ## 3. База данных и псевдонимы
#
# Выписка разбирается парсером и сохраняется в SQLite.
# **Имена людей заменяются псевдонимами** (`Person_1`, `Person_2`, …) ещё при загрузке:
# отправкой в LLM, а в ответе псевдонимы заменяются обратно.
#
# Так же скрываются магазины-ИП, названные по фамилии владельца («ИП АХМЕТОВА А.А.»,
# «IP ZHAKSYLYK» → `ИП_1`): это тоже персональные данные. Обычные названия (Magnum, Yandex Go)
# остаются — по ним определяется категория.

# %%
import json
import re
import sqlite3
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta

CATEGORIES = [
    "Продукты", "Кафе и рестораны", "Транспорт", "Подписки", "Связь", "Покупки",
    "Здоровье", "Развлечения", "Образование", "Услуги", "Путешествия", "Подарки",
    "Сбережения", "Переводы", "Снятие наличных", "Пополнение", "Другое",
]

_UP = "A-ZА-ЯЁӘҒҚҢӨҰҮҺІ"
PERSON_RE = re.compile(rf"^([{_UP}][^\s,.]+ [{_UP}]\.)(?:,\s*(.+))?$")
# «ИП АХМЕТОВА А.А.», «IP ZHAKSYLYK», «ЖК Сериков» — магазин, названный по фамилии владельца.
# Это тоже персональные данные: такие названия заменяются на ИП_N, как имена людей на Person_N.
SOLE_TRADER_RE = re.compile(r"^(?:ИП|IP|ЖК|ЖКС)\s+([^\s,.]+)", re.I)

SCHEMA = """
CREATE TABLE tx (               -- то, что видит LLM
    id INTEGER PRIMARY KEY,     -- номер операции (1 = самая новая)
    date TEXT,                  -- YYYY-MM-DD
    amount REAL,                -- в тенге; < 0 расход, > 0 приход
    op TEXT,                    -- purchase | topup | transfer | withdrawal | other
    counterparty TEXT,          -- магазин/организация, псевдоним человека (Person_N) или ИП по фамилии (ИП_N)
    is_person INTEGER,          -- 1 = перевод человеку / от человека
    category TEXT,
    tag TEXT,                   -- метка пользователя, '' если нет
    pending INTEGER             -- 1 = операция в ожидании
);
CREATE TABLE people (alias TEXT PRIMARY KEY, real_name TEXT, first_name TEXT);  -- скрыто от LLM (люди и ИП)
CREATE TABLE merchant_category (counterparty TEXT PRIMARY KEY, category TEXT, source TEXT);
CREATE TABLE statement_info (key TEXT PRIMARY KEY, value TEXT);
"""
HIDDEN_TABLES = {"people"}


def build_db(statement: dict, db_path: str) -> sqlite3.Connection:
    """Создаёт базу из результата parse_statement(). Имена людей -> псевдонимы."""
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.executescript("DROP TABLE IF EXISTS tx; DROP TABLE IF EXISTS people;"
                       "DROP TABLE IF EXISTS merchant_category; DROP TABLE IF EXISTS statement_info;"
                       + SCHEMA)
    aliases: dict[str, str] = {}
    traders: dict[str, str] = {}
    for i, t in enumerate(statement["transactions"], 1):
        cp, is_person = t["details"], 0
        m = PERSON_RE.match(t["details"])
        trader = SOLE_TRADER_RE.match(t["details"])
        if m and t["op"] in ("transfer", "topup"):
            name, bank = m.group(1), m.group(2)
            key = name.upper()
            if key not in aliases:
                aliases[key] = f"Person_{len(aliases) + 1}"
                display = name if not name.isupper() else name.title()
                conn.execute("INSERT INTO people VALUES (?,?,?)",
                             (aliases[key], display, display.split()[0]))
            cp = aliases[key] + (f", {bank}" if bank else "")
            is_person = 1
        elif trader and len(trader.group(1)) >= 3:
            key = t["details"].upper()
            if key not in traders:
                traders[key] = f"ИП_{len(traders) + 1}"
                conn.execute("INSERT INTO people VALUES (?,?,?)", (traders[key], t["details"], t["details"]))
            cp = traders[key]
        conn.execute("INSERT INTO tx VALUES (?,?,?,?,?,?,?,?,?)",
                     (i, t["date"], t["amount"], t["op"], cp, is_person, None, "", int(t["pending"])))
    info = {"period_start": statement["period"][0], "period_end": statement["period"][1],
            "opening_balance": statement["opening"], "closing_balance": statement["closing"],
            "language": statement["lang"]}
    conn.executemany("INSERT INTO statement_info VALUES (?,?)", [(k, str(v)) for k, v in info.items()])
    conn.commit()
    return conn


class Pseudonymizer:
    """Заменяет имена людей в тексте на псевдонимы и обратно."""

    def __init__(self, conn: sqlite3.Connection):
        self.people = conn.execute("SELECT alias, real_name, first_name FROM people").fetchall()

    @staticmethod
    def _stem(first: str) -> str:
        f = first.lower()
        return f[:-1] if len(f) >= 4 and f[-1] in "аяеиыоуә" else f

    _LAT = {"а": "a", "ә": "(?:a|ae|ä)", "б": "b", "в": "v", "г": "g", "ғ": "(?:g|gh)", "д": "d", "е": "(?:e|ye)",
            "ё": "(?:yo|e)", "ж": "(?:zh|j)", "з": "z", "и": "(?:i|y)", "й": "(?:i|y|j)", "к": "k", "қ": "(?:k|q)",
            "л": "l", "м": "m", "н": "n", "ң": "(?:n|ng)", "о": "o", "ө": "(?:o|oe|ö)", "п": "p", "р": "r", "с": "s",
            "т": "t", "у": "u", "ұ": "u", "ү": "(?:u|ue|ü)", "ф": "f", "х": "(?:kh|h)", "һ": "h", "ц": "ts",
            "ч": "ch", "ш": "sh", "щ": "(?:sch|shch)", "ъ": "'?", "ы": "(?:y|i)", "і": "i", "ь": "'?", "э": "e",
            "ю": "(?:yu|iu)", "я": "(?:ya|ia)"}

    @classmethod
    def name_pattern(cls, first: str) -> str:
        """Регулярка для имени в любой форме:
        * полное имя + до 5 букв окончания: Ерланға, Ерланнан, Айгеримдерге, Дананың, Ерланом;
        * русские падежи имён на гласную: Даны, Дане, Дану, Даной;
        * латиницей: Dana, Erlan, Aigerim, Mukagali (+ окончания: Danaga, Erlan's).
        Короткие имена (1–2 буквы) — только точное совпадение, чтобы не прятать обычные слова."""
        f = first.lower()
        if len(f) <= 2:
            return rf"\b{re.escape(f)}\b"
        parts = [rf"{re.escape(f)}\w{{0,5}}"]
        stem = cls._stem(first)
        if stem != f:
            parts.append(rf"{re.escape(stem)}(?:ы|и|е|у|ю|ой|ою|ей|ею)")
        if re.search(r"[а-яёәғқңөұүһі]", f):
            parts.append("".join(cls._LAT.get(ch, re.escape(ch)) for ch in f) + r"\w{0,5}")
        return r"\b(?:" + "|".join(parts) + r")\b"

    def hide(self, text: str) -> str:
        for alias, real, first in self.people:
            text = re.sub(re.escape(real), alias, text, flags=re.I)
            text = re.sub(self.name_pattern(first), alias, text, flags=re.I)
        return text

    def reveal(self, text: str) -> str:
        # Person_10 раньше Person_1, чтобы не испортить двузначные номера
        for alias, real, _ in sorted(self.people, key=lambda p: -len(p[0])):
            text = text.replace(alias, real)
        return text


def read_only_authorizer(action, arg1, arg2, dbname, source):
    """Инструменту SQL разрешено только читать, и не таблицу people."""
    if action == sqlite3.SQLITE_READ and arg1 in HIDDEN_TABLES:
        return sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


# %% [markdown]
# ## 4. Категоризация магазинов
#
# Простые случаи решаются правилами: пополнение → «Пополнение», снятие → «Снятие наличных»,
# перевод человеку → «Переводы». Названия магазинов категоризирует LLM, **за один вызов на
# пачку из 40 названий**; результат кэшируется в таблице `merchant_category`, поэтому
# каждое название отправляется в LLM один раз. В LLM уходят только названия магазинов.

# %%
CATEGORIZE_PROMPT = """Ты категоризируешь операции по банковской карте в Казахстане.
Для каждого названия из списка выбери ОДНУ категорию из: {cats}.
Подсказки: «ТОО»/«TOO»/«IP» — это ИП или ТОО, часто это кафе/столовые/магазины;
«Отбасы банк. Пополнение депозита» — это Сбережения; аптеки — Здоровье.
Входящие поступления от организаций (зарплата, стипендия) — Пополнение.
Рядом с названием дана типичная сумма чека. Решай В ПЕРВУЮ ОЧЕРЕДЬ по названию; сумма — только
подсказка для неоднозначных названий (одинаковое слово у метро и у гипермаркета METRO).
Маленькая сумма сама по себе не означает транспорт: это может быть и магазин, и автомат с едой.
Ключи JSON — названия ровно как в списке, без суммы.
Ответь ТОЛЬКО JSON-объектом вида {{"название": "категория", ...}} без пояснений.

Названия:
{names}"""


# Названия, которые LLM путает, — решаются правилом до LLM (регистр не важен)
CATEGORY_RULES = [
    (r"metro\s*almaty|almaty\s*metro|метрополитен|метро\s*алмат|алматы\s*метро", "Транспорт"),
    (r"metro\s*cash|cash\s*&\s*carry", "Продукты"),
    (r"avtobys|onay|автобус|yandex\s*go|яндекс\s*go|indrive|uber|такси|taxi", "Транспорт"),
    (r"отбасы.*депозит|депозит", "Сбережения"),
]


def rule_category(name: str) -> str | None:
    for pattern, cat in CATEGORY_RULES:
        if re.search(pattern, name, re.I):
            return cat
    return None


def apply_category_rules(conn: sqlite3.Connection) -> int:
    """Применяет CATEGORY_RULES к магазинам (кроме исправленных пользователем). -> сколько исправлено."""
    fixed = 0
    names = [r[0] for r in conn.execute("SELECT DISTINCT counterparty FROM tx WHERE is_person=0 "
                                        "AND op IN ('purchase', 'other')")]
    for name in names:
        cat = rule_category(name)
        src = conn.execute("SELECT source FROM merchant_category WHERE counterparty=?", (name,)).fetchone()
        if cat and not (src and src[0] == "user"):
            conn.execute("INSERT OR REPLACE INTO merchant_category VALUES (?,?,?)", (name, cat, "rule"))
            fixed += conn.execute("UPDATE tx SET category=? WHERE counterparty=? AND category IS NOT ?",
                                  (cat, name, cat)).rowcount
    conn.commit()
    return fixed


def categorize_all(conn: sqlite3.Connection, llm, batch_size: int = 40) -> dict:
    """Проставляет category всем операциям. Возвращает статистику."""
    conn.execute("UPDATE tx SET category='Пополнение' WHERE op='topup'")
    conn.execute("UPDATE tx SET category='Снятие наличных' WHERE op='withdrawal'")
    conn.execute("UPDATE tx SET category='Переводы' WHERE op='transfer' AND is_person=1")

    apply_category_rules(conn)
    todo = [r[0] for r in conn.execute(
        "SELECT DISTINCT counterparty FROM tx WHERE category IS NULL AND counterparty NOT IN "
        "(SELECT counterparty FROM merchant_category)")]
    typical = {cp: round(abs(a)) for cp, a in conn.execute(
        "SELECT counterparty, AVG(amount) FROM tx WHERE category IS NULL GROUP BY counterparty")}
    llm_calls = 0
    for i in range(0, len(todo), batch_size):
        batch = todo[i:i + batch_size]
        lines = [f"{n} | обычно {typical.get(n, 0)} ₸" for n in batch]
        prompt = CATEGORIZE_PROMPT.format(cats=", ".join(CATEGORIES), names="\n".join(lines))
        text = llm_text(llm.invoke(prompt, config={"run_name": "categorize_merchants"}))
        llm_calls += 1
        try:
            raw = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
            mapping = {k.split(" | ")[0].strip(): v for k, v in raw.items()}   # на случай, если LLM добавила сумму
        except Exception:
            mapping = {}
        for name in batch:
            cat = mapping.get(name, "Другое")
            conn.execute("INSERT OR REPLACE INTO merchant_category VALUES (?,?,?)",
                         (name, cat if cat in CATEGORIES else "Другое", "llm"))
    conn.execute("UPDATE tx SET category=(SELECT category FROM merchant_category m "
                 "WHERE m.counterparty=tx.counterparty) WHERE category IS NULL")
    conn.execute("UPDATE tx SET category='Другое' WHERE category IS NULL")
    conn.commit()
    return {"merchants_sent_to_llm": len(todo), "llm_calls": llm_calls}


def llm_text(msg) -> str:
    """Текст ответа LLM (у некоторых моделей content — список частей)."""
    c = msg.content
    if isinstance(c, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)
    return c or ""


# %% [markdown]
# ## 5. Инструменты агента (все шесть написаны мной)
#
# | Инструмент | Что делает | Ошибки, которые обрабатывает |
# |---|---|---|
# | `sql_query` | SELECT по таблице `tx` | не-SELECT, синтаксис, пустой результат, доступ к скрытой таблице |
# | `find_recurring` | регулярные ежемесячные платежи | нет данных |
# | `forecast_month` | прогноз остатка на конец незаконченного месяца | нет дохода в истории → просит спросить пользователя |
# | `exchange_rate` | курс Нацбанка РК на дату (внешний API) | неверная дата, валюта, таймаут, выходной |
# | `tag_transactions` | ставит метку; **спрашивает подтверждение** | несуществующие id |
# | `set_category` | меняет категорию магазина | неизвестная категория или магазин |
#
# Инструменты никогда не бросают исключение наружу: ошибка возвращается агенту текстом
# `ERROR: ...`, чтобы он мог исправиться.

# %%
from langchain_core.tools import tool
from langgraph.types import interrupt

MAX_ROWS = 60
NBK_URL = "https://nationalbank.kz/rss/get_rates.cfm?fdate={d}"
_rate_cache: dict = {}


def make_tools(conn: sqlite3.Connection):
    """Создаёт инструменты, привязанные к конкретной базе."""

    @tool
    def sql_query(query: str) -> str:
        """Выполняет SQL-запрос SELECT (SQLite) к таблице tx и возвращает результат.
        Колонки tx: id, date (YYYY-MM-DD), amount (тенге, <0 расход, >0 приход),
        op (purchase|topup|transfer|withdrawal|other), counterparty, is_person, category, tag, pending.
        Также есть таблица statement_info(key, value) с остатками и периодом выписки."""
        q = query.strip().rstrip(";")
        if not re.match(r"(?is)^\s*(select|with)\b", q):
            return "ERROR: разрешены только запросы SELECT."
        conn.set_authorizer(read_only_authorizer)
        try:
            cur = conn.execute(q)
            rows = cur.fetchmany(MAX_ROWS + 1)
            cols = [d[0] for d in cur.description]
        except sqlite3.Error as e:
            return f"ERROR: {e}. Проверь названия колонок и синтаксис SQLite."
        finally:
            conn.set_authorizer(None)
        if not rows:
            cats = [r[0] for r in conn.execute("SELECT DISTINCT category FROM tx")]
            return ("EMPTY: запрос вернул 0 строк. Проверь фильтры. Даты в формате YYYY-MM-DD, "
                    f"период выписки {period(conn)}. Категории в базе: {cats}. "
                    "Для поиска по названию используй LIKE '%...%'.")
        out = [" | ".join(cols)] + [" | ".join("" if v is None else str(v) for v in r)
                                    for r in rows[:MAX_ROWS]]
        if len(rows) > MAX_ROWS:
            out.append(f"... (показаны первые {MAX_ROWS} строк; используй агрегаты SUM/COUNT/GROUP BY)")
        return "\n".join(out)

    @tool
    def find_recurring(min_months: int = 2) -> str:
        """Находит регулярные ежемесячные расходы (подписки, связь, депозит и т.п.): один и тот же
        получатель, примерно та же сумма (±3%), ровно один раз в месяц, примерно в тот же день
        месяца (±3 дня), минимум в min_months разных месяцах; частые магазины не считаются."""
        found = recurring_items(conn, min_months)
        if not found:
            return f"EMPTY: регулярных платежей не найдено (min_months={min_months})."
        lines = ["counterparty | avg_amount | days_of_month | months"]
        lines += [f"{r['counterparty']} | {r['avg']} | {r['days']} | {', '.join(r['months'])}" for r in found]
        return "\n".join(lines)

    @tool
    def forecast_month(expected_income: float | None = None) -> str:
        """Прогноз до конца текущего (ещё не закончившегося) месяца выписки: сколько уже потрачено
        и получено, какие регулярные платежи и поступления (зарплата, стипендия) ещё впереди,
        сколько примерно уйдёт на обычные траты и сколько останется на карте в конце месяца.
        expected_income — сумма поступлений, которые пользователь ЕЩЁ ждёт до конца месяца,
        только если он сам её назвал (например «зарплата 300 000 придёт 25-го» -> 300000).
        Она запоминается и заменяет поступления, найденные по прошлым месяцам."""
        try:
            f = month_forecast(conn, expected_income)
        except Exception as e:
            return f"ERROR: не удалось посчитать прогноз: {type(e).__name__}: {e}"
        return format_forecast(f)

    @tool
    def exchange_rate(currency: str, date_iso: str) -> str:
        """Официальный курс Национального банка РК: сколько тенге стоит 1 единица валюты
        (USD, EUR, RUB, CNY и т.д.) на дату date_iso в формате YYYY-MM-DD.
        Если на эту дату курса нет (выходной), берёт ближайший предыдущий день."""
        cur = currency.strip().upper()
        try:
            d = datetime.strptime(date_iso.strip(), "%Y-%m-%d").date()
        except ValueError:
            return f"ERROR: неверная дата '{date_iso}'. Нужен формат YYYY-MM-DD и существующая дата."
        if d > date.today():
            return f"ERROR: дата {d} в будущем, курса ещё нет."
        for back in range(0, 6):                    # выходные/праздники: ищем назад до 5 дней
            day = d - timedelta(days=back)
            try:
                rates = fetch_nbk_rates(day)
            except Exception as e:                  # таймаут, нет сети, битый XML
                return f"ERROR: API Нацбанка недоступен ({type(e).__name__}: {e}). Попробуй позже."
            if not rates:
                continue
            if cur not in rates:
                return f"ERROR: валюта '{cur}' не найдена у Нацбанка. Используй код ISO, например USD."
            note = "" if back == 0 else f" (на {d} курса нет, взят курс на {day})"
            return f"1 {cur} = {rates[cur]} KZT на {day}{note}"
        return f"ERROR: курс {cur} не найден за 6 дней до {d}."

    @tool
    def tag_transactions(transaction_ids: list[int], tag: str) -> str:
        """Ставит пользовательскую метку (tag) на операции с указанными id.
        Перед изменением показывает операции пользователю и ждёт подтверждения."""
        ids = sorted({int(i) for i in transaction_ids})
        if not ids or not tag.strip():
            return "ERROR: нужен непустой список id и непустая метка."
        rows = conn.execute(f"SELECT id, date, amount, counterparty FROM tx WHERE id IN "
                            f"({','.join('?' * len(ids))})", ids).fetchall()
        missing = set(ids) - {r[0] for r in rows}
        if missing:
            return f"ERROR: операций с id {sorted(missing)} нет. Сначала найди id через sql_query."
        total = round(sum(r[2] for r in rows), 2)
        answer = interrupt({"action": "tag", "tag": tag, "rows": rows, "total": total})
        if not (isinstance(answer, str) and answer.strip().lower() in ("да", "yes", "иә", "y", "ok")):
            return "Пользователь отказался. Метки не поставлены."
        conn.execute(f"UPDATE tx SET tag=? WHERE id IN ({','.join('?' * len(ids))})", [tag, *ids])
        conn.commit()
        return f"Готово: метка '{tag}' поставлена на {len(ids)} операций, сумма {total} KZT."

    @tool
    def set_category(counterparty: str, category: str) -> str:
        """Меняет категорию всех операций с данным получателем (counterparty — как в таблице tx)
        и запоминает это для будущих операций."""
        if category not in CATEGORIES:
            return f"ERROR: нет категории '{category}'. Доступные: {CATEGORIES}"
        n = conn.execute("UPDATE tx SET category=? WHERE counterparty=?", (category, counterparty)).rowcount
        if n == 0:
            like = [r[0] for r in conn.execute(
                "SELECT DISTINCT counterparty FROM tx WHERE counterparty LIKE ? LIMIT 5",
                (f"%{counterparty[:6]}%",))]
            return f"ERROR: получатель '{counterparty}' не найден. Похожие: {like}"
        conn.execute("INSERT OR REPLACE INTO merchant_category VALUES (?,?,?)",
                     (counterparty, category, "user"))
        conn.commit()
        return f"Готово: {n} операций '{counterparty}' теперь в категории '{category}'."

    return [sql_query, find_recurring, forecast_month, exchange_rate, tag_transactions, set_category]


def fetch_nbk_rates(day: date, timeout: float = 10.0) -> dict:
    """Курсы Нацбанка на дату: {'USD': 512.3, ...}. Пустой dict, если на дату курсов нет."""
    if ("__all__", day) in _rate_cache:
        return _rate_cache[("__all__", day)]
    url = NBK_URL.format(d=day.strftime("%d.%m.%Y"))
    with urllib.request.urlopen(url, timeout=timeout) as r:
        root = ET.fromstring(r.read())
    rates = {}
    for item in root.iter("item"):
        code, value, quant = item.findtext("title"), item.findtext("description"), item.findtext("quant")
        if code and value:
            rates[code.strip()] = round(float(value) / float(quant or 1), 4)
    _rate_cache[("__all__", day)] = rates
    return rates


def period(conn) -> str:
    info = dict(conn.execute("SELECT key, value FROM statement_info"))
    return f"{info.get('period_start')} … {info.get('period_end')}"


def recurring_items(conn, min_months: int = 2, income: bool = False) -> list[dict]:
    """Регулярные платежи (income=False) или поступления (income=True).

    Один получатель, похожая сумма (расходы ±3%, доходы ±15% — зарплата бывает разной),
    ровно раз в месяц, примерно в один день месяца (±3 дня), минимум в min_months месяцах,
    и сам получатель встречается не чаще ~1,5 раза в месяц (иначе это частый магазин).
    """
    tol = 0.15 if income else 0.03
    rows = conn.execute(f"SELECT id, counterparty, amount, date FROM tx WHERE amount {'>' if income else '<'} 0 "
                        "ORDER BY date").fetchall()
    groups: dict = {}
    for i, cp, amount, d in rows:
        groups.setdefault(cp, []).append((i, amount, d))
    found = []
    for cp, items in groups.items():
        # к подписке ходят раз в месяц; частый магазин с двумя случайно равными чеками — не подписка
        if len(items) > 1.5 * len({d[:7] for _, _, d in items}):
            continue
        for _, base, _ in items:
            similar = [(i, a, d) for i, a, d in items if abs(a - base) <= abs(base) * tol]
            months = sorted({d[:7] for _, _, d in similar})
            days = sorted({int(d[8:]) for _, _, d in similar})
            if (len(months) >= min_months and len(similar) == len(months)   # раз в месяц
                    and days[-1] - days[0] <= 3):                           # в тот же день
                found.append({"counterparty": cp, "avg": round(sum(a for _, a, _ in similar) / len(similar), 2),
                              "days": days, "months": months, "ids": [i for i, _, _ in similar],
                              "last": max(d for _, _, d in similar)})
                break
    return found


def month_forecast(conn, expected_income: float | None = None, window_days: int = 60) -> dict:
    """Прогноз остатка на конец месяца, в котором заканчивается выписка. Всё считается в Python."""
    import calendar
    import statistics

    info = dict(conn.execute("SELECT key, value FROM statement_info"))
    as_of = date.fromisoformat(info["period_end"])
    start = date.fromisoformat(info["period_start"])
    month = as_of.strftime("%Y-%m")
    days_in_month = calendar.monthrange(as_of.year, as_of.month)[1]
    days_left = days_in_month - as_of.day
    balance = float(info["closing_balance"])

    spent = -(conn.execute("SELECT SUM(amount) FROM tx WHERE amount < 0 AND date LIKE ?",
                           (month + "%",)).fetchone()[0] or 0)
    received = conn.execute("SELECT SUM(amount) FROM tx WHERE amount > 0 AND date LIKE ?",
                            (month + "%",)).fetchone()[0] or 0
    top = conn.execute("SELECT category, -SUM(amount) s FROM tx WHERE amount < 0 AND date LIKE ? "
                       "GROUP BY category ORDER BY s DESC LIMIT 4", (month + "%",)).fetchall()
    f = {"month": month, "as_of": str(as_of), "days_passed": as_of.day, "days_left": days_left,
         "days_in_month": days_in_month, "balance_now": balance, "spent_so_far": round(spent, 2),
         "received_so_far": round(received, 2), "top_categories": top}
    if days_left == 0:
        return {**f, "month_complete": True}

    # Регулярные платежи и поступления, которых в этом месяце ещё не было
    def upcoming(items):
        out = []
        for r in items:
            day = round(statistics.median(r["days"]))
            if not r["last"].startswith(month) and day > as_of.day and r["last"] >= _months_ago(as_of, 2):
                out.append({"counterparty": r["counterparty"], "amount": round(abs(r["avg"])), "day": day})
        return sorted(out, key=lambda x: x["day"])

    rec_out, rec_in = recurring_items(conn), recurring_items(conn, income=True)
    bills = upcoming(rec_out)
    incomes = upcoming(rec_in)

    # Пользователь сам назвал ожидаемый доход — запоминаем на этот месяц
    key = f"user_expected_income:{month}"
    if expected_income is not None:
        conn.execute("INSERT OR REPLACE INTO statement_info VALUES (?,?)", (key, str(float(expected_income))))
        conn.commit()
    saved = conn.execute("SELECT value FROM statement_info WHERE key=?", (key,)).fetchone()
    if saved:
        income_left, income_source = float(saved[0]), "user"
    else:
        income_left, income_source = float(sum(x["amount"] for x in incomes)), ("history" if incomes else "none")

    # Обычные траты: последние window_days дней, без регулярных платежей и крупных разовых покупок
    w_start = max(start, as_of - timedelta(days=window_days - 1))
    skip = {i for r in rec_out for i in r["ids"]}
    exp = conn.execute("SELECT id, date, -amount, counterparty FROM tx WHERE amount < 0 AND date >= ?",
                       (str(w_start),)).fetchall()
    median = statistics.median([a for _, _, a, _ in exp]) if exp else 0
    big_limit = max(30_000, 10 * median)
    big = [(d, a, c) for i, d, a, c in exp if a > big_limit and i not in skip]
    usual = [(date.fromisoformat(d), a) for i, d, a, c in exp if a <= big_limit and i not in skip]
    n_days = (as_of - w_start).days + 1
    daily = sum(a for _, a in usual) / n_days if n_days else 0
    weekly = []                                   # средний день по неделям -> разброс прогноза
    for k in range(n_days // 7):
        hi_d = as_of - timedelta(days=7 * k)
        lo_d = hi_d - timedelta(days=6)
        weekly.append(sum(a for d, a in usual if lo_d <= d <= hi_d) / 7)
    if len(weekly) >= 4:
        q = statistics.quantiles(weekly, n=4)
        d_low, d_high = q[0], q[2]
    else:
        d_low, d_high = daily * 0.8, daily * 1.2

    bills_left = sum(x["amount"] for x in bills)
    end = balance + income_left - bills_left - daily * days_left
    return {**f, "month_complete": False,
            "upcoming_bills": bills, "bills_left": bills_left,
            "upcoming_income": incomes, "income_left": income_left, "income_source": income_source,
            "daily_usual": round(daily), "daily_low": round(d_low), "daily_high": round(d_high),
            "usual_left": round(daily * days_left), "window": f"{w_start} … {as_of}",
            "big_one_offs_excluded": big,
            "balance_end": round(end),
            "balance_end_range": (round(balance + income_left - bills_left - d_high * days_left),
                                  round(balance + income_left - bills_left - d_low * days_left)),
            "safe_daily": round((balance + income_left - bills_left) / days_left)}


def _months_ago(d: date, n: int) -> str:
    """'YYYY-MM' n месяцев назад: старые, давно пропавшие подписки в прогноз не берём."""
    y, m = d.year, d.month - n
    while m <= 0:
        y, m = y - 1, m + 12
    return f"{y:04d}-{m:02d}"


def format_forecast(f: dict) -> str:
    """Результат month_forecast() -> текст для LLM: только готовые числа."""
    lines = [f"Месяц {f['month']}, данные выписки по {f['as_of']} "
             f"(прошло {f['days_passed']} из {f['days_in_month']} дней, осталось {f['days_left']}).",
             f"Остаток на карте сейчас: {f['balance_now']:.0f} KZT.",
             f"Потрачено с начала месяца: {f['spent_so_far']:.0f} KZT; получено: {f['received_so_far']:.0f} KZT.",
             "Больше всего в этом месяце: " + ", ".join(f"{c} {s:.0f}" for c, s in f["top_categories"]) + "."]
    if f["month_complete"]:
        lines.append("Месяц в выписке уже закончился — прогноз не нужен, это итог месяца.")
        return "\n".join(lines)
    bills = "; ".join(f"{b['counterparty']} {b['amount']} (обычно {b['day']}-го)" for b in f["upcoming_bills"])
    lines.append(f"Регулярные платежи, которые ещё впереди: {f['bills_left']:.0f} KZT"
                 + (f" — {bills}." if bills else " (нет)."))
    if f["income_source"] == "user":
        lines.append(f"Ожидаемые поступления до конца месяца (со слов пользователя): {f['income_left']:.0f} KZT.")
    elif f["income_source"] == "history":
        inc = "; ".join(f"{x['counterparty']} {x['amount']} (обычно {x['day']}-го)" for x in f["upcoming_income"])
        lines.append(f"Регулярные поступления, которые обычно ещё приходят в этом месяце: "
                     f"{f['income_left']:.0f} KZT — {inc}.")
    else:
        lines.append("NEED_INCOME: регулярных поступлений до конца месяца по прошлым месяцам не видно. "
                     "Спроси пользователя, ждёт ли он ещё зарплату/стипендию в этом месяце и сколько; "
                     "прогноз ниже посчитан без поступлений.")
    lines.append(f"Обычные траты: в среднем {f['daily_usual']} KZT в день (обычно от {f['daily_low']} до "
                 f"{f['daily_high']}), за {f['window']}, без регулярных платежей и крупных разовых покупок"
                 + (f" ({len(f['big_one_offs_excluded'])} шт. исключено)" if f["big_one_offs_excluded"] else "")
                 + f". На оставшиеся дни: ~{f['usual_left']} KZT.")
    lo, hi = f["balance_end_range"]
    lines.append(f"ПРОГНОЗ остатка на конец месяца: ~{f['balance_end']} KZT (диапазон {lo} … {hi}).")
    lines.append(f"Чтобы не уйти в минус, можно тратить до {f['safe_daily']} KZT в день.")
    return "\n".join(lines)


# %% [markdown]
# ## 6. Граф агента (LangGraph)
#
# ```
#            ┌─────────────┐  есть вызовы инструментов   ┌───────┐
#  START ──► │    agent    │ ──────────────────────────► │ tools │ ──┐
#            └─────────────┘ ◄───────────────────────────└───────┘   │
#                  │ финальный ответ                    (tag_transactions
#                  ▼                                     ждёт подтверждения)
#            ┌─────────────┐  ответ не прошёл проверку
#            │    check    │ ──────────► обратно в agent (не больше 2 раз)
#            └─────────────┘
#                  │ ок
#                  ▼
#                 END
# ```
#
# * **Ветка 1 — самопроверка (`check`)**: отдельный вызов LLM сверяет ответ с результатами
#   инструментов: на все ли части вопроса есть ответ, совпадают ли числа, не было ли
#   необработанных `ERROR`/`EMPTY`. Если нет — агент получает замечание и пробует снова.
# * **Ветка 2 — подтверждение**: `tag_transactions` останавливает граф (`interrupt`) и ждёт «да».
# * Вариант **no_check** — тот же граф без узла `check` (для сравнения в таблице результатов).

# %%
from typing import Annotated

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

MAX_CHECKS = 2

# Вопросы о чужих данных. В базе только выписка того, кто спрашивает: про чужие траты, баланс,
# выписку и про других пользователей бота агент отвечает одной фразой (на языке вопроса).
PRIVATE_REFUSAL = {
    "en": "🔒 That's another user's private information. I don't have access to that data.",
    "ru": "🔒 Это личная информация другого пользователя. У меня нет доступа к этим данным.",
    "kk": "🔒 Бұл басқа пайдаланушының жеке ақпараты. Менде бұл деректерге қол жеткізу жоқ.",
}

_OTHER_USER_RE = re.compile("|".join([
    r"\b(?:other|another|different)\s+(?:bot\s+)?(?:users?|accounts?|clients?|customers?)\b",
    r"\b(?:all|every|list\s+of)\s+(?:the\s+)?(?:bot\s+)?users\b",
    r"\bwho\s+(?:else\s+)?uses\s+(?:this|the|your)\s+bot\b",
    r"\b(?:users?|accounts?|clients?|telegram)\s*(?:id)?\s*[#№:]?\s*\d{5,}",
    r"\bid\s*[#№:]?\s*\d{8,}",                         # Telegram ID; id операций короче
    r"(?<![\w.])@[a-z][a-z0-9_]{4,}\b",
    r"\bдруг(?:ой|ого|ому|им|ом|ие|их|ими)\s+(?:пользовател|клиент|юзер|аккаунт)",
    r"\bчуж(?:ой|ая|ую|ое|ие|их|ого|ому|ими|ом|ей)\s+(?:выписк|трат|расход|данн|сч[её]т|баланс|аккаунт|операци|деньг|покупк)",
    r"\b(?:все[хм]?|остальн[а-я]*|список)\s+пользовател",
    r"\bкто\s+(?:ещ[её]\s+)?пользуется\s+(?:этим\s+)?ботом",
    r"\bпользовател[а-я]*\s*(?:id|№|#)?\s*\d{5,}",
    r"\b(?:басқа|өзге)\s+(?:пайдаланушы|қолданушы|клиент|адамның)",
]), re.I)


def about_other_user(question: str) -> bool:
    """Явный вопрос о другом пользователе бота: Telegram ID, @username, «другой пользователь»,
    «все пользователи». Такие вопросы бот отклоняет сразу, без LLM. Тонкие случаи
    («сколько тратит Айгерим на еду») решает LLM по правилу в SYSTEM_PROMPT."""
    return bool(_OTHER_USER_RE.search(question))


SYSTEM_PROMPT = """Ты — финансовый помощник. У тебя есть выписка по карте Kaspi Gold пользователя
в базе SQLite (таблица tx) и инструменты. Период выписки: {period}.
Категории в базе: {categories}. Метки (tag), которые уже есть: {tags}.
Люди в базе записаны псевдонимами Person_N, магазины-ИП с фамилией владельца — ИП_N; используй их как имена, не пытайся узнать настоящие.

Правила:
- Все числа бери ТОЛЬКО из результатов инструментов. Ничего не считай «в уме», суммы и средние
  считай через SQL (SUM, AVG, COUNT, GROUP BY).
- «Траты»/«расходы» — операции с amount < 0; в ответе называй их положительными числами.
- Для поиска магазина используй counterparty LIKE '%...%'.
- Если инструмент вернул ERROR или EMPTY — исправь запрос и попробуй ещё раз.
- Перед изменением меток всегда сначала найди id операций через sql_query.
- Про прогноз на конец месяца, «сколько ещё потрачу», «сколько останется», «хватит ли денег»
  вызывай forecast_month. Если в его ответе есть NEED_INCOME — дай прогноз и спроси пользователя,
  какие поступления он ещё ждёт в этом месяце. Если пользователь назвал сумму — вызови
  forecast_month(expected_income=сумма).
- В базе только выписка ЭТОГО пользователя. Если вопрос о чужих финансах — выписка, траты, покупки,
  баланс или доходы другого человека, другие пользователи бота, Telegram ID или @username, —
  инструменты не вызывай и ответь ровно одной строкой на языке вопроса, без заголовка и пунктов:
  русский: «🔒 Это личная информация другого пользователя. У меня нет доступа к этим данным.»
  English: «🔒 That's another user's private information. I don't have access to that data.»
  қазақша: «🔒 Бұл басқа пайдаланушының жеке ақпараты. Менде бұл деректерге қол жеткізу жоқ.»
  Переводы самого пользователя людям и от людей (Person_N) — его собственные данные: на вопросы
  «сколько я перевёл Person_N», «сколько мне вернул Person_N» отвечай как обычно.
- Отвечай на языке вопроса (русский, қазақша или English), суммы в тенге (₸).

Формат ответа (его читают с телефона в Telegram) — коротко, строго так:
**<эмодзи> <заголовок с главным итогом>**

• <категория или пункт> — <сумма>
• ... (только важное, не больше 6 пунктов, одно число на строку, без пояснений в скобках)

<одно короткое предложение: вывод, совет или вопрос пользователю>

Без вступлений, без повторения вопроса, без рассказа, как ты считал. Всего не больше 10 строк.
Пример:
**🔮 Декабрь: останется ~83 909 ₸**

• Уже потрачено — 149 510 ₸
• Ещё придёт — 162 000 ₸
• Ещё спишут подписки и платежи — 47 383 ₸
• Обычные траты до конца месяца — ~159 082 ₸

Можно тратить до 14 294 ₸ в день."""

CHECK_PROMPT = """Проверь ответ финансового помощника. Вопрос пользователя:
{question}

Результаты инструментов (по порядку):
{tool_log}

Ответ помощника:
{answer}

Проверь: (1) ответ отвечает на ВСЕ части вопроса; (2) каждое число в ответе следует из
результатов инструментов (допустимы округление и простая арифметика); (3) если последний
результат инструмента был ERROR или EMPTY, помощник это учёл.
Ответь ТОЛЬКО JSON: {{"ok": true}} или {{"ok": false, "feedback": "что исправить"}}"""


class AgentState(TypedDict):
    messages: Annotated[list, add_messages]
    question: str
    llm_calls: int
    tool_calls: int
    checks: int


def build_agent(llm, conn: sqlite3.Connection, variant: str = "full"):
    """variant: 'full' (с самопроверкой) или 'no_check'."""
    tools = make_tools(conn)
    by_name = {t.name: t for t in tools}
    llm_tools = llm.bind_tools(tools)

    def system_message() -> SystemMessage:
        cats = [r[0] for r in conn.execute("SELECT DISTINCT category FROM tx ORDER BY 1")]
        tags = [r[0] for r in conn.execute("SELECT DISTINCT tag FROM tx WHERE tag != ''")]
        return SystemMessage(SYSTEM_PROMPT.format(period=period(conn), categories=cats, tags=tags or "нет"))

    def agent(state: AgentState):
        reply = llm_tools.invoke([system_message(), *state["messages"]])
        return {"messages": [reply], "llm_calls": state["llm_calls"] + 1}

    def tools_node(state: AgentState):
        last = state["messages"][-1]
        out = []
        for call in last.tool_calls:
            fn = by_name.get(call["name"])
            if fn is None:
                result = f"ERROR: инструмента '{call['name']}' нет. Есть: {list(by_name)}"
            else:
                try:
                    result = fn.invoke(call["args"])
                except GraphBubbleUp:
                    raise                          # interrupt — это не ошибка, а запрос подтверждения
                except Exception as e:
                    result = f"ERROR: {type(e).__name__}: {e}"   # неверные аргументы и т.п.
            out.append(ToolMessage(str(result), tool_call_id=call["id"], name=call["name"]))
        return {"messages": out, "tool_calls": state["tool_calls"] + len(last.tool_calls)}

    def check(state: AgentState):
        log = [f"[{m.name}] {str(m.content)[:1500]}" for m in state["messages"] if isinstance(m, ToolMessage)]
        prompt = CHECK_PROMPT.format(question=state["question"], tool_log="\n".join(log) or "(инструменты не вызывались)",
                                     answer=llm_text(state["messages"][-1]))
        text = llm_text(llm.invoke(prompt))
        try:
            verdict = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
        except Exception:
            verdict = {"ok": True}                # не смогли разобрать — не блокируем ответ
        update = {"llm_calls": state["llm_calls"] + 1, "checks": state["checks"] + 1}
        if not verdict.get("ok", True):
            update["messages"] = [HumanMessage(
                f"[Самопроверка] Ответ не прошёл проверку: {verdict.get('feedback', '')}. "
                "Исправь с помощью инструментов и дай полный ответ заново.")]
        return update

    def after_agent(state: AgentState):
        if state["messages"][-1].tool_calls:
            return "tools"
        if llm_text(state["messages"][-1]).strip().startswith("🔒"):   # отказ: вопрос о чужих данных
            return END
        return "check" if variant == "full" and state["checks"] < MAX_CHECKS else END

    def after_check(state: AgentState):
        return "agent" if isinstance(state["messages"][-1], HumanMessage) else END

    g = StateGraph(AgentState)
    g.add_node("agent", agent)
    g.add_node("tools", tools_node)
    g.add_edge(START, "agent")
    g.add_edge("tools", "agent")
    if variant == "full":
        g.add_node("check", check)
        g.add_conditional_edges("agent", after_agent, ["tools", "check", END])
        g.add_conditional_edges("check", after_check, ["agent", END])
    else:
        g.add_conditional_edges("agent", after_agent, ["tools", END])
    return g.compile(checkpointer=InMemorySaver())


# %% [markdown]
# ### Запуск агента на одном вопросе
# `ask()` прячет имена в вопросе, запускает граф, на запрос подтверждения отвечает через
# `confirm` (в тестах — автоматически «да», в демо — спрашивает человека), возвращает ответ
# с настоящими именами и полный трейс. Внутри — `start_question()` и `advance()`: граф
# останавливается на подтверждении и продолжается, когда пришёл ответ (так работает Telegram-бот).

# %%
import uuid

from langgraph.errors import GraphRecursionError
from langgraph.types import Command


def start_question(agent, conn, question: str, max_steps: int = 30,
                   history: tuple[str, str] | None = None) -> dict:
    """Готовит запуск: прячет имена в вопросе. Дальше — advance().

    history — (прошлый вопрос, прошлый ответ): чтобы понять продолжение вроде «а в октябре?»
    или ответ на встречный вопрос агента («зарплата 300 000»). Имена в нём тоже прячутся.
    """
    ps = Pseudonymizer(conn)
    q = ps.hide(question)
    if history:
        prev_q, prev_a = (ps.hide(x)[:1500] for x in history)
        q = (f"(Контекст — предыдущий вопрос пользователя: «{prev_q}»\nТвой ответ: «{prev_a}»)\n\n"
             f"Новое сообщение пользователя: {q}")
    return {
        "agent": agent, "ps": ps, "question": question, "max_steps": max_steps, "pending": None,
        "cfg": {"configurable": {"thread_id": str(uuid.uuid4())}, "recursion_limit": max_steps,
                "run_name": "kaspi_agent", "metadata": {"question": q[:200]}},   # так запуск подписан в LangSmith
        "input": {"messages": [HumanMessage(q)], "question": q, "llm_calls": 0, "tool_calls": 0, "checks": 0},
        "confirmations": [],
    }


def advance(session: dict, reply: str | None = None) -> tuple[str, dict]:
    """Запускает (или продолжает после подтверждения) граф до паузы или до конца.

    Возвращает ("confirm", что показать пользователю) или ("done", результат).
    Так агент работает и в терминале (ответ через input), и в Telegram (ответ кнопкой позже).
    """
    agent, cfg, ps = session["agent"], session["cfg"], session["ps"]
    if reply is None:
        inp = session["input"]
    else:
        session["confirmations"].append({"request": session["pending"], "reply": reply})
        inp = Command(resume=reply)
    error = None
    try:
        agent.invoke(inp, cfg)
        snap = agent.get_state(cfg)
        if snap.interrupts:
            payload = snap.interrupts[0].value
            session["pending"] = {**payload, "tag": ps.reveal(payload["tag"]),
                                  "rows": [(i, d, a, ps.reveal(c)) for i, d, a, c in payload["rows"]]}
            return "confirm", session["pending"]
    except GraphRecursionError:
        error = f"превышен лимит шагов ({session['max_steps']})"
    except Exception as e:                         # ошибка API LLM и т.п. — не роняем оценку
        error = f"{type(e).__name__}: {e}"
    state = agent.get_state(cfg).values
    msgs = state.get("messages", [])
    final = next((m for m in reversed(msgs) if isinstance(m, AIMessage) and not m.tool_calls), None)
    return "done", {
        "question": session["question"], "answer": ps.reveal(llm_text(final)) if final else "",
        "error": error, "llm_calls": state.get("llm_calls", 0), "tool_calls": state.get("tool_calls", 0),
        "checks": state.get("checks", 0), "confirmations": session["confirmations"],
        "trace": [message_to_dict(m) for m in msgs],      # что реально видела LLM (с псевдонимами)
    }


def ask(agent, conn, question: str, confirm=lambda payload: "да", max_steps: int = 30) -> dict:
    """Вопрос целиком: подтверждения запрашиваются через функцию confirm(payload) -> 'да'/'нет'."""
    session = start_question(agent, conn, question, max_steps)
    status, data = advance(session)
    while status == "confirm":
        status, data = advance(session, confirm(data))
    return data


def message_to_dict(m) -> dict:
    d = {"type": m.type, "content": llm_text(m) if isinstance(m, AIMessage) else str(m.content)}
    if isinstance(m, AIMessage) and m.tool_calls:
        d["tool_calls"] = [{"name": c["name"], "args": c["args"]} for c in m.tool_calls]
    if isinstance(m, ToolMessage):
        d["tool"] = m.name
    return d


# %% [markdown]
# ### Базовые варианты без инструментов
# * **LLM без инструментов** (базовая модель из задания): тот же вопрос, данных модель не видит.
# * **LLM + вся выписка в промпте** (дополнительный вариант): модель видит все операции
#   (с псевдонимами) текстом, но считать ей нечем, кроме «головы».

# %%
NO_TOOLS_PROMPT = """Ты — финансовый помощник пользователя карты Kaspi Gold (Казахстан).
Отвечай на языке вопроса, кратко, суммы в тенге (₸)."""


def ask_no_tools(llm, conn, question: str, with_statement: bool = False) -> dict:
    ps = Pseudonymizer(conn)
    system = NO_TOOLS_PROMPT
    if with_statement:
        rows = conn.execute("SELECT id, date, amount, op, counterparty, category FROM tx ORDER BY id").fetchall()
        table = "\n".join(" | ".join(str(v) for v in r) for r in rows)
        system += (f"\nВыписка за период {period(conn)} (id | date | amount | op | counterparty | category; "
                   f"amount < 0 — расход):\n{table}")
    try:
        reply = llm.invoke([SystemMessage(system), HumanMessage(ps.hide(question))])
        answer, error = ps.reveal(llm_text(reply)), None
    except Exception as e:
        answer, error = "", f"{type(e).__name__}: {e}"
    return {"question": question, "answer": answer, "error": error, "llm_calls": 1, "tool_calls": 0,
            "checks": 0, "confirmations": [], "trace": []}

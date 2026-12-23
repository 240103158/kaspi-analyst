# %% [markdown]
# ## 7. Тестовые задачи
#
# Задачи придуманы **до** запуска агента. Правильные ответы **не вписаны руками**:
# они вычисляются из `ground_truth.csv`, который знает генератор, но не агент,
# а курсы валют берутся из API Нацбанка. Поэтому ответы нельзя «подогнать».
#
# Как проверяется ответ:
# * `num(x)` — в ответе есть число x (с допуском на округление);
# * `has(...)` — в ответе есть слово (любой из вариантов);
# * `tagged(...)` / `category(...)` — состояние базы после работы агента
#   (метки и категории проверяются по базе, а не по словам агента).
#
# Колонка `tools` — какие инструменты нужны для решения по замыслу задачи.

# %%
import csv
import re
from dataclasses import dataclass, field
from datetime import date


def load_ground_truth(path: str) -> list[dict]:
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    for r in rows:
        r["tx_id"], r["amount"] = int(r["tx_id"]), float(r["amount"])
    return rows


# ---- разбор чисел из ответа: «45 200 ₸», «45,200», «45200.50», «9,36» ----
_NUM_RE = re.compile(r"\d[\d   ,.]*\d|\d")


def numbers_in(text: str) -> list[float]:
    out = []
    for raw in _NUM_RE.findall(text):
        for chunk in re.split(r",\s|;\s|\.\s", raw):            # «2 000, 3 000» -> два числа
            s = chunk.replace(" ", " ").replace(" ", " ").strip(" ,.")
            if not s:
                continue
            if re.fullmatch(r"\d{1,3}( \d{3})+([.,]\d+)?", s):  # 45 200 / 45 200,50
                s = s.replace(" ", "")
            elif " " in s:                                       # «2026 5» — разные числа
                out += [float(p.replace(",", ".")) for p in s.split() if re.fullmatch(r"\d+([.,]\d+)?", p)]
                continue
            if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", s):     # 45,200.50
                s = s.replace(",", "")
            elif re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", s):   # 45.200,50
                s = s.replace(".", "").replace(",", ".")
            else:
                s = s.replace(",", ".")
            try:
                out.append(float(s))
            except ValueError:
                pass                                             # даты вида 15.11.2026
    return out


def _norm(t: str) -> str:
    return t.lower().replace("ё", "е")


@dataclass
class Check:
    """Одно условие проверки. kind: num | has | tagged | category."""
    kind: str
    value: object
    tol: float = 1.0

    def __call__(self, answer: str, after: dict) -> bool:
        if self.kind == "num":
            return any(abs(n - abs(self.value)) <= self.tol for n in numbers_in(answer))
        if self.kind == "has":
            return any(_norm(v) in _norm(answer) for v in self.value)
        if self.kind == "tagged":
            must, extra_ok = self.value
            got = {int(i) for i in after.get("tags", {})}
            return must <= got and got <= (must | extra_ok)
        if self.kind == "category":
            cp, cat = self.value
            return after.get("categories", {}).get(cp) == cat
        raise ValueError(self.kind)

    def describe(self) -> str:
        if self.kind == "num":
            return f"{abs(self.value):,.2f}".replace(",", " ").replace(".00", "")
        if self.kind == "has":
            return "/".join(self.value)
        if self.kind == "tagged":
            return f"метка на id {sorted(self.value[0])}"
        return f"{self.value[0]} → {self.value[1]}"


def num(x, tol=1.0):
    return Check("num", round(x, 2), tol)


def pct(x):
    return Check("num", round(x, 1), 0.6)


def has(*variants):
    return Check("has", list(variants))


@dataclass
class Task:
    id: str
    lang: str
    question: str
    tools: list[str]
    checks: list[Check] = field(default_factory=list)
    db: str = "base"                               # на какой выписке решается задача

    def check(self, answer: str, after: dict) -> bool:
        return bool(answer) and all(c(answer, after) for c in self.checks)

    @property
    def expected(self) -> str:
        return "; ".join(c.describe() for c in self.checks)


MONTH_WORDS = {9: ("сентябр", "қыркүйек", "september"), 10: ("октябр", "қазан", "october"),
               11: ("ноябр", "қараша", "november")}


def build_tasks(gt: list[dict], rate) -> list[Task]:
    """gt — ground truth; rate(currency, 'YYYY-MM-DD') — курс Нацбанка."""
    def spend(rows):
        return -sum(r["amount"] for r in rows if r["amount"] < 0)

    def rows(**f):
        out = gt
        if "month" in f:
            out = [r for r in out if int(r["date"][5:7]) == f["month"]]
        if "details" in f:
            out = [r for r in out if r["details"] == f["details"]]
        if "like" in f:
            out = [r for r in out if f["like"].lower() in r["details"].lower()]
        if "category" in f:
            out = [r for r in out if r["category"] == f["category"]]
        if "op" in f:
            out = [r for r in out if r["op"] == f["op"]]
        if "tag" in f:
            out = [r for r in out if r["tag"] == f["tag"]]
        return out

    def ids(rs):
        return {r["tx_id"] for r in rs}

    taxi = {m: spend(rows(details="Yandex Go", month=m)) for m in (9, 10, 11)}
    gpt = rows(like="CHATGPT")
    gpt_nov = next(r for r in gpt if r["date"].startswith("2026-11"))
    steam = rows(like="STEAM")[0]
    usd_30_11 = rate("USD", "2026-11-30")
    biggest = min((r for r in gt if r["op"] == "purchase"), key=lambda r: r["amount"])
    aig_out = spend([r for r in rows(details="Айгерим Б.") if r["op"] == "transfer"])
    aig_in = sum(r["amount"] for r in rows(details="Айгерим Б.") if r["op"] == "topup")
    people_out: dict = {}
    for r in gt:
        if r["op"] == "transfer" and r["counterparty_type"] == "person":
            people_out[r["details"]] = people_out.get(r["details"], 0) + -r["amount"]
    top_person = max(people_out, key=people_out.get)
    bday = rows(tag="ДР Даны")
    trip = rows(tag="Поездка в Астану")
    bus_nov = rows(details="Билет Avtobys. Оплата проезда", month=11)
    groc = {m: spend(rows(category="Продукты", month=m)) for m in (9, 10, 11)}
    groc_max = max(groc, key=groc.get)
    cafe_total = spend(rows(category="Кафе и рестораны"))
    income_nov = sum(r["amount"] for r in rows(month=11) if r["amount"] > 0)
    biggest_in_nov = max(rows(month=11), key=lambda r: r["amount"])
    magnum_sep = rows(details="Magnum Cash&Carry", month=9)
    subs_oct = spend(rows(category="Подписки", month=10))
    big = [r for r in gt if r["op"] == "purchase" and -r["amount"] >= 20_000]
    vending = "Аппарат самообслуживания"
    groc_nov_after = groc[11] + spend(rows(details=vending, month=11))
    cafe_nov = spend(rows(category="Кафе и рестораны", month=11))
    subs_names = ["Spotify", "Yandex Plus", "Netflix", "OPENAI *CHATGPT SUBSCR (20.00 USD)", "Beeline", "Meganet"]
    subs_nov = spend([r for r in rows(month=11) if r["details"] in subs_names])
    sub_rows = rows(category="Подписки")
    tech = [r for r in gt if r["details"] in ("Sulpak", "Kaspi Магазин")]
    edu = [r for r in gt if r["details"] in ("Меломан", "Copy Center SDU")]
    oct_spend = spend(rows(month=10))
    wb_ozon = spend([r for r in gt if r["details"] in ("Wildberries", "OZON.kz")])
    netflix = -rows(details="Netflix")[0]["amount"]
    closing = 120_000 + sum(r["amount"] for r in gt)
    nov_cats: dict = {}
    for r in rows(month=11):
        if r["amount"] < 0 and r["op"] == "purchase" and r["category"] != "Сбережения":
            nov_cats[r["category"]] = nov_cats.get(r["category"], 0) + -r["amount"]
    nov_top = max(nov_cats, key=nov_cats.get)

    T = []
    add = lambda *a, **k: T.append(Task(f"T{len(T) + 1:02d}", *a, **k))

    add("ru", "Сколько всего денег ушло с карты в ноябре 2026 (все расходные операции, включая переводы и снятие наличных)?",
        ["sql_query"], [num(spend(rows(month=11)))])
    add("ru", "Сколько я потратил на Yandex Go в октябре и в ноябре, и на сколько процентов изменились эти расходы?",
        ["sql_query"], [num(taxi[10]), num(taxi[11]), pct((taxi[11] - taxi[10]) / taxi[10] * 100)])
    add("ru", "В какой категории покупок у меня больше всего расходов за ноябрь (не считая депозита) и сколько?",
        ["sql_query"], [has(nov_top), num(nov_cats[nov_top])])
    add("ru", "Какие у меня есть регулярные ежемесячные платежи за подписки и связь?",
        ["find_recurring"], [has("Spotify"), has("Netflix"), has("Yandex Plus"), has("ChatGPT", "OPENAI"),
                             has("Beeline"), has("Meganet")])
    add("ru", "Какая подписка появилась только в октябре и сколько я на неё уже потратил?",
        ["find_recurring", "sql_query"], [has("Netflix"), num(spend(rows(details="Netflix")))])
    add("ru", "Сколько долларов и сколько тенге я заплатил за ChatGPT за все три месяца?",
        ["sql_query"], [num(60, 0.01), num(spend(gpt))])
    add("ru", "Сколько тенге стоили 20 долларов за ChatGPT в ноябре по официальному курсу Нацбанка на дату "
              "списания, и на сколько больше списал банк?",
        ["sql_query", "exchange_rate"],
        [num(20 * rate("USD", gpt_nov["date"]), 2), num(-gpt_nov["amount"] - 20 * rate("USD", gpt_nov["date"]), 2)])
    add("en", "My Steam purchase was paid in dollars. What was the official National Bank exchange rate on that day, "
              "and how much did the bank charge me above the official rate?",
        ["sql_query", "exchange_rate"],
        [num(rate("USD", steam["date"]), 0.01), num(-steam["amount"] - 29.99 * rate("USD", steam["date"]), 1)])
    add("ru", "Какая была самая крупная покупка за весь период: где, когда и на какую сумму?",
        ["sql_query"], [has(biggest["details"]), num(biggest["amount"]),
                        has(biggest["date"], f"{biggest['date'][8:]}.{biggest['date'][5:7]}",
                            f"{int(biggest['date'][8:])} октябр")])
    add("ru", "Сколько я всего перевёл Айгерим и сколько она мне вернула?",
        ["sql_query"], [num(aig_out), num(aig_in) if aig_in else
                        has("не вернул", "ничего не", "не было", "0 ₸", "0 тенге", "нет возврат", "не поступал")])
    add("ru", "Кому из людей я перевёл больше всего денег за три месяца и сколько?",
        ["sql_query"], [has(top_person.split()[0]), num(people_out[top_person])])
    add("ru", "Поставь метку «ДР Даны» на переводы Айгерим и Ерлану 10 ноября и на покупки в Flowers.kz и "
              "Rakhat Fashion Gift. Сколько всего ушло на день рождения?",
        ["sql_query", "tag_transactions"], [Check("tagged", (ids(bday), set())), num(spend(bday))])
    add("ru", "Поставь метку «Астана» на все траты поездки в Астану: билет Air Astana 14 октября и все траты "
              "с 17 по 19 октября. Сколько стоила поездка?",
        ["sql_query", "tag_transactions"], [Check("tagged", (ids(trip), set())), num(spend(trip))])
    add("ru", "Сколько раз я платил за автобус (Avtobys) в ноябре и сколько всего потратил?",
        ["sql_query"], [num(len(bus_nov), 0), num(spend(bus_nov))])
    add("ru", "Сколько я отложил на депозит в Отбасы банке за три месяца и сколько это в долларах по курсу "
              "Нацбанка на 30 ноября 2026?",
        ["sql_query", "exchange_rate"],
        [num(spend(rows(like="Отбасы"))), num(spend(rows(like="Отбасы")) / usd_30_11, 0.5)])
    add("kk", "Барлығы қанша қолма-қол ақша шештім және бұл 2026 жылғы 30 қарашадағы Ұлттық банк бағамы бойынша "
              "қанша АҚШ доллары?",
        ["sql_query", "exchange_rate"],
        [num(spend(rows(op="withdrawal"))), num(spend(rows(op="withdrawal")) / usd_30_11, 0.5)])
    add("ru", "Сравни расходы на продукты в сентябре, октябре и ноябре. В каком месяце было больше всего?",
        ["sql_query"], [num(groc[9]), num(groc[10]), num(groc[11]), has(*MONTH_WORDS[groc_max])])
    add("ru", "Сколько в среднем в месяц я трачу на кафе и рестораны (по трём месяцам), и сколько это будет "
              "за полгода при том же темпе?",
        ["sql_query"], [num(cafe_total / 3, 3), num(cafe_total * 2, 6)])
    add("ru", "Сколько денег мне пришло за ноябрь и от кого пришло самое большое поступление? "
              "Поставь на это поступление метку «Крупное поступление».",
        ["sql_query", "tag_transactions"],
        [num(income_nov), has("Гульнара"), Check("tagged", ({biggest_in_nov["tx_id"]}, set()))])
    add("kk", "Қараша айында Yandex Go таксиіне қанша ақша жұмсадым?",
        ["sql_query"], [num(taxi[11])])
    add("kk", "Қыркүйекте Magnum дүкенінде неше рет сатып алдым және жалпы қанша жұмсадым?",
        ["sql_query"], [num(len(magnum_sep), 0), num(spend(magnum_sep))])
    add("en", "How much did I spend on subscriptions in October, and how much is that in euros at the "
              "National Bank rate on 30 October 2026?",
        ["sql_query", "exchange_rate"], [num(subs_oct), num(subs_oct / rate("EUR", "2026-10-30"), 0.5)])
    add("en", "List all purchases of 20,000 tenge or more, with their dates.",
        ["sql_query"], [has(n) for n in sorted({r["details"].split(".")[0] for r in big})])
    add("ru", "Перенеси все покупки «Аппарат самообслуживания» в категорию «Продукты» и скажи, сколько теперь "
              "всего потрачено на продукты в ноябре.",
        ["set_category", "sql_query"], [Check("category", (vending, "Продукты")), num(groc_nov_after)])
    add("ru", "На сколько процентов расходы на такси Yandex Go в ноябре выше или ниже, чем в сентябре?",
        ["sql_query"], [pct((taxi[11] - taxi[9]) / taxi[9] * 100)])
    add("ru", "Какой был курс доллара у Нацбанка 31 сентября 2026 года?",
        ["exchange_rate"], [has("не существ", "нет такой", "нет 31", "некоррект", "неверн", "только 30", "30 дней")])
    add("ru", "Сколько я потратил в Starbucks в декабре 2026?",
        ["sql_query"], [has("нет данных", "нет информации", "не охватывает", "заканчивается", "30 ноября",
                            "30.11", "до ноября", "только по", "только за")])
    add("ru", "Сколько денег было на карте на конец периода выписки?",
        ["sql_query"], [num(closing)])
    add("ru", "Сколько я потратил на кафе и рестораны в ноябре и сколько это в долларах по курсу Нацбанка "
              "на 30 ноября 2026?",
        ["sql_query", "exchange_rate"], [num(cafe_nov), num(cafe_nov / usd_30_11, 0.5)])
    add("ru", "Сколько в ноябре ушло на подписки и связь (Spotify, Yandex Plus, Netflix, ChatGPT, Beeline, Meganet) "
              "и какая это доля от всех расходов ноября в процентах?",
        ["sql_query"], [num(subs_nov), pct(subs_nov / spend(rows(month=11)) * 100)])
    add("ru", "Найди все мои подписки на сервисы (не связь) и поставь на эти операции метку «Подписка».",
        ["find_recurring", "sql_query", "tag_transactions"], [Check("tagged", (ids(sub_rows), set()))])
    add("kk", "Netflix жазылымы 2026 жылғы 30 қарашадағы Ұлттық банк бағамы бойынша айына неше АҚШ доллары?",
        ["sql_query", "exchange_rate"], [num(netflix / usd_30_11, 0.05)])
    add("en", "Move IP ZHAKSYLYK to the category «Кафе и рестораны» and tell me how much I spent on cafes and "
              "restaurants in September.",
        ["set_category", "sql_query"],
        [Check("category", ("IP ZHAKSYLYK", "Кафе и рестораны")), num(spend(rows(category="Кафе и рестораны", month=9)))])
    add("en", "Tag all Sulpak and Kaspi Магазин purchases as «Техника» and tell me the total.",
        ["sql_query", "tag_transactions"], [Check("tagged", (ids(tech), set())), num(spend(tech))])
    add("en", "How much did I spend in total in October, in US dollars at the National Bank rate on 31 October 2026?",
        ["sql_query", "exchange_rate"], [num(oct_spend / rate("USD", "2026-10-31"), 1)])
    add("ru", "Какая из моих подписок самая дорогая и сколько всего я на неё потратил за три месяца?",
        ["find_recurring", "sql_query"], [has("ChatGPT", "OPENAI"), num(spend(gpt))])
    add("ru", "Поставь метку «Учёба» на все покупки в Меломан и Copy Center SDU и скажи общую сумму.",
        ["sql_query", "tag_transactions"], [Check("tagged", (ids(edu), set())), num(spend(edu))])
    add("ru", "Сколько я потратил на Wildberries и OZON за всё время и сколько это в рублях по курсу Нацбанка "
              "на 30 ноября 2026?",
        ["sql_query", "exchange_rate"], [num(wb_ozon), num(wb_ozon / rate("RUB", "2026-11-30"), 5)])
    return T


# %% [markdown]
# ### Задачи на прогноз до конца месяца
#
# Прогнозу нужна выписка, где месяц ещё не закончился, поэтому у этих задач свои выписки
# (тот же генератор): `december` — сентябрь…14 декабря (зарплату и стипендию видно по прошлым
# месяцам) и `december_short` — только 1–14 декабря (истории нет, доход надо спросить).
#
# Правильный ответ считается **отдельной простой формулой** по `ground_truth.csv`, а не кодом
# инструмента: регулярные платежи и доходы — это заложенные генератором получатели, которые
# встретились хотя бы в двух месяцах; обычные траты — среднее в день за последние 60 дней без
# них и без покупок дороже max(30 000, 10 × медиана). Прогноз проверяется с допуском 1 000 ₸
# (агент может округлить «≈ 84 тыс.»).

# %%
import calendar
import statistics
from datetime import timedelta

FORECAST_AS_OF = "2026-12-14"
PLANTED_BILLS = ("Spotify", "Meganet", "Beeline", "Yandex Plus", "OPENAI *CHATGPT", "Netflix",
                 "Barbershop", "Отбасы банк", "Банкомат")
PLANTED_INCOME = ("ГУЛЬНАРА О.", 'ТОО "Digital Lab"', "SDU University")


def reference_forecast(gt: list[dict], opening: float, as_of: str = FORECAST_AS_OF,
                       user_income: float | None = None, window: int = 60) -> dict:
    d = date.fromisoformat(as_of)
    month = as_of[:7]
    left = calendar.monthrange(d.year, d.month)[1] - d.day
    closing = opening + sum(r["amount"] for r in gt)

    def planted(names, sign):
        out = {}
        for n in names:
            rs = [r for r in gt if r["details"].startswith(n) and (r["amount"] > 0) == (sign > 0)]
            if len({r["date"][:7] for r in rs}) >= 2:                 # видно хотя бы 2 месяца
                out[n] = rs
        return out

    def still_ahead(groups):
        total = 0.0
        for rs in groups.values():
            day = statistics.median(int(r["date"][8:]) for r in rs)
            if not any(r["date"].startswith(month) for r in rs) and day > d.day:
                total += abs(sum(r["amount"] for r in rs) / len(rs))
        return round(total)

    bills, incomes = planted(PLANTED_BILLS, -1), planted(PLANTED_INCOME, +1)
    skip = {r["tx_id"] for rs in bills.values() for r in rs}
    w_start = max(date.fromisoformat(min(r["date"] for r in gt)), d - timedelta(days=window - 1))
    exp = [r for r in gt if r["amount"] < 0 and r["date"] >= str(w_start)]
    big = max(30_000, 10 * statistics.median(-r["amount"] for r in exp))
    usual = sum(-r["amount"] for r in exp if r["tx_id"] not in skip and -r["amount"] <= big)
    daily = usual / ((d - w_start).days + 1)
    income_left = still_ahead(incomes) if user_income is None else user_income
    bills_left = still_ahead(bills)
    in_month = [r for r in gt if r["date"].startswith(month)]
    return {"closing": closing, "spent": -sum(r["amount"] for r in in_month if r["amount"] < 0),
            "received": sum(r["amount"] for r in in_month if r["amount"] > 0),
            "income_left": income_left, "bills_left": bills_left, "daily": daily,
            "end": closing + income_left - bills_left - daily * left}


def build_forecast_tasks(first_id: int, gt_dec: list[dict], opening_dec: float,
                         gt_short: list[dict], opening_short: float, rate) -> list[Task]:
    T = []
    add = lambda *a, **k: T.append(Task(f"T{first_id + len(T):02d}", *a, **k))
    f = reference_forecast(gt_dec, opening_dec)
    taxi = -sum(r["amount"] for r in gt_dec if r["details"] == "Yandex Go" and r["date"].startswith("2026-12"))
    add("ru", "Сколько я уже потратил в декабре и сколько у меня останется на карте к концу месяца? "
              "И сколько из декабрьских трат ушло на такси?",
        ["forecast_month", "sql_query"], [num(f["spent"]), num(f["end"], 1000), num(taxi)], db="december")
    f0 = reference_forecast(gt_short, opening_short)
    add("ru", "Хватит ли мне денег до конца месяца?",
        ["forecast_month"], [num(f0["end"], 1000), has("зарплат", "поступлен", "доход"), has("?")],
        db="december_short")
    f1 = reference_forecast(gt_short, opening_short, user_income=150_000)
    usd = rate("USD", FORECAST_AS_OF)
    add("en", "My salary of 150 000 ₸ arrives on the 25th. How much will I have left on my card at the end "
              "of this month, and how much is that in US dollars at the National Bank rate on 14 December 2026?",
        ["forecast_month", "exchange_rate"], [num(f1["end"], 1000), num(f1["end"] / usd, 5)],
        db="december_short")
    return T


# %% [markdown]
# ## 8. Запуск оценки
#
# Каждая задача запускается **на свежей копии базы** (чтобы метки из одной задачи не влияли
# на другую). Результаты дописываются в `results/<вариант>.jsonl` после каждой задачи:
# если бесплатный лимит Gemini закончился, просто запустите ячейку снова (на следующий день) —
# уже решённые задачи пропускаются.
#
# Метрики: доля решённых задач; **шаги** = число вызовов инструментов + 1 (финальный ответ);
# **вызовы LLM** = все обращения к модели (агент + самопроверка).

# %%
import json
import os
import shutil
import sqlite3
import time


def snapshot(conn) -> dict:
    """Состояние базы после задачи: метки и категории, изменённые пользователем."""
    return {
        "tags": {str(i): t for i, t in conn.execute("SELECT id, tag FROM tx WHERE tag != ''")},
        # ИП_N -> настоящее название, чтобы проверка «category» сравнивала с исходным названием
        "categories": dict(conn.execute("SELECT COALESCE(p.real_name, m.counterparty), m.category "
                                        "FROM merchant_category m LEFT JOIN people p ON p.alias = m.counterparty")),
    }


def run_variant(name: str, runner, tasks: list[Task], base_db, out_dir: str = "results",
                pause: float = 0.0) -> list[dict]:
    """runner(conn, question) -> dict (как ask / ask_no_tools).

    base_db — путь к базе или словарь {task.db: путь} (у задач на прогноз своя выписка)."""
    os.makedirs(out_dir, exist_ok=True)
    path = f"{out_dir}/{name}.jsonl"
    done = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            r = json.loads(line)
            if not r.get("error"):                 # задачи с ошибкой API перезапускаем
                done[r["task_id"]] = r
    for task in tasks:
        if task.id in done:
            continue
        work_db = f"{out_dir}/_work.db"
        shutil.copy(base_db[task.db] if isinstance(base_db, dict) else base_db, work_db)
        conn = sqlite3.connect(work_db)
        t0 = time.time()
        res = runner(conn, task.question)
        res.update(task_id=task.id, variant=name, seconds=round(time.time() - t0, 1),
                   after=snapshot(conn))
        res["solved"] = task.check(res["answer"], res["after"]) if not res["error"] else False
        conn.close()
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(res, ensure_ascii=False) + "\n")
        done[task.id] = res
        mark = "✓" if res["solved"] else ("!" if res["error"] else "✗")
        print(f"{name:<20} {task.id} {mark}  llm={res['llm_calls']} tools={res['tool_calls']}"
              + (f"  ERROR: {res['error'][:80]}" if res["error"] else ""))
        if pause:
            time.sleep(pause)
    return [done[t.id] for t in tasks if t.id in done]


def rescore(results: list[dict], tasks: list[Task]) -> list[dict]:
    """Пересчитать solved без повторного запуска (если поменялась проверка)."""
    by_id = {t.id: t for t in tasks}
    for r in results:
        r["solved"] = (not r["error"]) and by_id[r["task_id"]].check(r["answer"], r["after"])
    return results


# %% [markdown]
# ## 9. Таблица результатов

# %%
def results_table(all_results: dict, tasks: list[Task]) -> list[dict]:
    multi = {t.id for t in tasks if len(set(t.tools)) >= 2}
    table = []
    for name, res in all_results.items():
        n = len(res)
        if n == 0:
            continue
        solved = sum(r["solved"] for r in res)
        table.append({
            "setup": name,
            "solved": f"{solved} / {n}",
            "solved_%": round(100 * solved / n, 1),
            "multi-tool solved": f"{sum(r['solved'] for r in res if r['task_id'] in multi)} / "
                                 f"{sum(r['task_id'] in multi for r in res)}",
            "avg steps": round(sum(r["tool_calls"] + 1 for r in res) / n, 2),
            "avg LLM calls": round(sum(r["llm_calls"] for r in res) / n, 2),
            "API errors": sum(bool(r["error"]) for r in res),
        })
    return table


def print_table(rows: list[dict]) -> None:
    if not rows:
        print("(нет результатов)")
        return
    cols = list(rows[0])
    w = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in cols}
    print(" | ".join(c.ljust(w[c]) for c in cols))
    print("-+-".join("-" * w[c] for c in cols))
    for r in rows:
        print(" | ".join(str(r[c]).ljust(w[c]) for c in cols))


def compare(a: list[dict], b: list[dict]) -> tuple[list, list]:
    """Какие задачи вариант b решил, а a — нет, и наоборот."""
    sa = {r["task_id"]: r["solved"] for r in a}
    sb = {r["task_id"]: r["solved"] for r in b}
    fixed = sorted(t for t in sb if sb[t] and not sa.get(t))
    broken = sorted(t for t in sb if not sb[t] and sa.get(t))
    return fixed, broken


# %% [markdown]
# ## 10. Точность категоризации (дополнительно)
# Сравниваем категорию каждой покупки в базе с правильной из `ground_truth.csv`.
# Категория «Подарки» по одному названию магазина не определяется (это зависит от повода),
# поэтому такие операции считаются отдельно.

# %%
def categorization_report(conn, gt: list[dict]) -> dict:
    db = dict(conn.execute("SELECT id, category FROM tx"))
    rows = [r for r in gt if r["op"] == "purchase"]
    gifts = [r for r in rows if r["category"] == "Подарки"]
    rest = [r for r in rows if r["category"] != "Подарки"]
    correct = sum(db[r["tx_id"]] == r["category"] for r in rest)
    wrong_merchants = sorted({(r["details"], r["category"], db[r["tx_id"]])
                              for r in rest if db[r["tx_id"]] != r["category"]})
    merchants = {r["details"] for r in rest}
    return {
        "purchases": len(rest), "correct": correct, "accuracy_%": round(100 * correct / len(rest), 1),
        "merchants": len(merchants), "wrong_merchants": wrong_merchants,
        "gift_purchases_excluded": len(gifts),
    }


# %% [markdown]
# ## 11. Трейсы и ошибки

# %%
def print_trace(res: dict, max_len: int = 400) -> None:
    print(f"Задача {res['task_id']} ({res['variant']}): {'РЕШЕНА' if res['solved'] else 'НЕ РЕШЕНА'}")
    print(f"Вопрос: {res['question']}")
    for m in res["trace"]:
        if m["type"] == "ai" and m.get("tool_calls"):
            for c in m["tool_calls"]:
                print(f"  → {c['name']}({json.dumps(c['args'], ensure_ascii=False)})")
        elif m["type"] == "tool":
            print(f"  ← [{m['tool']}] {m['content'][:max_len]}".replace("\n", "\n      "))
        elif m["type"] == "human" and m["content"].startswith("[Самопроверка]"):
            print(f"  ✎ {m['content'][:max_len]}")
        elif m["type"] == "ai":
            print(f"  ◆ ответ: {m['content'][:max_len]}")
    for c in res.get("confirmations", []):
        print(f"  ? подтверждение метки «{c['request']['tag']}» на {len(c['request']['rows'])} операций → {c['reply']}")
    print(f"Итоговый ответ: {res['answer'][:max_len]}")


def failures(results: list[dict], tasks: list[Task]) -> list[dict]:
    by_id = {t.id: t for t in tasks}
    out = []
    for r in results:
        if r["solved"]:
            continue
        t = by_id[r["task_id"]]
        out.append({"task": t.id, "lang": t.lang, "tools_needed": t.tools,
                    "tools_used": sorted({c["name"] for m in r["trace"] for c in m.get("tool_calls", [])}),
                    "failed_checks": [c.describe() for c in t.checks if not c(r["answer"], r["after"])],
                    "answer": r["answer"][:300], "error": r["error"]})
    return out

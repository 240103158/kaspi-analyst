"""Генератор синтетической выписки в формате выписки Kaspi Gold (kk / ru / en).

Структура повторяет настоящую выписку (проверено на трёх реальных PDF):
шапка с остатками, «Краткое содержание операций» с итогами по типам,
таблица «Дата / Сумма / Операция / Детали», операции от новых к старым.
Логотипов, реквизитов банка и номеров справок нет: в заголовке прямо написано,
что это учебные синтетические данные.

Файлы в папке --out:
  * statement_kk.pdf, statement_ru.pdf, statement_en.pdf — одна и та же выписка на трёх языках
  * ground_truth.csv — каждая операция + правильная категория и метка (тег).
                       Это «ответы» для оценки агента; агенту файл НЕ даётся.

Seed фиксирован: при каждом запуске получается одна и та же выписка.

Запуск:
  python generate_statement.py                    # seed=42, сен–ноя 2026, папка data/
  python generate_statement.py --lang ru --seed 7 --out data_alt
"""

from __future__ import annotations

import argparse
import csv
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

# ---------------------------------------------------------------------------
# Категории и справочник магазинов
# ---------------------------------------------------------------------------

CATEGORIES = [
    "Продукты", "Кафе и рестораны", "Транспорт", "Подписки", "Связь", "Покупки",
    "Здоровье", "Развлечения", "Образование", "Услуги", "Путешествия", "Подарки",
    "Сбережения", "Переводы", "Снятие наличных", "Пополнение",
]

# (название в выписке на ru/en, категория, мин, макс)
GROCERIES = [("Magnum Cash&Carry", "Продукты", 3000, 12000),
             ("Small", "Продукты", 800, 4500),
             ("Береке", "Продукты", 500, 3000),
             ("Galmart", "Продукты", 2500, 9000),
             ("ANVAR", "Продукты", 1200, 6000)]
CAFES = [("Coffee BOOM", "Кафе и рестораны", 1200, 2800),
         ("Starbucks Esentai", "Кафе и рестораны", 1800, 3500),
         ("Kaganat", "Кафе и рестораны", 2200, 4800),
         ("IP ZHAKSYLYK", "Кафе и рестораны", 900, 1800),      # шаурма — по названию не угадать
         ("TOO \"AS TIME\"", "Кафе и рестораны", 700, 1500),   # тоже непонятное название
         ("Burger King", "Кафе и рестораны", 1900, 3900),
         ("SDU Canteen", "Кафе и рестораны", 700, 1600)]
TAXI = ("Yandex Go", "Транспорт", 700, 3200)
BUS = ("Билет Avtobys. Оплата проезда", "Транспорт", 120, 120)
PARKING = ("Парковка. ТЦ Гранд Парк", "Транспорт", 200, 200)
VENDING = ("Аппарат самообслуживания", "Кафе и рестораны", 140, 500)
SHOPPING = [("Wildberries", "Покупки", 2500, 18000),
            ("OZON.kz", "Покупки", 3000, 15000),
            ("Kaspi Магазин", "Покупки", 4000, 25000),
            ("LC Waikiki", "Покупки", 6000, 22000)]
HEALTH = [("Europharma", "Здоровье", 1500, 7000),
          ("Аптека Садыхан", "Здоровье", 900, 5000)]
FUN = [("Kinopark 11 Esentai", "Развлечения", 2500, 5000),
       ("Chaplin MEGA", "Развлечения", 2200, 4500),
       ("Bowling Center Almaty", "Развлечения", 4000, 9000)]
EDU = [("Меломан", "Образование", 3000, 9000),
       ("Copy Center SDU", "Образование", 200, 1500)]

# В казахской версии часть описаний переводится (видно по настоящим выпискам)
KK_DETAILS = {
    "Билет Avtobys. Оплата проезда": "Билет Avtobys. Жол ақысын төлеу",
    "Парковка. ТЦ Гранд Парк": "Көлік тұрағы. Гранд Парк СО",
    "Аппарат самообслуживания": "Өзіне-өзі қызмет көрсету аппараты",
    "Отбасы банк. Пополнение депозита": "Отбасы банк. Депозитті толтыру",
}

# Регулярные платежи: (название, категория, сумма KZT, день месяца, валюта, сумма в валюте, с какого месяца)
RECURRING = [
    ("Spotify", "Подписки", 2690, 5, "KZT", None, 9),
    ("Meganet", "Связь", 5990, 3, "KZT", None, 9),              # домашний интернет
    ("Beeline", "Связь", 3990, 3, "KZT", None, 9),
    ("Yandex Plus", "Подписки", 1490, 12, "KZT", None, 9),
    ("OPENAI *CHATGPT SUBSCR", "Подписки", None, 20, "USD", 20.00, 9),
    ("Netflix", "Подписки", 4290, 15, "KZT", None, 10),          # новая подписка с октября
    ("Barbershop", "Услуги", 4000, 22, "KZT", None, 9),
]

FRIENDS = ["Айгерим Б.", "Ерлан К.", "Дана С.", "Нурсултан А.", "Мадина Ж.", "Арман Т."]
MOM = "ГУЛЬНАРА О., Halyk Bank"          # перевод из другого банка выглядит так
# Официальный курс Нацбанка (USD) на даты валютных покупок — взят из API НБ РК 14.12.2026.
# Банк списывает по своему курсу, немного выше официального (наценка BANK_MARKUP).
NBK_USD = {date(2026, 9, 20): 446.56, date(2026, 10, 20): 452.59,
           date(2026, 11, 20): 448.72, date(2026, 11, 27): 458.85}
BANK_MARKUP = 1.012
TRIP_DAYS = (date(2026, 10, 17), date(2026, 10, 19))   # поездка в Астану                     # примерный курс, только для генерации

# ---------------------------------------------------------------------------
# Тексты выписки на трёх языках (взяты из настоящих выписок)
# ---------------------------------------------------------------------------

OPS = {  # канонический код -> как пишется в строке таблицы
    "kk": {"purchase": "Зат сатып алу", "topup": "Толықтыру", "transfer": "Аударым",
           "withdrawal": "Ақша алу", "other": "Әртүрлі"},
    "ru": {"purchase": "Покупка", "topup": "Пополнение", "transfer": "Перевод",
           "withdrawal": "Снятие", "other": "Разное"},
    "en": {"purchase": "Purchases", "topup": "Replenishment", "transfer": "Transfers",
           "withdrawal": "Withdrawals", "other": "Others"},
}
TEXT = {
    "kk": {
        "title": "СИНТЕТИКАЛЫҚ ҮЗІНДІ КӨШІРМЕ (оқу жобасына арналған жасанды деректер, банк құжаты емес)",
        "period": "{a}ж. бастап {b}ж. дейінгі кезеңге Kaspi Gold бойынша",
        "card": "Карта нөмірі: *0000",
        "balance": "{d}ж. қолжетімді: {v}",
        "summary_title": "Карта бойынша операциялардың қысқаша мазмұны:",
        "summary": [("topup", "Толықтыру"), ("own_in", "Өз шоттарыңыздан түскені"),
                    ("credit_in", "Кредиттер сомасын шотқа түсіру"), ("transfer", "Аударым"),
                    ("own_out", "Өз шоттарыңызға аудару"), ("purchase", "Зат сатып алу"),
                    ("withdrawal", "Ақша алу"), ("other", "Әртүрлі")],
        "header": ["Күні", "Сомасы", "Операция", "Толығырақ"],
        "footer": "- Жасанды деректер. Нақты адамдар мен шоттарға қатысы жоқ.",
    },
    "ru": {
        "title": "СИНТЕТИЧЕСКАЯ ВЫПИСКА (учебные данные, не банковский документ)",
        "period": "по Kaspi Gold за период с {a} по {b}",
        "card": "Номер карты: *0000",
        "balance": "Доступно на {d}: {v}",
        "summary_title": "Краткое содержание операций по карте:",
        "summary": [("topup", "Пополнения"), ("own_in", "Поступления со своих счетов"),
                    ("credit_in", "Зачисления кредитов"), ("transfer", "Переводы"),
                    ("own_out", "Переводы на свои счета"), ("purchase", "Покупки"),
                    ("withdrawal", "Снятия"), ("other", "Разное")],
        "header": ["Дата", "Сумма", "Операция", "Детали"],
        "footer": "- Синтетические данные. Не относятся к реальным людям и счетам.",
    },
    "en": {
        "title": "SYNTHETIC STATEMENT (made-up data for a course project, not a bank document)",
        "period": "Kaspi Gold balance statement for the period from {a} to {b}",
        "card": "Card number: *0000",
        "balance": "Card balance {d}: {v}",
        "summary_title": "Transaction summary:",
        "summary": [("topup", "Replenishment"), ("own_in", "Receipts from your accounts"),
                    ("credit_in", "Credit proceeds"), ("transfer", "Transfers"),
                    ("own_out", "Transfers to your accounts"), ("purchase", "Purchases"),
                    ("withdrawal", "Withdrawals"), ("other", "Others")],
        "header": ["Date", "Amount", "Transaction", "Details"],
        "footer": "- Synthetic data. Not related to real people or accounts.",
    },
}


@dataclass
class Tx:
    d: date
    amount: int                    # отрицательная = расход
    op: str                        # purchase / topup / transfer / withdrawal
    details: str                   # как в ru/en версии
    category: str
    tag: str = ""
    counterparty_type: str = "merchant"   # merchant / person / atm / org
    currency: str = "KZT"
    amount_orig: float | None = None
    order: int = 0

    @property
    def details_kk(self) -> str:
        return KK_DETAILS.get(self.details, self.details)


def rnd_amount(rng: random.Random, lo: int, hi: int, step: int = 10) -> int:
    return lo if hi - lo < step else rng.randrange(lo, hi + 1, step)


def generate(seed: int, start: date, end: date) -> list[Tx]:
    rng = random.Random(seed)
    txs: list[Tx] = []

    def buy(d, shop, tag=""):
        name, cat, lo, hi = shop
        txs.append(Tx(d, -rnd_amount(rng, lo, hi), "purchase", name, cat, tag))

    d = start
    while d <= end:
        wd = d.weekday()  # 0 = понедельник

        # --- Доходы ---
        if d.day == 1:
            txs.append(Tx(d, 200_000, "topup", MOM, "Пополнение", counterparty_type="person"))
        if d.day == 15:
            txs.append(Tx(d, 120_000, "topup", 'ТОО "Digital Lab"', "Пополнение", counterparty_type="org"))
        if d.day == 25:
            txs.append(Tx(d, 42_000, "topup", "SDU University", "Пополнение", counterparty_type="org"))

        # --- Регулярные платежи ---
        for name, cat, amt, day, cur, orig, from_month in RECURRING:
            if d.day == day and d.month >= from_month:
                if cur == "USD":
                    kzt = round(orig * NBK_USD[d] * BANK_MARKUP)
                    txs.append(Tx(d, -kzt, "purchase", f"{name} ({orig:.2f} USD)", cat,
                                  currency="USD", amount_orig=orig))
                else:
                    txs.append(Tx(d, -amt, "purchase", name, cat))

        # В дни поездки в Астану обычных алматинских трат нет (траты поездки добавлены ниже)
        if TRIP_DAYS[0] <= d <= TRIP_DAYS[1]:
            d += timedelta(days=1)
            continue

        # --- Ежедневные траты ---
        if rng.random() < 0.5:
            buy(d, rng.choice(GROCERIES))
        if wd < 5 and rng.random() < 0.75:                 # в будни кафе чаще (учёба)
            buy(d, rng.choice(CAFES))
            if rng.random() < 0.25:
                buy(d, rng.choice(CAFES))
        elif wd >= 5 and rng.random() < 0.35:
            buy(d, rng.choice(CAFES[:6]))
        if wd < 5 and rng.random() < 0.6:                  # автобус до университета и обратно
            buy(d, BUS)
            buy(d, BUS)
        if wd < 5 and rng.random() < 0.15:
            buy(d, VENDING)
        # такси: в ноябре заметно чаще (холодно) — заложенный «рост» для тестов
        if rng.random() < (0.40 if d.month < 11 else 0.70):
            buy(d, TAXI)
        if wd >= 5 and rng.random() < 0.3:
            buy(d, PARKING)

        # --- Редкие траты ---
        if rng.random() < 0.08:
            buy(d, rng.choice(SHOPPING))
        if rng.random() < 0.04:
            buy(d, rng.choice(HEALTH))
        if wd >= 4 and rng.random() < 0.12:
            buy(d, rng.choice(FUN))
        if rng.random() < 0.05:
            buy(d, rng.choice(EDU))

        # --- Переводы друзьям и обратно ---
        if rng.random() < 0.18:
            txs.append(Tx(d, -rnd_amount(rng, 1000, 6000, 500), "transfer", rng.choice(FRIENDS),
                          "Переводы", counterparty_type="person"))
        if rng.random() < 0.05:
            txs.append(Tx(d, rnd_amount(rng, 1000, 5000, 500), "topup", rng.choice(FRIENDS),
                          "Пополнение", counterparty_type="person"))

        # --- Накопления и наличные ---
        if d.day == 16:
            txs.append(Tx(d, -30_000, "purchase", "Отбасы банк. Пополнение депозита", "Сбережения"))
        if d.day == 10:
            txs.append(Tx(d, -10_000, "withdrawal", "Банкомат", "Снятие наличных",
                          counterparty_type="atm"))
        d += timedelta(days=1)

    # --- Заложенные события (для тестов с метками и аномалиями) ---
    trip = "Поездка в Астану"
    txs += [
        Tx(date(2026, 10, 14), -38_900, "purchase", "Air Astana", "Путешествия", trip),
        Tx(date(2026, 10, 17), -24_500, "purchase", "Hilton Garden Inn Astana", "Путешествия", trip),
        Tx(date(2026, 10, 17), -2_300, "purchase", "Yandex Go", "Транспорт", trip),
        Tx(date(2026, 10, 18), -6_800, "purchase", "Del Papa Astana", "Кафе и рестораны", trip),
        Tx(date(2026, 10, 18), -3_500, "purchase", "Байтерек", "Развлечения", trip),
        Tx(date(2026, 10, 19), -2_700, "purchase", "Yandex Go", "Транспорт", trip),
    ]
    bday = "ДР Даны"
    txs += [
        Tx(date(2026, 11, 10), -2_000, "transfer", "Айгерим Б.", "Подарки", bday, "person"),
        Tx(date(2026, 11, 10), -2_000, "transfer", "Ерлан К.", "Подарки", bday, "person"),
        Tx(date(2026, 11, 11), -2_500, "purchase", "Flowers.kz", "Подарки", bday),
        Tx(date(2026, 11, 12), -13_500, "purchase", "Rakhat Fashion Gift", "Подарки", bday),
    ]
    txs.append(Tx(date(2026, 10, 3), -189_990, "purchase", "Sulpak", "Покупки"))   # аномалия
    txs.append(Tx(date(2026, 11, 27), -round(29.99 * NBK_USD[date(2026, 11, 27)] * BANK_MARKUP), "purchase",
                  "STEAMGAMES.COM (29.99 USD)", "Развлечения", currency="USD", amount_orig=29.99))

    txs = [t for t in txs if start <= t.d <= end]     # заложенные события — только внутри периода

    # Как в настоящей выписке: от новых к старым (внутри дня — обратный порядок)
    for i, t in enumerate(txs):
        t.order = i
    txs.sort(key=lambda t: (t.d, t.order), reverse=True)
    return txs


# ---------------------------------------------------------------------------
# Форматирование
# ---------------------------------------------------------------------------

def fmt_amount(a: float) -> str:
    """-2450 -> '- 2 450,00 ₸'; ноль пишется как '+ 0,00 ₸' (как в выписке)."""
    sign = "-" if a < 0 else "+"
    whole, frac = f"{abs(a):.2f}".split(".")
    return f"{sign} {int(whole):,}".replace(",", " ") + f",{frac} ₸"


def fmt_date(d: date) -> str:
    return d.strftime("%d.%m.%y")


def save_ground_truth(txs: list[Tx], out: Path) -> None:
    with open(out / "ground_truth.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["tx_id", "date", "amount", "op", "details", "details_kk", "category", "tag",
                    "counterparty_type", "currency", "amount_orig"])
        for i, t in enumerate(txs, 1):
            w.writerow([i, t.d.isoformat(), t.amount, t.op, t.details, t.details_kk, t.category,
                        t.tag, t.counterparty_type, t.currency,
                        "" if t.amount_orig is None else f"{t.amount_orig:.2f}"])


FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",          # Colab / Linux
    "/System/Library/Fonts/Geneva.ttf",                         # macOS
    "C:/Windows/Fonts/arial.ttf",
]


def _register_font() -> None:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont, TTFontFile

    def ok(path: str) -> bool:
        # нужны кириллица (Ж), казахские буквы (Ә, Ұ) и знак тенге (₸)
        try:
            cmap = TTFontFile(path).charToGlyph
        except Exception:
            return False
        return all(c in cmap for c in (0x0416, 0x04D8, 0x04B0, 0x20B8))

    candidates = list(FONT_CANDIDATES)
    try:                                   # matplotlib есть в Colab и везёт с собой DejaVuSans
        import matplotlib
        candidates.insert(0, str(Path(matplotlib.__file__).parent / "mpl-data/fonts/ttf/DejaVuSans.ttf"))
    except ImportError:
        pass
    path = next((p for p in candidates if Path(p).exists() and ok(p)), None)
    if path is None:
        raise SystemExit("Не найден шрифт с кириллицей, казахскими буквами и ₸. "
                         "Добавьте путь в FONT_CANDIDATES.")
    pdfmetrics.registerFont(TTFont("Cyr", path))


def save_pdf(txs: list[Tx], out: Path, lang: str, start: date, end: date, opening: float) -> Path:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    T, ops = TEXT[lang], OPS[lang]
    closing = opening + sum(t.amount for t in txs)
    totals = {code: sum(t.amount for t in txs if t.op == code) for code in ops}

    small = ParagraphStyle("s", fontName="Cyr", fontSize=9, leading=12)
    title = ParagraphStyle("t", fontName="Cyr", fontSize=12, leading=16)
    grid = [("FONTNAME", (0, 0), (-1, -1), "Cyr"), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#BBBBBB"))]

    story = [
        Paragraph(T["period"].format(a=fmt_date(start), b=fmt_date(end)), small),
        Paragraph(T["title"], title),
        Spacer(1, 3 * mm),
        Paragraph(T["card"], small),
        Paragraph(T["balance"].format(d=fmt_date(end), v=fmt_amount(closing)), small),
        Spacer(1, 4 * mm),
    ]

    summary = [[T["summary_title"], ""],
               [T["balance"].format(d=fmt_date(start), v="").rstrip(), fmt_amount(opening)]]
    summary += [[label, fmt_amount(totals.get(code, 0))] for code, label in T["summary"]]
    summary.append([T["balance"].format(d=fmt_date(end), v="").rstrip(), fmt_amount(closing)])
    st = Table(summary, colWidths=[70 * mm, 35 * mm], hAlign="LEFT")
    st.setStyle(TableStyle(grid + [("SPAN", (0, 0), (-1, 0)), ("ALIGN", (1, 1), (1, -1), "RIGHT")]))
    story += [st, Spacer(1, 5 * mm)]

    rows = [T["header"]]
    rows += [[fmt_date(t.d), fmt_amount(t.amount), ops[t.op],
              t.details_kk if lang == "kk" else t.details] for t in txs]
    table = Table(rows, colWidths=[20 * mm, 32 * mm, 28 * mm, 100 * mm], repeatRows=1)
    table.setStyle(TableStyle(grid + [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EEEEEE")),
                                      ("ALIGN", (1, 1), (2, -1), "RIGHT")]))
    story += [table, Spacer(1, 4 * mm), Paragraph(T["footer"], small)]

    path = out / f"statement_{lang}.pdf"
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                      topMargin=15 * mm, bottomMargin=15 * mm).build(story)
    return path


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--start", default="2026-09-01")
    ap.add_argument("--end", default="2026-11-30")
    ap.add_argument("--opening", type=float, default=120_000, help="остаток на начало периода")
    ap.add_argument("--lang", choices=["kk", "ru", "en", "all"], default="all")
    ap.add_argument("--out", default="data")
    args = ap.parse_args()

    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    txs = generate(args.seed, start, end)
    save_ground_truth(txs, out)
    _register_font()
    langs = ["kk", "ru", "en"] if args.lang == "all" else [args.lang]
    paths = [save_pdf(txs, out, lang, start, end, args.opening) for lang in langs]

    spend = -sum(t.amount for t in txs if t.amount < 0)
    income = sum(t.amount for t in txs if t.amount > 0)
    print(f"Операций: {len(txs)}  |  расходы: {spend:,} ₸  |  приход: {income:,} ₸".replace(",", " "))
    print("Файлы:", ", ".join(str(p) for p in [out / "ground_truth.csv", *paths]))


if __name__ == "__main__":
    main()

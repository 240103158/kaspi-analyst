"""Парсер выписки Kaspi Gold (PDF) на казахском, русском и английском.

Что возвращает parse_statement(path):
    {
      "lang": "kk" | "ru" | "en",
      "period": ("2026-12-07", "2026-12-14"),
      "opening": 13082.2, "closing": 1351.2,
      "summary": {"purchase": -29755.0, "topup": 30324.0, ...},
      "transactions": {date, amount, op, op_raw, details, pending}, ... ],
      "checks": {...},
      "warnings": [...],
    }

Важные особенности формата (видны по настоящим выпискам):
  * операции идут от новых к старым;
  * тип операции зависит от языка: «Покупка» / «Зат сатып алу» / «Purchases»;
  * в казахской версии часть описаний переведена
    («Парковка. ТЦ Гранд Парк» -> «Көлік тұрағы. Гранд Парк СО»);
  * в казахском тексте буква «ә» иногда записана латинской «ə» (U+0259) — нормализуем;
  * операции «в ожидании» отмечены значком-картинкой (часы) слева от описания.

Личные данные (ИИН, полный номер счёта, ФИО) парсер намеренно НЕ извлекает.

Запуск из консоли:
    python kaspi_parser.py выписка.pdf
    python kaspi_parser.py выписка.pdf --csv out.csv
"""

from __future__ import annotations

import csv
import re
import sys
from datetime import date

import pdfplumber

# ---------------------------------------------------------------------------
# Словари для трёх языков
# ---------------------------------------------------------------------------

TABLE_HEADERS = {
    "Күні Сомасы Операция Толығырақ": "kk",
    "Дата Сумма Операция Детали": "ru",
    "Date Amount Transaction Details": "en",
}

# Помечено (*) — значения, которых не было в присланных выписках; взяты из
OPERATIONS = {
    "kk": {
        "Зат сатып алу": "purchase",
        "Толықтыру": "topup",
        "Аударым": "transfer",
        "Ақша алу": "withdrawal",          # (*)
        "Әртүрлі": "other",                # (*)
    },
    "ru": {
        "Покупка": "purchase",
        "Пополнение": "topup",
        "Перевод": "transfer",
        "Снятие": "withdrawal",            # (*)
        "Разное": "other",                 # (*)
    },
    "en": {
        "Purchases": "purchase",
        "Replenishment": "topup",
        "Transfers": "transfer",
        "Withdrawals": "withdrawal",       # (*)
        "Others": "other",                 # (*)
    },
}

# Строки «Краткого содержания» (итоги за период) -> код
SUMMARY_LABELS = {
    "kk": {"Толықтыру": "topup", "Аударым": "transfer", "Зат сатып алу": "purchase",
           "Ақша алу": "withdrawal", "Әртүрлі": "other",
           "Өз шоттарыңыздан түскені": "own_in", "Кредиттер сомасын шотқа түсіру": "credit_in",
           "Өз шоттарыңызға аудару": "own_out"},
    "ru": {"Пополнения": "topup", "Переводы": "transfer", "Покупки": "purchase",
           "Снятия": "withdrawal", "Разное": "other",
           "Поступления со своих счетов": "own_in", "Зачисления кредитов": "credit_in",
           "Переводы на свои счета": "own_out"},
    "en": {"Replenishment": "topup", "Transfers": "transfer", "Purchases": "purchase",
           "Withdrawals": "withdrawal", "Others": "other",
           "Receipts from your accounts": "own_in", "Credit proceeds": "credit_in",
           "Transfers to your accounts": "own_out"},
}

# «Доступно на 07.12.26» / «07.12.26ж. қолжетімді:» / «Card balance 07.12.26»
BALANCE_RE = re.compile(
    r"(?:Доступно на|Card balance)\s+(\d\d\.\d\d\.\d\d):?\s+([+-]\s?[\d ]+,\d\d)\s*₸"
    r"|(\d\d\.\d\d\.\d\d)ж\.\s+қолжетімді:\s+([+-]\s?[\d ]+,\d\d)\s*₸"
)
ROW_RE = re.compile(r"^(\d\d\.\d\d\.\d\d)\s+([+-])\s?([\d ]+,\d\d)\s*₸\s+(.+)$")

# Строки, которые повторяются на каждой странице и не относятся к таблице
# (жирный колонтитул иногда извлекается с удвоенными буквами: «CCAASSPPKKZZKKAA»)
NOISE_RE = re.compile(r"CASPKZKA|CCAASSPPKKZZKKAA|№\s?\d{6,}|No\.\s?\d{6,}", re.I)
# Признаки конца таблицы: сноска «- Сумма заблокирована…» (есть, только если есть операции
# в ожидании) или пояснительный абзац про «Краткое содержание» (есть всегда)
FOOTNOTE_RE = re.compile(r"^-\s+\D|^Раздел «|^«Карта бойынша|^The section")


def normalize(text: str) -> str:
    """Латинская ə/Ə (U+0259/U+018F) -> казахская ә/Ә; лишние пробелы."""
    text = text.replace("ə", "ә").replace("Ə", "Ә")
    return re.sub(r"[ \t]+", " ", text).strip()


def to_number(sign: str, digits: str) -> float:
    value = float(digits.replace(" ", "").replace(",", "."))
    return -value if sign.strip() == "-" else value


def to_date(ddmmyy: str) -> str:
    d, m, y = ddmmyy.split(".")
    return date(2000 + int(y), int(m), int(d)).isoformat()


def detect_language(lines: list[str]) -> str | None:
    for line in lines:
        if line in TABLE_HEADERS:
            return TABLE_HEADERS[line]
    return None


def split_operation(rest: str, lang: str) -> tuple[str, str, str]:
    """'Зат сатып алу Meganet' -> ('purchase', 'Зат сатып алу', 'Meganet').

    Сравниваем с самыми длинными названиями первыми, чтобы «Переводы на свои счета»
    не распознался как «Перевод».
    """
    for raw in sorted(OPERATIONS[lang], key=len, reverse=True):
        if rest == raw or rest.startswith(raw + " "):
            return OPERATIONS[lang][raw], raw, rest[len(raw):].strip()
    return "unknown", "", rest


def _pending_tops(page) -> list[float]:
    """Вертикальные позиции значков «в ожидании» (маленькие картинки внутри таблицы)."""
    return [img["top"] for img in page.images
            if img["x1"] - img["x0"] < 20 and img["bottom"] - img["top"] < 20]


def parse_statement(path: str) -> dict:
    lines: list[tuple[str, bool]] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            icons = _pending_tops(page)
            for ln in page.extract_text_lines():
                pending = any(abs(ln["top"] - t) < 6 for t in icons)
                lines.append((normalize(ln["text"]), pending))

    texts = [t for t, _ in lines]
    lang = detect_language(texts)
    if lang is None:
        raise ValueError("Не похоже на выписку Kaspi Gold: не найден заголовок таблицы операций.")

    result: dict = {"lang": lang, "period": None, "opening": None,
                    "closing": None, "summary": {}, "transactions": [], "warnings": []}

    # --- Шапка: карта, остатки, итоги ---
    balances = []
    for t in texts:
        for m in BALANCE_RE.finditer(t):
            d, amt = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            balances.append((to_date(d), to_number(amt[0], amt[1:])))
    if balances:
        dates = sorted({d for d, _ in balances})
        result["period"] = (dates[0], dates[-1])
        result["opening"] = next(v for d, v in balances if d == dates[0])
        result["closing"] = next(v for d, v in balances if d == dates[-1])

    labels = sorted(SUMMARY_LABELS[lang].items(), key=lambda kv: len(kv[0]), reverse=True)
    header_idx = texts.index(next(h for h in TABLE_HEADERS if h in texts))
    for t in texts[:header_idx]:
        for label, code in labels:
            m = re.match(re.escape(label) + r"\s+([+-])\s?([\d ]+,\d\d)\s*₸", t)
            if m:
                result["summary"][code] = to_number(m.group(1), m.group(2))
                break

    # --- Таблица операций ---
    txs = result["transactions"]
    for text, pending in lines[header_idx + 1:]:
        m = ROW_RE.match(text)
        if m:
            op, op_raw, details = split_operation(m.group(4), lang)
            if op == "unknown":
                result["warnings"].append(f"Неизвестный тип операции: {text!r}")
            txs.append({"date": to_date(m.group(1)), "amount": to_number(m.group(2), m.group(3)),
                        "op": op, "op_raw": op_raw, "details": details, "pending": pending})
        elif FOOTNOTE_RE.match(text):
            break
        elif NOISE_RE.search(text) or text in TABLE_HEADERS:
            continue                                # колонтитулы страниц
        elif txs:
            txs[-1]["details"] += " " + text        # перенос длинного описания на новую строку

    result["checks"] = check(result)
    return result


def check(result: dict) -> dict:
    """Сверка: суммы по типам операций совпадают с итогами в шапке, остатки сходятся."""
    totals: dict[str, float] = {}
    for t in result["transactions"]:
        totals[t["op"]] = round(totals.get(t["op"], 0.0) + t["amount"], 2)
    by_type = {}
    for code in ("purchase", "topup", "transfer", "withdrawal", "other"):
        expected = result["summary"].get(code)
        if expected is not None:
            got = totals.get(code, 0.0)
            # в шапке нулевые расходы пишутся как «+ 0,00», поэтому сравниваем модули
            by_type[code] = abs(abs(got) - abs(expected)) < 0.01
    balance_ok = None
    if result["opening"] is not None and result["closing"] is not None:
        balance_ok = abs(result["opening"] + sum(totals.values()) - result["closing"]) < 0.01
    return {"by_type": by_type, "balance": balance_ok,
            "ok": all(by_type.values()) and balance_ok is not False}


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    res = parse_statement(sys.argv[1])
    print(f"Язык: {res['lang']}  период: {res['period']}")
    print(f"Остаток: {res['opening']} -> {res['closing']}   операций: {len(res['transactions'])}")
    for t in res["transactions"]:
        flag = " (в ожидании)" if t["pending"] else ""
        print(f"  {t['date']}  {t['amount']:>12,.2f}  {t['op']:<10} {t['details']}{flag}")
    print("Сверка:", res["checks"])
    for w in res["warnings"]:
        print("ВНИМАНИЕ:", w)
    if "--csv" in sys.argv:
        out = sys.argv[sys.argv.index("--csv") + 1]
        with open(out, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["date", "amount", "op", "op_raw", "details", "pending"])
            w.writeheader()
            w.writerows(res["transactions"])
        print("CSV:", out)


if __name__ == "__main__":
    main()

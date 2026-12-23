"""Собирает kaspi_agent.ipynb из исходников проекта.

Код агента живёт в finagent.py и evaluation.py (их удобно тестировать локально);
ячейки ноутбука нарезаются по маркерам «# %%». Генератор и парсер попадают в ноутбук
целиком через %%writefile, чтобы ноутбук запускался сверху вниз без лишних файлов.

    python build_notebook.py
"""

from pathlib import Path

import nbformat as nbf

ROOT = Path(__file__).parent
md = nbf.v4.new_markdown_cell
code = nbf.v4.new_code_cell


def split_cells(path: Path) -> list:
    """'# %% [markdown]' + строки '# ...' -> markdown-ячейка; '# %%' -> код."""
    cells, kind, buf = [], None, []

    def flush():
        text = "\n".join(buf).strip("\n")
        if not text:
            return
        if kind == "md":
            cells.append(md("\n".join(l[2:] if l.startswith("# ") else l.lstrip("#") for l in text.splitlines())))
        else:
            cells.append(code(text))

    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# %%"):
            flush()
            kind, buf = ("md" if "[markdown]" in line else "code"), []
        else:
            buf.append(line)
    flush()
    return cells


def writefile(name: str) -> nbf.NotebookNode:
    return code(f"%%writefile {name}\n" + (ROOT / name).read_text(encoding="utf-8"))


cells = [md("""# Kaspi-аналитик: LLM-агент для анализа личных расходов
**INF 376 Natural Language Processing · Final project · Track F (Agentic AI)**

**Задача.** Пользователь задаёт вопрос о своих тратах на русском, казахском или английском
(«на сколько выросли расходы на такси?», «отметь траты на день рождения»), агент отвечает,
используя выписку Kaspi Gold. Вход — PDF-выписка и вопрос, выход — ответ с точными числами
(и изменения в базе: метки, категории).

**Данные.** Синтетическая выписка за сентябрь–ноябрь 2026 (311 операций; для задач на прогноз — она же
до 14 декабря и отдельная выписка за 1–14 декабря) в формате настоящей
выписки Kaspi Gold на трёх языках, создаётся скриптом с фиксированным seed. Формат проверен на
настоящих выписках автора; сами настоящие выписки в проект не входят (личные данные).
Правильные категории и метки лежат в `ground_truth.csv`, агент их не видит.

**Система.** Агент на LangGraph с шестью своими инструментами (SQL, регулярные платежи,
прогноз остатка на конец месяца, курс Нацбанка РК, метки с подтверждением, смена категории) и двумя ветками в графе:
самопроверка ответа с повтором и подтверждение пользователя перед изменением меток.

**Сравниваем:** (1) LLM без инструментов — базовая модель; (2) LLM + вся выписка в промпте;
(3) агент без самопроверки; (4) полный агент. **Метрики:** доля решённых задач, среднее
число шагов и вызовов LLM на задачу; дополнительно — точность категоризации.

**Приватность.** Имена людей заменяются псевдонимами до отправки в LLM; LLM не видит ИИН,
номер счёта и настоящие имена (подробно — раздел 3).

Разделы: 1. Настройки · 2. Данные · 3. База и псевдонимы · 4. Категоризация · 5. Инструменты ·
6. Граф · 7. Тестовые задачи · 8. Запуск оценки · 9. Результаты · 10. Категоризация ·
11. Трейсы и ошибки · 12. Демо · 13. Выводы · 14. Тот же агент в Telegram-боте"""),

    md("""## 1. Установка и настройки

**Ключ API** не хранится в ноутбуке. В Colab: значок 🔑 слева → *Add new secret* →
имя `GOOGLE_API_KEY`, значение — ключ из [Google AI Studio](https://aistudio.google.com/apikey).
При запуске на своём компьютере ключ читается из файла `.env` (строка `GOOGLE_API_KEY=...`);
этот файл не сдаётся вместе с проектом.

**Бесплатный лимит.** У бесплатного Gemini есть ограничения на запросы в минуту и в день.
`RPM` ограничивает скорость. Если дневной лимит закончится, оценку можно продолжить позже:
готовые результаты сохраняются после каждой задачи (раздел 8). Чтобы результаты не пропали
при перезапуске Colab, включите `USE_DRIVE = True`."""),
    code("""!pip install -q langgraph langchain-google-genai pdfplumber reportlab"""),
    code("""import os

MODEL = "gemini-3.5-flash-lite"   # можно заменить, например, на "gemini-3.8-flash"
RPM = 8                      # запросов в минуту (ниже бесплатного лимита)
USE_DRIVE = False            # True — хранить results/ на Google Drive

try:
    from google.colab import userdata
    GOOGLE_API_KEY = userdata.get("GOOGLE_API_KEY")
except ImportError:                       # не Colab: ключ из файла .env или переменной окружения
    if os.path.exists(".env"):
        for line in open(".env", encoding="utf-8"):
            key, _, value = line.strip().partition("=")
            if key and not key.startswith("#"):
                os.environ.setdefault(key, value)
    GOOGLE_API_KEY = os.environ["GOOGLE_API_KEY"]

OUT_DIR = "results"
if USE_DRIVE:
    from google.colab import drive
    drive.mount("/content/drive")
    OUT_DIR = "/content/drive/MyDrive/kaspi_agent_results"
os.makedirs(OUT_DIR, exist_ok=True)

from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_google_genai import ChatGoogleGenerativeAI

llm = ChatGoogleGenerativeAI(
    model=MODEL, temperature=0, api_key=GOOGLE_API_KEY, retries=6, request_timeout=120,
    rate_limiter=InMemoryRateLimiter(requests_per_second=RPM / 60, check_every_n_seconds=0.2,
                                     max_bucket_size=1),
)
_r = llm.invoke("Ответь одним словом: работаешь?")
print(_r.content if isinstance(_r.content, str) else "".join(p.get("text", "") for p in _r.content if isinstance(p, dict)))"""),

    md("""## 2. Данные

### 2.1 Генератор синтетической выписки
Структура и тексты взяты из настоящих выписок Kaspi Gold на трёх языках. В данные заложены
события для тестов: рост расходов на такси, новая подписка с октября, оплаты в долларах,
поездка в Астану, день рождения друга, крупная покупка. Курс доллара в генераторе — настоящий
курс Нацбанка на даты покупок плюс 1.2% наценки банка."""),
    writefile("generate_statement.py"),
    md("""### 2.2 Парсер выписки (kk / ru / en)
Сам определяет язык, переводит типы операций в коды `purchase/topup/transfer/withdrawal`,
находит операции «в ожидании» (значок-картинка) и **сверяет** разобранные операции с итогами
в шапке выписки — так видно, что ни одна строка не потерялась."""),
    writefile("kaspi_parser.py"),
    code("""!python generate_statement.py --out data
# Для задач на прогноз: месяц ещё не закончился (с историей и только 1–14 декабря)
!python generate_statement.py --end 2026-12-14 --out data/december
!python generate_statement.py --start 2026-12-01 --end 2026-12-14 --opening 80000 --lang ru --out data/december_short

from kaspi_parser import parse_statement

parsed = {lang: parse_statement(f"data/statement_{lang}.pdf") for lang in ("kk", "ru", "en")}
for lang, p in parsed.items():
    print(f"{lang}: операций {len(p['transactions'])}, период {p['period']}, "
          f"остаток {p['opening']:,.0f} → {p['closing']:,.0f} ₸, сверка с шапкой: {p['checks']['ok']}")
same = all((a["date"], a["amount"], a["op"]) == (b["date"], b["amount"], b["op"])
           for a, b in zip(parsed["ru"]["transactions"], parsed["kk"]["transactions"]))
print("Казахская и русская версии дают одинаковые операции:", same)
statement = parsed["ru"]"""),
    code("""from collections import Counter

tx = statement["transactions"]
print("По типам операций:", dict(Counter(t["op"] for t in tx)))
print("По месяцам:", dict(sorted(Counter(t["date"][:7] for t in tx).items())))
print("Уникальных получателей:", len({t["details"] for t in tx}))
print("\\nПервые 8 операций (от новых к старым):")
for t in tx[:8]:
    print(f"  {t['date']}  {t['amount']:>10,.0f} ₸  {t['op']:<9} {t['details']}")"""),
]

agent_cells = split_cells(ROOT / "finagent.py")
# После раздела 4 (категоризация) вставляем ячейку, которая строит базу и категоризирует.
build_db_cell = [
    md("""### Строим базу и категоризируем магазины
Делается один раз; все варианты в оценке используют **одну и ту же** категоризированную базу
(`base.db`), поэтому сравнение вариантов честное."""),
    code("""BASE_DB = f"{OUT_DIR}/base.db"
if os.path.exists(BASE_DB):
    base = sqlite3.connect(BASE_DB)
    print("База уже есть, категории взяты из неё.")
else:
    base = build_db(statement, BASE_DB)
    print(categorize_all(base, llm))
print("Люди (видны только локально):", base.execute("SELECT alias, real_name FROM people").fetchall())
print(base.execute("SELECT category, COUNT(*), ROUND(-SUM(amount)) FROM tx WHERE amount < 0 "
                   "GROUP BY category ORDER BY 3 DESC").fetchall())"""),
    code("""# Базы для задач на прогноз: категории известных магазинов берём из base.db,
# в LLM уходят только новые названия
BASE_DBS = {"base": BASE_DB}
for key in ("december", "december_short"):
    path = f"{OUT_DIR}/{key}.db"
    if not os.path.exists(path):
        c = build_db(parse_statement(f"data/{key}/statement_ru.pdf"), path)
        c.executemany("INSERT OR REPLACE INTO merchant_category VALUES (?,?,?)",
                      base.execute("SELECT * FROM merchant_category").fetchall())
        print(key, categorize_all(c, llm))
        c.close()
    BASE_DBS[key] = path
print(BASE_DBS)"""),
]
# индекс первой markdown-ячейки раздела 5
sec5 = next(i for i, c in enumerate(agent_cells) if c.cell_type == "markdown" and c.source.startswith("## 5."))
cells += agent_cells[:sec5] + build_db_cell + agent_cells[sec5:]

cells += [
    md("""### Проверка инструментов без LLM
Каждый инструмент вызывается напрямую, в том числе с ошибочными входами: агент должен
получать понятное сообщение `ERROR`/`EMPTY`, а не падение."""),
    code("""demo_tools = {t.name: t for t in make_tools(base)}
print(demo_tools["sql_query"].invoke({"query": "SELECT op, COUNT(*), SUM(amount) FROM tx GROUP BY op"}))
print(demo_tools["sql_query"].invoke({"query": "SELECT * FROM people"}))          # скрытая таблица
print(demo_tools["sql_query"].invoke({"query": "DELETE FROM tx"}))                # не SELECT
print(demo_tools["sql_query"].invoke({"query": "SELECT * FROM tx WHERE date LIKE '2026-12%'"})[:120])
print(demo_tools["find_recurring"].invoke({}))
print(demo_tools["exchange_rate"].invoke({"currency": "USD", "date_iso": "2026-11-29"}))  # воскресенье
print(demo_tools["exchange_rate"].invoke({"currency": "USD", "date_iso": "2026-09-31"}))  # нет такой даты
print(demo_tools["exchange_rate"].invoke({"currency": "ABC", "date_iso": "2026-11-20"}))
print(demo_tools["set_category"].invoke({"counterparty": "IP ZHAKS", "category": "Кафе и рестораны"}))"""),
]


# Вставки после соответствующих разделов оценки
G = {}
G["tasks"] = [
    md("""### Задачи этого проекта"""),
    code("""from datetime import date, timedelta


def nbk_rate(currency: str, day: str) -> float:
    d = date.fromisoformat(day)
    for back in range(6):                          # выходные: ближайший предыдущий день
        rates = fetch_nbk_rates(d - timedelta(days=back))
        if rates:
            return rates[currency]
    raise ValueError(f"нет курса {currency} около {day}")


gt = load_ground_truth("data/ground_truth.csv")
assert all((g["tx_id"], g["date"], g["amount"]) == row for g, row in
           zip(gt, base.execute("SELECT id, date, amount FROM tx ORDER BY id"))), "id не совпадают"
tasks = build_tasks(gt, nbk_rate)
tasks += build_forecast_tasks(len(tasks) + 1,
                              load_ground_truth("data/december/ground_truth.csv"), 120_000,
                              load_ground_truth("data/december_short/ground_truth.csv"), 80_000, nbk_rate)
multi = sum(len(set(t.tools)) >= 2 for t in tasks)
print(f"Задач: {len(tasks)}, из них требуют 2+ инструментов: {multi} ({multi / len(tasks):.0%})")
print("По языкам:", dict(Counter(t.lang for t in tasks)))
for t in tasks:
    print(f"\\n{t.id} [{t.lang}] {', '.join(t.tools)}\\n   {t.question}\\n   ожидается: {t.expected}")"""),
]
G["runs"] = [
    md("""### Варианты для сравнения
Все четыре варианта используют одну модель (`MODEL`) и одни и те же задачи.
Запускайте ячейки по очереди. Примерный расход запросов: без инструментов — по 1 на задачу,
агент — 3–8 на задачу. Ячейку можно запускать повторно: готовые задачи пропускаются."""),
    code("""VARIANTS = {
    "1_llm_no_tools":       lambda conn, q: ask_no_tools(llm, conn, q),
    "2_llm_with_statement": lambda conn, q: ask_no_tools(llm, conn, q, with_statement=True),
    "3_agent_no_check":     lambda conn, q: ask(build_agent(llm, conn, "no_check"), conn, q),
    "4_agent_full":         lambda conn, q: ask(build_agent(llm, conn, "full"), conn, q),
}
results = {}"""),
    code("""results["1_llm_no_tools"] = run_variant("1_llm_no_tools", VARIANTS["1_llm_no_tools"], tasks, BASE_DBS, OUT_DIR)"""),
    code("""results["2_llm_with_statement"] = run_variant("2_llm_with_statement", VARIANTS["2_llm_with_statement"], tasks, BASE_DBS, OUT_DIR)"""),
    code("""results["3_agent_no_check"] = run_variant("3_agent_no_check", VARIANTS["3_agent_no_check"], tasks, BASE_DBS, OUT_DIR)"""),
    code("""results["4_agent_full"] = run_variant("4_agent_full", VARIANTS["4_agent_full"], tasks, BASE_DBS, OUT_DIR)"""),
]
G["table"] = [
    md("""### Таблица результатов (на одном и том же тестовом наборе)"""),
    code("""for name in VARIANTS:                     # подхватить сохранённые результаты, если ячейки выше не запускались
    path = f"{OUT_DIR}/{name}.jsonl"
    if name not in results and os.path.exists(path):
        results[name] = rescore([json.loads(l) for l in open(path, encoding="utf-8")], tasks)

table = results_table(results, tasks)
print_table(table)

if "3_agent_no_check" in results and "4_agent_full" in results:
    fixed, broken = compare(results["3_agent_no_check"], results["4_agent_full"])
    print(f"\\nСамопроверка исправила задачи: {fixed or 'нет'}")
    print(f"Самопроверка сломала задачи:    {broken or 'нет'}")

by_lang = {}
for name, res in results.items():
    lang_of = {t.id: t.lang for t in tasks}
    by_lang[name] = {l: f"{sum(r['solved'] for r in res if lang_of[r['task_id']] == l)}/"
                        f"{sum(lang_of[r['task_id']] == l for r in res)}" for l in ("ru", "kk", "en")}
print("\\nРешено по языкам вопроса:", json.dumps(by_lang, ensure_ascii=False, indent=1))"""),
    code("""import matplotlib.pyplot as plt

if table:
    fig, ax = plt.subplots(figsize=(7, 3))
    names = [r["setup"] for r in table]
    ax.barh(names, [r["solved_%"] for r in table], color="#4C78A8")
    for i, r in enumerate(table):
        ax.text(r["solved_%"] + 1, i, r["solved"], va="center")
    ax.set_xlim(0, 100); ax.set_xlabel("решено задач, %"); ax.invert_yaxis()
    ax.set_title(f"{len(tasks)} тестовых задач, модель {MODEL}")
    plt.tight_layout(); plt.show()"""),
]
G["cat"] = [
    code("""rep = categorization_report(base, gt)
print(f"Покупок: {rep['purchases']}, категория верная: {rep['correct']} ({rep['accuracy_%']}%), "
      f"разных магазинов: {rep['merchants']}; «Подарки» не считались: {rep['gift_purchases_excluded']}")
print("Ошибки категоризации (магазин: правильно → у модели):")
for name, true, got in rep["wrong_merchants"]:
    print(f"  {name}: {true} → {got}")"""),
]
G["traces"] = [
    md("""Полный трейс (каждый вызов инструмента) для трёх задач: две решённые задачи с несколькими
инструментами и одна нерешённая. Трейс показывает то, что видела LLM — с псевдонимами."""),
    code("""best = results.get("4_agent_full", [])
solved_multi = [r for r in best if r["solved"] and len({c["name"] for m in r["trace"] for c in m.get("tool_calls", [])}) >= 2]
failed = [r for r in best if not r["solved"]]
chosen = solved_multi[:2] + failed[:1]
for r in chosen:
    print("=" * 100)
    print_trace(r)
json.dump(chosen, open(f"{OUT_DIR}/traces.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"\\nТрейсы сохранены в {OUT_DIR}/traces.json")"""),
    md("""### Все ошибки лучшей системы
Ниже — каждая нерешённая задача: какие проверки не прошли, какие инструменты нужны и какие
использованы. Вместе с ошибками категоризации (раздел 10) это материал для разбора ошибок:
**сгруппируйте их** (например: ошибка в SQL-фильтре, неверная категория, не вызван нужный
инструмент, неверная арифметика, проблема с казахским вопросом, ошибка API) и
впишите группы с примерами в таблицу в разделе 13."""),
    code("""for name in ("4_agent_full", "3_agent_no_check"):
    if name not in results:
        continue
    fails = failures(results[name], tasks)
    print(f"\\n### {name}: {len(fails)} нерешённых задач")
    for f in fails:
        print(f"\\n{f['task']} [{f['lang']}] нужно: {f['tools_needed']}, вызвано: {f['tools_used']}")
        print(f"   не прошло: {f['failed_checks']}" + (f"   ОШИБКА API: {f['error']}" if f['error'] else ""))
        print(f"   ответ: {f['answer'][:250]}")"""),
    md("""## 12. Демо

`demo(вопрос)` — вопрос к агенту на синтетической выписке. Подтверждение меток спрашивается
у человека. Чтобы попробовать **свою** выписку, запустите следующую ячейку и загрузите PDF
(он обрабатывается только в этой сессии Colab; в LLM уходят только названия магазинов и
результаты запросов, имена заменяются псевдонимами)."""),
    code("""def human_confirm(payload):
    print(f"\\nАгент хочет поставить метку «{payload['tag']}» на операции:")
    for i, d, a, c in payload["rows"]:
        print(f"   #{i}  {d}  {a:,.0f} ₸  {c}")
    print(f"   Итого: {payload['total']:,.0f} ₸")
    return input("Подтвердить? (да/нет): ")


DEMO_DB = f"{OUT_DIR}/demo.db"
shutil.copy(BASE_DB, DEMO_DB)
demo_conn = sqlite3.connect(DEMO_DB)


def demo(question: str, conn=None):
    conn = conn or demo_conn
    res = ask(build_agent(llm, conn, "full"), conn, question, confirm=human_confirm)
    for m in res["trace"]:
        for c in m.get("tool_calls", []):
            print(f"  → {c['name']}({json.dumps(c['args'], ensure_ascii=False)[:150]})")
    print(f"\\n{res['answer']}\\n(вызовов LLM: {res['llm_calls']}, инструментов: {res['tool_calls']})")
    return res


_ = demo("На что я потратил больше всего денег в октябре?")"""),
    code("""# Своя выписка (необязательно): загрузите PDF Kaspi Gold на любом из трёх языков
try:
    from google.colab import files
    uploaded = files.upload()
    my_pdf = next(iter(uploaded))
    my_statement = parse_statement(my_pdf)
    print(f"Язык: {my_statement['lang']}, операций: {len(my_statement['transactions'])}, "
          f"сверка с шапкой: {my_statement['checks']['ok']}")
    my_conn = build_db(my_statement, "my_statement.db")
    print(categorize_all(my_conn, llm))
    _ = demo("Сколько я потратил за этот период и на что больше всего?", my_conn)
except ImportError:
    print("Загрузка файлов работает только в Colab.")"""),
    md("""## 13. Выводы
*(заполнить после запуска, каждое утверждение — с числом из таблицы выше)*

**Результаты.** Лучший вариант — … : решено … / 41 задачи (…%) против … у LLM без инструментов.
Самопроверка добавила … решённых задач ценой … дополнительных вызовов LLM на задачу;
исправила задачи …, сломала … . Разница в … задач — это (много / слишком мало, чтобы
утверждать, что самопроверка лучше).

**Группы ошибок** (не меньше 20 ошибок лучшей системы, включая ошибки категоризации):

| Группа | Сколько | Пример |
|---|---|---|
| … | … | … |

**Что попробовать дальше:** …"""),
]

ev = split_cells(ROOT / "evaluation.py")
idx = lambda prefix: next(i for i, c in enumerate(ev) if c.cell_type == "markdown" and c.source.startswith(prefix))
s8, s9, s10, s11 = idx("## 8."), idx("## 9."), idx("## 10."), idx("## 11.")
cells += ev[:s8] + G["tasks"]          # 7. задачи
cells += ev[s8:s9] + G["runs"]         # 8. запуск
cells += ev[s9:s10] + G["table"]       # 9. результаты
cells += ev[s10:s11] + G["cat"]        # 10. категоризация
cells += ev[s11:] + G["traces"]        # 11–13. трейсы, ошибки, демо, выводы

# 14. Тот же агент в Telegram-боте (bot.py работает на своём компьютере, не в Colab)
cells += [md("""## 14. Приложение: тот же агент в Telegram-боте

Агент из этого ноутбука (`finagent.py`) без изменений работает в Telegram-боте `bot.py`.
Бот запускается на своём компьютере (`python bot.py`, инструкция — в README), в Colab — нет.

```
PDF (kk/ru/en) → kaspi_parser → build_db (имена → Person_N) → categorize_all (LLM)
              → bot_data/<Telegram ID>.db — отдельная база на каждого человека
вопрос текстом или голосом (Whisper локально) → агент: LLM ⇄ 6 инструментов → самопроверка
              → псевдонимы → настоящие имена → ответ в Telegram
```

| Функция бота | NLP | Агент | Что внутри |
|---|---|---|---|
| Вопрос текстом | ✅ | ✅ | LLM понимает вопрос (3 языка), выбирает инструменты, отвечает |
| Вопрос голосом | ✅ | ✅ | Распознавание речи (Whisper, ru/kk/en) на компьютере → агент; в чате «Слушаю… → Думаю… → ответ» |
| 🔮 Прогноз, 📊 траты, 🔁 подписки | ✅ | ✅ | Готовые вопросы агенту → `forecast_month`, `sql_query`, `find_recurring` |
| Метки и смена категории | ✅ | ✅ | `tag_transactions` с кнопками «Да / Нет», `set_category` |
| Категоризация при загрузке PDF | ✅ | ❌ | Классификация названий магазинов LLM, пачками по 40 |
| Псевдонимы имён | ✅ | ❌ | Правила с учётом падежей и латиницы («Даны», «Ерланға», «Dana»); ИП с фамилией → `ИП_N` |
| `/chart`, `/export` (CSV), `/tags`, дашборд `/app` | ❌ | ❌ | Прямо из базы, без LLM |
| Интерфейс на английском / русском | ❌ | ❌ | Английский по умолчанию, русский — по `/language`; агент отвечает на языке вопроса |

**Куда уходят данные.** На компьютере остаются выписка, настоящие имена, аудио, графики и CSV.
В Gemini уходят вопрос и строки, которые вернули инструменты (даты, суммы, магазины), — с
псевдонимами вместо имён людей (`Person_N`) и ИП с фамилией владельца (`ИП_N`). Таблицу настоящих имён инструмент SQL прочитать не может (`set_authorizer`).
Telegram видит переписку и файлы, как у любого бота. Дашборд отдаёт данные только по подписи
Telegram (`initData`, HMAC токеном бота). `/stop` удаляет выписку, метки и имя пользователя;
трейсинг LangSmith по умолчанию выключен.""")]

nb = nbf.v4.new_notebook(cells=cells)
nb.metadata["kernelspec"] = {"name": "python3", "display_name": "Python 3", "language": "python"}
nb.metadata["colab"] = {"provenance": []}
nbf.write(nb, ROOT / "kaspi_agent.ipynb")
print(f"kaspi_agent.ipynb: {len(cells)} ячеек")

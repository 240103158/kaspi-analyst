"""Тесты шести инструментов агента — без LLM и без сети (ни Gemini, ни Нацбанк не вызываются).

    python -m unittest test_tools -v

Что проверяется: каждый инструмент вызывается напрямую, в том числе с плохими входными данными,
и мы смотрим на текст, который получил бы агент (ERROR / EMPTY / NEED_INCOME). Отдельно — защита
данных: только чтение, закрытая таблица people, псевдонимы имён.
В отличие от evaluation.py, здесь не проверяется, умеет ли LLM решать вопросы: только поведение инструментов.
"""

import shutil
import sqlite3
import tempfile
import unittest
import urllib.error
import warnings
from pathlib import Path
from unittest import mock

import finagent
from evaluation import load_ground_truth, reference_forecast
from finagent import (Pseudonymizer, apply_category_rules, build_db, make_tools)
from kaspi_parser import parse_statement
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from typing_extensions import TypedDict

ROOT = Path(__file__).parent
TMP = Path(tempfile.mkdtemp(prefix="kaspi_tools_"))
TEMPLATES: dict[str, Path] = {}


def make_template(name: str, pdf: str, gt_csv: str) -> Path:
    """База из синтетической выписки: категории берём из ground truth (вместо вызова LLM)."""
    path = TMP / f"{name}.template.db"
    conn = build_db(parse_statement(str(ROOT / pdf)), str(path))
    gt = load_ground_truth(str(ROOT / gt_csv))
    ids = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, date, amount FROM tx")}
    assert len(ids) == len(gt) and all(ids[r["tx_id"]] == (r["date"], r["amount"]) for r in gt), "id не совпадают"
    conn.executemany("UPDATE tx SET category = ? WHERE id = ?", [(r["category"], r["tx_id"]) for r in gt])
    conn.execute("INSERT OR REPLACE INTO merchant_category "
                 "SELECT counterparty, category, 'llm' FROM tx WHERE is_person = 0 GROUP BY counterparty")
    conn.commit()
    conn.close()
    return path


def setUpModule():
    warnings.filterwarnings("ignore", category=ResourceWarning)     # evaluation.load_ground_truth не закрывает файл
    TEMPLATES["base"] = make_template("base", "data/statement_ru.pdf", "data/ground_truth.csv")
    TEMPLATES["december"] = make_template("december", "data/december/statement_ru.pdf", "data/december/ground_truth.csv")
    TEMPLATES["short"] = make_template("short", "data/december_short/statement_ru.pdf",
                                       "data/december_short/ground_truth.csv")


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


class ToolTestCase(unittest.TestCase):
    """Каждый тест получает свежую копию базы (инструменты меняют метки и категории)."""
    db = "base"

    def setUp(self):
        self.path = TMP / f"{self.id().split('.')[-1]}.db"
        shutil.copy(TEMPLATES[self.db], self.path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.tools = {t.name: t for t in make_tools(self.conn)}

    def tearDown(self):
        self.conn.close()

    def call(self, name: str, **args) -> str:
        return self.tools[name].invoke(args)

    def count(self, sql: str, *params):
        return self.conn.execute(sql, params).fetchone()[0]


# ---------------------------------------------------------------------------
# 1. sql_query
# ---------------------------------------------------------------------------

class SqlQueryTests(ToolTestCase):
    def test_select_returns_header_and_rows(self):
        out = self.call("sql_query", query="SELECT COUNT(*) AS n FROM tx")
        self.assertEqual(out.splitlines(), ["n", "311"])

    def test_trailing_semicolon_is_ok(self):
        self.assertEqual(self.call("sql_query", query="SELECT 1 AS x;").splitlines(), ["x", "1"])

    def test_with_cte_select_is_allowed(self):
        out = self.call("sql_query", query="WITH t AS (SELECT amount FROM tx) SELECT COUNT(*) AS n FROM t")
        self.assertIn("311", out)

    def test_not_a_select_is_rejected_and_data_untouched(self):
        for q in ["DELETE FROM tx", "UPDATE tx SET amount = 0", "DROP TABLE tx", "INSERT INTO tx (id) VALUES (999)",
                  "ATTACH DATABASE 'x.db' AS x", "PRAGMA table_info(tx)", "VACUUM"]:
            with self.subTest(q=q):
                self.assertEqual(self.call("sql_query", query=q), "ERROR: разрешены только запросы SELECT.")
        self.assertEqual(self.count("SELECT COUNT(*) FROM tx"), 311)

    def test_write_hidden_inside_with_is_denied_by_authorizer(self):
        out = self.call("sql_query", query="WITH t AS (SELECT 1) DELETE FROM tx")
        self.assertTrue(out.startswith("ERROR"), out)
        self.assertEqual(self.count("SELECT COUNT(*) FROM tx"), 311)

    def test_two_statements_are_rejected(self):
        out = self.call("sql_query", query="SELECT 1; DELETE FROM tx")
        self.assertTrue(out.startswith("ERROR"), out)
        self.assertEqual(self.count("SELECT COUNT(*) FROM tx"), 311)

    def test_people_table_is_closed(self):
        for q in ["SELECT * FROM people", "SELECT real_name FROM people",
                  "SELECT counterparty, (SELECT real_name FROM people LIMIT 1) FROM tx LIMIT 1"]:
            with self.subTest(q=q):
                out = self.call("sql_query", query=q)
                self.assertTrue(out.startswith("ERROR"), out)
                self.assertNotIn("Айгерим", out)

    def test_syntax_error_gives_hint(self):
        out = self.call("sql_query", query="SELECT FROM tx WHERE")
        self.assertTrue(out.startswith("ERROR"))
        self.assertIn("синтаксис", out)

    def test_unknown_column_is_error(self):
        self.assertTrue(self.call("sql_query", query="SELECT nope FROM tx").startswith("ERROR"))

    def test_empty_result_hints_period_and_categories(self):
        out = self.call("sql_query", query="SELECT * FROM tx WHERE counterparty = 'нет такого'")
        self.assertTrue(out.startswith("EMPTY"))
        self.assertIn("2026-09-01", out)
        self.assertIn("Продукты", out)

    def test_row_limit(self):
        out = self.call("sql_query", query="SELECT * FROM tx")
        lines = out.splitlines()
        self.assertEqual(len(lines), 1 + finagent.MAX_ROWS + 1)          # заголовок + 60 строк + примечание
        self.assertIn("показаны первые 60", lines[-1])

    def test_authorizer_is_removed_afterwards(self):
        """После ошибки запрос от самого бота (метки) должен работать: authorizer не должен «залипнуть»."""
        self.call("sql_query", query="SELECT * FROM people")
        self.conn.execute("UPDATE tx SET tag = 'проверка' WHERE id = 1")
        self.assertEqual(self.conn.execute("SELECT tag FROM tx WHERE id = 1").fetchone()[0], "проверка")

    def test_statement_info_is_readable(self):
        out = self.call("sql_query", query="SELECT value FROM statement_info WHERE key = 'closing_balance'")
        self.assertIn("74384", out)


# ---------------------------------------------------------------------------
# 2. find_recurring
# ---------------------------------------------------------------------------

class FindRecurringTests(ToolTestCase):
    def test_finds_planted_subscriptions_and_bills(self):
        out = self.call("find_recurring")
        for name in ["Spotify", "Netflix", "Yandex Plus", "Beeline", "Meganet", "OPENAI", "Отбасы банк"]:
            with self.subTest(name=name):
                self.assertIn(name, out)

    def test_frequent_shop_is_not_a_subscription(self):
        out = self.call("find_recurring")
        self.assertNotIn("Yandex Go", out)
        self.assertNotIn("Magnum", out)

    def test_amounts_are_negative_and_days_given(self):
        row = next(l for l in self.call("find_recurring").splitlines() if l.startswith("Spotify"))
        self.assertEqual(row.split(" | ")[1], "-2690.0")

    def test_needs_more_months_than_statement_has(self):
        out = self.call("find_recurring", min_months=4)          # в выписке всего 3 месяца
        self.assertTrue(out.startswith("EMPTY"), out)
        self.assertIn("min_months=4", out)

    def test_netflix_needs_only_two_months(self):
        self.assertIn("Netflix", self.call("find_recurring", min_months=2))
        self.assertNotIn("Netflix", self.call("find_recurring", min_months=3))   # появилась только в октябре


# ---------------------------------------------------------------------------
# 3. forecast_month
# ---------------------------------------------------------------------------

class ForecastFinishedMonthTests(ToolTestCase):
    def test_month_already_finished(self):
        out = self.call("forecast_month")
        self.assertIn("Месяц в выписке уже закончился", out)
        self.assertNotIn("ПРОГНОЗ", out)


class ForecastNoHistoryTests(ToolTestCase):
    db = "short"                                                     # только 1–14 декабря, истории нет

    def test_no_income_in_history_asks_user(self):
        out = self.call("forecast_month")
        self.assertIn("NEED_INCOME", out)
        self.assertIn("Остаток на карте сейчас: 163550", out)
        self.assertIn("Потрачено с начала месяца: 116450", out)

    def test_user_income_is_used_and_remembered(self):
        first = self.call("forecast_month", expected_income=150000)
        self.assertNotIn("NEED_INCOME", first)
        self.assertIn("со слов пользователя", first)
        again = self.call("forecast_month")                        # без аргумента: запомнено на этот месяц
        self.assertNotIn("NEED_INCOME", again)
        self.assertIn("150000", again)

    def test_user_income_changes_the_result_by_exactly_that_amount(self):
        def end(text):
            return int(text.split("ПРОГНОЗ остатка на конец месяца: ~")[1].split(" ")[0])
        a = end(self.call("forecast_month", expected_income=0))
        b = end(self.call("forecast_month", expected_income=150000))
        self.assertAlmostEqual(b - a, 150000, delta=1)


class ForecastWithHistoryTests(ToolTestCase):
    db = "december"

    def test_matches_independent_reference_formula(self):
        """Как в оценке: сравниваем с reference_forecast() — отдельной простой формулой по ground truth."""
        gt = load_ground_truth(str(ROOT / "data/december/ground_truth.csv"))
        ref = reference_forecast(gt, opening=120_000)
        out = self.call("forecast_month")
        end = int(out.split("ПРОГНОЗ остатка на конец месяца: ~")[1].split(" ")[0])
        self.assertAlmostEqual(end, ref["end"], delta=1000)
        self.assertNotIn("NEED_INCOME", out)
        self.assertIn("Регулярные поступления", out)


# ---------------------------------------------------------------------------
# 4. exchange_rate (сеть заменена заглушкой)
# ---------------------------------------------------------------------------

RATES = {"2026-11-30": {"USD": 458.13, "EUR": 530.0}, "2026-11-28": {"USD": 457.0}}


def fake_fetch(day, timeout=10.0):
    return RATES.get(day.isoformat(), {})           # на выходные и праздники курсов нет -> пустой словарь


class ExchangeRateTests(ToolTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(finagent, "fetch_nbk_rates", side_effect=fake_fetch)
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)

    def test_normal_rate(self):
        self.assertEqual(self.call("exchange_rate", currency="USD", date_iso="2026-11-30"),
                         "1 USD = 458.13 KZT на 2026-11-30")

    def test_currency_case_and_spaces_are_forgiven(self):
        out = self.call("exchange_rate", currency=" usd ", date_iso=" 2026-11-30 ")
        self.assertIn("1 USD = 458.13", out)

    def test_invalid_dates(self):
        for d in ["2026-09-31", "2026-13-01", "30.11.2026", "вчера", ""]:
            with self.subTest(date=d):
                out = self.call("exchange_rate", currency="USD", date_iso=d)
                self.assertTrue(out.startswith("ERROR: неверная дата"), out)
        self.fetch.assert_not_called()                              # до сети дело не дошло

    def test_future_date(self):
        out = self.call("exchange_rate", currency="USD", date_iso="2099-01-01")
        self.assertIn("в будущем", out)
        self.fetch.assert_not_called()

    def test_unknown_currency(self):
        out = self.call("exchange_rate", currency="XXX", date_iso="2026-11-30")
        self.assertTrue(out.startswith("ERROR: валюта 'XXX' не найдена"), out)

    def test_weekend_falls_back_to_previous_day(self):
        out = self.call("exchange_rate", currency="USD", date_iso="2026-11-29")      # воскресенье
        self.assertIn("1 USD = 457.0 KZT на 2026-11-28", out)
        self.assertIn("курса нет", out)

    def test_no_rates_for_six_days(self):
        out = self.call("exchange_rate", currency="USD", date_iso="2026-05-10")
        self.assertTrue(out.startswith("ERROR: курс USD не найден за 6 дней"), out)

    def test_api_down_is_reported_not_raised(self):
        for exc in [urllib.error.URLError("нет сети"), TimeoutError("таймаут"), ValueError("битый XML")]:
            with self.subTest(exc=type(exc).__name__):
                self.fetch.side_effect = exc
                out = self.call("exchange_rate", currency="USD", date_iso="2026-11-30")
                self.assertTrue(out.startswith("ERROR: API Нацбанка недоступен"), out)


# ---------------------------------------------------------------------------
# 5. tag_transactions (подтверждение — через настоящий граф LangGraph)
# ---------------------------------------------------------------------------

class _S(TypedDict):
    out: str


class TagTests(ToolTestCase):
    def run_tag(self, ids, tag, answer=None):
        """Запускает инструмент внутри мини-графа с checkpointer: interrupt() работает только в графе.
        -> (текст ответа инструмента или None, если граф ждёт ответа; данные запроса на подтверждение)."""
        tool = self.tools["tag_transactions"]
        g = StateGraph(_S)
        g.add_node("n", lambda s: {"out": tool.invoke({"transaction_ids": ids, "tag": tag})})
        g.add_edge(START, "n")
        g.add_edge("n", END)
        app = g.compile(checkpointer=InMemorySaver())
        cfg = {"configurable": {"thread_id": "t"}}
        app.invoke({"out": ""}, cfg)
        snap = app.get_state(cfg)
        request = snap.interrupts[0].value if snap.interrupts else None
        if answer is None:
            return None, request
        app.invoke(Command(resume=answer), cfg)
        return app.get_state(cfg).values["out"], request

    def tags_in_db(self):
        return dict(self.conn.execute("SELECT id, tag FROM tx WHERE tag != ''"))

    def test_asks_before_changing_anything(self):
        out, request = self.run_tag([1, 2], "тест")
        self.assertIsNone(out)                                       # граф стоит на паузе
        self.assertEqual(request["action"], "tag")
        self.assertEqual(request["tag"], "тест")
        self.assertEqual([r[0] for r in request["rows"]], [1, 2])
        self.assertEqual(request["total"], round(sum(r[2] for r in request["rows"]), 2))
        self.assertEqual(self.tags_in_db(), {})                      # пока никто не ответил — в базе пусто

    def test_yes_sets_tag_only_on_given_ids(self):
        out, _ = self.run_tag([2, 1, 2], "тест", "да")               # дубль id не считается дважды
        self.assertIn("поставлена на 2 операций", out)
        self.assertEqual(self.tags_in_db(), {1: "тест", 2: "тест"})

    def test_all_accepted_yes_words(self):
        for word in ["да", "ДА", "  yes ", "иә", "y", "ok", "Ok"]:
            with self.subTest(word=word):
                self.conn.execute("UPDATE tx SET tag = ''")
                out, _ = self.run_tag([5], "т", word)
                self.assertIn("Готово", out)
                self.assertEqual(self.tags_in_db(), {5: "т"})

    def test_no_or_garbage_changes_nothing(self):
        for word in ["нет", "no", "", "может быть", "не знаю"]:
            with self.subTest(word=word):
                out, _ = self.run_tag([5], "т", word)
                self.assertEqual(out, "Пользователь отказался. Метки не поставлены.")
                self.assertEqual(self.tags_in_db(), {})

    def test_unknown_ids_are_rejected_before_asking(self):
        out = self.call("tag_transactions", transaction_ids=[1, 9999], tag="т")
        self.assertTrue(out.startswith("ERROR: операций с id [9999] нет"), out)
        self.assertEqual(self.tags_in_db(), {})

    def test_empty_input_is_rejected(self):
        self.assertTrue(self.call("tag_transactions", transaction_ids=[], tag="т").startswith("ERROR"))
        self.assertTrue(self.call("tag_transactions", transaction_ids=[1], tag="   ").startswith("ERROR"))


# ---------------------------------------------------------------------------
# 6. set_category
# ---------------------------------------------------------------------------

class SetCategoryTests(ToolTestCase):
    def test_changes_all_rows_of_merchant_and_remembers_choice(self):
        n = self.count("SELECT COUNT(*) FROM tx WHERE counterparty = 'Magnum Cash&Carry'")
        self.assertGreater(n, 0)
        out = self.call("set_category", counterparty="Magnum Cash&Carry", category="Развлечения")
        self.assertIn(f"{n} операций", out)
        self.assertEqual(self.count("SELECT COUNT(*) FROM tx WHERE counterparty = 'Magnum Cash&Carry' "
                                    "AND category = 'Развлечения'"), n)
        self.assertEqual(self.conn.execute("SELECT category, source FROM merchant_category "
                                           "WHERE counterparty = 'Magnum Cash&Carry'").fetchone(),
                         ("Развлечения", "user"))

    def test_other_merchants_untouched(self):
        before = self.count("SELECT COUNT(*) FROM tx WHERE category = 'Продукты'")
        n = self.count("SELECT COUNT(*) FROM tx WHERE counterparty = 'Magnum Cash&Carry'")
        self.call("set_category", counterparty="Magnum Cash&Carry", category="Развлечения")
        self.assertEqual(self.count("SELECT COUNT(*) FROM tx WHERE category = 'Продукты'"), before - n)

    def test_unknown_category_is_rejected_with_list(self):
        out = self.call("set_category", counterparty="Magnum Cash&Carry", category="Космос")
        self.assertTrue(out.startswith("ERROR: нет категории 'Космос'"), out)
        self.assertIn("Продукты", out)
        self.assertEqual(self.count("SELECT COUNT(*) FROM tx WHERE category = 'Космос'"), 0)

    def test_unknown_merchant_suggests_similar(self):
        out = self.call("set_category", counterparty="Magnum Cash", category="Продукты")   # неполное название
        self.assertTrue(out.startswith("ERROR: получатель 'Magnum Cash' не найден"), out)
        self.assertIn("Magnum Cash&Carry", out)

    def test_user_choice_survives_automatic_rules(self):
        """apply_category_rules() (правила до LLM) не должна перебивать выбор пользователя."""
        self.call("set_category", counterparty="Yandex Go", category="Развлечения")    # правило говорит «Транспорт»
        apply_category_rules(self.conn)
        self.assertEqual(self.count("SELECT COUNT(*) FROM tx WHERE counterparty = 'Yandex Go' "
                                    "AND category != 'Развлечения'"), 0)


# ---------------------------------------------------------------------------
# Защита имён: Pseudonymizer
# ---------------------------------------------------------------------------

class PseudonymizerTests(ToolTestCase):
    def setUp(self):
        super().setUp()
        self.ps = Pseudonymizer(self.conn)
        self.alias = dict((real.split()[0], a) for a, real, _ in self.ps.people)     # «Айгерим» -> Person_N

    def test_names_in_cases_and_latin_are_hidden(self):
        for text, first in [("перевёл Айгерим", "Айгерим"), ("Ерлану 10 ноября", "Ерлан"),
                            ("ДР Даны", "Дана"), ("Дананың туған күні", "Дана"), ("Dana birthday", "Дана"),
                            ("для Erlan", "Ерлан")]:
            with self.subTest(text=text):
                hidden = self.ps.hide(text)
                self.assertIn(self.alias[first], hidden)
                self.assertNotRegex(hidden, "(?i)айгерим|ерлан|дана|dana|erlan")

    def test_hide_then_reveal_restores_real_name(self):
        hidden = self.ps.hide("Сколько я перевёл Айгерим Б.?")
        self.assertNotIn("Айгерим", hidden)
        self.assertIn("Айгерим Б.", self.ps.reveal(hidden))

    def test_ordinary_words_and_shops_are_not_touched(self):
        for text in ["Сколько я потратил в Magnum и на такси в ноябре?", "Покажи данные по Yandex Go и Netflix",
                     "Какие у меня подписки и сколько осталось до конца месяца?"]:
            with self.subTest(text=text):
                self.assertEqual(self.ps.hide(text), text)

    def test_tx_table_has_no_real_names(self):
        names = [real for _, real, _ in self.ps.people]
        dump = "\n".join(str(r) for r in self.conn.execute("SELECT counterparty, category FROM tx"))
        for n in names:
            self.assertNotIn(n, dump)

    def test_person_and_sole_trader_aliases(self):
        aliases = [a for a, _, _ in self.ps.people]
        self.assertTrue(any(a.startswith("Person_") for a in aliases))
        self.assertTrue(any(a.startswith("ИП_") for a in aliases))


if __name__ == "__main__":
    unittest.main(verbosity=2)

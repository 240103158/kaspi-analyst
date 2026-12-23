"""Чат с агентом в терминале.

    python chat.py                         # синтетическая выписка (data/statement_ru.pdf)
    python chat.py путь/к/выписке.pdf      # своя выписка Kaspi Gold (kk / ru / en)

Ключ берётся из файла .env (GOOGLE_API_KEY=...). Модель можно поменять в .env: MODEL=...
Выход — пустая строка или «выход».
"""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

ROOT = Path(__file__).parent
console = Console()


def load_env() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            key, _, value = line.strip().partition("=")
            if key and not key.startswith("#"):
                os.environ.setdefault(key, value)


def langsmith_status() -> str:
    """Проверяет ключ LangSmith и регион (US/EU), прячет служебные логи LangSmith.

    Если ключ не принят ни одним регионом, трейсинг выключается, чтобы не сыпались ошибки 403.
    """
    import logging
    import urllib.error
    import urllib.request

    for name in ("langsmith", "langsmith.client", "langsmith._internal"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    if os.environ.get("LANGSMITH_TRACING", "").lower() != "true":
        return "выключен"
    key = os.environ.get("LANGSMITH_API_KEY", "")
    if not key:
        os.environ["LANGSMITH_TRACING"] = "false"
        return "выключен: в .env нет LANGSMITH_API_KEY"
    candidates = [os.environ.get("LANGSMITH_ENDPOINT"), "https://api.smith.langchain.com",
                  "https://eu.api.smith.langchain.com"]
    last = ""
    for ep in dict.fromkeys(c.rstrip("/") for c in candidates if c):
        try:
            req = urllib.request.Request(f"{ep}/sessions?limit=1", headers={"x-api-key": key})
            urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            continue
        except Exception as e:
            last = type(e).__name__
            continue
        os.environ["LANGSMITH_ENDPOINT"] = ep
        site = "https://eu.smith.langchain.com" if "//eu." in ep else "https://smith.langchain.com"
        return f"включён ✓ проект «{os.environ.get('LANGSMITH_PROJECT', 'default')}» → {site}"
    os.environ["LANGSMITH_TRACING"] = "false"
    return f"ошибка ({last}): ключ не принят ни в US, ни в EU — трейсинг выключен"


def make_llm():
    from langchain_core.rate_limiters import InMemoryRateLimiter
    from langchain_google_genai import ChatGoogleGenerativeAI

    model = os.environ.get("MODEL", "gemini-3.5-flash-lite")
    llm = ChatGoogleGenerativeAI(
        model=model, temperature=0, api_key=os.environ["GOOGLE_API_KEY"], retries=4, request_timeout=120,
        rate_limiter=InMemoryRateLimiter(requests_per_second=float(os.environ.get("RPM", 8)) / 60, check_every_n_seconds=0.2, max_bucket_size=1))
    return llm, model


def confirm(payload) -> str:
    table = Table(title=f"Поставить метку «{payload['tag']}»?", title_style="bold yellow")
    table.add_column("#", justify="right", style="dim")
    table.add_column("Дата")
    table.add_column("Сумма", justify="right")
    table.add_column("Получатель")
    for i, d, a, c in payload["rows"]:
        table.add_row(str(i), d, f"{a:,.0f} ₸".replace(",", " "), c)
    table.add_section()
    table.add_row("", "Итого", f"{payload['total']:,.0f} ₸".replace(",", " "), "", style="bold")
    console.print(table)
    return Prompt.ask("Подтвердить", choices=["да", "нет"], default="да")


def show_result(res: dict) -> None:
    for m in res["trace"]:
        for c in m.get("tool_calls", []):
            args = ", ".join(f"{k}={v}" for k, v in c["args"].items())
            console.print(f"  🔧 [bold]{c['name']}[/]  [dim]{args[:110]}[/]")
    body = Markdown(res["answer"]) if res["answer"] else "[red](нет ответа)[/]"
    console.print(Panel(body, title="Агент", title_align="left", border_style="green", padding=(1, 2)))
    if res["error"]:
        console.print(f"  [red]ошибка: {res['error'][:200]}[/]")
    console.print(f"  [dim]вызовов LLM: {res['llm_calls']} · инструментов: {res['tool_calls']} · "
                  f"самопроверок: {res['checks']}[/]")


def main() -> None:
    load_env()
    if not os.environ.get("GOOGLE_API_KEY"):
        sys.exit("Нет ключа: добавьте строку GOOGLE_API_KEY=... в файл .env")

    from finagent import advance, build_agent, build_db, categorize_all, start_question
    from kaspi_parser import parse_statement

    pdf = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "data" / "statement_ru.pdf")
    if not Path(pdf).exists():
        if pdf.endswith("statement_ru.pdf"):
            subprocess.run([sys.executable, str(ROOT / "generate_statement.py"), "--out", str(ROOT / "data")],
                           check=True)
        else:
            sys.exit(f"Файл не найден: {pdf}")

    tracing = langsmith_status()
    llm, model = make_llm()
    st = parse_statement(pdf)
    ok = "[green]сходится[/]" if st["checks"]["ok"] else "[red]НЕ СХОДИТСЯ[/]"
    db_path = ROOT / f"{Path(pdf).stem}.db"
    if db_path.exists():
        conn = sqlite3.connect(db_path, check_same_thread=False)
    else:
        conn = build_db(st, str(db_path))
        with console.status("Категоризирую магазины…"):
            categorize_all(conn, llm)

    console.print(Panel(
        f"[bold]Выписка:[/] {Path(pdf).name}   [bold]язык:[/] {st['lang']}   "
        f"[bold]операций:[/] {len(st['transactions'])}\n"
        f"[bold]Период:[/] {st['period'][0]} … {st['period'][1]}   "
        f"[bold]остаток:[/] {st['opening']:,.0f} → {st['closing']:,.0f} ₸   [bold]сверка:[/] {ok}\n"
        f"[dim]Модель {model}. LangSmith: {tracing}. Пустая строка — выход.[/]".replace(",", " "),
        title="💳 Kaspi-аналитик", title_align="left", border_style="cyan"))

    agent = build_agent(llm, conn, "full")
    history = None
    while True:
        try:
            q = console.input("\n[bold cyan]Вы:[/] ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not q or q.lower() in ("выход", "exit", "quit"):
            break
        session = start_question(agent, conn, q, history=history)
        session["cfg"]["tags"] = ["terminal"]
        with console.status("Думаю…"):
            status, data = advance(session)
        while status == "confirm":
            reply = confirm(data)
            with console.status("Продолжаю…"):
                status, data = advance(session, reply)
        show_result(data)
        if data["answer"] and not data["error"]:
            history = (q, data["answer"])
    from langchain_core.tracers.langchain import wait_for_all_tracers
    wait_for_all_tracers()


if __name__ == "__main__":
    main()

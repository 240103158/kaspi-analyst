"""Задаёт описание, строку «о боте» и меню команд: английский — по умолчанию, русский — для Telegram на русском.

Тексты команд берутся из i18n.py (их же бот ставит сам при запуске).
Запуск: python set_bot_profile.py   (токен берётся из TELEGRAM_BOT_TOKEN в .env)
"""
import json
import os
import urllib.request
from pathlib import Path

TEXTS = {
    "": {  # по умолчанию (основной язык) — английский, для всех, у кого нет своей версии
        "description": "I analyze your spending from a Kaspi Gold statement 📊\n\n📄 Send a PDF statement and ask in English, Russian or Kazakh:\n• How much did I spend on taxis in November?\n• What subscriptions do I have and what do they cost?\n• Will my money last until the end of the month? 🔮\n\n🏷 I tag transactions and convert at the National Bank rate.\n🔒 PDFs are deleted right after parsing; people's names are replaced with aliases.\n\nUnofficial bot, not affiliated with Kaspi.",
        "short_description": 'Spending analysis for your Kaspi Gold statement: ask in 3 languages, see subscriptions, forecast. Unofficial.',
    },
    "ru": {  # тем, у кого Telegram на русском
        "description": 'Анализирую расходы по выписке Kaspi Gold 📊\n\n📄 Пришлите PDF-выписку и спрашивайте на русском, қазақша или English:\n• Сколько я потратил на такси в ноябре?\n• Какие у меня подписки и сколько они стоят?\n• Хватит ли денег до конца месяца? 🔮\n\n🏷 Ставлю метки на операции, считаю по курсу Нацбанка.\n🔒 PDF удаляю сразу после разбора, имена людей заменяю псевдонимами.\n\nНеофициальный бот, с Kaspi не связан.',
        "short_description": 'Анализ трат по выписке Kaspi Gold: вопросы на 3 языках, подписки, прогноз до конца месяца. Неофициальный бот.',
    },
}


def load_token() -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        for line in (Path(__file__).parent / ".env").read_text().splitlines():
            if line.strip().startswith("TELEGRAM_BOT_TOKEN="):
                token = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN не найден в .env")
    return token


def call(token: str, method: str, payload: dict) -> None:
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        result = json.load(resp)
    if not result.get("ok"):
        raise SystemExit(f"{method}: {result}")


def main() -> None:
    from i18n import COMMANDS
    token = load_token()
    assert {c for c, _ in COMMANDS["en"]} == {c for c, _ in COMMANDS["ru"]}, "команды en и ru не совпадают"
    for lang, t in TEXTS.items():
        assert len(t["description"]) <= 512 and len(t["short_description"]) <= 120, lang
        call(token, "setMyDescription", {"description": t["description"], "language_code": lang})
        call(token, "setMyShortDescription",
             {"short_description": t["short_description"], "language_code": lang})
        call(token, "setMyCommands", {
            "commands": [{"command": c, "description": d} for c, d in COMMANDS[lang or "en"]],
            "language_code": lang,
        })
        print(f"✓ {lang or 'default (en)'}")


if __name__ == "__main__":
    main()

"""Тексты бота на двух языках. Английский — по умолчанию; русский — тем, кто выбрал его командой /language.

    tr(lang, "key", **values) -> текст

Категории в базе хранятся по-русски (их видит LLM и оценка) — для показа их переводит cat().
"""

from __future__ import annotations


CATEGORY_EN = {
    "Продукты": "Groceries", "Кафе и рестораны": "Cafes & restaurants", "Транспорт": "Transport",
    "Подписки": "Subscriptions", "Связь": "Mobile & internet", "Покупки": "Shopping", "Здоровье": "Health",
    "Развлечения": "Entertainment", "Образование": "Education", "Услуги": "Services",
    "Путешествия": "Travel", "Подарки": "Gifts", "Сбережения": "Savings", "Переводы": "Transfers",
    "Снятие наличных": "Cash withdrawal", "Пополнение": "Top-ups", "Другое": "Other",
    "Остальное": "Everything else",
}


def cat(name: str | None, lang: str) -> str:
    name = name or "Другое"
    return CATEGORY_EN.get(name, name) if lang == "en" else name


MONTHS = {
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "ru": ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"],
}
MONTHS_FULL = {
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"],
    "ru": ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь",
           "октябрь", "ноябрь", "декабрь"],
}

BUTTONS = {
    "en": {"forecast": "🔮 Forecast to month end", "chart": "📈 Spending chart",
           "spending": "📊 Last month's spending", "subscriptions": "🔁 My subscriptions",
           "tags": "🏷 Tags & categories", "export": "📥 CSV", "help": "❓ Help", "app": "📊 Open"},
    "ru": {"forecast": "🔮 Прогноз до конца месяца", "chart": "📈 График трат",
           "spending": "📊 Траты за последний месяц", "subscriptions": "🔁 Мои подписки",
           "tags": "🏷 Метки и категории", "export": "📥 CSV", "help": "❓ Помощь", "app": "📊 Открыть"},
}
MENU_LAYOUT = [["forecast", "chart"], ["spending", "subscriptions"], ["tags", "export", "help"]]

QUESTIONS = {
    "en": {"forecast": "How much have I already spent this month, how much more will I spend before the end "
                       "of the month, and how much will I have left?",
           "spending": "How much did I spend in the last month of the statement and on which categories the most?",
           "subscriptions": "What regular subscriptions do I have and how much do they cost per month?"},
    "ru": {"forecast": "Сколько я уже потратил в этом месяце, сколько ещё потрачу до конца месяца "
                       "и сколько у меня останется?",
           "spending": "Сколько я потратил за последний месяц выписки и на какие категории больше всего?",
           "subscriptions": "Какие у меня регулярные подписки и сколько они стоят в месяц?"},
}

COMMANDS = {
    "en": [("app", "📊 Dashboard: spending, charts, all transactions"),
           ("forecast", "🔮 Forecast to the end of the month"),
           ("spending", "📊 Last month's spending"),
           ("chart", "📈 Spending chart by category and month"),
           ("export", "📥 Download spending and totals as CSV (Excel)"),
           ("subscriptions", "🔁 My subscriptions"),
           ("tags", "🏷 Tags and categories: totals and transactions"),
           ("demo", "🧪 Load a demo statement"),
           ("reset", "🗑 Delete my statement"),
           ("help", "❓ Help"),
           ("language", "🌐 Language: English / Русский"),
           ("stop", "⏹ Stop the bot and delete everything"),
           ("start", "👋 Start (again)")],
    "ru": [("app", "📊 Дашборд: траты, графики, все операции"),
           ("forecast", "🔮 Прогноз до конца месяца"),
           ("spending", "📊 Траты за последний месяц"),
           ("chart", "📈 График трат по категориям и месяцам"),
           ("export", "📥 Скачать траты и итоги в CSV (Excel)"),
           ("subscriptions", "🔁 Мои подписки"),
           ("tags", "🏷 Метки и категории: суммы и операции"),
           ("demo", "🧪 Загрузить демо-выписку"),
           ("reset", "🗑 Удалить мою выписку"),
           ("help", "❓ Помощь"),
           ("language", "🌐 Язык: Русский / English"),
           ("stop", "⏹ Остановить бота и удалить всё"),
           ("start", "👋 Начать (заново)")],
}

TOOLS = {
    "en": {"sql_query": "database", "find_recurring": "subscriptions", "forecast_month": "forecast",
           "exchange_rate": "National Bank rate", "tag_transactions": "tag", "set_category": "category"},
    "ru": {"sql_query": "база", "find_recurring": "подписки", "forecast_month": "прогноз",
           "exchange_rate": "курс Нацбанка", "tag_transactions": "метка", "set_category": "категория"},
}

OP_NAMES = {
    "en": {"purchase": "Purchase", "topup": "Top-up", "transfer": "Transfer", "withdrawal": "Cash withdrawal",
           "other": "Other"},
    "ru": {"purchase": "Покупка", "topup": "Пополнение", "transfer": "Перевод", "withdrawal": "Снятие наличных",
           "other": "Другое"},
}

T = {
    "en": {
        "help": (
            "I analyze your Kaspi Gold statement.\n\n"
            "1. Send a PDF statement (Kaspi → Kaspi Gold → Statement) in any language, or /demo for a "
            "synthetic one.\n"
            "2. Ask questions in English, Russian or Kazakh:\n"
            "• <i>How much did I spend on taxis in November?</i>\n"
            "• <i>How much was ChatGPT at the National Bank rate?</i>\n"
            "• <i>Tag the transfers to Aigerim on November 10 as «Dana's birthday»</i>\n"
            "• <i>Will my money last until the end of the month?</i> (🔮 forecast; if I can't see your "
            "salary, I'll ask)\n"
            "🎤 You can also ask by voice (up to a minute): speech is recognized on the bot's computer, "
            "the audio is not sent anywhere.\n"
            "3. Commands: /app (dashboard), /forecast, /spending, /chart, /export (CSV), /subscriptions, "
            "/tags, /reset, /language (English / Русский). Type «/» to see the list.\n\n"
            "🔒 The AI gets only what it needs to answer; names of people and of sole traders are replaced "
            "with aliases. The PDF is deleted right after parsing."),
        "hello": "👋 Hi! ",
        "lang_pick": "🌐 Choose the bot's language:",
        "lang_set": "✅ Language: English",
        "need_statement": "First send a Kaspi Gold PDF statement or tap /demo.",
        "answer_first": "First answer the question above: «Yes» or «No».",
        "thinking": "⏳ Thinking…",
        "continuing": "⏳ Continuing…",
        "listening": "🎤 Listening…",
        "voice_off": "🎤 Voice messages are turned off right now. Please type your question.",
        "voice_long": "🎤 That message is too long. Please keep it under {sec} seconds.",
        "voice_unclear": "🎤 I couldn't make that out. Try again or type your question.",
        "parsing": "⏳ Reading the statement and sorting shops into categories…",
        "parse_failed": "❌ Couldn't read it: {err}\nI need a Kaspi Gold PDF statement.",
        "send_pdf": "Please send the statement as a PDF.",
        "reset_done": "🗑 Statement and tags deleted. Send a new PDF or /demo.",
        "stopped": ("⏹ <b>Bot stopped</b>\n\n"
                    "• Statement and tags: deleted\n"
                    "• Your name, username and language: erased from the bot's database\n"
                    "• Question history: forgotten\n"
                    "• Unfinished actions: cancelled\n\n"
                    "Tap /start to begin again.\n\n"
                    "<i>The bot can't delete the chat messages themselves. Clear the history in Telegram: "
                    "⋮ → «Clear history».</i>"),
        "is_stopped": "⏹ The bot is stopped. Tap /start to begin again.",
        "private_only": "🔒 I only work in private messages: @{bot}",
        "closed": "🔒 This is a private bot. {group}Your Telegram ID: <code>{uid}</code>",
        "closed_group": "Members of the bot's group have access. Join it.\n",
        "groupid_group": "ID of this group", "groupid_private": "ID of this chat (= your Telegram ID)",
        "no_spending": "There's no spending in the statement, nothing to draw.",
        "export_summary": "📥 <b>Summary</b>: spending by category and month, totals and income",
        "export_ops": ("📥 <b>All transactions</b>: date, amount, counterparty, category, tag\n\n"
                       "<i>Opens in Excel, Numbers and Google Sheets. Names in the file are real, so don't "
                       "forward it to strangers.</i>"),
        "app_off": "📊 The dashboard isn't set up: the bot's owner needs to set WEBAPP_URL in .env.",
        "app_open": "📊 Spending, charts and all transactions in one window:",
        "list_stale": "The list is out of date. Open /tags again.",
        "back_to_list": "⬅️ All tags and categories",
        "yes": "✅ Yes", "no": "❌ No", "confirmed": "✅ Confirmed", "cancelled": "❌ Cancelled",
        "btn_stopped": "The bot is stopped. Tap /start", "btn_no_access": "No access",
        "error": "⚠️ Error: {err}. Please try again.",
        # ответы и сводки
        "no_answer": "😕 Couldn't answer.",
        "no_tools": "no tools",
        "how": "🔧 {tools} · AI: {n}×",
        "confirm": "🏷 Tag <b>«{tag}»</b> on {n} transaction(s)?\n\n<pre>{table}</pre>\nTotal: <b>{total}</b>",
        "lang_kk": "Kazakh", "lang_ru": "Russian", "lang_en": "English",
        "check_ok": "✅ matches the totals in the header", "check_bad": "⚠️ doesn't match the header",
        "tip_full": "<i>«What subscriptions do I have?»</i>",
        "tip_partial": "🔮 <b>Forecast to month end</b>: the month isn't over, I'll work out what you'll have left",
        "loaded": ("📄 <b>Statement loaded</b> ({language})\nPeriod: {start} … {end}\n"
                   "Transactions: {n} · {check}\n\nSpent: <b>{spent}</b>\nIncome: <b>{income}</b>\n"
                   "Most spent on: {top}\n\nAsk away! For example: {tip}"),
        "tags_line": "🏷 Your tags: <b>{n}</b> · spent {spent}",
        "tags_none": "🏷 No tags yet. Ask, for example: <i>«Tag the purchases at Meloman as «Study»»</i>",
        "groups": ("<b>📂 Tags and categories</b>\n\n{tags}\n📂 Categories: <b>{n}</b> · spent {spent}\n\n"
                   "Tap to see all transactions 👇"),
        "spent": "spent <b>{x}</b>", "received": "received <b>{x}</b>",
        "ops_count": "{n} transactions", "page": "Page {p} of {pages}",
        # график
        "chart_title": "Spending in {month}", "upto": " (through the {day}{suffix})",
        "chart_months": "Spending by month, ₸", "chart_top": "Most spent on {cat}: {sum}",
        "chart_vs": "Vs last month: {sign}{diff} ({sign}{pct}%)",
        # CSV
        "csv_ops": ["Date", "Amount, ₸", "Type", "Counterparty", "Category", "Tag", "Pending"],
        "csv_cat": "Category", "csv_total": "Total", "csv_total_spent": "Total spent", "csv_income": "Income",
        "csv_yes": "yes",
    },
    "ru": {
        "help": (
            "Я анализирую выписку Kaspi Gold.\n\n"
            "1. Пришлите PDF-выписку (Kaspi → Kaspi Gold → Выписка) на любом языке — или /demo для "
            "синтетической выписки.\n"
            "2. Задавайте вопросы на русском, қазақша или English:\n"
            "• <i>Сколько я потратил на такси в ноябре?</i>\n"
            "• <i>Сколько стоил ChatGPT по курсу Нацбанка?</i>\n"
            "• <i>Поставь метку «ДР Даны» на переводы Айгерим 10 ноября</i>\n"
            "• <i>Хватит ли мне денег до конца месяца?</i> (🔮 прогноз; если зарплаты не видно — спрошу)\n"
            "🎤 Можно спросить голосом (до минуты) — речь распознаётся на компьютере бота, "
            "аудио никуда не отправляется.\n"
            "3. Команды: /app (дашборд), /forecast, /spending, /chart, /export (CSV), /subscriptions, /tags, "
            "/reset, /language (Русский / English) — наберите «/», чтобы увидеть список.\n\n"
            "🔒 В ИИ уходит только то, что нужно для ответа; имена людей и ИП заменяются псевдонимами. "
            "PDF удаляется сразу после разбора."),
        "hello": "👋 Привет! ",
        "lang_pick": "🌐 Выберите язык бота:",
        "lang_set": "✅ Язык: русский",
        "need_statement": "Сначала пришлите PDF-выписку Kaspi Gold или нажмите /demo.",
        "answer_first": "Сначала ответьте на вопрос выше: «Да» или «Нет».",
        "thinking": "⏳ Думаю…",
        "continuing": "⏳ Продолжаю…",
        "listening": "🎤 Слушаю…",
        "voice_off": "🎤 Голосовые сейчас выключены — напишите вопрос текстом.",
        "voice_long": "🎤 Слишком длинное сообщение — до {sec} секунд, пожалуйста.",
        "voice_unclear": "🎤 Не расслышал. Попробуйте ещё раз или напишите текстом.",
        "parsing": "⏳ Разбираю выписку и категоризирую магазины…",
        "parse_failed": "❌ Не получилось разобрать: {err}\nНужна PDF-выписка Kaspi Gold.",
        "send_pdf": "Пришлите выписку в формате PDF.",
        "reset_done": "🗑 Выписка и метки удалены. Пришлите новую PDF или /demo.",
        "stopped": ("⏹ <b>Бот остановлен</b>\n\n"
                    "• Выписка и метки — удалены\n"
                    "• Ваше имя, username и язык — стёрты из базы бота\n"
                    "• История вопросов — забыта\n"
                    "• Незавершённые действия — отменены\n\n"
                    "Нажмите /start, чтобы начать заново.\n\n"
                    "<i>Сами сообщения в чате бот стереть не может — очистите историю в Telegram: "
                    "⋮ → «Очистить историю».</i>"),
        "is_stopped": "⏹ Бот остановлен. Нажмите /start, чтобы начать заново.",
        "private_only": "🔒 Я работаю только в личных сообщениях: @{bot}",
        "closed": "🔒 Это закрытый бот. {group}Ваш Telegram ID: <code>{uid}</code>",
        "closed_group": "Доступ есть у участников группы бота — вступите в неё.\n",
        "groupid_group": "ID этой группы", "groupid_private": "ID этого чата (= ваш Telegram ID)",
        "no_spending": "В выписке нет расходов — рисовать нечего.",
        "export_summary": "📥 <b>Итог</b>: траты по категориям и месяцам, всего и поступления",
        "export_ops": ("📥 <b>Все операции</b>: дата, сумма, получатель, категория, метка\n\n"
                       "<i>Открывается в Excel, Numbers и Google Таблицах. "
                       "Имена в файле настоящие — не пересылайте его посторонним.</i>"),
        "app_off": "📊 Дашборд не настроен: владельцу бота нужно указать WEBAPP_URL в .env.",
        "app_open": "📊 Траты, графики и все операции — в одном окне:",
        "list_stale": "Список устарел — откройте /tags заново.",
        "back_to_list": "⬅️ Все метки и категории",
        "yes": "✅ Да", "no": "❌ Нет", "confirmed": "✅ Подтверждено", "cancelled": "❌ Отменено",
        "btn_stopped": "Бот остановлен — нажмите /start", "btn_no_access": "Нет доступа",
        "error": "⚠️ Ошибка: {err}. Попробуйте ещё раз.",
        "no_answer": "😕 Не получилось ответить.",
        "no_tools": "без инструментов",
        "how": "🔧 {tools} · ИИ: {n}×",
        "confirm": "🏷 Поставить метку <b>«{tag}»</b> на {n} операц.?\n\n<pre>{table}</pre>\nИтого: <b>{total}</b>",
        "lang_kk": "қазақша", "lang_ru": "русский", "lang_en": "English",
        "check_ok": "✅ сходится с итогами в шапке", "check_bad": "⚠️ не сходится с шапкой",
        "tip_full": "<i>«Какие у меня подписки?»</i>",
        "tip_partial": "🔮 <b>Прогноз до конца месяца</b> — месяц ещё идёт, посчитаю, сколько останется",
        "loaded": ("📄 <b>Выписка загружена</b> ({language})\nПериод: {start} … {end}\n"
                   "Операций: {n} · {check}\n\nРасходы: <b>{spent}</b>\nПоступления: <b>{income}</b>\n"
                   "Больше всего: {top}\n\nСпрашивайте! Например: {tip}"),
        "tags_line": "🏷 Ваши метки: <b>{n}</b> · потрачено {spent}",
        "tags_none": "🏷 Своих меток пока нет — попросите, например: <i>«Поставь метку «Учёба» на покупки в Меломан»</i>",
        "groups": ("<b>📂 Метки и категории</b>\n\n{tags}\n📂 Категорий: <b>{n}</b> · потрачено {spent}\n\n"
                   "Нажмите, чтобы увидеть все операции 👇"),
        "spent": "потрачено <b>{x}</b>", "received": "получено <b>{x}</b>",
        "ops_count": "{n} операц.", "page": "Страница {p} из {pages}",
        "chart_title": "Траты за {month}", "upto": " (по {day}-е)",
        "chart_months": "Траты по месяцам, ₸", "chart_top": "Больше всего — {cat}: {sum}",
        "chart_vs": "С прошлым месяцем: {sign}{diff} ({sign}{pct}%)",
        "csv_ops": ["Дата", "Сумма, ₸", "Тип", "Получатель / отправитель", "Категория", "Метка", "В обработке"],
        "csv_cat": "Категория", "csv_total": "Итого", "csv_total_spent": "Итого потрачено",
        "csv_income": "Поступления", "csv_yes": "да",
    },
}


def tr(lang: str, key: str, **values) -> str:
    text = T.get(lang, T["en"]).get(key, T["en"][key])
    return text.format(**values) if values else text


def upto(lang: str, day: int) -> str:
    """« (по 14-е)» / « (through the 14th)» — для незаконченного месяца."""
    suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return tr(lang, "upto", day=day, suffix=suffix)

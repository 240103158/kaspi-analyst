// Дашборд трат. Данные приходят с сервера бота (POST /api/data) только с подписью Telegram (initData).
// Весь текст из данных выводится через textContent — никакого innerHTML с данными.
"use strict";

const tg = window.Telegram && window.Telegram.WebApp;
const $ = (id) => document.getElementById(id);

// Язык: английский по умолчанию; если человек выбрал русский в /language, сервер пришлёт "ru" вместе с данными
let LANG = "en";

const I18N = {
  en: {
    months: ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    monthsIn: ["January", "February", "March", "April", "May", "June", "July", "August", "September",
               "October", "November", "December"],
    loading: "Loading…", byCategory: "By category", byMonth: "By month", myTags: "My tags",
    operations: "Transactions", clearFilter: "Clear filter", search: "Search: shop, person, amount",
    openViaBot: ["Open it from the bot", "This page only works inside Telegram: the «📊 Open» button in the chat with the bot."],
    botDown: ["The bot is unavailable", "The computer running the bot seems to be off. Try again later."],
    expired: ["Session expired", "Close this window and open it again from the chat with the bot."],
    forbidden: ["No access", "This is a private bot. Send /start to the bot and it will tell you what to do."],
    noStatement: ["No statement yet", "Send the bot a Kaspi Gold PDF statement or tap /demo, then open this again."],
    error: ["Error", (s) => "The server replied " + s + ". Please try again."],
    foot: (a, b) => "Statement for " + a + " – " + b + ". For a new statement, send the PDF to the bot.",
    allPeriod: "All time", spentAll: "Spent over the whole period",
    spentIn: (m, part) => "Spent in " + m + part, upto: (d) => " (through the " + d + ordinal(d) + ")",
    income: (x) => "Income " + x, vs: (m) => " vs " + m,
    other: "Everything else", noSpending: "No spending", ongoing: " · ongoing",
    opsN: (n) => n + (n === 1 ? " transaction" : " transactions"), countN: (n) => n + " total",
    pending: " · pending", nothing: "Nothing found", more: (n) => "Show more (" + n + ")",
    day: (d, m) => m + " " + d,
  },
  ru: {
    months: ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"],
    monthsIn: ["январе", "феврале", "марте", "апреле", "мае", "июне", "июле", "августе", "сентябре",
               "октябре", "ноябре", "декабре"],
    loading: "Загружаю…", byCategory: "По категориям", byMonth: "По месяцам", myTags: "Мои метки",
    operations: "Операции", clearFilter: "Сбросить фильтр", search: "Поиск: магазин, человек, сумма",
    openViaBot: ["Откройте через бота", "Эта страница работает только внутри Telegram — кнопка «📊 Открыть» в чате с ботом."],
    botDown: ["Бот недоступен", "Похоже, компьютер с ботом выключен. Попробуйте позже."],
    expired: ["Сессия устарела", "Закройте окно и откройте его снова из чата с ботом."],
    forbidden: ["Нет доступа", "Это закрытый бот. Напишите боту /start — он подскажет, что делать."],
    noStatement: ["Выписки пока нет", "Пришлите боту PDF-выписку Kaspi Gold или нажмите /demo — и откройте снова."],
    error: ["Ошибка", (s) => "Сервер ответил " + s + ". Попробуйте ещё раз."],
    foot: (a, b) => "Выписка за " + a + " — " + b + ". Новая выписка — отправьте PDF боту.",
    allPeriod: "Весь период", spentAll: "Потрачено за весь период",
    spentIn: (m, part) => "Потрачено в " + m + part, upto: (d) => " (по " + d + "-е)",
    income: (x) => "Поступления " + x, vs: (m) => " к " + m,
    other: "Остальное", noSpending: "Расходов нет", ongoing: " · идёт",
    opsN: (n) => n + " операц.", countN: (n) => n + " шт.",
    pending: " · в обработке", nothing: "Ничего не найдено", more: (n) => "Показать ещё (" + n + ")",
    day: (d, m) => d + " " + m,
  },
};
let t = I18N[LANG];
function ordinal(d) { return d % 100 >= 10 && d % 100 <= 20 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[d % 10] || "th"); }
let MONTHS = t.months;
let MONTHS_IN = t.monthsIn;
const TOP = 7;               // категорий в списке; остальные — «Остальное»
const PAGE = 40;             // операций до «Показать ещё»

function applyStaticText() {  // тексты из index.html — на языке пользователя
  document.documentElement.lang = LANG;
  document.querySelectorAll("[data-i18n]").forEach((n) => { n.textContent = t[n.dataset.i18n]; });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((n) => { n.placeholder = t[n.dataset.i18nPlaceholder]; });
  document.querySelectorAll("[data-i18n-label]").forEach((n) => { n.setAttribute("aria-label", t[n.dataset.i18nLabel]); });
  document.title = LANG === "ru" ? "Мои траты" : "My spending";
}

let nf = new Intl.NumberFormat(LANG === "ru" ? "ru-RU" : "en-US", { maximumFractionDigits: 0 });

function setLang(lang) {      // язык, выбранный в боте командой /language, важнее языка Telegram
  if (!I18N[lang] || lang === LANG) return;
  LANG = lang; t = I18N[lang]; MONTHS = t.months; MONTHS_IN = t.monthsIn;
  nf = new Intl.NumberFormat(LANG === "ru" ? "ru-RU" : "en-US", { maximumFractionDigits: 0 });
  applyStaticText();
}
const money = (x) => nf.format(Math.round(x)) + " ₸";
const short = (x) => (x >= 10000 ? nf.format(Math.round(x / 1000)) + "k" : nf.format(Math.round(x)));
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const haptic = () => tg && tg.HapticFeedback && tg.HapticFeedback.selectionChanged();

let D = null;                // данные с сервера
const S = { month: null, cat: null, tag: null, q: "", limit: PAGE };

// ---------------------------------------------------------------- загрузка

function initData() {
  if (tg && tg.initData) return tg.initData;
  // Telegram передаёт ту же строку и в адресе страницы (#tgWebAppData=…) — на случай старых клиентов
  return new URLSearchParams(location.hash.slice(1)).get("tgWebAppData") || "";
}

function showState(title, text) {
  const s = $("state");
  s.replaceChildren(el("b", null, title), el("span", null, text || ""));
  s.hidden = false;
  $("dash").hidden = true;
}

async function load() {
  if (tg) { tg.ready(); tg.expand(); }
  applyStaticText();
  const auth = initData();
  if (!auth) return showState(...t.openViaBot);
  let r;
  try {
    r = await fetch("api/data", { method: "POST", headers: { Authorization: "tma " + auth } });
  } catch (e) {
    return showState(...t.botDown);
  }
  if (r.status === 401) return showState(...t.expired);
  if (r.status === 403 || r.status === 404) {
    try { setLang((await r.clone().json()).lang); } catch (e) { /* без языка — как в Telegram */ }
  }
  if (r.status === 403) return showState(...t.forbidden);
  if (r.status === 404) return showState(...t.noStatement);
  if (!r.ok) return showState(t.error[0], t.error[1](r.status));
  D = await r.json();
  setLang(D.lang);
  prepare();
  $("state").hidden = true;
  $("dash").hidden = false;
  render();
}

function prepare() {
  D.months = [...new Set(D.tx.map((t) => t.date.slice(0, 7)))].sort();
  const end = new Date(D.period[1] + "T00:00:00");
  const next = new Date(end); next.setDate(end.getDate() + 1);
  D.partialMonth = next.getDate() !== 1 ? D.period[1].slice(0, 7) : null;    // месяц выписки ещё идёт
  D.endDay = end.getDate();
  D.multiYear = new Set(D.months.map((m) => m.slice(0, 4))).size > 1;
  S.month = D.months[D.months.length - 1] || "all";
}

const monthLabel = (m) => MONTHS[+m.slice(5) - 1] + (D.multiYear ? " " + m.slice(2, 4) : "");
const spentIn = (m) => -D.tx.filter((t) => t.amount < 0 && (m === "all" || t.date.startsWith(m)))
                            .reduce((s, t) => s + t.amount, 0);
const inMonth = (t) => S.month === "all" || t.date.startsWith(S.month);

// ---------------------------------------------------------------- отрисовка

function render() {
  renderMonths();
  renderHero();
  renderCats();
  renderMonthBars();
  renderTags();
  renderOps();
  $("foot").textContent = t.foot(D.period[0].split("-").reverse().join("."), D.period[1].split("-").reverse().join("."));
}

function selectMonth(m) {
  S.month = m; S.cat = null; S.limit = PAGE;
  haptic();
  render();
}

function renderMonths() {
  const box = $("months");
  box.replaceChildren();
  for (const m of [...D.months, "all"]) {
    const b = el("button", "chip", m === "all" ? t.allPeriod : monthLabel(m));
    b.type = "button";
    b.setAttribute("aria-pressed", String(S.month === m));
    b.onclick = () => selectMonth(m);
    box.append(b);
  }
  const active = box.querySelector('[aria-pressed="true"]');
  if (active) active.scrollIntoView({ inline: "center", block: "nearest" });
}

function renderHero() {
  const m = S.month;
  const spent = spentIn(m);
  const got = D.tx.filter((t) => t.amount > 0 && (m === "all" || t.date.startsWith(m))).reduce((s, t) => s + t.amount, 0);
  if (m === "all") {
    $("heroLabel").textContent = t.spentAll;
  } else {
    const part = m === D.partialMonth ? t.upto(D.endDay) : "";
    $("heroLabel").textContent = t.spentIn(MONTHS_IN[+m.slice(5) - 1], part);
  }
  $("heroValue").textContent = money(spent);

  const sub = $("heroSub");
  sub.replaceChildren();
  if (got) sub.append(el("span", null, t.income(money(got))));
  const i = D.months.indexOf(m);
  if (i > 0 && m !== D.partialMonth) {                   // незаконченный месяц сравнивать нечестно
    const prev = spentIn(D.months[i - 1]);
    if (prev > 0) {
      const pct = Math.round(((spent - prev) / prev) * 100);
      if (got) sub.append(el("span", null, " · "));
      sub.append(el("span", pct >= 0 ? "up" : "down", (pct >= 0 ? "+" : "−") + Math.abs(pct) + "%"),
                 el("span", null, t.vs(MONTHS[+D.months[i - 1].slice(5) - 1])));
    }
  }
}

function renderCats() {
  const sums = new Map();
  for (const t of D.tx) if (t.amount < 0 && inMonth(t)) sums.set(t.category, (sums.get(t.category) || 0) - t.amount);
  let cats = [...sums].sort((a, b) => b[1] - a[1]);
  if (cats.length > TOP) {
    const rest = cats.slice(TOP - 1).reduce((s, c) => s + c[1], 0);
    cats = [...cats.slice(0, TOP - 1), [t.other, rest, true]];
  }
  const max = Math.max(...cats.map((c) => c[1]), 1);
  const box = $("cats");
  box.replaceChildren();
  if (!cats.length) { box.append(el("div", "empty", t.noSpending)); return; }
  for (const [name, sum, other] of cats) {
    const b = el("button", "hbar" + (other ? " other" : ""));
    b.type = "button";
    b.append(el("span", "name", name), el("span", "val", money(sum)));
    const track = el("span", "track"), fill = el("span", "fill");
    fill.style.width = (sum / max) * 100 + "%";
    track.append(fill);
    b.append(track);
    if (other) {
      b.disabled = true;
    } else {
      b.setAttribute("aria-pressed", String(S.cat === name));
      if (S.cat && S.cat !== name) b.classList.add("dim");
      b.onclick = () => { S.cat = S.cat === name ? null : name; S.tag = null; S.limit = PAGE; haptic(); renderCats(); renderOps(); };
    }
    box.append(b);
  }
}

function renderMonthBars() {
  const months = D.months.slice(-6);
  const vals = months.map(spentIn);
  const max = Math.max(...vals, 1);
  const box = $("monthBars");
  box.replaceChildren();
  months.forEach((m, i) => {
    const b = el("button", "vbar" + (m === D.partialMonth ? " partial" : ""));
    b.type = "button";
    b.setAttribute("aria-pressed", String(S.month === "all" || S.month === m));
    b.setAttribute("aria-label", monthLabel(m) + ": " + money(vals[i]));
    const col = el("span", "col");
    col.style.height = Math.max(Math.round((vals[i] / max) * 110), 2) + "px";
    const plot = el("span", "plot");
    plot.append(el("span", "v", short(vals[i])), col);
    b.append(plot, el("span", "m", monthLabel(m) + (m === D.partialMonth ? t.ongoing : "")));
    b.onclick = () => selectMonth(m);
    box.append(b);
  });
}

function renderTags() {
  const sums = new Map();
  for (const t of D.tx) if (t.tag) {
    const s = sums.get(t.tag) || { n: 0, sum: 0 };
    s.n += 1; s.sum += t.amount;
    sums.set(t.tag, s);
  }
  $("tagsCard").hidden = sums.size === 0;
  const box = $("tags");
  box.replaceChildren();
  for (const [tag, s] of [...sums].sort((a, b) => a[1].sum - b[1].sum)) {
    const b = el("button", "row");
    b.type = "button";
    const left = el("span");
    left.append(el("span", null, "🏷 " + tag), el("span", "hint", "  " + t.opsN(s.n)));
    b.append(left, el("span", "amt", money(Math.abs(s.sum))));
    b.onclick = () => {
      S.tag = S.tag === tag ? null : tag; S.cat = null; S.month = "all"; S.limit = PAGE; haptic(); render();
      $("ops").scrollIntoView({ behavior: "smooth", block: "start" });
    };
    box.append(b);
  }
}

function filteredOps() {
  const q = S.q.trim().toLowerCase();
  const qDigits = q.replace(/\s/g, "");
  return D.tx.filter((t) => {
    if (!inMonth(t)) return false;
    if (S.cat && !(t.category === S.cat && t.amount < 0)) return false;
    if (S.tag && t.tag !== S.tag) return false;
    if (!q) return true;
    return t.name.toLowerCase().includes(q) || t.category.toLowerCase().includes(q)
      || t.tag.toLowerCase().includes(q) || (/^\d+$/.test(qDigits) && String(Math.round(Math.abs(t.amount))).includes(qDigits));
  });
}

function renderOps() {
  const f = $("filter");
  const label = S.cat ? "📂 " + S.cat : S.tag ? "🏷 " + S.tag : "";
  f.hidden = !label;
  $("filterText").textContent = label;

  const ops = filteredOps();
  $("opsCount").textContent = t.countN(ops.length);
  const box = $("ops");
  box.replaceChildren();
  if (!ops.length) { box.append(el("div", "empty", t.nothing)); $("more").hidden = true; return; }
  let day = null;
  for (const op of ops.slice(0, S.limit)) {
    if (op.date !== day) {
      day = op.date;
      const [y, m, d] = day.split("-");
      box.append(el("div", "day", t.day(+d, MONTHS[+m - 1]) + (D.multiYear ? " " + y : "")));
    }
    const row = el("div", "op");
    const who = el("div", "who");
    const meta = el("div", "meta", op.category + (op.pending ? t.pending : ""));
    if (op.tag) meta.append(el("span", "tagpill", op.tag));
    who.append(el("div", "nm", op.name), meta);
    row.append(who, el("div", "amt" + (op.amount > 0 ? " in" : ""), (op.amount > 0 ? "+" : "−") + money(Math.abs(op.amount))));
    box.append(row);
  }
  const more = $("more");
  more.hidden = ops.length <= S.limit;
  more.textContent = t.more(ops.length - S.limit);
}

// ---------------------------------------------------------------- события

$("search").addEventListener("input", (e) => { S.q = e.target.value; S.limit = PAGE; renderOps(); });
$("filterClear").onclick = () => { S.cat = null; S.tag = null; S.limit = PAGE; haptic(); renderCats(); renderOps(); };
$("more").onclick = () => { S.limit += PAGE; renderOps(); };

load();

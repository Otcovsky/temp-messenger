"""Статистика сервера: только суммы за сутки.

Сервер считает, сколько прошло сообщений, звонков и файлов и сколько разных людей подключалось,
и раз в минуту прибавляет это к суммам текущих суток (по UTC) в таблице stats_daily. Ни ключей,
ни ящиков, ни адресов, ни времени отдельных событий в статистике нет: по ней нельзя узнать,
кто, кому и когда писал. Ключи людей, подключавшихся за сутки, лежат только в памяти, чтобы
не посчитать одного человека дважды, и забываются вместе с сутками.

«Человек» здесь — ключ доступа, то есть одна установка мессенджера (браузер или приложение).

Просмотр на сервере:  TM_DB_PATH=../data/relay.sqlite3 .venv/bin/python -m app.stats [--days N]
С компьютера:         bash deploy/stats.sh [--days N]
"""

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from .store import Store

# Сколько суток хранится статистика
KEEP_DAYS = 400

# Что пришло в send, по пометке notify (её ставит клиент, см. push.KINDS):
# msg — сообщение, call — приглашение к звонку, other — квитанции, сигналы звонка, служебное.
_MESSAGE_KEYS = {True: "msg", "call": "call"}


def day_of(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


class Stats:
    """Счётчики в памяти; flush() дописывает их в базу."""

    def __init__(self, store: Store, clock: Callable[[], float] = time.time):
        self.store = store
        self.clock = clock
        self.counts: Counter[tuple[str, str]] = Counter()
        # Кто подключался за сутки: день -> ключи. Всё, кроме текущих суток, стирает flush().
        self.users: dict[str, set[str]] = {}
        self.users_app: dict[str, set[str]] = {}
        self.peak: dict[str, int] = {}
        self.online: Counter[str] = Counter()  # ключ -> открытых соединений

    def today(self) -> str:
        return day_of(self.clock())

    def add(self, key: str, n: int = 1) -> None:
        self.counts[(self.today(), key)] += n

    def connected(self, owner: str, app: bool) -> None:
        day = self.today()
        self.users.setdefault(day, set()).add(owner)
        if app:
            self.users_app.setdefault(day, set()).add(owner)
        self.online[owner] += 1
        self.peak[day] = max(self.peak.get(day, 0), self.online.total())

    def disconnected(self, owner: str) -> None:
        self.online[owner] -= 1
        if self.online[owner] <= 0:
            del self.online[owner]

    def message(self, kind: object, size: int) -> None:
        """Сообщение легло в очередь получателя."""
        self.add(_MESSAGE_KEYS.get(kind, "other") if isinstance(kind, (bool, str)) else "other")
        self.add("bytes", size)

    def push(self, status: int | None) -> None:
        """Ответ пуш-сервиса: HTTP-статус, 0 — не достучались, None — подписки нет."""
        if status is not None:
            self.add("push_ok" if 0 < status < 400 else "push_fail")

    def flush(self) -> None:
        today = self.today()
        self.peak[today] = max(self.peak.get(today, 0), self.online.total())
        add = [(day, key, n) for (day, key), n in self.counts.items()]
        peak = [(day, "users", len(s)) for day, s in self.users.items()]
        peak += [(day, "users_app", len(s)) for day, s in self.users_app.items()]
        peak += [(day, "peak_conns", n) for day, n in self.peak.items()]
        self.store.stats_write(add, peak, day_of(self.clock() - KEEP_DAYS * 86400))
        self.counts.clear()
        for d in (self.users, self.users_app, self.peak):
            for day in [day for day in d if day != today]:
                del d[day]
        now = {"ts": int(self.clock()), "conns": self.online.total(), "users": len(self.online)}
        self.store.meta_set("stats_now", json.dumps(now))


# --- просмотр ------------------------------------------------------------

# (заголовок, ключ, как показывать) — сначала основное, потом нагрузка и отказы
MAIN = [
    ("Люди", "users", "n"),
    ("Прил.", "users_app", "n"),
    ("Новые", "new_users", "n"),
    ("Пик", "peak_conns", "n"),
    ("Сообщ.", "msg", "n"),
    ("Звонки", "call", "n"),
    ("Служ.", "other", "n"),
    ("Шифр.", "bytes", "b"),
    ("Файлы", "files", "n"),
    ("Объём", "file_bytes", "b"),
]
LOAD = [
    ("Ящики+", "new_mailboxes", "n"),
    ("Пуш ок", "push_ok", "n"),
    ("Пуш ош", "push_fail", "n"),
    ("Квота", "refused_quota", "n"),
    ("Ящ.полн", "refused_queue_full", "n"),
    ("Сер.полн", "refused_server_full", "n"),
    ("Частота", "rate_limited", "n"),
    ("Кв.файл", "refused_file_quota", "n"),
]
# Эти не складываются по дням: один человек приходит каждый день
NOT_SUMMED = {"users", "users_app", "peak_conns"}


def fmt_n(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def fmt_b(n: int) -> str:
    for unit, size in (("ГБ", 1 << 30), ("МБ", 1 << 20), ("КБ", 1 << 10)):
        if n >= size:
            return f"{n / size:.1f} {unit}"
    return f"{n} Б"


def _cell(value: int | None, how: str) -> str:
    if value is None:
        return "—"
    return fmt_b(value) if how == "b" else fmt_n(value)


def table(title: str, cols, days: list[str], data: dict[str, dict[str, int]]) -> list[str]:
    header = ["Сутки"] + [c[0] for c in cols]
    rows = [[day] + [_cell(data.get(day, {}).get(key, 0), how) for _, key, how in cols] for day in days]
    total = ["Всего"] + [
        "—" if key in NOT_SUMMED else _cell(sum(data.get(d, {}).get(key, 0) for d in days), how)
        for _, key, how in cols
    ]
    widths = [max(len(r[i]) for r in [header, *rows, total]) for i in range(len(header))]

    def line(r: list[str]) -> str:
        return "  ".join(c.ljust(w) if i == 0 else c.rjust(w) for i, (c, w) in enumerate(zip(r, widths)))

    sep = "-" * len(line(header))
    return [title, line(header), sep, *map(line, rows), sep, line(total)]


def open_readonly(path: str) -> sqlite3.Connection:
    p = Path(path)
    if not p.is_file():
        raise SystemExit(f"нет базы {p} (путь задаёт TM_DB_PATH или --db)")
    return sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)


def report(db: sqlite3.Connection, days: int, now: float | None = None) -> str:
    now = time.time() if now is None else now
    day_list = [day_of(now - i * 86400) for i in range(days)]
    data: dict[str, dict[str, int]] = {}
    has_table = db.execute("SELECT 1 FROM sqlite_master WHERE name='stats_daily'").fetchone()
    if has_table:
        for day, key, value in db.execute(
            "SELECT day, key, value FROM stats_daily WHERE day >= ?", (day_list[-1],)
        ):
            data.setdefault(day, {})[key] = value

    def one(sql: str) -> tuple:
        return db.execute(sql).fetchone()

    out = [f"Статистика Temp Messenger, {time.strftime('%Y-%m-%d %H:%M', time.gmtime(now))} UTC", ""]
    row = one("SELECT value FROM meta WHERE key='stats_now'") if has_table else None
    if row:
        snap = json.loads(row[0])
        ago = max(0, int(now - snap["ts"]))
        out.append(f"Сейчас онлайн:     {fmt_n(snap['users'])} чел., {fmt_n(snap['conns'])} соединений ({ago} с назад)")
    else:
        out.append("Сейчас онлайн:     нет данных (сервер ещё не записал статистику)")
    owners, boxes = one("SELECT COUNT(DISTINCT owner), COUNT(*) FROM mailboxes")
    out.append(f"Живые профили:     {fmt_n(owners)} (у них {fmt_n(boxes)} ящиков)")
    msgs, size = one("SELECT COUNT(*), COALESCE(SUM(LENGTH(payload)), 0) FROM messages")
    out.append(f"Ждут получателя:   {fmt_n(msgs)} сообщений, {fmt_b(size)}")
    files, fsize = one("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM blobs WHERE complete=1")
    out.append(f"Файлы на диске:    {fmt_n(files)}, {fmt_b(fsize)}")
    web, app = one("SELECT COUNT(*) - SUM(endpoint LIKE 'fcm:%'), COALESCE(SUM(endpoint LIKE 'fcm:%'), 0) FROM push_subs")
    out.append(f"Подписки на пуши:  {fmt_n(web or 0)} в браузере, {fmt_n(app)} в приложении")
    out.append("")
    out += table("По суткам (UTC; текущие — с задержкой до минуты)", MAIN, day_list, data)
    out.append("")
    out += table("Нагрузка и отказы", LOAD, day_list, data)
    out += [
        "",
        "Люди — разные ключи доступа (установки мессенджера) за сутки, Прил. — из них из Android-приложения.",
        "Новые — завели первый ящик. Пик — наибольшее число соединений сразу. Ящики+ — новые ящики.",
        "Сообщ./Звонки/Служ. — доставки в очередь получателя (в группе — по одной на участника);",
        "Служ. — квитанции, сигналы звонков и прочее служебное. Шифр. — объём шифротекста.",
    ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    from .config import settings

    parser = argparse.ArgumentParser(prog="python -m app.stats", description="Статистика сервера по суткам")
    parser.add_argument("--days", type=int, default=14, help="сколько последних суток показать (14)")
    parser.add_argument("--db", default=settings.db_path, help="база (по умолчанию TM_DB_PATH)")
    args = parser.parse_args(argv)
    db = open_readonly(args.db)
    try:
        print(report(db, max(1, args.days)))
    finally:
        db.close()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()

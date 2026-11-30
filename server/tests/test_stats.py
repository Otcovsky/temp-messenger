import calendar
import contextlib
import sqlite3

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.stats import Stats, main, open_readonly, report
from app.store import Store

from test_relay import connect, mailbox

DAY1 = calendar.timegm((2026, 11, 30, 12, 0, 0))
DAY2 = DAY1 + 86400


def rows(path) -> dict[tuple[str, str], int]:
    db = sqlite3.connect(path)
    try:
        return {(d, k): v for d, k, v in db.execute("SELECT day, key, value FROM stats_daily")}
    finally:
        db.close()


def test_users_counted_once_per_day_and_sums_add_up(tmp_path):
    path = str(tmp_path / "s.sqlite3")
    store = Store(path)
    now = [DAY1]
    stats = Stats(store, clock=lambda: now[0])

    stats.connected("alice", app=False)
    stats.connected("alice", app=False)  # вторая вкладка — тот же человек
    stats.connected("bob", app=True)
    stats.message(True, 100)
    stats.message("call", 10)
    stats.message(None, 5)
    stats.message("call-end", 5)
    stats.push(201)
    stats.push(0)
    stats.push(None)  # подписки нет — не считается
    stats.flush()
    stats.disconnected("alice")
    stats.message(True, 50)
    stats.flush()

    r = rows(path)
    d = "2026-11-30"
    assert r[(d, "users")] == 2
    assert r[(d, "users_app")] == 1
    assert r[(d, "peak_conns")] == 3
    assert r[(d, "msg")] == 2
    assert r[(d, "call")] == 1
    assert r[(d, "other")] == 2
    assert r[(d, "bytes")] == 170
    assert r[(d, "push_ok")] == 1
    assert r[(d, "push_fail")] == 1

    # Новые сутки: люди считаются заново, вчерашние ключи забыты
    now[0] = DAY2
    stats.connected("alice", app=False)
    stats.flush()
    r = rows(path)
    assert r[("2026-12-01", "users")] == 1
    assert r[(d, "users")] == 2
    assert set(stats.users) == {"2026-12-01"}
    # Онлайн к началу суток (alice×2, bob) попадает в пик новых суток
    assert r[("2026-12-01", "peak_conns")] == 3
    store.close()


def test_no_keys_or_mailboxes_in_stats(tmp_path):
    path = str(tmp_path / "s.sqlite3")
    store = Store(path)
    stats = Stats(store, clock=lambda: DAY1)
    stats.connected("secret-owner-key", app=False)
    stats.flush()
    db = sqlite3.connect(path)
    dump = "\n".join(db.iterdump())
    db.close()
    stats_part = [line for line in dump.splitlines() if "stats" in line]
    assert stats_part and not any("secret-owner-key" in line for line in stats_part)
    store.close()


def test_old_days_are_deleted(tmp_path):
    path = str(tmp_path / "s.sqlite3")
    store = Store(path)
    now = [DAY1 - 500 * 86400]
    stats = Stats(store, clock=lambda: now[0])
    stats.add("msg")
    stats.flush()
    now[0] = DAY1
    stats.add("msg")
    stats.flush()
    assert {d for d, _ in rows(path)} == {"2026-11-30"}
    store.close()


def test_relay_counts_messages_users_files(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    cfg = Settings(db_path=path, blob_dir=str(tmp_path / "blobs"))
    app = create_app(cfg)
    with TestClient(app) as client:
        with contextlib.ExitStack() as stack:
            client.stack = stack
            alice, _ = connect(client)
            bob, _ = connect(client)
            mb = mailbox()
            bob.send_json({"t": "register", "mailbox": mb})
            assert bob.receive_json()["t"] == "registered"
            mb2 = mailbox()
            bob.send_json({"t": "register", "mailbox": mb2})
            assert bob.receive_json()["t"] == "registered"
            alice.send_json({"t": "send", "id": "msg-00000001", "to": [mb], "payload": "abcd", "notify": True})
            assert bob.receive_json()["t"] == "msg"
            assert alice.receive_json()["t"] == "sent"
            alice.send_json({"t": "send", "id": "msg-00000002", "to": [mb], "payload": "ab"})
            assert bob.receive_json()["t"] == "msg"
            assert alice.receive_json()["t"] == "sent"
            alice.send_json({"t": "send", "id": "msg-00000003", "to": [mailbox()], "payload": "ab"})
            assert alice.receive_json()["failed"][0]["reason"] == "no_mailbox"
        # соединения закрыты, приложение остановится и допишет статистику
    r = {k: v for (_, k), v in rows(path).items()}
    assert r["users"] == 2
    assert r["new_users"] == 1  # второй ящик bob — не новый человек
    assert r["new_mailboxes"] == 2
    assert r["msg"] == 1 and r["other"] == 1
    assert r["bytes"] == 6
    assert "users_app" not in r

    db = open_readonly(path)
    text = report(db, 3)
    db.close()
    assert "Живые профили:     1 (у них 2 ящиков)" in text
    assert "Сейчас онлайн:     0 чел." in text


def test_cli_without_stats_table(tmp_path, capsys):
    # База от прежней версии сервера: таблицы статистики ещё нет — отчёт всё равно строится
    path = tmp_path / "old.sqlite3"
    store = Store(str(path))
    store.db.execute("DROP TABLE stats_daily")
    store.close()
    main(["--db", str(path), "--days", "2"])
    out = capsys.readouterr().out
    assert "нет данных" in out
    assert "По суткам" in out

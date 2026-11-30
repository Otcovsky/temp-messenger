# Выкладка на сервер

Рабочий сервер: `https://chat.tempmessenger.tech` (Ubuntu 24.04, пользователь `ubuntu`). Ретранслятор
слушает `127.0.0.1:8100`, nginx отдаёт статику клиента и проксирует `/ws`. Для своего сервера замените
домен в `nginx-site.conf` и `temp-messenger.service`, а путь `/home/ubuntu` — на домашний каталог своего пользователя.

## Разовая настройка (нужен sudo)

1. **DNS:** A-запись `chat.<ваш домен>` → внешний IP сервера.
2. **Сервис без входа в систему** (пользовательский systemd должен работать постоянно):
   ```bash
   sudo loginctl enable-linger $USER
   ```
   nginx должен читать клиент из домашнего каталога: `chmod 711 ~`.
3. **nginx и сертификат** (после того как DNS-запись заработала):
   ```bash
   sudo cp ~/temp-messenger/deploy/nginx-site.conf /etc/nginx/sites-available/chat.tempmessenger.tech
   sudo ln -s /etc/nginx/sites-available/chat.tempmessenger.tech /etc/nginx/sites-enabled/
   sudo nginx -t && sudo systemctl reload nginx
   sudo certbot --nginx -d chat.tempmessenger.tech
   ```

## Обычная выкладка (без sudo)

Из корня репозитория на машине разработчика:

```bash
bash deploy/deploy.sh                          # сервер по умолчанию — SSH-алиас oracle-comments
DEPLOY_HOST=user@host bash deploy/deploy.sh    # другой сервер
```

Скрипт собирает клиент, копирует его и сервер по SSH в `~/temp-messenger`, обновляет зависимости и
перезапускает `systemctl --user restart temp-messenger`. Юнит при этом перезаписывается, поэтому
настройки конкретного сервера (например, `TM_PUSH_SUBJECT`) удобнее держать в drop-in
`~/.config/systemd/user/temp-messenger.service.d/*.conf`.

Полезное на сервере:

```bash
systemctl --user status temp-messenger
journalctl --user -u temp-messenger -f
```

Данные ретранслятора: `~/temp-messenger/data/relay.sqlite3` (только зашифрованная очередь) и
`~/temp-messenger/data/blobs/` (зашифрованные файлы, стираются после скачивания или через 7 дней).

## Статистика

```bash
bash deploy/stats.sh               # последние 14 суток; с машины разработчика по SSH
bash deploy/stats.sh --days 60
```

В Windows без Git Bash (из cmd или PowerShell): `deploy\stats.cmd` или `deploy\stats.cmd --days 60`.

Или прямо на сервере: `cd ~/temp-messenger/server && TM_DB_PATH=../data/relay.sqlite3 .venv/bin/python -m app.stats`.
Показывает, сколько за сутки (UTC) было людей (разных ключей доступа), новых, сколько прошло
сообщений, звонков и файлов, пуши и отказы по квотам, плюс что лежит на сервере сейчас.

В базе хранятся только суммы за сутки (таблица `stats_daily`, 400 дней): ни ключей, ни ящиков,
ни адресов, ни времени отдельных событий. Ключи тех, кто подключался за сутки, сервер держит
в памяти, чтобы не посчитать человека дважды, и забывает с концом суток. Текущие сутки
дописываются раз в минуту (`TM_STATS_FLUSH_SEC`) и при остановке сервера.

## Файлы: разовая правка nginx (нужен sudo)

`deploy.sh` не трогает живой конфиг nginx (его правил certbot). Для файлов в нём нужно две правки,
обе уже есть в `deploy/nginx-site.conf`:

1. В `Content-Security-Policy` к `img-src` добавить `blob:` — иначе картинки в чате не покажутся.
2. Добавить `location /blob/` рядом с `location = /health` — иначе сервер отвечает на загрузку 405,
   а на файл больше 1 МБ — 413.

Обе делает скрипт (копия конфига — в `/root`, при ошибке `nginx -t` конфиг возвращается):

```bash
sudo bash ~/temp-messenger/deploy/nginx-add-blobs.sh
```

## Ограничения на один IP: `/etc/nginx/conf.d/tm-limits.conf` (нужен sudo)

Этого файла нет в репозитории: зоны создаются на сервере, а в сайте (`limit_conn`, `limit_req`)
на них ссылаются. На chat.tempmessenger.tech сейчас:

| что | где | порог |
|---|---|---|
| одновременных соединений с IP | весь сайт, `limit_conn tm_conn` | **20** |
| запросов страниц | весь сайт, зона `tm_page` | 20/с, всплеск 100 |
| новых WebSocket | `location = /ws`, зона `tm_ws` | 2/с, всплеск 30 |
| запросов файлов | `location /blob/`, зона `tm_blob` | 5/с, всплеск 50 |

Сверх порога — 429. Человеку нужно 1–3 WebSocket (вкладки, телефон) и пара загрузок, так что 20
соединений хватает с запасом даже за мобильным NAT. До 2026-11-18 было 100 — тогда, чтобы занять
все места на сервере, хватало ~40 адресов, теперь нужно ~1000.

Квоты на место (очередь сообщений, файлы) считает сам ретранслятор (`server/app/quota.py`),
и ему нужен адрес клиента. Разовая правка — nginx передаёт его в `X-Forwarded-For`
(uvicorn верит этому заголовку только от 127.0.0.1):

```bash
sudo bash ~/temp-messenger/deploy/nginx-client-ip.sh /etc/nginx/sites-available/chat.tempmessenger.tech
```

Без неё все приходят как 127.0.0.1, и квоты на IP молча не действуют (делить одну на всех нельзя).

## Больше 760 человек онлайн: разовая правка nginx.conf (нужен sudo)

По умолчанию в `/etc/nginx/nginx.conf` стоит `worker_connections 768`. Каждое WebSocket-соединение
занимает в nginx два (клиент + ретранслятор), поэтому на двух ядрах сервер держит только ~760 человек
онлайн, остальные получают 500 (проверено нагрузочным тестом, `loadtest/README.md`). Поднять:

```bash
sudo cp -p /etc/nginx/nginx.conf /root/nginx.conf.bak-$(date +%Y%m%d)
sudo sed -i -e 's/^\tworker_connections 768;/\tworker_connections 4096;/' \
  -e 's|^pid /run/nginx.pid;|pid /run/nginx.pid;\nworker_rlimit_nofile 8192;|' /etc/nginx/nginx.conf
sudo nginx -t && sudo systemctl reload nginx
```

Так потолок ~4000 человек. На chat.tempmessenger.tech с 2026-11-18 стоит `worker_connections 20480`
и `worker_rlimit_nofile 65536` — потолок ~20 000: занять все места с 20 соединений на IP можно
только с ~1000 адресов. Память это позволяет (~85 КБ на человека в ретрансляторе, ~1,7 ГБ на 20 000).
Выше 20 000 упрётся в локальные порты: nginx ходит к ретранслятору на 127.0.0.1, а
`ip_local_port_range` по умолчанию даёт ~28 000 портов.

Ретранслятору лимит открытых файлов поднимает сам юнит (`LimitNOFILE=65536` в `temp-messenger.service`).

## Звонки: разовая настройка (нужен sudo)

Звонку нужны две вещи, которых `deploy.sh` сделать не может:

1. **Микрофон.** В живом конфиге nginx стоит `Permissions-Policy: microphone=()` — браузер не даст
   сайту микрофон, и звонок закончится словами «Нет доступа к микрофону».
2. **TURN-сервер (coturn).** Через него идёт звук, когда телефоны не могут соединиться напрямую
   (мобильный интернет) или не должны видеть IP-адреса друг друга. Без него звонки работают
   только между устройствами в одной локальной сети.

Обе делает скрипт (повторный запуск безопасен):

```bash
sudo bash ~/temp-messenger/deploy/calls-setup.sh
```

Он правит nginx, ставит coturn с конфигом `/etc/turnserver.conf`, записывает адреса и общий секрет
в `~/temp-messenger/data/relay.env` и перезапускает ретранслятор.

После этого снаружи должен быть открыт порт **3478, UDP и TCP** — вход на TURN-сервер: в облаке это
правило файрвола (в Oracle Cloud — и iptables на машине, и security list в консоли), дома — проброс
на роутере. Этого достаточно: каждый телефон общается с сервером только через 3478, а потоки двух
собеседников встречаются уже внутри него.

Диапазон 49160–49200 UDP (порты, на которых coturn держит потоки) открывать не обязательно. Он
нужен лишь для короткого пути, когда один собеседник соединяется напрямую, а второй — через сервер;
без него такой звонок просто пойдёт через сервер с обеих сторон.

Проверка: `systemctl status coturn`, журнал — `journalctl -u coturn -f` (в нём видны IP-адреса
звонящих; когда всё заработает, журнал coturn стоит выключить строкой `no-stdout-log` и `log-file=/dev/null`).

Внешний IP записан в `/etc/turnserver.conf` (`external-ip`). Если провайдер его сменит, запустите
скрипт ещё раз.

## Сайт-визитка на tempmessenger.tech

Статическая страница на трёх языках (папка `site/`): русская — `/` (`site/index.html`), английская —
`/en` без слэша (`site/en/index.html`; старый адрес `/en/` навсегда перенаправляет на `/en`), украинская — `/uk`
(`site/uk/index.html`, так же `/uk/` → `/uk`). Разметка и стили у них одинаковые, тексты правятся во всех трёх файлах.
Страницы ссылаются друг на друга (`hreflang`, переключатель языка в шапке и подвале), все есть в `sitemap.xml`.
Раньше корневой домен просто перенаправлял на `chat.`.

Обычная выкладка (без sudo) — собирает `site/dist` и копирует в `~/temp-messenger-site`:

```bash
TM_APK=путь/к/app-release.apk bash deploy/deploy-site.sh   # без TM_APK — свежая сборка клиента
```

`site/build.sh` сам подставляет на страницу версию, размер и SHA-256 сертификата подписи APK
(через `aapt2` и `apksigner` из Android SDK) и дату в `sitemap.xml`. APK на сервере всегда лежит
как `/download/temp-messenger.apk`, рядом — `/download/version.json` (`versionCode`, `versionName`,
`minVersionCode`): по нему Android-приложение предлагает обновиться. Если сервер изменился так, что
старые приложения с ним не работают, выкладывайте сайт с `TM_APK_MIN_CODE=<versionCode>`: приложения
старше этой версии покажут плашку «Нужно обновить» без кнопки «Позже». Чтобы nginx не кешировал
`version.json` час, на живом сервере стоит вписать блок `location = /download/version.json` из
`nginx-landing.conf` (без него проверка тоже работает, только с задержкой до часа). Картинка для соцсетей `site/og.png` рисуется из `site/og-card.html`
(команда — в самом файле).

Аналитика Google есть только на этом сайте (в чате её нет): поток GA4 `G-MEF7YTPJ5K` (подключён напрямую через gtag),
он задан в `site/build.sh` по умолчанию. Другой ID — `TM_GA_ID=GTM-...` или `G-...`, без аналитики —
`TM_GA_ID=` (пусто). В страницу добавляются `/ga.js` (dataLayer, событие `file_download` при скачивании
APK) и загрузчик Google. С контейнером `GTM-...` настройки сбора задаются в самом контейнере в tagmanager.google.com.
CSP в `nginx-landing.conf` разрешает адреса Google; на живом сервере эту строку правят вручную
(certbot дописал в файл свои строки, копировать конфиг целиком нельзя).

Разовая настройка (нужен sudo), после того как A-записи `@` и `www` указывают на сервер:

```bash
sudo cp /etc/nginx/sites-available/tempmessenger.tech /root/tempmessenger.tech.bak-$(date +%Y%m%d)
sudo cp ~/temp-messenger/deploy/nginx-landing.conf /etc/nginx/sites-available/tempmessenger.tech
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d tempmessenger.tech -d www.tempmessenger.tech
```

Английской и украинской версиям нужны блоки `location = /en`, `location = /uk` (отдают страницу) и `location = /en/`,
`location = /uk/` (301 на адрес без слэша) из `nginx-landing.conf`: без них nginx отдаёт на `/en` и `/uk` ошибку 404. На живом сервере их вписывают в
`/etc/nginx/sites-available/tempmessenger.tech` вручную (рядом с `location = /download/...`), затем
`sudo nginx -t && sudo systemctl reload nginx`.

Когда приложение появится в магазинах, кнопку APK в `site/index.html`, `site/en/index.html` и `site/uk/index.html`
(блок `#download` и подвал) заменить ссылками на магазины.

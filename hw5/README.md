# DocVault — домашнее задание №5

DocVault принимает PDF через REST API, хранит оригиналы в MinIO и запускает конвертацию в TXT по webhook. Оригиналы и тексты лежат в префиксах владельцев. Ссылка на скачивание оригинала действует один час. API также формирует CSV с метаданными объектов бакета.

## Запуск

Понадобится Docker с Compose. Команды выполняются из этого каталога (`hw5`).

```sh
docker compose up -d --build minio minio-cold worker api
docker compose run --rm helper reset
docker compose run --rm --entrypoint python3 helper /app/setup.py
```

`helper reset` очищает четыре каталога `drive1`–`drive4`. Используйте его для нового учебного стенда. `setup.py` включает версионирование, создаёт три версии `contract.pdf` и delete marker, загружает файл на 50 МиБ десятью частями, настраивает доступ к `public/`, lifecycle и проверяет подписку на событие. Сервис `minio-cold` служит отдельным хранилищем для объектов уровня `COLD`.

| Компонент | Адрес |
| --- | --- |
| REST API | `http://localhost:8000` |
| MinIO S3 | `http://localhost:9000` |
| Консоль MinIO | `http://localhost:9001` |
| Webhook воркера | `http://worker:8090` внутри сети Compose |

Учётные данные учебной консоли — `minioadmin` / `minioadmin`.

## Проверка и результаты

[Отчёт с изображениями всех сценариев](REPORT.md).

```sh
docker compose run --rm helper erasure
docker compose run --rm --entrypoint python3 helper /app/check_lab.py
```

`helper erasure` имитирует потерю третьего учебного диска. В [выводе проверки EC](results/00-erasure.png) виден `MATCH` с одинаковыми непустыми MD5 до и после очистки `drive3`. После перезапуска MinIO файл был доступен. Скрипт `check_lab.py` сначала восстанавливает учебный `contract.pdf` через проверку версии, затем запускает остальные сценарии. [Полный вывод](results/all.txt) — **PASS=36 FAIL=0 SKIP=0**.

| Сценарий | Проверенный результат |
| --- | --- |
| [Инфраструктура](results/01-infrastructure.png) | Бакет доступен, четыре диска примонтированы |
| [Структура](results/02-structure.png) | У оригинала есть имя, владелец, MIME-тип и теги |
| [Версионирование](results/03-versioning.png) | Несколько версий, восстановление по удалению delete marker |
| [Multipart](results/04-multipart.png) | 10 частей |
| [Доступ](results/05-access.png) | Публичный файл возвращает 200, приватный — 403, ссылка подписана на 3600 с |
| [Lifecycle](results/06-lifecycle.png) | Старые версии удаляются через 7 дней, тексты переходят в COLD через 1 день |
| [События](results/07-events.png) | После загрузки PDF воркер создаёт TXT |
| [Отказоустойчивость](results/08-resilience.png) | Файл читается после потери диска. [Полный вывод EC](results/00-erasure.txt) |
| [Analytics и S3 Select](results/09-analytics.png) | CSV создаётся, строки читаются через S3 Select, группировка выполняется в Python |
| [REST API](results/10-api.png) | Загрузка, список, подписанная ссылка, отказ для чужого ключа и перестроение отчёта |

PNG в `results/` отображают фактический вывод команд. Там же находятся исходные текстовые логи.

### Особенности штатной проверки

Команда из задания — `docker compose run --rm helper check all`. Штатный `check.py` ищет в SDK поле `Transition`, а результат приходит в массиве `Transitions`. Кроме того, оба запроса с `GROUP BY` получают от версии MinIO из задания `ParseSelectFailure` на слове `GROUP`. [Вывод штатной проверки этих двух сценариев](results/original-check.txt).

`check_lab.py` проверяет фактическое правило перехода в COLD, сохраняет вывод попыток `GROUP BY`, получает строки через S3 Select и считает количество файлов по владельцам и сумму байтов по типам в Python. В таблице условий PDF указаны параметры двух lifecycle-правил, хотя в тексте упоминается три. Применены оба правила, для которых заданы параметры.

## REST API

Каждый запрос требует `X-API-Key` формата `[A-Za-z0-9_-]+`. Ключ используется как имя владельца и часть префикса S3. Подписанная ссылка возвращается только владельцу.

```sh
curl -H 'X-API-Key: user-12345' http://localhost:8000/api/v1/documents

curl -H 'X-API-Key: user-12345' \
  -F 'file=@contract.pdf;type=application/pdf' \
  http://localhost:8000/api/v1/documents

curl -H 'X-API-Key: user-12345' \
  http://localhost:8000/api/v1/documents/DOC_ID/url

curl -X POST -H 'X-API-Key: user-12345' \
  http://localhost:8000/api/v1/analytics/rebuild

docker compose exec worker mc event list local/docvault
```

В примере загрузки подставьте путь к локальному PDF. В запросе ссылки подставьте `doc_id` из ответа загрузки. CSV записывается в `analytics/YYYY-MM-DD/audit_report.csv`, дата берётся в UTC.

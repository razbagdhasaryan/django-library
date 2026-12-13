# Folio 6.0 RC — обновление, запуск и проверка

Это версия-кандидат, построенная непосредственно на исходном архиве Folio 5.0. Существующие страницы, дизайн, данные, бронирования, права и финансовый учёт сохранены. Не используйте с реальными читателями до прохождения полного интеграционного прогона.

## Что изменилось

- `core/models.py` стал совместимым фасадом. Модели перенесены в `catalogue_models.py`, `circulation_models.py`, `reader_models.py`, `finance_models.py`, `support_models.py`; `model_common.py` содержит общие валидаторы. Модели остаются в приложении `core`, исторические миграции 0001–0015 не переписаны. Новая миграция 0016 добавляет индексы только в PostgreSQL.
- Django REST Framework, OpenAPI, Swagger UI и ReDoc с локальными статическими ресурсами (не CDN). API реализует каталог, поиск, собственные выдачи, резервирование, отмену/продление, очередь, список сохранённых книг и рекомендации. Управление сотрудниками, импорт и финансы остаются в существующем staff UI/Admin.
- PostgreSQL: GIN/pg_trgm для прежнего поиска по названию/автору и GIN full-text по названию, автору и описанию. SQLite использует прежнюю Unicode-совместимую фильтрацию; новый полнотекстовый режим на SQLite ищет подстроки. Измерение PostgreSQL EXPLAIN ANALYZE требуется отдельно.
- ML: TF-IDF, косинусное сходство, TruncatedSVD (латентная семантика), небольшой словарь тематических соответствий EN/RU/HY. Рекомендации основаны на сохранённых и фактически выданных книгах текущего читателя; уже знакомые книги исключены. При отсутствии подходящих результатов предлагаются популярные книги. Внешний AI API не нужен.
- Staff Analytics: суммарные показатели каталога, доступности, выдач, просрочек и резервов; ежедневные выдачи, топ книг и состояние экземпляров. Периоды 7/30/90 дней. Доступ только сотрудникам с `core.view_loan` и `core.view_bookcopy`.
- Опциональные Redis (метаданные модели и DRF throttling) и Sentry с ограниченной передачей данных. Без Redis используется локальный кэш процесса. При недоступности настроенного Redis API может стать недоступен: это не скрытая отмена лимитов.
- Защита: session authentication + CSRF, фильтрация личных объектов по владельцу, ограничения запросов, проверка production-секрета, HTTPS и Allowed Hosts, запрет демонстрационного seed в реальной библиотеке. Проверки зависимостей и Bandit в отдельном CI workflow.
- В CI добавлены отчёт о branch coverage, генерация OpenAPI, Locust HTTP smoke test. Отдельное безопасное публичное демо подготовлено в `compose.demo.yaml`.

## Запуск на Windows

1. Распакуйте архив в новую папку. Не заменяйте рабочую версию, пока не сделан бэкап БД и media.
2. Установите Python 3.12 или 3.13. Дважды нажмите `start_windows.cmd` в папке с `manage.py`.
3. Скрипт создаст виртуальное окружение, установит зависимости, применит миграции и создаст локальные demo-аккаунты; их пароли выводятся при первом запуске. Откройте http://127.0.0.1:8000/.

Вручную (PowerShell из папки проекта):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_demo
.\.venv\Scripts\python.exe manage.py demo_accounts --with-activity
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

Не используйте `seed_demo` на реальной БД. Для обновления существующей библиотеки сделайте резервную копию, сначала примените миграцию к копии БД, выполните проверки, затем переключите приложение. `DEMO_MODE=False` запрещает демонстрационный seed.

Linux/macOS: `python3 -m venv .venv`, `source .venv/bin/activate`, далее те же команды с `python`. Docker Desktop: `docker compose up --build`, затем `docker compose exec web python manage.py demo_accounts --with-activity`. Redis запускается как приватный сервис локальной Compose-сети, порты наружу не опубликованы.

## Куда зайти

| Путь | Назначение |
|---|---|
| `/` | существующий интерфейс Folio |
| `/discover/smart/` | поиск по смыслу или полному тексту |
| `/account/recommendations/` | личные рекомендации после входа |
| `/desk/analytics/` | статистика сотрудников |
| `/api/v1/docs/` | Swagger UI |
| `/api/v1/redoc/` | ReDoc |
| `/api/v1/schema/` | OpenAPI |
| `/api/v1/books/` | GET, пагинация и фильтры `q`, `genre`, `language`, `available` |
| `/api/v1/books/{id}/` | GET каталожной карточки |
| `/api/v1/search/?q=astronomy&mode=semantic` | GET; `mode=fulltext` для полного текста |
| `/api/v1/books/{id}/reserve/` | POST: `first_name`, `last_name`, `phone` |
| `/api/v1/books/{id}/queue/` | POST с теми же полями, DELETE выхода из очереди |
| `/api/v1/books/{id}/saved/` | PUT сохранить, DELETE удалить |
| `/api/v1/me/loans/` и `/api/v1/me/loans/{id}/` | GET собственных выдач и резервов |
| `/api/v1/me/loans/{id}/cancel/` | POST отменить собственный резерв |
| `/api/v1/me/loans/{id}/renew/` | POST продлить собственную выдачу по прежним правилам |
| `/api/v1/me/queue/` | GET собственной очереди |
| `/api/v1/me/saved/` | GET собственных сохранённых книг |
| `/api/v1/me/recommendations/` | GET личных рекомендаций |

Для приватных запросов войдите на `/login/` в браузере. Для POST/PUT/DELETE используется session cookie и CSRF-токен в заголовке `X-CSRFToken`. API не вводит отдельные пароли или JWT; токены долгосрочного доступа и внешние OAuth-интеграции не входят в данный релиз. Сервер не выдаёт персональные данные других читателей, токены квитанций или штрихкоды экземпляров из публичного API.

## Публичное портфолио и реальная библиотека — разные режимы

**Публичное портфолио:** на собственном VPS с Docker Compose и доменом скопируйте `.env.demo.example` в `.env.demo`. Подставьте настоящий домен и отдельный сильный секрет (`python -c "import secrets; print(secrets.token_urlsafe(64))"`). Направьте DNS A/AAAA на VPS; откройте 80/443. Запустите:

```bash
docker compose --env-file .env.demo -f compose.demo.yaml up --build -d
docker compose --env-file .env.demo -f compose.demo.yaml ps
```

Caddy настроен на HTTPS. Демо использует **отдельный новый volume**, синтетический каталог, `DEMO_MODE=True`, `PUBLIC_DEMO_READ_ONLY=True`; вход, регистрация, staff/admin, резервы, внешняя почта и внешний поиск отключены. Язык интерфейса можно менять. Для демонстрации бронирований и админки используйте локальную версию. Не подключайте volume/БД настоящей библиотеки к демо. Публичный URL не создавался и HTTPS в этой среде не проверялся.

**Настоящая библиотека:** используйте существующие `compose.production.yaml`, `.env.production.example`, `docs/DEPLOYMENT.md`. Для миграции PostgreSQL 0016 может понадобиться право `CREATE EXTENSION pg_trgm`; если у пользователя приложения его нет, заранее попросите DBA выполнить `CREATE EXTENSION IF NOT EXISTS pg_trgm;` в нужной БД. Миграция создаёт индексы обычным `CREATE INDEX`, поэтому планируйте окно обслуживания для крупных каталогов. Сначала тестируйте с копией данных. После миграции выполните `check_production`, `check_scheduler`, `audit_circulation`. Установите реальные DNS, TLS, SMTP, секреты, политику бэкапов и мониторинг. Redis в production задаётся через `REDIS_URL` (приватный защищённый сервис, отдельная БД кэша); Sentry включается через `SENTRY_DSN`. Не размещайте Redis на публичном порту. Не отключайте HTTPS и CSRF. Полный security review необходим до работы с реальными персональными данными.

## Проверки

```bash
python -m pip install -r requirements-dev.txt
python manage.py check
python manage.py makemigrations --check --dry-run
python -m coverage run manage.py test --noinput
python -m coverage report
python -m coverage xml
python manage.py spectacular --file openapi.yaml --validate
python -m ruff check .
python -m pip_audit
python -m bandit -r core library -x core/migrations -ll -ii
python -m playwright install chromium
python scripts/browser_smoke.py
python scripts/browser_discovery.py
python scripts/browser_experience.py
python scripts/browser_design.py
```

Второй прогон выполните на тестовой PostgreSQL БД (`DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`). Он необходим для проверки конкурентных операций и индексов. Сохраните результаты в CI. Не считайте исторические отчёты Folio 5.0 результатами Folio 6.0.

Для HTTP-нагрузки в отдельной локальной среде запустите `runserver` с `DJANGO_DEBUG=True`, `FOLIO_DEV_API_ANON_RATE=6000/minute`, `DISCOVERY_ENABLED=False`. Во втором терминале:

```bash
python -m locust -f scripts/locustfile.py --headless --host http://127.0.0.1:8000 -u 20 -r 5 -t 30s --csv locust-results --exit-code-on-error 1
```

Сценарий только читает синтетический каталог и не проводит массовых регистраций или бронирований. Для production-нагрузки нужны отдельная staging-среда и согласованные лимиты; 30-секундный smoke не является подтверждением пропускной способности. Никогда не направляйте нагрузочный тест на чужие сайты.

Отдельная ML-проверка без Django:

```bash
python -m unittest core.test_smart_rank library.test_monitoring -v
python scripts/smart_benchmark.py --documents 2000 --workers 8 --queries 200
```

Модель по умолчанию индексирует не более 2 000 последних локальных книг (настраивается до 5 000), TTL 120 секунд; для больших каталогов используйте полнотекстовый поиск либо отдельный индексатор. Изменения метаданных могут появляться в модели с задержкой TTL. Семантика ограничена корпусом и словарём, не эквивалентна LLM или многоязычным нейросетевым эмбеддингам; точность рекомендаций на реальных читателях не оценивалась. Пользовательские данные не включаются в общую ML-модель и не передаются внешней AI-службе.

## Статус этой сборки

Пройдены 15 локальных тестов ML/очистки событий; отдельно выполнены статические проверки и синтетический ML benchmark. Результаты находятся в `verification-v6/`. Полный Django, PostgreSQL, Redis, Docker, HTTP нагрузка, Sentry, аудит внешней базы уязвимостей и браузерный прогон заблокированы в текущей среде (нет доступа к PyPI и нет установленных Django/Docker/PostgreSQL). Эти проверки настроены, но НЕ выполнены. Версия является RC, не сертифицированной production-сборкой. Выбран Django 5.2 LTS и диапазоны совместимых зависимостей вместо исходных фиксированных версий; их разрешение и полную регрессионную совместимость должен подтвердить следующий онлайн-прогон CI. Для новых UI-строк добавлены армянские переводы и собран MO; языковой браузерный прогон ещё требуется.

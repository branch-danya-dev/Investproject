# Investment App — Personal V1

Личный инвестиционный кабинет. Рабочее техническое имя до выбора названия. Цель первой версии — проверить на собственном счёте полезность инструментов учёта и автоматизации облигаций; коммерциализация не входит в текущий план.

**Текущий этап: M3 — Market Data Engine.** M1 и транспорт M2 приняты. Финансовая сверка полей БКС остаётся обязательной для M4–M6.

## Быстрый запуск

Нужны Docker Desktop (Windows/macOS) или Docker Engine с современным Docker Compose v2 (Linux), работающий Docker daemon и интернет для первой сборки. Не требуются установленные отдельно PostgreSQL, Node.js или Python.

В Windows PowerShell, из корня проекта:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
```

В Linux/macOS:

```sh
./start.sh
```

Скрипт один раз генерирует случайный пароль базы в `.env`, собирает образы, запускает PostgreSQL, выполняет миграции и поднимает backend и frontend. Откройте **http://127.0.0.1:8080** (порт можно изменить в `.env` до запуска). На экране должны появиться фактические статусы API, БД и схемы; финансовые данные счёта пока не сохраняются. Не удаляйте `.env` при существующем томе БД: пароль первоначальной инициализации PostgreSQL не меняется автоматически.

### Проверка и управление

```powershell
docker compose ps
docker compose logs --tail 100
docker compose logs migrate
Invoke-RestMethod http://127.0.0.1:8080/api/health/ready
```

Ожидаемый ответ readiness: `{"status":"ok","database":"ok","schema":"current"}`. Сервис `migrate` должен завершиться с кодом 0, а `db`, `backend`, `frontend` — быть healthy.

Дополнительный сквозной smoke-тест (нужен Python на хосте):

```sh
python scripts/smoke.py
```

Остановка с сохранением тома базы:

```sh
docker compose down
```

Не используйте `docker compose down -v`, если хотите сохранить данные. При занятом порте измените `APP_PORT` в `.env` и повторите запуск. Не публикуйте сервис в интернет: M1 доступен только на loopback и не содержит аутентификации. Другие процессы на этом компьютере могут обращаться к API.

## Архитектура

```text
Браузер 127.0.0.1:8080
        │
        ▼
Nginx: статические файлы React + прокси /api/
        │
        ▼
FastAPI (внутренняя сеть Compose)
        │
        ▼
PostgreSQL (том postgres_data)
        ▲
        │
Alembic migrate (однократный сервис до старта API)
```

| Каталог | Назначение |
|---|---|
| `backend/app` | Конфигурация, API, БД, журналирование |
| `backend/migrations` | Версионирование схемы |
| `backend/tests` | Проверки инфраструктуры |
| `frontend` | Минимальный экран состояния, React + TypeScript |
| `scripts` | Сквозная проверка запущенного приложения |
| `research` | Изолированный прототип M0, не используется приложением |
| `docs/dev-history` | Журнал разработки, решения и приёмка по этапам |
| `.github/workflows` | CI: backend, frontend, Docker smoke |

### API M1

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/api/health/live` | Процесс отвечает независимо от БД |
| GET | `/api/health/ready` | База доступна и текущая ревизия соответствует коду; иначе HTTP 503 |
| GET | `/api/info` | Версия, этап, окружение, торговля отключена |

## Тестирование без Docker

Python 3.13 и Node 22:

```sh
cd backend
python -m pip install -r requirements-dev.txt
python -m pytest
```

```sh
cd frontend
npm install
npm test
npm run build
```

В отдельных backend-тестах используется временная SQLite: это проверка приложения и механизма миграций, а не замена проверки PostgreSQL. До полной приёмки нужно запустить Compose и сквозной тест; CI также должен отработать на удалённом репозитории. Версии прямых зависимостей закреплены, но lock-файлы для транзитивных зависимостей пока не сформированы.

## Dev-history

- [Журнал и правила ведения](docs/dev-history/README.md)
- [M1 — Фундамент: решения, размышления, результаты](docs/dev-history/M1-project-foundation.md)
- [Отчёт о проверках M1](docs/dev-history/M1-test-report.txt)

## M2: локальная проверка БКС

Выпустите refresh-токен «Только для чтения» в веб-кабинете БКС. После запуска приложения выполните:

```powershell
docker compose exec backend python -m app.integrations.bcs.cli --days 30 --details
```

Введите токен в скрытом приглашении. Не передавайте его в аргументах, чатах или Git. Сравните позиции, денежные лимиты и сделки с кабинетом БКС. Без `--details` выводятся только статусы и количества. Сырые ответы не сохраняются. Read-only получение истории неторговых операций проверено на реальном счёте. Полнота истории и финансовые значения требуют локальной сверки. См. [M2 dev-history](docs/dev-history/M2-broker-connector.md). Торговые токены не используются.

## M3: рыночные данные

В браузере откройте http://127.0.0.1:8080 и проверьте карточку публичного инструмента. По умолчанию используется ОФЗ SU26238RMFS4 (TQOB), исключительно как тестовый пример.

```powershell
docker compose exec backend python -m app.integrations.moex.cli --secid SU26238RMFS4 --board TQOB --details
```

Добавьте `--bcs`, чтобы проверить котировку и стакан через read-only токен БКС. Без этого флага токен не требуется. Расписания проверяются отдельно по трём таблицам с ограниченной пагинацией. Все цены являются диагностическими; автоматическое исполнение отключено. См. [M3 dev-history](docs/dev-history/M3-market-data-engine.md).

### Если MOEX ISS недоступен

```powershell
docker compose exec backend python -m app.integrations.moex.cli --network-only
```

Сравните direct и environment. Последний проверяется при наличии переменных прокси/CA в контейнере либо если уже включён в конфигурации. Только если environment работает, а direct нет, установите в локальном `.env` `APP_MOEX_TRUST_ENV=true` и выполните `docker compose up -d --wait`. Это разрешает использовать уже настроенные переменные окружения исключительно для публичного MOEX ISS; БКС-клиент по-прежнему их игнорирует. TLS не отключается. Не передавайте токены и не публикуйте значения переменных прокси.

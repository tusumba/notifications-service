# notifications-service

Сервис **Notifications** системы Tusumba: push и email, настройки уведомлений, напоминания о мероприятиях.

**Ответственный:** Семён Иноков (задача #18893).

## Что делает

- подписывается на события других сервисов через RabbitMQ и создаёт уведомления;
- отправляет email (подтверждение покупки с билетом, приглашения, уведомления) через провайдера по SMTP или API;
- отправляет push на Android через FCM (Firebase Cloud Messaging);
- хранит токены устройств и настройки пользователя: включены ли push и email;
- фоновая задача рассылает напоминания о мероприятиях.

База данных `notifications_db`: `device_tokens`, `notification_settings`, `notifications`, `reminders`.

## API

Внешний: `GET` и `PUT /v1/me/notification-settings`, `POST /v1/me/devices`, `DELETE /v1/me/devices/{id}`.

Потребляет события: `FriendRequested`, `EventInvitationSent`, `EventPublished`, `EventUpdated`, `TicketPurchased`, `RegistrationChanged`, `ApplicationApproved`, `ComplaintResolved`.

Закрывает требование: #18119.

## Стек

Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic, PostgreSQL 16, RabbitMQ (FastStream), Firebase Cloud Messaging.

## Запуск

Описание появится после готовности шаблона сервиса (#18887) и стенда (#18905). Окружение целиком поднимается из репозитория `deploy`.

### SMTP и тестовые письма

Задайте переменные окружения или добавьте их в локальный `.env`:

| Переменная | Назначение |
| --- | --- |
| `SMTP_HOST` | Сервер SMTP |
| `SMTP_FROM_ADDRESS` | Адрес отправителя |
| `SMTP_SECURITY` | `starttls` по умолчанию, `tls` для TLS с начала соединения, `plain` для тестового приёмника без аутентификации |
| `SMTP_PORT` | Порт сервера. По умолчанию 587, 465 и 25 соответственно |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | Пара учётных данных. Храните пароль в `.env` окружения |
| `SMTP_TIMEOUT` | Таймаут операций в секундах, по умолчанию 10 |

Подставьте адрес тестового получателя. В Compose ту же команду можно выполнить
через `docker compose exec notifications python -m app.send_test_email`:

```sh
uv run --locked python -m app.send_test_email user@example.test invitation \
  00000000-0000-4000-8000-000000000001 --event-title 'Турнир' --role editor
uv run --locked python -m app.send_test_email user@example.test decision \
  00000000-0000-4000-8000-000000000002 --application-type club_page \
  --decision rejected --moderator-comment 'Уточните расписание секции'
```

Для приглашения доступен `--invitation-url`, для решения — `--application-title`.
Причина отказа обязательна. Команда возвращает код 1 при ошибке конфигурации или SMTP.
Журнал содержит тип ошибки без ответа провайдера, адреса получателя и содержимого письма.

Для вызова из обработчика события используйте `team_invitation` или
`application_decision` из `app.email_templates` и передайте получателя и результат
шаблона в `app.smtp.send_email`. Обработчик определяет адрес получателя и применяет
его настройки уведомлений.

### Тестовый push на Android

Используйте `DATABASE_URL` базы Notifications и учётные данные сервиса для Firebase
из того же проекта, что и Android-приложение. Для локального запуска можно указать
путь к файлу учётных данных в `GOOGLE_APPLICATION_CREDENTIALS`.
На устройстве разрешите уведомления и зарегистрируйте токен через `POST /v1/me/devices`.
Укажите UUID пользователя, для которого зарегистрирован токен:

```sh
uv run --locked python -m app.send_test_push <user_id>
```

Команда учитывает `push_enabled` пользователя и выводит количество сообщений, принятых FCM.
Для проверки доставки убедитесь, что уведомление появилось на устройстве.

### Уведомления из RabbitMQ

При заданном `RABBITMQ_URL` сервис читает `TeamInvitationSent`, `ApplicationApproved`
и `ApplicationRejected` из `tusumba.events`. Сообщение записывается в очередь PostgreSQL
по ID из обёртки события. Повторная доставка того же сообщения не создаёт уведомление.

Приглашение по UUID пользователя отправляется через push, приглашение по адресу — через SMTP.
Решение по заявке отправляется автору через push. В событиях Moderation есть UUID автора,
а для отправки ему письма нужен адрес из Identity. Перед push проверяется `push_enabled`.
Для приглашения по email в событии нет UUID аккаунта и его настроек.

Письма ждут в очереди до настройки SMTP, а push — пока сервис не сможет загрузить учётные
данные Firebase и определить проект. После настройки перезапустите Notifications.
После подтверждения провайдера запись получает статус
`sent`, при ошибке доставки — `failed`, а при отключённом push или отсутствии действующих
устройств — `skipped`.

По `FriendRequested` и `EventInvitationSent` push отправляется только адресату, с учётом
его настройки `push_enabled`. Приглашение на мероприятие содержит `event_id` для перехода
на его страницу в Android.

По `EventPublished` push о новом мероприятии ставится в очередь пользователям с Android-токеном
и включённым push. Перед отправкой сервис снова проверяет настройку.

`RegistrationChanged` и `TicketPurchased` планируют одно напоминание на пользователя и
мероприятие накануне в 18:00 по Новосибирску. Снятие записи отменяет напоминание, если нет
купленного билета. `EventUpdated` переносит напоминания при изменении даты. Перед отправкой
сервис проверяет текущую дату и статус через `GET /internal/events/{id}`. Напоминания
перестают отправляться с начала дня мероприятия, поскольку Events передаёт только дату.
Оба вида push передают `event_id` для перехода к мероприятию.

В Compose используется адрес `http://events:8000`. При отдельном запуске укажите `EVENTS_URL`
и передайте `SERVICE_TOKEN` для внутренних запросов к Events.

### Письмо о покупке с билетами

`TicketPurchased` ставит в очередь одно письмо на покупку (`purchase_id`). Повтор сообщения
или публикация той же покупки с новым ID события письмо не дублирует. В письме есть сумма,
номер покупки и отдельный PNG с QR-кодом для каждого билета. При `email_enabled=false`
письмо пропускается. Напоминание о мероприятии обрабатывается отдельно.

Для отправки нужны `SMTP_*`, `SERVICE_TOKEN` и внутренние API Identity и Ticketing.
Адреса `IDENTITY_URL` и `TICKETING_URL` по умолчанию указывают на `http://identity:8000`
и `http://ticketing:8000`. Перед SMTP сервис запрашивает адрес покупателя через
`GET /internal/users/{id}/email`, а коды оплаченных билетов через
`GET /internal/purchases/{id}/ticket-codes?user_id=...`. Адрес и коды в очередь не записываются.
При временной ошибке внутреннего API запрос повторяется через минуту. Если SMTP вернул
ошибку при отправке, письмо отмечается как `failed`.

Проверка с PostgreSQL, RabbitMQ и тестовым SMTP:

```sh
uv run --locked pytest -q tests/test_purchase_email.py
```

## Документация

- [OpenAPI v1](docs/openapi.yaml) - API раздела «Уведомления» архитектуры.
- [Модель данных](docs/data-model.md) - таблицы настроек, токенов устройств и уведомлений.

Wiki проекта: https://ai.nsu.ru/projects/tusumba/wiki/Архитектура. Контракт API: OpenAPI v1 (#18893). Задачи ведутся в Redmine: https://ai.nsu.ru/projects/tusumba. Issues и Wiki GitHub выключены.

## Правила работы

Ветки, коммиты, pull request и code review описаны в [CONTRIBUTING.md](https://github.com/tusumba/.github/blob/main/CONTRIBUTING.md). Коротко:

- ветка называется `feature/<номер задачи Redmine>-<пара слов>`, например `feature/18901-login`;
- номер задачи указывается в каждом коммите и в названии PR;
- в `main` изменения попадают только через PR с одним одобрением и зелёным CI, прямой push и force push запрещены.

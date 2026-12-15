# Модель данных Notifications

Задача: [#18893 - OpenAPI v1 и модель данных: Notifications](https://ai.nsu.ru/issues/18893).
Источник: [архитектура Tusumba](https://ai.nsu.ru/projects/tusumba/wiki/Архитектура),
раздел «Notifications (notifications_db)» и [ER-диаграмма](https://ai.nsu.ru/attachments/download/6818/er-notifications-db.png).

## notification_settings

Настройки получения push и email.

| Поле | Тип | Ключ |
|---|---|---|
| user_id | uuid | PK |
| push_enabled | boolean | |
| email_enabled | boolean | |

## device_tokens

Токены FCM устройств Android.

| Поле | Тип | Ключ |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | |
| platform | enum (android) | |
| token | text | UNIQUE |

## notifications

История и очередь уведомлений.

| Поле | Тип | Ключ |
|---|---|---|
| id | uuid | PK, идентификатор сообщения из обёртки брокера |
| user_id | uuid | `NULL` для приглашения по email |
| type | text | Тип события |
| payload | jsonb | Содержимое уведомления и адрес для приглашения по email |
| status | queued, sent, failed, skipped | `skipped` для отключённого push или отсутствия действующих устройств |
| created_at | timestamptz | |
| expires_at | timestamptz | Срок актуальности push о публикации, `NULL` для остальных уведомлений |

## reminders

Одно напоминание на пару `user_id` и `event_id`. `remind_at` хранит срок отправки.
Состояние записи, отметка времени её последнего изменения и наличие билета определяют,
должно ли напоминание оставаться запланированным. `handled_at` отмечает завершённую
обработку, `sent_at` — приём push провайдером.
`retry_at` и `retry_count` определяют следующий повтор при временном сбое, а
`retry_device_ids` содержит устройства, для которых ещё нужно отправить push.

`processed_events` хранит ID сообщений, уже обработанных при публикации мероприятий
или планировании напоминаний.

## Внешние связи

`device_tokens.user_id`, `notification_settings.user_id` и `notifications.user_id`
ссылаются на `identity_db.users.id` по идентификатору, без внешнего ключа.

## API

| Запрос | Назначение | Доступ |
|---|---|---|
| GET /v1/me/notification-settings | Настройки push и email | Пользователь |
| PUT /v1/me/notification-settings | Сохранение настроек push и email | Пользователь |
| POST /v1/me/devices | Регистрация токена устройства | Пользователь |
| DELETE /v1/me/devices/{id} | Удаление токена устройства | Владелец токена |

## Коды ошибок

Формат ошибки: `{"error": {"code": "...", "message": "..."}}`, для `validation_error` дополнительно `details`.

| HTTP | code | Когда |
|---|---|---|
| 401 | not_authenticated | Нет заголовка Authorization (tusumba-common) |
| 401 | token_expired | Срок действия access-токена истёк (tusumba-common) |
| 401 | invalid_token | Токен недействителен или не access (tusumba-common) |
| 404 | device_not_found | Токена устройства нет или он принадлежит другому пользователю |
| 422 | validation_error | Тело запроса не прошло проверку |

## Поведение по требованию #18119

Источник: [Получение и настройка уведомлений](https://ai.nsu.ru/issues/18119).

- Пользователь авторизован.
- При отключённых уведомлениях система не отправляет push.
- Если уведомления не разрешены на устройстве, система предлагает включить разрешение.
- При изменении настроек система сохраняет новые настройки.
- По уже прошедшему мероприятию система не отправляет напоминание.
- Открытие уведомления переводит пользователя к мероприятию, билету или записи.

Сообщения из требования:

- «Уведомления отключены.»
- «Разрешите уведомления на устройстве.»
- «Не удалось обновить настройки уведомлений. Попробуйте позже.»

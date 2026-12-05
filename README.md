# Платёжный агент поддержки — хакатон ЮKassa MCP

Telegram-агент поддержки для магазина на ЮKassa. Сам разбирается с вопросами покупателей об оплате
(«я оплатил, где заказ?», «не прошла оплата», «списали дважды»), находит платёж через MCP ЮKassa,
выдаёт новую ссылку на оплату и готовит возврат на подтверждение менеджеру.

Трек 2 «Интегратор». Команда LAC.

> README будет дополняться по ходу хакатона. Полный план — в [BRIEF.md](BRIEF.md).

## Быстрый старт

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env   # заполнить секреты
.\.venv\Scripts\python.exe -m scripts.list_mcp_tools   # проверить подключение к MCP
```

## Подключение другого магазина

Только `.env` (секреты) + `config.yaml` (название, тон, порог эскалации, политика возвратов, `return_url`).
Код не правится.

## Инструменты MCP ЮKassa

Получены из реального `tools/list` (полные схемы — [docs/mcp_tools.json](docs/mcp_tools.json)),
сервер `https://mcp.yookassa.ru`, транспорт Streamable HTTP, `Authorization: Bearer <MCP-токен>`.

| Инструмент MCP | Аргументы | Как используем |
|---|---|---|
| `create_payment` | `amount{value,currency}`, `description` | новая ссылка на оплату (`confirmation_url`) |
| `get_payment` | `id` | статус, сумма, причина отмены; опрос оплаты |
| `get_payments` | `created_at_gte/lte`, `status`, `payment_method`, `limit`, `next_cursor` | список платежей |
| `get_refunds` / `get_refund` | `payment_id` / `id` | в тестовом магазине токен получает `forbidden` |
| `create_invoice` / `get_invoice` | — | счета, в проекте не используются |

### Что выяснилось при подключении и как это учтено

- **MCP не сохраняет `metadata`.** Связь «платёж → клиент → заказ» хранит наш реестр
  (`payment_links` в SQLite) и подмешивает её в ответ MCP. Клиент видит только свои платежи.
- **Нет `Idempotence-Key` в `create_payment`.** Дубли отсекает код: по заказу, где ссылка
  выдана меньше 10 минут назад, возвращается та же ссылка.
- **Возвраты.** Создать возврат через MCP нельзя, а просмотр возвратов MCP-токену запрещён.
  Возврат и проверка возвратов идут через REST API (`shopId` + секретный ключ),
  и только по кнопке менеджера.
- **Вебхуков нет.** Статус новой оплаты бот опрашивает через `get_payment`.

# Contributing

Репозиторий: [svergio/Telegram-agent-bot](https://github.com/svergio/Telegram-agent-bot).

## Ветки

- `main` — стабильная линия
- `test` — интеграция перед релизом; PR по возможности сюда

Редакции `paywall` / `personal` — через `BOT_EDITION` в одном checkout (см. [docs/editions.md](docs/editions.md)).

## Как помочь

1. Issue с воспроизведением или Discussion.
2. Fork → ветка → PR в `test` (или `main` по согласованию).
3. Тесты: `PYTHONPATH=. pytest tests/ …` в обоих `BOT_EDITION=paywall` и `personal`, где затронута изоляция.

Meaningful вклад: код, доки, тесты, ревью, полезные баг-репорты с хоста.

## Paywall-хосты

Если крутишь **paywall**-инстанс:

- участвуй в развитии (merged вклад);
- **делись проблемами** с продакшена (Issues / Discussions), не копи проблемы молча;
- добавь себя в [docs/users.md](docs/users.md) через PR.

Ребренд UI: `PRODUCT_NAME` / `PRODUCT_SHORT_NAME` в `.env` ([docs/brand.md](docs/brand.md)).

## Лицензия

Код — [LICENSE](LICENSE) (MIT). Политика paywall-хостов и брендинга — [docs/license.md](docs/license.md), [docs/brand.md](docs/brand.md); они не заменяют MIT.

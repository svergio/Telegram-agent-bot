# Брендинг и paywall-хосты

## Своё имя через конфиг

Форк и self-host **могут** задать имя бота и брендинг сами — в том числе в **paywall**-редакции:

```env
BOT_EDITION=paywall
PRODUCT_NAME=My Cool Agent
PRODUCT_SHORT_NAME=MyCool
```

- `PRODUCT_NAME` — полное имя в Telegram (приветствия, identity промпта, mode intro, placeholders).
- `PRODUCT_SHORT_NAME` — короткое для web-nav, title, тарифов/SKU (`VIP` / `MAX`). Если не задано — первое слово `PRODUCT_NAME`.

Дефолт upstream: `Adamat Agent` / `Adamat`. Это не запрет чужого ребренда, а дефолт автора.

## Paywall → участвуешь и делишься проблемами

Если крутишь **paywall** (`BOT_EDITION=paywall` / коммерческие квоты и магазин):

1. обязан **участвовать в развитии** upstream ([svergio/Telegram-agent-bot](https://github.com/svergio/Telegram-agent-bot)): merged вклад (код, доки, тесты, ревью) по согласованию с автором;
2. обязан **делиться проблемами**: Issues / Discussions / PR с багами и регрессиями с хоста;
3. обязан быть в списке [users.md](users.md) (тег хоста).

Personal / без paywall — ребренд через конфиг без этих обязательств (код по [LICENSE](../LICENSE)).

«Просто форкнул paywall и поднял» без вклада и без репортов — не по политике проекта.

## Список хостов

См. [users.md](users.md). Как контрибьютить — [CONTRIBUTING.md](../CONTRIBUTING.md). Лицензия кода — [license.md](license.md).

## Контакт

GitHub Issues / Discussions или `LEGAL_CONTACT` в деплое автора.

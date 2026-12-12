# Редакции: paywall и personal

Одно git-дерево (`main` / `test`). Два рантайм-артефакта через `BOT_EDITION` (Docker build-arg `EDITION`).

Веток `paywall-*` / `personal-*` **нет**. Handlers, harness и tools общие; биллинг и квоты — за политикой доступа.

## Переключение

| Env | Эффект |
|---|---|
| `BOT_EDITION=paywall` | Коммерческая сборка: квоты, ToS, админка shop/partners |
| `BOT_EDITION=personal` | Безлимит; вкладка Partners выкл.; paywall-модули не должны импортироваться |
| `PAYWALL_ENABLED=0` | Совместимость: как personal, если `BOT_EDITION` не задан |

Docker / compose:

```bash
EDITION=paywall docker compose -f docker/docker-compose.yml up -d --build
EDITION=personal docker compose -f docker/docker-compose.yml up -d --build
```

Образы: [release.md](./release.md).

## AccessPolicy

```text
handlers / tools / web
        │
        ▼
 domain/access.py  →  get_access_policy()
        │
   ┌────┴────┐
   ▼         ▼
UnlimitedPolicy   QuotaPolicy
(personal)        (paywall)
```

| | `UnlimitedPolicy` | `QuotaPolicy` |
|---|---|---|
| Модуль | [`infrastructure/policy_personal.py`](../infrastructure/policy_personal.py) | [`infrastructure/policy_paywall.py`](../infrastructure/policy_paywall.py) |
| Квоты | всегда разрешено | `check_quota` / `consume_quota` |
| Магазин / upsell / рефералы | заглушки / выкл. | `domain.shop`, `domain.upsell` |
| Админ `/partners` | не регистрируется (404) | регистрируется |
| Навигация | `show_partners_nav=false` | `show_partners_nav=true` |

Фабрика: [`domain/access.py`](../domain/access.py) — personal грузит только `UnlimitedPolicy`; paywall **лениво** импортирует `QuotaPolicy` (и shop/upsell).

`usage_tracker` остаётся в ядре обеих редакций (нейтральный учёт). Харнес про биллинг не знает.

## Import guard (personal)

Эти модули падают при импорте, если `BOT_EDITION=personal` (кроме `ALLOW_PAYWALL_IMPORT_IN_PERSONAL=1` для юнит-тестов):

- `domain.shop`
- `domain.shop_catalog`
- `domain.upsell`
- `infrastructure.policy_paywall`

CI гоняет матрицу (`paywall` \| `personal`). Изоляцию проверяет [`tests/test_edition_isolation.py`](../tests/test_edition_isolation.py) в чистом subprocess (без `ALLOW_*`).

## Диалог «Сбросить»

Для активного режима очищает:

1. Историю сессии (файл / Redis / `session_turns`)
2. Chat RAG memory + планы агента
3. **Весь user workspace** на хосте + best-effort mirror в sandbox (`scripts/`, `downloads/`, `state.json`, …)
4. Все `media_blobs` этого пользователя

Лента сообщений в Telegram **не** удаляется. См. [PRIVACY.md](../PRIVACY.md).

## Чеклист оператора

| Цель | Выставить |
|---|---|
| Коммерческий бот | `BOT_EDITION=paywall`, `PAYWALL_ENABLED=1`, ToS URL / `LEGAL_CONTACT` |
| Личный / семейный | `BOT_EDITION=personal` (пейволл выкл.) |
| Локальный pytest обеих редакций | `BOT_EDITION=paywall` или `personal`, как в CI-матрице |

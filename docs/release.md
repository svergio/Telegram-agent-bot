# Релизы и пакеты GHCR

## Ветки

| Ветка | Роль |
|---|---|
| `test` | Интеграция / staging, фиксы |
| `main` | Источник релиза, теги `v*` |

Редакции — **не** отдельные git-ветки. Одно дерево, два артефакта через `BOT_EDITION` / Docker `EDITION`. Политика: [editions.md](./editions.md).

## Редакции

| `BOT_EDITION` / тег образа | По умолчанию |
|---|---|
| `paywall` → `paywall-<ver>`, `paywall-latest` | QuotaPolicy: квоты, рефералы, shop/partners, ToS |
| `personal` → `personal-<ver>`, `personal-latest` | UnlimitedPolicy: `PAYWALL_ENABLED=0`, без Partners, paywall-модули не импортируются |

## Образы

```
ghcr.io/svergio/telegram-agent-bot/bot:<edition>-<version>
ghcr.io/svergio/telegram-agent-bot/web:<edition>-<version>
```

Пример: `ghcr.io/svergio/telegram-agent-bot/bot:paywall-0.1.0`

## Публикация

1. Правки на `test` → merge в `main` (CI зелёный для обеих редакций).
2. Тег с `main`:

```bash
git checkout main
git pull
git tag -a v0.1.0 -m "Adamat v0.1.0"
git push origin v0.1.0
```

3. Workflow [`.github/workflows/release.yml`](../.github/workflows/release.yml) собирает 4 образа из `main` и открывает/обновляет GitHub Release.

Ручной перезапуск: Actions → Release → Run workflow → version `0.1.0`.

## Локальная сборка

```bash
EDITION=paywall docker compose -f docker/docker-compose.yml build
EDITION=personal docker compose -f docker/docker-compose.yml build
```

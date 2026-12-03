# Techanizer

[![CI](https://github.com/IvanWend/techanizer/actions/workflows/ci.yml/badge.svg)](https://github.com/IvanWend/techanizer/actions/workflows/ci.yml)

Прикладной ИИ-аналитик рынка IT-вакансий. Techanizer собирает IT-вакансии с четырёх платформ — Hacker News *Who Is
Hiring*, Remotive, Web3.career и Habr Career — извлекает из них структурированные
данные с дословными цитатами-обоснованиями и отвечает на вопросы по корпусу
через агента с вызовом инструментов.

Исходники опубликованы для чтения — архитектура, модели, оценки и ключевые
инженерные решения с измеренными результатами (`docs/decisions_card.md`).
Запуск из исходников не поддерживается; приложение работает по адресу
[techanizer.tech](https://techanizer.tech).

## Архитектура

```mermaid
flowchart LR
    subgraph SRC["Sources"]
        hn["Hacker News (Algolia)"]
        rem["Remotive (API)"]
        w3["Web3.career (API)"]
        hab["Habr Career (API)"]
    end
    subgraph INGEST["Ingestion"]
        raw[("Postgres raw postings<br/>idempotent upsert")]
    end
    subgraph EXTRACT["Extraction"]
        ext["LLM extraction + Pydantic validation<br/>(DeepSeek V4.1 Flash)<br/>→ structured roles + verbatim quotes"]
    end
    subgraph STORE["Storage"]
        db[("Postgres + pgvector<br/>text-embedding-v4 (1024-dim)")]
    end
    subgraph QUERY["Query"]
        sql["SQL analytics<br/>canned queries + guarded text-to-SQL<br/>"]
        vec["Hybrid search<br/>(pgvector + tsvector, RRF)"]
    end
    subgraph AGENT["Agent"]
        agent["Two-stage agent<br/>(GLM 5.3 → Qwen Flash)<br/>tool-calling → payload → prose"]
    end
    subgraph SERVE["Serving"]
        ui["FastAPI + SSE · MCP server · React UI"]
    end

    hn & rem & w3 & hab --> raw
    raw --> ext
    ext --> db
    db --> sql & vec
    sql & vec --> agent
    agent --> ui
```

## Модели

| Этап | Модель |
|---|---|
| Извлечение | DeepSeek V4.1 Flash |
| Агент, стадия 1 (вызов инструментов) | GLM 5.3 |
| Агент, стадия 2 (текст) | Qwen 3.8 Flash (EN + RU) |
| Эмбеддинги | Qwen3 text-embedding-v4 (1024-dim) |
| LLM-судья в оценках | GLM 5.3 |

## Оценки

Оценки выполняются на замороженном срезе корпуса
(`evals/snapshots/`), поэтому результаты воспроизводимы и не зависят от изменения данных на
платформах.

| Оценка | Метрика | Результат |
|---|---|---|
| Извлечение (40 эталонных вакансий) | micro-точность, точное совпадение | 87,3% |
| Аудит привязки (16 770 значений) | дословно | 99,6% |
| Агент, готовые запросы (35 вопросов × 3 прогона) | pass rate | 93% |
| Агент, text-to-SQL (35 вопросов × 3 прогона) | pass rate | 99% |
| Поиск (12 размеченных запросов, гибридный RRF) | MRR / precision@10 | 100% / 92% |
| Поиск, bge-m3 | MRR / precision@10 | 96% / 73% |

## Как попробовать

Проект работает по адресу [techanizer.tech](https://techanizer.tech):

```bash
curl https://techanizer.tech/health
curl https://techanizer.tech/stats
curl --get 'https://techanizer.tech/ask' \
  --data-urlencode 'q=What are the top 5 skills in the corpus?' \
  --data-urlencode 'lang=en'
```

## Деплой

Тот же образ работает в продакшене на ВМ Aliyun ECS за Caddy TLS:
`Dockerfile` собирает один
образ, `compose.prod.yml` запускает его вместе с db и caddy, а `Caddyfile`
обслуживает techanizer.tech с автоматическим HTTPS. Корпус не требует ручного
обновления: недельный cron на ВМ выполняет
load → extract → embed, 90-дневное окно удаляет устаревшие
вакансии.

Публичный эндпоинт защищён лимитом запросов (30 в минуту), опциональным общим
API-ключом и лимитами на вопрос: не более 10
запросов к модели, 6 вызовов инструментов и ограничениями на генерацию токенов.

## Доступ через MCP

Те же три инструмента также доступны через stdio MCP-сервер
(`techanizer/mcp/`).

## Структура проекта

```text
techanizer/ingestion/    клиенты площадок и загрузка
techanizer/extraction/   схемы, промпты, нормализация, конвейер
techanizer/storage/      SQL-аналитика, эмбеддинги, гибридный поиск
techanizer/agent/        инструменты, схемы, локализация, цикл модели
techanizer/serving/      FastAPI и SSE-стриминг
techanizer/mcp/          FastMCP-сервер
techanizer/ops/          планировщик и журнал загрузок
frontend/                     React/Vite/Tailwind UI
db/schema/                    перезапускаемые миграции базы
tests/                        модульные, контрактные, сервисные и интеграционные тесты
evals/                        замороженные срезы, эталонные данные и оценки
docs/                         отчёт и карточка решений
```

Устанавливаемый пакет и имя импорта — `techanizer`.

## Охват и ограничения

- Корпус сфокусирован на IT-вакансиях и смещён в сторону
  стартапов, Web3, сообществ Hacker News, Remotive и Habr.
- **Зарплата указана редко (31%).** Большинство ваканстй просто не называют
  оплату; агент сообщает об этом.
- **Уровень позиции неизвестен для 48% ролей** (HN 60%): извлекаются
  только заявленные уровни.
- Валюты хранятся как заявлены и не конвертируются.

## Валидация

CI на каждый push проверяет ruff, mypy и полный набор pytest.

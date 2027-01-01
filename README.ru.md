# Kaggle Server Template

[English](README.md) | Русский

Шаблон для запуска временного удалённого FastAPI-сервера в среде Kaggle (с поддержкой GPU) с автоматическим пробросом HTTPS-туннеля через Cloudflare и передачей адреса через одноразовый топик `ntfy.sh` — без аккаунта GitHub и лишних токенов.

Проект предназначен для прототипирования, тестирования и исследования ML/AI-моделей.

## Возможности

* Автоматический запуск на Kaggle: вся папка `server/` упаковывается в zip в памяти (base64 внутри одного bootstrap-скрипта) и отправляется на Kaggle через официальный Kaggle CLI.
* Многофайловая структура сервера: свои эндпоинты и код модели живут в `server/routes.py` (и любых доп. модулях вроде `model.py`) отдельно от инфраструктуры туннеля в `server/service.py`.
* Контекстный менеджер `KaggleServer`: можно импортировать `with KaggleServer(...) as srv:` из `client/session.py` прямо в свой проект.
* Локальный режим (`--local`): запуск `server/` на твоём ПК без Kaggle, Cloudflare и `ntfy` для быстрой отладки API.
* Публичный HTTPS-туннель: автоматическая загрузка бинарного файла `cloudflared` и создание quick-туннеля `trycloudflare.com` без белого IP и проброса портов.
* Обнаружение сервиса без настройки: используется случайный одноразовый топик `ntfy.sh` (не требует регистрации и API-ключей). При желании можно указать свой self-hosted сервер через `NTFY_SERVER`.
* Защита одноразовым `API_KEY`: для каждой сессии генерируется случайный ключ, автоматически защищающий все эндпоинты из `server/routes.py` и `/shutdown` через заголовок `X-API-Key`.
* GPU Healthcheck и автовыключение по простою: `/health` возвращает информацию о GPU, а idle-watchdog автоматически гасит сервер после `--idle-timeout` секунд без запросов (по умолчанию `600`) для экономии квот.
* Таймаут `queued` и подтверждение остановки: при зависании в `queued` дольше `--queued-timeout` (по умолчанию `30s`) ядро удаляется, а после `/shutdown` клиент ждёт подтверждения статуса `complete`.

## Архитектура работы

```text
[ Локальный ПК (main.py) ]
       │
       ├─► 1. Генерирует случайный топик ntfy + одноразовый API_KEY
       ├─► 2. Kaggle CLI: загружает и запускает server/service.py
       │
[ Kaggle Kernel (GPU) ]
       ├─► 3. Поднимает FastAPI (Uvicorn) на 127.0.0.1:8000
       ├─► 4. Скачивает cloudflared и открывает https://*.trycloudflare.com
       └─► 5. Публикует URL в одноразовый топик ntfy
       │
[ Локальный ПК (client) ]
       ├─► 6. Получает и проверяет URL из топика ntfy
       ├─► 7. Выполняет прогрев (GET /health)
       ├─► 8. Отправляет запрос с X-API-Key (POST /echo)
       └─► 9. Всегда завершает работу сервера (POST /shutdown)
```

## Требования

* Python 3.10+
* Аккаунт Kaggle и API-токен (Kaggle API Token).

## Установка и настройка

1. Клонируйте репозиторий:

```bash
git clone https://github.com/mmmishaa/kaggle-server.git
cd kaggle-server
```

2. Установите зависимости:

```bash
pip install -r requirements.txt
```

3. Скопируйте `config.env.example` в `config.env` и заполните данные Kaggle:

```env
KAGGLE_USERNAME=your_kaggle_username
KAGGLE_API_TOKEN=your_kaggle_api_token

# Необязательные параметры
# NTFY_SERVER=https://ntfy.sh
# KAGGLE_MACHINE_SHAPE=NvidiaTeslaT4
```

Никаких дополнительных аккаунтов и токенов для `ntfy.sh` или quick-туннеля Cloudflare создавать не нужно.

## Запуск

Запуск на Kaggle:

```bash
python main.py
```

Локальный запуск без Kaggle/Cloudflare/`ntfy` (для быстрой отладки API):

```bash
python main.py --local
```

Дополнительные флаги: `--port 8000`, `--idle-timeout 600` (`0` отключает), `--queued-timeout 30`, `--machine-shape NvidiaTeslaT4`.

Использование из своего Python-кода:

```python
from client.session import KaggleServer

with KaggleServer(local=False, kaggle_username="...", kaggle_api_token="...") as srv:
    resp = srv.post("/echo", json={"word": "hi"})
    print(resp.json())
```

## Структура проекта

```text
├── client/
│   ├── client.py        # Опрос ntfy, таймаут queued, статус ядра, остановка и удаление
│   └── session.py       # Упаковка zip+base64 и контекстный менеджер KaggleServer
├── server/
│   ├── routes.py        # Твои эндпоинты FastAPI (автоматически под X-API-Key)
│   └── service.py       # Инфраструктура: FastAPI, API_KEY, idle watchdog, cloudflared, ntfy
├── .gitignore           # Исключение секретов и временных файлов сборки
├── config.env.example   # Пример конфигурационного файла
├── LICENSE              # Лицензия
├── main.py              # CLI-точка входа (--local, таймауты, тестовый запрос)
└── requirements.txt     # Зависимости Python
```

## Отказ от ответственности и условия использования

Проект предназначен исключительно для образовательных целей, исследований и кратковременного личного прототипирования ML/AI-моделей.

Пользователь самостоятельно несёт ответственность за соблюдение правил всех используемых сторонних платформ:
- **Kaggle Terms of Use и Acceptable Use Policy**: не используйте бесплатные GPU-ресурсы Kaggle для постоянного production-хостинга, круглосуточных API, «фарминга» ресурсов, коммерческого обслуживания или обхода недельных квот. Нарушение может привести к ограничению или блокировке аккаунта.
- **Cloudflare Terms of Service**: quick-туннели `trycloudflare.com` предназначены для разработки и тестирования, а не для production-нагрузки.
- **Условия использования ntfy**: при работе с публичным `ntfy.sh` не превышайте лимиты запросов и не передавайте чувствительные данные.

Программное обеспечение предоставляется «как есть» (as is), без каких-либо гарантий. Автор не несёт ответственности за блокировку аккаунтов, потерю квот, утечку данных или любой другой ущерб, связанный с использованием проекта.

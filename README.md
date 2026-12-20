# Klein Giveaways — деплой на Render

## Структура
```
main.py            # бот + FastAPI + планировщик (один процесс)
database.py        # SQLite (aiosqlite)
templates/index.html  # Mini App
static/uploads/    # картинки NFT (скачиваются ботом)
requirements.txt
render.yaml
ADMIN_GUIDE.md     # инструкция только для админов
```

## Переменные окружения (Render → Environment)
| Переменная | Обязательно | Что писать |
|---|---|---|
| `BOT_TOKEN` | да | токен из @BotFather |
| `CHANNEL_ID` | да | `-100xxxxxxxxxx` (числовой ID канала) или `@username` публичного канала |
| `WEBAPP_URL` | нет | `https://имя.onrender.com` — если не задано, берётся автоматически (`RENDER_EXTERNAL_URL`) |
| `MINIAPP_SHORTNAME` | желательно | short name Mini App из BotFather `/newapp` |
| `EXTRA_ADMIN_IDS` | нет | ID дополнительных админов через запятую |
| `DATA_DIR` | нет | `/data`, если подключён Persistent Disk |
| `PYTHON_VERSION` | рекомендуется | `3.11.9` |

`ADMIN_ID = 8883514557` уже прописан в `main.py`.

## Шаги
1. Залейте папку проекта в GitHub-репозиторий.
2. Render → New → **Web Service** → выберите репозиторий.
   Build Command: `pip install -r requirements.txt`  
   Start Command: `python main.py`
3. Добавьте переменные из таблицы, нажмите Deploy.
4. В @BotFather: `/newapp` → выберите бота → название, описание, картинка → **Web App URL** = адрес вашего сервиса на Render → придумайте short name → впишите его в `MINIAPP_SHORTNAME` и передеплойте.
5. Добавьте бота в канал **администратором** (публикация и редактирование сообщений).
6. Чтобы бесплатный сервис не засыпал: на uptimerobot.com создайте HTTP-монитор на `https://имя.onrender.com/health` с интервалом 5 минут.
7. Хранение данных: на бесплатном плане диск временный — база и картинки пропадут при редеплое. Для постоянного хранения подключите Disk (платный) с Mount Path `/data` и задайте `DATA_DIR=/data`.
8. Напишите боту `/admin` — увидите инструкцию, затем `/create`.

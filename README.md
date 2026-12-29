# Telegram Freelance Radar Bot (Python MVP)

Готовый MVP Telegram-бота для заработка на подписках: мониторит фриланс-чаты 24/7, отсеивает спам и саморекламу через ИИ, рассылает чистые заказы подписчикам (PRO — мгновенно, Free — с задержкой) и принимает оплату через **Telegram Stars**.

## Что уже реализовано
- **Telegram-бот (`aiogram 3`):** выбор категорий, персональные ключевые слова и стоп-слова, пауза уведомлений.
- **Монетизация (Telegram Stars `XTR`):** 3 тарифа PRO (7 / 30 / 90 дней) с идемпотентным учётом оплат.
- **Виральная рефералка:** пригласи друга → обоим `+7 дней PRO`.
- **ИИ-фильтр спама:** поддержка **Google Gemini**, любых **OpenAI-совместимых API** (OpenAI, DeepSeek, OpenRouter, Groq) + локальный эвристический фильтр (можно тестить вообще без API-ключей!).
- **Дедупликация:** если один заказ запостили в 15 чатов, пользователи увидят его ровно 1 раз.
- **Канал-витрина для бесплатного трафика:** автопостинг заказов в ваш канал с задержкой и кнопкой перехода в бота.
- **Userbot-сборщик (`Telethon`):** слушает список чатов из `sources.txt` в реальном времени.
- **Админ-команды:** `/stats`, `/simulate <текст>` (тест всего конвейера без подключения чатов), `/grant_pro <user_id> <days>`.

## Быстрый старт в терминале (Windows)

Самый простой способ — запустить скрипт (он сам проверит `.venv`, пошагово спросит `BOT_TOKEN` / `ADMIN_IDS` в терминале и запустит бота):
```powershell
cd C:\Users\Abram\.gemini\antigravity\scratch\tg-freelance-radar
.\start.ps1
```
*(или `.\start.bat` из обычной командной строки CMD / двойным кликом).*

Чтобы позже заново пройти настройку `.env` в терминале:
```powershell
.\.venv\Scripts\python.exe scripts\setup_env.py --force
```

После запуска в Telegram нажмите `/start`, выберите категорию (например, `Разработка и IT`), выдайте себе PRO (`/grant_pro ВАШ_ID 30`) и проверьте `/simulate`:
```text
/simulate Ищу Python-разработчика сделать парсер и Telegram-бота, бюджет 30 000 ₽
```
И для проверки антиспама:
```text
/simulate Привет! Я дизайнер, моё портфолио в профиле, сделаю логотип недорого!
```

## Перенос и запуск 24/7 на Linux VPS (Ubuntu / Debian)

### Вариант 1 — через терминал (`start.sh`) и `systemd`
```bash
git clone https://github.com/gytfel/Parser-frilans-.git /opt/Parser-frilans-
cd /opt/Parser-frilans-
chmod +x start.sh
./start.sh
```
При первом запуске скрипт сам создаст `.venv`, установит зависимости и спросит токены. Когда проверите, что бот работает (`Ctrl+C`), поставьте его в автозапуск 24/7:
```bash
sudo cp deploy/freelance-radar.service.example /etc/systemd/system/freelance-radar.service
sudo systemctl daemon-reload
sudo systemctl enable --now freelance-radar
sudo journalctl -u freelance-radar -f
```

### Вариант 2 — через Docker Compose
```bash
cp .env.example .env && nano .env
docker compose up -d --build
docker compose logs -f
```

## Подключение ИИ-фильтра (Gemini — бесплатно для тестов / копейки в продакшене)
В `.env`:
```env
LLM_PROVIDER=gemini
LLM_API_KEY=ВАШ_КЛЮЧ_GEMINI
LLM_MODEL=gemini-2.5-flash
```
(Или `LLM_PROVIDER=openai_compatible` + `LLM_BASE_URL` для DeepSeek / OpenAI / OpenRouter.)

## Подключение живых Telegram-чатов (Userbot)
1. Получите `TG_API_ID` и `TG_API_HASH` на https://my.telegram.org (лучше на запасной аккаунт Telegram).
2. Впишите их в `.env` и один раз выполните авторизацию:
   ```powershell
   .\.venv\Scripts\python.exe scripts\auth_userbot.py
   ```
3. Вступите этим аккаунтом в нужные фриланс-чаты и добавьте их `@username` в файл `sources.txt`.
4. Перезапустите `main.py` — заказы начнут приходить в реальном времени.

## Запуск автотестов
```powershell
.\.venv\Scripts\pytest.exe -v
```

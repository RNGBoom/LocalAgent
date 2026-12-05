# Local Agent 0.4.1 Preview

Самостоятельный локальный помощник для Windows. Chat, Research, поиск без ИИ, локальный Ollama, SQLite для настольных чатов и исследований; отдельный CLI Actor v1 для делегирования технических задач. Основан на 0.3.8 и инфраструктуре Codex 0.3.7.

В этой версии: явные профили доступа, JSON-контракт `submit/run/status/cancel/result/brief`, отдельный исполнитель, проверяемые наблюдения DOM и сетевых запросов на собственном локальном тестовом стенде, контроль HTTP 401/403/429, встроенная кнопка «Стенд Argus», облегчённый первый запуск и подготовка подписанного канала GitHub Releases. Нет доступа к личному браузерному профилю, произвольных команд, автоматического изменения Argus или обхода ограничений сайтов.

**Это неподписанная Preview.** Настоящие Windows/WebView2, установка зависимостей на Windows, MiMo и полный браузерный сценарий ещё требуют приёмки. Не смешивайте с прежней рабочей установкой. Подписанный канал требует независимого ключа доверия. Не считайте браузерные ограничения полноценной изоляцией ОС.

- Установка: `install.cmd` из распакованного ZIP, отдельный каталог, автоматические ярлыки. `start.cmd` — переносимый запуск.
- Сборка: `python -B build.py --out dist`.
- Тесты: `PYTHONPATH=dist/LocalAgentApp/versions/0.4.1 python -B -m pytest -q tests` (PowerShell: `$env:PYTHONPATH = 'dist/LocalAgentApp/versions/0.4.1'`). Для тестирования нужны pytest, cryptography и Playwright; для DOM/UI — Chromium. Использовать `-B`, чтобы не добавлять __pycache__ в проверяемое исполняемое дерево.
- Самотест: `python -I -B dist/LocalAgentApp/launcher.py --dev-preview --self-test`.
- UI smoke: `python -B tests/ui_smoke.py` с тем же PYTHONPATH.

Основные документы: INSTALL.md, DEVELOPMENT-0.4.1.md, ARGUS_INTEGRATION.md, RELEASE_GITHUB.md. Документация предыдущих версий сохранена для истории, но не является инструкцией установки 0.4.1.

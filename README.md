# Local Agent 0.3.8 Preview

Локальное настольное приложение Windows с Chat, read-only Research и локальным Ollama. Основано на исходниках Codex 0.3.7 (коммит 4c1e900). Исследовательский конвейер выполняет ограниченный программный поиск, короткий анализ пакетов, проверку дословных цитат и программную сборку результата. Вывод модели не является независимо доказанным фактом. SQLite хранит задания и результаты. Поддержка подписей сохранена; этот архив не подписан и предназначен для отдельного тестового запуска.

Сборка: `python -B build.py --out dist`.
Тесты: `PYTHONPATH=dist/LocalAgentApp/versions/0.3.8 python -B -m pytest -q tests` (PowerShell: `$env:PYTHONPATH = 'dist/LocalAgentApp/versions/0.3.8'`). Для тестов нужны pytest и cryptography; Playwright нужен только для UI smoke.
Self-test: `python -B dist/LocalAgentApp/launcher.py --dev-preview --self-test`.
UI: `python -B tests/ui_smoke.py` с тем же PYTHONPATH.

См. INSTALL.md, DEVELOPMENT-0.3.8.md и ARGUS_INTEGRATION.md. Старые документы являются историческими, а не инструкцией для текущего релиза.

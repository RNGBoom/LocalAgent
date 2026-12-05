# DEVELOPMENT_STATE — 0.3.8 Preview

База 0.3.7 Codex, 4c1e900. Завершена стабилизация активной локализации, адаптивный исследовательский бюджет, предварительные выводы и проверка фактических якорей, ограниченное уточнение, read-only HAR routes, явные даты, структурная редакция, режим без ИИ. Сохранены SQLite и строгая политика подписей.

Изменённые файлы: build.py, src/{agent_app,bootstrap,updater,research_pipeline,research,interface}, tests/{test_research037,test_security037,ui_smoke,browser_smoke037,webview_smoke037,test_regression038,benchmark038}, README.md, INSTALL.md, DEVELOPMENT_STATE.md, DEVELOPMENT-0.3.8.md, ARGUS_INTEGRATION.md. Старые STAGE и DEVELOPMENT_PLAN — история 0.3.7, не текущие инструкции.

Проверки: 85 passed, 1 skipped; 2 self-tests; Chromium smoke с имитацией модели; сравнение 5 синтетических сценариев; воспроизводимая сборка проверяется перед упаковкой. Windows native/MiMo не запускались. Не подписано, устанавливать отдельно. Нет GUI/CLI браузерного исполнителя, полного FTS или продолжения больших файлов.

Следующее действие: пользователь проверяет self-test, native WebView2, режим Без ИИ, небольшой реальный пакет MiMo и сохраняет job/report с удалёнными приватными данными. Далее устранить обнаруженные дефекты, перейти к CLI и синтетическому browser provider по ARGUS_INTEGRATION.md. Не изменять Argus до приёмки.

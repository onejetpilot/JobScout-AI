# JobScout AI 1.1

Локальное приложение для поиска вакансий HeadHunter по двум направлениям. Используйте браузерный поиск, прямые ссылки, текст вакансий или CSV. Отклики отправляет пользователь на HH.

## Windows 11 и Docker Desktop

Запустите Docker Desktop в режиме Linux-контейнеров с WSL2. В PowerShell 7 из каталога проекта выполните однократную настройку, только если файла `.env` ещё нет.

~~~powershell
if (-not (Test-Path .env)) {
    $dbPassword = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
    (Get-Content -Raw .env.example).Replace('POSTGRES_PASSWORD=', "POSTGRES_PASSWORD=$dbPassword") |
        Set-Content -Encoding utf8 .env
}
docker compose up -d --build
Invoke-RestMethod http://localhost:8000/health
~~~

Откройте [JobScout AI](http://localhost:8000). Рабочая БД пуста при первом запуске. Тестовые данные загружаются только в отдельную БД при запуске тестов или при явном импорте пользователем.

~~~powershell
docker compose logs --tail 60 app
docker compose stop
docker compose start
~~~

Два контейнера, одна PostgreSQL и один процесс FastAPI с фоновой очередью. Веб-порт привязан к loopback Windows. БД не публикует порт. Именованные тома сохраняют данные и оригиналы резюме. Миграции выполняются перед запуском веб-сервера.

## Первый рабочий сценарий

1. В **Поисках** отредактируйте запросы по двум направлениям.
2. В разделе **Поиск HH** запустите поиск или задайте расписание. Для ручного импорта вставьте ссылки, текст вакансии или загрузите CSV.
3. В **Резюме** загрузите PDF с текстовым слоем, DOCX или TXT и проверьте факты. Сохраните резюме для каждого направления.
4. В карточке оцените соответствие, при необходимости скопируйте описание. Отметьте отклик вручную после отправки на HH.

## Ollama

Базовый подбор работает без модели. Для локального анализа установите [Ollama для Windows](https://ollama.com/download/windows) и загрузите русскоязычную или многоязычную локальную модель подходящего размера. Начать можно, например, с `qwen2.5:7b`.

~~~powershell
ollama pull qwen2.5:7b
~~~

В `.env` укажите `OLLAMA_MODEL=qwen2.5:7b` и оставьте `OLLAMA_URL=http://host.docker.internal:11434` для запуска на хосте. Пересоздайте приложение командой `docker compose up -d app`. Если контейнер не достаёт до Ollama, используйте [настройки адреса прослушивания Ollama](https://docs.ollama.com/faq), сохраняя доступ только для локальной машины и Docker. Проверьте модель в разделе **Настройки**. JobScout сравнивает с активными резюме только выбранные вакансии. Нажмите «Сравнить с резюме» на карточке или отметьте несколько вакансий в «Действия со списком» и примените то же действие. «Убрать из сравнения» прекращает пересчёт и скрывает баллы, сохраняя их в базе. Избранное и проверка статуса HH работают независимо. Если настроен Ollama и в вакансии есть описание или фрагмент от 40 символов, фоновый анализ также запускается через локальную модель. Карточку с одной ссылкой можно дополнить целиком вставленным текстом в разделе «Импорт». Для письма модель выбирает подтверждённые факты, а приложение составляет из них черновик.

## Резервная копия и восстановление

~~~powershell
.\scripts\backup.ps1
.\scripts\restore.ps1 -Backup .\data\backups\jobscout-YYYYMMDD-HHMMSS-ffff -Database jobscout_restore
~~~

Скрипт восстанавливает базу под новым именем и выводит ревизию и контрольные счётчики. Для восстановления оригиналов на чистом экземпляре добавьте `-RestoreResumeFiles`. Дамп и архив содержат резюме и историю. Храните копии приватно. Пароль БД не входит в копию. Для переключения приложения на восстановленную БД используйте отдельный Compose override с `DATABASE_URL`, указывающий на восстановленную базу, и сначала проверьте её отдельно.

## Тесты

~~~powershell
$env:POSTGRES_PASSWORD = 'disposable-test-only'
docker compose -p jobscout-acceptance -f docker-compose.yml -f docker-compose.test.yml up -d --build
docker compose -p jobscout-acceptance -f docker-compose.yml -f docker-compose.test.yml exec -T app pytest -q -p no:cacheprovider
docker compose -p jobscout-acceptance -f docker-compose.yml -f docker-compose.test.yml stop
Remove-Item Env:POSTGRES_PASSWORD
~~~

Вся логика небольшого однопользовательского сервиса находится в `app/`. SQL написан через SQLAlchemy Core, маршруты сгруппированы по основному интерфейсу и функциям релиза. Миграции вынесены в `migrations/`.

[HH Browser Agent](docs/HH_BROWSER_AGENT.md) · [Приёмка](docs/ACCEPTANCE.md) · [Источники HH](docs/HH_RESEARCH.md) · [Модель данных](docs/DATA_MODEL.md) · [Этапы](docs/ROADMAP.md) · [Изменения](CHANGELOG.md) · [Ограничения](docs/LIMITATIONS.md)

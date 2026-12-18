# SPDX-FileCopyrightText: Copyright (c) 2018-2026 Almaz Ilaletdinov <a.ilaletdinov@yandex.ru>
# SPDX-License-Identifier: MIT

"""Инструкции по выгрузке аудиотеки umma.ru в S3 (Yandex Object Storage)."""

## Подготовка

Зависимости уже прописаны в ``pyproject.toml`` (``boto3`` в extras ``s3``).
Переменные окружения берутся из ``.env`` в корне проекта::

    AWS_ACCESS_KEY_ID=...
    AWS_SECRET_ACCESS_KEY=...
    AWS_DEFAULT_REGION=ru-central1
    AWS_ENDPOINT_URL=storage.yandexcloud.net   # без https://, можно полный URL
    S3_BUCKET=quranbot-bucket
    S3_PREFIX=umma-audio

## Сбор каталога

Собираем список всех аудиозаписей из публичного API сайта (по 30 за запрос)::

    .venv/bin/python -m scripts.umma_audio.catalog

Результат — ``scripts/umma_audio/data/catalog.json`` (полные метаданные) и
``data/manifest.csv`` (статус выгрузки, ключ, размер, etag). Повторный запуск
пересобирает каталог с нуля; чтобы не потерять статусы, running-скрипт
пользуется манифестом как источником истины.

Формат ключа::

    umma-audio/{yyyy}/{mm}/{id}-{транслит-названия}.mp3

## Тестовый прогон (50 последних записей)

    .venv/bin/python -m scripts.umma_audio.transfer --limit 50 --dry-run
    .venv/bin/python -m scripts.umma_audio.transfer --limit 50

Каждый файл: ``fileproxy.umma.team`` → временный файл → ``upload_fileobj``
(multipart) → удаление временного файла. Прямые ``/uploads/*.mp3`` с umma.ru
отдают 404, поэтому используется зеркало. При обрыве файл докачивается через
``Range``. Уже загруженные (по размеру) пропускаются.

## Полная выгрузка

    .venv/bin/python -m scripts.umma_audio.transfer --only-missing

## Сверка

    .venv/bin/python -m scripts.umma_audio.verify --sample 5

Проверяет, что все ``uploaded``-записи есть в бакете с теми же размерами,
показывает недостающие и лишние объекты.

## Метаданные объектов

В S3-объект пишутся (ASCII, русские значения percent-encoded)::

    Content-Type: audio/mpeg
    x-amz-meta-umma-id, -umma-title, -umma-author, -umma-post-at,
    x-amz-meta-umma-duration, -umma-source

## Важное

* ``umma.ru`` указывает: использование материалов возможно только с
  письменного разрешения администрации сайта.
* Вкладки «Альбомы» и «Джума» — это плейлисты из тех же треков; каталог из API
  ``get-audio-without-author`` покрывает всю аудиотеку (4390 записей).
* При росте сайта повторите ``catalog`` и ``transfer --only-missing``.

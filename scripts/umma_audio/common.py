# SPDX-FileCopyrightText: Copyright (c) 2018-2026 Almaz Ilaletdinov <a.ilaletdinov@yandex.ru>
# SPDX-License-Identifier: MIT

"""Общие настройки и утилиты для скриптов выгрузки аудиотеки umma.ru."""

import csv
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

DATA_DIR = Path(__file__).parent / 'data'
CATALOG_PATH = DATA_DIR / 'catalog.json'
MANIFEST_PATH = DATA_DIR / 'manifest.csv'

API_URL = 'https://umma.ru/front-api/get-audio-without-author'
SOURCE_HOSTS = (
    'https://fileproxy.umma.team',
    'https://umma.ru/public-media/file',
)
PAGE_SIZE = 30

TRANSLIT = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'e',
    'ж': 'zh', 'з': 'z', 'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm',
    'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u',
    'ф': 'f', 'х': 'h', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'sch',
    'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
}
MANIFEST_FIELDS = (
    'key', 'id', 'title', 'author', 'post_at', 'duration', 'audio_path',
    'source_url', 'size', 'etag', 'status',
)


@dataclass(frozen=True)
class S3Config:
    """Параметры подключения к S3 из переменных окружения."""

    bucket: str
    prefix: str
    endpoint_url: str | None
    region: str

    @classmethod
    def from_env(cls) -> S3Config:
        """Собрать конфигурацию из .env (или окружения)."""
        endpoint = os.environ.get('AWS_ENDPOINT_URL', '').strip()
        return cls(
            bucket=os.environ['S3_BUCKET'],
            prefix=os.environ.get('S3_PREFIX', 'umma-audio').strip('/'),
            endpoint_url=f'https://{endpoint}' if endpoint and '://' not in endpoint else (endpoint or None),
            region=os.environ.get('AWS_DEFAULT_REGION') or 'ru-central1',
        )


def slugify(title: str, max_length: int = 60) -> str:
    """Сделать латиничный slug из русского (или любого) заголовка.

    :param title: исходный заголовок
    :param max_length: максимальная длина результата
    :return: slug или ``item`` если не осталось символов
    """
    lowered = unicodedata.normalize('NFKD', title.lower())
    chars = []
    for char in lowered:
        if char in TRANSLIT:
            chars.append(TRANSLIT[char])
        elif char.isascii() and char.isalnum():
            chars.append(char)
        elif chars and chars[-1] != '-':
            chars.append('-')
    slug = re.sub(r'-+', '-', ''.join(chars)).strip('-')
    if len(slug) > max_length:
        slug = slug[:max_length].rstrip('-')
    return slug or 'item'


MIN_DATE_LENGTH = 7


def make_key(item: dict, config: S3Config) -> str:
    """Построить ключ объекта по шаблону ``prefix/yyyy/mm/id-slug.mp3``.

    :param item: запись каталога
    :param config: конфигурация S3
    :return: ключ объекта
    """
    post_at = item.get('post_at') or ''
    dated = len(post_at) >= MIN_DATE_LENGTH
    year, month = (post_at[:4], post_at[5:7]) if dated else ('undated', 'undated')
    slug = item.get('slug') or slugify(item['title'])
    filename = f"{item['id']}-{slug}.mp3"
    return f'{config.prefix}/{year}/{month}/{filename}'


def source_url(audio_path: str) -> str:
    """Получить рабочую ссылку на скачивание (прямой /uploads отдаёт 404)."""
    return f'{SOURCE_HOSTS[0]}{audio_path}'


def load_manifest() -> list[dict]:
    """Прочитать манифест, если он уже есть."""
    if not MANIFEST_PATH.exists():
        return []
    with MANIFEST_PATH.open(encoding='utf-8', newline='') as stream:
        return list(csv.DictReader(stream))


def save_manifest(rows: list[dict]) -> None:
    """Атомарно перезаписать манифест."""
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = MANIFEST_PATH.with_suffix('.csv.tmp')
    with tmp_path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=MANIFEST_FIELDS, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    tmp_path.replace(MANIFEST_PATH)


def update_manifest(updates: dict[int, dict]) -> None:
    """Обновить строки манифеста по identity записи, сохраняя порядок."""
    rows = load_manifest()
    for row in rows:
        patch = updates.get(int(row['id']))
        if patch:
            row.update(patch)
    save_manifest(rows)

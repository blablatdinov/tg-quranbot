# SPDX-FileCopyrightText: Copyright (c) 2018-2026 Almaz Ilaletdinov <a.ilaletdinov@yandex.ru>
# SPDX-License-Identifier: MIT

"""Сбор каталога аудиотеки umma.ru в data/catalog.json и data/manifest.csv.

Запуск:
    python -m scripts.umma_audio.catalog
    python -m scripts.umma_audio.catalog --order popular --max-items 50
"""

import argparse
import json
import time

import httpx
from loguru import logger

from scripts.umma_audio.common import (
    API_URL,
    CATALOG_PATH,
    MANIFEST_FIELDS,
    PAGE_SIZE,
    S3Config,
    load_manifest,
    make_key,
    save_manifest,
    slugify,
    source_url,
)


def fetch_page(client: httpx.Client, offset: int, order: str) -> dict:
    """Запросить одну страницу каталога.

    :param client: httpx-клиент
    :param offset: смещение
    :param order: сортировка (new, old, popular)
    :return: ответ API с ключами items и total
    """
    response = client.get(
        API_URL,
        params={'order': order, 'offset': offset},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get('success'):
        msg = f'API вернул ошибку на offset={offset}: {payload}'
        raise RuntimeError(msg)
    return payload['data']


def collect(order: str, max_items: int | None) -> list[dict]:
    """Обойти весь каталог и вернуть нормализованные записи.

    :param order: сортировка каталога
    :param max_items: ограничение количества записей (для тестов)
    :return: список записей каталога
    """
    collected: list[dict] = []
    total = None
    with httpx.Client(headers={'User-Agent': 'tg-quranbot-audio-archiver/1.0'}) as client:
        offset = 0
        while total is None or offset < total:
            page = fetch_page(client, offset, order)
            total = page['total']
            collected.extend(page['items'])
            offset += PAGE_SIZE
            logger.info('собрано {0}/{1}'.format(len(collected), total))
            if max_items and len(collected) >= max_items:
                collected = collected[:max_items]
                break
            time.sleep(0.2)  # be polite
    return collected


def normalize(items: list[dict], config: S3Config) -> list[dict]:
    """Привести записи API к виду каталога с уникальными ключами.

    :param items: записи из API
    :param config: конфигурация S3 (нужна для префикса ключа)
    :return: нормализованные записи
    """
    used_keys: set[str] = set()
    normalized = []
    for item in items:
        record = {
            'id': item['id'],
            'title': item['title'],
            'author': (item.get('author') or {}).get('name', ''),
            'author_id': (item.get('author') or {}).get('id'),
            'post_at': item.get('postAt') or '',
            'duration': item.get('duration') or 0,
            'audio_path': item['audio'],
            'content': item.get('content') or '',
            'tags': [tag['slug'] for tag in item.get('tags') or []],
            'slug': slugify(item['title']),
        }
        record['key'] = make_key(record, config)
        suffix = 2
        while record['key'] in used_keys:
            record['slug'] = f"{slugify(item['title'])}-{suffix}"
            record['key'] = make_key(record, config)
            suffix += 1
        used_keys.add(record['key'])
        normalized.append(record)
    return normalized


def write_catalog(records: list[dict]) -> None:
    """Сохранить catalog.json и manifest.csv, не теряя статусы прошлых прогонов.

    :param records: нормализованные записи
    """
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CATALOG_PATH.write_text(
        json.dumps(records, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    previous = {row['id']: row for row in load_manifest()}
    save_manifest([
        {
            'key': record['key'],
            'id': record['id'],
            'title': record['title'],
            'author': record['author'],
            'post_at': record['post_at'],
            'duration': record['duration'],
            'audio_path': record['audio_path'],
            'source_url': source_url(record['audio_path']),
            'size': previous.get(str(record['id']), {}).get('size', ''),
            'etag': previous.get(str(record['id']), {}).get('etag', ''),
            'status': previous.get(str(record['id']), {}).get('status', 'pending'),
        }
        for record in records
    ])
    logger.info('каталог сохранён: {0} записей'.format(len(records)))


def main() -> None:
    """Точка входа."""
    parser = argparse.ArgumentParser(description='Собрать каталог аудио umma.ru')
    parser.add_argument('--order', default='new', choices=('new', 'old', 'popular'))
    parser.add_argument('--max-items', type=int, default=None)
    args = parser.parse_args()

    config = S3Config.from_env()
    records = normalize(collect(args.order, args.max_items), config)
    write_catalog(records)
    logger.info('пример ключа: {0}'.format(records[0]['key']))
    logger.info('поля манифеста: {0}'.format(', '.join(MANIFEST_FIELDS)))


if __name__ == '__main__':
    main()

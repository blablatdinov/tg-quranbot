# SPDX-FileCopyrightText: Copyright (c) 2018-2026 Almaz Ilaletdinov <a.ilaletdinov@yandex.ru>
# SPDX-License-Identifier: MIT

"""Стриминг аудио umma.ru в S3: скачал -> залил -> удалил.

Запуск (тест на 50 последних):
    python -m scripts.umma_audio.transfer --limit 50 --dry-run
    python -m scripts.umma_audio.transfer --limit 50

Запуск (докачать недостающее):
    python -m scripts.umma_audio.transfer --only-missing
"""

import argparse
import tempfile
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

import boto3
import httpx
from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import ClientError
from dotenv import load_dotenv
from loguru import logger

from scripts.umma_audio.common import (
    SOURCE_HOSTS,
    S3Config,
    load_manifest,
    source_url,
    update_manifest,
)

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

TRANSFER_CONFIG = TransferConfig(
    multipart_threshold=8 * 1024 * 1024,
    max_concurrency=4,
    multipart_chunksize=8 * 1024 * 1024,
)
RETRIES = 3
HTTP_RANGE_NOT_SATISFIABLE = 416
HTTP_PARTIAL_CONTENT = 206
FLUSH_EVERY = 25
MISSING_CODES = frozenset(('404', 'NoSuchKey', 'NotFound'))


def make_client(config: S3Config) -> S3Client:
    """Создать S3-клиент по конфигурации.

    :param config: конфигурация S3
    :return: boto3-клиент
    """
    return boto3.client(
        's3',
        endpoint_url=config.endpoint_url,
        region_name=config.region,
        config=Config(
            retries={'max_attempts': 5, 'mode': 'standard'},
            connect_timeout=30,
            read_timeout=120,
        ),
    )


def object_exists(client: S3Client, config: S3Config, key: str, expected_size: int | None) -> bool:
    """Проверить, лежит ли объект уже в бакете.

    :param client: S3-клиент
    :param config: конфигурация S3
    :param key: ключ объекта
    :param expected_size: ожидаемый размер в байтах (или None)
    :return: True, если объект есть и совпадает по размеру
    """
    try:
        head = client.head_object(Bucket=config.bucket, Key=key)
    except ClientError as error:
        if error.response['Error']['Code'] in MISSING_CODES:
            return False
        raise
    return expected_size is None or head['ContentLength'] == expected_size


def _download_attempt(url: str, target: Path) -> None:
    already = target.stat().st_size if target.exists() else 0
    headers = {'Range': f'bytes={already}-'} if already else {}
    with httpx.stream('GET', url, headers=headers, timeout=60, follow_redirects=True) as response:
        if response.status_code == HTTP_RANGE_NOT_SATISFIABLE:  # уже скачано полностью
            return
        response.raise_for_status()
        mode = 'ab' if already and response.status_code == HTTP_PARTIAL_CONTENT else 'wb'
        if mode == 'wb' and target.exists():
            target.unlink()
        with target.open(mode) as stream:
            for chunk in response.iter_bytes(64 * 1024):
                stream.write(chunk)


def download(audio_path: str, target: Path, retries: int = RETRIES) -> int:
    """Скачать файл, перебирая зеркала, с докачкой через Range.

    :param audio_path: путь вида /uploads/audio/<uuid>.mp3
    :param target: локальный путь
    :param retries: число попыток на зеркало
    :return: размер скачанного файла
    """
    last_error: Exception | None = None
    for host in SOURCE_HOSTS:
        url = f'{host}{audio_path}'
        for attempt in range(1, retries + 1):
            try:
                _download_attempt(url, target)
                return target.stat().st_size
            except (httpx.HTTPError, OSError) as error:
                last_error = error
                logger.warning('попытка {0}/{1} не удалась для {2}: {3}'.format(attempt, retries, url, error))
                time.sleep(2 ** attempt)
    msg = f'не удалось скачать {audio_path}: {last_error}'
    raise RuntimeError(msg)


def transfer_one(client: S3Client, config: S3Config, row: dict) -> dict:
    """Скачать один файл и залить его в S3.

    :param client: S3-клиент
    :param config: конфигурация S3
    :param row: строка манифеста
    :return: обновление для манифеста
    """
    with tempfile.NamedTemporaryFile(suffix='.mp3', delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        size = download(row['audio_path'], tmp_path)
        with tmp_path.open('rb') as stream:
            client.upload_fileobj(
                stream,
                config.bucket,
                row['key'],
                Config=TRANSFER_CONFIG,
                ExtraArgs={
                    'ContentType': 'audio/mpeg',
                    'Metadata': {
                        'umma-id': str(row['id']),
                        'umma-title': quote(row['title']),
                        'umma-author': quote(row['author']),
                        'umma-post-at': row['post_at'],
                        'umma-duration': str(row['duration']),
                        'umma-source': source_url(row['audio_path']),
                    },
                },
            )
        head = client.head_object(Bucket=config.bucket, Key=row['key'])
        return {
            'size': size,
            'etag': head['ETag'].strip('"'),
            'status': 'uploaded',
        }
    finally:
        tmp_path.unlink(missing_ok=True)


def pick_rows(rows: list[dict], args: argparse.Namespace) -> list[dict]:
    """Отобрать строки манифеста под фильтры CLI.

    :param rows: все строки манифеста
    :param args: аргументы CLI
    :return: отобранные строки
    """
    selected = rows
    if args.only_missing:
        selected = [row for row in selected if row['status'] != 'uploaded']
    if args.since:
        selected = [row for row in selected if row['post_at'] >= args.since]
    if args.until:
        selected = [row for row in selected if row['post_at'] <= args.until]
    if args.limit:
        selected = selected[:args.limit]
    return selected


class Runner:
    """Параллельная переливка строк манифеста с батчевой записью статусов."""

    def __init__(self, config: S3Config) -> None:
        """Подготовить раннер.

        :param config: конфигурация S3
        """
        self._config = config
        self.stats: Counter = Counter()
        self._pending: dict[int, dict] = {}

    def handle(self, row: dict) -> None:
        """Перелить одну строку манифеста.

        :param row: строка манифеста
        """
        identity = int(row['id'])
        try:
            self._pending[identity] = self._transfer(row)
        except Exception as error:  # noqa: BLE001 - один сбой не должен ронять прогон
            self.stats['failed'] += 1
            self._pending[identity] = {'status': 'failed'}
            logger.error('ошибка на {0}: {1}'.format(row['key'], error))

    def _transfer(self, row: dict) -> dict:
        expected = int(row['size']) if row.get('size') else None
        client = make_client(self._config)
        if expected and object_exists(client, self._config, row['key'], expected):
            self.stats['skipped'] += 1
            logger.info('уже есть: {0}'.format(row['key']))
            return {'status': 'uploaded'}
        result = transfer_one(client, self._config, row)
        self.stats['uploaded'] += 1
        logger.info('загружено: {0}'.format(row['key']))
        return result

    def flush(self) -> None:
        """Записать накопленные статусы в манифест."""
        if self._pending:
            update_manifest(self._pending)
            self._pending.clear()


def run(rows: list[dict], config: S3Config, workers: int) -> None:
    """Перелить отобранные строки в бакет.

    :param rows: строки манифеста
    :param config: конфигурация S3
    :param workers: число параллельных воркеров
    """
    runner = Runner(config)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures: list[Future] = [pool.submit(runner.handle, row) for row in rows]
        for processed, future in enumerate(as_completed(futures), start=1):
            future.result()
            if processed % FLUSH_EVERY == 0:
                runner.flush()
                logger.info('прогресс: {0}/{1} {2}'.format(processed, len(rows), dict(runner.stats)))
    runner.flush()
    logger.info('итог: {0}'.format(dict(runner.stats)))


def main() -> None:
    """Точка входа."""
    parser = argparse.ArgumentParser(description='Перелить аудио umma.ru в S3')
    parser.add_argument('--limit', type=int, default=None)
    parser.add_argument('--since', default=None, help='минимальная дата публикации YYYY-MM-DD')
    parser.add_argument('--until', default=None, help='максимальная дата публикации YYYY-MM-DD')
    parser.add_argument('--only-missing', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--workers', type=int, default=4, help='сколько файлов тянуть одновременно')
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parents[2] / '.env')
    config = S3Config.from_env()
    rows = pick_rows(load_manifest(), args)
    if not rows:
        logger.warning('манифест пуст или ничего не отобрано, сначала запустите catalog')
        return

    logger.info('к обработке: {0} записей, бакет {1}'.format(len(rows), config.bucket))
    if args.dry_run:
        for row in rows:
            logger.info('{0} <- {1}'.format(row['key'], row['audio_path']))
        return

    run(rows, config, args.workers)


if __name__ == '__main__':
    main()

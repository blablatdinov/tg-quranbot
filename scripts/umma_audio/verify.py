# SPDX-FileCopyrightText: Copyright (c) 2018-2026 Almaz Ilaletdinov <a.ilaletdinov@yandex.ru>
# SPDX-License-Identifier: MIT

"""Сверка содержимого бакета с манифестом.

Запуск:
    python -m scripts.umma_audio.verify
    python -m scripts.umma_audio.verify --sample 5
"""

import argparse
import random
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import load_dotenv
from loguru import logger

from scripts.umma_audio.common import S3Config, load_manifest
from scripts.umma_audio.transfer import make_client

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


def list_objects(client: S3Client, config: S3Config) -> dict[str, int]:
    """Получить все объекты бакета под префиксом.

    :param client: S3-клиент
    :param config: конфигурация S3
    :return: отображение ключ -> размер
    """
    objects: dict[str, int] = {}
    paginator = client.get_paginator('list_objects_v2')
    for page in paginator.paginate(Bucket=config.bucket, Prefix=config.prefix + '/'):
        for item in page.get('Contents', []):
            objects[item['Key']] = item['Size']
    return objects


def main() -> None:
    """Точка входа."""
    parser = argparse.ArgumentParser(description='Проверить выгрузку в S3')
    parser.add_argument('--sample', type=int, default=0, help='проверить размер ещё и у N случайных объектов')
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parents[2] / '.env')
    config = S3Config.from_env()
    client = make_client(config)

    rows = load_manifest()
    uploaded = {row['key']: int(row['size']) for row in rows if row['status'] == 'uploaded' and row['size']}
    objects = list_objects(client, config)

    missing = sorted(set(uploaded) - set(objects))
    size_mismatch = sorted(
        key for key, size in uploaded.items() if key in objects and objects[key] != size
    )
    extra = sorted(set(objects) - set(uploaded))
    logger.info('в манифесте загружено: {0}, в бакете: {1}'.format(len(uploaded), len(objects)))
    logger.info('недостаёт: {0}, размер не совпал: {1}, лишних: {2}'.format(
        len(missing), len(size_mismatch), len(extra),
    ))
    for key in missing[:10]:
        logger.warning('нет в бакете: {0}'.format(key))
    for key in size_mismatch[:10]:
        logger.warning('размер отличается: {0} (манифест {1}, бакет {2})'.format(key, uploaded[key], objects[key]))
    if args.sample:
        for key in random.sample(sorted(set(objects) & set(uploaded)), min(args.sample, len(objects))):
            head = client.head_object(Bucket=config.bucket, Key=key)
            ok = head['ContentLength'] == uploaded[key]
            logger.info('{0}: {1} ({2} байт)'.format(key, 'ok' if ok else 'MISMATCH', head['ContentLength']))
    if not missing and not size_mismatch:
        logger.success('всё выгруженное из манифеста присутствует в бакете с верными размерами')


if __name__ == '__main__':
    main()

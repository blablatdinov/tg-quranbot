# SPDX-FileCopyrightText: Copyright (c) 2018-2026 Almaz Ilaletdinov <a.ilaletdinov@yandex.ru>
# SPDX-License-Identifier: MIT

import datetime

import httpx
import orjson
import pytest
from eljson.json_doc import JsonDoc
from furl import furl
from loguru import logger
from sqlalchemy import text

from integrations.tg.tg_answers import TgEmptyAnswer
from srv.events.prayers_mailing import PrayersMailingPublishedEvent
from srv.events.rabbitmq_sink import RabbitmqSink


@pytest.fixture
def keyboard():
    return orjson.dumps(frozendict({
        'inline_keyboard': [
            [
                frozendict({'text': '\u274c', 'callback_data': 'mark_readed(1)'}),
                frozendict({'text': '\u274c', 'callback_data': 'mark_readed(2)'}),
                frozendict({'text': '\u274c', 'callback_data': 'mark_readed(3)'}),
                frozendict({'text': '\u274c', 'callback_data': 'mark_readed(4)'}),
                frozendict({'text': '\u274c', 'callback_data': 'mark_readed(5)'}),
            ],
            [
                frozendict({'text': '<- 06.03', 'callback_data': 'pagPrDay(2024-03-06)'}),
                frozendict({'text': '08.03 ->', 'callback_data': 'pagPrDay(2024-03-08)'}),
            ],
        ],
    })).decode('utf-8')


@pytest.fixture
def mock_http_routes(respx_mock, keyboard):
    rv = frozendict({
        'return_value': httpx.Response(
            200,
            text=orjson.dumps(frozendict({'ok': True, 'result': True})).decode('utf-8'),
        ),
    })
    chat_content = frozendict({
        '358610865': '\n'.join([
            'Время намаза для г. Kazan (07.03.2024)\n',
            'Иртәнге: 04:30',
            'Восход: 05:30',
            'Өйлә: 06:30',
            'Икенде: 07:30',
            'Ахшам: 08:30',
            'Ястү: 09:30',
        ]),
    })
    return [
        respx_mock.get(str(furl('https://api.telegram.org/botfakeToken/sendMessage').add(
            frozendict({
                'text': text,
                'chat_id': chat_id,
                'reply_markup': keyboard,
                'parse_mode': 'html',
            }),
        ))).mock(**rv)
        for chat_id, text in chat_content.items()
    ]


@pytest.fixture
def mock_http_ramadan_mode(respx_mock, keyboard):
    rv = frozendict({
        'return_value': httpx.Response(
            200,
            text=orjson.dumps(frozendict({'ok': True, 'result': True})).decode('utf-8'),
        ),
    })
    return respx_mock.get(str(furl('https://api.telegram.org/botfakeToken/sendMessage').add(
        frozendict({
            'text': '\n'.join([
                'Время намаза для г. Kazan (07.03.2024)\n',
                'Иртәнге: 04:30 <i>- Конец сухура</i>',
                'Восход: 05:30',
                'Өйлә: 06:30',
                'Икенде: 07:30',
                'Ахшам: 08:30 <i>- Ифтар</i>',
                'Ястү: 09:30',
            ]),
            'chat_id': '358610865',
            'reply_markup': keyboard,
            'parse_mode': 'html',
        }),
    ))).mock(**rv)


@pytest.fixture
async def users(pgsql, city_factory, user_factory):
    city = await city_factory('e22d9142-a39b-4e99-92f7-2082766f0987', 'Kazan')
    async with pgsql.connect() as conn:
        await conn.execute(
            text('\n'.join([
                'INSERT INTO prayers (prayer_id, name, time, city_id, day)',
                'VALUES (:prayer_id, :prayer_name, :time, :city_id, :day)',
            ])),
            [
                frozendict({
                    'prayer_id': 1,
                    'prayer_name': 'fajr',
                    'time': datetime.time(4, 30),
                    'city_id': 'e22d9142-a39b-4e99-92f7-2082766f0987',
                    'day': datetime.date(2024, 3, 7),
                }),
                frozendict({
                    'prayer_id': 2,
                    'prayer_name': 'sunrise',
                    'time': datetime.time(5, 30),
                    'city_id': 'e22d9142-a39b-4e99-92f7-2082766f0987',
                    'day': datetime.date(2024, 3, 7),
                }),
                frozendict({
                    'prayer_id': 3,
                    'prayer_name': 'dhuhr',
                    'time': datetime.time(6, 30),
                    'city_id': 'e22d9142-a39b-4e99-92f7-2082766f0987',
                    'day': datetime.date(2024, 3, 7),
                }),
                frozendict({
                    'prayer_id': 4,
                    'prayer_name': 'asr',
                    'time': datetime.time(7, 30),
                    'city_id': 'e22d9142-a39b-4e99-92f7-2082766f0987',
                    'day': datetime.date(2024, 3, 7),
                }),
                frozendict({
                    'prayer_id': 5,
                    'prayer_name': 'maghrib',
                    'time': datetime.time(8, 30),
                    'city_id': 'e22d9142-a39b-4e99-92f7-2082766f0987',
                    'day': datetime.date(2024, 3, 7),
                }),
                frozendict({
                    'prayer_id': 6,
                    'prayer_name': "isha'a",
                    'time': datetime.time(9, 30),
                    'city_id': 'e22d9142-a39b-4e99-92f7-2082766f0987',
                    'day': datetime.date(2024, 3, 7),
                }),
            ],
        )
        await conn.commit()
    return [await user_factory(358610865, 2, city)]


@pytest.mark.usefixtures('users')
async def test(pgsql, fake_redis, time_machine, settings_ctor, mock_http_routes, settings):
    time_machine.move_to('2024-03-06')
    # Not secure issue
    settings = settings_ctor(  # noqa: S106
        rabbitmq_host=settings.RABBITMQ_HOST,
        rabbitmq_user='guest',
        # Not secure issue
        rabbitmq_pass='guest',  # noqa: S106
        rabbitmq_vhost='',
        daily_prayers=True,
        admin_chat_ids='358610865',
        ramadan_mode=False,
    )
    await PrayersMailingPublishedEvent(
        TgEmptyAnswer('fakeToken'),
        pgsql,
        settings,
        RabbitmqSink(settings, logger),
        logger,
        fake_redis,
        # JsonDoc incompatible with frozendict
    ).process(JsonDoc({}))  # noqa: FCS100

    assert all(route.called for route in mock_http_routes)


@pytest.mark.usefixtures('users')
async def test_ramadan_mode(pgsql, fake_redis, time_machine, settings_ctor, mock_http_ramadan_mode, settings):
    time_machine.move_to('2024-03-06')
    # Not secure issue
    settings = settings_ctor(  # noqa: S106
        rabbitmq_host=settings.RABBITMQ_HOST,
        rabbitmq_user='guest',
        # Not secure issue
        rabbitmq_pass='guest',  # noqa: S106
        rabbitmq_vhost='',
        daily_prayers=True,
        admin_chat_ids='358610865',
        ramadan_mode=True,
    )
    await PrayersMailingPublishedEvent(
        TgEmptyAnswer('fakeToken'),
        pgsql,
        settings,
        RabbitmqSink(settings, logger),
        logger,
        fake_redis,
        # JsonDoc incompatible with frozendict
    ).process(JsonDoc({}))  # noqa: FCS100

    assert mock_http_ramadan_mode.called

# SPDX-FileCopyrightText: Copyright (c) 2018-2026 Almaz Ilaletdinov <a.ilaletdinov@yandex.ru>
# SPDX-License-Identifier: MIT

import datetime
import uuid
from operator import add
from typing import Final, final, override

import attrs
import orjson
import pytz
from eljson.json import Json
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app_types.fk_async_listable import FkAsyncListable
from app_types.fk_update import FkUpdate
from app_types.logger import LogSink
from exceptions.internal_exceptions import TelegramIntegrationsError
from integrations.tg.sendable_answer import SendableAnswer
from integrations.tg.tg_answers import (
    TgAnswer,
    TgAnswerMarkup,
    TgChatIdAnswer,
    TgHtmlParseAnswer,
    TgMessageAnswer,
    TgTextAnswer,
)
from integrations.tg.tg_chat_id import TgChatId
from services.logged_answer import LoggedAnswer
from services.user_prayer_keyboard import UserPrayersKeyboard
from settings import Settings
from srv.events.recieved_event import ReceivedEvent
from srv.events.sink import Sink
from srv.prayers.fk_prayer_date import FkPrayerDate
from srv.prayers.pg_prayers_info import PgPrayersInfo
from srv.prayers.prayers_text import PrayersText
from srv.prayers.ramadan_prayer_info import RamadanPrayerInfo
from srv.prayers.user_city_id import UserCityId
from srv.users.fk_user import FkUser
from srv.users.pg_updated_users_status import PgUpdatedUsersStatus
from srv.users.updated_users_status_event import UpdatedUsersStatusEvent
from srv.users.user import User

CHAT_ID: Final = 'chat_id'


@final
@attrs.define(frozen=True)
class PrayersMailingPublishedEvent(ReceivedEvent):
    """Обработка события о рассылке времени намаза на следующий день."""

    _empty_answer: TgAnswer
    _pgsql: AsyncEngine
    _settings: Settings
    _events_sink: Sink
    _log_sink: LogSink
    _redis: Redis

    @override
    async def process(self, json_doc: Json) -> None:  # type: ignore[override]
        """Обработка события.

        :param json_doc: Json
        """
        async with self._pgsql.begin() as conn:
            rows = (await conn.execute(
                text('\n'.join([
                    'SELECT u.chat_id',
                    'FROM users AS u',
                    "WHERE u.is_active = 't' {0}".format(
                        'AND u.chat_id IN ({0})'.format(
                            ','.join([str(chat_id) for chat_id in self._settings.ADMIN_CHAT_IDS]),
                        )
                        if self._settings.DAILY_PRAYERS == 'off' else '',
                    ),
                    'ORDER BY u.chat_id',
                ])),
            )).mappings().fetchall()
        unsubscribed_users: list[User] = []
        date = FkPrayerDate(
            add(
                datetime.datetime.now(tz=pytz.timezone('Europe/Moscow')),
                datetime.timedelta(days=1),
            ).date(),
        )
        for active_user in rows:
            await self._iteration(
                TgHtmlParseAnswer(
                    TgAnswerMarkup(
                        TgChatIdAnswer(
                            TgTextAnswer(
                                TgMessageAnswer(self._empty_answer),
                                PrayersText(
                                    RamadanPrayerInfo(
                                        PgPrayersInfo(
                                            self._pgsql,
                                            date,
                                            UserCityId(self._pgsql, active_user[CHAT_ID]),
                                            FkUpdate.empty_ctor(),
                                        ),
                                        self._settings.RAMADAN_MODE,
                                    ),
                                ),
                            ),
                            active_user[CHAT_ID],
                        ),
                        UserPrayersKeyboard(
                            self._pgsql,
                            date,
                            TgChatId(
                                FkUpdate(
                                    orjson.dumps(frozendict(
                                        {'chat': frozendict({'id': active_user[CHAT_ID]})},
                                    )).decode('utf-8'),
                                ),
                            ),
                        ),
                    ),
                ),
                active_user[CHAT_ID],
                unsubscribed_users,
            )
        await UpdatedUsersStatusEvent(
            PgUpdatedUsersStatus(self._pgsql, FkAsyncListable(unsubscribed_users)),
            FkAsyncListable(unsubscribed_users),
            self._events_sink,
        ).update(to=False)

    # Fix it
    async def _iteration(  # noqa: NPM100
        self,
        answer: TgAnswer,
        chat_id: int,
        unsubscribed_users: list[User],
    ) -> None:
        try:
            await LoggedAnswer(
                SendableAnswer(
                    answer,
                    self._log_sink,
                ),
                self._events_sink,
                uuid.uuid4(),
            ).send(FkUpdate.empty_ctor())
        except TelegramIntegrationsError as err:
            error_messages = [
                'chat not found',
                'bot was blocked by the user',
                'user is deactivated',
            ]
            for error_message in error_messages:
                if error_message in str(err):
                    unsubscribed_users.append(FkUser(chat_id, 0, is_active=False))  # noqa: PERF401

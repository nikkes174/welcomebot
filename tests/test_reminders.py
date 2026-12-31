import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

from tgbot.schedule import next_occurrence
from tgbot.store import ReminderStore
from tgbot.worker import ReminderWorker


def utc(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)


class ScheduleTests(unittest.TestCase):
    def test_calendar_schedules_in_bangkok(self):
        after = utc('2024-01-30T04:00:00Z')  # 11:00 local
        cases = [
            ('daily', {'hour': 12, 'minute': 15}, '2024-01-30T05:15:00Z'),
            ('weekly', {'weekday': 0, 'hour': 9, 'minute': 0}, '2024-02-05T02:00:00Z'),
            ('monthly', {'day': 31, 'hour': 9, 'minute': 0}, '2024-01-31T02:00:00Z'),
            ('yearly', {'month': 2, 'day': 29, 'hour': 9, 'minute': 0}, '2024-02-29T02:00:00Z'),
        ]
        for kind, params, expected in cases:
            with self.subTest(kind=kind):
                self.assertEqual(next_occurrence(kind, params, after, 'Asia/Bangkok'), utc(expected))

    def test_short_month_and_non_leap_year(self):
        self.assertEqual(
            next_occurrence('monthly', {'day': 31, 'hour': 10, 'minute': 0},
                            utc('2024-01-31T10:00:00Z'), 'UTC'),
            utc('2024-02-29T10:00:00Z'),
        )
        self.assertEqual(
            next_occurrence('yearly', {'month': 2, 'day': 29, 'hour': 10, 'minute': 0},
                            utc('2024-02-29T10:00:00Z'), 'UTC'),
            utc('2025-02-28T10:00:00Z'),
        )

    def test_intervals_keep_original_anchor_after_downtime(self):
        params = {'interval': 3, 'anchor': '2024-01-01T00:00:00+00:00'}
        self.assertEqual(next_occurrence('hours', params, utc('2024-01-01T10:00:00Z'), 'UTC'),
                         utc('2024-01-01T12:00:00Z'))
        self.assertEqual(next_occurrence('days', params, utc('2024-01-08T01:00:00Z'), 'UTC'),
                         utc('2024-01-10T00:00:00Z'))


class StoreAndWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / 'reminders.sqlite3')
        self.store = ReminderStore(self.path)
        await self.store.init()
        self.now = utc('2024-01-05T12:00:00Z')

    async def create(self, kind='once', params=None, due=None, owner=42):
        return await self.store.create(owner, 'Оплатить сервер', kind, params or {},
                                       due or self.now, 'UTC')

    async def test_timezone_keeps_overdue_and_claim(self):
        rid = await self.create('daily', {'hour': 12, 'minute': 0})
        claim = (await self.store.claim_due(self.now))[0]
        await ReminderStore(self.path).set_timezone(42, 'Europe/Moscow')
        row = await self.store.get(42, rid)
        self.assertEqual(row['due'], self.now)
        self.assertEqual(row['token'], claim['token'])
        bot = AsyncMock()
        # Release the synthetic claim before exercising recovery.
        await self.store.failed(rid, claim['token'], self.now, 0)
        await ReminderWorker(self.store, bot, {42}).tick(self.now)
        bot.send_message.assert_awaited_once()

    async def test_mutations_wait_for_send_acknowledgement(self):
        from datetime import timedelta
        for operation in ('timezone', 'edit', 'pause_resume'):
            with self.subTest(operation=operation):
                rid = await self.create()
                entered, release = asyncio.Event(), asyncio.Event()
                bot = AsyncMock()
                async def send(*args, **kwargs):
                    entered.set()
                    await release.wait()
                bot.send_message.side_effect = send
                worker = ReminderWorker(self.store, bot, {42})
                sending = asyncio.create_task(worker.tick(self.now))
                await asyncio.wait_for(entered.wait(), 2)
                other = ReminderStore(self.path)
                started = asyncio.Event()
                async def mutate():
                    started.set()
                    if operation == 'timezone':
                        await other.set_timezone(42, 'Europe/Moscow')
                    elif operation == 'edit':
                        await other.update(42, rid, 'Edited', 'once', {}, self.now + timedelta(days=1), 'UTC')
                    else:
                        await other.pause(42, rid)
                        await other.resume(42, rid, self.now)
                changing = asyncio.create_task(mutate())
                await started.wait()
                await asyncio.sleep(0)
                self.assertFalse(changing.done())
                release.set()
                await asyncio.wait_for(asyncio.gather(sending, changing), 2)
                await worker.tick(self.now)
                bot.send_message.assert_awaited_once()
                row = await self.store.get(42, rid)
                self.assertEqual(row['last_sent'], self.now)
                if operation == 'edit':
                    self.assertEqual(row['text'], 'Edited')
                    self.assertEqual(row['status'], 'active')
                else:
                    self.assertEqual(row['status'], 'completed')
                await self.store.delete(42, rid)

    async def test_persistence_and_owner_isolation(self):
        rid = await self.create()
        reopened = ReminderStore(self.path)
        await reopened.init()
        self.assertEqual((await reopened.get(42, rid))['text'], 'Оплатить сервер')
        self.assertIsNone(await reopened.get(7, rid))
        self.assertEqual(await reopened.list(7), [])
        await reopened.pause(7, rid)
        await reopened.delete(7, rid)
        self.assertIsNotNone(await reopened.get(42, rid))
        self.assertEqual((await reopened.get(42, rid))['status'], 'active')

    async def test_timezone_is_per_owner_and_validated(self):
        self.assertEqual(await self.store.timezone(42), 'Asia/Bangkok')
        await self.store.set_timezone(42, 'Europe/Moscow')
        self.assertEqual(await self.store.timezone(42), 'Europe/Moscow')
        self.assertEqual(await self.store.timezone(7), 'Asia/Bangkok')
        with self.assertRaises((KeyError, ValueError)):
            await self.store.set_timezone(42, '../../invalid')
        self.assertEqual(await self.store.timezone(42), 'Europe/Moscow')

    async def test_cross_owner_update_and_resume_do_not_modify_record(self):
        rid = await self.create()
        await self.store.pause(42, rid)
        await self.store.update(7, rid, 'Чужая задача', 'once', {}, self.now, 'UTC')
        await self.store.resume(7, rid, self.now)
        row = await self.store.get(42, rid)
        self.assertEqual(row['text'], 'Оплатить сервер')
        self.assertEqual(row['status'], 'paused')

    async def test_edit_pause_resume_delete(self):
        rid = await self.create()
        later = utc('2024-01-06T12:00:00Z')
        await self.store.update(42, rid, 'Новая задача', 'daily', {'hour': 12, 'minute': 0}, later, 'UTC')
        self.assertEqual((await self.store.get(42, rid))['text'], 'Новая задача')
        await self.store.pause(42, rid)
        self.assertEqual((await self.store.get(42, rid))['status'], 'paused')
        self.assertEqual(await self.store.claim_due(later), [])
        await self.store.resume(42, rid, self.now)
        self.assertEqual((await self.store.get(42, rid))['status'], 'active')
        await self.store.delete(42, rid)
        self.assertIsNone(await self.store.get(42, rid))

    async def test_concurrent_claims_and_expired_lease(self):
        await self.create()
        first, second = await asyncio.gather(self.store.claim_due(self.now), self.store.claim_due(self.now))
        self.assertEqual(len(first) + len(second), 1)
        self.assertEqual(await self.store.claim_due(self.now), [])
        from datetime import timedelta
        self.assertEqual(len(await self.store.claim_due(self.now + timedelta(seconds=121))), 1)

    async def test_once_sent_only_once_even_after_restart(self):
        rid = await self.create()
        bot = AsyncMock()
        worker = ReminderWorker(self.store, bot, {42})
        await worker.tick(self.now)
        reopened = ReminderStore(self.path)
        await reopened.init()
        await ReminderWorker(reopened, bot, {42}).tick(self.now)
        self.assertEqual(bot.send_message.await_count, 1)
        self.assertEqual((await reopened.get(42, rid))['status'], 'completed')

    async def test_missed_periodic_sends_once_and_advances(self):
        rid = await self.create('daily', {'hour': 12, 'minute': 0}, utc('2024-01-01T12:00:00Z'))
        bot = AsyncMock()
        worker = ReminderWorker(self.store, bot, {42})
        await worker.tick(self.now)
        await worker.tick(self.now)
        self.assertEqual(bot.send_message.await_count, 1)
        row = await self.store.get(42, rid)
        self.assertEqual(row['due'], utc('2024-01-06T12:00:00Z'))
        self.assertIsNotNone(row['last_sent'])

    async def test_revoked_admin_is_paused_without_sending(self):
        rid = await self.create()
        bot = AsyncMock()
        await ReminderWorker(self.store, bot, set()).tick(self.now)
        bot.send_message.assert_not_awaited()
        self.assertEqual((await self.store.get(42, rid))['status'], 'paused')

    async def test_pause_invalidates_claim(self):
        rid = await self.create()
        claim = (await self.store.claim_due(self.now))[0]
        await self.store.pause(42, rid)
        self.assertFalse(await self.store.current(rid, claim['token']))

    async def test_failed_delivery_retries_without_immediate_duplicate(self):
        from datetime import timedelta
        await self.create()
        bot = AsyncMock()
        bot.send_message.side_effect = [RuntimeError('temporary failure'), None]
        worker = ReminderWorker(self.store, bot, {42})
        await worker.tick(self.now)
        await worker.tick(self.now)
        self.assertEqual(bot.send_message.await_count, 1)
        await worker.tick(self.now + timedelta(seconds=61))
        self.assertEqual(bot.send_message.await_count, 2)


if __name__ == '__main__':
    unittest.main()

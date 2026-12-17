import asyncio
import json
import unittest
from unittest.mock import patch

from app.core import events as event_module
from app.core.events import _task_queues, emit_event, event_generator


class TaskEventBroadcastTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        _task_queues.clear()

    async def test_two_listeners_both_receive_completion_and_are_removed(self):
        first = event_generator("broadcast", initial_data={"status": "transcribing"})
        second = event_generator("broadcast", initial_data={"status": "transcribing"})
        await anext(first)
        await anext(second)
        self.assertEqual(len(_task_queues["broadcast"]), 2)

        emit_event("broadcast", {"status": "transcribed", "progress_percent": 100})
        events = await asyncio.gather(anext(first), anext(second))
        self.assertEqual(
            [json.loads(event.removeprefix("data: "))["status"] for event in events],
            ["transcribed", "transcribed"],
        )
        await first.aclose()
        await second.aclose()
        self.assertNotIn("broadcast", _task_queues)

    async def test_reconnect_gets_current_terminal_state_without_stealing_future_run(self):
        stream = event_generator("reconnected", initial_data={
            "status": "transcribed", "progress_percent": 100,
        })
        event = await anext(stream)
        self.assertEqual(json.loads(event.removeprefix("data: "))["status"], "transcribed")
        emit_event("reconnected", {"status": "pipeline_translating", "progress_percent": 40})
        next_event = await anext(stream)
        self.assertEqual(
            json.loads(next_event.removeprefix("data: "))["status"],
            "pipeline_translating",
        )
        await stream.aclose()
        self.assertNotIn("reconnected", _task_queues)

    async def test_worker_thread_event_reaches_each_listener(self):
        first = event_generator("worker", initial_data={"status": "pipeline_dubbing"})
        second = event_generator("worker", initial_data={"status": "pipeline_dubbing"})
        await anext(first)
        await anext(second)
        await asyncio.to_thread(emit_event, "worker", {"status": "completed"})
        events = await asyncio.gather(anext(first), anext(second))
        self.assertTrue(all('"completed"' in event for event in events))
        await first.aclose()
        await second.aclose()

    async def test_full_subscriber_queues_replace_stale_progress_with_terminal(self):
        with patch.object(event_module.settings, "SSE_QUEUE_MAXSIZE", 1):
            first = event_generator("saturated", initial_data={"status": "translating"})
            second = event_generator("saturated", initial_data={"status": "translating"})
            await anext(first)
            await anext(second)

            emit_event("saturated", {"status": "translating", "state_revision": 2})
            emit_event("saturated", {"status": "completed", "state_revision": 3})

            payloads = await asyncio.gather(anext(first), anext(second))
            self.assertTrue(all('"status": "completed"' in payload for payload in payloads))
            with self.assertRaises(StopAsyncIteration):
                await anext(first)
            self.assertIn("saturated", _task_queues)
            with self.assertRaises(StopAsyncIteration):
                await anext(second)
            self.assertNotIn("saturated", _task_queues)

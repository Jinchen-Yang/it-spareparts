"""Production startup gate, without Docker or a database."""

import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

PROD = Path(__file__).resolve().parents[1] / "prod"
with patch.object(sys, "path", [str(PROD), *sys.path]):
    from release import worker_gate as gate


SHA = "ab" * 20
PERMIT = (SHA + "\n").encode()


class TaskGateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.marker = Path(temp.name) / "enabled"
        for change in (
            patch.object(gate, "MARKER", self.marker),
            patch.object(gate, "POLL_SECONDS", 0.005),
            patch.dict(os.environ, {"ITSP_TASK_RELEASE": SHA}),
        ):
            change.start()
            self.addCleanup(change.stop)

    def test_only_a_regular_file_containing_the_exact_release_grants_startup(self):
        self.assertFalse(gate.enabled(PERMIT))
        for payload in (b"", SHA.encode(), PERMIT.upper(), b"b" * 40 + b"\n",
                        PERMIT + b"\n", SHA.encode() + b"\r\n"):
            with self.subTest(payload=payload):
                self.marker.write_bytes(payload)
                self.assertFalse(gate.enabled(PERMIT))
        self.marker.write_bytes(PERMIT)
        self.assertTrue(gate.enabled(PERMIT))
        self.marker.unlink()
        self.marker.mkdir()
        self.assertFalse(gate.enabled(PERMIT))

    @unittest.skipIf(os.name == "nt", "POSIX deployment filesystem")
    def test_no_link_to_another_releases_permit(self):
        foreign = self.marker.with_name("another")
        foreign.write_bytes(PERMIT)
        self.marker.symlink_to(foreign)
        self.assertFalse(gate.enabled(PERMIT))
        self.marker.unlink()
        self.marker.hardlink_to(foreign)
        self.assertFalse(gate.enabled(PERMIT))

    def test_missing_or_invalid_pin_and_missing_mount_fail_closed(self):
        for value in (None, "", SHA[:-1], SHA.upper(), SHA + "\n", "g" * 40):
            with self.subTest(value=value), patch.dict(os.environ):
                os.environ.pop("ITSP_TASK_RELEASE", None)
                if value is not None:
                    os.environ["ITSP_TASK_RELEASE"] = value
                with self.assertRaises(RuntimeError):
                    gate.expected_marker()
        with patch.object(gate, "MARKER", self.marker / "enabled"), self.assertRaises(RuntimeError):
            gate.expected_marker()

    def test_each_worker_waits_before_importing_application(self):
        for module in ("app.worker", "app.agents.worker", "app.xgj.open_worker", "app.nocodb_worker"):
            self.marker.unlink(missing_ok=True)
            writes = iter((b"b" * 40 + b"\n", PERMIT))

            def advance(_):
                execute.assert_not_called()
                self.marker.write_bytes(next(writes))

            with (
                self.subTest(module=module),
                patch.object(gate.os, "execv") as execute,
                patch.object(gate.time, "sleep", side_effect=advance) as sleep,
            ):
                gate.run(["python", "-m", module])
                self.assertEqual(sleep.call_count, 2)
                execute.assert_called_once_with(sys.executable, [sys.executable, "-m", module])

    def test_unsupported_commands_rejected(self):
        self.marker.write_bytes(PERMIT)
        for args in ([], ["python", "-m", "other"], ["python", "-c", "app.worker"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                gate.run(args)

    def test_stop_during_wait_exits_without_starting_worker(self):
        with (
            patch.object(gate.os, "execv") as execute,
            patch.object(gate.time, "sleep", side_effect=lambda _: gate._terminate(15, None)),
            self.assertRaises(SystemExit),
        ):
            gate.run(["python", "-m", "app.worker"])
        execute.assert_not_called()

    async def test_pending_shutdown_activation_and_restart(self):
        started = asyncio.Event()
        events = []

        @asynccontextmanager
        async def tasks():
            events.append("start")
            started.set()
            try:
                yield
            finally:
                events.append("close")

        async with gate.gated_tasks(tasks()):
            await asyncio.sleep(0.02)
        self.assertEqual(events, [])
        self.marker.write_bytes(b"a" * 40 + b"\n")
        async with gate.gated_tasks(tasks()):
            await asyncio.sleep(0.02)
            self.assertEqual(events, [])
            self.marker.write_bytes(PERMIT)
            await asyncio.wait_for(started.wait(), timeout=1)
            await asyncio.sleep(0.02)
            self.assertEqual(events, ["start"])
        self.assertEqual(events, ["start", "close"])
        async with gate.gated_tasks(tasks()):
            self.assertEqual(events, ["start", "close", "start"])
        self.assertEqual(events, ["start", "close", "start", "close"])

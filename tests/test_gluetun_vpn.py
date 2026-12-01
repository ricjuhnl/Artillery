import ast
import json
import logging
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Optional
from unittest.mock import patch
from urllib.parse import urlparse


SOURCE = Path(__file__).resolve().parents[1] / "app.py"
TREE = ast.parse(SOURCE.read_text(encoding="utf-8"))


def _load_vpn_helpers(config_file: str):
    ns = {
        "os": os,
        "json": json,
        "re": re,
        "time": time,
        "threading": threading,
        "urllib": __import__("urllib.request"),
        "urlparse": urlparse,
        "Optional": Optional,
        "app": type("FakeApp", (), {"logger": logging.getLogger("test.gluetun")})(),
        "read_text": lambda p: Path(p).read_text(encoding="utf-8") if os.path.exists(p) else None,
        "write_text": lambda p, c: (Path(p).parent.mkdir(parents=True, exist_ok=True), Path(p).write_text(c, encoding="utf-8")),
        "GLUETUN_CONFIG_FILE": config_file,
        "GLUETUN_DEFAULT_URL": "http://127.0.0.1:8000",
        "GLUETUN_DEFAULT_API_KEY": "",
        "GLUETUN_AUTO_RECONNECT_DEFAULT": False,
        "GLUETUN_RECONNECT_COOLDOWN": 60,
        "GLUETUN_RECONNECT_TIMEOUT": 20,
        "_GLUETUN_LOCK": threading.Lock(),
        "_GLUETUN_LAST_RECONNECT": 0.0,
        "_HOTLEAK_429_RE": re.compile(
            r"Artillery: HTTP 429 on a Hotleak video"
            r"|HTTP(?:\s+Error|\s+status(?:\s+code)?)?[\s:]+429\b"
            r"|\b429\s*:\s*Too Many Requests",
            re.IGNORECASE,
        ),
        "_task_cond": threading.Condition(threading.Lock()),
        "_task_max_concurrent": 5,
        "_tasks_running": 0,
        "_tasks_queued": 0,
        "_vpn_reconnecting": False,
        "_vpn_reconnect_pending": False,
    }
    wanted = {
        "_normalize_gluetun_url",
        "_load_gluetun_config",
        "_save_gluetun_config",
        "_gluetun_request",
        "_gluetun_public_ip",
        "_gluetun_reconnect",
        "_run_hit_hotleak_429",
        "_gluetun_reconnect_after_drain",
        "_schedule_gluetun_reconnect",
        "_acquire_task_slot",
        "_release_task_slot",
    }
    for node in TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"), ns)
    return ns


class _FakeResponse:
    def __init__(self, body: dict):
        self._raw = json.dumps(body).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class StreamSleepDefaultTests(unittest.TestCase):
    def test_stream_video_sleep_default_is_15(self):
        text = SOURCE.read_text(encoding="utf-8")
        self.assertIn('os.environ.get("ARTILLERY_STREAM_VIDEO_SLEEP", "15")', text)


class GluetunVpnTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmp.name, "gluetun.json")
        self.ns = _load_vpn_helpers(self.cfg_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_normalize_and_persist_config(self):
        self.assertEqual(self.ns["_normalize_gluetun_url"]("http://127.0.0.1:8000/"), "http://127.0.0.1:8000")
        with self.assertRaises(ValueError):
            self.ns["_normalize_gluetun_url"]("ftp://127.0.0.1:8000")
        with self.assertRaises(ValueError):
            self.ns["_normalize_gluetun_url"]("not-a-url")

        saved = self.ns["_save_gluetun_config"](True, "http://gluetun:8000/", "secret-key")
        self.assertEqual(saved, {"enabled": True, "url": "http://gluetun:8000", "api_key": "secret-key"})
        loaded = self.ns["_load_gluetun_config"]()
        self.assertEqual(loaded, saved)

    def test_reconnect_cycles_status_and_sends_api_key(self):
        self.ns["_save_gluetun_config"](True, "http://127.0.0.1:8000", "my-key")
        calls = []
        ip_responses = iter([
            {"public_ip": "1.1.1.1"},
            {"public_ip": ""},
            {"public_ip": "2.2.2.2", "country": "Netherlands", "city": "Amsterdam"},
        ])

        def fake_urlopen(req, timeout=10):
            calls.append((req.get_method(), req.full_url, req.get_header("X-api-key"),
                          json.loads(req.data.decode("utf-8")) if req.data else None))
            if req.full_url.endswith("/v1/publicip/ip"):
                return _FakeResponse(next(ip_responses))
            return _FakeResponse({"outcome": "ok"})

        with patch.object(urllib.request, "urlopen", side_effect=fake_urlopen), \
                patch.object(time, "sleep", return_value=None):
            res = self.ns["_gluetun_reconnect"](reason="Hotleak HTTP 429", wait_timeout=10, force=False)
            self.assertTrue(res["ok"])
            self.assertEqual(res["old_ip"], "1.1.1.1")
            self.assertEqual(res["new_ip"], "2.2.2.2")
            self.assertTrue(res["changed"])
            self.assertEqual(res["city"], "Amsterdam")

            # Immediate automatic call respects cooldown.
            skipped = self.ns["_gluetun_reconnect"](reason="Hotleak HTTP 429", wait_timeout=10, force=False)
            self.assertTrue(skipped["skipped"])
            self.assertEqual(skipped["reason"], "cooldown")

        self.assertEqual(
            [(m, u, k, p) for m, u, k, p in calls[:3]],
            [
                ("GET", "http://127.0.0.1:8000/v1/publicip/ip", "my-key", None),
                ("PUT", "http://127.0.0.1:8000/v1/vpn/status", "my-key", {"status": "stopped"}),
                ("PUT", "http://127.0.0.1:8000/v1/vpn/status", "my-key", {"status": "running"}),
            ],
        )

    def test_429_detection_respects_log_offset(self):
        log_path = os.path.join(self.tmp.name, "logs.txt")
        Path(log_path).write_text("old run: HTTP Error 429: Too Many Requests\n", encoding="utf-8")
        offset = os.path.getsize(log_path)
        with open(log_path, "a", encoding="utf-8") as fp:
            fp.write("new run: Task finished successfully.\n")
        self.assertFalse(self.ns["_run_hit_hotleak_429"](log_path, offset))
        with open(log_path, "a", encoding="utf-8") as fp:
            fp.write("[download][warning] Artillery: HTTP 429 on a Hotleak video; skipping.\n")
        self.assertTrue(self.ns["_run_hit_hotleak_429"](log_path, offset))

    def test_auto_reconnect_waits_for_inflight_tasks_and_holds_new_ones(self):
        self.ns["_save_gluetun_config"](True, "http://127.0.0.1:8000", "")
        log_path = os.path.join(self.tmp.name, "task.log")
        Path(log_path).write_text("run log\n", encoding="utf-8")

        events = []
        reconnect_started = threading.Event()
        allow_reconnect_finish = threading.Event()

        def fake_reconnect(reason="manual", wait_timeout=None, force=False):
            events.append("reconnect_start")
            reconnect_started.set()
            allow_reconnect_finish.wait(timeout=5)
            events.append("reconnect_end")
            return {"ok": True, "old_ip": "1.1.1.1", "new_ip": "3.3.3.3", "changed": True, "country": "SE", "city": "Stockholm"}

        self.ns["_gluetun_reconnect"] = fake_reconnect

        # Two tasks currently running: hotleak task + another in-flight task.
        self.ns["_acquire_task_slot"]()
        self.ns["_acquire_task_slot"]()
        self.assertEqual(self.ns["_tasks_running"], 2)

        # Hotleak task finishes with 429 -> schedules VPN reconnect, but must wait for task #2.
        self.ns["_release_task_slot"](reconnect_vpn_reason="Hotleak HTTP 429", reconnect_log_path=log_path)
        time.sleep(0.05)
        self.assertTrue(self.ns["_vpn_reconnecting"])
        self.assertFalse(reconnect_started.is_set())

        # A third task queued now must wait until VPN reconnect completes.
        task3_started = threading.Event()

        def task3():
            self.ns["_acquire_task_slot"]()
            events.append("task3_acquired")
            task3_started.set()
            self.ns["_release_task_slot"]()

        t3 = threading.Thread(target=task3, daemon=True)
        t3.start()
        time.sleep(0.05)
        self.assertFalse(task3_started.is_set())

        # Finish task #2 -> reconnect starts now.
        events.append("task2_done")
        self.ns["_release_task_slot"]()
        self.assertTrue(reconnect_started.wait(timeout=2))
        self.assertFalse(task3_started.is_set())

        # Let reconnect finish -> task #3 acquires slot.
        allow_reconnect_finish.set()
        self.assertTrue(task3_started.wait(timeout=2))
        t3.join(timeout=2)

        self.assertEqual(events, ["task2_done", "reconnect_start", "reconnect_end", "task3_acquired"])
        self.assertFalse(self.ns["_vpn_reconnecting"])
        self.assertIn("1.1.1.1 -> 3.3.3.3", Path(log_path).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

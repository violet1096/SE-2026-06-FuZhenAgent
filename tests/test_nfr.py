"""非功能测试（NFR-01～NFR-06 实测）。

结果写入 logs/nfr_result.json，报告第 3.4 节直接引用这些实测值。
"""
from __future__ import annotations

import json
import statistics
import sys
import threading
import time
import unittest
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import server as srv  # noqa: E402
from app import tools  # noqa: E402

PORT = 8124
BASE = f"http://127.0.0.1:{PORT}"
RESULT = ROOT / "logs" / "nfr_result.json"
_httpd = None


def setUpModule():
    global _httpd
    _httpd = ThreadingHTTPServer(("127.0.0.1", PORT), srv.Handler)
    threading.Thread(target=_httpd.serve_forever, daemon=True).start()


def tearDownModule():
    if _httpd:
        _httpd.shutdown()
    RESULT.parent.mkdir(exist_ok=True)
    RESULT.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")


RESULTS: dict = {}


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    if not s:
        return 0.0
    k = max(0, min(len(s) - 1, int(round((p / 100) * (len(s) - 1)))))
    return s[k]


def days_free(hid: str, did: str, times=("08:30",), n: int = 21):
    out = []
    for i in range(1, n):
        d = date.today() + timedelta(days=i)
        r = tools.appointment_query(hid, did, d)
        if not r["available"]:
            continue
        if not set(times) <= {s["time"] for s in r["slots"]}:
            continue
        if any(tools.calendar_conflict("U01", d, t)["conflict"] for t in times):
            continue
        out.append(d)
    return out


HAPPY = ["去第一人民医院", "心内科", None, "08:30", "需要", "女儿", "要", "打车",
         "就这样办", "确认办理"]


class TestNonFunctional(unittest.TestCase):
    # NFR-01 单轮响应时间 P95 ≤ 1000ms
    def test_nfr01_latency(self):
        lat = []
        for i in range(60):
            sid = f"nfr01-{i}"
            t0 = time.perf_counter()
            post("/api/chat", {"session_id": sid, "text": "我要去第一人民医院复诊"})
            lat.append((time.perf_counter() - t0) * 1000)
        RESULTS["nfr01"] = {
            "samples": len(lat), "p50_ms": round(statistics.median(lat), 2),
            "p95_ms": round(pct(lat, 95), 2), "max_ms": round(max(lat), 2),
            "avg_ms": round(statistics.mean(lat), 2), "limit_ms": 1000, "pass": pct(lat, 95) <= 1000,
        }
        self.assertLessEqual(pct(lat, 95), 1000)

    # NFR-02 20 并发用户，错误率 0，P95 ≤ 2000ms
    def test_nfr02_concurrency(self):
        d = days_free("H01", "D01")[0]
        lat, errors = [], []

        def one(i: int):
            sid = f"nfr02-{i}"
            try:
                t0 = time.perf_counter()
                for step in ("去第一人民医院", "心内科", f"{d.month}月{d.day}日"):
                    post("/api/chat", {"session_id": sid, "text": step})
                lat.append((time.perf_counter() - t0) * 1000)
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=20) as ex:
            list(ex.map(one, range(20)))
        total = time.perf_counter() - t0
        RESULTS["nfr02"] = {
            "users": 20, "rounds_per_user": 3, "requests": 60,
            "wall_s": round(total, 3), "errors": len(errors),
            "p50_ms": round(statistics.median(lat), 2),
            "p95_ms": round(pct(lat, 95), 2), "max_ms": round(max(lat), 2),
            "throughput_rps": round(60 / total, 1), "limit_p95_ms": 2000,
            "pass": len(errors) == 0 and pct(lat, 95) <= 2000,
        }
        self.assertEqual(errors, [])
        self.assertLessEqual(pct(lat, 95), 2000)

    # NFR-04 未确认不产生任何预约副作用
    def test_nfr04_no_side_effect_before_confirm(self):
        d = days_free("H01", "D01")[0]
        sid = "nfr04"
        for step in ("去第一人民医院", "心内科", f"{d.month}月{d.day}日", "08:30",
                     "需要", "女儿", "要", "打车", "就这样办"):
            out = post("/api/chat", {"session_id": sid, "text": step})
        self.assertEqual(out["state"], "CONFIRM")
        self.assertIsNone(out["card"])
        self.assertIsNone(out.get("booking_no"))
        RESULTS["nfr04"] = {"state_before_confirm": out["state"], "card": None,
                            "pass": out["card"] is None}

        out2 = post("/api/chat", {"session_id": sid, "text": "先不办"})
        self.assertEqual(out2["state"], "PLAN")
        self.assertIsNone(out2["card"])

    # NFR-05 日志不含完整手机号与全名
    def test_nfr05_privacy_in_logs(self):
        log = (ROOT / "logs" / "access.log").read_text(encoding="utf-8", errors="ignore")
        leaked = [x for x in ("138", "139", "135****", "张桂芝", "张丽") if x in log]
        RESULTS["nfr05"] = {"log_lines": log.count("\n"), "leaked": leaked,
                            "pass": not leaked}
        self.assertEqual(leaked, [])

    # NFR-06 一次完整办理的对话轮数 ≤ 10
    def test_nfr06_turns_to_finish(self):
        d = days_free("H01", "D01")[0]
        sid = "nfr06"
        steps = [s if s else f"{d.month}月{d.day}日" for s in HAPPY]
        out = None
        for i, step in enumerate(steps, 1):
            out = post("/api/chat", {"session_id": sid, "text": step})
            if out["state"] == "DONE":
                break
        RESULTS["nfr06"] = {"turns": i, "limit": 10, "state": out["state"],
                            "pass": i <= 10 and out["state"] == "DONE"}
        self.assertEqual(out["state"], "DONE")
        self.assertLessEqual(i, 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
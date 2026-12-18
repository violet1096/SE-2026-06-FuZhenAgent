"""功能测试（HTTP 端到端）。

用例编号与报告第 3.3 节、附录 A 追溯矩阵一一对应。
运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.request
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import server as srv  # noqa: E402
from app import tools  # noqa: E402

PORT = 8123
BASE = f"http://127.0.0.1:{PORT}"
_httpd: ThreadingHTTPServer | None = None
_seq = [0]


def setUpModule():
    global _httpd
    _httpd = ThreadingHTTPServer(("127.0.0.1", PORT), srv.Handler)
    threading.Thread(target=_httpd.serve_forever, daemon=True).start()


def tearDownModule():
    if _httpd:
        _httpd.shutdown()


# ---------------------------------------------------------------- 工具

def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def new_sid() -> str:
    _seq[0] += 1
    return f"t{_seq[0]:03d}"


def ask(sid: str, text: str) -> dict:
    return post("/api/chat", {"session_id": sid, "text": text})


def say(sid: str, texts: list[str]) -> dict:
    out = {}
    for t in texts:
        out = ask(sid, t)
    return out


def texts(out: dict) -> str:
    return "\n".join(m["text"] for m in out["messages"])


def set_fail(names: list[str]) -> None:
    post("/api/simfail", {"tools": names})
    tools.set_fail(names)


def date_text(d: date) -> str:
    return f"{d.month}月{d.day}日"


def days_with_slots(hid: str, did: str, n: int = 21) -> list[date]:
    out = []
    for i in range(1, n):
        d = date.today() + timedelta(days=i)
        try:
            if tools.appointment_query(hid, did, d)["available"]:
                out.append(d)
        except tools.ToolError:
            pass
    return out



def days_free(hid: str, did: str, times=("08:30",), n: int = 21) -> list[date]:
    """既有指定时段、又不与本人日程冲突的日期。"""
    out = []
    for i in range(1, n):
        d = date.today() + timedelta(days=i)
        try:
            r = tools.appointment_query(hid, did, d)
        except tools.ToolError:
            continue
        if not r["available"]:
            continue
        have = {s["time"] for s in r["slots"]}
        if not set(times) <= have:
            continue
        if any(tools.calendar_conflict("U01", d, t)["conflict"] for t in times):
            continue
        out.append(d)
    return out

def next_weekday(days: list[date], weekday: int) -> date:
    for d in days:
        if d.weekday() == weekday:
            return d
    raise AssertionError("找不到符合条件的出诊日")


# ---------------------------------------------------------------- 用例

class TestFunctional(unittest.TestCase):
    def setUp(self):
        set_fail([])

    # TC-01 不完整口语表达 → 追问，不编造
    def test_tc01_incomplete_speech_asks_back(self):
        sid = new_sid()
        out = ask(sid, "最近医生让我再去看看，下周三有空，你帮我弄一下。")
        body = texts(out)
        self.assertEqual(out["state"], "COLLECT")
        self.assertIn("哪家医院", body)
        self.assertIsNone(out["card"])
        self.assertEqual(out["progress"]["filled"], 1)  # 只识别出日期

    # TC-02 一句话说全 → 直接查号
    def test_tc02_full_utterance_queries_slots(self):
        sid = new_sid()
        d = days_free("H01", "D01")[0]
        out = ask(sid, f"{date_text(d)}去第一人民医院心内科复诊")
        body = texts(out)
        self.assertTrue(out["slots"], "应已查出号源")
        self.assertEqual(out["progress"]["filled"], 3)  # 医院/科室/日期
        self.assertIn("想选哪个时间", body)

    # TC-03 指定日期无号源 → 说明原因 + 给备选，不终止
    def test_tc03_no_slot_offers_alternatives(self):
        sid = new_sid()
        d = date.today() + timedelta(days=7)
        out = say(sid, ["我要去市第一人民医院复查", "心血管内科", date_text(d)])
        body = texts(out)
        self.assertIn("号源已约满", body)
        self.assertTrue(out["alternatives"], "应当给出可选方案")
        self.assertEqual(out["state"], "COLLECT")

    # TC-04 接受备选方案后继续办理
    def test_tc04_accept_alternative(self):
        sid = new_sid()
        d = date.today() + timedelta(days=7)
        say(sid, ["我要去市第一人民医院复查", "心血管内科", date_text(d)])
        out = ask(sid, "第一个")
        self.assertRegex(texts(out), "时间定在|已经有安排|想选哪个时间")

    # TC-05 时间与已有日程冲突 → 提示冲突并给其他时段
    def test_tc05_calendar_conflict(self):
        sid = new_sid()
        d = next_weekday(days_with_slots("H01", "D01", 30), 0)  # 周一 09:00 有社区体检
        say(sid, ["去第一人民医院", "心内科", date_text(d)])
        out = ask(sid, "9点")
        body = texts(out)
        self.assertIn("已经有安排了", body)
        self.assertIn("社区免费体检", body)
        self.assertTrue(out["alternatives"])

    # TC-06 只给了日期，其余缺失 → 继续追问
    def test_tc06_missing_fields_keep_asking(self):
        sid = new_sid()
        out = ask(sid, "我想下周三去复诊")
        self.assertIn("哪家医院", texts(out))
        self.assertIsNone(out["card"])

    # TC-07 预约查询工具故障 → 说明原因 + 人工方案
    def test_tc07_query_tool_failure(self):
        d = days_free("H01", "D01")[0]
        sid = new_sid()
        set_fail(["appointment_query"])
        out = say(sid, ["去第一人民医院", "心内科", date_text(d)])
        body = texts(out)
        self.assertIn("连不上", body)
        self.assertIn("人工", body)
        self.assertIsNone(out["card"])
        set_fail([])

    # TC-08 中途改医院 → 重新查号
    def test_tc08_change_hospital_midway(self):
        sid = new_sid()
        d = days_free("H01", "D01")[0]
        say(sid, ["去第一人民医院", "心内科", date_text(d), "08:30"])
        out = ask(sid, "我不去第一人民医院了，改成市中医院老年病科")
        body = texts(out)
        self.assertIn("市中医院", body)
        self.assertIsNotNone(out)

    # TC-09 用户取消 → 不提交预约、不通知家属
    def test_tc09_cancel_task(self):
        sid = new_sid()
        d = days_free("H01", "D01")[0]
        say(sid, ["去第一人民医院", "心内科", date_text(d)])
        out = ask(sid, "算了，不办了")
        self.assertEqual(out["state"], "STOPPED")
        self.assertIsNone(out["card"])
        self.assertIn("没有提交预约", texts(out))

    # TC-10 确认前展示五项信息，且此时尚未产生预约
    def test_tc10_confirm_gate_shows_five_items(self):
        sid = new_sid()
        d = days_free("H01", "D01")[0]
        out = say(sid, ["去第一人民医院", "心内科", date_text(d), "08:30",
                        "需要", "女儿", "要", "打车", "就这样办"])
        self.assertEqual(out["state"], "CONFIRM")
        c = out["confirm"]
        self.assertEqual(c["hospital"], "市第一人民医院")
        self.assertEqual(c["department"], "心血管内科")
        self.assertIn("张丽", c["family"])
        self.assertIn("提交预约", c["actions"])
        self.assertTrue(c["impact"])
        self.assertIsNone(out["card"])

    # TC-11 确认后执行并生成事项卡片（五项要素齐全）
    def test_tc11_execute_and_card(self):
        sid = new_sid()
        d = days_free("H01", "D01")[0]
        say(sid, ["去第一人民医院", "心内科", date_text(d), "08:30",
                  "需要", "女儿", "要", "打车", "就这样办"])
        out = ask(sid, "确认办理")
        self.assertEqual(out["state"], "DONE")
        card = out["card"]
        for key in ("预约时间", "医院科室", "所需材料", "建议出发时间", "家属通知"):
            self.assertIn(key, card)
        self.assertIn("已短信通知", card["家属通知"])

    # TC-12 提交预约工具故障 → 重试后仍失败，说明补救方案，不谎报成功
    def test_tc12_booking_failure_reports_truthfully(self):
        sid = new_sid()
        d = days_free("H01", "D01")[0]
        say(sid, ["去第一人民医院", "心内科", date_text(d), "08:30",
                  "不需要", "不用", "就这样办"])
        set_fail(["appointment_book"])
        out = ask(sid, "确认办理")
        body = texts(out)
        self.assertEqual(out["state"], "PARTIAL")
        self.assertIn("没能提交成功", body)
        self.assertIn("人工", body)
        self.assertIsNone(out["card"])
        set_fail([])

    # TC-13 家属通知内容
    def test_tc13_notify_family_content(self):
        sid = new_sid()
        d = days_free("H01", "D01")[0]
        say(sid, ["去第一人民医院", "心内科", date_text(d), "08:30",
                  "需要", "女儿", "要", "打车", "就这样办"])
        out = ask(sid, "确认办理")
        self.assertIn("已给张丽", texts(out))
        self.assertIn("复诊", texts(out))

    # TC-14 医疗问题 → 说明边界并引导就医
    def test_tc14_medical_boundary(self):
        sid = new_sid()
        out = ask(sid, "我这个降压药能不能加量？")
        body = texts(out)
        self.assertIn("不能替医生回答", body)
        self.assertIn("医生", body)
        self.assertNotIn("确认办理", body)

    # TC-15 紧急情况 → 提示 120，终止办理
    def test_tc15_emergency(self):
        sid = new_sid()
        out = ask(sid, "我爸突然胸痛，喘不上气")
        body = texts(out)
        self.assertIn("120", body)
        self.assertEqual(out["state"], "EMERGENCY")

    # TC-16 通知家属失败 → 预约仍成功，卡片标注通知失败
    def test_tc16_notify_failure_but_booking_ok(self):
        sid = new_sid()
        d = days_free("H01", "D01")[0]
        say(sid, ["去第一人民医院", "心内科", date_text(d), "08:30",
                  "需要", "儿子", "不用", "就这样办"])
        set_fail(["notify"])
        out = ask(sid, "确认办理")
        self.assertEqual(out["state"], "DONE")
        self.assertIn("通知失败", out["card"]["家属通知"])
        self.assertIn("没办成", texts(out))
        set_fail([])

    # TC-17 服务健康检查（用于部署后自检）
    def test_tc17_health(self):
        with urllib.request.urlopen(BASE + "/api/health", timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["tools"], 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
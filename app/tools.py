"""模拟工具层。

四类工具全部为本地模拟实现，不连接真实医院、地图或短信平台，
接口形状按真实服务设计，便于将来替换为真实接口。

  appointment_query / appointment_book   预约查询与提交
  calendar_query / calendar_create       日程查询与提醒创建
  travel_plan                            出行规划
  notify_family                          家属通知

任一工具可通过环境变量 SIM_FAIL=appointment,calendar 注入故障，
用于测试"模拟工具调用失败"这一异常场景（见第 3 章 TC-12）。
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


# 测试钩子：由 /api/simfail 动态写入，用于复现"模拟工具调用失败"
FAIL_TOOLS: set[str] = set()


def set_fail(names: list[str]) -> None:
    FAIL_TOOLS.clear()
    FAIL_TOOLS.update(str(n) for n in names)


class ToolError(Exception):
    """工具调用失败。上层捕获后向用户说明原因并给出可选方案。"""

    def __init__(self, tool: str, message: str):
        super().__init__(f"[{tool}] {message}")
        self.tool = tool
        self.message = message


def _load(name: str) -> dict:
    with open(DATA_DIR / name, encoding="utf-8") as f:
        return json.load(f)


HOSPITAL_DATA = _load("hospitals.json")
USER_DATA = _load("users.json")
HOSPITALS = HOSPITAL_DATA["hospitals"]
USERS = {u["id"]: u for u in USER_DATA["users"]}
TRANSPORTS = USER_DATA["transports"]
BUFFER_MIN = USER_DATA["buffer_min"]

DAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _fail(tool: str) -> bool:
    if tool in FAIL_TOOLS:
        return True
    fail = os.environ.get("SIM_FAIL", "")
    return tool in [x.strip() for x in fail.split(",") if x.strip()]


def get_hospital(hid: str) -> dict | None:
    for h in HOSPITALS:
        if h["id"] == hid:
            return h
    return None


def get_department(hid: str, did: str) -> dict | None:
    h = get_hospital(hid)
    if not h:
        return None
    for d in h["departments"]:
        if d["id"] == did:
            return d
    return None


def _full_offsets() -> dict:
    out = {}
    today = date.today()
    for item in HOSPITAL_DATA["full_date_offsets"]:
        out[(today + timedelta(days=item["offset"]), item["hospital"], item["dept"])] = True
    return out


# ---------------------------------------------------------------- 预约查询

def appointment_query(hid: str, did: str, day: date) -> dict:
    """查询指定医院、科室、日期是否存在可预约时段。"""
    if _fail("appointment_query"):
        raise ToolError("appointment_query", "预约服务连接超时")

    h = get_hospital(hid)
    d = get_department(hid, did)
    if not h or not d:
        raise ToolError("appointment_query", "医院或科室不存在")

    full = _full_offsets()
    if (day, hid, did) in full:
        return {"available": False, "date": day.isoformat(), "slots": [],
                "reason": "当日号源已约满"}

    if day.weekday() not in d["open_weekdays"]:
        return {"available": False, "date": day.isoformat(), "slots": [],
                "reason": f"{h['name']}{d['name']}在{DAY_NAMES[day.weekday()]}不出诊"}

    slots = []
    for t in d["slot_blocks"]:
        # 号源余量按日期、时间确定性生成，保证同一查询结果稳定可复现
        seed = sum(ord(c) for c in f"{day.isoformat()}{t}{hid}{did}")
        remaining = 1 + seed % 5
        slots.append({"time": t, "remaining": remaining,
                      "doctor": f"第{'一二三四五'[seed % 5]}诊室"})
    return {"available": True, "date": day.isoformat(), "slots": slots, "reason": ""}


def appointment_book(hid: str, did: str, day: date, slot: str) -> dict:
    """提交预约（仅模拟，返回预约号）。"""
    if _fail("appointment_book"):
        raise ToolError("appointment_book", "预约提交请求超时")
    h = get_hospital(hid)
    d = get_department(hid, did)
    seed = sum(ord(c) for c in f"{day.isoformat()}{slot}{hid}{did}")
    return {
        "ok": True,
        "booking_no": f"YY{day.strftime('%y%m%d')}{seed % 9000 + 1000}",
        "hospital": h["name"],
        "department": d["name"],
        "date": day.isoformat(),
        "slot": slot,
        "room": f"{'一二三四五'[seed % 5]}楼 {d['name']}第{seed % 6 + 1}诊室",
        "materials": d["materials"],
    }


# ---------------------------------------------------------------- 日程管理

def _busy_intervals(user_id: str, day: date) -> list[dict]:
    u = USERS[user_id]
    busy = []
    for s in u["recurring_schedules"]:
        if s["weekday"] == day.weekday():
            busy.append({"start": s["start"], "end": s["end"], "title": s["title"]})
    for s in u["fixed_schedules"]:
        if (date.today() + timedelta(days=s["offset"])) == day:
            busy.append({"start": s["start"], "end": s["end"], "title": s["title"]})
    return busy


def calendar_query(user_id: str, day: date) -> dict:
    """查询用户已有日程。"""
    if _fail("calendar"):
        raise ToolError("calendar_query", "日程服务连接超时")
    return {"date": day.isoformat(), "busy": _busy_intervals(user_id, day)}


def calendar_conflict(user_id: str, day: date, slot: str) -> dict:
    """检查某个时间点起一小时的复诊是否与已有日程冲突。"""
    busy = _busy_intervals(user_id, day)
    start = datetime.strptime(slot, "%H:%M")
    end = start + timedelta(minutes=60)
    for b in busy:
        bs = datetime.strptime(b["start"], "%H:%M")
        be = datetime.strptime(b["end"], "%H:%M")
        if start < be and bs < end:
            return {"conflict": True, "with": b}
    return {"conflict": False, "with": None}


def calendar_create(user_id: str, day: date, when: str, title: str) -> dict:
    """创建提醒。"""
    if _fail("calendar"):
        raise ToolError("calendar_create", "日程写入失败")
    return {"ok": True, "reminder_id": f"RM{day.strftime('%m%d')}{when.replace(':', '')}",
            "date": day.isoformat(), "time": when, "title": title}


# ---------------------------------------------------------------- 出行规划

def travel_plan(hid: str, slot: str, transport: str) -> dict:
    """根据距离、预约时间和交通方式生成建议出发时间。"""
    if _fail("travel"):
        raise ToolError("travel_plan", "地图服务不可用")
    h = get_hospital(hid)
    cfg = TRANSPORTS.get(transport, TRANSPORTS["公交"])
    travel = int(h["distance_km"] / cfg["speed_kmh"] * 60) + cfg["wait_min"]
    total = travel + BUFFER_MIN
    arrive = datetime.strptime(slot, "%H:%M")
    depart = arrive - timedelta(minutes=total)
    return {
        "transport": transport,
        "distance_km": h["distance_km"],
        "travel_min": travel,
        "buffer_min": BUFFER_MIN,
        "departure_time": depart.strftime("%H:%M"),
        "arrive_time": (arrive - timedelta(minutes=BUFFER_MIN)).strftime("%H:%M"),
        "route": f"{h['address']}（约 {h['distance_km']} 公里）",
    }


# ---------------------------------------------------------------- 家属通知

def notify_family(user_id: str, fid: str, message: str) -> dict:
    """向指定家属发送模拟短信。"""
    if _fail("notify"):
        raise ToolError("notify_family", "短信通道繁忙")
    u = USERS[user_id]
    for f in u["families"]:
        if f["id"] == fid:
            return {"ok": True, "channel": "短信（模拟）", "to": f"{f['name']}（{f['relation']}）",
                    "phone": f["phone"], "message": message,
                    "sent_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    raise ToolError("notify_family", "未找到该家属")


def tool_manifest() -> list[dict]:
    return [
        {"name": "appointment_query", "type": "预约查询工具",
         "desc": "查询指定医院、科室和日期是否存在可预约时段"},
        {"name": "appointment_book", "type": "预约查询工具",
         "desc": "提交预约并返回预约号"},
        {"name": "calendar_query", "type": "日程管理工具",
         "desc": "查询用户已有日程，判断时间是否冲突"},
        {"name": "calendar_create", "type": "日程管理工具",
         "desc": "创建复诊提醒与出发提醒"},
        {"name": "travel_plan", "type": "出行规划工具",
         "desc": "按距离、预约时间和交通方式生成建议出发时间"},
        {"name": "notify_family", "type": "家属通知工具",
         "desc": "经用户确认后向模拟家属账号发送短信"},
    ]
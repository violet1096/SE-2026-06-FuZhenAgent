"""口语理解层：把老人一句不完整的话解析成结构化槽位。

不依赖大模型，用同义词表 + 规则完成；解析不到就返回 None，
由对话层继续追问，绝不在信息不全时编造办理结果。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta

from . import tools

CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
WEEKDAY_CN = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
              "1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6}


def normalize(text: str) -> str:
    """全角转半角、去多余空白。"""
    text = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"\s+", "", text)


def _cn_to_int(s: str) -> int | None:
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s in CN_DIGITS:
        return CN_DIGITS[s]
    if len(s) == 2 and s[0] == "十":
        return 10 + CN_DIGITS.get(s[1], 0)
    if len(s) == 2 and s[1] == "十":
        return CN_DIGITS.get(s[0], 0) * 10 + (CN_DIGITS.get(s[2], 0) if len(s) > 2 else 0)
    if len(s) == 3 and s[1] == "十":
        return CN_DIGITS.get(s[0], 0) * 10 + CN_DIGITS.get(s[2], 0)
    return None


# ---------------------------------------------------------------- 日期

def parse_date(text: str, today: date | None = None) -> date | None:
    text = normalize(text)
    today = today or date.today()

    if not text:
        return None

    for kw, delta in (("大后天", 3), ("后天", 2), ("明天", 1), ("明日", 1),
                      ("今天", 0), ("今日", 0), ("当天", 0)):
        if kw in text:
            return today + timedelta(days=delta)

    m = re.search(r"(\d{1,2})月(\d{1,2})[日号]", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        for year in (today.year, today.year + 1):
            try:
                d = date(year, month, day)
            except ValueError:
                return None
            if d >= today:
                return d
        return None

    m = re.search(r"(下下|下|这|本|上)?(?:周|星期|礼拜)([一二三四五六日天1-7])", text)
    if m:
        prefix, ch = m.group(1), m.group(2)
        idx = WEEKDAY_CN[ch]
        monday_this = today - timedelta(days=today.weekday())
        if prefix == "下":
            return monday_this + timedelta(days=7 + idx)
        if prefix == "下下":
            return monday_this + timedelta(days=14 + idx)
        if prefix in ("这", "本"):
            d = monday_this + timedelta(days=idx)
            return d if d >= today else d + timedelta(days=7)
        if prefix == "上":
            return monday_this - timedelta(days=7 - idx)
        return today + timedelta(days=(idx - today.weekday()) % 7)

    m = re.search(r"(\d{1,2})[日号]", text)
    if m:
        day = int(m.group(1))
        for month_offset in (0, 1):
            y, mo = today.year, today.month + month_offset
            if mo > 12:
                y, mo = y + 1, mo - 12
            try:
                d = date(y, mo, day)
            except ValueError:
                continue
            if d >= today:
                return d
    return None


# ---------------------------------------------------------------- 时间

def parse_time(text: str) -> str | None:
    text = normalize(text)
    if not text:
        return None
    pm = bool(re.search(r"下午|傍晚|晚上|中午", text))
    am = bool(re.search(r"上午|早上|早晨", text))

    m = re.search(r"(\d{1,2})[:：](\d{2})", text)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if pm and h < 12:
            h += 12
        return f"{h:02d}:{mi:02d}"

    m = re.search(r"([一二三四五六七八九十\d]{1,2})点(半|([一二三四五六七八九十\d]{1,2})分?)?", text)
    if m:
        h = _cn_to_int(m.group(1))
        if h is None:
            return None
        mi = 0
        if m.group(2) == "半":
            mi = 30
        elif m.group(3):
            mi = _cn_to_int(m.group(3)) or 0
        if pm and h < 12:
            h += 12
        elif not pm and not am and 1 <= h <= 6:
            h += 12
        return f"{h:02d}:{mi:02d}"
    return None


# ---------------------------------------------------------------- 是否

YES = ["可以", "行", "好", "要", "需要", "对", "嗯", "没问题", "同意", "确定", "是的",
       "带上", "陪", "通知", "提醒", "送", "麻烦", "都行"]
NO = ["不用", "不要", "不需要", "不必", "不带", "别", "否", "不用了", "算了", "没有",
      "不方便", "取消", "不"]


def parse_yes_no(text: str) -> bool | None:
    text = normalize(text)
    if not text:
        return None
    for kw in NO:
        if kw in text:
            return False
    for kw in YES:
        if kw in text:
            return True
    return None


# ---------------------------------------------------------------- 实体

def match_hospital(text: str) -> dict | None:
    text = normalize(text)
    best = None
    for h in tools.HOSPITALS:
        for alias in sorted(h["aliases"], key=len, reverse=True):
            if alias in text:
                if best is None or len(alias) > best[0]:
                    best = (len(alias), h)
    return best[1] if best else None


def match_department(text: str, hid: str | None = None) -> tuple[dict, dict] | None:
    """返回 (hospital, department)。"""
    text = normalize(text)
    best = None
    pool = [tools.get_hospital(hid)] if hid else tools.HOSPITALS
    for h in pool:
        if not h:
            continue
        for d in h["departments"]:
            for alias in sorted(d["aliases"], key=len, reverse=True):
                if alias in text:
                    if best is None or len(alias) > best[0]:
                        best = (len(alias), h, d)
    if best:
        return best[1], best[2]
    return None


def match_family(text: str, user_id: str) -> dict | None:
    text = normalize(text)
    u = tools.USERS[user_id]
    for f in u["families"]:
        if f["name"] in text or f["relation"] in text:
            return f
    return None


def match_transport(text: str) -> str | None:
    text = normalize(text)
    if re.search(r"公交|地铁|坐车去|坐车", text):
        return "公交"
    if re.search(r"打车|出租|滴滴|叫车", text):
        return "打车"
    if re.search(r"开车|自驾|儿子送|女儿送|家人送|送我去", text):
        return "家人开车"
    if re.search(r"走路|步行|走过去", text):
        return "步行"
    return None


def is_emergency(text: str) -> bool:
    return bool(re.search(r"胸痛|胸口疼|喘不上气|呼吸困难|晕倒|昏倒|昏迷|大出血|抽搐|"
                          r"叫救护车|急救|快不行|站不起来", normalize(text)))


def ask_medical_advice(text: str) -> bool:
    return bool(re.search(r"吃什么药|用什么药|用药|加量|减量|停药|换药|剂量|"
                          r"什么病|诊断|化验单|检查结果|报告单|严不严重|"
                          r"能不能吃|副作用|能不能停", normalize(text)))


def wants_cancel(text: str) -> bool:
    return bool(re.search(r"取消|不办了|不弄了|不想办|算了|退出|不去了", normalize(text)))


def wants_confirm(text: str) -> bool:
    return bool(re.search(r"^(确认|确定|提交|没问题|办吧|就这样)|确认|同意提交|可以办", normalize(text)))


def wants_change(text: str) -> bool:
    return bool(re.search(r"改成|改到|换成|换一个|换到|修改|换家|重新安排", normalize(text)))


def ordinal(text: str) -> int | None:
    text = normalize(text)
    m = re.search(r"第([一二三四1-4])个?", text)
    if m:
        return _cn_to_int(m.group(1))
    if re.search(r"^(第一个|前面那个|头一个)", text):
        return 1
    return None


def date_label(d: date) -> str:
    today = date.today()
    delta = (d - today).days
    week = "周" + "一二三四五六日"[d.weekday()]
    if delta == 0:
        return f"今天（{week}）"
    if delta == 1:
        return f"明天（{week}）"
    if delta == 2:
        return f"后天（{week}）"
    return f"{d.month}月{d.day}日（{week}）"
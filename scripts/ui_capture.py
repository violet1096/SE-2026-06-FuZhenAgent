"""用真实浏览器驱动界面，截图并量取适老化指标。

前置：服务已在 http://127.0.0.1:8000 运行。
产出：shots/s1..s10.png、shots/ui_metrics.json
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import tools  # noqa: E402

from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "http://127.0.0.1:8000"
SHOTS = ROOT / "shots"
SHOTS.mkdir(exist_ok=True)


def free_day(hid="H01", did="D01", t="08:30"):
    for i in range(1, 21):
        d = date.today() + timedelta(days=i)
        r = tools.appointment_query(hid, did, d)
        if r["available"] and t in [s["time"] for s in r["slots"]]:
            if not tools.calendar_conflict("U01", d, t)["conflict"]:
                return d
    raise SystemExit("找不到可用日期")


def monday_with_slot():
    for i in range(1, 31):
        d = date.today() + timedelta(days=i)
        if d.weekday() != 0:
            continue
        r = tools.appointment_query("H01", "D01", d)
        if r["available"] and "09:00" in [s["time"] for s in r["slots"]]:
            return d
    raise SystemExit("找不到周一")


def say(page, text):
    before = page.locator(".msg").count()
    page.fill("#input", text)
    page.press("#input", "Enter")
    page.wait_for_function(
        "n => document.querySelectorAll('.msg').length > n", arg=before, timeout=8000)
    page.wait_for_timeout(180)


def shot(page, name):
    page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=False)
    print("saved", name)


def reset(page):
    page.click("#resetBtn")
    page.wait_for_timeout(400)


def main():
    d = free_day()
    dtext = f"{d.month}月{d.day}日"
    full_day = date.today() + timedelta(days=7)
    mon = monday_with_slot()
    metrics = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_timeout(500)
        shot(page, "s1-welcome")

        # 不完整的口语表达 → 追问
        say(page, "最近医生让我再去看看，下周三有空，你帮我弄一下。")
        shot(page, "s2-ask-hospital")

        say(page, "市第一人民医院")
        say(page, "心内科")
        say(page, dtext)
        shot(page, "s3-slots")

        say(page, "08:30")
        say(page, "需要")
        say(page, "女儿")
        say(page, "要")
        say(page, "打车")
        shot(page, "s4-plan")

        say(page, "就这样办")
        shot(page, "s5-confirm")

        say(page, "确认办理")
        page.set_viewport_size({"width": 1440, "height": 1160})
        page.wait_for_timeout(400)
        shot(page, "s6-card")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.wait_for_timeout(300)

        # 适老化指标实测
        metrics = page.evaluate("""() => {
          const px = (el) => parseFloat(getComputedStyle(el).fontSize);
          const color = (el) => getComputedStyle(el).color;
          const bg = (el) => getComputedStyle(el).backgroundColor;
          const bubble = document.querySelector('.bubble');
          const dd = document.querySelector('.result-row dd');
          const chip = document.querySelector('.chip');
          const btn = document.querySelector('.send');
          const inp = document.querySelector('#input');
          const card = document.querySelector('.result-card');
          return {
            bubble_px: px(bubble), bubble_color: color(bubble), bubble_bg: bg(bubble),
            result_px: dd ? px(dd) : 0, result_color: dd ? color(dd) : '',
            result_bg: card ? bg(card) : '',
            input_px: px(inp), input_color: color(inp), input_bg: bg(inp),
            chip_px: chip ? px(chip) : 0, button_px: px(btn),
            body_px: px(document.body),
            viewport: [window.innerWidth, window.innerHeight]
          };
        }""")
        metrics["tap_target_send"] = page.evaluate(
            "() => { const r = document.querySelector('.send').getBoundingClientRect();"
            " return [Math.round(r.width), Math.round(r.height)]; }")

        # 无号源
        reset(page)
        say(page, "我要去市第一人民医院复查")
        say(page, "心血管内科")
        say(page, f"{full_day.month}月{full_day.day}日")
        shot(page, "s7-no-slot")

        # 日程冲突
        reset(page)
        say(page, "去第一人民医院")
        say(page, "心内科")
        say(page, f"{mon.month}月{mon.day}日")
        say(page, "9点")
        shot(page, "s8-conflict")

        # 医疗边界
        reset(page)
        say(page, "我这个降压药能不能加量？")
        shot(page, "s9-boundary")

        # 手机竖屏
        mobile = browser.new_page(viewport={"width": 430, "height": 932}, device_scale_factor=2)
        mobile.goto(BASE, wait_until="networkidle")
        mobile.wait_for_timeout(400)
        say(mobile, "我要去复诊")
        mobile.wait_for_timeout(300)
        shot(mobile, "s10-mobile")

        browser.close()

    (SHOTS / "ui_metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
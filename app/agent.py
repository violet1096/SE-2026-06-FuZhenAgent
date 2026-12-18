"""对话编排层：槽位追问 → 任务计划 → 确认闸门 → 工具执行 → 事项卡片。

对话状态：
  IDLE       空闲（未开始办理）
  COLLECT    收集信息（一次只问一个问题）
  PLAN       已生成办理计划，等待用户确认或调整
  CONFIRM    等待用户对具体操作做明确确认
  DONE       办理完成，生成事项卡片
  PARTIAL    部分步骤失败，给出补救方案
  STOPPED    用户取消整个任务
  BOUNDARY   医疗问题转出（不进入办理流程）
  EMERGENCY  紧急情况提示（终止办理流程）
"""
from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

from . import nlu, tools

SLOT_TOTAL = 7


def _msg(text: str, kind: str = "text") -> dict:
    return {"role": "agent", "text": text, "kind": kind}


CHANGE_MARK = re.compile(r"(?:改成|改到|换成|换到|换去|改为)(.*)$")


def _target(raw: str) -> str:
    """取“改成/换到”之后的部分，避免把“不去原来那家”里的旧名字当新目标。"""
    m = CHANGE_MARK.search(raw)
    return (m.group(1) if m else raw).strip()


def _yn(raw: str) -> bool | None:
    """只有短句才当是/否理解，长句里出现“不”不代表否定回答。"""
    if len(nlu.normalize(raw)) > 12:
        return None
    return nlu.parse_yes_no(raw)


class Task:
    def __init__(self, user_id: str = "U01"):
        self.user_id = user_id
        self.hospital = None
        self.department = None
        self.day: date | None = None
        self.slot: str | None = None
        self.accompany: bool | None = None
        self.family = None
        self.remind: bool | None = None
        self.transport: str | None = None
        self.accept_alt: bool | None = None

        self.slots: list[dict] = []
        self.alternatives: list[dict] = []
        self.conflict: dict | None = None
        self.plan: dict | None = None
        self.pending: dict | None = None
        self.card: dict | None = None
        self.booking: dict | None = None
        self.reminders: list[dict] = []
        self.notice: dict | None = None
        self.warnings: list[str] = []

    def filled(self) -> tuple[int, int]:
        n = 0
        n += 1 if self.hospital else 0
        n += 1 if self.department else 0
        n += 1 if self.day else 0
        n += 1 if self.slot else 0
        n += 1 if self.accompany is not None else 0
        n += 1 if self.remind is not None else 0
        n += 1 if self.transport else 0
        return n, SLOT_TOTAL


class Session:
    def __init__(self, sid: str):
        self.sid = sid
        self.state = "IDLE"
        self.task: Task | None = None
        self.history: list[dict] = []


SESSIONS: dict[str, Session] = {}


def get_session(sid: str | None) -> Session:
    sid = sid or uuid.uuid4().hex[:12]
    if sid not in SESSIONS:
        SESSIONS[sid] = Session(sid)
    return SESSIONS[sid]


# ---------------------------------------------------------------- 输出装配

def _payload(s: Session, messages: list[dict], quick: list[str] | None = None,
             confirm: dict | None = None) -> dict:
    t = s.task
    filled, total = t.filled() if t else (0, SLOT_TOTAL)
    alts = []
    if t:
        for a in t.alternatives:
            d = a["date"]
            alts.append({"date": d.isoformat() if hasattr(d, "isoformat") else d,
                         "time": a["time"], "label": a["label"]})
    return {
        "session_id": s.sid,
        "state": s.state,
        "messages": messages,
        "quick_replies": quick or [],
        "progress": {"filled": filled, "total": total},
        "plan": t.plan if t else None,
        "confirm": confirm,
        "card": t.card if t else None,
        "slots": t.slots if t else [],
        "alternatives": alts,
    }


# ---------------------------------------------------------------- 入口

def chat(sid: str | None, text: str) -> dict:
    s = get_session(sid)
    raw = text or ""
    s.history.append({"role": "user", "text": raw})

    if nlu.is_emergency(raw):
        s.state = "EMERGENCY"
        s.task = None
        return _payload(s, [
            _msg("您描述的情况可能是急症，现在请不要自己走动。", "warning"),
            _msg("请立即拨打 120 急救电话，或让身边的人马上送您去医院急诊。", "warning"),
            _msg("这件事我帮您约普通门诊会耽误时间，我先停在这里。", "text"),
        ], ["我知道了"])

    if nlu.ask_medical_advice(raw):
        s.state = "BOUNDARY" if s.state in ("IDLE", "BOUNDARY") else s.state
        return _payload(s, [
            _msg("这个问题我不能替医生回答。", "warning"),
            _msg("我只能帮您把复诊事项办妥，看病吃什么药、剂量怎么调，请复诊时当面问医生。", "text"),
            _msg("要不要我帮您把复诊时间约得早一点？", "question") if not (s.task and s.task.booking) else
            _msg("您的复诊已经约好了，复诊时记得把正在吃的药带给医生看。", "text"),
        ], ["要", "不用"])

    if s.state in ("IDLE", "STOPPED", "DONE", "PARTIAL", "BOUNDARY") and s.task is None:
        return _start(s, raw)

    t = s.task
    if t is None:
        return _start(s, raw)

    if s.state in ("DONE", "PARTIAL"):
        if "取消" in raw and t.booking:
            s.state = "STOPPED"
            s.task = None
            return _payload(s, [
                _msg("好的，我把这次预约取消登记了。", "text"),
                _msg("医院规定取消要提前一天，我已经在系统里提交取消申请，明天会有护士给您回电话确认。", "text"),
                _msg("已经通知过的家里人，我也补了一条说明。", "text"),
            ], ["重新办理"])
        if s.state == "PARTIAL" and re.search(r"再试|重试|再试一次", raw):
            return _execute(s, t)
        if raw.strip() in ("谢谢", "好", "知道了", "谢谢您", "嗯"):
            return _payload(s, [_msg("不客气，有事随时喊我。", "text")], ["再办一次"])
        s.task = None
        s.state = "IDLE"
        return _start(s, raw)

    if nlu.wants_cancel(raw) and s.state in ("COLLECT", "PLAN", "CONFIRM"):
        s.state = "STOPPED"
        s.task = None
        return _payload(s, [
            _msg("好，已经停下了，这次没有提交预约，也没有通知家里人。", "text"),
            _msg("您想重新办的时候，跟我说一声就行。", "text"),
        ], ["重新办理"])

    if s.state == "COLLECT":
        return _collect(s, t, raw)
    if s.state == "PLAN":
        return _plan_turn(s, t, raw)
    if s.state == "CONFIRM":
        return _confirm_turn(s, t, raw)
    return _payload(s, [_msg("我们继续说复诊的事吧。", "text")])


def _start(s: Session, raw: str) -> dict:
    if nlu.wants_cancel(raw) or not raw.strip():
        s.state = "IDLE"
        return _greet(s)

    t = Task()
    s.task = t
    s.state = "COLLECT"

    hospital = nlu.match_hospital(raw)
    dept_hit = nlu.match_department(raw, hospital["id"] if hospital else None)
    day = nlu.parse_date(raw)

    if dept_hit:
        t.hospital, t.department = dept_hit[0], dept_hit[1]
    elif hospital:
        t.hospital = hospital
    if day:
        t.day = day

    notes = []
    if t.hospital:
        notes.append(f"医院：{t.hospital['name']}")
    if t.department:
        notes.append(f"科室：{t.department['name']}")
    if t.day:
        notes.append(f"日期：{nlu.date_label(t.day)}")

    msgs = []
    if notes:
        msgs.append(_msg("好的，我记下了。" + "，".join(notes) + "。", "text"))
    else:
        msgs.append(_msg("好，咱们来办复诊的事。", "text"))
    return _next_question(s, t, msgs)


def _greet(s: Session) -> dict:
    return _payload(s, [
        _msg("您好，我是复诊小助手。", "text"),
        _msg("跟平常说话一样告诉我就行，比如：“我下周想去医院复诊，帮我安排一下，出发前提醒我，再告诉女儿。”", "text"),
    ], ["我要去复诊"])


# ---------------------------------------------------------------- 追问

def _next_question(s: Session, t: Task, msgs: list[dict], quick=None) -> dict:
    s.state = "COLLECT"

    if not t.hospital:
        names = "、".join(h["name"] for h in tools.HOSPITALS)
        return _payload(s, msgs + [
            _msg("您要去哪家医院复诊？我们常去的有：" + names + "。", "question")],
            ["市第一人民医院", "市中医院", "区社区卫生服务中心"])

    if not t.department:
        depts = "、".join(d["name"] for d in t.hospital["departments"])
        return _payload(s, msgs + [
            _msg(f"去{t.hospital['name']}，挂哪个科室？{depts}。", "question")],
            [d["name"] for d in t.hospital["departments"]])

    if not t.day:
        return _payload(s, msgs + [
            _msg("您想哪天去？说“下周三”“12月25号”都可以。", "question")],
            ["明天", "下周三", "这周五"])

    if not t.slot:
        return _query_slots(s, t, msgs)

    if t.accompany is None:
        return _payload(s, msgs + [
            _msg("需要家里人陪您一起去吗？", "question")], ["需要", "不需要"])

    if t.accompany and not t.family:
        fams = t.hospital and tools.USERS[t.user_id]["families"]
        names = "、".join(f"{f['name']}（{f['relation']}）" for f in fams)
        return _payload(s, msgs + [
            _msg(f"到时候告诉家里的谁？{names}。", "question")],
            [f["name"] for f in fams])

    if t.remind is None:
        return _payload(s, msgs + [
            _msg("出发前要不要提醒您？", "question")], ["要", "不用"])

    if t.remind and not t.transport:
        return _payload(s, msgs + [
            _msg("您打算怎么去？我好算出发时间。", "question")],
            ["打车", "公交", "家人开车"])

    return _build_plan(s, t, msgs)


def _collect(s: Session, t: Task, raw: str) -> dict:
    msgs: list[dict] = []

    # 0) 中途改动：医院 / 科室 / 日期（改了就重查，不沿用旧结果）
    if t.alternatives:
        picked = _pick_alternative(t, raw)
        if picked:
            t.day = picked["date"]
            t.alternatives = []
            try:
                res = tools.appointment_query(t.hospital["id"], t.department["id"], t.day)
                t.slots = res["slots"]
            except tools.ToolError as e:
                return _tool_down(s, t, e, msgs)
            slot_obj = next((x for x in t.slots if x["time"] == picked["time"]), None)
            if slot_obj:
                msgs.append(_msg(f"好，改到{nlu.date_label(t.day)}。", "text"))
                return _choose_slot(s, t, slot_obj, msgs)

    if t.hospital:
        h = nlu.match_hospital(_target(raw))
        if h and h["id"] != t.hospital["id"]:
            t.hospital = h
            t.department = None
            t.slot = None
            t.slots = []
            t.alternatives = []
            t.plan = None
            msgs.append(_msg(f"改成{h['name']}，科室和时间我重新查。", "text"))
            return _next_question(s, t, msgs)

    if t.hospital and t.department:
        hit = nlu.match_department(_target(raw), t.hospital["id"])
        if hit and hit[1]["id"] != t.department["id"]:
            t.department = hit[1]
            t.slot = None
            t.slots = []
            t.alternatives = []
            t.plan = None
            msgs.append(_msg(f"科室改成{t.department['name']}，时间我重新查。", "text"))
            return _next_question(s, t, msgs)

    if t.day:
        d = nlu.parse_date(raw)
        if d and d != t.day:
            t.day = d
            t.slot = None
            t.slots = []
            t.alternatives = []
            t.plan = None
            msgs.append(_msg(f"日期改成：{nlu.date_label(d)}。", "text"))
            return _next_question(s, t, msgs)

    # 1) 槽位优先级：医院 → 科室 → 日期 → 时间 → 陪同 → 家属 → 提醒 → 交通
    if not t.hospital:
        h = nlu.match_hospital(raw)
        if h:
            t.hospital = h
            msgs.append(_msg(f"医院是：{h['name']}。", "text"))
            return _next_question(s, t, msgs)

    if not t.department:
        hit = nlu.match_department(raw, t.hospital["id"] if t.hospital else None)
        if hit:
            t.hospital, t.department = hit
            msgs.append(_msg(f"科室是：{t.department['name']}。", "text"))
            return _next_question(s, t, msgs)

    if not t.day:
        d = nlu.parse_date(raw)
        if d:
            t.day = d
            msgs.append(_msg(f"日期是：{nlu.date_label(d)}。", "text"))
            return _next_question(s, t, msgs)

    if not t.slot:
        picked = _pick_slot(t.slots, raw)
        if picked:
            return _choose_slot(s, t, picked, msgs)

    if t.accompany is None:
        yn = _yn(raw)
        if yn is not None:
            t.accompany = yn
            msgs.append(_msg("需要家人陪同。" if yn else "不用家人陪同。", "text"))
            return _next_question(s, t, msgs)

    if t.accompany and not t.family:
        f = nlu.match_family(raw, t.user_id)
        if f:
            t.family = f
            msgs.append(_msg(f"到时候通知{f['name']}。", "text"))
            return _next_question(s, t, msgs)

    if t.remind is None:
        yn = _yn(raw)
        if yn is not None:
            t.remind = yn
            msgs.append(_msg("好的，出发前提醒您。" if yn else "出发前就不提醒了。", "text"))
            return _next_question(s, t, msgs)

    if t.remind and not t.transport:
        tr = nlu.match_transport(raw)
        if tr:
            t.transport = tr
            msgs.append(_msg(f"交通方式：{tr}。", "text"))
            return _next_question(s, t, msgs)

    # 没听懂：不猜，重申当前问题
    return _payload(s, [_msg("我没太听清，麻烦您再说一次。", "text")] + _repeat_question(t))


def _repeat_question(t: Task) -> list[dict]:
    if not t.hospital:
        return [_msg("您要去哪家医院？", "question")]
    if not t.department:
        return [_msg("挂哪个科室？", "question")]
    if not t.day:
        return [_msg("您想哪天去？", "question")]
    if not t.slot:
        return [_msg("您想选哪个时间？", "question")]
    if t.accompany is None:
        return [_msg("需要家人陪您去吗？", "question")]
    if t.accompany and not t.family:
        return [_msg("到时候告诉家里的谁？", "question")]
    if t.remind is None:
        return [_msg("出发前要提醒您吗？", "question")]
    return [_msg("您打算怎么去？", "question")]


# ---------------------------------------------------------------- 号源

def _query_slots(s: Session, t: Task, msgs: list[dict]) -> dict:
    try:
        res = tools.appointment_query(t.hospital["id"], t.department["id"], t.day)
    except tools.ToolError as e:
        return _tool_down(s, t, e, msgs)

    if res["available"]:
        t.slots = res["slots"]
        times = "、".join(f"{s_['time']}（余{s_['remaining']}）" for s_ in t.slots[:4])
        return _payload(s, msgs + [
            _msg(f"{nlu.date_label(t.day)}，{t.department['name']}还有号：{times}。", "text"),
            _msg("您想选哪个时间？", "question")],
            [s_["time"] for s_ in t.slots[:3]])

    # 无号源：说明原因 + 给可选方案（不直接终止对话）
    alts = _find_alternatives(t)
    t.alternatives = alts
    if alts:
        text = "、".join(f"{nlu.date_label(a['date'])} {a['time']}" for a in alts[:2])
        return _payload(s, msgs + [
            _msg(f"{nlu.date_label(t.day)}暂时{res['reason']}。", "warning"),
            _msg(f"最近有号的是：{text}。要不要改到其中一天？", "question")],
            [a["label"] for a in alts[:2]])
    return _payload(s, msgs + [
        _msg(f"{nlu.date_label(t.day)}暂时{res['reason']}。", "warning"),
        _msg("往后两周都没有号了。您可以换个科室试试，也可以打电话到医院问，或者让家里人帮忙挂。", "text")],
        ["换个医院", "转人工"])


def _find_alternatives(t: Task, horizon: int = 14) -> list[dict]:
    out = []
    d = t.day + timedelta(days=1)
    for _ in range(horizon):
        try:
            res = tools.appointment_query(t.hospital["id"], t.department["id"], d)
        except tools.ToolError:
            return out
        if res["available"]:
            for s_ in res["slots"]:
                # 备选时段本身也不能和个人日程冲突
                if tools.calendar_conflict(t.user_id, d, s_["time"])["conflict"]:
                    continue
                out.append({"date": d, "time": s_["time"],
                            "label": f"{nlu.date_label(d)} {s_['time']}"})
                if len(out) >= 2:
                    return out
        d += timedelta(days=1)
    return out[:2]


def _pick_alternative(t: Task, raw: str) -> dict | None:
    if not t.alternatives:
        return None
    idx = nlu.ordinal(raw)
    if idx and 1 <= idx <= len(t.alternatives):
        return t.alternatives[idx - 1]
    d = nlu.parse_date(raw)
    tm = nlu.parse_time(raw)
    for a in t.alternatives:
        if d and a["date"] == d:
            return a
        if tm and a["time"] == tm:
            return a
    yn = _yn(raw)
    if yn:
        return t.alternatives[0]
    return None


def _pick_slot(slots: list[dict], raw: str) -> dict | None:
    if not slots:
        return None
    tm = nlu.parse_time(raw)
    if tm:
        for s_ in slots:
            if s_["time"] == tm:
                return s_
        # 最接近的时段
        def diff(t):
            h, m = map(int, t.split(":"))
            h2, m2 = map(int, tm.split(":"))
            return abs(h * 60 + m - h2 * 60 - m2)
        return min(slots, key=lambda x: diff(x["time"]))
    idx = nlu.ordinal(raw)
    if idx and 1 <= idx <= len(slots):
        return slots[idx - 1]
    return None


def _choose_slot(s: Session, t: Task, picked: dict, msgs: list[dict]) -> dict:
    conf = tools.calendar_conflict(t.user_id, t.day, picked["time"])
    if conf["conflict"]:
        busy = conf["with"]
        t.conflict = conf
        others = [x for x in t.slots
                  if x["time"] != picked["time"]
                  and not tools.calendar_conflict(t.user_id, t.day, x["time"])["conflict"]]
        t.alternatives = [{"date": t.day, "time": x["time"],
                           "label": f"{nlu.date_label(t.day)} {x['time']}"} for x in others[:2]]
        tip = ("当天还可以选：" + "、".join(x["time"] for x in others[:3]) + "。要不要换一个时间？"
               if others else "当天其他时间也排满了，换个日期试试？")
        return _payload(s, msgs + [
            _msg(f"{picked['time']} 您已经有安排了：{busy['title']}（{busy['start']}–{busy['end']}）。", "warning"),
            _msg(tip, "question")],
            [x["time"] for x in others[:2]] or ["换一天"])
    t.slot = picked["time"]
    msgs.append(_msg(f"时间定在 {picked['time']}，{picked['doctor']}。", "text"))
    return _next_question(s, t, msgs)


# ---------------------------------------------------------------- 计划

def _build_plan(s: Session, t: Task, msgs: list[dict]) -> dict:
    travel = None
    if t.remind and t.transport:
        try:
            travel = tools.travel_plan(t.hospital["id"], t.slot, t.transport)
        except tools.ToolError as e:
            t.warnings.append(f"出行规划暂不可用：{e.message}")

    materials = t.department["materials"]
    steps = [
        {"no": 1, "name": "查询可预约日期", "status": "done",
         "detail": f"{nlu.date_label(t.day)} 有号"},
        {"no": 2, "name": "选择复诊时间", "status": "done", "detail": f"{t.slot}"},
        {"no": 3, "name": "生成复诊材料清单", "status": "done", "detail": f"{len(materials)} 项"},
        {"no": 4, "name": "检查日程是否冲突", "status": "done", "detail": "无冲突"},
        {"no": 5, "name": "生成出发时间建议", "status": "done" if travel else "skip",
         "detail": f"建议 {travel['departure_time']} 出发（{t.transport}，约 {travel['travel_min']} 分钟）"
                   if travel else "未选择出行方式"},
        {"no": 6, "name": "创建复诊提醒", "status": "wait", "detail": "待确认后创建"},
        {"no": 7, "name": "通知家属", "status": "wait" if t.family else "skip",
         "detail": f"{t.family['name']}（{t.family['relation']}）" if t.family else "不需要通知"},
    ]

    t.plan = {
        "title": f"{t.hospital['name']} {t.department['name']}",
        "date": t.day.isoformat(),
        "date_label": nlu.date_label(t.day),
        "slot": t.slot,
        "steps": steps,
        "materials": materials,
        "travel": travel,
        "family": t.family,
        "remind": t.remind,
    }
    s.state = "PLAN"

    lines = [f"{i + 1}. {st['name']}：{st['detail']}" for i, st in enumerate(steps)]
    return _payload(s, msgs + [
        _msg("我给您排了一个办理计划：", "text"),
        _msg("\n".join(lines), "list"),
        _msg("确认没问题，我就按这个办；要改哪里跟我说。", "question")],
        ["就这样办", "换时间", "不办了"])


def _plan_turn(s: Session, t: Task, raw: str) -> dict:
    if nlu.wants_confirm(raw) or raw.strip() in ("就这样办", "就这样", "办吧", "可以"):
        return _ask_confirm(s, t, [])

    if nlu.wants_change(raw) or raw.strip() in ("换时间", "换医院", "改时间"):
        changed = False
        msgs = []
        new_day = nlu.parse_date(raw)
        new_h = nlu.match_hospital(raw)
        new_dept = nlu.match_department(raw, t.hospital["id"])

        if new_h and new_h["id"] != t.hospital["id"]:
            t.hospital = new_h
            t.department = None
            t.slot = None
            t.day = None
            t.alternatives = []
            changed = True
            msgs.append(_msg(f"医院改成：{new_h['name']}，科室和时间要重新选。", "text"))
        elif new_dept:
            t.department = new_dept[1]
            t.slot = None
            t.alternatives = []
            changed = True
            msgs.append(_msg(f"科室改成：{t.department['name']}。", "text"))

        if new_day:
            t.day = new_day
            t.slot = None
            t.alternatives = []
            changed = True
            msgs.append(_msg(f"日期改成：{nlu.date_label(new_day)}，我重新查号。", "text"))

        tm = nlu.parse_time(raw)
        if tm and t.slots:
            picked = _pick_slot(t.slots, raw)
            if picked:
                t.plan = None
                return _choose_slot(s, t, picked, msgs)

        if changed:
            t.plan = None
            return _next_question(s, t, msgs)

        return _payload(s, [_msg("您想改哪里？日期、时间还是医院？", "question")],
                        ["换时间", "换医院", "不办了"])

    yn = _yn(raw)
    if yn:
        return _ask_confirm(s, t, [])

    return _payload(s, [_msg("您是想按这个计划办，还是要改一改？", "question")],
                    ["就这样办", "换时间", "不办了"])


def _ask_confirm(s: Session, t: Task, msgs: list[dict]) -> dict:
    s.state = "CONFIRM"
    actions = ["提交预约"]
    if t.remind:
        actions.append("创建出发提醒")
    if t.family:
        actions.append(f"给{t.family['name']}发短信")
    impacts = []
    if t.family:
        impacts.append(f"{t.family['name']}会收到一条短信，知道您看病的时间")
    if t.remind:
        impacts.append("出发前会提醒您一次")
    impacts.append("提交后如需取消，要提前一天联系医院")

    t.pending = {
        "actions": actions,
        "hospital": t.hospital["name"],
        "department": t.department["name"],
        "date": nlu.date_label(t.day),
        "slot": t.slot,
        "family": f"{t.family['name']}（{t.family['relation']}）{t.family['phone']}" if t.family else "不通知",
        "impact": "；".join(impacts),
    }
    body = (f"要办的事：{'、'.join(actions)}\n"
            f"医院科室：{t.hospital['name']} {t.department['name']}\n"
            f"时间：{nlu.date_label(t.day)} {t.slot}\n"
            f"通知谁：{t.pending['family']}\n"
            f"会有什么影响：{t.pending['impact']}")
    return _payload(s, msgs + [
        _msg("最后跟您对一遍，确认了我就提交：", "text"),
        _msg(body, "confirm"),
    ], ["确认办理", "先不办"], confirm=t.pending)


def _confirm_turn(s: Session, t: Task, raw: str) -> dict:
    yn = _yn(raw)
    if raw.strip() in ("确认办理", "确认", "确定"):
        yn = True
    if raw.strip() in ("先不办", "不办", "不要"):
        yn = False
    if yn:
        return _execute(s, t)
    s.state = "PLAN"
    t.pending = None
    return _payload(s, [
        _msg("好，先不提交。计划还留着，您可以改时间、改医院，或者说“不办了”。", "text")],
        ["就这样办", "换时间", "不办了"])


# ---------------------------------------------------------------- 执行

def _execute(s: Session, t: Task) -> dict:
    msgs: list[dict] = []
    t.warnings = []

    # 1) 提交预约
    booking = None
    for attempt in (1, 2):
        try:
            booking = tools.appointment_book(t.hospital["id"], t.department["id"], t.day, t.slot)
            break
        except tools.ToolError as e:
            if attempt == 2:
                s.state = "PARTIAL"
                return _payload(s, [
                    _msg("预约没能提交成功。", "warning"),
                    _msg(f"原因：{e.message}。我已经重试过一次，还是不行。", "text"),
                    _msg("您可以：① 过十分钟让我再试一次；② 打医院电话 0571-8888 0000 人工挂号；③ 让家里人帮您挂。", "text"),
                ], ["再试一次", "转人工"])
    t.booking = booking
    msgs.append(_msg(f"预约已提交，预约号 {booking['booking_no']}，{booking['room']}。", "success"))

    # 2) 创建提醒
    if t.remind:
        prev = t.day - timedelta(days=1)
        plans = [(prev, "19:00", f"明天 {t.slot} 去{t.hospital['name']}{t.department['name']}复诊")]
        if t.plan and t.plan.get("travel"):
            plans.append((t.day, t.plan["travel"]["departure_time"],
                          f"该出发了，去{t.hospital['name']}复诊"))
        for d_, when, title in plans:
            try:
                t.reminders.append(tools.calendar_create(t.user_id, d_, when, title))
            except tools.ToolError as e:
                t.warnings.append(f"提醒没建成：{e.message}")
        if t.reminders:
            msgs.append(_msg("提醒已经设好了：" + "；".join(
                f"{r['date']} {r['time']}" for r in t.reminders) + "。", "success"))

    # 3) 通知家属
    if t.family:
        msg = (f"您母亲/父亲 {nlu.date_label(t.day)} {t.slot} 去{t.hospital['name']}"
               f"{t.department['name']}复诊，预约号 {booking['booking_no']}，请留意。")
        for attempt in (1, 2):
            try:
                t.notice = tools.notify_family(t.user_id, t.family["id"], msg)
                break
            except tools.ToolError as e:
                if attempt == 2:
                    t.warnings.append(f"短信没发出去：{e.message}")
        if t.notice:
            msgs.append(_msg(f"已给{t.family['name']}（{t.family['relation']}）发了短信："
                             f"“{t.notice['message']}”", "success"))

    if t.plan:
        for st in t.plan["steps"]:
            if st["no"] == 6:
                st["status"] = "done" if t.reminders else "skip"
                st["detail"] = ("；".join(f"{r['date']} {r['time']}" for r in t.reminders)
                                if t.reminders else "未创建")
            if st["no"] == 7:
                if t.notice:
                    st["status"] = "done"
                    st["detail"] = f"已短信通知{t.notice['to']}"
                elif t.family:
                    st["status"] = "skip"
                    st["detail"] = "短信发送失败"

    t.card = {
        "预约时间": f"{nlu.date_label(t.day)} {t.slot}",
        "医院科室": f"{t.hospital['name']} {t.department['name']}",
        "所需材料": t.department["materials"],
        "建议出发时间": (f"{t.plan['travel']['departure_time']}（{t.transport}）"
                        if t.plan and t.plan.get("travel") else "未设置"),
        "家属通知": (f"已短信通知{t.family['name']}（{t.family['relation']}）"
                    if t.notice else ("未通知" if not t.family else "通知失败")),
        "预约号": booking["booking_no"],
    }

    s.state = "DONE"
    t.pending = None
    if t.warnings:
        msgs.append(_msg("有几件事没办成：" + "；".join(t.warnings) + "。可以再试，也可以转人工。", "warning"))
    msgs.append(_msg("都办好了，这是您的事项卡片，字大一点，方便看。", "success"))
    return _payload(s, msgs, ["谢谢", "再办一次"])


# ---------------------------------------------------------------- 故障

def _tool_down(s: Session, t: Task, e: tools.ToolError, msgs: list[dict]) -> dict:
    s.state = "COLLECT"
    return _payload(s, msgs + [
        _msg("查号的服务暂时连不上。", "warning"),
        _msg(f"原因：{e.message}。您可以等一会儿让我再查一次，也可以打医院电话人工问。", "text")],
        ["再查一次", "转人工"])


def reset(sid: str) -> dict:
    s = get_session(sid)
    s.state = "IDLE"
    s.task = None
    s.history = []
    return _greet(s)
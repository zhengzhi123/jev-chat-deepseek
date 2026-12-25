# -*- coding: utf-8 -*-
"""父进程：只管界面。截图 + OCR 在 app/worker.py 的子进程里跑，队列里收新消息 →
冒出新的对方消息才调 engine → 悬浮窗给 3 条候选 → 人点「填入」。发送永远手动。静默期零调用。
上下文、结果、聊天记录都按会话名（子进程 OCR 头部标题得来）分开存，切会话不串味。

    pip install rapidocr-onnxruntime numpy windows-capture PySide6-Fluent-Widgets
两个模型（判断 Jev / 起草语言模型）的来源和 key 在独立设置页填写，不用改代码。IDE 里直接 Run。
"""
import ctypes
import json
import multiprocessing
import queue
import threading
import time
from datetime import datetime
import traceback
from collections import deque

from app import settings, store, update, worker
from app.capture import find_chat_hwnd
from app.fill import fill
from app.overlay import Overlay
from app.version import VERSION
from core.engine import analyze
from app.i18n import T

# {会话名: {history, result, rev, target, senders}}：每个会话各自的上下文、上次结果和版本号，互不串味
# history 里是 [(who, text, name)]，engine 只认 her/me，name 是群里的发言人（单聊/自己说的是 None）；
# 只是缓冲区，实际喂模型几条由设置里的「参考上下文」决定
# senders：这个群里发过言的人，去重、最近的排最前；target：用户挑的回复对象（None = 跟着最近那个走）
chats = {}
state = {"area": None, "busy": False, "rerun": None, "hwnd": None, "chat": ""}
contacts = set()      # 已确认要长期记录的联系人
ignored = set()       # 用户明确说过「不用记录」的
pending = set()       # 正在问用户要不要记录的联系人
prompted = set()      # 已经弹过提示的
pending_since = {}
alias = {}
usage_result = queue.Queue()
_last_usage = 0.0
results = queue.Queue()
update_result = queue.Queue()  # 独立小队列，别跟 results 的 (kind, r, title, revision) 形状搅在一起


def chat_of(title):
    return chats.setdefault(title, {"history": deque(maxlen=200), "result": None, "rev": 0,
                                    "target": None, "senders": [], "is_group": False})


def target_of(title):
    """这个会话现在的回复对象：用户挑过且人还在就用它，否则用最近说话的那个；单聊没有发言人 → None。"""
    chat = chat_of(title)
    if chat["target"] in chat["senders"]:
        return chat["target"]
    return chat["senders"][0] if chat["senders"] else None


def load_saved_contacts():
    """启动时把确认过的联系人和历史读回来，下拉框里能直接切。"""
    try:
        saved = store.load_all(limit=200)
    except Exception:
        return
    for name, entries in saved.items():
        contacts.add(name)
        chat = chat_of(name)
        for who, speaker, text, ts in entries[-200:]:
            chat["history"].append((who, text, speaker, ts))
        try:
            ov.add_saved_chat(name)
        except Exception:
            pass


def find_rename(name):
    """这个会话像不像某个已记录的联系人改了备注：最近内容和旧记录高度重合。"""
    texts = [m[1] for m in list(chat_of(name)["history"])][-12:]
    if len(texts) < 3:
        return None
    best, score = None, 0
    for old in list(contacts):
        if old == name:
            continue
        known = {m[1] for m in chats.get(old, {"history": []})["history"]}
        hit = sum(1 for t in texts if t in known)
        if hit > score:
            best, score = old, hit
    return best if score >= 3 else None


def merge_rename(new, old):
    """改备注：把新名字并进旧记录，按时间顺序重排，文件写到新名字下。"""
    merged, seen = [], set()
    for src in (list(chats.get(old, {"history": []})["history"]), list(chat_of(new)["history"])):
        for item in src:
            who, text, speaker = item[0], item[1], item[2]
            ts = item[3] if len(item) > 3 else ""
            key = (who, text)
            if key not in seen:
                seen.add(key)
                merged.append((who, text, speaker, ts))
    chat = chat_of(new)
    chat["history"].clear()
    chat["history"].extend(merged)
    chats.pop(old, None)
    contacts.discard(old)
    contacts.add(new)
    alias[new] = old
    store.merge_into(old, new, [(m[0], m[2], m[1], (m[3] if len(m) > 3 else "")) for m in merged])
    ov.reset_feed(new, [(m[0], m[2], m[1], (m[3] if len(m) > 3 else "")) for m in merged])
    ov.set_status(f"看起来是「{old}」改了备注，已经把记录合并到「{new}」", "success")


def ask_pending():
    """新会话等 4 秒还没消息也问一下。"""
    for name in list(pending):
        if name in prompted:
            continue
        if time.time() - pending_since.get(name, 0) >= 4:
            prompted.add(name)
            old_name = find_rename(name)
            if old_name:
                merge_rename(name, old_name)
            elif name not in contacts and name not in ignored:
                ov.ask_contact(name)


def on_contact_decision(name, accepted):
    pending.discard(name)
    if not accepted:
        ignored.add(name)
        ov.set_status(f"不记录「{name}」，本次只临时分析")
        return
    contacts.add(name)
    ov.set_status(f"正在收集「{name}」最近的历史…")
    bootstrap.set()


def on_manual_record():
    if state["hwnd"] is None:
        ov.set_status("未找到聊天窗口", "warning")
        return
    sync.set()
    ov.set_status("正在补录消息…")


def on_regenerate():
    """换一组：同一段对话，跳过缓存重新生成。"""
    title = ov.current_chat() or state.get("chat")
    if not title:
        return
    chat = chat_of(title)
    if not chat["history"]:
        ov.set_status("还没有聊天记录，先发一条消息", "warning")
        return
    chat["rev"] += 1
    state["busy"] = True
    ov.set_busy(True)
    threading.Thread(target=analyze_bg,
                     args=(list(chat["history"]), title, chat["rev"], None, "regen"),
                     daemon=True).start()


def on_manual_generate():
    """手动生成：不等到对方回复，站在我的角度补上一句或开个新话题。"""
    title = ov.current_chat() or state.get("chat")
    if not title:
        return
    chat = chat_of(title)
    if not chat["history"]:
        ov.set_status("还没有聊天记录，先发一条消息", "warning")
        return
    chat["rev"] += 1
    state["busy"] = True
    ov.set_busy(True)
    threading.Thread(target=analyze_bg,
                     args=(list(chat["history"]), title, chat["rev"], None, "manual"),
                     daemon=True).start()


def fill_reply(text):
    if state["hwnd"] is None:  # 子进程重开过，hwnd 可能换了，用最新的
        raise RuntimeError(T("未找到聊天窗口，请确认已经打开"))
    if state["area"] is None:
        raise RuntimeError(T("输入区域尚不可用，请确认聊天窗口可见（不要最小化）"))
    if settings.reply_target() and ov.at_prefix_enabled():
        target = target_of(ov.current_chat())  # 填进去的是界面上正看着的那个会话的对象
        if target:
            text = f"@{target} " + text  # 纯文本，微信不认成真正的 @，只是让群里看得出在跟谁说
    fill(state["hwnd"], state["area"], text)


def spawn_worker():
    """开一个采集子进程，它跟着 capture_on 走：置位=采集，清掉=暂停。"""
    p = multiprocessing.Process(target=worker.run,
                                args=(q, state["hwnd"], capture_on, debug_on, state.get("app"),
                                      bootstrap, sync),
                                daemon=True)
    p.start()
    return p


def set_debug(on):
    """调试视图开关：开 → 开窗 + 置位（子进程这才开始送帧，一帧 2~3MB）；关 → 清掉 + 收窗。"""
    global dbg
    if not on:
        debug_on.clear()
        if dbg is not None:
            dbg.hide()
        return
    if dbg is None:
        from app.debugwin import DebugWindow

        dbg = DebugWindow(on_close=on_debug_closed)
    dbg.show()
    debug_on.set()


def on_debug_closed():
    """用户直接关了调试窗 = 把开关也关了，否则设置页显示开着但没窗。"""
    debug_on.clear()
    ov.set_debug_switch(False)
    settings.save(debug_view_on=False)


def on_language_changed():
    """主界面切换语言后，同步刷新已经打开过的调试窗。"""
    if dbg is not None:
        dbg.retranslate()


def on_toggle_capture(on):
    """标题栏开关。启动时没找到微信就没有子进程，这会儿再找一次，找到了才真开得起来。"""
    global child
    if not on:
        capture_on.clear()
        return
    if child is None:
        try:
            state["hwnd"], found = find_chat_hwnd()
            state["app"] = found.key
        except RuntimeError:
            ov.set_capture(False, "未找到聊天窗口，打开后再开启采集")
            return
        child = spawn_worker()
    capture_on.set()


def analyze_bg(msgs, title, revision, reply_to=None, mode=None):
    """后台线程只跑网络调用，结果丢队列；UI 只在主线程的 tick 里动（Qt 不能跨线程碰）。"""
    try:
        results.put(("ok", analyze(msgs, settings.relationship(), context=settings.context(),
                                   model=settings.draft_model() or None,
                                   provider=settings.draft_provider(),
                                   base_url=settings.draft_base_url() or None,
                                   reply_to=reply_to, style=settings.style(),
                                   thinking=settings.thinking(),
                                   jev_provider=settings.jev_provider(),
                                   jev_model=settings.jev_model() or None,
                                   is_group=chat_of(title).get("is_group"),
                                   app_key=state.get("app"),
                                   mode=mode,
                                   chat_name=title),
                     title, revision))
    except Exception as e:
        results.put(("err", f"{T('分析失败: ')}{e}", title, revision))


def check_update_bg():
    """启动时后台查一次新版本，跟 analyze_bg 一个套路：网络调用在线程里，UI 只在 tick() 里动。"""
    r = update.check_latest(VERSION)
    if r:
        update_result.put(r)


def start_analyze(title, msgs, mode=None):
    if not settings.has_jev_key():
        ov.set_status("请先在设置中配置模型", "warning")
        return
    if not settings.has_llm_key():
        ov.set_status(lambda name=settings.draft_provider_name():
                      f"{T('起草来源 ')}{name}{T(' 没填密钥，去设置里补上')}", "warning")
        return
    state["busy"] = True
    ov.set_busy(True)
    reply_to = target_of(title) if settings.reply_target() else None
    threading.Thread(target=analyze_bg, args=(msgs, title, chat_of(title)["rev"], reply_to, mode),
                     daemon=True).start()


def on_target_change(title, name):
    """用户挑了回复对象：记下来，这个会话里有对方的话就照新对象重跑一次。"""
    chat = chat_of(title)
    chat["target"] = name
    msgs = list(chat["history"])
    if not any(m[0] == "her" for m in msgs):
        return
    if state["busy"]:
        state["rerun"] = (title, msgs)
        ov.set_busy(True)
    else:
        start_analyze(title, msgs)


def drain():
    """把子进程队列里攒的东西全收掉。"""
    global child
    while True:
        try:
            msg = q.get_nowait()
        except queue.Empty:
            return
        kind = msg[0]
        if kind == "area":  # 只是窗口挪了位置，坐标跟着更新，别的什么都不用动
            state["area"] = msg[1]
            continue
        if kind == "app":  # 前台换成微信/QQ 了
            state["app"] = msg[1]
            if len(msg) > 2:
                state["hwnd"] = msg[2]
            continue
        if kind == "history":  # 收集回来的历史消息：按「历史在前、当前在后」重排
            name, items = msg[1], msg[2]
            chat = chat_of(name)
            merged, seen = [], set()
            for item in items:
                who, speaker, text = item[0], item[1], item[2]
                ts = item[3] if len(item) > 3 else ""
                key = (who, text)
                if text and key not in seen:
                    seen.add(key)
                    merged.append((who, text, speaker, ts))
            for item in list(chat["history"]):
                who, text, speaker = item[0], item[1], item[2]
                ts = item[3] if len(item) > 3 else ""
                key = (who, text)
                if key not in seen:
                    seen.add(key)
                    merged.append((who, text, speaker, ts))
            chat["history"].clear()
            chat["history"].extend(merged)
            added = len(merged)
            if name in contacts:
                store.replace_chat(name, [(m[0], m[2], m[1], (m[3] if len(m) > 3 else "")) for m in merged])
            ov.reset_feed(name, [(m[0], m[2], m[1], (m[3] if len(m) > 3 else "")) for m in merged])
            if name == ov.current_chat() and added:
                msgs = list(chat["history"])
                if any(m[0] == "her" for m in msgs):
                    if state["busy"]:
                        state["rerun"] = (name, msgs)
                    else:
                        start_analyze(name, msgs)
            ov.set_status(f"已收集「{name}」{added} 条历史记录", "success")
            continue
        if kind == "chat":  # 微信/QQ 切了会话
            name = msg[1]
            is_group = bool(msg[2]) if len(msg) > 2 else False
            state["chat"] = name
            chat_of(name)["is_group"] = is_group
            ov.set_chat(name)
            if name and name not in contacts and name not in ignored and name not in prompted:
                pending.add(name)
                pending_since[name] = time.time()
            continue
        if kind == "debug":  # 调试视图的一帧；窗口不在就直接丢掉
            if dbg is not None:
                dbg.show_packet(msg[1])
            continue
        if kind == "status":  # 单帧识别失败/报错，提示一下就好，别把正在跑的分析和已知坐标清掉
            ov.set_status(msg[1], "warning")
            ov.log(msg[1])
            continue
        if kind == "paused":  # 子进程确认已暂停
            ov.set_capture(False)
            continue
        if kind == "resumed":  # 子进程重新开始采集
            ov.set_capture(True)
            continue
        if kind == "dead":  # 采集彻底停了（微信关了之类），这才是真的要清状态
            state["area"] = None
            for c in chats.values():  # 在跑的分析作废，回来的结果不再往界面上贴
                c["rev"] += 1
            state["rerun"] = None
            ov.invalidate_replies()
            ov.set_busy(False)
            ov.set_capture(False, msg[1])
            ov.log(msg[1])
            if child is not None:  # 子进程已经不干活了，收掉引用，下次打开开关重开一个
                child.terminate()
                child.join()
                child = None
            continue
        _, title, new, area = msg
        state["area"] = area
        chat = chat_of(title)
        chat["rev"] += 1  # 这个会话有新消息了，它在跑的分析作废
        if title == ov.current_chat():  # 看的是别的会话就别把人家的候选划掉
            ov.invalidate_replies()
        for item in new:
            who, name, text = item[0], item[1], item[2]
            ts = item[3] if len(item) > 3 else ""
            chat["history"].append((who, text, name, ts))
            if title in contacts:
                store.append_line(title, who, name, text, ts)
            ov.log_message(who, text, name, timestamp=ts or None, chat=title)
            if who == "her" and name:  # 群里发过言的人，去重后最近的排最前
                if name in chat["senders"]:
                    chat["senders"].remove(name)
                chat["senders"].insert(0, name)
        ov.set_targets(title, chat["senders"], target_of(title))  # 显不显示这一行由悬浮窗按开关决定
        if new[-1][0] == "her":  # 只有对方最新说话才值得分析
            msgs = list(chat["history"])
            if state["busy"]:
                state["rerun"] = (title, msgs)
                ov.set_busy(True)
            else:
                start_analyze(title, msgs)
        else:
            state["rerun"] = None
            ov.set_busy(False)
            ov.set_status("你已回复，等待对方的新消息")


_retry_at = 0.0


def auto_recover():
    """启动没找到聊天窗口（或采集死过）：每 5 秒试一次，找到了自己开起来。"""
    global child, _retry_at
    if child is not None or capture_on.is_set():
        return
    now = time.time()
    if now - _retry_at < 5:
        return
    _retry_at = now
    try:
        hwnd, found = find_chat_hwnd()
    except RuntimeError:
        return
    state["hwnd"], state["app"] = hwnd, found.key
    child = spawn_worker()
    capture_on.set()
    ov.set_capture(True)


def usage_bg():
    """从适配器拉今日用量（token / 费用估算）。"""
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:8765/stats", timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
        text = str(data.get("text") or "")
        if text:
            usage_result.put(text)
    except Exception:
        pass


def tick():
    try:
        drain()
        global _last_usage
        now = time.time()
        if now - _last_usage > 30:
            _last_usage = now
            threading.Thread(target=usage_bg, daemon=True).start()
        while not usage_result.empty():
            ov.set_usage(usage_result.get())
        ask_pending()
        auto_recover()
        while not update_result.empty():
            latest, url = update_result.get()
            ov.set_update(latest, url)
        while not results.empty():
            kind, r, title, revision = results.get()
            state["busy"] = False
            if state["rerun"]:  # 分析期间又来了新消息，接着跑最新的
                (t, msgs), state["rerun"] = state["rerun"], None
                start_analyze(t, msgs)
                continue
            if revision != chat_of(title)["rev"]:  # 这个会话后来又说话了，这份结果过期了
                ov.set_busy(False)
                continue
            if kind == "ok":
                chat_of(title)["result"] = r  # 先存着；正看着这个会话才立刻贴上去
                if title == ov.current_chat():
                    ov.show(r)
                else:
                    ov.set_busy(False)
            else:
                ov.set_busy(False)
                ov.set_status("生成失败，请检查网络和服务设置；新消息到来后会重试。", "error")
                ov.log(r)
    except Exception:
        traceback.print_exc()  # 一帧出错不退出
    ov.after(50, tick)


if __name__ == "__main__":  # Windows 的 spawn 会让子进程重新执行本文件，没这行就无限套娃开进程
    multiprocessing.freeze_support()  # 打包成 exe 后 spawn 出来的子进程会重跑一遍 exe，没这行就无限弹界面
    _single = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\JevChatWindowsSingleInstance")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        hwnd0 = ctypes.windll.user32.FindWindowW(None, "JevChat-Windows")
        if hwnd0:
            ctypes.windll.user32.ShowWindow(hwnd0, 9)
            ctypes.windll.user32.SetForegroundWindow(hwnd0)
        raise SystemExit(0)
    ctypes.windll.user32.SetProcessDPIAware()
    q = multiprocessing.Queue()
    capture_on = multiprocessing.Event()  # 父子进程共用的开关，置位=采集
    debug_on = multiprocessing.Event()  # 同上，置位=子进程往队列里送整帧给调试窗
    bootstrap = multiprocessing.Event()  # 置位=让采集进程往上翻收集历史
    sync = multiprocessing.Event()       # 置位=手动补录
    child = dbg = None
    ov = Overlay(on_fill=fill_reply, on_toggle_capture=on_toggle_capture,
                 on_target_change=on_target_change, on_toggle_debug=set_debug,
                 on_language_changed=on_language_changed,
                 on_contact_decision=on_contact_decision,
                 on_manual_record=on_manual_record,
                 on_regenerate=on_regenerate,
                 on_manual_generate=on_manual_generate,
                 result_of=lambda t: chats.get(t, {}).get("result"))
    try:
        state["hwnd"], found = find_chat_hwnd()
        state["app"] = found.key
    except RuntimeError:
        ov.set_capture(False, "未找到聊天窗口，打开后再开启采集")
    else:
        capture_on.set()
        child = spawn_worker()
    load_saved_contacts()
    if settings.debug_view():  # 上次开着就直接开回来
        set_debug(True)
    if not settings.has_jev_key():
        ov.set_status("请先在设置中配置模型", "warning")
        ov.after(0, ov.open_settings)
    if settings.check_update() and update.parse_version(VERSION):  # 开发版没有版本号，不查也不烦源码用户
        threading.Thread(target=check_update_bg, daemon=True).start()
    ov.after(50, tick)
    try:
        ov.run()
    finally:
        if child is not None:
            child.terminate()

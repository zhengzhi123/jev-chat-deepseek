# -*- coding: utf-8 -*-
"""子进程：截图 → 定位消息区 → OCR 头部会话名和消息 → 按会话去重，全在这边跑。
一次 OCR 250~800ms，放父进程的 Qt 主线程界面就僵了。
只往队列里丢纯 tuple/str（底色 bg 是 numpy，留在这边不过队列）。帧全程内存，绝不落盘。"""
import ctypes
import os
import re
import time
import traceback
from ctypes import wintypes
from datetime import datetime

import numpy as np

from app import chatapps
from app import timeparse
from app.capture import Capture, chat_area, unminimize, find_chat_hwnd
from app.ocr import Reader, read_title, similar

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32


def _err(q):
    """异常压成一行发给父进程，子进程的 stderr 一般没人看得见。"""
    q.put(("status", " ".join(traceback.format_exc().split())[-200:]))


def _packet(full, area, title, reader, lines):
    """调试视图的一帧：整帧缩到长边 ≤1100 再走队列（原帧 2560 宽裸传要 20MB），只在内存里传，不落盘。
    整数步长切片够用，不引新依赖；框和坐标照发原始值，画的那边按 scale 折算。"""
    k = max(1, -(-max(full.shape[:2]) // 1100))
    small = np.ascontiguousarray(full[::k, ::k])
    return {"w": small.shape[1], "h": small.shape[0], "rgb": small.tobytes(), "scale": k,
            "area": tuple(int(v) for v in area[:4]) if area else None,
            "pane_top": int(area[5]) if area else 0, "title": title,
            "boxes": reader.last_boxes if reader else [],
            "lines": [(w, n, t) for w, n, t, _ in lines],
            "ocr_ms": reader.last_ms if reader else 0, "ts": time.time()}


def _times_for(reader, lines, base_now):
    """一帧里的 [(who,name,text,y)] → {(who,text): datetime|None}，按它上方最近的时间分隔算。"""
    marks = sorted(getattr(reader, "last_marks", []) or [])
    out, last = {}, None
    for who, name, text, y in lines:
        dt = None
        for my, mt in marks:
            if my <= y:
                dt = timeparse.parse(mt, base_now) or dt
        if dt is None:
            dt = last
        if dt is not None:
            last = dt
        out[(who, text)] = dt
    return out


def _exe_of(pid):
    h = k32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    buf, size = ctypes.create_unicode_buffer(1024), ctypes.c_uint(1024)
    ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
    k32.CloseHandle(h)
    return os.path.basename(buf.value).lower() if ok else ""


def _to_screen(hwnd, x, y):
    pt = wintypes.POINT(int(x), int(y))
    u32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y


def _wheel(hwnd, sx, sy, notches, real=False):
    delta = 120 if notches > 0 else -120
    if real:
        u32.SetCursorPos(int(sx), int(sy))
        time.sleep(0.08)
        for _ in range(abs(notches)):
            u32.mouse_event(0x0800, 0, 0, delta, 0)   # MOUSEEVENTF_WHEEL
            time.sleep(0.05)
        return
    for _ in range(abs(notches)):
        u32.PostMessageW(hwnd, 0x020A, ((delta & 0xFFFF) << 16),
                         ((sy & 0xFFFF) << 16) | (sx & 0xFFFF))
        time.sleep(0.05)


def _collect_history(cap, hwnd, area, app, rounds=14, known=None):
    """往上滚着收集历史：每滚一轮等画面停稳、OCR 一遍、按 (谁, 文本) 去重，最后滚回底部。
    known 里连续 3 条命中就停（说明接上已记录的内容了）。"""
    x0, y0, x1, y1, bg = area[:5]
    sx, sy = _to_screen(hwnd, (x0 + x1) // 2, (y0 + y1) // 2)
    try:
        fg = u32.GetForegroundWindow()
        if fg and fg != hwnd:
            t1 = u32.GetWindowThreadProcessId(fg, None)
            t2 = u32.GetWindowThreadProcessId(hwnd, None)
            if t1 != t2:
                u32.AttachThreadInput(t1, t2, True)
                u32.SetForegroundWindow(hwnd)
                u32.AttachThreadInput(t1, t2, False)
        else:
            u32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    seen, frames_out = set(), []
    reader = Reader(app)
    used = 0
    known_set = {re.sub(r"\s+", "", str(x)) for x in (known or [])}
    known_hits = 0
    last_hash = None
    stalls = 0
    real = False
    for i in range(max(rounds, 14)):
        _wheel(hwnd, sx, sy, 6, real)
        used += 6
        time.sleep(0.55)          # 等微信/QQ 把上面的消息加载出来
        full = None
        for _ in range(24):
            full = cap.settled()
            if full is not None:
                break
            time.sleep(0.05)
        if full is None:
            full = cap.latest   # 滚动中画面一直在变，拿最新一帧也行
        if full is None:
            continue
        region = full[y0:y1, x0:x1]
        h = hash(region.tobytes())
        if h == last_hash:      # 这一轮根本没滚动
            stalls += 1
            if not real and stalls >= 1:
                real = True     # 微信/QQ 没吃 PostMessage，换真实滚轮
                stalls = 0
            if stalls >= 3:
                break
            continue
        last_hash = h
        stalls = 0
        frame_out = []
        frame_lines = reader.read(region, bg)
        now = datetime.now()
        tmap = _times_for(reader, frame_lines, now)
        for who, name, text, box in frame_lines:
            key = (who, text)
            if text and key not in seen:
                seen.add(key)
                frame_out.append((who, name, text, timeparse.fmt(tmap.get((who, text)))))
                if known_set and re.sub(r"\s+", "", text) in known_set:
                    known_hits += 1
                    if known_hits >= 3:
                        break
        frames_out.append(frame_out)
        if known_hits >= 3:
            break
    _wheel(hwnd, sx, sy, -used)
    # 每一帧内部是从旧到新；帧与帧之间才是越翻越旧。只倒帧的顺序。
    out = [item for frame in reversed(frames_out) for item in frame]
    last = ""
    for i, item in enumerate(out):
        if item[3]:
            last = item[3]
        elif last:
            out[i] = (item[0], item[1], item[2], last)
    first = next((item[3] for item in out if item[3]), "")
    if first:
        for i, item in enumerate(out):
            if item[3]:
                break
            out[i] = (item[0], item[1], item[2], first)
    return out


def run(q, hwnd, enabled, debug_on, app_key=None, bootstrap=None, sync=None):
    """enabled 置位=采集，清掉=暂停。暂停时停掉 WGC 会话（Windows 那圈黄色采集边框也跟着没了），
    恢复时重开一个；readers 一直留着，去重状态不丢，恢复后不会把屏幕上的旧消息再报一遍。
    debug_on 置位才往队列里送整帧（一帧 2~3MB），关着一点额外活都不干。"""
    ctypes.windll.user32.SetProcessDPIAware()
    app = chatapps.get(app_key)
    cap = None
    readers = {}  # {会话名: Reader}，一个会话一套去重状态
    title, head = "", None  # 当前会话名 / 上一帧的头部像素
    title_ok = False        # 标题没认出来时不要往任何会话里塞消息
    last_area = None        # 上次发给父进程的 4 元组，变了才再发一次
    hist_area = None        # 最近一次认出来的消息区（带 bg），收集历史时用
    warned = False          # 消息区识别失败是否已经报过，拖窗口时别每帧刷一条
    warned_title = False
    last_title_try = 0.0
    last_fg = 0.0
    while True:
        if not enabled.is_set():
            if cap is not None:
                cap.stop()
                cap = None
                q.put(("paused",))
            enabled.wait()
            continue
        if cap is None:
            try:
                cap = Capture(hwnd)
            except Exception as e:
                q.put(("dead", "无法开始采集：" + (" ".join(str(e).split())[:120] or type(e).__name__)))
                enabled.clear()  # 自己清掉，下一圈就去等着，别一秒重试几十次
                continue
            q.put(("resumed",))
        if sync is not None and sync.is_set():
            sync.clear()
            if hist_area is not None and title:
                q.put(("status", "正在补录，翻到已记录的消息会自动停…"))
                try:
                    known = []
                    try:
                        from app import store as _store
                        known = _store.tail_texts(title, 80)
                    except Exception:
                        pass
                    hist = _collect_history(cap, hwnd, hist_area, app, known=known)
                    q.put(("history", title, hist))
                    q.put(("status", "补录完成"))
                except Exception as e:
                    q.put(("status", "补录失败：" + " ".join(str(e).split())[:80]))
            continue
        if bootstrap is not None and bootstrap.is_set():
            bootstrap.clear()
            if hist_area is not None and title:
                q.put(("status", "正在往上翻，收集最近的聊天记录…"))
                try:
                    known = []
                    try:
                        from app import store as _store
                        known = _store.tail_texts(title, 80)
                    except Exception:
                        pass
                    hist = _collect_history(cap, hwnd, hist_area, app, known=known)
                    q.put(("history", title, hist))
                    q.put(("status", "历史收集完成"))
                except Exception as e:
                    q.put(("status", "收集历史失败：" + " ".join(str(e).split())[:80]))
            continue
        if time.time() - last_fg > 2.0:
            last_fg = time.time()
            try:
                fg = u32.GetForegroundWindow()
                root = u32.GetAncestor(fg, 2) or fg
                if root and root != hwnd:
                    pid = ctypes.c_ulong()
                    u32.GetWindowThreadProcessId(root, ctypes.byref(pid))
                    other = chatapps.by_exe(_exe_of(pid.value))
                    if other is not None:
                        q.put(("status", "切换到 " + other.label))
                        q.put(("app", other.key, root))
                        if cap is not None:
                            cap.stop()
                        cap = None
                        hwnd, app = root, other
                        title, head, hist_area, title_ok = "", None, None, False
                        continue
            except Exception:
                pass
        if not cap.alive():
            # 采集会话断开（窗口重建）时重新找窗口接着采
            try:
                new_hwnd, _ = find_chat_hwnd(app)
            except Exception:
                new_hwnd = None
            if new_hwnd:
                cap = None
                hwnd = new_hwnd
                last_area = None
                head = None
                q.put(("status", "采集断开，已重新连接聊天窗口"))
                continue
            break
        try:
            unminimize(hwnd)
            full = cap.settled()
            if full is not None:
                reader, lines = None, []  # 调试视图要用，消息区没认出来时就是空的
                area = chat_area(full)  # 每次停稳都重算
                if area is None:
                    if not warned:
                        q.put(("status", "消息区认不出来（窗口太小？）"))
                        warned = True
                else:
                    warned = False
                    cap.area = area  # 采集线程拿它做 diff
                    x0, y0, x1, y1, bg, y_pane = area
                    rect = (x0, y0, x1, y1)
                    if rect != last_area:
                        q.put(("area", rect))
                        last_area = rect
                    crop = full[y_pane:y0, x0:x1]  # 头部：会话名在这里
                    if head is None or not np.array_equal(crop, head):
                        head = crop
                        name, is_group = read_title(crop, app)
                        name = next((k for k in readers if similar(k, name)), name) if name else ""
                        if name:
                            title_ok = True
                            if name != title:
                                title = name
                                q.put(("chat", title, is_group))
                        else:
                            title_ok = False
                            now = time.time()
                            if now - last_title_try > 1.0:
                                last_title_try = now
                                head = None  # 过一秒重试，别死等画面变化
                            if not warned_title:
                                q.put(("status", "聊天对象名字没认出来，这一帧先不记录"))
                                warned_title = True
                    if not title_ok:
                        if debug_on.is_set():
                            q.put(("debug", _packet(full, area, title, None, [])))
                        continue
                    hist_area = area
                    reader = readers.setdefault(title, Reader(app))
                    lines = reader.read(full[y0:y1, x0:x1], bg)
                    now = datetime.now()
                    tmap = _times_for(reader, lines, now)
                    new = reader.new_lines(lines)
                    if new:
                        stamped = [(w, n, t, timeparse.fmt(tmap.get((w, t)) or now)) for w, n, t in new]
                        q.put(("lines", title, stamped, rect))
                if debug_on.is_set():
                    q.put(("debug", _packet(full, area, title, reader, lines)))
        except Exception:
            _err(q)  # 一帧出错不退出
        time.sleep(0.05)
    q.put(("dead", "采集停了（聊天窗口关了？）"))
    try:
        cap.wait()
    except Exception:
        _err(q)

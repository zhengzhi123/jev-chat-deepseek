# -*- coding: utf-8 -*-
"""本地适配器：让 jev-chat-windows 用 DeepSeek + skill 完成「分析 + 起草 + 排序」。

它假装自己是 OpenRouter 的 decisions 接口和 DeepSeek 的 chat 接口：
  POST /api/alpha/decisions   分析：返回自由文本的意图/需要/建议 + 紧张度 + 3 条候选
  GET  /api/v1/auth/key       给设置页的 key 探测返回 200
  GET  /api/v1/models         模型列表（兜底）
  POST /chat/completions      起草：命中分析时缓存的候选就秒回，否则走 DeepSeek

两个 skill 按「关系」路由（恋人 → 狗头军师；其他/群聊 → 人情世故），
微信的表情用 [名称] 白名单，QQ 用 Unicode emoji。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("JEV_ADAPTER_PORT", "8765"))
MODEL = os.environ.get("JEV_MODEL", "deepseek-flash")
MODEL_FALLBACK = os.environ.get("JEV_MODEL_FALLBACK", "deepseek-chat")
BASE = Path(__file__).resolve().parent
LOG_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else BASE
LOG = LOG_DIR / "adapter.log"
SKILLS = BASE / "skills"
_lock = threading.Lock()

JUDGE_TIMEOUT = 10
DRAFT_TIMEOUT = 18
APP_DIR = Path(os.environ.get("APPDATA") or str(BASE)) / "jev-chat-windows"
MEM_DIR = APP_DIR / "memory"
USAGE_FILE = APP_DIR / "usage.json"


def _mem_path(title: str) -> Path:
    import hashlib
    h = hashlib.sha1(title.encode("utf-8")).hexdigest()[:8]
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title)[:30] or "chat"
    return MEM_DIR / (safe + "-" + h + ".txt")


def _load_mem(title: str) -> str:
    try:
        p = _mem_path(title)
        return p.read_text(encoding="utf-8").strip() if p.exists() else ""
    except Exception:
        return ""


def _save_mem(title: str, text: str) -> None:
    try:
        MEM_DIR.mkdir(parents=True, exist_ok=True)
        _mem_path(title).write_text(text.strip(), encoding="utf-8")
    except Exception:
        pass


def _usage_add(prompt_tokens, completion_tokens) -> None:
    try:
        today = time.strftime("%Y-%m-%d")
        data = {}
        if USAGE_FILE.exists():
            data = json.loads(USAGE_FILE.read_text(encoding="utf-8") or "{}")
        day = data.get(today) or {"p": 0, "c": 0, "n": 0}
        day["p"] += int(prompt_tokens or 0)
        day["c"] += int(completion_tokens or 0)
        day["n"] += 1
        data[today] = day
        APP_DIR.mkdir(parents=True, exist_ok=True)
        USAGE_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _usage_text() -> str:
    try:
        today = time.strftime("%Y-%m-%d")
        data = json.loads(USAGE_FILE.read_text(encoding="utf-8") or "{}") if USAGE_FILE.exists() else {}
        day = data.get(today) or {"p": 0, "c": 0, "n": 0}
        total = day["p"] + day["c"]
        cost = day["p"] / 1_000_000 * 2 + day["c"] / 1_000_000 * 8  # 粗估，按 DeepSeek 常见价
        return "今日 %d 次 · %s tokens · 约 ¥%.2f" % (day["n"], ("%.1fk" % (total / 1000)) if total >= 1000 else str(total), cost)
    except Exception:
        return ""


def _load(name: str) -> str:
    p = SKILLS / name
    return p.read_text(encoding="utf-8") if p.exists() else ""


SKILL = {
    ("romance", "analysis"): _load("romance_analysis.md"),
    ("romance", "draft"): _load("romance_draft.md"),
    ("general", "analysis"): _load("general_analysis.md"),
    ("general", "draft"): _load("general_draft.md"),
}

ROMANCE_HINTS = ("恋", "暧昧", "追", "喜欢", "女友", "男友", "男朋友", "女朋友", "前任", "相亲", "表白", "心动", "约会")


def pick_skill(relationship: str) -> str:
    r = (relationship or "").strip()
    low = r.lower()
    if not r:
        return "general"
    if low.startswith("romantic") or r == "恋人":
        return "romance"
    if any(h in r for h in ROMANCE_HINTS):
        return "romance"
    return "general"


def log(msg: str) -> None:
    try:
        with _lock:
            if LOG.exists() and LOG.stat().st_size > 2_000_000:
                LOG.unlink()
            with LOG.open("a", encoding="utf-8") as f:
                f.write("[" + time.strftime("%Y-%m-%d %H:%M:%S") + "] " + str(msg) + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- HTTP（长连接）
_conn = None
_conn_lock = threading.Lock()
_model_lock = threading.Lock()


def _endpoint() -> tuple[str, str, str]:
    url = os.environ.get("JEV_DS_UPSTREAM", "https://api.deepseek.com/chat/completions")
    u = urllib.parse.urlsplit(url)
    return u.scheme, u.netloc, u.path or "/"


def _post(body: dict, key: str, timeout: int) -> tuple[int, bytes]:
    global _conn
    scheme, host, path = _endpoint()
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "Connection": "keep-alive",
    }
    with _conn_lock:
        for attempt in range(2):
            try:
                if _conn is None:
                    if scheme == "https":
                        _conn = http.client.HTTPSConnection(host, timeout=timeout,
                                                            context=ssl.create_default_context())
                    else:
                        _conn = http.client.HTTPConnection(host, timeout=timeout)
                _conn.request("POST", path, body=data, headers=headers)
                resp = _conn.getresponse()
                raw = resp.read()
                if resp.getheader("Connection", "").lower() == "close":
                    _conn.close()
                    _conn = None
                return resp.status, raw
            except Exception:
                try:
                    if _conn is not None:
                        _conn.close()
                except Exception:
                    pass
                _conn = None
                if attempt == 1:
                    raise
        raise RuntimeError("连接失败")


def ds_chat(messages: list, key: str, temperature: float = 0.3, max_tokens: int = 400,
            json_mode: bool = False, timeout: int = 12) -> dict:
    global MODEL
    with _model_lock:
        model = MODEL
    body = {"model": model, "messages": messages, "temperature": temperature,
            "max_tokens": max_tokens, "stream": False}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    status, raw = _post(body, key, timeout)
    if status in (400, 404) and model != MODEL_FALLBACK:
        log("模型 %s 不被接受（HTTP %s），改用 %s" % (model, status, MODEL_FALLBACK))
        with _model_lock:
            MODEL = MODEL_FALLBACK
        body["model"] = MODEL_FALLBACK
        status, raw = _post(body, key, timeout)
    if status >= 400:
        raise RuntimeError("DeepSeek HTTP %s: %s" % (status, raw.decode("utf-8", "replace")[:300]))
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        raise RuntimeError("DeepSeek 返回不是 JSON（HTTP %s）" % status)


def _content(resp: dict) -> str:
    try:
        return resp["choices"][0]["message"]["content"] or ""
    except Exception:
        raise RuntimeError("DeepSeek 返回结构异常")


NEUTRAL = {"intent": "看不出来", "needs": "先按字面接", "advice": "先接住，再给具体回应",
           "danger": 3, "literal": 0.6, "should_reply": 0.7, "tension": 0.4}

_CACHE: dict = {}
_PREV: dict = {}
_LAST: dict = {}
_LOCKS: dict = {}
_CACHE_TTL = 90.0

_REPLIES: dict = {}
_STYLE: dict = {}
_REPLY_TTL = 90.0
_LAST_SKILL = {"skill": "", "ts": 0.0}
_LAST_PLATFORM = {"app": "wechat"}

WECHAT_EMOJI = set("""微笑 呲牙 偷笑 捂脸 破涕为笑 旺柴 吃瓜 耶 强 抱拳 爱心 玫瑰 蛋糕 红包 666
白眼 调皮 得意 叹气 苦涩 大哭 流泪 害羞 发呆 机智 鼓掌 握手 胜利 礼物 咖啡 啤酒 庆祝 亲亲
可怜 无语 汗 天啊 打脸 哇 翻白眼 让我看看 裂开 加油 太阳 月亮 愉快 坏笑 抠鼻 擦汗""".split())

QQ_MAP = {"捂脸": "🤦", "微笑": "🙂", "呲牙": "😁", "流泪": "😭", "偷笑": "🤭", "强": "👍",
          "抱拳": "🙏", "爱心": "❤️", "旺柴": "🐶", "吃瓜": "🍉", "耶": "✌️", "加油": "💪",
          "玫瑰": "🌹", "蛋糕": "🎂", "红包": "🧧", "666": "👍", "破涕为笑": "😂", "大哭": "😭",
          "得意": "😏", "调皮": "😜", "白眼": "🙄", "发呆": "😐", "害羞": "😊", "鼓掌": "👏",
          "握手": "🤝", "胜利": "✌️", "礼物": "🎁", "咖啡": "☕", "啤酒": "🍺", "庆祝": "🎉"}


def _clean_replies(replies: list, platform: str) -> list:
    """微信只留白名单里的 [名称]，最多 1 个；QQ 把 [名称] 换成对应 emoji。"""
    out = []
    for r in replies or []:
        r = str(r)
        if platform == "qq":
            r = re.sub(r"\[([^\[\]]{1,6})\]", lambda m: QQ_MAP.get(m.group(1), ""), r)
        else:
            names = [n for n in re.findall(r"\[([^\[\]]{1,6})\]", r) if n in WECHAT_EMOJI][:1]
            r = re.sub(r"\[([^\[\]]{1,6})\]", "", r)
            if names:
                r = r.rstrip() + " [" + names[0] + "]"
        r = re.sub(r"\s{2,}", " ", r).strip()
        if r and len(r) <= 120:
            out.append(r)
    return out


def _parse_replies(content: str) -> list:
    s = (content or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    items = []
    try:
        obj = json.loads(s)
        if isinstance(obj, list):
            items = [str(x) for x in obj]
        elif isinstance(obj, dict):
            items = [str(x) for x in (obj.get("replies") or obj.get("candidates") or [])]
    except Exception:
        for ln in s.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            ln = re.sub(r"^\s*(?:\d+[.)、]|[-*])\s*", "", ln)
            try:
                v = json.loads(ln)
                if isinstance(v, list):
                    items.extend(str(x) for x in v)
                    continue
                if isinstance(v, str):
                    items.append(v)
                    continue
            except Exception:
                pass
            items.append(ln.strip('"').strip("'"))
    out = []
    for it in items:
        t = str(it).strip().strip('"').strip("'").strip()
        if t and not t.startswith("{") and len(t) <= 120:
            out.append(t)
    return out[:3]


def _extract_json(text: str) -> dict:
    s = (text or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:
        pass
    i, j = s.find("{"), s.rfind("}")
    if i >= 0 and j > i:
        frag = s[i:j + 1]
        try:
            return json.loads(frag)
        except Exception:
            return json.loads(re.sub(r",\s*([}\]])", r"\1", frag))
    raise ValueError("模型没有输出 JSON")


def _hash(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:20]


def _conv_lock(key: str) -> threading.Lock:
    with _lock:
        return _LOCKS.setdefault(key, threading.Lock())


def _clip(text, n=24) -> str:
    s = str(text or "").strip().replace("\n", " ")
    return s[:n]


def _fp_texts(texts) -> str:
    norm = [re.sub(r"\s+", " ", str(t or "")).strip() for t in texts][-3:]
    return hashlib.sha1("\n".join(norm).encode("utf-8")).hexdigest()[:20]


def _fp_state(state: dict) -> str:
    msgs = ((state or {}).get("chat") or {}).get("messages") or []
    return _fp_texts([m.get("text") for m in msgs])


def _fp_user(text: str) -> str:
    m = re.search(r"<<<对话开始>>>(.*?)<<<对话结束>>>", text or "", re.S)
    body = m.group(1) if m else (text or "")
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    texts = [re.sub(r"^(我|对方|her|me|她|他)(（[^）]*）|\([^)]*\))?\s*[：:]\s*", "", ln) for ln in lines]
    return _fp_texts(texts)


def _rank_fast(questions: dict, state: dict):
    q = questions.get("best_reply") or {}
    crit = q.get("criteria") or {}
    if not isinstance(crit, dict) or not crit:
        return None
    keys = list(crit.keys())
    danger = _LAST.get(_hash(state), {}).get("danger", 3)
    if danger >= 7 and "reply_c" in keys:
        choice = "reply_c"
    elif danger >= 4 and "reply_a" in keys:
        choice = "reply_a"
    elif "reply_b" in keys:
        choice = "reply_b"
    else:
        choice = keys[0]
    rest = max(0.05, (1.0 - 0.68) / max(1, len(keys) - 1))
    return {k: (0.68 if k == choice else round(rest, 3)) for k in keys}, choice


def _build_answers(data: dict) -> dict:
    def num(v, lo, hi, default):
        try:
            return max(lo, min(hi, float(v)))
        except (TypeError, ValueError):
            return default

    intent = _clip(data.get("intent") or NEUTRAL["intent"], 18)
    needs = _clip(data.get("needs") or NEUTRAL["needs"], 18)
    advice = _clip(data.get("advice") or NEUTRAL["advice"], 26)
    danger = num(data.get("danger"), 0, 9, 3)
    return {
        "true_intent": {"type": "choice", "choice": intent, "confidence": 0.7, "probabilities": {intent: 0.7}},
        "she_needs": {"type": "choice", "choice": needs, "confidence": 0.65, "probabilities": {needs: 0.65}},
        "best_action": {"type": "choice", "choice": advice, "confidence": 0.7, "probabilities": {advice: 0.7}},
        "danger_level": {"type": "score", "score": danger, "confidence": 0.6,
                         "legend": {str(i): "" for i in range(10)},
                         "probabilities": {str(int(round(danger))): 1.0}},
        "literal_question": {"type": "noul", "noul": num(data.get("literal"), 0, 1, 0.6)},
        "should_reply_now": {"type": "noul", "noul": num(data.get("should_reply"), 0, 1, 0.7)},
        "tension_resolved": {"type": "noul", "noul": num(data.get("tension"), 0, 1, 0.4)},
    }


def analyse(body: dict, key: str) -> dict:
    state = body.get("state") or {}
    questions = body.get("questions") or {}

    if list(questions.keys()) == ["best_reply"]:
        fast = _rank_fast(questions, state)
        if fast:
            probs, choice = fast
            log("rank fast -> " + choice)
            return {"answers": {"best_reply": {"type": "choice", "choice": choice,
                                               "confidence": 0.68, "probabilities": probs}},
                    "usage": {"input_tokens": 0, "output_tokens": 0}}

    conv = _hash(state)
    ck = _hash({"conv": conv, "q": list(questions.keys())})
    hit = _CACHE.get(ck)
    mode0 = str(((state.get("chat") or {}).get("mode")) or "")
    if mode0 in ("regen", "manual"):
        hit = None
    if hit and time.time() - hit[0] < _CACHE_TTL:
        log("analyse cache hit")
        return hit[1]

    lock = _conv_lock(conv)
    if not lock.acquire(timeout=0.8):
        prev = _PREV.get(conv)
        if prev:
            log("analyse busy -> 用上一次结果（连续消息）")
            return prev
        lock.acquire()
    try:
        hit = _CACHE.get(ck)
        if hit and time.time() - hit[0] < _CACHE_TTL:
            return hit[1]
        chat = state.get("chat") or {}
        title = str(chat.get("title") or "")
        mode = str(chat.get("mode") or "")
        memory = _load_mem(title) if title else ""
        rel = chat.get("relationship") or ""
        platform = str(chat.get("app") or "wechat")
        _LAST_PLATFORM["app"] = platform
        skill = pick_skill(rel)
        if chat.get("is_group") and skill == "romance":
            skill = "general"
        msgs = chat.get("messages") or []
        lines = []
        for m in msgs[-20:]:
            who = "我" if m.get("from") == "me" else "对方"
            ts = str(m.get("time") or "").strip()
            lines.append(((ts + "  ") if ts else "") + who + "：" + str(m.get("text", ""))[:300])
        transcript = "\n".join(lines)
        style = _STYLE.get(skill, "")
        samples = [str(x).strip() for x in (chat.get("style_samples") or []) if str(x).strip()][-12:]
        if samples:
            style = "\n".join(samples)
        mem_block = ("\n\n【这个人的记忆（长期，供参考，别直接复述）】\n" + memory) if memory else ""
        mode_block = ""
        if mode == "manual":
            mode_block = ("\n\n【这次是我想主动发消息，不用等对方回】参考我最后说的话："
                          "要么补一句（补充/解释/延伸上一条），要么顺着我的话题开个新话题。"
                          "三条候选都写成「我」接下来可以发出去的话，不要写成对对方的回应，不要提问式审问。")
        elif mode == "regen":
            mode_block = "\n\n【换一组】换一个角度重新写，别和刚才的重复。"
        system = (SKILL[(skill, "analysis")] + "\n\n---\n\n" + SKILL[(skill, "draft")] + mem_block + mode_block +
                  "\n\n一次做完两件事：先按上面的判断口径做判断，再写 3 条候选回复。只输出一个 JSON 对象："
                  '{"intent":"≤16字","needs":"≤16字","advice":"≤24字","danger":0,'
                  '"literal":0.6,"should_reply":0.7,"tension":0.3,'
                  '"replies":["稳健","会撩或自然","强势或边界"],"reason":"≤20字"}' +
                  "\n\n对话里带了时间（年月日时分）。判断时用上：隔了多久才回、是不是深夜/上班时间、"
                  "是不是连着发没等回复；advice 里必要时点出节奏（例如「隔了三小时，先别追问」）。" +
                  ("\n\n可以在句尾带 1 个 emoji（如 😅 😂 🙃 😭 👍 🤭），不要用 [名称] 这种写法。"
                   if platform == "qq" else
                   "\n\n可以在句尾带 1 个微信内置表情，写成 [名称]，只能用这些：微笑 呲牙 偷笑 捂脸 "
                   "破涕为笑 旺柴 吃瓜 耶 强 抱拳 爱心 玫瑰 666 白眼 调皮 得意 叹气 苦涩。不要自造名字，"
                   "不加也可以。"))
        user = ("关系：" + (rel or "未说明") + "\n最新一条来自：" +
                ("我" if (chat.get("latest_from") == "me") else "对方") +
                ("\n\n我平时是这么说话的（回复要模仿这些的长度、用词、标点和口头禅，别写成另一个人的语气）：\n" + style if style else "") +
                "\n\n对话（越靠下越新）：\n" + transcript + "\n\n请判断并给出 3 条候选。")
        t0 = time.time()
        data, resp = None, {}
        attempts = ((True, "", 700), (False, "\n\n只输出 JSON 对象，不要任何解释，不要 Markdown 围栏。", 700))
        for idx, (jm, extra, mx) in enumerate(attempts):
            try:
                resp = ds_chat([{"role": "system", "content": system + extra},
                                {"role": "user", "content": user}],
                               key, temperature=(0.75 if mode in ("regen", "manual") else 0.2),
                               max_tokens=mx, json_mode=jm, timeout=JUDGE_TIMEOUT)
                raw = _content(resp)
                fin = ((resp.get("choices") or [{}])[0] or {}).get("finish_reason")
                data = _extract_json(raw)
                if isinstance(data, list):
                    data = next((x for x in data if isinstance(x, dict)), None)
                if isinstance(data, dict):
                    break
                log("analyse 第%d次不是对象(%s)：%r" % (idx + 1, fin, raw[:120]))
            except Exception as e:
                log("analyse 第%d次失败（%.1fs）：%s" % (idx + 1, time.time() - t0, str(e)[:120]))
            data = None
        if not isinstance(data, dict):
            prev = _PREV.get(conv)
            if prev:
                log("analyse 兜底：用上一次结果")
                return prev
            log("analyse 两次都失败，用中性结果")
            data = dict(NEUTRAL)
            resp = {}
        answers = _build_answers(data)
        _LAST_SKILL.update({"skill": skill, "ts": time.time()})
        replies = [str(x).strip() for x in (data.get("replies") or []) if str(x).strip()][:3]
        replies = _clean_replies(replies, platform)
        if len(replies) >= 3:
            _REPLIES[_fp_state(state)] = (time.time(), replies, skill)
        _LAST[conv] = {"danger": float(answers["danger_level"]["score"]), "ts": time.time()}
        result = {"answers": answers, "usage": {"input_tokens": (resp.get("usage") or {}).get("prompt_tokens"),
                                                "output_tokens": (resp.get("usage") or {}).get("completion_tokens")}}
        _CACHE[ck] = (time.time(), result)
        _PREV[conv] = result
        if len(_CACHE) > 200:
            for k, _ in sorted(_CACHE.items(), key=lambda kv: kv[1][0])[:100]:
                _CACHE.pop(k, None)
        _usage_add((resp.get("usage") or {}).get("prompt_tokens"), (resp.get("usage") or {}).get("completion_tokens"))
        if title:
            try:
                need = not memory
                if not need:
                    try:
                        need = time.time() - _mem_path(title).stat().st_mtime > 1800
                    except Exception:
                        need = True
                if need:
                    threading.Thread(target=_update_memory, args=(title, msgs, rel, key), daemon=True).start()
            except Exception:
                pass
        log("analyse style=%d skill=%s intent=%s advice=%s danger=%.0f %.1fs" % (
            len(samples), skill, answers["true_intent"]["choice"], answers["best_action"]["choice"],
            answers["danger_level"]["score"], time.time() - t0))
        return result
    finally:
        lock.release()


def _update_memory(title: str, msgs: list, rel: str, key: str) -> None:
    """用最近对话刷新这个人的记忆卡（一次很小的调用，失败就跳过）。"""
    try:
        lines = []
        for m in msgs[-30:]:
            who = "我" if m.get("from") == "me" else "对方"
            lines.append(who + "：" + str(m.get("text", ""))[:200])
        prompt = ("根据下面的聊天，用 120 字以内总结「对方」这个人的长期记忆，供以后回复参考。"
                  "写成短句，包含：她是谁/什么关系、在意什么、雷点、最近的承诺或事件、说话风格。"
                  "只写观察到的事实，不要编。\n关系：" + (rel or "未说明") + "\n" + "\n".join(lines))
        resp = ds_chat([{"role": "user", "content": prompt}], key, temperature=0.3, max_tokens=220, timeout=12)
        text = _content(resp).strip()
        if text:
            _save_mem(title, text[:400])
            log("memory updated: " + title)
    except Exception as e:
        log("memory 更新失败: " + str(e)[:80])


def _rel_from_user_text(text: str) -> str:
    m = re.search(r"relationship\s*:\s*(.+)", text or "", re.I)
    return m.group(1).strip() if m else ""


def draft(body: dict, key: str) -> dict:
    msgs = list(body.get("messages") or [])
    user_text = ""
    for m in msgs:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            user_text += m["content"]
    skill = pick_skill(_rel_from_user_text(user_text))
    if _LAST_SKILL["skill"] and time.time() - _LAST_SKILL["ts"] < 90:
        skill = _LAST_SKILL["skill"]
    sm = re.search(r"我平时是这么说话的[^\n]*\n(.*?)(?:\n\n|$)", user_text, re.S)
    if sm and len(sm.group(1).strip()) > 4:
        _STYLE[skill] = "\n".join(sm.group(1).strip().splitlines()[:6])[:400]
    fp = _fp_user(user_text)
    hit = _REPLIES.get(fp)
    if hit and time.time() - hit[0] < _REPLY_TTL and hit[2] == skill:
        log("draft cache hit skill=%s" % skill)
        return {"id": "local", "object": "chat.completion", "created": int(time.time()), "model": "local",
                "choices": [{"index": 0, "message": {"role": "assistant",
                                                     "content": json.dumps(hit[1], ensure_ascii=False)},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
    if msgs and msgs[0].get("role") == "system":
        msgs[0] = {"role": "system", "content": SKILL[(skill, "draft")] + "\n\n---\n\n" + str(msgs[0].get("content") or "")}
    else:
        msgs.insert(0, {"role": "system", "content": SKILL[(skill, "draft")]})
    temperature = min(float(body.get("temperature") or 1.0), 1.2)
    max_tokens = min(int(body.get("max_tokens") or 300), 300)
    t0 = time.time()
    resp = ds_chat(msgs, key, temperature=temperature, max_tokens=max_tokens, json_mode=False, timeout=DRAFT_TIMEOUT)
    replies = _parse_replies(_content(resp))
    if len(replies) < 3:
        log("draft 只解析出 %d 条，重试一次" % len(replies))
        msgs2 = msgs + [{"role": "user", "content": "只输出 3 条，JSON 数组，每条一句，不要解释。"}]
        resp = ds_chat(msgs2, key, temperature=min(1.2, temperature + 0.1),
                       max_tokens=max_tokens, json_mode=False, timeout=DRAFT_TIMEOUT)
        replies = _parse_replies(_content(resp))
    replies = _clean_replies(replies, _LAST_PLATFORM.get("app", "wechat"))
    _usage_add((resp.get("usage") or {}).get("prompt_tokens"), (resp.get("usage") or {}).get("completion_tokens"))
    log("draft ok skill=%s %d条 %.1fs" % (skill, len(replies), time.time() - t0))
    if replies:
        resp = dict(resp)
        resp["choices"] = [{"index": 0, "message": {"role": "assistant",
                                                    "content": json.dumps(replies, ensure_ascii=False)},
                            "finish_reason": "stop"}]
    return resp


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, obj, code: int = 200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _err(self, msg: str, code: int = 502):
        log("ERROR %s: %s" % (code, str(msg)[:200]))
        try:
            self._send({"error": {"message": msg}}, code)
        except Exception:
            pass

    def _key(self) -> str:
        auth = self.headers.get("Authorization") or ""
        return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    def do_GET(self):
        p = self.path.split("?")[0].rstrip("/")
        if p.endswith("/auth/key"):
            return self._send({"data": {"label": "local-deepseek", "limit": None, "usage": 0, "is_free_tier": False}})
        if p.endswith("/models"):
            return self._send({"data": [{"id": "deepseek-chat", "name": "deepseek-chat"}]})
        if p.endswith("/stats"):
            return self._send({"ok": True, "text": _usage_text()})
        return self._send({"ok": True, "model": MODEL})

    def do_POST(self):
        p = self.path.split("?")[0]
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._err("请求体不是 JSON", 400)
        key = self._key()
        if not key:
            return self._err("没有 API key：请在软件设置里把 DeepSeek 的 key 填到「判断接口」和「回复接口」两处（可以填同一个）。", 401)
        try:
            if p.endswith("/api/alpha/decisions") or p.endswith("/decisions"):
                try:
                    return self._send(analyse(body, key))
                except Exception as e:
                    log("analyse 崩了，返回中性：%s" % str(e)[:160])
                    return self._send({"answers": _build_answers(dict(NEUTRAL)), "usage": {}})
            if p.endswith("chat/completions"):
                return self._send(draft(body, key))
            return self._err("未知路径 " + p, 404)
        except Exception as e:
            return self._err(str(e), 502)


def main():
    class _Server(ThreadingHTTPServer):
        allow_reuse_address = False  # 防止同时跑两个适配器抢同一个端口

    try:
        srv = _Server(("127.0.0.1", PORT), Handler)
    except OSError:
        log("端口 %s 已被占用，可能已有适配器在运行，退出" % PORT)
        return
    srv.daemon_threads = True
    log("adapter 启动: 端口 %s 模型 %s -> %s" % (PORT, MODEL, os.environ.get("JEV_DS_UPSTREAM", "https://api.deepseek.com/chat/completions")))
    print("adapter on %s model=%s" % (PORT, MODEL))
    srv.serve_forever()


if __name__ == "__main__":
    main()

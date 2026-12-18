#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ai_daily_push.py — 抓最新 AI 资讯，汇总成中文日报，推送到微信

零第三方依赖（仅标准库；装了 lxml 会自动用它做容错解析），Python 3.9+
可直接跑在 GitHub Actions / 本机 / 云函数上。

用法:
    python ai_daily_push.py --dry-run              # 只抓取+生成，不推送
    python ai_daily_push.py                        # 抓取并推送到所有已配置通道
    python ai_daily_push.py --hours 24 --top 20    # 时间窗 24 小时 / 最多 20 条
    python ai_daily_push.py --channel sct,pp       # 只推指定通道: sct / pp / wecom / bark
    python ai_daily_push.py --list-sources         # 查看资讯源清单

环境变量（或同目录 config.json，键名去掉大写和下划线）:
    SCT_KEY          Server酱 SendKey        https://sct.ftqq.com
    PUSHPLUS_TOKEN   PushPlus token          https://www.pushplus.plus
    WECOM_WEBHOOK    企业微信群机器人 webhook 完整 URL
    BARK_URL         Bark 推送 URL（可选，iOS）
"""
from __future__ import annotations

import argparse
import difflib
import gzip
import io
import json
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

try:  # 可选：容错解析（很多 feed 含非法字符 / 未定义实体 / 巨大文档）
    from lxml import etree as LET
except Exception:  # pragma: no cover
    LET = None

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE_DIR, "out")
STATE_FILE = os.path.join(BASE_DIR, "state", "pushed.json")

# 日报里显示的时间用东八区，不依赖运行环境的系统时区（GitHub Actions 是 UTC）
TZ_OFFSET = int(os.environ.get("TZ_OFFSET", "8"))
LOCAL_TZ = timezone(timedelta(hours=TZ_OFFSET))


def to_local(dt: datetime) -> datetime:
    return dt.astimezone(LOCAL_TZ)

CAT_TITLE = {
    "official": "🏢 官方动态",
    "cn": "🇨🇳 中文资讯",
    "paper": "📄 论文 · 研究",
    "oss": "🛠 开源 · 工具",
    "industry": "📈 行业 · 资本",
}
CAT_ORDER = ["official", "cn", "paper", "oss", "industry"]

# per_cap: 每个源最多取几条（防止论文源把版面占满）
# win:     该源单独的时间窗（小时）。大厂博客更新慢，放宽到 96h，否则经常一条都进不来
SOURCES = [
    # ---------- 大厂官方 ----------
    dict(name="OpenAI", url="https://openai.com/news/rss.xml", cat="official", weight=5, per_cap=6, win=96),
    dict(name="Google DeepMind", url="https://deepmind.google/blog/rss.xml", cat="official", weight=5, per_cap=5, win=96),
    dict(name="Google AI", url="https://blog.google/technology/ai/rss/", cat="official", weight=4, per_cap=4, win=96),
    dict(name="HuggingFace", url="https://huggingface.co/blog/feed.xml", cat="official", weight=4, per_cap=5, win=96),
    # ---------- 论文 / 研究 ----------
    dict(name="HF Daily Papers", url="https://huggingface.co/api/daily_papers", cat="paper",
         weight=4, per_cap=5, kind="hf"),
    dict(name="arXiv cs.AI",
         url="https://export.arxiv.org/api/query?search_query=cat:cs.AI&sortBy=submittedDate"
             "&sortOrder=descending&max_results=25",
         cat="paper", weight=3, per_cap=4),
    dict(name="arXiv cs.CL",
         url="https://export.arxiv.org/api/query?search_query=cat:cs.CL&sortBy=submittedDate"
             "&sortOrder=descending&max_results=20",
         cat="paper", weight=3, per_cap=3),
    dict(name="BAIR Blog", url="https://bair.berkeley.edu/blog/feed.xml", cat="paper", weight=3, per_cap=3),
    # ---------- 开源 / 社区 ----------
    dict(name="Hacker News",
         url="https://hnrss.org/newest?q=AI+OR+LLM+OR+GPT+OR+Claude+OR+Gemini&points=80",
         cat="oss", weight=4, per_cap=4),
    dict(name="GitHub Trending", url="https://mshibanami.github.io/GitHubTrendingRSS/daily/all.xml",
         cat="oss", weight=3, per_cap=4, require_ai=True),
    dict(name="Simon Willison", url="https://simonwillison.net/atom/everything/", cat="oss", weight=3, per_cap=3),
    # ---------- 行业 / 深度 ----------
    dict(name="TechCrunch AI", url="https://techcrunch.com/category/artificial-intelligence/feed/",
         cat="industry", weight=4, per_cap=4),
    dict(name="The Decoder", url="https://the-decoder.com/feed/", cat="industry", weight=3, per_cap=4),
    dict(name="VentureBeat AI", url="https://venturebeat.com/category/ai/feed/", cat="industry", weight=3, per_cap=3),
    dict(name="MIT Tech Review",
         url="https://www.technologyreview.com/topic/artificial-intelligence/feed",
         cat="industry", weight=3, per_cap=3),
    dict(name="Wired AI", url="https://www.wired.com/feed/tag/ai/latest/rss", cat="industry", weight=3, per_cap=3),
    dict(name="Import AI", url="https://importai.substack.com/feed", cat="industry", weight=3, per_cap=3),
    dict(name="Ars Technica", url="https://feeds.arstechnica.com/arstechnica/technology-lab",
         cat="industry", weight=2, per_cap=3),
    # ---------- 中文 ----------
    dict(name="量子位", url="https://www.qbitai.com/feed", cat="cn", weight=4, per_cap=6),
    dict(name="InfoQ 中文", url="https://www.infoq.cn/feed/ai", cat="cn", weight=3, per_cap=5),
    dict(name="Solidot", url="https://www.solidot.org/index.rss", cat="cn", weight=3, per_cap=4),
    dict(name="雷锋网", url="https://www.leiphone.com/feed", cat="cn", weight=2, per_cap=3),
]

# 中文源里夹杂大量非 AI 内容，命中关键词才保留；英文源不筛
CN_AI_KEYWORDS = (
    "AI", "ai", "人工智能", "大模型", "大语言模型", "模型", "agent", "智能体", "OpenAI", "GPT",
    "Claude", "Gemini", "DeepSeek", "通义", "文心", "豆包", "Kimi", "Qwen", "Llama", "英伟达",
    "NVIDIA", "算力", "机器学习", "深度学习", "神经网络", "多模态", "AIGC", "机器人", "自动驾驶",
    "芯片", "推理", "训练", "Transformer", "RAG", "向量", "提示词", "AGI", "智能",
)

# 全站 trending 里混着 bitcoin 之类的，必须命中这些才留
AI_STRICT_KEYWORDS = (
    " ai", "ai ", "llm", "gpt", "agent", "neural", "diffusion", "transformer", "inference",
    "machine learning", "deep learning", "embedding", "vector", "rag", "chatbot", "multimodal",
    "fine-tun", "quantiz", "llama", "qwen", "mistral", "stable diffusion", "text-to-", "vision model",
    "openai", "anthropic", "claude", "gemini", "deepseek", "mcp", "prompt",
)


# ---------------------------------------------------------------- 抓取
def http_get(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/rss+xml, application/atom+xml, application/json, text/xml, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        enc = (r.headers.get("Content-Encoding") or "").lower()
    # 有些站（如 deepmind.google）不管 Accept-Encoding 就直接回 gzip
    if raw[:2] == b"\x1f\x8b" or "gzip" in enc:
        try:
            raw = gzip.decompress(raw)
        except Exception:
            try:
                raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
            except Exception:
                pass
    elif raw[:2] == b"\x78\x9c" or "deflate" in enc:
        try:
            raw = zlib.decompress(raw)
        except Exception:
            try:
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)
            except Exception:
                pass
    return raw


def strip_html(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    for a, b in (
        ("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'),
        ("&#39;", "'"), ("&apos;", "'"), ("&ldquo;", "“"), ("&rdquo;", "”"),
        ("&hellip;", "…"), ("&mdash;", "—"), ("&ndash;", "–"),
    ):
        s = s.replace(a, b)
    s = re.sub(r"&#\d+;", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def clip(s: str, n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def disp_width(s: str) -> int:
    """显示宽度：中文/全角算 2 格，英文算 1 格。手机上按这个算行宽才准。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def clip_disp(s: str, max_w: int) -> str:
    """按显示宽度截断，保证标题在手机上一行放得下。"""
    s = re.sub(r"\s+", " ", (s or "")).strip()
    if disp_width(s) <= max_w:
        return s
    out, w = [], 0
    for c in s:
        cw = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if w + cw > max_w - 1:
            break
        out.append(c)
        w += cw
    return "".join(out).rstrip(" ，。；、,.;:：") + "…"


def parse_dt(text: str):
    if not text:
        return None
    text = text.strip()
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        pass
    for fmt in (
        "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d",
    ):
        try:
            dt = datetime.strptime(text, fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            continue
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def xml_root(raw: bytes):
    """优先 lxml(recover)，失败回退标准库，再回退去掉非法控制符后重试。"""
    if LET is not None:
        try:
            root = LET.fromstring(raw, LET.XMLParser(recover=True, huge_tree=True, resolve_entities=False))
            if root is not None:
                return root
        except Exception:
            pass
    try:
        return ET.fromstring(raw)
    except Exception:
        cleaned = re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"", raw)
        return ET.fromstring(cleaned)


def _localname(tag) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _child_text(el, *names) -> str:
    for child in el:
        if _localname(child.tag) in names:
            if child.text and child.text.strip():
                return child.text.strip()
            return "".join(child.itertext()).strip()
    return ""


def _entry_link(el) -> str:
    for child in el:
        if _localname(child.tag) != "link":
            continue
        href = child.get("href")
        rel = (child.get("rel") or "alternate").lower()
        if href and rel == "alternate":
            return href.strip()
    for child in el:
        if _localname(child.tag) == "link" and child.get("href"):
            return child.get("href").strip()
    return _child_text(el, "link").strip()


def clean_summary(s: str) -> str:
    """HN 那类 feed 的 description 是 'Article URL: ... Comments URL: ...'，留着没用。"""
    s = strip_html(s)
    s = re.sub(r"(?i)^article url:\s*\S+\s*", "", s)
    s = re.sub(r"(?i)comments url:\s*\S+\s*", "", s)
    s = re.sub(r"(?i)^points:\s*\d+\s*#\s*comments:\s*\d+\s*", "", s)
    return s.strip()


def parse_rss(raw: bytes, src: dict, now: datetime) -> list[dict]:
    root = xml_root(raw)
    out = []
    for el in root.iter():
        if _localname(el.tag) not in ("item", "entry"):
            continue
        title = strip_html(_child_text(el, "title"))
        if not title:
            continue
        summary = clean_summary(_child_text(el, "description", "summary", "content", "encoded"))
        dt = parse_dt(_child_text(el, "pubdate", "published", "updated", "date", "created")) or now
        out.append(dict(
            title=title, link=_entry_link(el), summary=summary, dt=dt,
            source=src["name"], cat=src["cat"], weight=src.get("weight", 3),
            win=src.get("win"), require_ai=bool(src.get("require_ai")),
        ))
    return out


def parse_hf(src: dict, now: datetime) -> list[dict]:
    data = json.loads(http_get(src["url"]).decode("utf-8", "ignore"))
    rows = data if isinstance(data, list) else (data.get("dailyPapers") or [])
    out = []
    for row in rows:
        paper = row.get("paper") or row
        title = strip_html(paper.get("title") or "")
        if not title:
            continue
        pid = paper.get("id", "")
        dt = parse_dt(paper.get("submittedOnDailyAt") or paper.get("publishedAt") or "") or now
        up = row.get("upvotes", paper.get("upvotes", 0)) or 0
        authors = ", ".join(a.get("name", "") for a in (paper.get("authors") or [])[:3])
        out.append(dict(
            title=title,
            link=f"https://huggingface.co/papers/{pid}" if pid else "https://huggingface.co/papers",
            summary=clean_summary(paper.get("summary") or ""),
            dt=dt, source=f"HF Papers ↑{up}", cat=src["cat"],
            weight=src.get("weight", 3) + (1 if up >= 30 else 0), extra=authors,
            win=src.get("win"), require_ai=False,
        ))
    return out


def fetch_source(src: dict, now: datetime):
    try:
        items = parse_hf(src, now) if src.get("kind") == "hf" else parse_rss(http_get(src["url"]), src, now)
        return src, items, ""
    except urllib.error.HTTPError as e:
        return src, [], f"HTTP {e.code}"
    except Exception as e:
        return src, [], f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------- 处理
def keep(item: dict, now: datetime, hours: int) -> bool:
    if item["dt"] > now + timedelta(hours=6):  # 时间戳乱标成未来的，按现在算
        item["dt"] = now
    win = item.get("win") or hours  # 该源自己的时间窗
    if now - item["dt"] > timedelta(hours=win):
        return False
    blob = (item["title"] + " " + item["summary"][:300]).lower()
    if item["cat"] == "cn":
        if not any(k in item["title"] + " " + item["summary"][:200] for k in CN_AI_KEYWORDS):
            return False
    if item.get("require_ai"):
        if not any(k in blob for k in AI_STRICT_KEYWORDS):
            return False
    return True


def norm_title(t: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", t.lower())


def dedup(items: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    kept: list[dict] = []
    fuzzy_budget = 400  # 条目太多时放弃近重复模糊比对，避免 O(n²) 拖慢
    for it in items:
        key = norm_title(it["title"])[:70]
        if not key:
            continue
        dup = seen.get(key)
        if dup is None and len(kept) < fuzzy_budget:
            for k2, it2 in seen.items():
                if abs(len(k2) - len(key)) < 25 and difflib.SequenceMatcher(None, key, k2).ratio() > 0.90:
                    dup = it2
                    break
        if dup is not None:
            if it["weight"] > dup["weight"]:
                dup.update({k: it[k] for k in ("title", "link", "summary", "source", "weight")})
            elif it["source"] not in dup["source"]:
                dup["source"] = dup["source"] + " / " + it["source"]
            continue
        seen[key] = it
        kept.append(it)
    return kept


def score(it: dict, now: datetime) -> float:
    hours = max(0.0, (now - it["dt"]).total_seconds() / 3600.0)
    return it["weight"] * 10 - hours * 0.35


def diversify(items: list[dict], per_source: int = 3, limit: int = 0) -> list[dict]:
    """同一个源最多占 per_source 条，防止单个源把整份日报刷满；不够再按分数补齐。"""
    picked, cnt = [], {}
    for it in items:
        k = it["source"].split(" / ")[0]
        if cnt.get(k, 0) >= per_source:
            continue
        cnt[k] = cnt.get(k, 0) + 1
        picked.append(it)
        if limit and len(picked) >= limit:
            return picked
    if limit and len(picked) < limit:
        have = {id(p) for p in picked}
        for it in items:
            if id(it) in have:
                continue
            picked.append(it)
            if len(picked) >= limit:
                break
    return picked


def pick_top(items: list[dict], n: int = 3) -> list[dict]:
    """每个分类最多贡献 1 条，避免"今日必看"被同一个源刷满。"""
    picked, used_cat = [], set()
    for it in items:
        if it["cat"] in used_cat:
            continue
        picked.append(it)
        used_cat.add(it["cat"])
        if len(picked) >= n:
            return picked
    for it in items:  # 分类不够就按分数补齐
        if id(it) in {id(p) for p in picked}:
            continue
        picked.append(it)
        if len(picked) >= n:
            break
    return picked


def render(items: list[dict], now: datetime, hours: int, src_ok: int, src_total: int) -> str:
    local = to_local(now)
    items = sorted(items, key=lambda x: score(x, now), reverse=True)
    top = pick_top(items)
    top_ids = {id(p) for p in top}
    rest = [i for i in items if id(i) not in top_ids]

    # 手机端：正文不放 h1（通知标题已经有了），每条信息标题即链接，点一下直达原文
    lines = [
        f"> {local:%m-%d %H:%M} · 过去 {hours} 小时 · {src_ok}/{src_total} 源有更新 · {len(items)} 条",
        "",
    ]

    if top:
        lines += ["## 🔥 今日必看", ""]
        for n, it in enumerate(top, 1):
            lines.append(f"### {n}. [{clip_disp(it['title'], 120)}]({it['link']})")
            if it.get("summary"):
                lines.append(clip_disp(it["summary"], 70))
            lines.append(f"{it['source']} · {to_local(it['dt']):%m-%d %H:%M}")
            lines.append("")

    for cat in CAT_ORDER:
        group = sorted([i for i in rest if i["cat"] == cat],
                       key=lambda x: (score(x, now), x["dt"]), reverse=True)
        if not group:
            continue
        lines += [f"## {CAT_TITLE[cat]}", ""]
        for it in group:
            lines.append(f"- [{clip_disp(it['title'], 110)}]({it['link']})")
            lines.append(f"  {it['source']} · {to_local(it['dt']):%m-%d %H:%M}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- 推送
def load_conf() -> dict:
    conf = {}
    path = os.path.join(BASE_DIR, "config.json")
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                conf = {k.lower(): v for k, v in (json.load(f) or {}).items()}
            # 允许 config.json 里写 {"SCT_KEY": "..."} 这种大写形式
            conf = {k.lower(): v for k, v in conf.items()}
        except Exception as e:
            print(f"[warn] config.json 解析失败: {e}", file=sys.stderr)
    for key, env in (("sct_key", "SCT_KEY"), ("pushplus_token", "PUSHPLUS_TOKEN"),
                     ("wecom_webhook", "WECOM_WEBHOOK"), ("bark_url", "BARK_URL")):
        if os.environ.get(env):
            conf[key] = os.environ[env].strip()
    # 模板里的空字符串 / 说明字段不算已配置
    return {k: v for k, v in conf.items()
            if isinstance(v, str) and v.strip() and not k.startswith("_")}


def _post(url: str, data: bytes, ctype: str) -> str:
    req = urllib.request.Request(url, data=data, headers={"Content-Type": ctype, "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "ignore")[:400]


def push_sct(conf, title, body) -> str:
    key = conf.get("sct_key")
    if not key:
        return "skip(未配置 SCT_KEY)"
    form = urllib.parse.urlencode({"title": title, "desp": body[:30000]}).encode()
    return _post(f"https://sctapi.ftqq.com/{key}.send", form, "application/x-www-form-urlencoded")


def push_pushplus(conf, title, body) -> str:
    token = conf.get("pushplus_token")
    if not token:
        return "skip(未配置 PUSHPLUS_TOKEN)"
    payload = json.dumps({"token": token, "title": title, "content": body[:80000],
                          "template": "markdown"}, ensure_ascii=False).encode()
    return _post("https://www.pushplus.plus/send", payload, "application/json")


def chunk_markdown(md: str, limit: int = 3500) -> list[str]:
    """企业微信 markdown 单条 4096 字节上限，按标题块切分。"""
    blocks = re.split(r"(?m)^(?=## )", md)
    chunks, cur = [], ""
    for blk in blocks:
        cand = cur + blk
        if cur and len(cand.encode()) > limit:
            chunks.append(cur)
            cur = blk
        else:
            cur = cand
    if cur.strip():
        chunks.append(cur)
    return chunks or [md]


def push_wecom(conf, title, body) -> str:
    hook = conf.get("wecom_webhook")
    if not hook:
        return "skip(未配置 WECOM_WEBHOOK)"
    chunks = chunk_markdown(body)
    results = []
    for i, blk in enumerate(chunks):
        head = title if i == 0 else f"{title}（续 {i + 1}/{len(chunks)}）"
        payload = json.dumps({"msgtype": "markdown",
                              "markdown": {"content": f"**{head}**\n{blk}"}},
                             ensure_ascii=False).encode()
        results.append(_post(hook, payload, "application/json")[:80])
    return " | ".join(results)


def push_bark(conf, title, body) -> str:
    url = conf.get("bark_url")
    if not url:
        return "skip(未配置 BARK_URL)"
    payload = json.dumps({"title": title, "body": body[:3500], "group": "AI日报"},
                         ensure_ascii=False).encode()
    return _post(url, payload, "application/json")


PUSHERS = {"sct": push_sct, "pp": push_pushplus, "wecom": push_wecom, "bark": push_bark}


# ---------------------------------------------------------------- 主流程
def load_state() -> set[str]:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f).get("keys", []))
    except Exception:
        return set()


def save_state(keys: set[str]) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"keys": sorted(keys)[-3000:], "updated": datetime.now().isoformat()},
                  f, ensure_ascii=False, indent=1)


def main() -> int:
    ap = argparse.ArgumentParser(description="AI 资讯 → 微信推送")
    ap.add_argument("--hours", type=int, default=26, help="时间窗（小时），默认 26")
    ap.add_argument("--top", type=int, default=22, help="总条数上限，默认 22，0=不限")
    ap.add_argument("--dry-run", action="store_true", help="只生成不推送")
    ap.add_argument("--channel", default="", help="逗号分隔：sct,pp,wecom,bark")
    ap.add_argument("--list-sources", action="store_true")
    ap.add_argument("--no-new-only", action="store_true", help="不做跨天去重（GitHub Actions 建议加）")
    args = ap.parse_args()

    if args.list_sources:
        for s in SOURCES:
            print(f"{s['cat']:<9} w{s.get('weight', 3)} cap{s.get('per_cap', '-')}  {s['name']:<18} {s['url']}")
        return 0

    now = datetime.now(timezone.utc)
    print(f"[i] 抓取 {len(SOURCES)} 个源 …", file=sys.stderr)

    all_items, ok = [], 0
    with ThreadPoolExecutor(max_workers=10) as ex:
        for src, items, err in ex.map(lambda s: fetch_source(s, now), SOURCES):
            if err:
                print(f"  ✗ {src['name']:<18} {err}", file=sys.stderr)
                continue
            fresh_src = [i for i in items if keep(i, now, args.hours)]
            # 每源限量：按时间倒序取 per_cap 条
            fresh_src.sort(key=lambda x: x["dt"], reverse=True)
            cap = src.get("per_cap", 5)
            print(f"  ✓ {src['name']:<18} 总{len(items):>4} / 窗内{len(fresh_src):>3} / 取{min(cap, len(fresh_src))}",
                  file=sys.stderr)
            ok += 1 if fresh_src else 0
            all_items.extend(fresh_src[:cap])

    picked = dedup(all_items)

    if not args.no_new_only:
        seen = load_state()
        picked = [i for i in picked if norm_title(i["title"])[:70] not in seen]
    else:
        seen = set()

    picked.sort(key=lambda x: score(x, now), reverse=True)
    picked = diversify(picked, per_source=3, limit=args.top)

    if not picked:
        print("[i] 没有新内容，不推送。", file=sys.stderr)
        return 0

    md = render(picked, now, args.hours, ok, len(SOURCES))
    os.makedirs(OUT_DIR, exist_ok=True)
    md_path = os.path.join(OUT_DIR, f"ai-daily-{to_local(now):%Y%m%d-%H%M}.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)
    print(f"[i] 已生成 {md_path}（{len(picked)} 条，{len(md.encode())} 字节）", file=sys.stderr)

    if args.dry_run:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        print(md)
        return 0

    conf = load_conf()
    channels = [c.strip() for c in args.channel.split(",") if c.strip()] or list(PUSHERS)
    sent_any = False
    for ch in channels:
        fn = PUSHERS.get(ch)
        if not fn:
            print(f"[warn] 未知通道 {ch}", file=sys.stderr)
            continue
        try:
            res = fn(conf, f"AI 日报 {to_local(now):%m-%d} · {len(picked)} 条", md)
            if not res.startswith("skip"):
                sent_any = True
            print(f"[{'ok' if not res.startswith('skip') else '--'}] {ch}: {res}", file=sys.stderr)
        except Exception as e:
            print(f"[err] {ch}: {type(e).__name__}: {e}", file=sys.stderr)

    if not conf:
        print("[!] 没有配置任何推送通道。设置 SCT_KEY / PUSHPLUS_TOKEN / WECOM_WEBHOOK，"
              "或写 config.json。本次只生成了日报文件。", file=sys.stderr)
        return 0

    if sent_any:
        seen |= {norm_title(i["title"])[:70] for i in picked}
        save_state(seen)
    return 0


if __name__ == "__main__":
    sys.exit(main())

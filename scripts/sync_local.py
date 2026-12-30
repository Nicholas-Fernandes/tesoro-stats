#!/usr/bin/env python3
"""
Local weekly stats sync for Tesoro (@tesoro.poodle).

One-time login (saves cookies locally in ~/.tesoro-stats-browser, never in git):
    python3 scripts/sync_local.py --login

Weekly sync (pulls lifetime views since Oct 5, 2026, likes, followers, content & top performers):
    python3 scripts/sync_local.py

With local Ollama model fallback (resilient to Meta/TikTok UI changes):
    python3 scripts/sync_local.py --ollama-model llama3.2

Sync and auto-push updated stats.json to GitHub Pages:
    python3 scripts/sync_local.py --push
"""
import argparse
import datetime
import json
import pathlib
import re
import subprocess
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATS_PATH = ROOT / "stats.json"
INSIGHTS_PATH = ROOT / "insights.json"
PROFILE_DIR = pathlib.Path.home() / ".tesoro-stats-browser"
ORIGINATION_DATE = "2026-10-05"
AUDIT_INTERVAL_DAYS = 90


def should_run_full_audit(data: dict, today: str, force_audit: bool) -> bool:
    if force_audit:
        return True
    meta = data.get("syncMeta") or {}
    last = meta.get("lastFullAudit")
    if not last:
        return True
    try:
        days = (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(last)).days
        return days >= int(meta.get("auditIntervalDays") or AUDIT_INTERVAL_DAYS)
    except Exception:
        return True


def reconcile_metric(plat: dict, key: str, new_val, full_audit: bool, label: str):
    if new_val is None:
        return
    old_val = plat.get(key)
    if full_audit:
        if old_val is not None and old_val != new_val:
            print(f"  [90-day audit] {label} {key}: {old_val} -> {new_val}")
        plat[key] = new_val
    else:
        # Weekly mode: never let a partial grid scrape reduce a lifetime total
        if old_val is None or new_val >= old_val:
            plat[key] = new_val


def fetch_youtube_short_likes(video_ids: list) -> int | None:
    """Sum exact public likeCount across YouTube Shorts without requiring Gmail login."""
    total = 0
    found = 0
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}
    for vid in video_ids:
        if not vid:
            continue
        try:
            req = urllib.request.Request(f"https://www.youtube.com/shorts/{vid}", headers=headers)
            with urllib.request.urlopen(req, timeout=10) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            m = re.search(r'"likeCount"\s*:\s*"(\d+)"', html)
            if not m:
                m = re.search(r'like this video along with ([\d,]+) other people', html, re.I)
            if m:
                total += int(m.group(1).replace(",", ""))
                found += 1
        except Exception:
            continue
    return total if found > 0 else None


def parse_compact_number(raw: str):
    if not raw:
        return None
    s = raw.strip().replace(",", "").upper()
    m = re.match(r"^([\d.]+)\s*([KMB])?$", s)
    if not m:
        return None
    val = float(m.group(1))
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(m.group(2), 1)
    return int(round(val * mult))


def format_compact(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1_000:
        return f"{n / 1_000:.1f}K".replace(".0K", "K")
    return str(n)


def extract_with_ollama(model: str, platform: str, page_text: str, ollama_url: str) -> dict:
    """Use a local Ollama model to extract stats JSON from rendered page text."""
    prompt = (
        f"Extract {platform} account statistics for @tesoro.poodle (lifetime since {ORIGINATION_DATE}) "
        f"from the page text below. Return ONLY valid JSON with keys: "
        f"followers (int or null), lifetimeViews (int or null), totalLikes (int or null), "
        f"contentCount (int or null). Do not invent numbers not present in the text.\n\n"
        f"PAGE TEXT:\n{page_text[:6000]}"
    )
    payload = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{ollama_url.rstrip('/')}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            parsed = json.loads(body.get("response", "{}"))
            return {k: parsed.get(k) for k in ("followers", "lifetimeViews", "totalLikes", "contentCount")}
    except Exception as exc:
        print(f"  [ollama] {platform} fallback skipped: {exc}")
        return {}


def launch_browser_context(p, headless: bool = False):
    common_kwargs = dict(
        headless=headless,
        viewport=None,
        args=["--disable-blink-features=AutomationControlled"],
        ignore_default_args=["--enable-automation"],
    )
    try:
        return p.chromium.launch_persistent_context(
            str(PROFILE_DIR), channel="chrome", **common_kwargs
        )
    except Exception:
        return p.chromium.launch_persistent_context(str(PROFILE_DIR), **common_kwargs)


def run_login_flow():
    from playwright.sync_api import sync_playwright

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Opening Chrome with persistent profile at: {PROFILE_DIR}")
    print("Log into each platform tab (Instagram, Facebook, Threads, TikTok, YouTube Studio).")
    print("When finished, come back here and press Enter to save your session.\n")

    urls = [
        "https://www.instagram.com/accounts/login/",
        "https://www.facebook.com/",
        "https://www.threads.com/login",
        "https://www.tiktok.com/login",
        "https://studio.youtube.com/",
    ]
    with sync_playwright() as p:
        ctx = launch_browser_context(p, headless=False)
        for i, url in enumerate(urls):
            page = ctx.pages[0] if i == 0 and ctx.pages else ctx.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
            except Exception:
                pass
        input("Press Enter once you have logged into all platforms... ")
        ctx.close()
    print("Session saved! You can now run: python scripts/sync_local.py --push")


def sync_youtube(page, data: dict, ollama_model: str, ollama_url: str, full_audit: bool = True):
    yt = data["platforms"]["youtube"]
    print("Syncing YouTube...")
    try:
        page.goto("https://www.youtube.com/@Tesoro.poodle/shorts", wait_until="domcontentloaded", timeout=25000)
        time.sleep(3)
        if full_audit:
            for _ in range(6):
                page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                time.sleep(1.0)
        html = page.content()
        m_sub = re.search(r'"([\d,]+)\s+subscribers,\s+([\d,]+)\s+videos"', html)
        if m_sub:
            yt["followers"] = int(m_sub.group(1).replace(",", ""))
            yt["contentCount"] = int(m_sub.group(2).replace(",", ""))

        # Extract all Shorts (for top performers + total likes sum)
        all_vids = list(dict.fromkeys(re.findall(r'/shorts/([A-Za-z0-9_-]{11})', html)))
        m_init = re.search(r"var ytInitialData = (\{.*?\});</script>", html)
        if m_init:
            init_data = json.loads(m_init.group(1))
            shorts = []

            def walk(obj):
                if isinstance(obj, dict):
                    if "shortsLockupViewModel" in obj:
                        vm = obj["shortsLockupViewModel"]
                        vid = vm.get("entityId", "").replace("shorts-shelf-item-", "")
                        acc = vm.get("accessibilityText", "")
                        title = vm.get("overlayMetadata", {}).get("primaryText", {}).get("content", "")
                        mv = re.search(r", ([\d.,]+)\s*(thousand|million|K|M)?\s*views", acc, re.I)
                        if mv:
                            num = float(mv.group(1).replace(",", ""))
                            unit = (mv.group(2) or "").lower()
                            if unit in ("thousand", "k"):
                                num *= 1000
                            elif unit in ("million", "m"):
                                num *= 1_000_000
                            vnum = int(num)
                            shorts.append({
                                "title": title,
                                "views": format_compact(vnum),
                                "viewsNum": vnum,
                                "url": f"https://www.youtube.com/shorts/{vid}",
                            })
                    for v in obj.values():
                        walk(v)
                elif isinstance(obj, list):
                    for x in obj:
                        walk(x)

            walk(init_data)
            if shorts:
                shorts.sort(key=lambda x: x["viewsNum"], reverse=True)
                yt["topVideos"] = shorts[:6]

        # Pull lifetime views from YouTube /about
        page.goto("https://www.youtube.com/@Tesoro.poodle/about", wait_until="domcontentloaded", timeout=25000)
        time.sleep(2)
        text = page.inner_text("body")
        m_views = re.search(r"([\d,]+)\s+views", text, re.I)
        if m_views:
            reconcile_metric(yt, "lifetimeViews", int(m_views.group(1).replace(",", "")), full_audit, "YouTube")

        # Sum exact likeCount across all Shorts + regular videos (avoids YouTube Studio homepage's single-video card)
        try:
            page.goto("https://www.youtube.com/@Tesoro.poodle/videos", wait_until="domcontentloaded", timeout=20000)
            time.sleep(2)
            vhtml = page.content()
            reg_vids = list(dict.fromkeys(re.findall(r'"videoId":"([A-Za-z0-9_-]{11})"', vhtml)))
            all_vids = list(dict.fromkeys(all_vids + reg_vids))
        except Exception:
            pass

        if all_vids and (full_audit or yt.get("totalLikes") is None):
            summed_likes = fetch_youtube_short_likes(all_vids)
            if summed_likes is not None:
                reconcile_metric(yt, "totalLikes", summed_likes, full_audit, "YouTube")

        print(f"  YouTube: {yt['followers']} subs | {yt['lifetimeViews']} views | {yt['totalLikes']} likes | {yt['contentCount']} videos")
    except Exception as exc:
        print(f"  YouTube sync error: {exc}")


def sync_tiktok(page, data: dict, ollama_model: str, ollama_url: str, full_audit: bool = True):
    tt = data["platforms"]["tiktok"]
    print("Syncing TikTok...")
    try:
        # Followers, lifetime likes (heartCount), and video count from public profile JSON
        page.goto("https://www.tiktok.com/@tesoro.poodle", wait_until="domcontentloaded", timeout=25000)
        time.sleep(3)
        html = page.content()
        m = re.search(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html)
        if m:
            payload = json.loads(m.group(1))
            stats = payload.get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail", {}).get("userInfo", {}).get("stats", {})
            if stats.get("followerCount") is not None:
                tt["followers"] = int(stats["followerCount"])
            if stats.get("heartCount") is not None:
                tt["totalLikes"] = int(stats["heartCount"])
            if stats.get("videoCount") is not None:
                tt["contentCount"] = int(stats["videoCount"])

        # Pull views directly from TikTok Studio Insights (365d on audit, 7d on weekly update)
        tt_url = (
            "https://www.tiktok.com/tiktokstudio?dateRange=%7B%22type%22%3A%22fixed%22%2C%22pastDay%22%3A365%7D"
            if full_audit
            else "https://www.tiktok.com/tiktokstudio?dateRange=%7B%22type%22%3A%22fixed%22%2C%22pastDay%22%3A7%7D"
        )
        page.goto(tt_url, wait_until="domcontentloaded", timeout=25000)
        time.sleep(5)
        if "tiktokstudio" in page.url and "login" not in page.url:
            st = page.inner_text("body")
            m_sv = re.search(r"(?:Video|Post)\s+views\s+([\d,.]+[KMB]?)", st, re.I)
            studio_views = parse_compact_number(m_sv.group(1)) if m_sv else None
            if studio_views is None and ollama_model:
                res = extract_with_ollama(ollama_model, "TikTok Studio Insights", st, ollama_url)
                if res.get("lifetimeViews") is not None:
                    studio_views = int(res["lifetimeViews"])
            if studio_views is not None:
                if full_audit or tt.get("lifetimeViews") is None:
                    reconcile_metric(tt, "lifetimeViews", studio_views, full_audit, "TikTok")
                else:
                    prev_v = tt["lifetimeViews"]
                    tt["lifetimeViews"] = prev_v + studio_views
                    print(f"  [weekly +7d] TikTok views: {prev_v} + {studio_views} = {tt['lifetimeViews']}")

        print(f"  TikTok: {tt['followers']} followers | {tt['lifetimeViews']} views | {tt['totalLikes']} likes | {tt['contentCount']} videos")
    except Exception as exc:
        print(f"  TikTok sync error: {exc}")


def sync_instagram(page, data: dict, ollama_model: str, ollama_url: str, full_audit: bool = True):
    ig = data["platforms"]["instagram"]
    print("Syncing Instagram...")
    try:
        page.goto("https://www.instagram.com/tesoro.poodle/", wait_until="domcontentloaded", timeout=25000)
        time.sleep(3)
        text = page.inner_text("body")
        m_posts = re.search(r"([\d,.]+[KMB]?)\s+posts", text, re.I)
        m_foll = re.search(r"([\d,.]+[KMB]?)\s+followers", text, re.I)
        if m_posts:
            ig["contentCount"] = parse_compact_number(m_posts.group(1))
        if m_foll:
            ig["followers"] = parse_compact_number(m_foll.group(1))

        # Pull directly from Instagram Insights page (90d on audit, 7d on weekly update)
        timeframe = "90" if full_audit else "7"
        page.goto(f"https://www.instagram.com/accounts/insights/?timeframe={timeframe}", wait_until="domcontentloaded", timeout=25000)
        time.sleep(5)
        ins_text = page.inner_text("body")
        m_views = re.search(r"Views\s+([\d,.]+[KMB]?)", ins_text, re.I)
        if not m_views:
            m_views = re.search(r"([\d,.]+[KMB]?)\s+Views", ins_text, re.I)
        ins_views = parse_compact_number(m_views.group(1)) if m_views else None
        if ins_views is None and ollama_model:
            res = extract_with_ollama(ollama_model, "Instagram Insights", ins_text, ollama_url)
            if res.get("lifetimeViews") is not None:
                ins_views = int(res["lifetimeViews"])

        if ins_views is not None:
            if full_audit or ig.get("lifetimeViews") is None:
                reconcile_metric(ig, "lifetimeViews", ins_views, full_audit, "Instagram")
            else:
                prev_v = ig["lifetimeViews"]
                ig["lifetimeViews"] = prev_v + ins_views
                print(f"  [weekly +7d] Instagram views: {prev_v} + {ins_views} = {ig['lifetimeViews']}")

        print(f"  Instagram: {ig['followers']} followers | {ig['lifetimeViews']} views | {ig['totalLikes']} likes | {ig['contentCount']} posts")
    except Exception as exc:
        print(f"  Instagram sync error: {exc}")


def sync_facebook(page, data: dict, ollama_model: str, ollama_url: str, full_audit: bool = True):
    fb = data["platforms"]["facebook"]
    print("Syncing Facebook...")
    fb_url = "https://www.facebook.com/profile.php?id=61597165134368"

    def extract_fb_card_metric(txt: str, label_regex: str):
        """Parse Facebook Insights cards where number + optional trend arrow precede the label:
        e.g. '3,385 ↑ 1,293%\\nViews' or '161 ↑ 519%\\nEngagement'."""
        patterns = [
            rf"([\d,.]+[KMB]?)\s*(?:[↑↓▲▼+-]\s*[\d,.]+%?)?\s*[\r\n]+\s*(?:{label_regex})\b",
            rf"(?:{label_regex})\s*[\r\n:]+\s*([\d,.]+[KMB]?)",
            rf"(?:{label_regex})\s+([\d,.]+[KMB]?)",
        ]
        for pat in patterns:
            m = re.search(pat, txt, re.I)
            if m:
                val = parse_compact_number(m.group(1))
                if val is not None:
                    return val
        return None

    try:
        page.goto(fb_url, wait_until="domcontentloaded", timeout=25000)
        time.sleep(5)
        # Scroll slightly so the Page's embedded Insights card renders
        page.mouse.wheel(0, 600)
        time.sleep(2)
        text = page.inner_text("body")
        m_foll = re.search(r"([\d,.]+[KMB]?)\s+followers", text, re.I)
        if m_foll:
            fb["followers"] = parse_compact_number(m_foll.group(1))

        # First check the Page's own Insights widget (e.g. "3,385 ↑ 1,293% / Views", "161 ↑ 519% / Engagement")
        fb_views = extract_fb_card_metric(text, r"Views")
        fb_int = extract_fb_card_metric(text, r"Engagement|(?:Content\s+)?Interactions|Post\s+engagements?")

        # Fall back to Professional Dashboard only if the Page Insights widget didn't return positive numbers
        date_range = "THIS_YEAR" if full_audit else "LAST_7D"
        views_text = ""
        dash_text = ""
        if not fb_views:
            page.goto(
                f"https://www.facebook.com/professional_dashboard/profile_insights/views/?date_range={date_range}",
                wait_until="domcontentloaded",
                timeout=25000,
            )
            time.sleep(5)
            views_text = page.inner_text("body")
            v = extract_fb_card_metric(views_text, r"Views")
            if v:
                fb_views = v

        if not fb_int:
            page.goto("https://www.facebook.com/professional_dashboard/", wait_until="domcontentloaded", timeout=25000)
            time.sleep(5)
            dash_text = page.inner_text("body")
            i = extract_fb_card_metric(dash_text, r"Engagement|(?:Content\s+)?Interactions|Post\s+engagements?")
            if i:
                fb_int = i
            if not fb_views:
                v = extract_fb_card_metric(dash_text, r"Views")
                if v:
                    fb_views = v

        if ollama_model and (not fb_views or not fb_int):
            res = extract_with_ollama(ollama_model, "Facebook Page Insights", text + "\n" + views_text + "\n" + dash_text, ollama_url)
            if not fb_views and res.get("lifetimeViews"):
                fb_views = int(res["lifetimeViews"])
            if not fb_int and res.get("totalLikes"):
                fb_int = int(res["totalLikes"])

        if fb_views and fb_views > 0:
            if full_audit or not fb.get("lifetimeViews"):
                reconcile_metric(fb, "lifetimeViews", fb_views, full_audit, "Facebook")
            else:
                prev_v = fb["lifetimeViews"]
                fb["lifetimeViews"] = prev_v + fb_views
                print(f"  [weekly +7d] Facebook views: {prev_v} + {fb_views} = {fb['lifetimeViews']}")
        if fb_int and fb_int > 0:
            reconcile_metric(fb, "totalInteractions", fb_int, full_audit, "Facebook")

        print(f"  Facebook: {fb['followers']} followers | {fb['lifetimeViews']} views | {fb.get('totalInteractions')} interactions | {fb['contentCount']} posts")
    except Exception as exc:
        print(f"  Facebook sync error: {exc}")


def sync_threads(page, data: dict, ollama_model: str, ollama_url: str, full_audit: bool = True):
    th = data["platforms"]["threads"]
    print("Syncing Threads...")
    try:
        page.goto("https://www.threads.com/@tesoro.poodle", wait_until="domcontentloaded", timeout=25000)
        time.sleep(3)
        text = page.inner_text("body")
        m_foll = re.search(r"([\d,.]+[KMB]?)\s+followers", text, re.I)
        if m_foll:
            th["followers"] = parse_compact_number(m_foll.group(1))

        # Pull Views & Interactions directly from Threads Insights (90d on audit, 7d on weekly update)
        days = "90" if full_audit else "7"
        page.goto(f"https://www.threads.com/insights?days={days}&hl=en", wait_until="domcontentloaded", timeout=25000)
        time.sleep(5)
        ins_text = page.inner_text("body")
        m_views = re.search(r"Views\s+([\d,.]+[KMB]?)", ins_text, re.I)
        m_int = re.search(r"Interactions\s+([\d,.]+[KMB]?)", ins_text, re.I)
        th_views = parse_compact_number(m_views.group(1)) if m_views else None
        th_int = parse_compact_number(m_int.group(1)) if m_int else None

        if th_views is not None:
            if full_audit or th.get("lifetimeViews") is None:
                reconcile_metric(th, "lifetimeViews", th_views, full_audit, "Threads")
            else:
                prev_v = th["lifetimeViews"]
                th["lifetimeViews"] = prev_v + th_views
                print(f"  [weekly +7d] Threads views: {prev_v} + {th_views} = {th['lifetimeViews']}")
        if th_int is not None:
            if full_audit or th.get("totalInteractions") is None:
                reconcile_metric(th, "totalInteractions", th_int, full_audit, "Threads")
            else:
                prev_i = th["totalInteractions"]
                th["totalInteractions"] = prev_i + th_int
                print(f"  [weekly +7d] Threads interactions: {prev_i} + {th_int} = {th['totalInteractions']}")

        print(f"  Threads: {th['followers']} followers | {th['lifetimeViews']} views | {th.get('totalInteractions')} interactions | {th['contentCount']} threads")
    except Exception as exc:
        print(f"  Threads sync error: {exc}")


def append_weekly_snapshots(data: dict, today: str):
    total_followers = 0
    total_views = 0
    total_likes = 0
    for key in ("youtube", "instagram", "tiktok", "facebook", "threads"):
        p = data["platforms"][key]
        if isinstance(p.get("followers"), (int, float)):
            total_followers += int(p["followers"])
        if isinstance(p.get("lifetimeViews"), (int, float)):
            total_views += int(p["lifetimeViews"])
        if isinstance(p.get("totalLikes"), (int, float)):
            total_likes += int(p["totalLikes"])
        hist = p.setdefault("weeklyHistory", [])
        snap = {
            "date": today,
            "followers": p.get("followers"),
            "lifetimeViews": p.get("lifetimeViews"),
            "totalLikes": p.get("totalLikes"),
            "contentCount": p.get("contentCount"),
        }
        if hist and hist[-1].get("date") == today:
            hist[-1] = snap
        else:
            hist.append(snap)

    # Roll up into monthlyHistory for All-Time, YoY, and Monthly Breakdown views
    month_key = today[:7]
    month_label = datetime.date.fromisoformat(today).strftime("%b %Y")
    mhist = data.setdefault("monthlyHistory", [])
    entry = {
        "month": month_key,
        "label": month_label,
        "views": total_views,
        "followers": total_followers,
        "likes": total_likes,
        "note": f"Synced {today}",
    }
    for i, item in enumerate(mhist):
        if item.get("month") == month_key:
            mhist[i] = entry
            break
    else:
        mhist.append(entry)
    mhist.sort(key=lambda x: x.get("month", ""))


def _parse_location_list(text: str, header_regex: str, limit: int = 6) -> list:
    """Extract [{name, pct}] items following a section header like 'Top countries' or 'Top cities'."""
    m = re.search(header_regex, text, re.I)
    if not m:
        return []
    chunk = text[m.end(): m.end() + 900]
    # Stop at the next major section header
    stop = re.search(r"\n(?:Top\s+(?:countries|cities|locations)|Age\s*(?:range)?|Gender|Most\s+active|Followers|Views|Engagement|Interactions)\b", chunk, re.I)
    if stop:
        chunk = chunk[:stop.start()]
    items = []
    seen = set()
    for match in re.finditer(r"([A-Za-z][A-Za-z .,'\-]{1,34}?)\s+([\d.]+)%", chunk):
        name = re.sub(r"\s+", " ", match.group(1)).strip(" :-\u2022")
        if not name or re.search(r"\b(?:women|female|men|male|other|all|total|followers|non-followers|age|gender|views|reach)\b", name, re.I):
            continue
        pct = round(float(match.group(2)), 1)
        if 0 < pct <= 100 and name.lower() not in seen:
            seen.add(name.lower())
            items.append({"name": name, "pct": pct})
            if len(items) >= limit:
                break
    return items


def _parse_demographics_into(plat: dict, text: str) -> bool:
    """Extract gender, age ranges, reach split, top countries & cities from Insights page text."""
    changed = False

    # 1. Gender split (handles both 'Women 64%' and '64%\nWomen'; \b avoids 'Men' matching 'Women')
    m_f = re.search(r"\b(?:Women|Female)\b\s*[\r\n:]*\s*([\d.]+)%", text, re.I) or re.search(r"([\d.]+)%\s*[\r\n]+\s*\b(?:Women|Female)\b", text, re.I)
    m_m = re.search(r"\b(?:Men|Male)\b\s*[\r\n:]*\s*([\d.]+)%", text, re.I) or re.search(r"([\d.]+)%\s*[\r\n]+\s*\b(?:Men|Male)\b", text, re.I)
    if m_f and m_m:
        f_val = round(float(m_f.group(1)))
        m_val = round(float(m_m.group(1)))
        if 0 <= f_val <= 100 and 0 <= m_val <= 100 and (f_val + m_val) > 0:
            plat["gender"]["female"] = f_val
            plat["gender"]["male"] = m_val
            other = max(0, 100 - f_val - m_val)
            plat["gender"]["other"] = other if other > 0 else 0
            changed = True

    # 2. Followers vs Non-followers reach split
    m_nf = re.search(r"Non-followers\s*[\r\n:]*\s*([\d.]+)%", text, re.I) or re.search(r"([\d.]+)%\s*[\r\n]+\s*Non-followers\b", text, re.I)
    m_fo = re.search(r"(?<!Non-)Followers\s*[\r\n:]*\s*([\d.]+)%", text, re.I) or re.search(r"([\d.]+)%\s*[\r\n]+\s*(?<!Non-)Followers\b", text, re.I)
    if m_nf and m_fo:
        fo_val = round(float(m_fo.group(1)))
        nf_val = round(float(m_nf.group(1)))
        if 0 <= fo_val <= 100 and 0 <= nf_val <= 100 and 90 <= (fo_val + nf_val) <= 105:
            plat["reachSplit"]["followers"] = fo_val
            plat["reachSplit"]["nonFollowers"] = nf_val
            changed = True

    # 3. Age ranges
    age_map = {
        "13–17": [r"13\s*[-–]\s*17"],
        "18–24": [r"18\s*[-–]\s*24"],
        "25–34": [r"25\s*[-–]\s*34"],
        "35–44": [r"35\s*[-–]\s*44"],
        "45–54": [r"45\s*[-–]\s*54"],
        "55+": [r"55\s*[-–]\s*64", r"65\s*\+", r"55\s*\+"],
    }
    found_ages = {}
    for bucket, pats in age_map.items():
        bucket_sum = 0.0
        bucket_hit = False
        for p in pats:
            ma = re.search(rf"(?:{p})\s*[\r\n:]*\s*([\d.]+)%", text, re.I)
            if ma:
                bucket_sum += float(ma.group(1))
                bucket_hit = True
        if bucket_hit:
            found_ages[bucket] = round(bucket_sum, 1)
    if len(found_ages) >= 2:
        for row in plat.get("ageRanges", []):
            if row["range"] in found_ages:
                row["pct"] = found_ages[row["range"]]
        changed = True

    # 4. Top countries & Top cities
    countries = _parse_location_list(text, r"(?:Top\s+countries|Countries|Top\s+locations)\b")
    if countries:
        plat["topCountries"] = countries
        changed = True
    cities = _parse_location_list(text, r"(?:Top\s+cities|Cities|Top\s+towns/cities)\b")
    if cities:
        plat["topCities"] = cities
        changed = True

    if changed:
        plat["synced"] = True
    return changed


def _ollama_fill_insights(plat: dict, plat_label: str, text: str, ollama_model: str, ollama_url: str) -> bool:
    if not ollama_model or not text.strip():
        return False
    prompt = (
        f"Extract {plat_label} audience demographics from this Creator Insights page text. "
        "Return ONLY valid JSON with keys: female (number or null), male (number or null), "
        "followersPct (number or null), nonFollowersPct (number or null), "
        "topCountries (array of {name, pct}), topCities (array of {name, pct}).\n\n"
        f"{text[:5000]}"
    )
    try:
        payload = json.dumps({
            "model": ollama_model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{ollama_url.rstrip('/')}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            parsed = json.loads(json.loads(resp.read().decode("utf-8")).get("response", "{}"))
        changed = False
        if parsed.get("female") is not None and parsed.get("male") is not None:
            plat["gender"]["female"] = round(float(parsed["female"]))
            plat["gender"]["male"] = round(float(parsed["male"]))
            changed = True
        if parsed.get("followersPct") is not None and parsed.get("nonFollowersPct") is not None:
            plat["reachSplit"]["followers"] = round(float(parsed["followersPct"]))
            plat["reachSplit"]["nonFollowers"] = round(float(parsed["nonFollowersPct"]))
            changed = True
        if parsed.get("topCountries"):
            plat["topCountries"] = parsed["topCountries"][:6]
            changed = True
        if parsed.get("topCities"):
            plat["topCities"] = parsed["topCities"][:6]
            changed = True
        if changed:
            plat["synced"] = True
        return changed
    except Exception:
        return False


def sync_audience_insights(page, ollama_model: str, ollama_url: str, today: str):
    if not INSIGHTS_PATH.exists():
        return
    print("Syncing Audience Insights (insights.json)...")
    try:
        insights = json.loads(INSIGHTS_PATH.read_text(encoding="utf-8"))
        any_updated = False

        sources = {
            "youtube": [
                "https://studio.youtube.com/channel/UCfBE8WmQlB0GWC7a1zaEQiQ/analytics/hub_audience",
            ],
            "instagram": [
                "https://www.instagram.com/accounts/insights/?timeframe=90",
                "https://www.instagram.com/accounts/insights/followers/?timeframe=90",
                "https://business.facebook.com/latest/insights/people",
            ],
            "tiktok": [
                "https://www.tiktok.com/tiktokstudio/analytics/followers",
                "https://www.tiktok.com/tiktokstudio/analytics/viewers",
            ],
            "facebook": [
                "https://www.facebook.com/professional_dashboard/insights/audience/",
                "https://www.facebook.com/professional_dashboard/profile_insights/audience/",
                "https://business.facebook.com/latest/insights/people",
            ],
        }

        for key, urls in sources.items():
            plat = insights["platforms"].get(key)
            if not plat:
                continue
            combined_text = []
            plat_updated = False
            for url in urls:
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=25000)
                    time.sleep(4)
                    page.mouse.wheel(0, 700)
                    time.sleep(1.5)
                    txt = page.inner_text("body")
                    if "Log in" in txt[:300] and "insights" not in txt[:300].lower():
                        continue
                    combined_text.append(txt)
                    if _parse_demographics_into(plat, txt):
                        plat_updated = True
                except Exception:
                    continue
            if not plat_updated and ollama_model and combined_text:
                if _ollama_fill_insights(plat, plat["name"], "\n".join(combined_text), ollama_model, ollama_url):
                    plat_updated = True
            if plat_updated:
                any_updated = True
                print(
                    f"  [insights] {plat['name']}: gender={plat['gender']['female']}%F/{plat['gender']['male']}%M"
                    f" | countries={len(plat['topCountries'])} | cities={len(plat['topCities'])}"
                    f" | reach={plat['reachSplit']['followers']}%/{plat['reachSplit']['nonFollowers']}%"
                )
            else:
                print(f"  [insights] {plat['name']}: no audience demographics found on Insights pages")

        if any_updated:
            insights["lastUpdated"] = today
            INSIGHTS_PATH.write_text(json.dumps(insights, indent=2) + "\n", encoding="utf-8")
            print(f"  [insights] Saved {INSIGHTS_PATH}")
    except Exception as exc:
        print(f"  [insights] Audience demographics skipped: {exc}")


def git_push_stats(today: str):
    files = ["stats.json"]
    if INSIGHTS_PATH.exists():
        files.append("insights.json")
    subprocess.run(["git", "add", *files], cwd=ROOT, check=True)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT)
    if diff.returncode != 0:
        subprocess.run(["git", "commit", "-m", f"chore: weekly stats sync ({today})"], cwd=ROOT, check=True)
        subprocess.run(["git", "push"], cwd=ROOT, check=True)
        print("Pushed updated stats to GitHub.")
    else:
        print("No stats changes to push.")


def run_sync(headless: bool, ollama_model: str, ollama_url: str, push: bool, force_audit: bool = False):
    from playwright.sync_api import sync_playwright

    data = json.loads(STATS_PATH.read_text(encoding="utf-8"))
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.date.today().isoformat()
    full_audit = should_run_full_audit(data, today, force_audit)
    print(f"Running {'90-DAY FULL AUDIT' if full_audit else 'WEEKLY (+7d) INCREMENTAL SYNC'} ({today})...")

    with sync_playwright() as p:
        ctx = launch_browser_context(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        sync_youtube(page, data, ollama_model, ollama_url, full_audit=full_audit)
        sync_tiktok(page, data, ollama_model, ollama_url, full_audit=full_audit)
        sync_instagram(page, data, ollama_model, ollama_url, full_audit=full_audit)
        sync_facebook(page, data, ollama_model, ollama_url, full_audit=full_audit)
        sync_threads(page, data, ollama_model, ollama_url, full_audit=full_audit)
        sync_audience_insights(page, ollama_model, ollama_url, today)
        ctx.close()

    data["lastUpdated"] = today
    meta = data.setdefault("syncMeta", {})
    meta["auditIntervalDays"] = AUDIT_INTERVAL_DAYS
    meta["lastMode"] = "full_audit" if full_audit else "weekly_incremental"
    if full_audit:
        meta["lastFullAudit"] = today
    append_weekly_snapshots(data, today)
    STATS_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved updated stats to {STATS_PATH}")

    if push:
        git_push_stats(today)


def main():
    parser = argparse.ArgumentParser(description="Local weekly stats sync for Tesoro (@tesoro.poodle).")
    parser.add_argument("--login", action="store_true", help="Open browser tabs to log in once and save cookies locally.")
    parser.add_argument("--headless", action="store_true", help="Run browser invisibly during sync.")
    parser.add_argument("--ollama-model", default="", help="Optional local Ollama model name (e.g. llama3.2, qwen2.5:7b) for resilient extraction.")
    parser.add_argument("--ollama-url", default="http://localhost:11434", help="Local Ollama API base URL.")
    parser.add_argument("--push", action="store_true", help="Auto-commit and push stats.json to GitHub after syncing.")
    parser.add_argument("--full-audit", action="store_true", help="Force a full Creator Insights lifetime reconciliation audit (runs automatically every 90 days).")
    args = parser.parse_args()

    if args.login:
        run_login_flow()
    else:
        run_sync(args.headless, args.ollama_model, args.ollama_url, args.push, force_audit=args.full_audit)


if __name__ == "__main__":
    main()

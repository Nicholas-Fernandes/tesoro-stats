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

        # Pull total likes from YouTube Studio Analytics if logged in, otherwise sum across Shorts
        studio_likes = None
        page.goto("https://studio.youtube.com/", wait_until="domcontentloaded", timeout=20000)
        time.sleep(3)
        if "studio.youtube.com" in page.url and "accounts.google.com" not in page.url:
            studio_text = page.inner_text("body")
            m_sl = re.search(r"Likes\s+([\d,.]+[KMB]?)", studio_text, re.I)
            if m_sl:
                studio_likes = parse_compact_number(m_sl.group(1))
            elif ollama_model:
                res = extract_with_ollama(ollama_model, "YouTube Studio", studio_text, ollama_url)
                if res.get("totalLikes") is not None:
                    studio_likes = int(res["totalLikes"])

        if studio_likes is not None:
            reconcile_metric(yt, "totalLikes", studio_likes, full_audit, "YouTube")
        elif all_vids and (full_audit or yt.get("totalLikes") is None):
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
        page.goto("https://www.tiktok.com/@tesoro.poodle", wait_until="domcontentloaded", timeout=25000)
        time.sleep(4)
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

        # Try TikTok Studio Creator Insights first if logged in
        studio_views = None
        try:
            page.goto("https://www.tiktok.com/tiktokstudio/analytics", wait_until="domcontentloaded", timeout=20000)
            time.sleep(4)
            if "tiktokstudio/analytics" in page.url and "login" not in page.url:
                st = page.inner_text("body")
                m_sv = re.search(r"(?:Post|Video)\s+views\s+([\d,.]+[KMB]?)", st, re.I)
                if m_sv:
                    studio_views = parse_compact_number(m_sv.group(1))
                elif ollama_model:
                    res = extract_with_ollama(ollama_model, "TikTok Studio Analytics", st, ollama_url)
                    if res.get("lifetimeViews") is not None:
                        studio_views = int(res["lifetimeViews"])
        except Exception:
            pass

        # Scroll profile grid to sum video views & find top TikToks
        page.goto("https://www.tiktok.com/@tesoro.poodle", wait_until="domcontentloaded", timeout=25000)
        time.sleep(3)
        scrolls = 12 if full_audit else 4
        for _ in range(scrolls):
            page.mouse.wheel(0, 1400)
            time.sleep(1.0)
        items = page.eval_on_selector_all(
            'a[href*="/video/"]',
            """els => els.map(a => ({
                url: a.href,
                text: (a.innerText || '').trim(),
                title: (a.getAttribute('title') || a.querySelector('img')?.alt || '').trim()
            }))"""
        )
        seen = set()
        videos = []
        total_views = 0
        for it in items:
            url = it.get("url")
            if not url or url in seen:
                continue
            seen.add(url)
            vnum = parse_compact_number(it.get("text", "").splitlines()[-1] if it.get("text") else "")
            if vnum is not None:
                total_views += vnum
                videos.append({
                    "title": (it.get("title") or "TikTok Video")[:90],
                    "views": format_compact(vnum),
                    "viewsNum": vnum,
                    "url": url,
                })
        best_views = max(studio_views or 0, total_views or 0) or None
        if best_views is not None:
            reconcile_metric(tt, "lifetimeViews", best_views, full_audit, "TikTok")
        if videos:
            videos.sort(key=lambda x: x["viewsNum"], reverse=True)
            tt["topVideos"] = videos[:6]

        print(f"  TikTok: {tt['followers']} followers | {tt['lifetimeViews']} views | {tt['totalLikes']} likes | {tt['contentCount']} videos")
    except Exception as exc:
        print(f"  TikTok sync error: {exc}")


def sync_instagram(page, data: dict, ollama_model: str, ollama_url: str, full_audit: bool = True):
    ig = data["platforms"]["instagram"]
    print("Syncing Instagram...")
    try:
        page.goto("https://www.instagram.com/tesoro.poodle/", wait_until="domcontentloaded", timeout=25000)
        time.sleep(4)
        text = page.inner_text("body")
        m_posts = re.search(r"([\d,.]+[KMB]?)\s+posts", text, re.I)
        m_foll = re.search(r"([\d,.]+[KMB]?)\s+followers", text, re.I)
        if m_posts:
            ig["contentCount"] = parse_compact_number(m_posts.group(1))
        if m_foll:
            ig["followers"] = parse_compact_number(m_foll.group(1))

        # 1) Pull from Meta Business Suite Creator Insights (covers ALL Reels + posts, not just top grid)
        suite_views = None
        try:
            # Lifetime on 90-day full audit; Last 7 Days delta on weekly incremental sync
            date_param = "lifetime" if full_audit else "last_7d"
            page.goto(
                f"https://business.facebook.com/latest/insights/results?date_preset={date_param}",
                wait_until="domcontentloaded",
                timeout=25000,
            )
            time.sleep(5)
            suite_text = page.inner_text("body")
            if "Log in" not in suite_text[:400]:
                m_ig_views = re.search(r"Instagram\s+(?:views|reach)\s+([\d,.]+[KMB]?)", suite_text, re.I)
                if not m_ig_views:
                    m_ig_views = re.search(r"Views\s+([\d,.]+[KMB]?)", suite_text, re.I)
                if m_ig_views:
                    suite_views = parse_compact_number(m_ig_views.group(1))
                elif ollama_model:
                    res = extract_with_ollama(ollama_model, "Instagram Meta Business Suite Insights", suite_text, ollama_url)
                    if res.get("lifetimeViews") is not None:
                        suite_views = int(res["lifetimeViews"])
        except Exception:
            pass

        # In weekly mode, add the 7-day Creator Insights delta onto the saved lifetime baseline
        if not full_audit and suite_views and ig.get("lifetimeViews"):
            prev_v = ig["lifetimeViews"]
            ig["lifetimeViews"] = prev_v + suite_views
            print(f"  [weekly +7d] Instagram views: {prev_v} + {suite_views} = {ig['lifetimeViews']}")

        # 2) Scroll Reels grid for Top Performers (and full sum on 90-day audit)
        page.goto("https://www.instagram.com/tesoro.poodle/reels/", wait_until="domcontentloaded", timeout=25000)
        time.sleep(4)
        max_scrolls = 16 if full_audit else 4
        prev_count = 0
        for _ in range(max_scrolls):
            page.mouse.wheel(0, 1500)
            time.sleep(1.2)
            cur_count = page.eval_on_selector_all('a[href*="/reel/"]', "els => els.length")
            if cur_count == prev_count and cur_count > 0:
                break
            prev_count = cur_count

        reels = page.eval_on_selector_all(
            'a[href*="/reel/"]',
            """els => els.map(a => ({
                url: a.href,
                text: (a.innerText || '').trim(),
                alt: (a.querySelector('img')?.alt || '').trim()
            }))"""
        )
        seen = set()
        top_reels = []
        views_sum = 0
        for r in reels:
            url = r.get("url")
            if not url or url in seen:
                continue
            seen.add(url)
            lines = [ln.strip() for ln in (r.get("text") or "").splitlines() if ln.strip()]
            vnum = parse_compact_number(lines[-1]) if lines else None
            if vnum is not None:
                views_sum += vnum
                top_reels.append({
                    "title": (r.get("alt") or "Instagram Reel")[:90],
                    "views": format_compact(vnum),
                    "viewsNum": vnum,
                    "url": url,
                })
        if full_audit:
            best_ig_views = max(suite_views or 0, views_sum or 0) or None
            if best_ig_views is not None:
                reconcile_metric(ig, "lifetimeViews", best_ig_views, full_audit, "Instagram")
        elif views_sum > (ig.get("lifetimeViews") or 0):
            ig["lifetimeViews"] = views_sum

        if top_reels:
            top_reels.sort(key=lambda x: x["viewsNum"], reverse=True)
            ig["topVideos"] = top_reels[:6]

        print(f"  Instagram: {ig['followers']} followers | {ig['lifetimeViews']} views | {ig['totalLikes']} likes | {ig['contentCount']} posts")
    except Exception as exc:
        print(f"  Instagram sync error: {exc}")


def sync_facebook(page, data: dict, ollama_model: str, ollama_url: str):
    fb = data["platforms"]["facebook"]
    print("Syncing Facebook...")
    fb_url = "https://www.facebook.com/profile.php?id=61597165134368"
    try:
        page.goto(fb_url, wait_until="domcontentloaded", timeout=25000)
        time.sleep(4)
        text = page.inner_text("body")
        m_foll = re.search(r"([\d,.]+[KMB]?)\s+followers", text, re.I)
        m_likes = re.search(r"([\d,.]+[KMB]?)\s+likes", text, re.I)
        if m_foll:
            fb["followers"] = parse_compact_number(m_foll.group(1))
        if m_likes:
            fb["totalLikes"] = parse_compact_number(m_likes.group(1))

        # Check Facebook Reels tab for reel count and views
        page.goto(f"{fb_url}&sk=reels_tab", wait_until="domcontentloaded", timeout=25000)
        time.sleep(4)
        for _ in range(4):
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(1.2)
        reels_links = page.evaluate("""() => {
          return Array.from(document.querySelectorAll('a[href*="/reel/"]')).map(a => ({
            url: a.href.split('?')[0],
            text: (a.innerText || '').trim()
          }));
        }""")
        seen_fb = set()
        fb_views = 0
        for r in reels_links:
            u = r.get("url")
            if not u or u in seen_fb:
                continue
            seen_fb.add(u)
            lines = [ln.strip() for ln in (r.get("text") or "").splitlines() if ln.strip()]
            for ln in reversed(lines):
                v = parse_compact_number(ln)
                if v is not None:
                    fb_views += v
                    break
        if seen_fb:
            fb["contentCount"] = len(seen_fb)
        if fb_views > 0:
            fb["lifetimeViews"] = fb_views

        # Check Meta Business Suite Insights if logged in
        page.goto("https://business.facebook.com/latest/insights/results", wait_until="domcontentloaded", timeout=25000)
        time.sleep(5)
        suite_text = page.inner_text("body")
        m_views = re.search(r"(?:Facebook\s+)?Views\s+([\d,.]+[KMB]?)", suite_text, re.I)
        if m_views:
            suite_v = parse_compact_number(m_views.group(1))
            if suite_v and (fb["lifetimeViews"] is None or suite_v > fb["lifetimeViews"]):
                fb["lifetimeViews"] = suite_v

        if ollama_model:
            res = extract_with_ollama(ollama_model, "Facebook / Meta Business Suite", text + "\n" + suite_text, ollama_url)
            for k in ("followers", "lifetimeViews", "totalLikes", "contentCount"):
                if res.get(k) is not None:
                    fb[k] = int(res[k])

        print(f"  Facebook: {fb['followers']} followers | {fb['lifetimeViews']} views | {fb['totalLikes']} likes | {fb['contentCount']} posts")
    except Exception as exc:
        print(f"  Facebook sync error: {exc}")


def sync_threads(page, data: dict, ollama_model: str, ollama_url: str):
    th = data["platforms"]["threads"]
    print("Syncing Threads...")
    try:
        page.goto("https://www.threads.com/@tesoro.poodle", wait_until="domcontentloaded", timeout=25000)
        time.sleep(4)
        text = page.inner_text("body")
        m_foll = re.search(r"([\d,.]+[KMB]?)\s+followers", text, re.I)
        if m_foll:
            th["followers"] = parse_compact_number(m_foll.group(1))

        # Check Threads Insights page if logged in
        page.goto("https://www.threads.com/insights", wait_until="domcontentloaded", timeout=25000)
        time.sleep(4)
        ins_text = page.inner_text("body")
        m_views = re.search(r"Views\s+([\d,.]+[KMB]?)", ins_text, re.I)
        m_likes = re.search(r"Likes\s+([\d,.]+[KMB]?)", ins_text, re.I)
        if m_views:
            th["lifetimeViews"] = parse_compact_number(m_views.group(1))
        if m_likes:
            th["totalLikes"] = parse_compact_number(m_likes.group(1))

        if ollama_model:
            res = extract_with_ollama(ollama_model, "Threads", text + "\n" + ins_text, ollama_url)
            for k in ("followers", "lifetimeViews", "totalLikes", "contentCount"):
                if res.get(k) is not None:
                    th[k] = int(res[k])

        print(f"  Threads: {th['followers']} followers | {th['lifetimeViews']} views | {th['totalLikes']} likes | {th['contentCount']} threads")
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


def sync_audience_insights(page, ollama_model: str, ollama_url: str, today: str):
    if not INSIGHTS_PATH.exists():
        return
    try:
        insights = json.loads(INSIGHTS_PATH.read_text(encoding="utf-8"))
        page.goto("https://business.facebook.com/latest/insights/people", wait_until="domcontentloaded", timeout=25000)
        time.sleep(4)
        text = page.inner_text("body")
        if "Log in" in text[:400]:
            print("  [insights] Meta Business Suite login required — skipping audience demographics.")
            return

        ig = insights["platforms"]["instagram"]
        m_w = re.search(r"(?:Women|Female)\s*([\d.]+)%", text, re.I)
        m_m = re.search(r"(?:Men|Male)\s*([\d.]+)%", text, re.I)
        if m_w and m_m:
            ig["gender"]["female"] = round(float(m_w.group(1)))
            ig["gender"]["male"] = round(float(m_m.group(1)))
            ig["synced"] = True

        if ollama_model and not ig.get("synced"):
            prompt = (
                "Extract Instagram audience demographics from this Meta Business Suite text. "
                "Return ONLY valid JSON with keys: female (number or null), male (number or null), "
                "topCountries (array of {name, pct}), topCities (array of {name, pct}).\n\n"
                f"{text[:5000]}"
            )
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
                if parsed.get("female") is not None:
                    ig["gender"]["female"] = parsed["female"]
                    ig["gender"]["male"] = parsed.get("male")
                    ig["synced"] = True
                if parsed.get("topCountries"):
                    ig["topCountries"] = parsed["topCountries"][:6]
                    ig["synced"] = True
                if parsed.get("topCities"):
                    ig["topCities"] = parsed["topCities"][:6]
                    ig["synced"] = True

        if ig.get("synced"):
            insights["lastUpdated"] = today
            INSIGHTS_PATH.write_text(json.dumps(insights, indent=2) + "\n", encoding="utf-8")
            print(f"  [insights] Updated {INSIGHTS_PATH}")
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
        sync_facebook(page, data, ollama_model, ollama_url)
        sync_threads(page, data, ollama_model, ollama_url)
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

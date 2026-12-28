#!/usr/bin/env python3
"""Refresh public YouTube and TikTok stats in stats.json while preserving manual fields."""
import datetime
import json
import pathlib
import re
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATS_PATH = ROOT / "stats.json"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def update_tiktok(data: dict) -> None:
    try:
        html = fetch("https://www.tiktok.com/@tesoro.poodle")
        match = re.search(
            r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html
        )
        if not match:
            return
        payload = json.loads(match.group(1))
        stats = (
            payload.get("__DEFAULT_SCOPE__", {})
            .get("webapp.user-detail", {})
            .get("userInfo", {})
            .get("stats", {})
        )
        if not stats:
            return
        tt = data["platforms"]["tiktok"]
        if stats.get("followerCount") is not None:
            tt["followers"] = int(stats["followerCount"])
        if stats.get("followingCount") is not None:
            tt["following"] = int(stats["followingCount"])
        if stats.get("heartCount") is not None:
            tt["totalLikes"] = int(stats["heartCount"])
        if stats.get("videoCount") is not None:
            tt["contentCount"] = int(stats["videoCount"])
        print("Updated TikTok:", tt["followers"], "followers,", tt["totalLikes"], "likes")
    except Exception as exc:
        print("TikTok refresh skipped:", exc)


def update_youtube(data: dict) -> None:
    try:
        html = fetch("https://www.youtube.com/@Tesoro.poodle")
        m_sub = re.search(r'"([\d,]+)\s+subscribers,\s+([\d,]+)\s+videos"', html)
        if m_sub:
            yt = data["platforms"]["youtube"]
            yt["followers"] = int(m_sub.group(1).replace(",", ""))
            yt["contentCount"] = int(m_sub.group(2).replace(",", ""))
            print("Updated YouTube:", yt["followers"], "subs,", yt["contentCount"], "videos")
    except Exception as exc:
        print("YouTube refresh skipped:", exc)


def main() -> None:
    data = json.loads(STATS_PATH.read_text(encoding="utf-8"))
    update_youtube(data)
    update_tiktok(data)
    data["lastUpdated"] = datetime.date.today().isoformat()
    STATS_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

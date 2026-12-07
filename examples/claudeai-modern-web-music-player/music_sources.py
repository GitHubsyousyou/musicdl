"""MusicSquare-compatible search adapters for Netease, QQ, Kuwo and JOOX.

The upstream MusicSquare project documents these four providers and uses
provider-specific APIs. This module normalizes their responses for Soundtrack.
"""
from urllib.parse import urlparse, parse_qs

import requests
from concurrent.futures import ThreadPoolExecutor

TIMEOUT = (8, 18)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

JOOX_TOKEN = "f84ao9lMF_q7husBWRfgUw"
JOOX_BR = 4


def _json(url, params=None):
    response = requests.get(url, params=params, headers=HEADERS,
                            timeout=TIMEOUT, verify=False)
    response.raise_for_status()
    return response.json()


def _ext(url, fallback="mp3"):
    try:
        suffix = urlparse(url).path.rsplit(".", 1)[-1].lower()
        if suffix in {"mp3", "flac", "m4a", "aac", "ogg", "wav", "ape"}:
            return suffix
    except Exception:
        pass
    return fallback


def _record(source, name, artist, album="", song_id="", url="", cover="",
            lyric="", duration="", bitrate="", file_size="", ext=""):
    return {
        "source": source,
        "song_name": str(name or "").strip(),
        "singers": str(artist or "").strip(),
        "album": str(album or "").strip(),
        "song_id": str(song_id or ""),
        "download_url": str(url or ""),
        "cover_url": str(cover or ""),
        "lyric": str(lyric or ""),
        "duration": str(duration or ""),
        "bitrate": str(bitrate or ""),
        "file_size": str(file_size or ""),
        "ext": ((ext or _ext(url)).lower() if (ext or _ext(url)).lower() in {"mp3", "flac", "m4a", "aac", "ogg", "wav", "ape"} else _ext(url)),
        "headers": dict(HEADERS),
    }


def _netease(keyword, limit):
    rows = _json("https://api.qijieya.cn/meting/", {
        "type": "search", "id": keyword, "limit": limit, "server": "netease"
    })
    if not isinstance(rows, list):
        raise ValueError("网易云搜索接口返回格式异常")
    results = []
    for row in rows[:limit]:
        raw_url = row.get("url") or ""
        query = parse_qs(urlparse(raw_url).query)
        song_id = (query.get("id") or [""])[0]
        audio_url = raw_url if raw_url.startswith("http") and not (
            "type=search" in raw_url
        ) else ""
        results.append(_record(
            "NeteaseMusicClient", row.get("name"), row.get("artist"),
            song_id=song_id, url=audio_url, cover=row.get("pic"),
            lyric=row.get("lyric") or "", ext=_ext(audio_url)
        ))
    return [r for r in results if r["song_name"]]


def _qq(keyword, limit):
    rows = _json("https://tang.api.s01s.cn/music_open_api.php",
                 {"msg": keyword, "type": "json"})
    if isinstance(rows, dict):
        rows = rows.get("data") if isinstance(rows.get("data"), list) else []
    if not isinstance(rows, list):
        raise ValueError("QQ音乐搜索接口返回格式异常")

    def resolve(row):
        mid = row.get("song_mid") or row.get("mid")
        if not mid:
            return None
        detail = _json("https://tang.api.s01s.cn/music_open_api.php",
                       {"msg": keyword, "type": "json", "mid": mid})
        if not isinstance(detail, dict):
            detail = {}
        play = next((detail.get(k) for k in (
            "song_play_url_sq", "song_play_url_pq", "song_play_url_hq",
            "song_play_url_standard", "song_play_url_fq", "song_play_url"
        ) if detail.get(k)), "")
        return _record(
            "QQMusicClient",
            detail.get("song_title") or row.get("song_title"),
            detail.get("singer_name") or row.get("singer_name"),
            album=detail.get("album_name") or detail.get("album_title") or "",
            song_id=mid, url=play,
            cover=detail.get("album_pic") or detail.get("singer_pic") or "",
            lyric=detail.get("song_lyric") or detail.get("lyric") or "",
            bitrate=detail.get("kbps_sq") or detail.get("kbps_hq") or "",
            ext=_ext(play)
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        return [r for r in pool.map(resolve, rows[:limit]) if r and r["song_name"]]


def _kuwo(keyword, limit):
    payload = _json("https://oiapi.net/api/Kuwo/",
                    {"msg": keyword, "page": 1, "limit": limit})
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("酷我搜索接口返回格式异常")

    def resolve(pair):
        idx, row = pair
        rid = row.get("rid")
        if not rid:
            return None
        detail_payload = _json("https://oiapi.net/api/Kuwo/",
                               {"msg": keyword, "n": idx, "br": 1})
        detail = detail_payload.get("data") if isinstance(detail_payload, dict) else None
        if not isinstance(detail, dict):
            detail = {}
        audio_url = detail.get("url") or ""
        return _record(
            "KuwoMusicClient", detail.get("song") or row.get("song"),
            detail.get("singer") or row.get("singer"),
            album=detail.get("album") or row.get("album"),
            song_id=detail.get("rid") or rid, url=audio_url,
            cover=detail.get("picture") or row.get("picture") or "",
            lyric=detail.get("lyric") or detail.get("lrc") or "",
            bitrate=detail.get("level") or detail.get("format") or "",
            ext=detail.get("format") or _ext(audio_url)
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        return [r for r in pool.map(resolve, enumerate(rows[:limit], 1)) if r and r["song_name"]]


def _joox(keyword, limit):
    payload = _json("https://apicx.asia/api/joox_music", {
        "msg": keyword, "token": JOOX_TOKEN, "br": JOOX_BR
    })
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("songs") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("JOOX搜索接口返回格式异常")
    quality_order = (
        "Atmos全景声", "无损FLAC", "Hi-Res无损", "母带无损",
        "OGG 320", "MP3 320", "AAC 192", "OGG 192", "MP3 128",
        "AAC 96", "AAC 48"
    )

    def resolve(pair):
        idx, row = pair
        detail_payload = _json("https://apicx.asia/api/joox_music", {
            "msg": keyword, "n": idx, "token": JOOX_TOKEN, "br": JOOX_BR
        })
        detail = detail_payload.get("data") if isinstance(detail_payload, dict) else {}
        detail = detail if isinstance(detail, dict) else {}
        links = detail.get("播放链接") or {}
        audio_url = next((links.get(q) for q in quality_order if links.get(q)), "")
        return _record(
            "JooxMusicClient",
            detail.get("歌曲名称") or row.get("歌曲名称"),
            detail.get("歌手") or row.get("歌手"),
            album=detail.get("专辑") or row.get("专辑"),
            song_id=detail.get("歌曲ID") or row.get("歌曲ID") or row.get("songmid"),
            url=audio_url, lyric=detail.get("歌词内容") or row.get("歌词内容") or "",
            bitrate=next((q for q in quality_order if links.get(q)), ""),
            ext=_ext(audio_url)
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        return [r for r in pool.map(resolve, enumerate(rows[:limit], 1)) if r and r["song_name"]]



PROVIDERS = {
    "NeteaseMusicClient": _netease,
    "QQMusicClient": _qq,
    "KuwoMusicClient": _kuwo,
    "JooxMusicClient": _joox,
}


def search_source(source, keyword, limit=10):
    provider = PROVIDERS.get(source)
    if provider is None:
        raise ValueError("未支持的音乐源：" + str(source))
    results = provider(keyword, max(1, min(int(limit), 20)))
    # Keep only usable records; playback/download requires a resolved HTTP URL.
    return [r for r in results if r.get("song_name") and
            r.get("download_url", "").startswith("http")]

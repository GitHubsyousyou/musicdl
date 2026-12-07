"""MusicSquare-compatible provider adapters.

Search returns track metadata first. Playback URLs are resolved lazily when a
track is played or downloaded, matching MusicSquare's search/detail workflow.
"""
from urllib.parse import urlparse, parse_qs
from concurrent.futures import ThreadPoolExecutor
import requests

TIMEOUT = (8, 18)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}
JOOX_TOKEN = "f84ao9lMF_q7husBWRfgUw"
JOOX_BR = 4
ALLOWED_EXT = {"mp3", "flac", "m4a", "aac", "ogg", "wav", "ape"}


def _get(url, params=None):
    r = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT, verify=False)
    r.raise_for_status()
    return r


def _json(url, params=None):
    return _get(url, params).json()


def _ext(url, fallback="mp3"):
    try:
        suffix = urlparse(url).path.rsplit(".", 1)[-1].lower()
        return suffix if suffix in ALLOWED_EXT else fallback
    except Exception:
        return fallback


def _first(row, *keys):
    """Return the first non-empty field from provider-specific metadata aliases."""
    for key in keys:
        value = row.get(key) if isinstance(row, dict) else None
        if value not in (None, "", [], {}):
            return value
    return ""


def _duration(value):
    if value in (None, ""):
        return ""
    try:
        seconds = int(float(value))
        if seconds > 10000:
            seconds //= 1000
        return f"{seconds // 60}:{seconds % 60:02d}"
    except (TypeError, ValueError):
        return str(value)

def _record(source, name, artist, album="", song_id="", url="", cover="", lyric="",
            duration="", bitrate="", file_size="", ext="", keyword="", index=1):
    return {
        "source": source, "song_name": str(name or "").strip(),
        "singers": str(artist or "").strip(), "album": str(album or "").strip(),
        "song_id": str(song_id or ""), "download_url": str(url or ""),
        "cover_url": str(cover or ""), "lyric": str(lyric or ""),
        "duration": str(duration or ""), "bitrate": str(bitrate or ""),
        "file_size": str(file_size or ""),
        "ext": (ext or _ext(url)).lower() if (ext or _ext(url)).lower() in ALLOWED_EXT else _ext(url),
        "headers": dict(HEADERS), "keyword": keyword, "source_index": index,
    }



def _netease(keyword, limit):
    rows = _json("https://api.qijieya.cn/meting/", {
        "type": "search", "id": keyword, "limit": limit, "server": "netease"
    })
    if not isinstance(rows, list):
        raise ValueError("网易云搜索接口返回格式异常")
    results = []
    for idx, row in enumerate(rows[:limit], 1):
        raw_url = row.get("url") or ""
        query = parse_qs(urlparse(raw_url).query)
        song_id = (query.get("id") or [""])[0]
        results.append(_record(
            "NeteaseMusicClient", _first(row, "name", "song_name", "title"),
            _first(row, "artist", "singer", "singers"),
            album=_first(row, "album", "album_name", "albumname"),
            song_id=song_id, url=raw_url if raw_url.startswith("http") else "",
            cover=_first(row, "pic", "cover", "cover_url", "album_pic", "album_img"),
            lyric=_first(row, "lyric", "lrc"),
            duration=_duration(_first(row, "time", "duration", "interval", "song_time")),
            bitrate=_first(row, "bitrate", "kbps", "quality"),
            file_size=_first(row, "file_size", "filesize", "size"),
            ext=_ext(raw_url), keyword=keyword, index=idx))
    return [r for r in results if r["song_name"]]

def _qq(keyword, limit):
    payload = _json("https://tang.api.s01s.cn/music_open_api.php",
                    {"msg": keyword, "type": "json"})
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("QQ音乐搜索接口返回格式异常")
    results = []
    for idx, row in enumerate(rows[:limit], 1):
        sid = _first(row, "song_mid", "mid", "songmid", "songid", "song_id")
        if not sid:
            continue
        results.append(_record(
            "QQMusicClient",
            _first(row, "song_title", "songname", "song_name", "name", "title"),
            _first(row, "singer_name", "singer", "artist", "singers"),
            album=_first(row, "album_name", "album", "album_title", "albumname"),
            song_id=sid,
            cover=_first(row, "album_pic", "album_img", "pic", "cover", "cover_url", "singer_pic"),
            lyric=_first(row, "song_lyric", "lyric", "lrc"),
            duration=_duration(_first(row, "duration", "interval", "song_time", "time")),
            bitrate=_first(row, "bitrate", "kbps", "quality"),
            file_size=_first(row, "file_size", "filesize", "size"),
            keyword=keyword, index=idx))
    return results

def _kuwo(keyword, limit):
    payload = _json("https://oiapi.net/api/Kuwo/",
                    {"msg": keyword, "page": 1, "limit": limit})
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("酷我搜索接口返回格式异常")
    results = []
    for idx, row in enumerate(rows[:limit], 1):
        sid = _first(row, "rid", "id", "song_id")
        if not sid:
            continue
        results.append(_record(
            "KuwoMusicClient", _first(row, "song", "name", "songname", "title"),
            _first(row, "singer", "artist", "singers"),
            album=_first(row, "album", "album_name", "albumname"),
            song_id=sid,
            cover=_first(row, "picture", "pic", "cover", "cover_url", "albumpic"),
            lyric=_first(row, "lyric", "lrc", "lyrics"),
            duration=_duration(_first(row, "duration", "time", "song_time", "interval")),
            bitrate=_first(row, "bitrate", "kbps", "format", "quality"),
            file_size=_first(row, "file_size", "filesize", "size"),
            keyword=keyword, index=idx))
    return results
def _joox(keyword, limit):
    payload = _json("https://apicx.asia/api/joox_music", {
        "msg": keyword, "token": JOOX_TOKEN, "br": JOOX_BR
    })
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("songs") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("JOOX搜索接口返回格式异常")
    return [_record("JooxMusicClient", row.get("歌曲名称"), row.get("歌手"),
            album=row.get("专辑"), song_id=row.get("歌曲ID") or row.get("songmid"),
            lyric=row.get("歌词内容") or "", keyword=keyword, index=idx)
            for idx, row in enumerate(rows[:limit], 1)
            if row.get("歌曲名称")]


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
    return provider(keyword, max(1, min(int(limit), 30)))


def resolve_source(track):
    """Resolve a playable URL only when the user requests playback/download."""
    source = track.get("source")
    keyword = track.get("keyword") or ""
    song_id = track.get("song_id") or ""
    index = max(1, int(track.get("source_index") or 1))
    url = track.get("download_url") or ""

    if source == "NeteaseMusicClient":
        if not url and song_id:
            response = _get("https://api.qijieya.cn/meting/", {
                "server": "netease", "type": "url", "id": song_id
            })
            url = response.text.strip().strip('"')
            if url.startswith("{"):
                try:
                    data = response.json()
                    url = data.get("url") or data.get("data") or ""
                except Exception:
                    pass

    elif source == "QQMusicClient":
        detail = _json("https://tang.api.s01s.cn/music_open_api.php", {
            "msg": keyword, "type": "json", "mid": song_id
        })
        if isinstance(detail, dict):
            for key in ("song_play_url_sq", "song_play_url_pq", "song_play_url_accom",
                        "song_play_url_hq", "song_play_url_standard",
                        "song_play_url_fq", "song_play_url"):
                if detail.get(key):
                    url = detail[key]
                    track["bitrate"] = detail.get("kbps_sq") or detail.get("kbps_hq") or ""
                    track["album"] = detail.get("album_name") or detail.get("album_title") or track.get("album", "")
                    track["cover_url"] = detail.get("album_pic") or detail.get("singer_pic") or ""
                    track["lyric"] = detail.get("song_lyric") or detail.get("lyric") or track.get("lyric", "")
                    break

    elif source == "KuwoMusicClient":
        detail_payload = _json("https://oiapi.net/api/Kuwo/", {
            "msg": keyword, "n": index, "br": 1
        })
        detail = detail_payload.get("data") if isinstance(detail_payload, dict) else None
        if isinstance(detail, dict):
            url = detail.get("url") or ""
            track["album"] = detail.get("album") or track.get("album", "")
            track["cover_url"] = detail.get("picture") or track.get("cover_url", "")
            track["lyric"] = detail.get("lyric") or detail.get("lrc") or detail.get("lyrics") or ""
            track["bitrate"] = detail.get("level") or detail.get("format") or ""

    elif source == "JooxMusicClient":
        detail_payload = _json("https://apicx.asia/api/joox_music", {
            "msg": keyword, "n": index, "token": JOOX_TOKEN, "br": JOOX_BR
        })
        detail = detail_payload.get("data") if isinstance(detail_payload, dict) else None
        if isinstance(detail, dict):
            links = detail.get("播放链接") or {}
            order = ("Atmos全景声", "无损FLAC", "Hi-Res无损", "母带无损",
                     "OGG 320", "MP3 320", "AAC 192", "OGG 192",
                     "MP3 128", "AAC 96", "AAC 48")
            for quality in order:
                if links.get(quality):
                    url = links[quality]
                    track["bitrate"] = quality
                    break
            track["album"] = detail.get("专辑") or track.get("album", "")
            track["lyric"] = detail.get("歌词内容") or track.get("lyric", "")

    if not isinstance(url, str) or not url.startswith("http"):
        raise ValueError("该音乐源暂时没有返回可播放地址")
    track["download_url"] = url
    track["ext"] = _ext(url, track.get("ext") or "mp3")
    return track

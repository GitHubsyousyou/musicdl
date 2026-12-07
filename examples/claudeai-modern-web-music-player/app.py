'''
Function:
    A modern web-based music search / download / player powered by musicdl.

    The hard, slow part of musicdl is search: for every track it resolves the real
    audio URL (network round-trips), which is why a naive blocking call feels frozen.
    This server never blocks on that. It drives musicdl's per-result `_search` itself,
    watches the shared result list grow, and streams every track to the browser the
    instant it is resolved (Server-Sent Events). A per-source watchdog abandons any
    source that hangs, so one stuck platform can never freeze the whole UI.

Author:
    Built on top of CharlesPikachu/musicdl.
'''
import os
import sys
import re
import time
import uuid
import json
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
import requests
from flask import Flask, request, Response, jsonify, send_from_directory, stream_with_context

from musicdl import musicdl


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, 'static')
DOWNLOAD_DIR = os.path.join(HERE, 'downloads')
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

# Broad source catalog. Six mainstream Chinese sources are enabled by default;
# optional international, indie, aggregator and AI sources can be selected in the UI.
SUPPORTED_SOURCES = {
    # 中文主流平台
    'MiguMusicClient': {'label': '咪咕音乐', 'short': 'Migu', 'default': True, 'group': 'cn'},
    'NeteaseMusicClient': {'label': '网易云音乐', 'short': 'Netease', 'default': True, 'group': 'cn'},
    'KuwoMusicClient': {'label': '酷我音乐', 'short': 'Kuwo', 'default': True, 'group': 'cn'},
    'QQMusicClient': {'label': 'QQ音乐', 'short': 'QQ', 'default': True, 'group': 'cn'},
    'KugouMusicClient': {'label': '酷狗音乐', 'short': 'Kugou', 'default': True, 'group': 'cn'},
    'QianqianMusicClient': {'label': '千千音乐', 'short': 'Qianqian', 'default': True, 'group': 'cn'},
    'BilibiliMusicClient': {'label': '哔哩哔哩', 'short': 'Bilibili', 'default': False, 'group': 'cn'},
    'StreetVoiceMusicClient': {'label': 'StreetVoice', 'short': 'StreetVoice', 'default': False, 'group': 'cn'},
    'FiveSingMusicClient': {'label': '5SING', 'short': 'FiveSing', 'default': False, 'group': 'cn'},
    'SodaMusicClient': {'label': '汽水音乐', 'short': 'Soda', 'default': False, 'group': 'cn'},
    'BodianMusicClient': {'label': '波点音乐', 'short': 'Bodian', 'default': False, 'group': 'cn'},
    'MOOVMusicClient': {'label': 'MOOV', 'short': 'MOOV', 'default': False, 'group': 'global'},
    # 国际平台
    'JooxMusicClient': {'label': 'JOOX', 'short': 'JOOX', 'default': False, 'group': 'global'},
    'SpotifyMusicClient': {'label': 'Spotify', 'short': 'Spotify', 'default': False, 'group': 'global'},
    'YouTubeMusicClient': {'label': 'YouTube Music', 'short': 'YouTubeMusic', 'default': False, 'group': 'global'},
    'AppleMusicClient': {'label': 'Apple Music', 'short': 'AppleMusic', 'default': False, 'group': 'global'},
    'SoundCloudMusicClient': {'label': 'SoundCloud', 'short': 'SoundCloud', 'default': False, 'group': 'global'},
    'DeezerMusicClient': {'label': 'Deezer', 'short': 'Deezer', 'default': False, 'group': 'global'},
    'QobuzMusicClient': {'label': 'Qobuz', 'short': 'Qobuz', 'default': False, 'group': 'global'},
    'TIDALMusicClient': {'label': 'TIDAL', 'short': 'TIDAL', 'default': False, 'group': 'global'},
    'JioSaavnMusicClient': {'label': 'JioSaavn', 'short': 'JioSaavn', 'default': False, 'group': 'global'},
    # 独立与免费音乐
    'JamendoMusicClient': {'label': 'Jamendo', 'short': 'Jamendo', 'default': False, 'group': 'indie'},
    'AudiusMusicClient': {'label': 'Audius', 'short': 'Audius', 'default': False, 'group': 'indie'},
    'WikimediaCommonsMusicClient': {'label': 'Wikimedia', 'short': 'Wikimedia', 'default': False, 'group': 'indie'},
    'FMAMusicClient': {'label': 'Free Music Archive', 'short': 'FMA', 'default': False, 'group': 'indie'},
    'CCMixterMusicClient': {'label': 'ccMixter', 'short': 'ccMixter', 'default': False, 'group': 'indie'},
    'OpenGameArtMusicClient': {'label': 'OpenGameArt', 'short': 'OpenGameArt', 'default': False, 'group': 'indie'},
    # 聚合入口（依赖第三方服务）
    'GDStudioMusicClient': {'label': 'GDStudio聚合', 'short': 'GDStudio', 'default': False, 'group': 'aggregate'},
    'TuneHubMusicClient': {'label': 'TuneHub', 'short': 'TuneHub', 'default': False, 'group': 'aggregate'},
    'MP3JuiceMusicClient': {'label': 'MP3Juice', 'short': 'MP3Juice', 'default': False, 'group': 'aggregate'},
    'MyFreeMP3MusicClient': {'label': 'MyFreeMP3', 'short': 'MyFreeMP3', 'default': False, 'group': 'aggregate'},
    'JBSouMusicClient': {'label': 'JBSou', 'short': 'JBSou', 'default': False, 'group': 'aggregate'},
    'XiaoBaiMusicClient': {'label': '小白音乐', 'short': 'XiaoBai', 'default': False, 'group': 'aggregate'},
    'SunoMusicClient': {'label': 'Suno', 'short': 'Suno', 'default': False, 'group': 'ai'},
}

SOURCE_ORDER = list(SUPPORTED_SOURCES.keys())

SEARCH_SIZE_PER_SOURCE = 3       # resolve fewer tracks per source for faster first results
PER_SOURCE_TIMEOUT = 35          # allow time for upstream audio URL resolution
RESULT_EXT_TO_MIME = {
    'mp3': 'audio/mpeg', 'flac': 'audio/flac', 'wav': 'audio/wav',
    'm4a': 'audio/mp4', 'aac': 'audio/aac', 'ape': 'audio/x-ape', 'ogg': 'audio/ogg',
}


# ---------------------------------------------------------------------------
# musicdl client manager (one MusicClient, lazily built, holds all sources)
# ---------------------------------------------------------------------------
class ClientManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._mc = None

    def _build(self):
        cfg = {
            s: {
                'search_size_per_source': SEARCH_SIZE_PER_SOURCE,
                'search_size_per_page': SEARCH_SIZE_PER_SOURCE,
                'strict_limit_search_size_per_page': True,
                'disable_print': True
            }
            for s in SUPPORTED_SOURCES
        }

        cfg['GDStudioMusicClient'] = {
            'search_size_per_source': SEARCH_SIZE_PER_SOURCE,
            'disable_print': True,
            'allowed_music_sources': [
                'embeat', 'spotify', 'tencent', 'netease',
                'kuwo', 'tidal', 'qobuz', 'joox',
                'bilibili', 'apple', 'ytmusic'
            ],
            'host': 'music.gdstudio.xyz'
        }

        return musicdl.MusicClient(
            music_sources=list(SUPPORTED_SOURCES.keys()),
            init_music_clients_cfg=cfg
        )


    def client(self, source):
        if source not in SUPPORTED_SOURCES:
            raise ValueError(f'Unsupported music source: {source}')
        if self._mc is None:
            with self._lock:
                if self._mc is None:
                    self._mc = self._build()
        return self._mc.music_clients[source]



MANAGER = ClientManager()


# ---------------------------------------------------------------------------
# in-memory registry: token -> resolved track (so play/download need no re-search)
# ---------------------------------------------------------------------------
class TrackRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self._tracks = {}

    def add(self, song_info, source):
        token = uuid.uuid4().hex[:16]
        client = MANAGER.client(source)
        headers = dict(getattr(client, 'default_download_headers', {}) or {})
        headers.update(dict(getattr(song_info, 'default_download_headers', {}) or {}))
        cookies = dict(getattr(client, 'default_download_cookies', {}) or {})
        cookies.update(dict(getattr(song_info, 'default_download_cookies', {}) or {}))
        with self._lock:
            self._tracks[token] = {
                'song_info': song_info,
                'source': source,
                'headers': headers,
                'cookies': cookies,
            }
        return token

    def get(self, token):
        with self._lock:
            return self._tracks.get(token)


REGISTRY = TrackRegistry()


class _NullProgress:
    '''A no-op stand-in for rich.Progress so we can call musicdl's `_search`
    without rendering anything to a terminal.'''
    def add_task(self, *a, **k): return 0
    def update(self, *a, **k): pass
    def advance(self, *a, **k): pass
    def __getattr__(self, _): return lambda *a, **k: None


def _track_payload(song_info, token):
    '''Serialize a SongInfo into the minimal JSON the frontend needs.'''
    def s(v):
        return '' if v is None else str(v)
    ext = s(song_info.ext).lower().lstrip('.')
    return {
        'token': token,
        'source': SUPPORTED_SOURCES.get(s(song_info.source), {}).get('short', s(song_info.source)),
        'source_label': SUPPORTED_SOURCES.get(s(song_info.source), {}).get('label', s(song_info.source)),
        'song_name': s(song_info.song_name) or '未知曲目',
        'singers': s(song_info.singers) or '未知艺人',
        'album': s(song_info.album),
        'ext': ext,
        'bitrate': s(getattr(song_info, 'bitrate', None) or getattr(song_info, 'bit_rate', None) or getattr(song_info, 'kbps', None)),
        'file_size': s(song_info.file_size),
        'duration': s(song_info.duration),
        'cover_url': s(song_info.cover_url),
        'has_lyric': bool(getattr(song_info, 'lyric', None)),
        'lossless': ext in {'flac', 'wav', 'ape', 'alac'},
    }


# ---------------------------------------------------------------------------
# streaming search: drive musicdl per result, emit each track as it resolves
# ---------------------------------------------------------------------------
def search_stream(keyword, sources):
    '''Yield each resolved result immediately while limiting source-level concurrency.'''
    out = queue.Queue()
    seen_identifiers = set()
    seen_lock = threading.Lock()

    def emit(event, data):
        out.put(f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n')

    def run_source(source):
        label = SUPPORTED_SOURCES[source]['label']
        emit('source_start', {'source': source, 'label': label})
        try:
            client = MANAGER.client(source)
            progress = _NullProgress()
            log_path = getattr(getattr(client, 'logger_handle', None), 'log_file_path', None)
            try:
                search_urls = client._constructsearchurls(keyword=keyword, rule={}, request_overrides={})
            except Exception as err:
                emit('source_error', {'source': source, 'label': label, 'message': '生成搜索地址失败：' + str(err)})
                return
            if not search_urls:
                emit('source_error', {'source': source, 'label': label, 'message': '音乐源没有生成任何搜索地址'})
                return
            buckets = [[] for _ in search_urls]
            errors = []
            error_lock = threading.Lock()
            threads = []
            for i, url in enumerate(search_urls):
                t = threading.Thread(
                    target=_safe_search,
                    args=(client, keyword, url, buckets[i], progress, errors, error_lock),
                    daemon=True,
                )
                t.start()
                threads.append(t)

            deadline = time.time() + PER_SOURCE_TIMEOUT
            cursors = [0] * len(buckets)
            count = 0
            while True:
                count += _drain(buckets, cursors, source, seen_identifiers, seen_lock, emit)
                alive = any(t.is_alive() for t in threads)
                if not alive or time.time() > deadline:
                    break
                time.sleep(0.12)
            count += _drain(buckets, cursors, source, seen_identifiers, seen_lock, emit)
            timed_out = any(t.is_alive() for t in threads)
            raw_count = sum(len(bucket) for bucket in buckets)
            log_errors = _read_source_log_errors(log_path, source)
            details = (errors + log_errors)[-4:]
            emit('source_done', {
                'source': source, 'label': label, 'count': count,
                'raw_count': raw_count, 'url_count': len(search_urls),
                'timed_out': timed_out, 'errors': details
            })
        except Exception as err:
            emit('source_error', {'source': source, 'label': label, 'message': str(err)})

    valid = [s for s in SOURCE_ORDER if s in sources]
    if not valid:
        yield 'event: done\ndata: {"count": 0}\n\n'
        return

    # Avoid creating dozens of simultaneous source threads when the user selects all.
    with ThreadPoolExecutor(max_workers=min(8, len(valid))) as pool:
        futures = [pool.submit(run_source, source) for source in valid]
        total = 0
        while True:
            try:
                msg = out.get(timeout=0.25)
                if msg.startswith('event: result'):
                    total += 1
                yield msg
            except queue.Empty:
                if all(f.done() for f in futures):
                    break
        for future in futures:
            future.result()
        while not out.empty():
            msg = out.get_nowait()
            if msg.startswith('event: result'):
                total += 1
            yield msg
    yield f'event: done\ndata: {{"count": {total}}}\n\n'


def _safe_search(client, keyword, url, bucket, progress, errors=None, error_lock=None):
    try:
        client._search(keyword=keyword, search_url=url, request_overrides={},
                song_infos=bucket, progress=progress)
    except Exception as err:
        if errors is not None:
            message = f'{type(err).__name__}: {err}'
            if error_lock:
                with error_lock:
                    errors.append(message)
            else:
                errors.append(message)


def _read_source_log_errors(log_path, source):
    '''Read recent musicdl errors for one source without exposing request URLs.'''
    if not log_path or not os.path.isfile(log_path):
        return []
    try:
        with open(log_path, 'r', encoding='utf-8', errors='replace') as fp:
            lines = fp.readlines()[-800:]
        found = []
        for line in lines:
            if source not in line or 'Error:' not in line:
                continue
            message = line.split('Error:', 1)[1].strip()
            message = message.split(')', 1)[0].strip()
            if message and message not in found:
                found.append(message[:240])
        return found[-4:]
    except Exception:
        return []


def _drain(buckets, cursors, source, seen, lock, emit):
    '''Emit every newly-appeared track across all page buckets; dedup by id.'''
    emitted = 0
    for i, bucket in enumerate(buckets):
        while cursors[i] < len(bucket):
            song_info = bucket[cursors[i]]
            cursors[i] += 1
            try:
                ident = getattr(song_info, 'identifier', None)
                # IDs are only unique within a platform. Include source in the key;
                # when a platform omits IDs, use track metadata instead of collapsing
                # every missing ID into the same 'None' entry.
                if ident not in (None, '', 'None'):
                    dedup_key = (source, str(ident))
                else:
                    dedup_key = (source, str(getattr(song_info, 'song_name', '') or '').strip().casefold(),
                                 str(getattr(song_info, 'singers', '') or '').strip().casefold(),
                                 str(getattr(song_info, 'album', '') or '').strip().casefold())
                with lock:
                    if dedup_key in seen:
                        continue
                    seen.add(dedup_key)
                token = REGISTRY.add(song_info, source)
                emit('result', _track_payload(song_info, token))
                emitted += 1
            except Exception:
                continue
    return emitted


# ---------------------------------------------------------------------------
# downloads: chunked, with live progress, using the musicdl-resolved URL
# ---------------------------------------------------------------------------
DOWNLOADS = {}
DL_LOCK = threading.Lock()


def _safe_name(name):
    name = re.sub(r'[\\/:*?"<>|]', '_', name or 'track').strip()
    return name[:120] or 'track'


def run_download(download_id, token):
    entry = REGISTRY.get(token)
    if not entry:
        _set_dl(download_id, status='error', message='曲目已过期，请重新搜索')
        return
    song = entry['song_info']
    url = getattr(song, 'download_url', None)
    if not isinstance(url, str) or not url.startswith('http'):
        _set_dl(download_id, status='error', message='该曲目没有可用的下载地址')
        return

    # All downloads go directly into the single shared downloads directory.
    # Do not create per-platform subfolders; both folder buttons and file reveal
    # use this exact DOWNLOAD_DIR.
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    ext = (str(song.ext) or 'mp3').lstrip('.')
    stem = f"{_safe_name(str(song.song_name))} - {_safe_name(str(song.singers))}"
    fname = f"{stem}.{ext}"
    path = os.path.join(DOWNLOAD_DIR, fname)

    # Keep files from different sources / repeated downloads instead of overwriting.
    suffix = 2
    while os.path.exists(path) or os.path.exists(path + '.part'):
        fname = f"{stem} ({suffix}).{ext}"
        path = os.path.join(DOWNLOAD_DIR, fname)
        suffix += 1

    try:
        with requests.get(url, headers=entry['headers'], cookies=entry['cookies'],
                          stream=True, timeout=(10, 30), verify=False) as resp:
            resp.raise_for_status()
            total = int(float(resp.headers.get('Content-Length', 0) or 0))
            if total <= 0:
                total = int(getattr(song, 'file_size_bytes', 0) or 0)
            _set_dl(download_id, status='downloading', total=total, downloaded=0,
                    name=fname, path=path)
            done = 0
            last = time.time()
            last_bytes = 0
            tmp = path + '.part'
            with open(tmp, 'wb') as fp:
                for chunk in resp.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    fp.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if now - last >= 0.25:
                        speed = (done - last_bytes) / (now - last)
                        _set_dl(download_id, downloaded=done, total=total, speed=speed)
                        last, last_bytes = now, done
            os.replace(tmp, path)
            _set_dl(download_id, status='done', downloaded=done,
                    total=total or done, speed=0, name=fname, path=path)
    except Exception as err:
        _set_dl(download_id, status='error', message=str(err))


def _set_dl(download_id, **fields):
    with DL_LOCK:
        rec = DOWNLOADS.setdefault(download_id, {})
        rec.update(fields)
        rec['updated'] = time.time()


def _get_dl(download_id):
    with DL_LOCK:
        return dict(DOWNLOADS.get(download_id, {}))


# ---------------------------------------------------------------------------
# Flask app + routes
# ---------------------------------------------------------------------------
app = Flask(__name__, static_folder=None)
requests.packages.urllib3.disable_warnings()


@app.route('/api/open-downloads', methods=['POST'])
def api_open_downloads():
    try:
        if os.name == 'nt':
            os.startfile(DOWNLOAD_DIR)
        elif sys.platform == 'darwin':
            import subprocess
            subprocess.Popen(['open', DOWNLOAD_DIR])
        else:
            import subprocess
            subprocess.Popen(['xdg-open', DOWNLOAD_DIR])
        return jsonify({'ok': True})
    except Exception as err:
        return jsonify({'error': str(err)}), 500


@app.route('/')
def index():
    return send_from_directory(STATIC_DIR, 'index.html')


@app.route('/static/<path:fname>')
def static_files(fname):
    return send_from_directory(STATIC_DIR, fname)


@app.route('/api/sources')
def api_sources():
    return jsonify([
        {'id': sid, 'label': SUPPORTED_SOURCES[sid]['label'],
         'short': SUPPORTED_SOURCES[sid]['short'], 'default': SUPPORTED_SOURCES[sid]['default'], 'group': SUPPORTED_SOURCES[sid].get('group', 'other')}
        for sid in SOURCE_ORDER
    ])


@app.route('/api/search')
def api_search():
    keyword = (request.args.get('q') or '').strip()
    raw_sources = (request.args.get('sources') or '').strip()
    sources = [s for s in raw_sources.split(',') if s in SUPPORTED_SOURCES]
    if not sources:
        sources = [s for s in SOURCE_ORDER if SUPPORTED_SOURCES[s]['default']]
    if not keyword:
        return jsonify({'error': '请输入搜索关键词'}), 400

    @stream_with_context
    def generate():
        yield 'retry: 10000\n\n'
        for msg in search_stream(keyword, sources):
            yield msg

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/api/stream/<token>')
def api_stream(token):
    '''Proxy the upstream audio with Range support so <audio> can seek.'''
    entry = REGISTRY.get(token)
    if not entry:
        return 'expired', 404
    song = entry['song_info']
    url = getattr(song, 'download_url', None)
    if not isinstance(url, str) or not url.startswith('http'):
        return 'no audio url', 404

    upstream_headers = dict(entry['headers'])
    range_header = request.headers.get('Range')
    if range_header:
        upstream_headers['Range'] = range_header

    try:
        up = requests.get(url, headers=upstream_headers, cookies=entry['cookies'],
                          stream=True, timeout=(10, 30), verify=False)
    except Exception as err:
        return f'upstream error: {err}', 502

    ext = (str(song.ext) or 'mp3').lstrip('.').lower()
    resp_headers = {
        'Content-Type': RESULT_EXT_TO_MIME.get(ext, 'application/octet-stream'),
        'Accept-Ranges': 'bytes',
        'Cache-Control': 'no-cache',
    }
    for h in ('Content-Length', 'Content-Range'):
        if h in up.headers:
            resp_headers[h] = up.headers[h]

    def generate():
        try:
            for chunk in up.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            up.close()

    return Response(stream_with_context(generate()), status=up.status_code,
                    headers=resp_headers)


@app.route('/api/cover/<token>')
def api_cover(token):
    '''Proxy cover art (some hosts block hotlinking / need referer).'''
    entry = REGISTRY.get(token)
    if not entry:
        return '', 404
    url = getattr(entry['song_info'], 'cover_url', None)
    if not isinstance(url, str) or not url.startswith('http'):
        return '', 404
    try:
        up = requests.get(url, headers={'User-Agent': entry['headers'].get('User-Agent', 'Mozilla/5.0')},
                          timeout=(10, 20), verify=False)
        return Response(up.content, status=up.status_code,
                        headers={'Content-Type': up.headers.get('Content-Type', 'image/jpeg'),
                                 'Cache-Control': 'public, max-age=86400'})
    except Exception:
        return '', 502


@app.route('/api/lyric/<token>')
def api_lyric(token):
    entry = REGISTRY.get(token)
    if not entry:
        return jsonify({'lyric': ''})
    return jsonify({'lyric': getattr(entry['song_info'], 'lyric', '') or ''})


@app.route('/api/download', methods=['POST'])
def api_download():
    data = request.get_json(force=True, silent=True) or {}
    token = data.get('token')
    entry = REGISTRY.get(token)
    if not entry:
        return jsonify({'error': '曲目已过期，请重新搜索'}), 404
    download_id = uuid.uuid4().hex[:16]
    _set_dl(download_id, status='starting', downloaded=0, total=0,
            name=str(entry['song_info'].song_name))
    threading.Thread(target=run_download, args=(download_id, token), daemon=True).start()
    return jsonify({'download_id': download_id})


@app.route('/api/download/<download_id>/progress')
def api_download_progress(download_id):
    @stream_with_context
    def generate():
        yield 'retry: 10000\n\n'
        while True:
            rec = _get_dl(download_id)
            if not rec:
                yield 'event: error\ndata: {"message":"unknown download"}\n\n'
                return
            yield f'event: progress\ndata: {json.dumps(rec, ensure_ascii=False)}\n\n'
            if rec.get('status') in ('done', 'error'):
                return
            time.sleep(0.3)

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/api/reveal-file/<download_id>', methods=['POST'])
def api_reveal_file(download_id):
    rec = _get_dl(download_id)
    path = rec.get('path') if rec and rec.get('status') == 'done' else None
    if not path or not os.path.isfile(path):
        return jsonify({'error': '下载文件不存在或尚未完成'}), 404
    try:
        path = os.path.abspath(path)
        if os.path.commonpath([DOWNLOAD_DIR, path]) != os.path.abspath(DOWNLOAD_DIR):
            return jsonify({'error': '无效的文件路径'}), 400
        if os.name == 'nt':
            import subprocess
            subprocess.Popen(['explorer.exe', f'/select,{path}'])
        elif sys.platform == 'darwin':
            import subprocess
            subprocess.Popen(['open', '-R', path])
        else:
            import subprocess
            subprocess.Popen(['xdg-open', os.path.dirname(path)])
        return jsonify({'ok': True})
    except Exception as err:
        return jsonify({'error': str(err)}), 500


@app.route('/api/file/<download_id>')
def api_file(download_id):
    rec = _get_dl(download_id)
    if not rec or rec.get('status') != 'done' or not rec.get('path'):
        return 'not ready', 404
    path = rec['path']
    return send_from_directory(os.path.dirname(path), os.path.basename(path), as_attachment=True)


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    print(f'\n  🎵  Music player running at  http://127.0.0.1:{port}\n')
    app.run(host='127.0.0.1', port=port, threaded=True, debug=False)

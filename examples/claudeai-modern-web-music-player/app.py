'''
Function:
    A modern web-based music search / download / player using MusicSquare-compatible providers.

    Searches Netease, QQ Music, Kuwo and JOOX through provider-specific adapters,
    resolves playback URLs, and streams normalized results to the browser.

Author:
    Provider APIs adapted from the public MusicSquare project.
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

from types import SimpleNamespace
from music_sources import search_source, resolve_source


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, 'static')
DOWNLOAD_DIR = os.path.join(HERE, 'downloads')
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

# Core provider set follows the four sources implemented by MusicSquare.
SUPPORTED_SOURCES = {
    'NeteaseMusicClient': {'label': '网易云音乐', 'short': 'Netease', 'default': True, 'group': 'cn'},
    'QQMusicClient': {'label': 'QQ音乐', 'short': 'QQ', 'default': True, 'group': 'cn'},
    'KuwoMusicClient': {'label': '酷我音乐', 'short': 'Kuwo', 'default': True, 'group': 'cn'},
    'JooxMusicClient': {'label': 'JOOX（辅助）', 'short': 'JOOX', 'default': False, 'group': 'global'},
}

SOURCE_ORDER = list(SUPPORTED_SOURCES.keys())

RESULT_EXT_TO_MIME = {
    'mp3': 'audio/mpeg', 'flac': 'audio/flac', 'wav': 'audio/wav',
    'm4a': 'audio/mp4', 'aac': 'audio/aac', 'ape': 'audio/x-ape', 'ogg': 'audio/ogg',
}


# ---------------------------------------------------------------------------
# provider-backed track registry
# ---------------------------------------------------------------------------
# in-memory registry: token -> resolved track (so play/download need no re-search)
# ---------------------------------------------------------------------------
class TrackRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self._tracks = {}

    def add(self, song_info, source):
        token = uuid.uuid4().hex[:16]
        headers = dict(getattr(song_info, 'default_download_headers', {}) or {})
        cookies = dict(getattr(song_info, 'default_download_cookies', {}) or {})
        with self._lock:
            self._tracks[token] = {
                'song_info': song_info,
                'source': source,
                'headers': headers,
                'cookies': cookies,
                'metadata_loaded': False,
                'details_lock': threading.Lock(),
            }
        return token

    def get(self, token):
        with self._lock:
            return self._tracks.get(token)


REGISTRY = TrackRegistry()


def _resolve_entry(entry):
    """Fetch provider details once, following MusicSquare's lazy-detail workflow."""
    song = entry['song_info']
    with entry.get('details_lock', threading.Lock()):
        if entry.get('metadata_loaded'):
            return getattr(song, 'download_url', '') or ''
        request_data = {
            'source': entry['source'],
            'keyword': getattr(song, 'search_keyword', ''),
            'source_index': getattr(song, 'source_index', 1),
            'song_id': getattr(song, 'song_id', ''),
            'download_url': getattr(song, 'download_url', '') or '',
            'ext': getattr(song, 'ext', 'mp3'),
            'album': getattr(song, 'album', ''),
            'cover_url': getattr(song, 'cover_url', ''),
            'lyric': getattr(song, 'lyric', ''),
            'lyric_url': getattr(song, 'lyric_url', ''),
            'bitrate': getattr(song, 'bitrate', ''),
            'duration': getattr(song, 'duration', ''),
            'file_size': getattr(song, 'file_size', ''),
            'song_name': getattr(song, 'song_name', ''),
            'singers': getattr(song, 'singers', ''),
        }
        resolved = resolve_source(request_data)
        for field in ('song_name', 'singers', 'album', 'ext', 'bitrate',
                      'file_size', 'duration', 'cover_url', 'lyric',
                      'lyric_url', 'download_url'):
            value = resolved.get(field)
            if value not in (None, ''):
                setattr(song, field, value)
        entry['headers'] = resolved.get('headers') or entry.get('headers') or {'User-Agent': 'Mozilla/5.0'}
        entry['cookies'] = {}
        entry['metadata_loaded'] = True

        # Use the real HTTP Content-Length when available; never estimate a file size.
        if not getattr(song, 'file_size', '') and getattr(song, 'download_url', ''):
            try:
                head = requests.head(song.download_url, headers=entry['headers'],
                                     allow_redirects=True, timeout=(4, 8), verify=False)
                length = int(head.headers.get('Content-Length') or 0)
                if length > 0:
                    song.file_size = (f'{length / 1048576:.1f} MB' if length >= 1048576
                                      else f'{length / 1024:.1f} KB')
            except Exception:
                pass
        return getattr(song, 'download_url', '') or ''


def _track_payload(song_info, token):
    def s(v):
        return '' if v is None else str(v)
    ext = s(getattr(song_info, 'ext', 'mp3')).lower().lstrip('.') or 'mp3'
    return {
        'token': token,
        'source': SUPPORTED_SOURCES.get(s(song_info.source), {}).get('short', s(song_info.source)),
        'source_label': SUPPORTED_SOURCES.get(s(song_info.source), {}).get('label', s(song_info.source)),
        'song_name': s(getattr(song_info, 'song_name', '')) or '未知曲目',
        'singers': s(getattr(song_info, 'singers', '')) or '未知艺人',
        'album': s(getattr(song_info, 'album', '')),
        'ext': ext,
        'bitrate': s(getattr(song_info, 'bitrate', '')),
        'file_size': s(getattr(song_info, 'file_size', '')),
        'duration': s(getattr(song_info, 'duration', '')),
        'cover_url': s(getattr(song_info, 'cover_url', '')),
        'has_lyric': bool(getattr(song_info, 'lyric', None)),
        'lossless': ext in {'flac', 'wav', 'ape', 'alac'},
    }


# ---------------------------------------------------------------------------
# streaming search: use provider-specific MusicSquare adapters
# ---------------------------------------------------------------------------
def search_stream(keyword, sources):
    '''Search the four providers used by MusicSquare and stream normalized results.'''
    out = queue.Queue()
    seen = set()
    seen_lock = threading.Lock()

    def emit(event, data):
        out.put(f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n')

    def run_source(source):
        label = SUPPORTED_SOURCES[source]['label']
        emit('source_start', {'source': source, 'label': label})
        try:
            results = search_source(source, keyword, limit=20)
            count = 0
            for item in results:
                key = (source, item.get('song_id') or item.get('song_name'), item.get('singers'))
                with seen_lock:
                    if key in seen:
                        continue
                    seen.add(key)
                song = SimpleNamespace(
                    source=source,
                    song_name=item.get('song_name') or '未知曲目',
                    singers=item.get('singers') or '未知艺人',
                    album=item.get('album') or '',
                    ext=item.get('ext') or 'mp3',
                    bitrate=item.get('bitrate') or '',
                    file_size=item.get('file_size') or '',
                    file_size_bytes=item.get('file_size_bytes') or 0,
                    duration=item.get('duration') or '',
                    cover_url=item.get('cover_url') or '',
                    lyric=item.get('lyric') or '',
                    lyric_url=item.get('lyric_url') or '',
                    download_url=item.get('download_url') or '',
                    default_download_headers=item.get('headers') or {'User-Agent': 'Mozilla/5.0'},
                    default_download_cookies={},
                    search_keyword=item.get('keyword') or keyword,
                    source_index=item.get('source_index') or 1,
                    song_id=item.get('song_id') or '',
                )
                token = REGISTRY.add(song, source)
                emit('result', _track_payload(song, token))
                count += 1
            emit('source_done', {
                'source': source, 'label': label, 'count': count,
                'raw_count': len(results), 'url_count': len(results),
                'timed_out': False, 'errors': [] if count else ['接口未返回可用歌曲或播放地址']
            })
        except Exception as err:
            emit('source_error', {'source': source, 'label': label,
                                  'message': f'{type(err).__name__}: {err}'})

    valid = [s for s in SOURCE_ORDER if s in sources]
    if not valid:
        yield 'event: done\ndata: {"count": 0}\n\n'
        return
    with ThreadPoolExecutor(max_workers=min(4, len(valid))) as pool:
        futures = [pool.submit(run_source, source) for source in valid]
        total = 0
        while True:
            try:
                msg = out.get(timeout=0.2)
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


# ---------------------------------------------------------------------------
# downloads: chunked, with live progress, using the provider-resolved URL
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
    try:
        url = _resolve_entry(entry)
    except Exception as err:
        _set_dl(download_id, status='error', message='获取播放地址失败：' + str(err))
        return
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
    try:
        url = _resolve_entry(entry)
    except Exception as err:
        return f'playback URL resolution failed: {err}', 502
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


@app.route('/api/details/<token>')
def api_details(token):
    """Resolve artwork, album, duration, quality and lyrics for the selected track."""
    entry = REGISTRY.get(token)
    if not entry:
        return jsonify({'error': '曲目已过期，请重新搜索'}), 404
    try:
        _resolve_entry(entry)
    except Exception as err:
        payload = _track_payload(entry['song_info'], token)
        payload['details_error'] = str(err)
        return jsonify(payload)
    return jsonify(_track_payload(entry['song_info'], token))


@app.route('/api/cover/<token>')
def api_cover(token):
    """Proxy cover art after lazy provider details have been loaded."""
    entry = REGISTRY.get(token)
    if not entry:
        return '', 404
    try:
        _resolve_entry(entry)
    except Exception:
        pass
    url = getattr(entry['song_info'], 'cover_url', None)
    if not isinstance(url, str) or not url.startswith('http'):
        return '', 404
    source = entry.get('source')
    referer = ('https://y.qq.com/' if source == 'QQMusicClient' else
               'https://www.kuwo.cn/' if source == 'KuwoMusicClient' else
               'https://music.163.com/' if source == 'NeteaseMusicClient' else
               'https://www.joox.com/')
    try:
        up = requests.get(url, headers={
            'User-Agent': entry['headers'].get('User-Agent', 'Mozilla/5.0'),
            'Referer': referer,
        }, timeout=(10, 20), verify=False)
        if not up.ok or not up.content:
            return '', 404
        return Response(up.content, headers={
            'Content-Type': up.headers.get('Content-Type', 'image/jpeg'),
            'Cache-Control': 'public, max-age=86400'})
    except Exception:
        return '', 502


@app.route('/api/lyric/<token>')
def api_lyric(token):
    entry = REGISTRY.get(token)
    if not entry:
        return jsonify({'lyric': ''})
    try:
        _resolve_entry(entry)
    except Exception:
        pass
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
    # Match the main-page "Open downloads folder" action exactly.
    # Do not select a single file; always open the shared downloads directory.
    try:
        os.makedirs(DOWNLOAD_DIR, exist_ok=True)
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

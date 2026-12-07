'use strict';

/* ------------------------------------------------------------------ */
/* state + refs                                                        */
/* ------------------------------------------------------------------ */
const $ = (s) => document.querySelector(s);
const audio = $('#audio');
const tracks = new Map();          // token -> payload
let queue = [];                    // ordered tokens (play order)
let currentToken = null;
let searchES = null;
let sources = [];

/* ------------------------------------------------------------------ */
/* open downloads folder                                                */
/* ------------------------------------------------------------------ */
$('#openDownloadsBtn').addEventListener('click', async () => {
  const btn = $('#openDownloadsBtn');
  btn.disabled = true;
  try {
    const res = await fetch('/api/open-downloads', { method: 'POST' }).then(r => r.json());
    if (!res.ok) throw new Error(res.error || '无法打开下载目录');
    toast('已打开下载目录');
  } catch (err) {
    toast('打开下载目录失败：' + (err.message || '请稍后重试'));
  } finally {
    btn.disabled = false;
  }
});

/* ------------------------------------------------------------------ */
/* sources / chips                                                     */
/* ------------------------------------------------------------------ */
async function loadSources() {
  sources = await fetch('/api/sources').then(r => r.json());
  const wrap = $('#chips');
  wrap.innerHTML = '';
  sources.forEach(src => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'chip' + (src.default ? ' on' : '');
    chip.dataset.id = src.id;
    chip.dataset.group = src.group || 'other';
    chip.innerHTML = `<span class="dot"></span>${src.label}`;
    chip.onclick = () => {
      chip.classList.toggle('on');
      if (!document.querySelectorAll('.chip.on').length) chip.classList.add('on');
    };
    wrap.appendChild(chip);
  });
}
function activeSources() {
  return [...document.querySelectorAll('.chip.on')].map(c => c.dataset.id);
}

document.querySelectorAll('[data-preset]').forEach(btn => {
  btn.addEventListener('click', () => {
    const preset = btn.dataset.preset;
    document.querySelectorAll('.chip').forEach(chip => {
      chip.classList.toggle('on', preset === 'all' || chip.dataset.group === preset);
    });
    document.querySelectorAll('[data-preset]').forEach(b => b.classList.toggle('active', b === btn));
  });
});


/* ------------------------------------------------------------------ */
/* search (real-time SSE stream)                                       */
/* ------------------------------------------------------------------ */
$('#searchForm').addEventListener('submit', (e) => { e.preventDefault(); runSearch(); });

function runSearch() {
  const q = $('#searchInput').value.trim();
  if (!q) return;
  if (searchES) { searchES.close(); searchES = null; }

  tracks.clear(); queue = [];
  $('#results').innerHTML = '';
  $('#placeholder').hidden = true;
  $('#resultsHead').hidden = false;
  $('#searchBtn').disabled = true;

  const srcs = activeSources();
  const pending = new Set(srcs);
  const diagnostics = [];
  let count = 0;
  let finished = false;
  setStatus(true, '搜索中…');

  const url = `/api/search?q=${encodeURIComponent(q)}&sources=${srcs.join(',')}`;
  const es = new EventSource(url);
  searchES = es;

  es.addEventListener('result', (ev) => {
    const t = JSON.parse(ev.data);
    tracks.set(t.token, t);
    queue.push(t.token);
    addRow(t);
    count++;
    setStatus(true, `已找到 ${count} 首…`);
  });
  es.addEventListener('source_start', () => {});
  es.addEventListener('source_done', (ev) => {
    const d = JSON.parse(ev.data);
    pending.delete(d.source);
    if (!d.count) {
      let line = (d.label || d.source) + '：搜索地址 ' + (d.url_count ?? '?') +
        '，原始结果 ' + (d.raw_count ?? '?');
      if (d.timed_out) line += '，等待超时';
      if (d.errors?.length) line += '；错误：' + d.errors.join('；');
      diagnostics.push(line);
    }
  });
  es.addEventListener('source_error', (ev) => {
    const d = JSON.parse(ev.data);
    pending.delete(d.source);
    diagnostics.push((d.label || d.source) + '：' + (d.message || '未知错误'));
  });
  es.addEventListener('done', () => {
    finished = true;
    es.close(); searchES = null;
    $('#searchBtn').disabled = false;
    if (count === 0) {
      $('#resultsHead').hidden = true;
      $('#placeholder').hidden = false;
      $('#placeholder').querySelector('h2').textContent = '没有找到结果';
      $('#placeholder').querySelector('p').textContent = diagnostics.length
        ? '搜索诊断：' + diagnostics.slice(0, 8).join(' | ')
        : '没有收到音乐源结果。请确认网络连接后重试。';
      setStatus(false, '');
    } else {
      setStatus(false, `共 ${count} 首`);
      // Preload the first result's metadata (MusicSquare resolves details
      // after search, rather than expecting every search API to return it).
      if (queue.length) loadTrackDetails(queue[0]);
    }
  });
  es.onerror = () => {
    if (finished) return;
    es.close(); searchES = null;
    $('#searchBtn').disabled = false;
    setStatus(false, count ? `共 ${count} 首` : '');
    if (count === 0) toast('搜索连接中断，请重试');
  };
}

function setStatus(busy, text) {
  const el = $('#searchStatus');
  el.innerHTML = (busy ? '<span class="spin"></span>' : '') + (text || '');
}

/* ------------------------------------------------------------------ */
/* result rows                                                         */
/* ------------------------------------------------------------------ */
function addRow(t) {
  const li = document.createElement('li');
  li.className = 'row';
  li.dataset.token = t.token;
  const cover = t.cover_url
    ? `<img src="/api/cover/${t.token}" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='grid'"><span class="ph" style="display:none">♪</span>`
    : `<span class="ph">♪</span>`;
  li.innerHTML = `
    <div class="r-cover">
      ${cover}
      <span class="eq"><i></i><i></i><i></i></span>
    </div>
    <div class="r-title">
      <div class="name">${esc(t.song_name)}</div>
      <div class="artist">${esc(t.singers)}</div>
    </div>
    <button class="r-album album-link" type="button" ${t.album ? '' : 'disabled'} title="查看专辑">${esc(t.album) || '—'}</button>
    <div class="r-dur">${esc(t.duration) || '—'}</div>
    <div class="r-size ${t.lossless ? 'lossless' : ''}">${esc(t.ext).toUpperCase() || '?'}${t.bitrate ? ' · ' + esc(t.bitrate) : ''}<small>${esc(t.file_size) || '—'}</small></div>
    <div class="r-src"><span class="tag">${esc(t.source)}</span></div>
    <div class="r-act">
      <button class="a-copy" title="复制歌曲信息">复制</button>
      <button class="a-play" title="播放">${ICON_PLAY}</button>
      <button class="a-dl" title="下载">${ICON_DL}</button>
    </div>`;
  li.querySelector('.a-copy').onclick = async (e) => {
    e.stopPropagation();
    const info = [t.song_name, t.singers, t.album, t.source, (t.ext || '').toUpperCase(), t.bitrate].filter(Boolean).join(' - ');
    try { await navigator.clipboard.writeText(info); toast('歌曲信息已复制'); }
    catch { toast('复制失败，请检查系统剪贴板权限'); }
  };
  li.querySelector('.album-link').onclick = (e) => { e.stopPropagation(); if (t.album) openAlbum(t); };
  li.querySelector('.r-cover').style.cursor = t.album ? 'pointer' : 'default';
  li.querySelector('.r-cover').title = t.album ? '打开专辑详情' : '';
  li.querySelector('.r-cover').onclick = () => { if (t.album) openAlbum(t); };
  li.querySelector('.a-play').onclick = (e) => { e.stopPropagation(); play(t.token); };
  li.querySelector('.a-dl').onclick = (e) => { e.stopPropagation(); startDownload(t.token, e.currentTarget); };
  li.ondblclick = () => play(t.token);
  $('#results').appendChild(li);
}

const ICON_PLAY = `<svg viewBox="0 0 24 24" width="16" height="16"><path d="M8 5v14l11-7z" fill="currentColor"/></svg>`;
const ICON_DL = `<svg viewBox="0 0 24 24" width="16" height="16"><path d="M12 3v10m0 0l-4-4m4 4l4-4M5 19h14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const esc = (s) => (s || '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/* ------------------------------------------------------------------ */
/* playback + Web Audio visualizer                                     */
/* ------------------------------------------------------------------ */
let audioCtx = null, analyser = null, srcNode = null, vizData = null, vizRAF = null;

function ensureAudioGraph() {
  if (audioCtx) return;
  const AC = window.AudioContext || window.webkitAudioContext;
  audioCtx = new AC();
  srcNode = audioCtx.createMediaElementSource(audio);
  analyser = audioCtx.createAnalyser();
  analyser.fftSize = 128;
  analyser.smoothingTimeConstant = 0.8;
  srcNode.connect(analyser);
  analyser.connect(audioCtx.destination);
  vizData = new Uint8Array(analyser.frequencyBinCount);
  drawViz();
}

async function play(token) {
  const t = tracks.get(token);
  if (!t) return;
  currentToken = token;
  ensureAudioGraph();
  if (audioCtx.state === 'suspended') audioCtx.resume();

  // Show basic track information immediately, then load provider details just
  // as MusicSquare does (QQ/Kuwo metadata is not complete in search responses).
  $('#player').dataset.empty = 'false';
  $('#npTitle').textContent = t.song_name;
  $('#npArtist').textContent = t.singers;
  document.querySelectorAll('.row.playing').forEach(r => r.classList.remove('playing'));
  const row = document.querySelector(`.row[data-token="${token}"]`);
  if (row) row.classList.add('playing');

  await loadTrackDetails(token);
  if (currentToken !== token) return;

  const cv = $('#npCover');
  cv.innerHTML = `<div class="np-cover-fallback">♪</div>`;
  if (t.cover_url) {
    const img = new Image();
    img.onload = () => { if (currentToken === token) { cv.innerHTML = ''; cv.appendChild(img); } };
    img.src = `/api/cover/${token}`;
  }

  audio.src = `/api/stream/${token}`;
  audio.play().catch(() => toast('无法播放该曲目'));
  loadLyrics(token);
}

async function loadTrackDetails(token) {
  const t = tracks.get(token);
  if (!t) return null;
  if (t.details_loaded) return t;
  if (t.details_loading) return t.details_loading;
  t.details_loading = (async () => {
    try {
      const response = await fetch(`/api/details/${token}`);
      if (response.ok) {
        const details = await response.json();
        Object.assign(t, details);
        t.details_loaded = !details.details_error;
        updateTrackMetadata(t);
        if (currentToken === token) {
          $('#npTitle').textContent = t.song_name || '';
          $('#npArtist').textContent = t.singers || '';
          const cv = $('#npCover');
          cv.innerHTML = `<div class="np-cover-fallback">♪</div>`;
          if (t.cover_url) {
            const img = new Image();
            img.onload = () => { if (currentToken === token) { cv.innerHTML = ''; cv.appendChild(img); } };
            img.src = `/api/cover/${token}`;
          }
        }
      }
    } catch (err) {
      console.warn('track details unavailable', err);
    } finally {
      t.details_loading = null;
    }
    return t;
  })();
  return t.details_loading;
}

function updateTrackMetadata(t) {
  const row = document.querySelector(`.row[data-token="${t.token}"]`);
  if (row) {
    const album = row.querySelector('.album-link');
    if (album) {
      album.textContent = t.album || '—';
      album.disabled = !t.album;
    }
    const duration = row.querySelector('.r-dur');
    if (duration) duration.textContent = t.duration || '—';
    const size = row.querySelector('.r-size');
    if (size) {
      size.classList.toggle('lossless', !!t.lossless);
      size.innerHTML = `${esc((t.ext || '').toUpperCase()) || '?'}${t.bitrate ? ' · ' + esc(t.bitrate) : ''}<small>${esc(t.file_size) || '—'}</small>`;
    }
    const cover = row.querySelector('.r-cover');
    if (cover && t.cover_url) {
      cover.innerHTML = `<img src="/api/cover/${t.token}" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='grid'"><span class="ph" style="display:none">♪</span><span class="eq"><i></i><i></i><i></i></span>`;
    }
  }
}

let playMode = 'list'; // list, shuffle, one

function updatePlayMode() {
  const labels = { list: '列表循环', shuffle: '随机播放', one: '单曲循环' };
  const btn = $('#modeBtn');
  btn.textContent = labels[playMode];
  btn.title = '播放模式：' + labels[playMode] + '（点击切换）';
  btn.classList.toggle('active', playMode !== 'list');
}

function step(dir) {
  if (!currentToken || !queue.length) return;
  const i = Math.max(0, queue.indexOf(currentToken));
  let nextIndex = i + dir;
  if (playMode === 'shuffle' && queue.length > 1) {
    const choices = queue.map((_, n) => n).filter(n => n !== i);
    nextIndex = choices[Math.floor(Math.random() * choices.length)];
  } else if (nextIndex < 0 || nextIndex >= queue.length) {
    if (playMode === 'list') nextIndex = (nextIndex + queue.length) % queue.length;
    else return;
  }
  play(queue[nextIndex]);
}

$('#modeBtn').onclick = () => {
  playMode = playMode === 'list' ? 'shuffle' : playMode === 'shuffle' ? 'one' : 'list';
  updatePlayMode();
  toast('播放模式：' + $('#modeBtn').textContent);
};
updatePlayMode();

$('#playBtn').onclick = () => {
  if (!currentToken) { if (queue.length) play(queue[0]); return; }
  if (audio.paused) { if (audioCtx?.state === 'suspended') audioCtx.resume(); audio.play(); }
  else audio.pause();
};
$('#prevBtn').onclick = () => step(-1);
$('#nextBtn').onclick = () => step(1);
audio.addEventListener('ended', () => { if (playMode === 'one' && currentToken) play(currentToken); else step(1); });
audio.addEventListener('play', () => syncPlayIcon(true));
audio.addEventListener('pause', () => syncPlayIcon(false));

function syncPlayIcon(playing) {
  $('.ic-play').style.display = playing ? 'none' : 'block';
  $('.ic-pause').style.display = playing ? 'block' : 'none';
}

/* time + seek */
audio.addEventListener('loadedmetadata', () => { $('#durTime').textContent = fmt(audio.duration); });
audio.addEventListener('timeupdate', () => {
  const d = audio.duration || 0, c = audio.currentTime || 0;
  $('#curTime').textContent = fmt(c);
  const p = d ? (c / d) * 100 : 0;
  $('#seekFill').style.width = p + '%';
  $('#seekKnob').style.left = p + '%';
  syncLyric(c);
});
function fmt(s) { if (!isFinite(s)) return '0:00'; s = Math.floor(s); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; }

audio.addEventListener('loadedmetadata', () => {
  const t = currentToken ? tracks.get(currentToken) : null;
  if (t && !t.duration && Number.isFinite(audio.duration) && audio.duration > 0) {
    t.duration = fmt(audio.duration);
    updateTrackMetadata(t);
  }
});

dragControl($('#seekTrack'), (ratio) => { if (audio.duration) audio.currentTime = ratio * audio.duration; });
const volFill = $('#volFill');
audio.volume = 0.75;
dragControl($('#volTrack'), (ratio) => { audio.volume = ratio; volFill.style.width = (ratio * 100) + '%'; });

function dragControl(track, onSet) {
  const handle = (e) => {
    const rect = track.getBoundingClientRect();
    const x = (e.touches ? e.touches[0].clientX : e.clientX) - rect.left;
    onSet(Math.min(1, Math.max(0, x / rect.width)));
  };
  let dragging = false;
  const down = (e) => { dragging = true; handle(e); e.preventDefault(); };
  track.addEventListener('mousedown', down);
  track.addEventListener('touchstart', down, { passive: false });
  window.addEventListener('mousemove', (e) => dragging && handle(e));
  window.addEventListener('touchmove', (e) => dragging && handle(e), { passive: false });
  window.addEventListener('mouseup', () => dragging = false);
  window.addEventListener('touchend', () => dragging = false);
}

/* visualizer */
function drawViz() {
  const canvas = $('#viz'), ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const W = canvas.width = 220 * dpr, H = canvas.height = 44 * dpr;
  const render = () => {
    vizRAF = requestAnimationFrame(render);
    ctx.clearRect(0, 0, W, H);
    const bars = 40;
    let data;
    if (analyser && !audio.paused) { analyser.getByteFrequencyData(vizData); data = vizData; }
    const grad = ctx.createLinearGradient(0, 0, W, 0);
    grad.addColorStop(0, '#FFB46B'); grad.addColorStop(1, '#FF6B9D');
    ctx.fillStyle = grad;
    const gap = 2 * dpr, bw = (W - gap * (bars - 1)) / bars;
    for (let i = 0; i < bars; i++) {
      let v;
      if (data) { v = (data[Math.floor(i * data.length / bars)] / 255); }
      else { v = 0.06 + 0.04 * Math.abs(Math.sin(Date.now() / 600 + i)); }
      const bh = Math.max(2 * dpr, v * H);
      const x = i * (bw + gap), y = (H - bh) / 2;
      const r = Math.min(bw / 2, 2 * dpr);
      roundRect(ctx, x, y, bw, bh, r); ctx.fill();
    }
  };
  render();
}
function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

/* ------------------------------------------------------------------ */
/* lyrics (synced LRC)                                                 */
/* ------------------------------------------------------------------ */
let lyricLines = [];   // {t, text}
let lyricActive = -1;

async function loadLyrics(token) {
  lyricLines = []; lyricActive = -1;
  const scroll = $('#lyricsScroll');
  scroll.innerHTML = '<div class="empty">加载歌词…</div>';
  try {
    const { lyric } = await fetch(`/api/lyric/${token}`).then(r => r.json());
    lyricLines = parseLRC(lyric);
    if (!lyricLines.length) { scroll.innerHTML = '<div class="empty">暂无歌词</div>'; return; }
    scroll.innerHTML = '';
    lyricLines.forEach((l, i) => {
      const d = document.createElement('div');
      d.className = 'lr'; d.dataset.i = i; d.textContent = l.text;
      d.onclick = () => { if (audio.duration) audio.currentTime = l.t; };
      scroll.appendChild(d);
    });
  } catch { scroll.innerHTML = '<div class="empty">暂无歌词</div>'; }
}
function parseLRC(text) {
  if (!text) return [];
  const out = [];
  for (const line of text.split('\n')) {
    const times = [...line.matchAll(/\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]/g)];
    const content = line.replace(/\[[^\]]*\]/g, '').trim();
    if (!content) continue;
    for (const m of times) {
      const t = (+m[1]) * 60 + (+m[2]) + (m[3] ? (+('0.' + m[3])) : 0);
      out.push({ t, text: content });
    }
  }
  return out.sort((a, b) => a.t - b.t);
}
function syncLyric(c) {
  if (!lyricLines.length) return;
  let idx = -1;
  for (let i = 0; i < lyricLines.length; i++) { if (lyricLines[i].t <= c + 0.2) idx = i; else break; }
  if (idx === lyricActive) return;
  lyricActive = idx;
  const scroll = $('#lyricsScroll');
  scroll.querySelectorAll('.lr.active').forEach(e => e.classList.remove('active'));
  const el = scroll.querySelector(`.lr[data-i="${idx}"]`);
  if (el) {
    el.classList.add('active');
    if ($('#lyricsPanel').classList.contains('open')) {
      const top = el.offsetTop - scroll.clientHeight / 2 + el.clientHeight / 2;
      scroll.scrollTo({ top, behavior: 'smooth' });
    }
  }
}
$('#lyricsToggle').onclick = () => {
  const p = $('#lyricsPanel');
  p.classList.toggle('open');
  $('#lyricsToggle').classList.toggle('on', p.classList.contains('open'));
  if (p.classList.contains('open')) $('#dlDrawer').classList.remove('open');
};
$('#lyricsClose').onclick = () => { $('#lyricsPanel').classList.remove('open'); $('#lyricsToggle').classList.remove('on'); };


/* ------------------------------------------------------------------ */
/* downloads                                                           */
/* ------------------------------------------------------------------ */
let dlCount = 0;
const fab = document.createElement('button');
fab.className = 'dl-fab'; fab.title = '下载列表';
fab.innerHTML = `${ICON_DL}<span class="badge">0</span>`;
fab.onclick = () => { $('#dlDrawer').classList.toggle('open'); $('#lyricsPanel').classList.remove('open'); };
document.body.appendChild(fab);
$('#dlClose').onclick = () => $('#dlDrawer').classList.remove('open');

async function startDownload(token, btn) {
  const t = tracks.get(token);
  if (!t) return;
  if (btn) btn.classList.add('busy');
  try {
    const res = await fetch('/api/download', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token })
    }).then(r => r.json());
    if (res.error) { toast(res.error); if (btn) btn.classList.remove('busy'); return; }
    const item = addDlItem(t);
    trackDownload(res.download_id, item, btn);
  } catch {
    toast('下载启动失败'); if (btn) btn.classList.remove('busy');
  }
}

function addDlItem(t) {
  const list = $('#dlList');
  const empty = list.querySelector('.dl-empty'); if (empty) empty.remove();
  const li = document.createElement('li');
  li.className = 'dl-item';
  li.innerHTML = `
    <div class="dl-name">${esc(t.song_name)} · ${esc(t.singers)}</div>
    <div class="dl-bar"><i></i></div>
    <div class="dl-stat"><span class="prog">准备中…</span><span class="s"></span></div>`;
  list.prepend(li);
  dlCount++; fab.classList.add('has'); fab.querySelector('.badge').textContent = dlCount;
  return li;
}

function trackDownload(id, item, btn) {
  const es = new EventSource(`/api/download/${id}/progress`);
  es.addEventListener('progress', (ev) => {
    const d = JSON.parse(ev.data);
    const bar = item.querySelector('.dl-bar i');
    const prog = item.querySelector('.prog');
    const s = item.querySelector('.s');
    if (d.status === 'error') {
      item.classList.add('error'); prog.textContent = '失败';
      s.textContent = (d.message || '').slice(0, 24);
      es.close(); if (btn) btn.classList.remove('busy'); return;
    }
    const total = d.total || 0, done = d.downloaded || 0;
    const pct = total ? Math.min(100, done / total * 100) : 0;
    bar.style.width = (total ? pct : 8) + '%';
    prog.textContent = mb(done) + (total ? ' / ' + mb(total) : '');
    if (d.status === 'downloading' && d.speed) s.textContent = mb(d.speed) + '/s';
    if (d.status === 'done') {
      item.classList.add('done');
      bar.style.width = '100%';
      prog.textContent = mb(d.total || done);
      s.textContent = '完成';
      const openBtn = document.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'dl-save';
      openBtn.textContent = '↗ 打开下载目录';
      openBtn.onclick = async () => {
        openBtn.disabled = true;
        try {
          const result = await fetch('/api/open-downloads', { method: 'POST' }).then(r => r.json());
          if (!result.ok) throw new Error(result.error || '无法打开下载文件夹');
          toast('已打开下载文件夹');
        } catch (err) {
          toast('打开下载文件夹失败：' + (err.message || '请稍后重试'));
        } finally {
          openBtn.disabled = false;
        }
      };
      item.appendChild(openBtn);
      es.close(); if (btn) btn.classList.remove('busy');
      toast('下载完成：' + (d.name || ''));
    }
  });
  es.onerror = () => { es.close(); if (btn) btn.classList.remove('busy'); };
}
function mb(b) { return (b / 1048576).toFixed(1) + 'MB'; }

/* ------------------------------------------------------------------ */
/* album detail: in-app related tracks + external platform searches    */
/* ------------------------------------------------------------------ */
let albumES = null;
function openAlbum(t) {
  const modal = $('#albumModal');
  modal.classList.add('open'); modal.setAttribute('aria-hidden', 'false');
  $('#albumDialogTitle').textContent = t.album || '专辑详情';
  $('#albumDialogArtist').textContent = t.singers || '';
  $('#albumTrackList').innerHTML = '';
  $('#albumTrackStatus').textContent = '正在搜索相关曲目…';
  const q = [t.album, t.singers].filter(Boolean).join(' ');
  const links = [
    ['网易云音乐', 'https://music.163.com/#/search/m/?s=' + encodeURIComponent(q) + '&type=10'],
    ['QQ音乐', 'https://y.qq.com/n/ryqq/search?w=' + encodeURIComponent(q)],
    ['酷狗音乐', 'https://www.kugou.com/yy/html/search.html#searchType=song&searchKey=' + encodeURIComponent(q)],
    ['酷我音乐', 'https://www.kuwo.cn/search/list?key=' + encodeURIComponent(q)],
    ['咪咕音乐', 'https://music.migu.cn/v3/search?keyword=' + encodeURIComponent(q)]
  ];
  $('#albumExternalLinks').innerHTML = '';
  links.forEach(([label, url]) => {
    const a = document.createElement('a'); a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer';
    a.className = 'album-platform-link'; a.textContent = label; $('#albumExternalLinks').appendChild(a);
  });
  if (albumES) albumES.close();
  const ids = activeSources();
  albumES = new EventSource('/api/search?q=' + encodeURIComponent(q) + '&sources=' + ids.join(','));
  let found = 0;
  albumES.addEventListener('result', ev => {
    const track = JSON.parse(ev.data);
    tracks.set(track.token, track);
    if (track.album && track.album.toLowerCase() !== (t.album || '').toLowerCase()) return;
    found++;
    const li = document.createElement('li'); li.className = 'album-track';
    const meta = document.createElement('div');
    meta.innerHTML = '<strong>' + esc(track.song_name) + '</strong><small>' + esc(track.singers) + ' · ' + esc(track.source) + ' · ' + esc((track.ext || '').toUpperCase()) + '</small>';
    const playBtn = document.createElement('button'); playBtn.textContent = '播放';
    playBtn.onclick = () => { albumES?.close(); modal.classList.remove('open'); play(track.token); };
    li.append(meta, playBtn); $('#albumTrackList').appendChild(li);
    $('#albumTrackStatus').textContent = found + ' 首匹配曲目';
  });
  albumES.addEventListener('done', () => {
    if (!found) $('#albumTrackStatus').textContent = '未找到明确匹配的专辑曲目，可使用上方平台搜索';
    albumES?.close(); albumES = null;
  });
  albumES.onerror = () => {
    albumES?.close(); albumES = null;
    if (!found) $('#albumTrackStatus').textContent = '搜索暂不可用，请尝试打开音乐平台';
  };
}
function closeAlbum() {
  $('#albumModal').classList.remove('open'); $('#albumModal').setAttribute('aria-hidden', 'true');
  if (albumES) { albumES.close(); albumES = null; }
}
$('#albumClose').onclick = closeAlbum;
$('#albumBackdrop').onclick = closeAlbum;
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeAlbum(); });

/* ------------------------------------------------------------------ */
/* misc                                                                */
/* ------------------------------------------------------------------ */
let toastTimer = null;
function toast(msg) {
  const el = $('#toast'); el.textContent = msg; el.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}
document.addEventListener('keydown', (e) => {
  if (e.target.tagName === 'INPUT') return;
  if (e.code === 'Space') { e.preventDefault(); $('#playBtn').click(); }
  if (e.code === 'ArrowRight' && e.altKey) step(1);
  if (e.code === 'ArrowLeft' && e.altKey) step(-1);
  if (e.code === 'KeyM') $('#modeBtn').click();
});

loadSources();

// The dashboard and streaming view share the API address configured in index.html.
(() => {
  const el = id => document.getElementById(id);
  const players = {};
  let visible = false, generation = 0, busy = false, sessionKey = null;
  let hlsLoad = null;

  function loadHls() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (!hlsLoad) {
      hlsLoad = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = 'https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js';
        script.onload = () => window.Hls ? resolve(window.Hls) : reject(new Error('Không tải được hls.js.'));
        script.onerror = () => reject(new Error('Không tải được hls.js.'));
        document.head.appendChild(script);
      }).catch(error => { hlsLoad = null; throw error; });
    }
    return hlsLoad;
  }

  function clearPlayers() {
    for (const mode of ['hw', 'sw']) {
      if (players[mode]) { players[mode].destroy(); delete players[mode]; }
      const video = el('stream-' + mode);
      video.pause();
      video.removeAttribute('src');
      video.load();
      el('stream-' + mode + '-info').textContent = 'Chưa phát';
    }
    sessionKey = null;
  }

  async function attach(mode, url, key) {
    const video = el('stream-' + mode), info = el('stream-' + mode + '-info');
    if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = url;
      video.play().catch(() => {});
      info.textContent = 'HLS';
      return;
    }
    try {
      const Hls = await loadHls();
      if (!visible || sessionKey !== key) return;
      if (!Hls.isSupported()) throw new Error('Trình duyệt chưa hỗ trợ HLS.');
      const player = players[mode] = new Hls();
      player.loadSource(url);
      player.attachMedia(video);
      player.on(Hls.Events.MANIFEST_PARSED, () => video.play().catch(() => {}));
      player.on(Hls.Events.ERROR, (_, data) => {
        if (data.fatal) info.textContent = 'Lỗi phát HLS · ' + data.details;
      });
      info.textContent = 'HLS';
    } catch (error) {
      if (sessionKey === key) info.textContent = error.message;
    }
  }

  async function request(path, body) {
    const res = await fetch(API.replace(/\/+$/, '') + '/api/streams/' + path, {
      method: path === 'status' ? 'GET' : 'POST',
      headers: body ? {'Content-Type': 'application/json'} : {},
      body: body ? JSON.stringify(body) : undefined
    });
    const data = await res.json();
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : res.statusText);
    return data;
  }

  function render(state) {
    el('stream-start').disabled = state.running;
    el('stream-stop').disabled = !state.running;
    el('stream-mode').disabled = state.running;
    if (state.running && state.mode) el('stream-mode').value = state.mode;
    el('stream-message').textContent = state.error || (state.ready ? 'Đang streaming'
      : state.running ? 'Đang chờ FFmpeg tạo HLS…' : 'Luồng đã dừng.');
    const stats = state.stats || {};
    el('stream-stats').textContent = state.running
      ? 'Đầu ra đầu tiên · FPS ' + (stats.fps || '–') + ' · Frame ' + (stats.frame || '–')
        + ' · Speed ' + (stats.speed || '–') : '';
    const key = API + ':' + state.session_id;
    if (!state.running && sessionKey) clearPlayers();
    if (state.ready && sessionKey !== key) {
      clearPlayers();
      sessionKey = key;
      for (const mode of ['hw', 'sw']) {
        const url = (state.playlists || {})[mode];
        if (url) attach(mode, API.replace(/\/+$/, '') + url, key);
        else el('stream-' + mode + '-info').textContent = 'Không chạy';
      }
    }
    for (const mode of ['hw', 'sw']) {
      el('stream-' + mode + '-card').hidden = state.running && state.mode !== 'both' && state.mode !== mode;
    }
  }

  async function poll(version) {
    if (!visible || version !== generation) return;
    if (!busy) {
      try {
        const state = await request('status');
        if (visible && version === generation && !busy) render(state);
      } catch (error) {
        if (visible && version === generation) el('stream-message').textContent = 'Lỗi API · ' + error.message;
      }
    }
    if (visible && version === generation) setTimeout(() => poll(version), 1500);
  }

  async function control(action) {
    if (busy) return;
    busy = true;
    el('stream-start').disabled = el('stream-stop').disabled = true;
    try {
      const state = await request(action, action === 'start' ? {mode: el('stream-mode').value} : undefined);
      if (visible) render(state);
    } catch (error) {
      el('stream-message').textContent = error.message;
    } finally {
      busy = false;
    }
  }
  el('stream-start').onclick = () => control('start');
  el('stream-stop').onclick = () => control('stop');

  function navigate() {
    const streaming = location.hash === '#stream';
    el('dashboard-view').hidden = streaming;
    el('stream-view').hidden = !streaming;
    for (const [id, active] of [['nav-dashboard', !streaming], ['nav-stream', streaming]]) {
      if (active) el(id).setAttribute('aria-current', 'page');
      else el(id).removeAttribute('aria-current');
    }
    if (visible === streaming) return;
    visible = streaming;
    generation++;
    if (visible) poll(generation);
    else clearPlayers();
  }
  window.addEventListener('hashchange', navigate);
  navigate();
})();

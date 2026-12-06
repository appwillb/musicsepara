// StagePrompter Web Bridge API (Reconstruction of Electron Preload)
(function() {
  'use strict';

  // If running inside Electron desktop (preload.js provides native window.api), do NOT run web bridge!
  if (window.api && typeof window.api.readRepertorio === 'function') {
    console.log('[StagePrompter] Native Electron desktop API detected. Skipping Web Bridge.');
    return;
  }

  console.log('[StagePrompter] Initializing Web Bridge API...');

  const syncChannel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('stageprompter_sync') : null;
  let presentationWindow = null;
  let activeAudioFile = null;
  let activeAudioUrl = null;
  let activeAudioDuration = 0;
  let exportProgressCallback = null;
  let transcribeProgressCallback = null;
  let presentationUpdateCallback = null;
  let presentationClosedCallback = null;
  let presentationKeyCallback = null;
  let stopwatchBoxCallback = null;
  const entitlementsCallbacks = [];

  // Stage Cast (Remote TV WebSocket Sync)
  let tvCastSocket = null;
  let tvCastRoomCode = null;
  let tvCastConnected = false;
  let tvCastTvCount = 0;
  let tvCastPingTimer = null;
  let tvCastReconnectTimer = null;
  let lastBroadcastState = null;
  const tvStatusCallbacks = [];

  function emitTvStatus() {
    const status = {
      code: tvCastRoomCode,
      connected: tvCastConnected,
      tvCount: tvCastTvCount,
      tvUrl: tvCastRoomCode ? `${window.location.origin}/tv?code=${encodeURIComponent(tvCastRoomCode)}` : '',
      pairUrl: tvCastRoomCode ? `${window.location.origin}/app?tv=${encodeURIComponent(tvCastRoomCode)}` : ''
    };
    for (const cb of tvStatusCallbacks) {
      try { cb(status); } catch (e) {}
    }
    try {
      window.dispatchEvent(new CustomEvent('tunemusic:tv-status', { detail: status }));
    } catch (e) {}
  }

  function disconnectTvRoomInternal(clearStorage) {
    if (tvCastReconnectTimer) { clearTimeout(tvCastReconnectTimer); tvCastReconnectTimer = null; }
    if (tvCastPingTimer) { clearInterval(tvCastPingTimer); tvCastPingTimer = null; }
    if (tvCastSocket) {
      try { tvCastSocket.onclose = null; tvCastSocket.close(); } catch (e) {}
      tvCastSocket = null;
    }
    tvCastConnected = false;
    tvCastTvCount = 0;
    if (clearStorage) {
      tvCastRoomCode = null;
      try { sessionStorage.removeItem('tunemusic_paired_tv_code'); } catch (e) {}
    }
    emitTvStatus();
  }

  function connectTvRoomInternal(rawCode) {
    const clean = String(rawCode || '').replace(/[^A-Za-z0-9]/g, '').toUpperCase().slice(0, 8);
    if (clean.length < 4) return { ok: false, error: 'Código inválido (mínimo 4 caracteres).' };

    disconnectTvRoomInternal(false);
    tvCastRoomCode = clean;
    try { sessionStorage.setItem('tunemusic_paired_tv_code', clean); } catch (e) {}

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${proto}//${window.location.host}/ws/stage/${encodeURIComponent(clean)}?role=controller`;

    try {
      tvCastSocket = new WebSocket(wsUrl);
    } catch (e) {
      emitTvStatus();
      return { ok: false, error: 'Não foi possível abrir conexão WebSocket.' };
    }

    tvCastSocket.onopen = () => {
      tvCastConnected = true;
      emitTvStatus();
      // Immediately push last known state to any watching TV
      if (lastBroadcastState) {
        try { tvCastSocket.send(JSON.stringify({ type: 'update', state: lastBroadcastState })); } catch (e) {}
      }
      tvCastPingTimer = setInterval(() => {
        if (tvCastSocket && tvCastSocket.readyState === WebSocket.OPEN) {
          try { tvCastSocket.send(JSON.stringify({ type: 'ping' })); } catch (e) {}
        }
      }, 20000);
    };

    tvCastSocket.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (!msg) return;
        if (msg.type === 'room_status') {
          tvCastTvCount = msg.tv_count || 0;
          emitTvStatus();
          // Whenever a TV joins, re-send current presentation state so it renders instantly
          if (tvCastTvCount > 0 && lastBroadcastState && tvCastSocket && tvCastSocket.readyState === WebSocket.OPEN) {
            try { tvCastSocket.send(JSON.stringify({ type: 'update', state: lastBroadcastState })); } catch (e) {}
          }
        } else if (msg.type === 'key' && presentationKeyCallback) {
          presentationKeyCallback(msg.key);
        } else if (msg.type === 'stopwatchBox' && stopwatchBoxCallback) {
          stopwatchBoxCallback(msg.box);
        }
      } catch (e) {}
    };

    tvCastSocket.onclose = () => {
      tvCastConnected = false;
      if (tvCastPingTimer) { clearInterval(tvCastPingTimer); tvCastPingTimer = null; }
      emitTvStatus();
      if (tvCastRoomCode) {
        tvCastReconnectTimer = setTimeout(() => {
          if (tvCastRoomCode) connectTvRoomInternal(tvCastRoomCode);
        }, 2500);
      }
    };

    tvCastSocket.onerror = () => {
      try { tvCastSocket.close(); } catch (e) {}
    };

    emitTvStatus();
    return { ok: true, code: clean };
  }

  async function notifyEntitlements(forcedEnt) {
    try {
      const ent = forcedEnt || (window.api && typeof window.api.getEntitlements === 'function' ? await window.api.getEntitlements() : null);
      if (ent) {
        for (const cb of entitlementsCallbacks) {
          try { cb(ent); } catch (e) {}
        }
      }
    } catch(e) {}
  }

  // Listen to cross-window sync messages
  if (syncChannel) {
    syncChannel.onmessage = (event) => {
      const data = event.data;
      if (!data) return;
      if (data.type === 'key' && presentationKeyCallback) {
        presentationKeyCallback(data.key);
      } else if (data.type === 'update' && presentationUpdateCallback) {
        presentationUpdateCallback(data.state);
      } else if (data.type === 'stopwatchBox' && stopwatchBoxCallback) {
        stopwatchBoxCallback(data.box);
      }
    };
  }

  // File picker helper
  function pickFile(accept) {
    return new Promise((resolve) => {
      const input = document.createElement('input');
      input.type = 'file';
      input.accept = accept || '*/*';
      input.style.display = 'none';
      document.body.appendChild(input);
      input.onchange = (e) => {
        const file = e.target.files && e.target.files[0];
        document.body.removeChild(input);
        resolve(file || null);
      };
      input.click();
    });
  }

  // Trigger JSON download
  function downloadJson(filename, data) {
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // Web Device Fingerprint / Persistent Web HWID (per browser)
  function getOrCreateWebHwid() {
    let hwid = localStorage.getItem('tunemusic_web_hwid');
    if (!hwid) {
      let part = '';
      try {
        const arr = new Uint8Array(8);
        (window.crypto || window.msCrypto).getRandomValues(arr);
        part = Array.from(arr).map(b => b.toString(16).padStart(2, '0')).join('').toUpperCase();
      } catch(e) {
        part = Math.random().toString(36).substring(2, 10).toUpperCase() + Math.random().toString(36).substring(2, 10).toUpperCase();
      }
      hwid = 'TUNE-WEB-' + part.slice(0, 4) + '-' + part.slice(4, 8) + '-' + part.slice(8, 12);
      localStorage.setItem('tunemusic_web_hwid', hwid);
    }
    return hwid;
  }

  function getAccountToken() {
    return (localStorage.getItem('tunemusic_account_token') || '').trim();
  }

  function detectDeviceType() {
    const ua = navigator.userAgent || '';
    const isMob = /Android|iPhone|iPad|iPod|Mobile/i.test(ua) || (window.innerWidth <= 900 && 'ontouchstart' in window);
    return isMob ? 'mobile' : 'desktop';
  }

  function detectDeviceName() {
    const ua = navigator.userAgent || '';
    if (/iPhone/i.test(ua)) return 'iPhone';
    if (/iPad/i.test(ua)) return 'iPad';
    if (/Android/i.test(ua)) return 'Celular Android';
    if (/Windows/i.test(ua)) return 'Windows PC';
    if (/Macintosh/i.test(ua)) return 'Mac';
    return detectDeviceType() === 'mobile' ? 'Celular' : 'Computador';
  }

  function getAuthHeaders(extra) {
    const hwid = getOrCreateWebHwid();
    const accToken = getAccountToken();
    let key = '';
    try {
      const raw = (localStorage.getItem('tunemusic_web_license') || '').trim();
      if (raw.startsWith('{')) {
        key = (JSON.parse(raw).key || '').trim();
      } else {
        key = raw;
      }
    } catch (e) {}
    const h = {
      'X-TuneMusic-Client': hwid,
      'X-License-Hwid': hwid
    };
    if (accToken) h['X-Account-Token'] = accToken;
    if (key) h['X-License-Key'] = key;
    return Object.assign(h, extra || {});
  }

  window.api = {
    // 1. REPERTOIRE (Cloud-Synced by Artist Account + Local-First Offline Fallback)
    readRepertorio: async () => {
      const STORAGE_KEY = 'tunemusic_repertoire_v1';
      const accToken = getAccountToken();

      // If logged into an Artist Account, pull latest cloud repertoire first (PC <-> Mobile sync!)
      if (accToken) {
        try {
          const res = await fetch(`/api/stageprompter/repertoire?_t=${Date.now()}`, {
            cache: 'no-store',
            headers: getAuthHeaders()
          });
          if (res.ok) {
            const cloud = await res.json();
            if (cloud && Array.isArray(cloud.shows)) {
              try { localStorage.setItem(STORAGE_KEY, JSON.stringify(cloud)); } catch (e) {}
              return cloud;
            }
          }
        } catch (e) {}
      }

      try {
        const localRaw = localStorage.getItem(STORAGE_KEY);
        if (localRaw) {
          const parsed = JSON.parse(localRaw);
          if (parsed && Array.isArray(parsed.shows)) {
            return parsed;
          }
        }
      } catch (e) {}

      try {
        const hwid = getOrCreateWebHwid();
        const res = await fetch(`/api/stageprompter/repertoire?client=${encodeURIComponent(hwid)}&_t=${Date.now()}`, {
          cache: 'no-store',
          headers: getAuthHeaders()
        });
        const data = await res.json();
        if (data && Array.isArray(data.shows)) {
          try { localStorage.setItem(STORAGE_KEY, JSON.stringify(data)); } catch (e) {}
          return data;
        }
        return { shows: [], activeShowId: null };
      } catch (err) {
        console.error('Erro ao ler repertório:', err);
        return { shows: [], activeShowId: null };
      }
    },

    writeRepertorio: async (data) => {
      const STORAGE_KEY = 'tunemusic_repertoire_v1';
      let payload = data;

      // Guard against partial/single-show objects overwriting the full shows container
      if (!payload || !Array.isArray(payload.shows)) {
        try {
          const existingRaw = localStorage.getItem(STORAGE_KEY);
          const existing = existingRaw ? JSON.parse(existingRaw) : { shows: [], activeShowId: null };
          if (existing && Array.isArray(existing.shows) && payload && payload.id) {
            const idx = existing.shows.findIndex(s => s && s.id === payload.id);
            if (idx >= 0) existing.shows[idx] = payload;
            else existing.shows.push(payload);
            payload = existing;
          } else if (existing && Array.isArray(existing.shows)) {
            payload = existing;
          } else {
            return { ok: false, error: 'Formato de repertório inválido.' };
          }
        } catch (e) {
          return { ok: false };
        }
      }

      // 1. Save immediately in localStorage (instant, survives refresh/redeploy)
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
      } catch (e) {
        console.error('Erro ao gravar repertório local:', e);
      }

      // 2. Sync to server per-client (non-blocking failure)
      try {
        const res = await fetch('/api/stageprompter/repertoire', {
          method: 'POST',
          cache: 'no-store',
          headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify(payload)
        });
        return await res.json();
      } catch (err) {
        console.warn('Repertório salvo localmente (offline/servidor indisponível):', err);
        return { ok: true, localOnly: true };
      }
    },

    // 2. CREDITS / MESSAGES (Local-First + Per-Client Server Backup)
    readCredits: async () => {
      const STORAGE_KEY = 'tunemusic_credits_v1';
      try {
        const localRaw = localStorage.getItem(STORAGE_KEY);
        if (localRaw) {
          const parsed = JSON.parse(localRaw);
          if (parsed && typeof parsed === 'object') {
            return parsed;
          }
        }
      } catch (e) {}

      try {
        const hwid = getOrCreateWebHwid();
        const res = await fetch(`/api/stageprompter/credits?client=${encodeURIComponent(hwid)}&_t=${Date.now()}`, {
          cache: 'no-store',
          headers: { 'X-TuneMusic-Client': hwid }
        });
        const data = await res.json();
        if (data && typeof data === 'object') {
          try { localStorage.setItem(STORAGE_KEY, JSON.stringify(data)); } catch (e) {}
          return data;
        }
        return { agradecimentos: [], participacoes: [], avisos: [], tituloAvisos: 'Avisos' };
      } catch (err) {
        console.error('Erro ao ler créditos:', err);
        return { agradecimentos: [], participacoes: [], avisos: [], tituloAvisos: 'Avisos' };
      }
    },

    writeCredits: async (data) => {
      const STORAGE_KEY = 'tunemusic_credits_v1';
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
      } catch (e) {}

      try {
        const res = await fetch('/api/stageprompter/credits', {
          method: 'POST',
          cache: 'no-store',
          headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify(data)
        });
        return await res.json();
      } catch (err) {
        console.warn('Créditos salvos localmente:', err);
        return { ok: true, localOnly: true };
      }
    },

    // 3. SAVED SONGS
    getSavedSongs: async () => {
      try {
        const res = await fetch('/api/stageprompter/songs');
        return await res.json();
      } catch (err) {
        return [];
      }
    },

    getLyricsCacheKeys: async () => {
      try {
        const res = await fetch('/api/stageprompter/songs/keys');
        return await res.json();
      } catch (err) {
        return [];
      }
    },

    saveLyricsManual: async (track, artist, blocks) => {
      try {
        const res = await fetch('/api/stageprompter/songs', {
          method: 'POST',
          headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ track, artist, blocks, source: 'manual' })
        });
        return await res.json();
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    deleteSavedSong: async (track, artist) => {
      try {
        const res = await fetch('/api/stageprompter/songs', {
          method: 'DELETE',
          headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ track, artist })
        });
        return await res.json();
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    // 4. SEARCH & LYRICS
    searchSongsFallback: async (term) => {
      try {
        const res = await fetch(`/api/stageprompter/search?q=${encodeURIComponent(term)}`);
        return await res.json();
      } catch (err) {
        return { ok: false, results: [] };
      }
    },

    searchLyricsOptions: async (track, artist) => {
      try {
        const res = await fetch(`/api/stageprompter/search?q=${encodeURIComponent(track + ' ' + (artist || ''))}`);
        return await res.json();
      } catch (err) {
        return { ok: false, results: [] };
      }
    },

    fetchLyrics: async (track, artist, source) => {
      try {
        const res = await fetch('/api/stageprompter/fetch-lyrics', {
          method: 'POST',
          headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ track, artist, source })
        });
        const data = await res.json();
        if (data && data.blocks && Array.isArray(data.blocks)) {
          data.blocks = data.blocks.map(b => Array.isArray(b) ? b.join('\n') : String(b));
        }
        return data;
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    fetchLyricsUrl: async (url) => {
      try {
        const res = await fetch('/api/stageprompter/fetch-lyrics', {
          method: 'POST',
          headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ url })
        });
        const data = await res.json();
        if (data && data.blocks && Array.isArray(data.blocks)) {
          data.blocks = data.blocks.map(b => Array.isArray(b) ? b.join('\n') : String(b));
        }
        return data;
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    // 5. BACKUP
    exportBackup: async (data) => {
      try {
        if (!data) {
          const res = await fetch('/api/stageprompter/backup');
          data = await res.json();
        }
        downloadJson(`tunemusic-backup-${new Date().toISOString().slice(0, 10)}.json`, data);
        return { ok: true };
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    importBackup: async () => {
      const file = await pickFile('.json');
      if (!file) return { ok: false };
      try {
        const formData = new FormData();
        formData.append('file', file);
        const res = await fetch('/api/stageprompter/backup', {
          method: 'POST',
          body: formData
        });
        return await res.json();
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    // 6. SEARCH PREFERENCES
    getBuscaPreferencia: async () => {
      return localStorage.getItem('busca_preferencia') || 'nacional';
    },

    setBuscaPreferencia: async (pref) => {
      localStorage.setItem('busca_preferencia', pref);
      return { ok: true, preferencia: pref };
    },

    getVagalumeKey: async () => {
      return localStorage.getItem('vagalume_key') || '';
    },

    setVagalumeKey: async (key) => {
      localStorage.setItem('vagalume_key', key);
      return { ok: true };
    },

    // 7. PRESENTATION (SEGUNDA TELA / MONITOR HDMI / CHROMECAST)
    startPresentation: async () => {
      try {
        if (presentationWindow && !presentationWindow.closed) {
          presentationWindow.focus();
          return { ok: true };
        }
        let left = (screen.width - 1280) / 2;
        let top = (screen.height - 720) / 2;
        let width = 1280;
        let height = 720;

        // Auto-detect 2nd HDMI Monitor via Multi-Screen Window Placement API (Chrome/Edge)
        try {
          if (typeof window.getScreenDetails === 'function') {
            const details = await window.getScreenDetails();
            const ext = details.screens.find(s => !s.isPrimary) || details.screens.find(s => s !== details.currentScreen);
            if (ext) {
              left = ext.availLeft;
              top = ext.availTop;
              width = ext.availWidth;
              height = ext.availHeight;
            }
          }
        } catch (e) {}

        presentationWindow = window.open(
          '/stageprompter/presentation',
          'StagePrompterPresentationWindow',
          `width=${width},height=${height},left=${left},top=${top},menubar=no,toolbar=no,location=no,status=no`
        );
        if (presentationWindow) {
          presentationWindow.focus();
          // Immediately push latest state once popup loads
          setTimeout(() => {
            if (lastBroadcastState && presentationWindow && !presentationWindow.closed) {
              try { presentationWindow.postMessage({ __spPreviewState: lastBroadcastState }, '*'); } catch (e) {}
            }
          }, 700);
          const checkClosed = setInterval(() => {
            if (presentationWindow.closed) {
              clearInterval(checkClosed);
              presentationWindow = null;
              if (presentationClosedCallback) presentationClosedCallback();
            }
          }, 1000);
          return { ok: true };
        }
        return { ok: false, error: 'Popup bloqueado pelo navegador. Permita popups para abrir no 2º monitor.' };
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    startNativeCast: async () => {
      if (typeof window.PresentationRequest === 'undefined') {
        return { ok: false, error: 'Seu navegador não suporta transmissão direta (use Chrome no Android/PC ou o Modo Espelhamento Limpo).' };
      }
      try {
        const req = new window.PresentationRequest([window.location.origin + '/stageprompter/presentation']);
        const conn = await req.start();
        window.__tmCastConnection = conn;
        if (lastBroadcastState) {
          try { conn.send(JSON.stringify({ type: 'update', state: lastBroadcastState })); } catch (e) {}
        }
        conn.onclose = () => { window.__tmCastConnection = null; };
        return { ok: true };
      } catch (err) {
        return { ok: false, error: err && err.name === 'AbortError' ? 'Transmissão cancelada.' : (err.message || 'Nenhuma tela Cast encontrada na rede.') };
      }
    },

    updatePresentation: (state) => {
      // Attach custom per-song colors so TV / Telão renders colored song titles too
      let enrichedState = state;
      try {
        const scRaw = localStorage.getItem('tunemusic_song_colors_v1');
        if (scRaw && state && typeof state === 'object') {
          enrichedState = Object.assign({}, state, { __songColors: JSON.parse(scRaw) });
        }
      } catch (e) {}

      // 1. Update Preview iframe if present
      const previewFrame = document.getElementById('telaoPreviewFrame');
      if (previewFrame && previewFrame.contentWindow) {
        try {
          previewFrame.contentWindow.postMessage({ __spPreviewState: enrichedState }, '*');
        } catch (e) {}
      }
      const opFrame = document.getElementById('msgOperatorFrame');
      if (opFrame && opFrame.contentWindow) {
        try {
          opFrame.contentWindow.postMessage({ __spPreviewState: enrichedState }, '*');
        } catch (e) {}
      }

      // 2. Update external presentation window if open
      if (presentationWindow && !presentationWindow.closed) {
        try {
          presentationWindow.postMessage({ __spPreviewState: enrichedState }, '*');
        } catch (e) {}
      }

      // 3. BroadcastChannel cross-tab
      if (syncChannel) {
        try {
          syncChannel.postMessage({ type: 'update', state: enrichedState });
        } catch (e) {}
      }

      // 4. LocalStorage fallback
      try {
        localStorage.setItem('__sp_presentation_state', JSON.stringify(enrichedState));
      } catch (e) {}

      // 5. Remote TV Stage Cast (WebSocket)
      lastBroadcastState = enrichedState;
      try {
        window.dispatchEvent(new CustomEvent('tunemusic:presentation-state', { detail: enrichedState }));
      } catch (e) {}
      if (tvCastSocket && tvCastSocket.readyState === WebSocket.OPEN) {
        try {
          tvCastSocket.send(JSON.stringify({ type: 'update', state: enrichedState }));
        } catch (e) {}
      }
    },

    // 7.5 STAGE CAST (MOBILE -> SMART TV PAIRING)
    createTvRoom: async (preferredCode) => {
      try {
        const res = await fetch('/api/tv/create-room', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ code: preferredCode || '' })
        });
        const data = await res.json();
        if (data && data.code) {
          connectTvRoomInternal(data.code);
          return { ok: true, ...data };
        }
        return { ok: false, error: 'Falha ao criar sala de TV.' };
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    connectTvRoom: (code) => connectTvRoomInternal(code),

    disconnectTvRoom: () => {
      disconnectTvRoomInternal(true);
      return { ok: true };
    },

    getTvStatus: () => ({
      code: tvCastRoomCode,
      connected: tvCastConnected,
      tvCount: tvCastTvCount,
      tvUrl: tvCastRoomCode ? `${window.location.origin}/tv?code=${encodeURIComponent(tvCastRoomCode)}` : '',
      pairUrl: tvCastRoomCode ? `${window.location.origin}/app?tv=${encodeURIComponent(tvCastRoomCode)}` : ''
    }),

    onTvStatusChange: (cb) => {
      if (typeof cb === 'function') {
        tvStatusCallbacks.push(cb);
        try { cb(window.api.getTvStatus()); } catch (e) {}
      }
    },

    onPresentationUpdate: (callback) => {
      presentationUpdateCallback = callback;
    },

    onPresentationClosed: (callback) => {
      presentationClosedCallback = callback;
    },

    sendPresentationKey: (key) => {
      if (syncChannel) {
        syncChannel.postMessage({ type: 'key', key: key });
      }
    },

    onPresentationKey: (callback) => {
      presentationKeyCallback = callback;
    },

    sendStopwatchBox: (box) => {
      if (syncChannel) {
        syncChannel.postMessage({ type: 'stopwatchBox', box: box });
      }
    },

    onStopwatchBox: (callback) => {
      stopwatchBoxCallback = callback;
    },

    toggleFullscreen: () => {
      if (!document.fullscreenElement) {
        document.documentElement.requestFullscreen().catch(() => {});
      } else {
        document.exitFullscreen().catch(() => {});
      }
    },

    // 8. AUDIO & RHYTHM MARKER
    chooseAudioFile: async () => {
      const file = await pickFile('.mp3,.wav,.m4a,.flac,.ogg,.aac,.webm');
      if (!file) return null;
      activeAudioFile = file;
      activeAudioUrl = URL.createObjectURL(file);
      return { path: activeAudioUrl, name: file.name, size: file.size };
    },

    useAudioFile: async (filePath) => {
      if (activeAudioFile) {
        return { name: activeAudioFile.name, size: activeAudioFile.size, path: activeAudioUrl };
      }
      return { name: filePath, size: 0, path: filePath };
    },

    prepareAudioProxy: async () => {
      if (activeAudioUrl) {
        return { ok: true, path: activeAudioUrl, url: activeAudioUrl };
      }
      return { ok: false, error: 'Nenhum áudio selecionado' };
    },

    getAudioPeaks: async () => {
      if (!activeAudioFile) {
        return { ok: false, error: 'Nenhum áudio carregado' };
      }
      try {
        // Fast in-browser decoding via Web Audio API
        const arrayBuffer = await activeAudioFile.arrayBuffer();
        const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        const audioBuffer = await audioCtx.decodeAudioData(arrayBuffer);
        activeAudioDuration = audioBuffer.duration;

        const channelData = audioBuffer.getChannelData(0);
        const totalSamples = channelData.length;
        const numPeaks = 1200;
        const step = Math.max(1, Math.floor(totalSamples / numPeaks));
        const peaks = [];

        for (let i = 0; i < totalSamples; i += step) {
          let max = 0;
          const end = Math.min(i + step, totalSamples);
          for (let j = i; j < end; j++) {
            const val = Math.abs(channelData[j]);
            if (val > max) max = val;
          }
          peaks.push(max);
        }

        const maxPeak = Math.max(...peaks, 1.0);
        const normalized = peaks.map(p => Number((p / maxPeak).toFixed(4)));

        return {
          ok: true,
          duration: activeAudioDuration,
          peaks: normalized
        };
      } catch (err) {
        console.error('Audio peaks error:', err);
        return { ok: false, error: err.message };
      }
    },

    vsSaveMarksFile: async (marks) => {
      downloadJson('marcacoes-show.json', marks);
      return { ok: true };
    },

    vsLoadMarksFile: async () => {
      const file = await pickFile('.json');
      if (!file) return { ok: false };
      try {
        const text = await file.text();
        const data = JSON.parse(text);
        return { ok: true, data: data };
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    onAudioProxyProgress: (callback) => {
      // Browser Web Audio decodes directly
    },

    onUpdateReady: (callback) => {
      // Pro version is always up to date
    },

    // Integration Bridge with Vocal Remover
    loadAudioFromUrl: async (url, filename) => {
      try {
        console.log('[StagePrompter] Carregando áudio do Vocal Remover:', url);
        const res = await fetch(url);
        const blob = await res.blob();
        const file = new File([blob], filename || 'playback_vocal_remover.wav', { type: blob.type || 'audio/wav' });
        activeAudioFile = file;
        activeAudioUrl = URL.createObjectURL(file);
        return { ok: true, name: file.name, size: file.size, path: activeAudioUrl };
      } catch (err) {
        console.error('Erro ao carregar áudio do Vocal Remover:', err);
        return { ok: false, error: err.message };
      }
    },

    listVocalTasks: async () => {
      try {
        const res = await fetch('/api/stageprompter/vocal-tasks');
        return await res.json();
      } catch (err) {
        return [];
      }
    },

    // 9. VIDEO EXPORT
    exportVideo: async (options) => {
      try {
        // 1. Resolve audio file if not already set
        if (!activeAudioFile) {
          if (activeAudioUrl) {
            try {
              const bRes = await fetch(activeAudioUrl);
              const blob = await bRes.blob();
              activeAudioFile = new File([blob], 'audio_track.wav', { type: blob.type || 'audio/wav' });
            } catch (e) {}
          }
          if (!activeAudioFile) {
            const vsAudioEl = document.getElementById('vsAudio');
            if (vsAudioEl && vsAudioEl.src) {
              try {
                const bRes = await fetch(vsAudioEl.src);
                const blob = await bRes.blob();
                activeAudioFile = new File([blob], 'audio_track.wav', { type: blob.type || 'audio/wav' });
              } catch (e) {}
            }
          }
        }

        const formData = new FormData();
        if (activeAudioFile) {
          formData.append('audio', activeAudioFile);
        }
        if (options && options.audioPath) {
          formData.append('audio_path', options.audioPath);
        }
        formData.append('markers', JSON.stringify(options || {}));
        formData.append('fps', options && options.fps ? String(options.fps) : '30');

        if (exportProgressCallback) {
          exportProgressCallback({ stage: 'Iniciando preparação de vídeo...', percent: 10 });
        }

        const res = await fetch('/api/stageprompter/export-video', {
          method: 'POST',
          body: formData
        });
        const result = await res.json();
        if (!result.ok) {
          return result;
        }

        const jobId = result.job_id;
        // Poll status until ready
        return new Promise((resolve) => {
          const interval = setInterval(async () => {
            try {
              const statusRes = await fetch(`/api/stageprompter/export-video-status/${jobId}`);
              const status = await statusRes.json();
              if (exportProgressCallback) {
                exportProgressCallback({
                  stage: status.label || 'Processando...',
                  percent: status.progress || 50
                });
              }
              if (status.status === 'completed') {
                clearInterval(interval);
                // Trigger download via anchor
                const dlLink = document.createElement('a');
                dlLink.href = `/api/stageprompter/download-video/${jobId}`;
                dlLink.download = 'tunemusic_Show_Sincronizado.mp4';
                document.body.appendChild(dlLink);
                dlLink.click();
                document.body.removeChild(dlLink);
                resolve({ ok: true, filePath: 'tunemusic_Show_Sincronizado.mp4' });
              } else if (status.status === 'error') {
                clearInterval(interval);
                resolve({ ok: false, error: status.error || 'Falha ao renderizar vídeo' });
              }
            } catch (pollErr) {
              clearInterval(interval);
              resolve({ ok: false, error: pollErr.message });
            }
          }, 1200);
        });
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    onExportProgress: (callback) => {
      exportProgressCallback = callback;
    },

    // 10. AI AUDIO TRANSCRIPTION
    chooseTranscribeAudio: async () => {
      const file = await pickFile('.mp3,.wav,.m4a,.flac,.ogg,.aac');
      if (!file) return null;
      activeAudioFile = file;
      activeAudioUrl = URL.createObjectURL(file);
      return { path: activeAudioUrl, name: file.name };
    },

    transcribeAudio: async (payload) => {
      let fileToSend = activeAudioFile;
      if (!fileToSend && payload) {
        if (typeof payload === 'object' && (payload instanceof File || payload instanceof Blob)) {
          fileToSend = payload;
        } else if (typeof payload === 'string') {
          try {
            const resp = await fetch(payload);
            const blob = await resp.blob();
            fileToSend = new File([blob], "audio.mp3", { type: blob.type || "audio/mpeg" });
          } catch(e) {}
        }
      }
      if (!fileToSend) {
        return { ok: false, error: 'Selecione um arquivo de áudio para transcrever' };
      }
      try {
        if (transcribeProgressCallback) {
          transcribeProgressCallback({ stage: 'Enviando áudio...', percent: 20 });
        }

        const formData = new FormData();
        formData.append('file', fileToSend);

        const res = await fetch('/api/stageprompter/transcribe', {
          method: 'POST',
          body: formData
        });

        if (transcribeProgressCallback) {
          transcribeProgressCallback({ stage: 'Processando com Inteligência Artificial...', percent: 75 });
        }

        const data = await res.json();

        if (transcribeProgressCallback) {
          transcribeProgressCallback({ stage: 'Concluído!', percent: 100 });
        }

        return data;
      } catch (err) {
        return { ok: false, error: err.message };
      }
    },

    onTranscribeProgress: (callback) => {
      transcribeProgressCallback = callback;
    },

    // 11. CRYPTOGRAPHIC HARDWARE LICENSING (BROWSER & WEB LOCK)
    getHwid: async () => {
      return getOrCreateWebHwid();
    },

    getEntitlements: async () => {
      const hwid = getOrCreateWebHwid();

      // 1. Check Artist Account Session first (1 PC + 1 Mobile, single live session)
      const accToken = getAccountToken();
      if (accToken) {
        try {
          const res = await fetch('/api/auth/session', {
            cache: 'no-store',
            headers: { 'X-Account-Token': accToken }
          });
          const data = await res.json();
          if (res.ok && data.ok && data.licensed) {
            try { localStorage.setItem('tunemusic_account_cache', JSON.stringify(data)); } catch (e) {}
            const expDate = (data.exp && data.exp !== 'Vitalícia') ? data.exp : null;
            return {
              licensed: true,
              pro: true,
              active: true,
              auth_mode: 'account',
              account_id: data.account_id,
              nome: data.client || 'Artista Pro',
              client: data.client || 'Artista Pro',
              plan: data.plan || 'Pro Mensal',
              login: data.login || '',
              expires: expDate,
              exp: expDate || 'Vitalícia',
              issued: data.issued || '-',
              expiracao: expDate ? `Válido até ${expDate}` : 'Vitalícia',
              expiresDisplay: expDate ? `Válido até ${expDate}` : 'Vitalícia (Sem expiração)',
              isLifetime: !expDate,
              transcricoesTotal: 9999,
              transcricoesUsadas: 0,
              hwid: hwid,
              devices: data.devices || {}
            };
          } else {
            // Session replaced by another device, expired, or blocked!
            localStorage.removeItem('tunemusic_account_token');
            localStorage.removeItem('tunemusic_account_cache');
            return {
              licensed: false,
              pro: false,
              active: false,
              code: data.code || 'INVALID_SESSION',
              message: data.message || 'Sessão encerrada.',
              nome: 'Não Ativado',
              client: 'Não Ativado',
              plan: 'Sem Licença',
              expires: null,
              exp: null,
              hwid: hwid
            };
          }
        } catch (e) {
          // Offline grace fallback (7-day cached account session on stage without internet!)
          try {
            const cached = JSON.parse(localStorage.getItem('tunemusic_account_cache') || 'null');
            if (cached && cached.licensed) {
              return {
                licensed: true,
                pro: true,
                active: true,
                auth_mode: 'account',
                nome: cached.client || 'Artista Pro',
                client: cached.client || 'Artista Pro',
                plan: cached.plan || 'Pro Mensal',
                exp: cached.exp || 'Vitalícia',
                expires: cached.expires || null,
                issued: cached.issued || '-',
                hwid: hwid
              };
            }
          } catch (err) {}
        }
      }

      const stored = localStorage.getItem('tunemusic_web_license');
      if (!stored) {
        return {
          licensed: false,
          pro: false,
          active: false,
          nome: 'Não Ativado',
          client: 'Não Ativado',
          plan: 'Sem Licença',
          expires: null,
          exp: null,
          expiracao: 'Bloqueado',
          expiresDisplay: 'Não Ativado',
          isLifetime: false,
          hwid: hwid,
          key: null
        };
      }
      try {
        const licObj = JSON.parse(stored);
        if (!licObj || !licObj.key) throw new Error('Dados corrompidos');
        
        // Quick verify with server
        const res = await fetch('/api/license/verify', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: licObj.key, hwid: hwid })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          const payload = data.payload || {};
          const expDate = payload.expires || null;
          return {
            licensed: true,
            pro: true,
            active: true,
            nome: payload.client || 'tunemusic Pro',
            client: payload.client || 'tunemusic Pro',
            plan: payload.plan || 'tunemusic Pro',
            email: payload.email || '',
            expires: expDate,
            exp: expDate,
            expiracao: expDate ? `Válido até ${expDate}` : 'Vitalícia',
            expiresDisplay: expDate ? `Válido até ${expDate}` : 'Vitalícia (Sem expiração)',
            isLifetime: !expDate,
            transcricoesTotal: 9999,
            transcricoesUsadas: 0,
            hwid: hwid,
            key: licObj.key
          };
        } else {
          // Key invalidated or expired
          localStorage.removeItem('tunemusic_web_license');
          return {
            licensed: false,
            pro: false,
            active: false,
            nome: 'Não Ativado',
            client: 'Não Ativado',
            plan: 'Sem Licença',
            expires: null,
            exp: null,
            expiracao: 'Bloqueado',
            expiresDisplay: 'Não Ativado',
            isLifetime: false,
            hwid: hwid,
            key: null
          };
        }
      } catch (e) {
        // Fallback for offline cached verification
        try {
          const licObj = JSON.parse(stored);
          if (licObj && (licObj.payload || licObj.key)) {
            const payload = licObj.payload || {};
            const expDate = payload.expires || null;
            return {
              licensed: true,
              pro: true,
              active: true,
              nome: payload.client || 'tunemusic Pro',
              client: payload.client || 'tunemusic Pro',
              plan: payload.plan || 'tunemusic Pro',
              email: payload.email || '',
              expires: expDate,
              exp: expDate,
              expiracao: expDate ? `Válido até ${expDate}` : 'Vitalícia',
              expiresDisplay: expDate ? `Válido até ${expDate}` : 'Vitalícia (Sem expiração)',
              isLifetime: !expDate,
              hwid: hwid,
              key: licObj.key
            };
          }
        } catch(err) {}
        return {
          licensed: false,
          pro: false,
          active: false,
          nome: 'Não Ativado',
          client: 'Não Ativado',
          plan: 'Sem Licença',
          expires: null,
          exp: null,
          expiracao: 'Bloqueado',
          expiresDisplay: 'Não Ativado',
          isLifetime: false,
          hwid: hwid,
          key: null
        };
      }
    },

    getLicenseStatus: async () => {
      return await window.api.getEntitlements();
    },

    activateLicense: async (key) => {
      const hwid = getOrCreateWebHwid();
      try {
        const res = await fetch('/api/license/verify', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: key.trim(), hwid: hwid })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          localStorage.setItem('tunemusic_web_license', JSON.stringify({
            key: key.trim(),
            payload: data.payload,
            activated_at: new Date().toISOString()
          }));
          const newEnt = await window.api.getEntitlements();
          notifyEntitlements(newEnt);
          return {
            ok: true,
            valid: true,
            pro: true,
            plan: data.payload.plan,
            client: data.payload.client,
            nome: data.payload.client,
            expires: data.payload.expires,
            exp: data.payload.expires,
            message: data.message || 'Licença autenticada com sucesso! Bem-vindo ao tunemusic Pro.'
          };
        }
        return {
          ok: false,
          valid: false,
          detail: data.detail || data.message || 'Chave de licença inválida para este navegador.'
        };
      } catch (e) {
        return { ok: false, valid: false, detail: 'Erro de conexão ao validar licença: ' + e.message };
      }
    },

    loginArtistAccount: async (login, password, forceReplace) => {
      const hwid = getOrCreateWebHwid();
      try {
        const res = await fetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            login: (login || '').trim(),
            password: password || '',
            device_id: hwid,
            device_type: detectDeviceType(),
            device_name: detectDeviceName(),
            force_replace: !!forceReplace
          })
        });
        const data = await res.json();
        if (res.ok && data.ok && data.token) {
          localStorage.setItem('tunemusic_account_token', data.token);
          const newEnt = await window.api.getEntitlements();
          notifyEntitlements(newEnt);
          return { ok: true, ...data };
        }
        return { ok: false, ...data, detail: data.error || data.detail || 'Falha ao entrar.' };
      } catch (e) {
        return { ok: false, detail: 'Erro de conexão: ' + e.message };
      }
    },

    deactivateLicense: async () => {
      localStorage.removeItem('tunemusic_web_license');
      localStorage.removeItem('tunemusic_account_token');
      localStorage.removeItem('tunemusic_account_cache');
      const lockedEnt = await window.api.getEntitlements();
      notifyEntitlements(lockedEnt);
      return { ok: true, message: 'Conta/Licença desconectada deste aparelho.' };
    },

    resetLicense: async () => {
      return await window.api.deactivateLicense();
    },

    hasLead: async () => {
      const stored = localStorage.getItem('tunemusic_web_license');
      return !!stored;
    },

    getLeadInfo: async () => {
      const stored = localStorage.getItem('tunemusic_web_license');
      if (stored) {
        try {
          const lic = JSON.parse(stored);
          const client = (lic && lic.payload && lic.payload.client) || 'tunemusic Pro';
          return { nome: client, plano: 'Pro' };
        } catch(e) {}
      }
      return { nome: '', plano: 'free' };
    },

    registerLead: async (info) => ({ ok: true }),

    onEntitlementsChanged: (callback) => {
      if (typeof callback === 'function') {
        entitlementsCallbacks.push(callback);
        setTimeout(async () => {
          try {
            const st = await window.api.getEntitlements();
            callback(st);
          } catch(e) {}
        }, 50);
      }
    },

    openExternalLink: (url) => {
      window.open(url, '_blank');
    },

    reportProblem: () => ({ ok: true }),

    installUpdateNow: async () => ({ ok: true })
  };

  // Automatic integration detection when opening via URL with ?task_id=... or ?audio_url=...
  window.addEventListener('DOMContentLoaded', async () => {
    try {
      const params = new URLSearchParams(window.location.search);
      const taskId = params.get('task_id');
      const audioUrl = params.get('audio_url') || (taskId ? `/split/listen/music/${taskId}/local` : null);
      const songName = params.get('name') || params.get('track');
      if (audioUrl) {
        console.log('[StagePrompter Integration] Detectada faixa do Vocal Remover:', audioUrl);
        await window.api.loadAudioFromUrl(audioUrl, songName ? `${songName}.wav` : 'playback.wav');
        if (songName) {
          const searchInput = document.querySelector('.search-input') || document.querySelector('input[type="text"]');
          if (searchInput) searchInput.value = songName;
        }
      }
    } catch (e) {
      console.warn('[StagePrompter Integration] URL param handling:', e);
    }
  });

  console.log('[StagePrompter] Web Bridge API initialized successfully!');
})();

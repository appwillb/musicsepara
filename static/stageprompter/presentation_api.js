// StagePrompter Presentation Screen Web Bridge + Smart TV Remote Receiver
(function() {
  'use strict';

  // If running inside Electron desktop (preload.js provides native window.api), keep native API
  if (window.api && typeof window.api.onPresentationUpdate === 'function') {
    console.log('[StagePrompter] Native Electron Presentation API detected.');
    return;
  }

  console.log('[StagePrompter] Presentation Screen Bridge initialized.');

  const syncChannel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('stageprompter_sync') : null;
  let updateCallback = null;
  let pendingRemoteState = null;

  // Remote TV WebSocket state
  let tvSocket = null;
  let tvRoomCode = null;
  let tvReconnectTimer = null;
  let tvPingTimer = null;
  let tvControllerCount = 0;
  let hasReceivedLiveState = false;
  let wakeLock = null;

  // Detect if this page is an embedded preview iframe (do NOT show TV pairing overlay in preview iframes)
  const isIframe = (() => {
    try { return window.self !== window.top; } catch (e) { return true; }
  })();

  const urlParams = new URLSearchParams(window.location.search);
  const pathClean = window.location.pathname.replace(/\/+$/, '').toLowerCase();
  const isTvMode = !isIframe && (
    pathClean === '/tv' ||
    pathClean === '/telao' ||
    urlParams.has('code') ||
    urlParams.get('tv') === '1'
  );

  async function requestWakeLock() {
    if (!('wakeLock' in navigator)) return;
    try {
      wakeLock = await navigator.wakeLock.request('screen');
      wakeLock.addEventListener('release', () => { wakeLock = null; });
    } catch (e) {}
  }

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && isTvMode) {
      requestWakeLock();
    }
  });

  function applySongColorsOnTv(songColors) {
    if (!songColors || typeof songColors !== 'object') return;
    const norm = (s) => String(s || '').replace(/^\d+[\.\)\-\s]+/, '').split(/\s+[-–—]\s+/)[0]
      .normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/\s+/g, ' ').trim();
    setTimeout(() => {
      document.querySelectorAll('#stList .st-item, #lfTrack').forEach(el => {
        const k = norm(el.textContent);
        if (k && songColors[k]) {
          el.style.color = songColors[k];
        }
      });
    }, 40);
  }

  function deliverState(state) {
    if (!state) return;
    hasReceivedLiveState = true;
    const overlay = document.getElementById('tvPairingOverlay');
    const badge = document.getElementById('tvCornerBadge');
    if (isTvMode && overlay) {
      // Hide pairing overlay when real content arrives (or controller is connected)
      const isIdle = state.mode === 'welcome' || (!state.mode && !state.verses);
      if (!isIdle || tvControllerCount > 0) {
        overlay.classList.remove('active');
        if (badge) badge.classList.add('visible');
      }
    }
    if (updateCallback) {
      updateCallback(state);
      if (state.__songColors) applySongColorsOnTv(state.__songColors);
    } else {
      pendingRemoteState = state;
    }
  }

  function updateTvOverlayUI() {
    if (!isTvMode) return;
    const overlay = document.getElementById('tvPairingOverlay');
    const codeEl = document.getElementById('tvPairingCode');
    const qrImg = document.getElementById('tvQrImage');
    const qrWrap = document.getElementById('tvQrWrapper');
    const statusPill = document.getElementById('tvStatusPill');
    const statusText = document.getElementById('tvStatusText');
    const badge = document.getElementById('tvCornerBadge');
    const badgeText = document.getElementById('tvCornerText');

    if (codeEl && tvRoomCode) {
      codeEl.textContent = tvRoomCode;
    }
    if (badgeText && tvRoomCode) {
      badgeText.textContent = tvControllerCount > 0
        ? `TV: ${tvRoomCode} • Conectado`
        : `TV: ${tvRoomCode} • Aguardando`;
    }
    if (badge) {
      badge.classList.toggle('waiting', tvControllerCount === 0);
    }
    if (qrImg && tvRoomCode) {
      const pairUrl = `${window.location.origin}/app?tv=${encodeURIComponent(tvRoomCode)}`;
      const qrSrc = `https://api.qrserver.com/v1/create-qr-code/?size=240x240&margin=8&data=${encodeURIComponent(pairUrl)}`;
      if (qrImg.dataset.code !== tvRoomCode) {
        qrImg.dataset.code = tvRoomCode;
        qrImg.src = qrSrc;
        qrImg.onerror = () => {
          if (qrWrap) qrWrap.style.display = 'none';
        };
        qrImg.onload = () => {
          if (qrWrap) qrWrap.style.display = 'flex';
        };
      }
    }
    if (statusPill && statusText) {
      if (tvControllerCount > 0) {
        statusPill.classList.add('connected');
        statusText.textContent = 'Celular conectado! Pronto para o show.';
      } else {
        statusPill.classList.remove('connected');
        statusText.textContent = 'Aguardando celular conectar...';
      }
    }
    if (overlay && tvControllerCount === 0 && !hasReceivedLiveState) {
      overlay.classList.add('active');
    }
  }

  function connectTvSocket(code) {
    if (!code) return;
    tvRoomCode = code.toUpperCase();
    try {
      sessionStorage.setItem('tunemusic_tv_room_code', tvRoomCode);
      const newUrl = `${window.location.pathname}?code=${encodeURIComponent(tvRoomCode)}`;
      window.history.replaceState({}, '', newUrl);
    } catch (e) {}

    updateTvOverlayUI();

    if (tvReconnectTimer) {
      clearTimeout(tvReconnectTimer);
      tvReconnectTimer = null;
    }
    if (tvPingTimer) {
      clearInterval(tvPingTimer);
      tvPingTimer = null;
    }
    if (tvSocket) {
      try { tvSocket.onclose = null; tvSocket.close(); } catch (e) {}
      tvSocket = null;
    }

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${proto}//${window.location.host}/ws/stage/${encodeURIComponent(tvRoomCode)}?role=tv`;

    try {
      tvSocket = new WebSocket(wsUrl);
    } catch (e) {
      tvReconnectTimer = setTimeout(() => connectTvSocket(tvRoomCode), 3000);
      return;
    }

    tvSocket.onopen = () => {
      console.log('[StageCast TV] Connected to room:', tvRoomCode);
      updateTvOverlayUI();
      tvPingTimer = setInterval(() => {
        if (tvSocket && tvSocket.readyState === WebSocket.OPEN) {
          try { tvSocket.send(JSON.stringify({ type: 'ping' })); } catch (e) {}
        }
      }, 20000);
    };

    tvSocket.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (!msg) return;
        if (msg.type === 'room_status') {
          tvControllerCount = msg.controller_count || 0;
          updateTvOverlayUI();
          const overlay = document.getElementById('tvPairingOverlay');
          const badge = document.getElementById('tvCornerBadge');
          if (tvControllerCount > 0 && overlay) {
            setTimeout(() => {
              if (tvControllerCount > 0) {
                overlay.classList.remove('active');
                if (badge) badge.classList.add('visible');
              }
            }, 900);
          }
        } else if (msg.type === 'update' && msg.state) {
          deliverState(msg.state);
        }
      } catch (e) {}
    };

    tvSocket.onclose = () => {
      if (tvPingTimer) {
        clearInterval(tvPingTimer);
        tvPingTimer = null;
      }
      tvReconnectTimer = setTimeout(() => connectTvSocket(tvRoomCode), 2500);
    };

    tvSocket.onerror = () => {
      try { tvSocket.close(); } catch (e) {}
    };
  }

  async function initTvReceiver(forceNew) {
    if (!isTvMode) return;
    requestWakeLock();

    const overlay = document.getElementById('tvPairingOverlay');
    if (overlay) overlay.classList.add('active');

    let code = !forceNew ? (urlParams.get('code') || sessionStorage.getItem('tunemusic_tv_room_code') || '') : '';
    code = code.replace(/[^A-Za-z0-9]/g, '').toUpperCase().slice(0, 8);

    if (code.length < 4) {
      try {
        const res = await fetch('/api/tv/create-room', { method: 'POST' });
        const data = await res.json();
        if (data && data.code) code = data.code;
      } catch (e) {
        const chars = '23456789ABCDEFGHJKMNPQRSTUVWXYZ';
        code = '';
        for (let i = 0; i < 4; i++) code += chars[Math.floor(Math.random() * chars.length)];
      }
    }

    connectTvSocket(code);
  }

  window.api = {
    onPresentationUpdate: (callback) => {
      updateCallback = callback;

      // Flush any state received before presentation.js registered callback
      if (pendingRemoteState) {
        const st = pendingRemoteState;
        pendingRemoteState = null;
        setTimeout(() => callback(st), 30);
      }

      // 1. Listen on BroadcastChannel (same browser tab-to-tab)
      if (syncChannel) {
        syncChannel.addEventListener('message', (event) => {
          if (event.data && event.data.type === 'update' && event.data.state) {
            deliverState(event.data.state);
          }
        });
      }

      // 2. Listen on window message (iframe preview or direct window.postMessage)
      window.addEventListener('message', (event) => {
        if (event.data && event.data.__spPreviewState) {
          callback(event.data.__spPreviewState);
        }
      });

      // 3. Listen on localStorage change (cross-tab fallback)
      window.addEventListener('storage', (event) => {
        if (event.key === '__sp_presentation_state' && event.newValue) {
          try {
            deliverState(JSON.parse(event.newValue));
          } catch (e) {}
        }
      });

      // 4. Initial local state load (only if NOT waiting in remote TV mode)
      if (!isTvMode) {
        try {
          const stored = localStorage.getItem('__sp_presentation_state');
          if (stored) {
            const parsed = JSON.parse(stored);
            setTimeout(() => callback(parsed), 50);
          }
        } catch (e) {}
      }
    },

    sendPresentationKey: (key) => {
      if (syncChannel) {
        syncChannel.postMessage({ type: 'key', key: key });
      }
      if (window.opener && !window.opener.closed) {
        window.opener.postMessage({ __spPresentationKey: key }, '*');
      }
      if (tvSocket && tvSocket.readyState === WebSocket.OPEN) {
        try { tvSocket.send(JSON.stringify({ type: 'key', key: key })); } catch (e) {}
      }
    },

    sendStopwatchBox: (box) => {
      if (syncChannel) {
        syncChannel.postMessage({ type: 'stopwatchBox', box: box });
      }
      if (tvSocket && tvSocket.readyState === WebSocket.OPEN) {
        try { tvSocket.send(JSON.stringify({ type: 'stopwatchBox', box: box })); } catch (e) {}
      }
    }
  };

  // Wire up TV overlay buttons once DOM is ready
  function wireTvControls() {
    const fsBtn = document.getElementById('tvFullscreenBtn');
    const newCodeBtn = document.getElementById('tvNewCodeBtn');
    const badge = document.getElementById('tvCornerBadge');
    const overlay = document.getElementById('tvPairingOverlay');

    if (fsBtn) {
      fsBtn.addEventListener('click', () => {
        if (!document.fullscreenElement) {
          document.documentElement.requestFullscreen().catch(() => {});
        } else {
          document.exitFullscreen().catch(() => {});
        }
      });
    }
    if (newCodeBtn) {
      newCodeBtn.addEventListener('click', () => {
        hasReceivedLiveState = false;
        tvControllerCount = 0;
        initTvReceiver(true);
      });
    }
    if (badge && overlay) {
      badge.addEventListener('click', () => {
        overlay.classList.toggle('active');
      });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      wireTvControls();
      if (isTvMode) initTvReceiver(false);
    });
  } else {
    wireTvControls();
    if (isTvMode) initTvReceiver(false);
  }

  // Forward keyboard events (foot pedals, space, arrows) back to operator console
  window.addEventListener('keydown', (e) => {
    const validKeys = [' ', 'Space', 'ArrowRight', 'ArrowLeft', 'ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'p', 'P', 'r', 'R'];
    if (validKeys.includes(e.key) || validKeys.includes(e.code)) {
      window.api.sendPresentationKey(e.key);
    }
    if (e.key === 'F11') {
      e.preventDefault();
      if (!document.fullscreenElement) {
        document.documentElement.requestFullscreen().catch(() => {});
      } else {
        document.exitFullscreen().catch(() => {});
      }
    }
  });

  // Double click toggles fullscreen
  window.addEventListener('dblclick', () => {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen().catch(() => {});
    } else {
      document.exitFullscreen().catch(() => {});
    }
  });
})();

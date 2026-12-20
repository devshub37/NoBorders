(() => {
  const root = document.documentElement;
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  const navPill = document.getElementById('navPill');
  const menuOpenBtn = document.getElementById('menuOpenBtn');
  const menuCloseBtn = document.getElementById('menuCloseBtn');
  const menuDrawer = document.getElementById('menuDrawer');
  const drawerLinks = document.querySelectorAll('[data-drawer-link]');

  const heroSection = document.getElementById('hero');
  const borderLayer = document.getElementById('borderLayer');
  const surfaceGlitchCanvas = document.getElementById('surfaceGlitchCanvas');
  const surfaceGlitchCtx = surfaceGlitchCanvas ? surfaceGlitchCanvas.getContext('2d') : null;
  const scrollOpenBtn = document.getElementById('scrollOpenBtn');

  let lastGlitchFrameKey = '';
  let asciiWallRaf = null;
  let lastHeroProgress = 0;
  let lastGlitchIntensity = 0;
  let heroScrollRaf = null;
  let heroAutoExpectedY = null;
  let lastDownwardInputAt = 0;
  let touchStartY = null;
  let touchStartScrollY = 0;
  let lastHeroScrollY = window.scrollY || 0;
  let heroAutoTriggered = false;
  let heroAutoSuppressedUntilUp = false;
  let ignoreAutoBreakUntil = 0;

  const gateSection = document.getElementById('gate');
  const gateYesBtn = document.getElementById('gateYesBtn');
  const gateNoBtn = document.getElementById('gateNoBtn');
  const gateResponse = document.getElementById('gateResponse');
  const gateResponseText = document.getElementById('gateResponseText');

  const wheelSection = document.getElementById('how-to-use');
  const wheelTabs = Array.from(document.querySelectorAll('.wheel-tab'));
  const wheelLitGrad = document.getElementById('wheelLitGrad');

  const installTabs = Array.from(document.querySelectorAll('.install-tab'));
  const installPanels = Array.from(document.querySelectorAll('.install-panel'));
  const guideJumps = Array.from(document.querySelectorAll('.guide-jump'));
  const installGuideBox = document.getElementById('install-guide');

  const faqList = document.getElementById('faqList');
  const copyBtns = document.querySelectorAll('.copy-cmd');
  const toast = document.getElementById('toast');

  const STEP_COLORS = ['#7EB5D6', '#F2BD78', '#89B886', '#EC5D4F'];

  const clamp01 = (v) => Math.min(1, Math.max(0, v));

  // Frequency tracker (07: the more it's used, the less it should animate)
  const interactionFreq = {};
  function recordFreq(key, threshold = 3) {
    interactionFreq[key] = (interactionFreq[key] || 0) + 1;
    const isFast = interactionFreq[key] > threshold;
    document.body.classList.toggle('site-fast-nav', isFast);
    return isFast;
  }

  // Pulse to confirm (01) + Crossfade icons with blur (03)
  function confirmPillButton(btn, label = 'Copied') {
    if (!btn) return;
    if (!btn.dataset.origHtml) btn.dataset.origHtml = btn.innerHTML;
    if (btn._confirmTimer) clearTimeout(btn._confirmTimer);
    btn.classList.remove('is-confirmed');
    void btn.offsetWidth;
    btn.classList.add('is-confirmed');
    btn.innerHTML =
      `<span class="site-icon-swap">` +
      `<svg class="site-check-svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>` +
      `<span>${label}</span>` +
      `</span>`;
    btn._confirmTimer = setTimeout(() => {
      btn.classList.remove('is-confirmed');
      if (btn.dataset.origHtml !== undefined) {
        btn.innerHTML = `<span class="site-icon-swap">${btn.dataset.origHtml}</span>`;
      }
      btn._confirmTimer = null;
    }, 1500);
  }

  // Toast helper
  let toastTimer = null;
  function showToast(message) {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add('is-visible');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toast.classList.remove('is-visible');
    }, 2200);
  }

  // Menu Drawer open / close (02 Expand from trigger origin + 06 Stage background)
  let lastFocusedEl = null;
  function syncDrawerOrigin() {
    if (!menuDrawer || !menuOpenBtn) return;
    const r = menuOpenBtn.getBoundingClientRect();
    if (r.width > 0) {
      menuDrawer.style.setProperty('--drawer-ox', `${Math.round(r.left + r.width / 2)}px`);
      menuDrawer.style.setProperty('--drawer-oy', `${Math.round(r.top + r.height / 2)}px`);
    }
  }
  function setMenuOpen(open) {
    if (!menuDrawer || !menuOpenBtn) return;
    if (open) {
      syncDrawerOrigin();
      lastFocusedEl = document.activeElement;
      document.body.classList.add('has-drawer');
      menuDrawer.classList.add('is-open');
      menuDrawer.setAttribute('aria-hidden', 'false');
      menuOpenBtn.setAttribute('aria-expanded', 'true');
      document.body.style.overflow = 'hidden';
      menuCloseBtn?.focus();
    } else {
      syncDrawerOrigin();
      document.body.classList.remove('has-drawer');
      menuDrawer.classList.remove('is-open');
      menuDrawer.setAttribute('aria-hidden', 'true');
      menuOpenBtn.setAttribute('aria-expanded', 'false');
      document.body.style.overflow = '';
      if (lastFocusedEl && typeof lastFocusedEl.focus === 'function') {
        lastFocusedEl.focus();
      }
    }
  }

  menuOpenBtn?.addEventListener('click', () => setMenuOpen(true));
  menuCloseBtn?.addEventListener('click', () => setMenuOpen(false));
  drawerLinks.forEach((link) => link.addEventListener('click', () => setMenuOpen(false)));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && menuDrawer?.classList.contains('is-open')) {
      setMenuOpen(false);
    }
  });

  function hash2d(a, b) {
    const x = Math.sin(a * 127.1 + b * 311.7) * 43758.5453123;
    return x - Math.floor(x);
  }

  // Ultra-text inspired ASCII wall shifting/glitching animation rendered directly on the plaster surface beneath
  const ASCII_COLS = 112;
  const ASCII_ROWS = 42;
  const ASCII_GLYPHS_5X7 = {
    ' ': ['00000', '00000', '00000', '00000', '00000', '00000', '00000'],
    '-': ['00000', '00000', '00000', '11111', '00000', '00000', '00000'],
    'A': ['01110', '10001', '10001', '11111', '10001', '10001', '10001'],
    'B': ['11110', '10001', '10001', '11110', '10001', '10001', '11110'],
    'C': ['01111', '10000', '10000', '10000', '10000', '10000', '01111'],
    'D': ['11110', '10001', '10001', '10001', '10001', '10001', '11110'],
    'E': ['11111', '10000', '10000', '11110', '10000', '10000', '11111'],
    'F': ['11111', '10000', '10000', '11110', '10000', '10000', '10000'],
    'I': ['11111', '00100', '00100', '00100', '00100', '00100', '11111'],
    'K': ['10001', '10010', '10100', '11000', '10100', '10010', '10001'],
    'L': ['10000', '10000', '10000', '10000', '10000', '10000', '11111'],
    'N': ['10001', '11001', '10101', '10011', '10001', '10001', '10001'],
    'O': ['01110', '10001', '10001', '10001', '10001', '10001', '01110'],
    'R': ['11110', '10001', '10001', '11110', '10100', '10010', '10001'],
    'S': ['01111', '10000', '10000', '01110', '00001', '00001', '11110'],
    'W': ['10001', '10001', '10001', '10101', '10101', '11011', '10001'],
    'Z': ['11111', '00001', '00010', '00100', '01000', '10000', '11111'],
  };
  const SCRAMBLE_LEAD = 'AGMZ/\\[]$%#@&10*=+';
  const SCRAMBLE_BODY = '=-{}|MKGB?#/\\ %0o$';
  const SHIMMER_SET = '0o%$#';
  const STAR_SET = '*+.\'';

  function buildAsciiScene(word, rowTop) {
    const grid = Array.from({ length: ASCII_ROWS }, () => Array(ASCII_COLS).fill(' '));
    const scaleX = 2;
    const scaleY = 2;
    const gap = word.length > 10 ? 0 : 1;
    const charW = 5 * scaleX;
    const totalW = word.length * charW + Math.max(0, word.length - 1) * gap;
    const startCol = Math.max(2, Math.floor((ASCII_COLS - totalW) / 2));

    // Rasterize filled bitmap mask for crisp extruded ASCII block letters
    const solid = Array.from({ length: ASCII_ROWS }, () => Array(ASCII_COLS).fill(false));
    for (let i = 0; i < word.length; i += 1) {
      const ch = word[i];
      const glyph = ASCII_GLYPHS_5X7[ch] || ASCII_GLYPHS_5X7[' '];
      const baseC = startCol + i * (charW + gap);
      for (let gy = 0; gy < 7; gy += 1) {
        for (let gx = 0; gx < 5; gx += 1) {
          if (glyph[gy][gx] !== '1') continue;
          for (let sy = 0; sy < scaleY; sy += 1) {
            for (let sx = 0; sx < scaleX; sx += 1) {
              const r = rowTop + gy * scaleY + sy;
              const c = baseC + gx * scaleX + sx;
              if (r >= 0 && r < ASCII_ROWS && c >= 0 && c < ASCII_COLS) {
                solid[r][c] = true;
              }
            }
          }
        }
      }
    }

    // Add 1-cell diagonal 3D extrusion shadow + bevel strokes matching ultra-text.makio.io
    for (let r = 0; r < ASCII_ROWS; r += 1) {
      for (let c = 0; c < ASCII_COLS; c += 1) {
        if (solid[r][c]) {
          const up = r > 0 && solid[r - 1][c];
          const down = r + 1 < ASCII_ROWS && solid[r + 1][c];
          const left = c > 0 && solid[r][c - 1];
          const right = c + 1 < ASCII_COLS && solid[r][c + 1];
          if (!up) grid[r][c] = '=';
          else if (!down) grid[r][c] = '-';
          else if (!left || !right) grid[r][c] = '|';
          else grid[r][c] = (r + c) % 3 === 0 ? '0' : (c % 2 === 0 ? '=' : '%');
        } else if (
          (r > 0 && c > 0 && solid[r - 1][c - 1]) ||
          (r > 1 && c > 0 && solid[r - 2][c - 1])
        ) {
          grid[r][c] = (r + c) % 2 === 0 ? '#' : '\\';
        }
      }
    }
    return grid;
  }

  const ASCII_SCENES = [
    buildAsciiScene('NO BORDERS', 7),
    buildAsciiScene('ZERO CABLES', 7),
    buildAsciiScene('WI-FI LINK', 7),
  ];

  // Static ASCII perspective grid on the lower half of the gallery wall
  const ASCII_PERSP_GRID = (() => {
    const rows = [];
    for (let r = 26; r <= 37; r += 1) {
      const line = Array(ASCII_COLS).fill(' ');
      const depth = (r - 26) / 11;
      const halfSpan = Math.round(28 + depth * 26);
      const cx = Math.floor(ASCII_COLS / 2);
      const isMajor = (r - 26) % 2 === 0;
      for (let c = cx - halfSpan; c <= cx + halfSpan; c += 1) {
        if (c < 2 || c >= ASCII_COLS - 2) continue;
        if (isMajor) line[c] = '-';
      }
      const rayCount = 8;
      for (let k = -rayCount; k <= rayCount; k += 1) {
        const xOff = Math.round(k * (3.2 + depth * 2.8));
        const col = cx + xOff;
        if (col >= 2 && col < ASCII_COLS - 2) {
          if (isMajor) line[col] = '+';
          else line[col] = k < 0 ? '/' : k > 0 ? '\\' : '|';
        }
      }
      rows.push({ r, line });
    }
    return rows;
  })();

  let cachedPlasterCanvas = null;
  function getPlasterBackdrop(w, h) {
    if (cachedPlasterCanvas && cachedPlasterCanvas.width === w && cachedPlasterCanvas.height === h) {
      return cachedPlasterCanvas;
    }
    const off = document.createElement('canvas');
    off.width = w;
    off.height = h;
    const octx = off.getContext('2d');
    const bg = octx.createRadialGradient(w * 0.5, h * 0.44, 40, w * 0.5, h * 0.5, w * 0.62);
    bg.addColorStop(0, '#F3E7D4');
    bg.addColorStop(0.54, '#E7D4B8');
    bg.addColorStop(1, '#CEB696');
    octx.fillStyle = bg;
    octx.fillRect(0, 0, w, h);

    // Soft downward gallery spotlight pool above the text
    const spot = octx.createRadialGradient(w * 0.5, h * 0.3, 18, w * 0.5, h * 0.4, w * 0.38);
    spot.addColorStop(0, 'rgba(255, 250, 240, 0.42)');
    spot.addColorStop(1, 'rgba(255, 250, 240, 0)');
    octx.fillStyle = spot;
    octx.fillRect(0, 0, w, h);

    // Subtle matte hairline architectural border inset
    octx.strokeStyle = 'rgba(16, 16, 18, 0.14)';
    octx.lineWidth = 1.5;
    octx.strokeRect(18, 18, w - 36, h - 36);

    cachedPlasterCanvas = off;
    return off;
  }

  function renderSurfaceGlitch(glitchIntensity, progress, timeMs = performance.now()) {
    if (!surfaceGlitchCanvas || !surfaceGlitchCtx) return;
    const w = surfaceGlitchCanvas.width;
    const h = surfaceGlitchCanvas.height;
    if (w <= 0 || h <= 0) return;

    const animSec = reducedMotion ? 0 : timeMs * 0.001;
    const tick = Math.floor(animSec * 15 + progress * 28);
    const frameKey = `${tick}:${Math.round(glitchIntensity * 25)}`;
    if (frameKey === lastGlitchFrameKey) return;
    lastGlitchFrameKey = frameKey;

    surfaceGlitchCtx.clearRect(0, 0, w, h);
    surfaceGlitchCtx.drawImage(getPlasterBackdrop(w, h), 0, 0);

    const cellW = w / ASCII_COLS;
    const cellH = h / ASCII_ROWS;
    surfaceGlitchCtx.font = `700 ${Math.round(cellH * 0.92)}px "JetBrains Mono", ui-monospace, Menlo, monospace`;
    surfaceGlitchCtx.textBaseline = 'middle';
    surfaceGlitchCtx.textAlign = 'center';

    // Always draw grounded ASCII perspective floor grid on the plaster surface beneath
    const gridAlpha = 0.24 + glitchIntensity * 0.26;
    surfaceGlitchCtx.fillStyle = `rgba(74, 72, 70, ${gridAlpha.toFixed(3)})`;
    for (let i = 0; i < ASCII_PERSP_GRID.length; i += 1) {
      const { r, line } = ASCII_PERSP_GRID[i];
      const py = (r + 0.5) * cellH;
      for (let c = 0; c < ASCII_COLS; c += 1) {
        const ch = line[c];
        if (ch !== ' ') {
          surfaceGlitchCtx.fillText(ch, (c + 0.5) * cellW, py);
        }
      }
    }

    // Subtle top ambient stars & vertical 0/1 specks
    for (let s = 0; s < 26; s += 1) {
      const sc = Math.floor(hash2d(s + 1, 7) * (ASCII_COLS - 6)) + 3;
      const sr = Math.floor(hash2d(s + 3, 19) * 5) + 1;
      const twinkle = hash2d(s, Math.floor(animSec * 2.5 + s));
      if (twinkle < 0.24) continue;
      const ch = STAR_SET[Math.floor(hash2d(s + 5, tick * 0.1) * STAR_SET.length)];
      surfaceGlitchCtx.fillStyle = twinkle > 0.88 && glitchIntensity > 0.2
        ? 'rgba(198, 74, 34, 0.78)'
        : 'rgba(74, 72, 70, 0.42)';
      surfaceGlitchCtx.fillText(ch, (sc + 0.5) * cellW, (sr + 0.5) * cellH);
    }

    // Compute bottom-to-top ragged wipe cycle (driven by scroll collision AND live idle loop)
    let fromScene = ASCII_SCENES[0];
    let toScene = ASCII_SCENES[0];
    let wipeFrontRow = -20; // completely settled
    let activeWipe = false;

    if (glitchIntensity > 0.04) {
      const scrollDrive = clamp01((progress - 0.24) / 0.56);
      const cyclePos = reducedMotion ? 0 : ((scrollDrive * 2.15 + animSec * 0.32) % ASCII_SCENES.length);
      const sceneIdx = Math.floor(cyclePos) % ASCII_SCENES.length;
      const nextIdx = (sceneIdx + 1) % ASCII_SCENES.length;
      const phase = cyclePos - Math.floor(cyclePos);

      fromScene = ASCII_SCENES[sceneIdx];
      toScene = ASCII_SCENES[nextIdx];

      // Wipe sweeps bottom-to-top during the first 62% of each cycle (matching ~750ms wipe in ultra-text)
      if (phase < 0.68) {
        activeWipe = true;
        const wipeT = phase / 0.68;
        wipeFrontRow = 31 - wipeT * 36;
      }
    }

    const baseAlpha = glitchIntensity > 0.04 ? (0.48 + glitchIntensity * 0.52) : 0.14;
    const bandHeight = 11.5;

    for (let r = 3; r <= 24; r += 1) {
      const py = (r + 0.5) * cellH;
      const rowNoise = Math.floor(hash2d(r, tick * 0.3) * 10);
      const rowGlitchRed = glitchIntensity > 0.25 && rowNoise === 0 && (r % 3 === 1);

      for (let c = 2; c < ASCII_COLS - 2; c += 1) {
        const px = (c + 0.5) * cellW;
        if (!activeWipe) {
          let ch = fromScene[r][c];
          if (ch === ' ') continue;
          const n = hash2d(c + tick * 0.13, r + tick * 0.07);
          if (glitchIntensity > 0.15 && (ch === '0' || ch === '%') && n > 0.84) {
            ch = SHIMMER_SET[Math.floor(n * 31) % SHIMMER_SET.length];
          }
          if (rowGlitchRed && n > 0.64) {
            surfaceGlitchCtx.fillStyle = `rgba(198, 74, 34, ${(0.88 * glitchIntensity).toFixed(3)})`;
          } else {
            surfaceGlitchCtx.fillStyle = `rgba(16, 16, 18, ${baseAlpha.toFixed(3)})`;
          }
          surfaceGlitchCtx.fillText(ch, px, py);
          continue;
        }

        // Per-column ragged height offset for authentic vermilion-tipped wave front
        const colOffset = (hash2d(c * 1.3, 4.2) - 0.5) * 4.2 + Math.sin(c * 0.24 + animSec * 4) * 1.3;
        const frontHere = wipeFrontRow + colOffset;
        const distBelowFront = r - frontHere;

        if (distBelowFront < -2.6) {
          // Above the rising wave: previous ASCII scene still intact
          const ch = fromScene[r][c];
          if (ch !== ' ') {
            surfaceGlitchCtx.fillStyle = `rgba(16, 16, 18, ${baseAlpha.toFixed(3)})`;
            surfaceGlitchCtx.fillText(ch, px, py);
          }
        } else if (distBelowFront < 0.2) {
          // Leading ragged tip: sparse vermilion (#C64A22) random glyphs
          const n = hash2d(c + tick * 0.71, r * 3.1 + tick * 0.37);
          if (n > 0.42) {
            const ch = SCRAMBLE_LEAD[Math.floor(n * 197) % SCRAMBLE_LEAD.length];
            surfaceGlitchCtx.fillStyle = `rgba(198, 74, 34, ${(0.82 + 0.18 * glitchIntensity).toFixed(3)})`;
            surfaceGlitchCtx.fillText(ch, px, py);
          }
        } else if (distBelowFront < bandHeight) {
          // Main dense scramble band: charcoal (#101012) random glyphs + stray red sparks
          const n = hash2d(c * 2.3 + tick * 0.53, r * 1.7 + tick * 0.41);
          const targetCh = toScene[r][c];
          const fromCh = fromScene[r][c];
          const nearContent = targetCh !== ' ' || fromCh !== ' ';
          if (nearContent || n > 0.34) {
            const ch = SCRAMBLE_BODY[Math.floor(n * 211) % SCRAMBLE_BODY.length];
            if (n > 0.90) {
              surfaceGlitchCtx.fillStyle = '#C64A22';
            } else {
              const a = nearContent ? 0.94 : 0.46;
              surfaceGlitchCtx.fillStyle = `rgba(16, 16, 18, ${(a * baseAlpha).toFixed(3)})`;
            }
            surfaceGlitchCtx.fillText(ch, px, py);
          }
        } else {
          // Below the scramble wave: crisp new ASCII scene settled in place
          let ch = toScene[r][c];
          if (ch === ' ') continue;
          const n = hash2d(c + tick * 0.19, r + tick * 0.11);
          if ((ch === '0' || ch === '%') && n > 0.86) {
            ch = SHIMMER_SET[Math.floor(n * 29) % SHIMMER_SET.length];
          }
          surfaceGlitchCtx.fillStyle = rowGlitchRed && n > 0.72
            ? '#C64A22'
            : `rgba(16, 16, 18, ${baseAlpha.toFixed(3)})`;
          surfaceGlitchCtx.fillText(ch, px, py);
        }
      }
    }

    // Subtle prompt footer line matching the wall composition (clearer once collision triggers)
    if (glitchIntensity > 0.04) {
      surfaceGlitchCtx.fillStyle = `rgba(16, 16, 18, ${(0.28 + glitchIntensity * 0.50).toFixed(3)})`;
      surfaceGlitchCtx.fillText('NO BORDERS  //  DIRECT WI-FI LINK', w * 0.5, (39 + 0.5) * cellH);
    }
  }

  function startAsciiWallLoop() {
    if (reducedMotion || asciiWallRaf !== null || !surfaceGlitchCanvas) return;
    function tickWall(ts) {
      if (document.hidden || (borderLayer && borderLayer.classList.contains('is-cleared'))) {
        asciiWallRaf = null;
        return;
      }
      renderSurfaceGlitch(lastGlitchIntensity, lastHeroProgress, ts);
      asciiWallRaf = window.requestAnimationFrame(tickWall);
    }
    asciiWallRaf = window.requestAnimationFrame(tickWall);
  }

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && borderLayer && !borderLayer.classList.contains('is-cleared')) {
      startAsciiWallLoop();
    }
  });

  function cancelHeroScroll() {
    if (heroScrollRaf !== null) {
      window.cancelAnimationFrame(heroScrollRaf);
      heroScrollRaf = null;
    }
    heroAutoExpectedY = null;
  }

  function startHeroAutoScroll(targetY, durationMs, useFastBreakEase = true) {
    if (reducedMotion) {
      window.scrollTo({ top: targetY, behavior: 'auto' });
      return;
    }
    cancelHeroScroll();
    const maxScrollY = Math.max(0, document.documentElement.scrollHeight - (window.innerHeight || 900));
    const boundedTargetY = Math.min(targetY, maxScrollY);
    const startY = window.scrollY || window.pageYOffset;
    const delta = boundedTargetY - startY;
    if (Math.abs(delta) < 2) return;
    heroAutoExpectedY = startY;
    let startTime = null;

    function step(timestamp) {
      const currentY = window.scrollY || window.pageYOffset;
      if (heroAutoExpectedY !== null && Math.abs(currentY - heroAutoExpectedY) > 24) {
        heroScrollRaf = null;
        heroAutoExpectedY = null;
        return;
      }
      if (startTime === null) startTime = timestamp;
      const elapsed = timestamp - startTime;
      const t = clamp01(elapsed / durationMs);
      const sineEase = 0.5 - 0.5 * Math.cos(t * Math.PI);
      const eased = useFastBreakEase
        ? 0.42 * t + 0.58 * sineEase
        : 0.35 * t + 0.65 * sineEase;
      const nextY = startY + delta * clamp01(eased);
      heroAutoExpectedY = nextY;
      window.scrollTo({ top: nextY, behavior: 'instant' });
      updateOnScroll();
      if (t < 1) {
        heroScrollRaf = window.requestAnimationFrame(step);
      } else {
        heroScrollRaf = null;
        heroAutoExpectedY = null;
      }
    }

    heroScrollRaf = window.requestAnimationFrame(step);
  }

  window.addEventListener(
    'wheel',
    (event) => {
      if (event.deltaY < 0) {
        lastDownwardInputAt = 0;
        heroAutoSuppressedUntilUp = true;
        cancelHeroScroll();
      } else if (event.deltaY > 0) {
        lastDownwardInputAt = performance.now();
      }
    },
    { passive: true }
  );

  window.addEventListener(
    'touchstart',
    (event) => {
      touchStartY = event.touches && event.touches[0] ? event.touches[0].clientY : null;
      touchStartScrollY = window.scrollY || window.pageYOffset;
      cancelHeroScroll();
    },
    { passive: true }
  );

  window.addEventListener(
    'touchmove',
    (event) => {
      const y = event.touches && event.touches[0] ? event.touches[0].clientY : null;
      if (touchStartY !== null && y !== null) {
        if (y < touchStartY - 8) {
          lastDownwardInputAt = performance.now();
        } else if (y > touchStartY + 8) {
          lastDownwardInputAt = 0;
          heroAutoSuppressedUntilUp = true;
        }
      }
    },
    { passive: true }
  );

  window.addEventListener(
    'touchend',
    () => {
      const curY = window.scrollY || window.pageYOffset;
      if (curY > touchStartScrollY + 12) {
        lastDownwardInputAt = performance.now();
      }
      touchStartY = null;
    },
    { passive: true }
  );

  window.addEventListener(
    'pointerdown',
    (event) => {
      if (event.target && event.target.closest && event.target.closest('#scrollOpenBtn')) return;
      cancelHeroScroll();
    },
    { passive: true }
  );

  document.addEventListener('click', (event) => {
    const link = event.target && event.target.closest ? event.target.closest('a[href^="#"]') : null;
    if (link) {
      const href = link.getAttribute('href') || '';
      if (href.length > 1) {
        ignoreAutoBreakUntil = performance.now() + 1500;
        lastDownwardInputAt = 0;
        cancelHeroScroll();
      }
    }
  });

  window.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowDown' || event.key === 'PageDown' || event.key === ' ' || event.key === 'Spacebar') {
      lastDownwardInputAt = performance.now();
      return;
    }
    if (event.key === 'ArrowUp' || event.key === 'PageUp' || event.key === 'Home' || event.key === 'End') {
      lastDownwardInputAt = 0;
      heroAutoSuppressedUntilUp = true;
      cancelHeroScroll();
    }
  });

  // Hero "SCROLL TO BREAK" smooth charge + smash + spontaneous pixelate/blur + reveal rAF scroll
  scrollOpenBtn?.addEventListener('click', () => {
    if (!heroSection) return;
    const vh = window.innerHeight || 900;
    const heroTravel = Math.max(1, heroSection.offsetHeight - vh);
    heroAutoTriggered = true;
    heroAutoSuppressedUntilUp = false;
    startHeroAutoScroll(heroSection.offsetTop + heroTravel, 2500, false);
  });

  // Interactive Pink Gate
  gateYesBtn?.addEventListener('mouseenter', () => gateSection?.classList.add('tilt-left'));
  gateYesBtn?.addEventListener('mouseleave', () => gateSection?.classList.remove('tilt-left'));
  gateNoBtn?.addEventListener('mouseenter', () => gateSection?.classList.add('tilt-right'));
  gateNoBtn?.addEventListener('mouseleave', () => gateSection?.classList.remove('tilt-right'));

  gateYesBtn?.addEventListener('click', () => {
    if (gateResponse && gateResponseText) {
      gateResponseText.textContent =
        'Scroll into the 4-step wheel below to connect your phone and open it inside Mac Finder or Windows File Explorer in under 30 seconds.';
      gateResponse.hidden = false;
    }
    document.getElementById('how-to-use')?.scrollIntoView({ behavior: reducedMotion ? 'auto' : 'smooth' });
  });

  gateNoBtn?.addEventListener('click', () => {
    if (gateResponse && gateResponseText) {
      gateResponseText.textContent =
        'Why upload a big video across the internet just to move it 6 inches from your phone to your computer? NoBorders sends files straight over Wi-Fi with zero cloud storage limits.';
      gateResponse.hidden = false;
    }
  });

  // Loopsii Semicircular Rotational Wheel tab jumping
  wheelTabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      if (!wheelSection) return;
      const idx = Number(tab.dataset.stepTarget || 0);
      const maxTravel = Math.max(1, wheelSection.offsetHeight - window.innerHeight);
      const targetY = wheelSection.offsetTop + maxTravel * (idx / 3);
      window.scrollTo({ top: targetY, behavior: reducedMotion ? 'auto' : 'smooth' });
    });
  });

  // Step-by-step Install Guide switcher (07 frequency-aware + 05 mask reveal)
  function selectGuide(platform) {
    recordFreq('install_tab', 3);
    installTabs.forEach((tab) => {
      const active = tab.dataset.guide === platform;
      tab.classList.toggle('is-active', active);
      tab.setAttribute('aria-selected', String(active));
    });
    installPanels.forEach((panel) => {
      const active = panel.dataset.guidePanel === platform;
      panel.classList.toggle('is-active', active);
      panel.hidden = !active;
    });
  }

  installTabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      if (tab.dataset.guide) selectGuide(tab.dataset.guide);
    });
  });

  guideJumps.forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.guideTarget;
      if (target) selectGuide(target);
      installGuideBox?.scrollIntoView({ behavior: reducedMotion ? 'auto' : 'smooth', block: 'center' });
    });
  });

  // FAQ Accordion (02 Expand same card height + 03 crossfade toggle + 07 frequency aware)
  if (faqList) {
    faqList.addEventListener('click', (event) => {
      const btn = event.target.closest('.faq-q');
      if (!btn) return;
      const item = btn.closest('.faq-item');
      const answer = item?.querySelector('.faq-a');
      const toggle = btn.querySelector('.faq-toggle');
      if (!item || !answer) return;

      const isFast = recordFreq('faq_toggle', 3);
      const startH = (!reducedMotion && !isFast) ? item.getBoundingClientRect().height : 0;
      const isOpen = item.classList.toggle('is-open');
      btn.setAttribute('aria-expanded', String(isOpen));
      answer.hidden = !isOpen;
      if (toggle) {
        toggle.textContent = isOpen ? '−' : '+';
        toggle.classList.remove('is-swapping');
        void toggle.offsetWidth;
        toggle.classList.add('is-swapping');
      }
      if (startH > 0) {
        const endH = item.getBoundingClientRect().height;
        if (Math.abs(endH - startH) > 2) {
          item.style.height = `${startH}px`;
          void item.offsetHeight;
          item.style.height = `${endH}px`;
          clearTimeout(item._hTimer);
          item._hTimer = setTimeout(() => { item.style.height = ''; }, 260);
        }
      }
    });
  }

  // Copy CLI / build commands (01 Pulse to confirm + check draws)
  copyBtns.forEach((btn) => {
    btn.addEventListener('click', async () => {
      const cmd = btn.dataset.copy;
      if (!cmd) return;
      confirmPillButton(btn, 'Copied');
      try {
        await navigator.clipboard.writeText(cmd);
        showToast(`Copied: ${cmd}`);
      } catch {
        showToast(cmd);
      }
    });
  });

  // 04 Rubber-band past bounds inside drawer / horizontal rails on touch or wheel overflow
  if (menuDrawer && !reducedMotion) {
    let drawerPullY = 0;
    let drawerTimer = null;
    const grid = menuDrawer.querySelector('.menu-drawer-grid');
    if (grid) {
      grid.style.transition = 'transform 0.3s cubic-bezier(0.22, 1.28, 0.36, 1)';
      menuDrawer.addEventListener('wheel', (e) => {
        if (!menuDrawer.classList.contains('is-open')) return;
        const atTop = menuDrawer.scrollTop <= 0 && e.deltaY < 0;
        const atBottom = menuDrawer.scrollTop + menuDrawer.clientHeight >= menuDrawer.scrollHeight - 1 && e.deltaY > 0;
        if (!atTop && !atBottom) return;
        drawerPullY = Math.max(-16, Math.min(16, drawerPullY * 0.7 + Math.sign(-e.deltaY) * 6));
        grid.style.transform = `translate3d(0, ${drawerPullY.toFixed(1)}px, 0)`;
        clearTimeout(drawerTimer);
        drawerTimer = setTimeout(() => {
          drawerPullY = 0;
          grid.style.transform = '';
        }, 95);
      }, { passive: true });
    }
  }

  // Reveal animations via IntersectionObserver
  const revealTargets = document.querySelectorAll('.observe-reveal');
  if (reducedMotion) {
    revealTargets.forEach((el) => el.classList.add('is-in'));
  } else if ('IntersectionObserver' in window) {
    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            entry.target.classList.add('is-in');
          }
        });
      },
      { threshold: 0.05, rootMargin: '120px 0px' }
    );
    revealTargets.forEach((el) => io.observe(el));
  } else {
    revealTargets.forEach((el) => el.classList.add('is-in'));
  }

  // Main scroll animation frame loop (Border Break Hero + Navbar + Semicircular Wheel)
  let ticking = false;

  function updateOnScroll() {
    ticking = false;
    const scrollY = window.scrollY || window.pageYOffset;
    const vh = window.innerHeight || 900;

    // 1. Border-Break Hero Physics:
    //    fence (icons collide at center) -> impact (icons vanish + surface glitch) -> topview (POV shifts top-down) -> submerge (surface comes forward into screen) -> revealed
    if (heroSection) {
      const heroTop = heroSection.offsetTop;
      const heroTravel = Math.max(1, heroSection.offsetHeight - vh);
      const p = reducedMotion ? 1 : clamp01((scrollY - heroTop) / heroTravel);
      const now = performance.now();
      const movingDown = scrollY > lastHeroScrollY;
      lastHeroScrollY = scrollY;

      if (p < 0.20) {
        heroAutoTriggered = false;
        heroAutoSuppressedUntilUp = false;
      }

      // Let user manually drive icons together to collide & vanish (0..0.42);
      // once past collision (p >= 0.42), auto-run top-view tilt -> surface submerge -> revealed stage.
      if (
        !reducedMotion &&
        p >= 0.42 &&
        p < 0.92 &&
        movingDown &&
        !heroAutoTriggered &&
        !heroAutoSuppressedUntilUp &&
        heroScrollRaf === null &&
        now - lastDownwardInputAt < 900 &&
        now > ignoreAutoBreakUntil
      ) {
        heroAutoTriggered = true;
        const remainFrac = Math.max(0.45, 1 - p);
        startHeroAutoScroll(heroTop + heroTravel, Math.max(1550, Math.round(remainFrac * 2600)), true);
      }

      let phase = 'fence';
      if (p >= 0.88) {
        phase = 'revealed';
      } else if (p >= 0.66) {
        phase = 'submerge';
      } else if (p >= 0.40) {
        phase = 'topview';
      } else if (p >= 0.24) {
        phase = 'impact';
      }
      heroSection.dataset.heroPhase = phase;

      const smooth = (u) => u * u * (3 - 2 * u);

      // Icons wind up slightly backward [0..0.05], then collide directly at center at p=0.24
      let charge = 0;
      if (p < 0.05) {
        charge = -(p / 0.05) * 0.08;
      } else {
        const rush = clamp01((p - 0.05) / 0.19);
        charge = -0.08 + 1.08 * (0.42 * rush + 0.58 * rush * rush);
      }

      // Icons vanish immediately on collision [0.24..0.30]
      const vanish = reducedMotion ? 1 : smooth(clamp01((p - 0.24) / 0.06));

      // Impact shockwaves peak right at collision [0.21..0.31], tapering out through 0.44
      let impact = 0;
      if (p >= 0.21 && p <= 0.31) {
        impact = clamp01((p - 0.21) / 0.10);
      } else if (p > 0.31 && p <= 0.44) {
        impact = 1 - clamp01((p - 0.31) / 0.13);
      }

      // Fence spans/posts clear out rapidly on impact [0.24..0.44]
      const shatter = clamp01((p - 0.24) / 0.20);

      // Surface glitch directly on the 3D surface [0.24..0.82] so it shimmers through top-view tilt & forward submerge
      let glitch = 0;
      let glitchShift = 0;
      if (!reducedMotion && p >= 0.24 && p <= 0.82) {
        const glEnv = p < 0.31
          ? smooth(clamp01((p - 0.24) / 0.07))
          : p < 0.58
            ? 1
            : 1 - smooth(clamp01((p - 0.58) / 0.24));
        glitch = clamp01(glEnv);
        const stepWave = Math.round(Math.sin(p * 110) * 3) / 3;
        glitchShift = stepWave * 16 * glitch;
      }

      // POV gently shifts from 78deg low angle to 0deg overhead top view [0.38..0.66]
      const povTop = reducedMotion ? 1 : smooth(clamp01((p - 0.38) / 0.28));

      // Top-down surface comes forward along +Z and submerges into screen [0.66..0.88]
      const submerge = reducedMotion ? 1 : smooth(clamp01((p - 0.66) / 0.22));

      // Crisp optical handoff as surface submerges into screen [0.72..0.83] -> stage opens cleanly [0.78..0.88]
      let borderAlpha = 1;
      if (reducedMotion || p >= 0.83) {
        borderAlpha = 0;
      } else if (p > 0.72) {
        borderAlpha = 1 - smooth(clamp01((p - 0.72) / 0.11));
      }

      const stageOpen = reducedMotion ? 1 : smooth(clamp01((p - 0.78) / 0.10));

      root.style.setProperty('--charge', charge.toFixed(4));
      root.style.setProperty('--vanish', vanish.toFixed(4));
      root.style.setProperty('--impact', impact.toFixed(4));
      root.style.setProperty('--shatter', shatter.toFixed(4));
      root.style.setProperty('--glitch', glitch.toFixed(4));
      root.style.setProperty('--glitch-shift', `${glitchShift.toFixed(1)}px`);
      root.style.setProperty('--pov-top', povTop.toFixed(4));
      root.style.setProperty('--submerge', submerge.toFixed(4));
      root.style.setProperty('--border-alpha', borderAlpha.toFixed(4));
      root.style.setProperty('--stage-open', stageOpen.toFixed(4));

      lastHeroProgress = p;
      lastGlitchIntensity = glitch;
      renderSurfaceGlitch(glitch, p);

      const isCleared = reducedMotion || p >= 0.88;
      if (borderLayer) {
        borderLayer.classList.toggle('is-cleared', isCleared);
      }
      if (!isCleared && !reducedMotion) {
        startAsciiWallLoop();
      }
    }

    // 2. Morphing Floating Pill Navbar
    if (navPill) {
      navPill.classList.toggle('is-compact', scrollY > 120);

      const probeY = 48;
      const lightSections = ['#gate', '#tutorial', '#how-to-use', '.speed-cream', '#features', '.faq-lime-header', '.faq-list-wrap'];
      const overLight = lightSections.some((sel) => {
        const el = document.querySelector(sel);
        if (!el) return false;
        const r = el.getBoundingClientRect();
        return r.top <= probeY && r.bottom >= probeY;
      });
      navPill.classList.toggle('is-light', overLight);
    }

    // 3. Loopsii Semicircular Rotational Wheel
    if (wheelSection) {
      const rect = wheelSection.getBoundingClientRect();
      const maxTravel = Math.max(1, wheelSection.offsetHeight - vh);
      const progress = clamp01(-rect.top / maxTravel);
      const stepDeg = parseFloat(getComputedStyle(wheelSection).getPropertyValue('--step-deg')) || 40;
      const maxAngle = 3 * stepDeg;
      const wheelDeg = -progress * maxAngle;

      wheelSection.style.setProperty('--wheel', wheelDeg.toFixed(3));

      const stepFloat = progress * 3;
      const activeIdx = Math.min(3, Math.max(0, Math.round(stepFloat)));
      const frac = Math.abs(stepFloat - Math.round(stepFloat));
      const lit = Math.max(0.25, Math.min(1, 0.35 + frac * 1.1));
      const color = STEP_COLORS[activeIdx] || STEP_COLORS[0];

      wheelSection.style.setProperty('--lit', lit.toFixed(3));
      wheelSection.style.setProperty('--lit-color', color);

      if (wheelLitGrad) {
        const halfSpread = 220 + lit * 260;
        wheelLitGrad.setAttribute('x1', String(1350 - halfSpread));
        wheelLitGrad.setAttribute('x2', String(1350 + halfSpread));
      }

      wheelTabs.forEach((tab, idx) => {
        const isAct = idx === activeIdx;
        tab.classList.toggle('is-active', isAct);
        tab.setAttribute('aria-selected', String(isAct));
      });
    }
  }

  function requestScrollUpdate() {
    if (!ticking) {
      ticking = true;
      window.requestAnimationFrame(updateOnScroll);
    }
  }

  window.addEventListener('scroll', requestScrollUpdate, { passive: true });
  window.addEventListener(
    'resize',
    () => {
      lastGlitchFrameKey = '';
      requestScrollUpdate();
    },
    { passive: true }
  );

  // Subtle 3D cursor tilt on the Z-axis landing arena
  if (borderLayer && !reducedMotion) {
    borderLayer.addEventListener(
      'pointermove',
      (e) => {
        if (e.pointerType !== 'mouse') return;
        const nx = (e.clientX / (window.innerWidth || 1) - 0.5) * 2;
        const ny = (e.clientY / (window.innerHeight || 1) - 0.5) * 2;
        root.style.setProperty('--tilt-x', `${(nx * 3.4).toFixed(2)}deg`);
        root.style.setProperty('--tilt-y', `${(-ny * 1.6).toFixed(2)}deg`);
      },
      { passive: true }
    );
    borderLayer.addEventListener(
      'pointerleave',
      () => {
        root.style.setProperty('--tilt-x', '0deg');
        root.style.setProperty('--tilt-y', '0deg');
      },
      { passive: true }
    );
  }

  updateOnScroll();

  // Immediate feedback when starting a direct site download
  document.querySelectorAll('a[download]').forEach((link) => {
    link.addEventListener('click', () => {
      const filename = link.getAttribute('download') || 'file';
      showToast(`Starting download: ${filename}…`);
    });
  });

  // Animated Tutorial Video chapter selector + live active indicator
  const tutVideo = document.getElementById('tutorialVideo');
  const chapterBtns = document.querySelectorAll('.chapter-card[data-seek]');
  if (tutVideo && chapterBtns.length) {
    const syncChapter = (idx) => {
      chapterBtns.forEach((btn, i) => {
        btn.classList.toggle('is-active', i === idx);
      });
    };

    chapterBtns.forEach((btn, idx) => {
      btn.addEventListener('click', () => {
        const seek = parseFloat(btn.getAttribute('data-seek') || '0');
        tutVideo.currentTime = Number.isFinite(seek) ? seek : 0;
        syncChapter(idx);
        const playPromise = tutVideo.play();
        if (playPromise && typeof playPromise.catch === 'function') {
          playPromise.catch(() => {});
        }
      });
    });

    tutVideo.addEventListener('timeupdate', () => {
      const t = tutVideo.currentTime || 0;
      let active = 0;
      if (t >= 16.5) active = 3;
      else if (t >= 11.0) active = 2;
      else if (t >= 5.5) active = 1;
      syncChapter(active);
    });
  }
})();

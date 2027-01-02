(() => {
  const root = document.documentElement;
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const launchVeil = document.getElementById('siteLaunchVeil');
  let launchCompleted = false;
  let launchTimer = null;
  let teardownLaunchListeners = null;

  function completeLaunch() {
    if (launchCompleted) return;
    launchCompleted = true;
    if (launchTimer !== null) {
      clearTimeout(launchTimer);
      launchTimer = null;
    }
    if (teardownLaunchListeners) {
      teardownLaunchListeners();
      teardownLaunchListeners = null;
    }
    root.setAttribute('data-launch-state', 'complete');
    if (launchVeil) {
      launchVeil.hidden = true;
    }
  }

  function initLaunchSequence() {
    const startScrollY = window.scrollY || window.pageYOffset || 0;
    const hasHash = Boolean(window.location && window.location.hash && window.location.hash.length > 1);
    if (reducedMotion || startScrollY > 2 || hasHash || !launchVeil) {
      completeLaunch();
      return;
    }

    const nowMs = (window.performance && window.performance.now) ? window.performance.now() : Date.now();
    const startMs = typeof window.__nbLaunchStart === 'number' ? window.__nbLaunchStart : nowMs;
    const elapsedMs = Math.max(0, nowMs - startMs);
    if (elapsedMs >= 680) {
      completeLaunch();
      return;
    }

    root.setAttribute('data-launch-state', 'animating');
    launchVeil.hidden = false;

    const onAnimationEnd = (event) => {
      if (event.target === launchVeil && event.animationName === 'siteLaunchVeilOut') {
        completeLaunch();
      }
    };
    const onScrollSnap = () => {
      if ((window.scrollY || window.pageYOffset || 0) > 2) {
        completeLaunch();
      }
    };
    const onInputSnap = () => completeLaunch();

    teardownLaunchListeners = () => {
      launchVeil.removeEventListener('animationend', onAnimationEnd);
      window.removeEventListener('scroll', onScrollSnap);
      window.removeEventListener('wheel', onInputSnap);
      window.removeEventListener('touchstart', onInputSnap);
      window.removeEventListener('pointerdown', onInputSnap);
      window.removeEventListener('keydown', onInputSnap);
    };

    launchVeil.addEventListener('animationend', onAnimationEnd);
    window.addEventListener('scroll', onScrollSnap, { passive: true });
    window.addEventListener('wheel', onInputSnap, { passive: true });
    window.addEventListener('touchstart', onInputSnap, { passive: true });
    window.addEventListener('pointerdown', onInputSnap, { passive: true });
    window.addEventListener('keydown', onInputSnap, { passive: true });

    // Bounded fallback (<= 850ms from launch start) so completion never stalls in background tabs
    const remainingFallbackMs = Math.max(50, Math.round(760 - elapsedMs));
    launchTimer = setTimeout(completeLaunch, remainingFallbackMs);
  }

  initLaunchSequence();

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
  let lastThemeBlend = 0;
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

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  // Frequency tracker (07: scoped per gesture so one interaction never untoggles another)
  const interactionFreq = {};
  function recordFreq(key, container = null, threshold = 3) {
    interactionFreq[key] = (interactionFreq[key] || 0) + 1;
    const isFast = interactionFreq[key] > threshold;
    if (container) {
      container.classList.toggle('is-fast-nav', isFast);
    } else {
      document.body.classList.toggle('site-fast-nav', isFast);
    }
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
      `<span>${escapeHtml(label)}</span>` +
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

  // Menu Drawer open / close (02 Expand from trigger origin + 06 Stage background + focus trap)
  let lastFocusedEl = null;
  const topNavHeader = document.getElementById('topNav');
  const mainContent = document.getElementById('top');
  function getDrawerFocusable() {
    if (!menuDrawer) return [];
    return Array.from(
      menuDrawer.querySelectorAll('a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')
    ).filter((el) => el.offsetParent !== null || el.getClientRects().length > 0);
  }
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
      if (topNavHeader) topNavHeader.inert = true;
      if (mainContent) mainContent.inert = true;
      document.body.style.overflow = 'hidden';
      menuCloseBtn?.focus();
    } else {
      syncDrawerOrigin();
      document.body.classList.remove('has-drawer');
      menuDrawer.classList.remove('is-open');
      menuDrawer.setAttribute('aria-hidden', 'true');
      menuOpenBtn.setAttribute('aria-expanded', 'false');
      if (topNavHeader) topNavHeader.inert = false;
      if (mainContent) mainContent.inert = false;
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
    if (!menuDrawer?.classList.contains('is-open')) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      setMenuOpen(false);
      return;
    }
    if (event.key === 'Tab') {
      const focusables = getDrawerFocusable();
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && (document.activeElement === first || !menuDrawer.contains(document.activeElement))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !menuDrawer.contains(document.activeElement))) {
        event.preventDefault();
        first.focus();
      }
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

  function lerpNum(a, b, t) {
    return a + (b - a) * t;
  }

  function rgbaLerp(c1, c2, t, alpha) {
    const r = Math.round(lerpNum(c1[0], c2[0], t));
    const g = Math.round(lerpNum(c1[1], c2[1], t));
    const b = Math.round(lerpNum(c1[2], c2[2], t));
    return `rgba(${r}, ${g}, ${b}, ${alpha.toFixed(3)})`;
  }

  // Palette anchored directly to #hero-stage (the espresso section revealed next)
  const STAGE_BG_RGB = [34, 20, 9];         // --espresso #221409
  const DRAFT_BG_RGB = [242, 236, 227];     // #F2ECE3 landing drafting paper
  const DRAFT_INK_RGB = [34, 20, 9];        // #221409 dark ink at rest on light paper
  const STAGE_INK_RGB = [248, 245, 240];    // --ivory #F8F5F0 settled headline text
  const DRAFT_GRID_RGB = [91, 69, 52];      // muted sepia grid on paper
  const STAGE_GRID_RGB = [198, 154, 114];   // --brown-light #C69A72 bronze grid on espresso
  const STAGE_BEVEL_RGB = [198, 154, 114];  // --brown-light #C69A72 extrusion depth
  const STAGE_ACCENTS = [
    [253, 173, 202], // --pink #FDADCA ("pocket." serif accent + beam arc)
    [166, 255, 128], // --lime #A6FF80 ("DIRECT WI-FI LINK" + Watch Tutorial CTA)
    [236, 93, 79],   // --coral #EC5D4F (Downloads CTA)
  ];

  let cachedPlasterCanvas = null;
  let cachedEspressoCanvas = null;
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

    // Subtle matte hairline architectural border inset on drafting view
    octx.strokeStyle = 'rgba(34, 20, 9, 0.14)';
    octx.lineWidth = 1.5;
    octx.strokeRect(18, 18, w - 36, h - 36);

    cachedPlasterCanvas = off;
    return off;
  }

  function getEspressoBackdrop(w, h) {
    if (cachedEspressoCanvas && cachedEspressoCanvas.width === w && cachedEspressoCanvas.height === h) {
      return cachedEspressoCanvas;
    }
    const off = document.createElement('canvas');
    off.width = w;
    off.height = h;
    const octx = off.getContext('2d');
    // Exact #hero-stage base (#221409) with soft warm spotlight fading completely into #221409 at edges
    octx.fillStyle = '#221409';
    octx.fillRect(0, 0, w, h);

    const warmGlow = octx.createRadialGradient(w * 0.5, h * 0.36, 30, w * 0.5, h * 0.44, w * 0.5);
    warmGlow.addColorStop(0, 'rgba(125, 78, 45, 0.28)');
    warmGlow.addColorStop(0.45, 'rgba(125, 78, 45, 0.11)');
    warmGlow.addColorStop(1, 'rgba(34, 20, 9, 0)');
    octx.fillStyle = warmGlow;
    octx.fillRect(0, 0, w, h);

    // Whisper-soft lime/pink ambient tint echoing the left beam & right headline accent on #hero-stage
    const pinkGlow = octx.createRadialGradient(w * 0.72, h * 0.32, 10, w * 0.72, h * 0.32, w * 0.28);
    pinkGlow.addColorStop(0, 'rgba(253, 173, 202, 0.08)');
    pinkGlow.addColorStop(1, 'rgba(253, 173, 202, 0)');
    octx.fillStyle = pinkGlow;
    octx.fillRect(0, 0, w, h);

    const limeGlow = octx.createRadialGradient(w * 0.28, h * 0.46, 10, w * 0.28, h * 0.46, w * 0.28);
    limeGlow.addColorStop(0, 'rgba(166, 255, 128, 0.07)');
    limeGlow.addColorStop(1, 'rgba(166, 255, 128, 0)');
    octx.fillStyle = limeGlow;
    octx.fillRect(0, 0, w, h);

    cachedEspressoCanvas = off;
    return off;
  }

  function renderSurfaceGlitch(glitchIntensity, progress, themeBlend = lastThemeBlend, timeMs = performance.now()) {
    if (!surfaceGlitchCanvas || !surfaceGlitchCtx) return;
    const w = surfaceGlitchCanvas.width;
    const h = surfaceGlitchCanvas.height;
    if (w <= 0 || h <= 0) return;

    const animSec = reducedMotion ? 0 : timeMs * 0.001;
    const tick = Math.floor(animSec * 15 + progress * 28);
    const frameKey = `${tick}:${Math.round(glitchIntensity * 25)}:${Math.round(themeBlend * 25)}`;
    if (frameKey === lastGlitchFrameKey) return;
    lastGlitchFrameKey = frameKey;

    surfaceGlitchCtx.clearRect(0, 0, w, h);
    if (themeBlend < 0.995) {
      surfaceGlitchCtx.globalAlpha = 1;
      surfaceGlitchCtx.drawImage(getPlasterBackdrop(w, h), 0, 0);
    }
    if (themeBlend > 0.005) {
      surfaceGlitchCtx.globalAlpha = themeBlend;
      surfaceGlitchCtx.drawImage(getEspressoBackdrop(w, h), 0, 0);
      surfaceGlitchCtx.globalAlpha = 1;
    }

    const cellW = w / ASCII_COLS;
    const cellH = h / ASCII_ROWS;
    surfaceGlitchCtx.font = `700 ${Math.round(cellH * 0.92)}px "JetBrains Mono", ui-monospace, Menlo, monospace`;
    surfaceGlitchCtx.textBaseline = 'middle';
    surfaceGlitchCtx.textAlign = 'center';

    // Keep text crisp even during late submerge while fading seamlessly into #221409
    const settleFade = progress > 0.7 ? clamp01(1 - (progress - 0.7) / 0.14) : 1;

    // Grounded ASCII perspective floor grid morphing into #hero-stage warm bronze (#C69A72)
    const gridAlpha = (0.22 + glitchIntensity * 0.28) * (0.45 + 0.55 * settleFade);
    surfaceGlitchCtx.fillStyle = rgbaLerp(DRAFT_GRID_RGB, STAGE_GRID_RGB, themeBlend, gridAlpha);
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

    // Subtle top ambient stars echoing #hero-stage ivory, pink, and lime accents
    for (let s = 0; s < 26; s += 1) {
      const sc = Math.floor(hash2d(s + 1, 7) * (ASCII_COLS - 6)) + 3;
      const sr = Math.floor(hash2d(s + 3, 19) * 5) + 1;
      const twinkle = hash2d(s, Math.floor(animSec * 2.5 + s));
      if (twinkle < 0.24) continue;
      const ch = STAR_SET[Math.floor(hash2d(s + 5, tick * 0.1) * STAR_SET.length)];
      if (twinkle > 0.84 && glitchIntensity > 0.18) {
        const acc = STAGE_ACCENTS[s % STAGE_ACCENTS.length];
        surfaceGlitchCtx.fillStyle = `rgba(${acc[0]}, ${acc[1]}, ${acc[2]}, ${(0.82 * settleFade).toFixed(3)})`;
      } else {
        surfaceGlitchCtx.fillStyle = rgbaLerp(DRAFT_GRID_RGB, STAGE_INK_RGB, themeBlend, 0.42 * settleFade);
      }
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

      if (phase < 0.68) {
        activeWipe = true;
        const wipeT = phase / 0.68;
        wipeFrontRow = 31 - wipeT * 36;
      }
    }

    const baseAlpha = (glitchIntensity > 0.04 ? (0.50 + glitchIntensity * 0.50) : 0.14) * settleFade;
    const bandHeight = 11.5;

    for (let r = 3; r <= 24; r += 1) {
      const py = (r + 0.5) * cellH;
      const rowNoise = Math.floor(hash2d(r, tick * 0.3) * 10);
      const rowGlitchAccent = glitchIntensity > 0.25 && rowNoise === 0 && (r % 3 === 1);
      const rowAccentRgb = STAGE_ACCENTS[(r + Math.floor(tick * 0.12)) % STAGE_ACCENTS.length];

      for (let c = 2; c < ASCII_COLS - 2; c += 1) {
        const px = (c + 0.5) * cellW;
        if (!activeWipe) {
          let ch = fromScene[r][c];
          if (ch === ' ') continue;
          const n = hash2d(c + tick * 0.13, r + tick * 0.07);
          if (glitchIntensity > 0.15 && (ch === '0' || ch === '%') && n > 0.84) {
            ch = SHIMMER_SET[Math.floor(n * 31) % SHIMMER_SET.length];
          }
          if (rowGlitchAccent && n > 0.64) {
            surfaceGlitchCtx.fillStyle = `rgba(${rowAccentRgb[0]}, ${rowAccentRgb[1]}, ${rowAccentRgb[2]}, ${(0.9 * glitchIntensity * settleFade).toFixed(3)})`;
          } else if (ch === '#' || ch === '\\') {
            surfaceGlitchCtx.fillStyle = rgbaLerp(DRAFT_GRID_RGB, STAGE_BEVEL_RGB, themeBlend, baseAlpha * 0.82);
          } else {
            surfaceGlitchCtx.fillStyle = rgbaLerp(DRAFT_INK_RGB, STAGE_INK_RGB, themeBlend, baseAlpha);
          }
          surfaceGlitchCtx.fillText(ch, px, py);
          continue;
        }

        // Per-column ragged height offset tinted with #hero-stage accents (pink, lime, coral)
        const colOffset = (hash2d(c * 1.3, 4.2) - 0.5) * 4.2 + Math.sin(c * 0.24 + animSec * 4) * 1.3;
        const frontHere = wipeFrontRow + colOffset;
        const distBelowFront = r - frontHere;

        if (distBelowFront < -2.6) {
          // Above the rising wave: previous ASCII scene still intact
          const ch = fromScene[r][c];
          if (ch !== ' ') {
            surfaceGlitchCtx.fillStyle = (ch === '#' || ch === '\\')
              ? rgbaLerp(DRAFT_GRID_RGB, STAGE_BEVEL_RGB, themeBlend, baseAlpha * 0.82)
              : rgbaLerp(DRAFT_INK_RGB, STAGE_INK_RGB, themeBlend, baseAlpha);
            surfaceGlitchCtx.fillText(ch, px, py);
          }
        } else if (distBelowFront < 0.2) {
          // Leading ragged tip: pink (#FDADCA), lime (#A6FF80), and coral (#EC5D4F) sparks matching #hero-stage
          const n = hash2d(c + tick * 0.71, r * 3.1 + tick * 0.37);
          if (n > 0.42) {
            const ch = SCRAMBLE_LEAD[Math.floor(n * 197) % SCRAMBLE_LEAD.length];
            const acc = STAGE_ACCENTS[(c + r) % STAGE_ACCENTS.length];
            surfaceGlitchCtx.fillStyle = `rgba(${acc[0]}, ${acc[1]}, ${acc[2]}, ${((0.84 + 0.16 * glitchIntensity) * settleFade).toFixed(3)})`;
            surfaceGlitchCtx.fillText(ch, px, py);
          }
        } else if (distBelowFront < bandHeight) {
          // Main dense scramble band: warm ivory/bronze characters with pink/lime/coral highlights
          const n = hash2d(c * 2.3 + tick * 0.53, r * 1.7 + tick * 0.41);
          const targetCh = toScene[r][c];
          const fromCh = fromScene[r][c];
          const nearContent = targetCh !== ' ' || fromCh !== ' ';
          if (nearContent || n > 0.34) {
            const ch = SCRAMBLE_BODY[Math.floor(n * 211) % SCRAMBLE_BODY.length];
            if (n > 0.86) {
              const acc = STAGE_ACCENTS[(c * 3 + r) % STAGE_ACCENTS.length];
              surfaceGlitchCtx.fillStyle = `rgba(${acc[0]}, ${acc[1]}, ${acc[2]}, ${(0.95 * settleFade).toFixed(3)})`;
            } else {
              const a = nearContent ? 0.94 : 0.44;
              const targetRgb = n > 0.52 ? STAGE_INK_RGB : STAGE_BEVEL_RGB;
              surfaceGlitchCtx.fillStyle = rgbaLerp(DRAFT_INK_RGB, targetRgb, themeBlend, a * baseAlpha);
            }
            surfaceGlitchCtx.fillText(ch, px, py);
          }
        } else {
          // Below the scramble wave: crisp new ASCII scene settled in #hero-stage ivory & bronze
          let ch = toScene[r][c];
          if (ch === ' ') continue;
          const n = hash2d(c + tick * 0.19, r + tick * 0.11);
          if ((ch === '0' || ch === '%') && n > 0.86) {
            ch = SHIMMER_SET[Math.floor(n * 29) % SHIMMER_SET.length];
          }
          if (rowGlitchAccent && n > 0.72) {
            surfaceGlitchCtx.fillStyle = `rgba(${rowAccentRgb[0]}, ${rowAccentRgb[1]}, ${rowAccentRgb[2]}, ${(0.92 * settleFade).toFixed(3)})`;
          } else if (ch === '#' || ch === '\\') {
            surfaceGlitchCtx.fillStyle = rgbaLerp(DRAFT_GRID_RGB, STAGE_BEVEL_RGB, themeBlend, baseAlpha * 0.82);
          } else {
            surfaceGlitchCtx.fillStyle = rgbaLerp(DRAFT_INK_RGB, STAGE_INK_RGB, themeBlend, baseAlpha);
          }
          surfaceGlitchCtx.fillText(ch, px, py);
        }
      }
    }

    // Prompt footer line matching #hero-stage's lime "DIRECT WI-FI LINK" kicker badge
    if (glitchIntensity > 0.04) {
      surfaceGlitchCtx.fillStyle = rgbaLerp(DRAFT_INK_RGB, [166, 255, 128], themeBlend, (0.34 + glitchIntensity * 0.58) * settleFade);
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
      renderSurfaceGlitch(lastGlitchIntensity, lastHeroProgress, lastThemeBlend, ts);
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

  // Loopsii Semicircular Rotational Wheel tab jumping + keyboard arrow navigation
  wheelTabs.forEach((tab, idx) => {
    tab.addEventListener('click', () => {
      if (!wheelSection) return;
      const stepIdx = Number(tab.dataset.stepTarget || 0);
      const maxTravel = Math.max(1, wheelSection.offsetHeight - window.innerHeight);
      const targetY = wheelSection.offsetTop + maxTravel * (stepIdx / 3);
      window.scrollTo({ top: targetY, behavior: reducedMotion ? 'auto' : 'smooth' });
    });
    tab.addEventListener('keydown', (event) => {
      if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft' && event.key !== 'Home' && event.key !== 'End') return;
      event.preventDefault();
      let nextIdx = idx;
      if (event.key === 'ArrowRight') nextIdx = (idx + 1) % wheelTabs.length;
      else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + wheelTabs.length) % wheelTabs.length;
      else if (event.key === 'Home') nextIdx = 0;
      else if (event.key === 'End') nextIdx = wheelTabs.length - 1;
      const nextTab = wheelTabs[nextIdx];
      if (nextTab) {
        nextTab.focus();
        nextTab.click();
      }
    });
  });

  // Step-by-step Install Guide switcher (07 frequency-aware + 05 mask reveal)
  function selectGuide(platform) {
    recordFreq('install_tab', installGuideBox, 3);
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

  installTabs.forEach((tab, idx) => {
    tab.addEventListener('click', () => {
      if (tab.dataset.guide) selectGuide(tab.dataset.guide);
    });
    tab.addEventListener('keydown', (event) => {
      if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft' && event.key !== 'Home' && event.key !== 'End') return;
      event.preventDefault();
      let nextIdx = idx;
      if (event.key === 'ArrowRight') nextIdx = (idx + 1) % installTabs.length;
      else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + installTabs.length) % installTabs.length;
      else if (event.key === 'Home') nextIdx = 0;
      else if (event.key === 'End') nextIdx = installTabs.length - 1;
      const nextTab = installTabs[nextIdx];
      if (nextTab && nextTab.dataset.guide) {
        selectGuide(nextTab.dataset.guide);
        nextTab.focus();
      }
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

      const isFast = recordFreq('faq_toggle', faqList, 3);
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

  // Copy CLI / build commands (01 Pulse to confirm after clipboard write succeeds)
  copyBtns.forEach((btn) => {
    btn.addEventListener('click', async () => {
      const cmd = btn.dataset.copy;
      if (!cmd) return;
      let copied = false;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(cmd);
          copied = true;
        }
      } catch {}
      if (!copied) {
        const ta = document.createElement('textarea');
        ta.value = cmd;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        try {
          copied = Boolean(document.execCommand('copy'));
        } catch {}
        ta.remove();
      }
      if (copied) {
        confirmPillButton(btn, 'Copied');
        showToast(`Copied: ${cmd}`);
      } else {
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

  // Reveal animations via IntersectionObserver + #129 staggered card/FAQ indices
  document.querySelectorAll('.feature-cards, .download-grid, #faqList').forEach((group) => {
    Array.from(group.children).forEach((child, idx) => {
      child.style.setProperty('--stagger-i', String(Math.min(idx, 5)));
    });
  });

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

  // #04 Magnetic Brand Mark & #71 Spotlight Card radial pointer tracking
  const finePointerQuery = window.matchMedia ? window.matchMedia('(hover: hover) and (pointer: fine)') : null;
  const isFinePointer = () => Boolean(finePointerQuery && finePointerQuery.matches);
  const navBrand = document.querySelector('.nav-brand');
  const navMark = navBrand?.querySelector('.nb-mark');
  if (navBrand && navMark && !reducedMotion) {
    navBrand.addEventListener(
      'pointermove',
      (e) => {
        if (e.pointerType !== 'mouse' || !isFinePointer()) return;
        const r = navMark.getBoundingClientRect();
        if (!r.width || !r.height) return;
        const dx = Math.max(-5, Math.min(5, (e.clientX - (r.left + r.width / 2)) * 0.28));
        const dy = Math.max(-5, Math.min(5, (e.clientY - (r.top + r.height / 2)) * 0.28));
        navMark.style.transform = `translate3d(${dx.toFixed(2)}px, ${dy.toFixed(2)}px, 0)`;
      },
      { passive: true }
    );
    navBrand.addEventListener(
      'pointerleave',
      () => {
        navMark.style.transform = '';
      },
      { passive: true }
    );
  }

  if (!reducedMotion) {
    document.querySelectorAll('.feature-card, .dl-card').forEach((card) => {
      card.addEventListener(
        'pointermove',
        (e) => {
          if (e.pointerType !== 'mouse' || !isFinePointer()) return;
          const r = card.getBoundingClientRect();
          card.style.setProperty('--sx', `${(e.clientX - r.left).toFixed(1)}px`);
          card.style.setProperty('--sy', `${(e.clientY - r.top).toFixed(1)}px`);
        },
        { passive: true }
      );
    });
  }

  // Main scroll animation frame loop (Border Break Hero + Navbar + Semicircular Wheel)
  let ticking = false;

  function updateOnScroll() {
    ticking = false;
    const scrollY = window.scrollY || window.pageYOffset;
    const vh = window.innerHeight || 900;
    const maxDocScroll = Math.max(1, document.documentElement.scrollHeight - vh);
    root.style.setProperty('--page-prog', clamp01(scrollY / maxDocScroll).toFixed(4));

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
      let rushTilt = 0;
      if (p < 0.05) {
        charge = -(p / 0.05) * 0.08;
      } else {
        const rush = clamp01((p - 0.05) / 0.19);
        charge = -0.08 + 1.08 * (0.42 * rush + 0.58 * rush * rush);
        rushTilt = Math.sin(rush * Math.PI);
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

      // Smoothly blend the drafting ground & ASCII glitch palette into #hero-stage (#221409 espresso)
      const themeBlend = reducedMotion ? 1 : smooth(clamp01((p - 0.22) / 0.20));
      const borderBg = rgbaLerp(DRAFT_BG_RGB, STAGE_BG_RGB, themeBlend, 1).replace('rgba(', 'rgb(').replace(/, 1\.000\)$/, ')');

      root.style.setProperty('--charge', charge.toFixed(4));
      root.style.setProperty('--rush-tilt', rushTilt.toFixed(4));
      root.style.setProperty('--vanish', vanish.toFixed(4));
      root.style.setProperty('--slot-opacity', vanish >= 0.99 ? '0' : '1');
      root.style.setProperty('--impact', impact.toFixed(4));
      root.style.setProperty('--shatter', shatter.toFixed(4));
      root.style.setProperty('--glitch', glitch.toFixed(4));
      root.style.setProperty('--glitch-shift', `${glitchShift.toFixed(1)}px`);
      root.style.setProperty('--theme-blend', themeBlend.toFixed(4));
      root.style.setProperty('--border-bg', borderBg);
      root.style.setProperty('--pov-top', povTop.toFixed(4));
      root.style.setProperty('--submerge', submerge.toFixed(4));
      root.style.setProperty('--border-alpha', borderAlpha.toFixed(4));
      root.style.setProperty('--stage-open', stageOpen.toFixed(4));

      lastHeroProgress = p;
      lastGlitchIntensity = glitch;
      lastThemeBlend = themeBlend;

      const isCleared = reducedMotion || p >= 0.88;
      const wasCleared = Boolean(borderLayer && borderLayer.classList.contains('is-cleared'));
      if (borderLayer) {
        borderLayer.classList.toggle('is-cleared', isCleared);
        borderLayer.classList.toggle('is-charging', !reducedMotion && p > 0.02);
      }
      if (wasCleared && !isCleared) {
        // Force a fresh canvas repaint whenever scrolling back into the hero.
        lastGlitchFrameKey = '';
      }
      if (!isCleared) {
        renderSurfaceGlitch(glitch, p, themeBlend);
        if (!reducedMotion) {
          startAsciiWallLoop();
        }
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
    'scrollend',
    () => {
      lastGlitchFrameKey = '';
      updateOnScroll();
    },
    { passive: true }
  );
  window.addEventListener('pageshow', () => {
    lastGlitchFrameKey = '';
    updateOnScroll();
  });
  window.addEventListener('load', () => {
    lastGlitchFrameKey = '';
    updateOnScroll();
  });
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

  function formatAssetSize(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return '';
    if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`;
    if (n >= 1024) return `${Math.round(n / 1024)} KB`;
    return `${Math.round(n)} B`;
  }

  // Dynamic release version & asset size hydration (skipped on localhost/127.0.0.1 unless opted in)
  async function hydrateReleaseVersion() {
    const versionEls = document.querySelectorAll('[data-nb-version]');
    const assetTagEls = document.querySelectorAll('[data-nb-asset]');
    const assetSizeEls = document.querySelectorAll('[data-nb-asset-size]');
    if (!versionEls.length && !assetTagEls.length && !assetSizeEls.length) return;

    const host = (window.location && window.location.hostname) || '';
    const isLoopback = host === '127.0.0.1' || host === 'localhost' || host === '';
    const params = new URLSearchParams(window.location ? window.location.search : '');
    const customUrl = typeof window.__NB_RELEASE_URL__ === 'string' ? window.__NB_RELEASE_URL__.trim() : '';
    const optIn = params.get('release_check') === '1' || Boolean(customUrl);
    if (isLoopback && !optIn) return;

    const releaseUrl = customUrl || '/downloads/noborders-release.json';
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), 3500) : null;
    try {
      const resp = await fetch(releaseUrl, {
        cache: 'no-store',
        signal: controller ? controller.signal : undefined,
      });
      if (!resp.ok) return;
      const data = await resp.json();
      const rawVer = typeof data?.version === 'string'
        ? data.version.trim().replace(/^[vV]+/, '')
        : '';
      if (/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/.test(rawVer)) {
        versionEls.forEach((el) => {
          const prefix = el.dataset.nbVersionPrefix ?? 'v';
          const formatted = el.dataset.nbVersionUpper === '1'
            ? `${prefix}${rawVer}`.toUpperCase()
            : `${prefix}${rawVer}`;
          el.textContent = formatted;
        });
      }

      const assets = data?.assets;
      if (assets && typeof assets === 'object') {
        const lookupSize = (key) => {
          if (!Array.isArray(assets) && assets[key] && typeof assets[key].size === 'number') {
            return formatAssetSize(assets[key].size);
          }
          if (Array.isArray(assets)) {
            const match = assets.find((a) => a && (a.platform === key || a.name === key || a.filename === key));
            if (match && typeof match.size === 'number') return formatAssetSize(match.size);
          }
          return '';
        };
        assetTagEls.forEach((el) => {
          const platKey = el.dataset.nbAsset || '';
          const ext = el.dataset.nbExt || '';
          const sz = lookupSize(platKey);
          if (sz && ext && platKey !== 'ios') {
            el.textContent = `${ext} · ${sz}`;
          }
        });
        assetSizeEls.forEach((el) => {
          const platKey = el.dataset.nbAssetSize || '';
          const sz = lookupSize(platKey);
          if (sz) el.textContent = sz;
        });
      }
    } catch {
      // Preserve static fallback version text on timeout or offline errors
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  hydrateReleaseVersion();
})();

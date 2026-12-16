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
  const transitionCanvas = document.getElementById('transitionCanvas');
  const transitionCtx = transitionCanvas ? transitionCanvas.getContext('2d') : null;
  const scrollOpenBtn = document.getElementById('scrollOpenBtn');

  const TRANSITION_PALETTE = [
    '#F7F5F2', // grid-paper
    '#F8F5F0', // ivory
    '#FFE1D9', // cream
    '#221409', // espresso
    '#110F0D', // obsidian
    '#7D4E2D', // brown
    '#EC5D4F', // coral
    '#FDADCA', // pink
    '#A6FF80', // lime
    '#7EB5D6', // steel
    '#F2BD78', // apricot
    '#89B886', // sage
    '#D87A4A', // terracotta
  ];

  let lastRenderedKey = '';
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

  function syncTransitionCanvasSize() {
    if (!transitionCanvas) return;
    const w = transitionCanvas.clientWidth;
    const h = transitionCanvas.clientHeight;
    if (w > 0 && h > 0 && (transitionCanvas.width !== w || transitionCanvas.height !== h)) {
      transitionCanvas.width = w;
      transitionCanvas.height = h;
      lastRenderedKey = '';
    }
  }

  function hash2(gx, gy) {
    const n = Math.sin(gx * 127.1 + gy * 311.7) * 43758.5453123;
    return n - Math.floor(n);
  }

  function pickTransitionColor(u, v, hVal, darkShift) {
    const dx = Math.abs(u - 0.54);
    const dy = Math.abs(v - 0.56);
    const inFenceCorridor = dx < 0.08 && v > 0.34;
    const inIconZone = dx >= 0.08 && dx < 0.30 && v > 0.36 && v < 0.86;
    const radial = Math.min(1, Math.hypot(dx * 1.35, dy * 1.2));

    // Shift toward espresso/obsidian (#221409, #110F0D) as p approaches 0.68
    const darkThreshold = darkShift * 0.88 + (1 - radial) * 0.34;
    if (hVal < darkThreshold - 0.24) {
      return hVal < 0.36 ? TRANSITION_PALETTE[4] : TRANSITION_PALETTE[3]; // obsidian / espresso
    }

    if (inFenceCorridor) {
      if (hVal < 0.42 + darkShift * 0.36) return TRANSITION_PALETTE[3]; // espresso
      if (hVal < 0.62 + darkShift * 0.22) return TRANSITION_PALETTE[4]; // obsidian
      if (hVal < 0.78) return TRANSITION_PALETTE[5]; // brown
      if (hVal < 0.90) return TRANSITION_PALETTE[6]; // coral
      return TRANSITION_PALETTE[10]; // apricot
    }

    if (inIconZone) {
      if (darkShift > 0.68 && hVal < darkShift * 0.78) {
        return hVal < 0.4 ? TRANSITION_PALETTE[3] : TRANSITION_PALETTE[4];
      }
      if (u < 0.54) {
        if (hVal < 0.46) return TRANSITION_PALETTE[9]; // steel (Mac/Win)
        if (hVal < 0.68) return TRANSITION_PALETTE[3]; // espresso
        if (hVal < 0.84) return TRANSITION_PALETTE[1]; // ivory
        return TRANSITION_PALETTE[7]; // pink
      }
      if (hVal < 0.36) return TRANSITION_PALETTE[11]; // sage (Android/Apple)
      if (hVal < 0.58) return TRANSITION_PALETTE[8]; // lime
      if (hVal < 0.78) return TRANSITION_PALETTE[4]; // obsidian
      return TRANSITION_PALETTE[12]; // terracotta
    }

    // Periphery & upper drafting area: light paper hues + occasional brand accents
    if (darkShift > 0.55 && hVal < (darkShift - 0.35) * 1.15) {
      return hVal < 0.28 ? TRANSITION_PALETTE[5] : TRANSITION_PALETTE[3];
    }
    if (hVal < 0.42) return TRANSITION_PALETTE[0]; // grid-paper
    if (hVal < 0.68) return TRANSITION_PALETTE[1]; // ivory
    if (hVal < 0.84) return TRANSITION_PALETTE[2]; // cream
    if (hVal < 0.91) return TRANSITION_PALETTE[7]; // pink
    if (hVal < 0.96) return TRANSITION_PALETTE[6]; // coral
    return TRANSITION_PALETTE[9]; // steel
  }

  function renderPixelTransition(pixelate) {
    if (!transitionCanvas || !transitionCtx) return;
    syncTransitionCanvasSize();
    const w = transitionCanvas.width;
    const h = transitionCanvas.height;
    if (w <= 0 || h <= 0) return;

    const cellSize = Math.round(8 + 30 * pixelate);
    const quantStep = Math.round(pixelate * 24);
    const renderKey = `${w}x${h}:${cellSize}:${quantStep}`;
    if (renderKey === lastRenderedKey) return;
    lastRenderedKey = renderKey;

    transitionCtx.fillStyle = pixelate > 0.52 ? TRANSITION_PALETTE[3] : TRANSITION_PALETTE[0];
    transitionCtx.fillRect(0, 0, w, h);

    const cols = Math.ceil(w / cellSize);
    const rows = Math.ceil(h / cellSize);
    for (let gy = 0; gy < rows; gy += 1) {
      const y = gy * cellSize;
      const v = (y + cellSize * 0.5) / h;
      for (let gx = 0; gx < cols; gx += 1) {
        const x = gx * cellSize;
        const u = (x + cellSize * 0.5) / w;
        const hVal = hash2(gx + quantStep * 0.13, gy - quantStep * 0.07);
        transitionCtx.fillStyle = pickTransitionColor(u, v, hVal, pixelate);
        transitionCtx.fillRect(x, y, cellSize, cellSize);
      }
    }
  }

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

    // 1. Border-Break Hero Physics (5-phase timeline: fence -> impact -> pixelate -> spontaneous blur -> revealed)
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

      // Let user manually drive icons into the fence and break it (0..0.44);
      // once shattered (p >= 0.44), auto-run pixelate -> soft blur -> revealed stage.
      if (
        !reducedMotion &&
        p >= 0.44 &&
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
        startHeroAutoScroll(heroTop + heroTravel, Math.max(1650, Math.round(remainFrac * 2850)), true);
      }

      let phase = 'fence';
      if (p >= 0.84) {
        phase = 'revealed';
      } else if (p >= 0.64) {
        phase = 'blur';
      } else if (p >= 0.44) {
        phase = 'pixelate';
      } else if (p >= 0.24) {
        phase = 'impact';
      }
      heroSection.dataset.heroPhase = phase;

      // Windup slightly backward [0..0.05], then rush inward to hit fence at p=0.24
      let charge = 0;
      if (p < 0.05) {
        charge = -(p / 0.05) * 0.08;
      } else {
        const rush = clamp01((p - 0.05) / 0.19);
        charge = -0.08 + 1.08 * (rush * rush);
      }

      // Impact shockwaves peak [0.21..0.35], tapering out through 0.46
      let impact = 0;
      if (p >= 0.21 && p <= 0.31) {
        impact = clamp01((p - 0.21) / 0.10);
      } else if (p > 0.31 && p <= 0.46) {
        impact = 1 - clamp01((p - 0.31) / 0.15);
      }

      // Fence spans/posts & splinters shatter outward [0.24..0.48]
      const shatter = clamp01((p - 0.24) / 0.24);

      // Palette pixelation dissolves [0.44..0.64] -> soft sinusoidal bokeh blur [0.52..0.82]
      const smooth = (u) => u * u * (3 - 2 * u);
      const pixelate = reducedMotion ? 0 : clamp01((p - 0.44) / 0.20);
      let blur = 0;
      if (!reducedMotion && p >= 0.52) {
        if (p < 0.64) {
          blur = smooth(clamp01((p - 0.52) / 0.12)) * 0.20;
        } else {
          blur = 0.20 + 0.80 * (0.5 - 0.5 * Math.cos(clamp01((p - 0.64) / 0.16) * Math.PI));
        }
      }

      // Pixel canvas coverage: smoothstep in [0.44..0.50], holds [0.50..0.62], silky crossfade [0.62..0.84]
      let pixelAlpha = 0;
      if (!reducedMotion && p >= 0.44 && p < 0.84) {
        if (p < 0.50) {
          pixelAlpha = smooth(clamp01((p - 0.44) / 0.06));
        } else if (p < 0.62) {
          pixelAlpha = 1;
        } else {
          pixelAlpha = 0.5 + 0.5 * Math.cos(clamp01((p - 0.62) / 0.22) * Math.PI);
        }
      }

      // Border layer stays opacity 1 until canvas covers it at p=0.50, then gently softens out [0.50..0.64]
      let borderAlpha = 1;
      if (reducedMotion || p >= 0.64) {
        borderAlpha = 0;
      } else if (p > 0.50) {
        borderAlpha = 1 - smooth(clamp01((p - 0.50) / 0.14));
      }

      // Revealed NoBorders open stage gently blooms into crisp sharp focus [0.62..0.84]
      const stageOpen = reducedMotion ? 1 : smooth(clamp01((p - 0.62) / 0.22));

      root.style.setProperty('--charge', charge.toFixed(4));
      root.style.setProperty('--impact', impact.toFixed(4));
      root.style.setProperty('--shatter', shatter.toFixed(4));
      root.style.setProperty('--pixelate', pixelate.toFixed(4));
      root.style.setProperty('--blur', blur.toFixed(4));
      root.style.setProperty('--pixel-alpha', pixelAlpha.toFixed(4));
      root.style.setProperty('--border-alpha', borderAlpha.toFixed(4));
      root.style.setProperty('--stage-open', stageOpen.toFixed(4));

      if (borderLayer) {
        borderLayer.classList.toggle('is-cleared', reducedMotion || p >= 0.84);
      }
      if (transitionCanvas) {
        const hideCanvas = reducedMotion || p >= 0.84 || p < 0.44;
        transitionCanvas.classList.toggle('is-hidden', hideCanvas);
        if (!hideCanvas && pixelAlpha > 0) {
          renderPixelTransition(pixelate);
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
    'resize',
    () => {
      syncTransitionCanvasSize();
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

  syncTransitionCanvasSize();
  updateOnScroll();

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

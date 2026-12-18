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

  // Crisp vertical-column chromatic gradient glitch rendered directly onto the 3D floor surface
  function renderSurfaceGlitch(glitchIntensity, progress) {
    if (!surfaceGlitchCanvas || !surfaceGlitchCtx) return;
    const w = surfaceGlitchCanvas.width;
    const h = surfaceGlitchCanvas.height;
    if (w <= 0 || h <= 0) return;

    const tick = Math.round(progress * 38);
    const frameKey = `${tick}:${Math.round(glitchIntensity * 20)}`;
    if (frameKey === lastGlitchFrameKey) return;
    lastGlitchFrameKey = frameKey;

    surfaceGlitchCtx.clearRect(0, 0, w, h);

    // Subtle soft rose-blush surface wash matching the uploaded vertical-column refraction field
    const bgGrad = surfaceGlitchCtx.createRadialGradient(w * 0.5, h * 0.5, 24, w * 0.5, h * 0.5, w * 0.49);
    bgGrad.addColorStop(0, 'rgba(255, 224, 240, 0.96)');
    bgGrad.addColorStop(0.68, 'rgba(255, 212, 234, 0.88)');
    bgGrad.addColorStop(1, 'rgba(247, 245, 242, 0)');
    surfaceGlitchCtx.fillStyle = bgGrad;
    surfaceGlitchCtx.fillRect(0, 0, w, h);

    const ringAccents = [
      '#00C8EC', // electric cyan
      '#0B58E8', // deep cobalt
      '#FF1B8D', // vivid magenta
      '#EC5D4F', // coral
      '#111B33', // deep ink
      '#00A896', // teal
      '#7EB5D6', // steel blue
      '#A6FF80', // lime spark
    ];
    const innerPastels = [
      '#FFB8DE',
      '#FFD4EB',
      '#E5D2FF',
      '#BEEBFF',
      '#FFC2B4',
      '#FFFFFF',
      '#F29EC8',
    ];

    const colW = 14;
    const cols = Math.ceil(w / colW);
    const cx = w * 0.5;
    const cy = h * 0.48;
    const rxBase = w * 0.32;
    const ryBase = h * 0.44;

    for (let c = 0; c < cols; c += 1) {
      const x = c * colW;
      const colJitter = (hash2d(c, tick * 0.17) - 0.5) * 44;
      let y = -Math.abs(hash2d(c + 11, tick * 0.13) * 40);

      while (y < h) {
        const segH = Math.round(38 + hash2d(c * 3.1, Math.floor(y * 0.05) + tick * 0.11) * 76);
        const segMidY = y + segH * 0.5;
        const nx = (x + colW * 0.5 - cx) / rxBase;
        const ny = (segMidY + colJitter * 0.25 - cy) / ryBase;
        const dist = Math.hypot(nx, ny);
        const hVal = hash2d(c + tick * 0.07, y * 0.09);

        let topColor = null;
        let botColor = null;

        if (dist >= 0.72 && dist <= 1.04) {
          // Bold chromatic refraction ring columns (cyan / cobalt / magenta / dark ink)
          if (hVal < 0.74) {
            topColor = ringAccents[Math.floor(hash2d(c + 2, tick + y) * ringAccents.length)];
            botColor = hVal < 0.35
              ? innerPastels[Math.floor(hash2d(c + 5, y) * innerPastels.length)]
              : ringAccents[Math.floor(hash2d(c + 9, tick + y * 0.3) * ringAccents.length)];
          } else {
            topColor = '#FFE3F1';
            botColor = '#FFB5DB';
          }
        } else if (dist < 0.72) {
          // Central shimmering glitch columns (pink / rose / cyan / cobalt / magenta streaks)
          if (hVal < 0.35) {
            topColor = ringAccents[Math.floor(hash2d(c + 7, tick * 0.2 + y) * ringAccents.length)];
            botColor = '#FFD4EC';
          } else if (hVal < 0.88) {
            topColor = innerPastels[Math.floor(hash2d(c + 3, tick + y) * innerPastels.length)];
            botColor = innerPastels[Math.floor(hash2d(c + 19, tick + y * 0.5) * innerPastels.length)];
          }
        } else if (dist <= 1.44 && hVal < 0.46) {
          // Subtle soft blush vertical streaks fading cleanly beyond ring
          topColor = 'rgba(255, 198, 226, 0.74)';
          botColor = 'rgba(255, 226, 241, 0.24)';
        }

        if (topColor && botColor) {
          const grad = surfaceGlitchCtx.createLinearGradient(x, y, x, y + segH);
          grad.addColorStop(0, topColor);
          grad.addColorStop(0.55, botColor);
          grad.addColorStop(1, topColor === botColor ? botColor : 'rgba(255, 228, 242, 0.68)');
          surfaceGlitchCtx.fillStyle = grad;
          surfaceGlitchCtx.fillRect(x, y, colW, segH);
        }

        y += segH;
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
        charge = -0.08 + 1.08 * (rush * rush);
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

      if (!reducedMotion && glitch > 0.01) {
        renderSurfaceGlitch(glitch, p);
      }

      if (borderLayer) {
        borderLayer.classList.toggle('is-cleared', reducedMotion || p >= 0.88);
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

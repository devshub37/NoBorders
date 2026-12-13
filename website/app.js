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
  const scrollOpenBtn = document.getElementById('scrollOpenBtn');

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

  // Menu Drawer open / close
  let lastFocusedEl = null;
  function setMenuOpen(open) {
    if (!menuDrawer || !menuOpenBtn) return;
    if (open) {
      lastFocusedEl = document.activeElement;
      menuDrawer.classList.add('is-open');
      menuDrawer.setAttribute('aria-hidden', 'false');
      menuOpenBtn.setAttribute('aria-expanded', 'true');
      document.body.style.overflow = 'hidden';
      menuCloseBtn?.focus();
    } else {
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

  // Hero "SCROLL TO BREAK" smooth charge + smash + reveal scroll
  scrollOpenBtn?.addEventListener('click', () => {
    if (!heroSection) return;
    const vh = window.innerHeight || 900;
    const heroTravel = Math.max(1, heroSection.offsetHeight - vh);
    const targetY = heroSection.offsetTop + heroTravel * 0.78;
    window.scrollTo({ top: targetY, behavior: reducedMotion ? 'auto' : 'smooth' });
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

  // Step-by-step Install Guide switcher
  function selectGuide(platform) {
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

  // FAQ Accordion
  if (faqList) {
    faqList.addEventListener('click', (event) => {
      const btn = event.target.closest('.faq-q');
      if (!btn) return;
      const item = btn.closest('.faq-item');
      const answer = item?.querySelector('.faq-a');
      const toggle = btn.querySelector('.faq-toggle');
      if (!item || !answer) return;

      const isOpen = item.classList.toggle('is-open');
      btn.setAttribute('aria-expanded', String(isOpen));
      answer.hidden = !isOpen;
      if (toggle) toggle.textContent = isOpen ? '−' : '+';
    });
  }

  // Copy CLI / build commands
  copyBtns.forEach((btn) => {
    btn.addEventListener('click', async () => {
      const cmd = btn.dataset.copy;
      if (!cmd) return;
      try {
        await navigator.clipboard.writeText(cmd);
        showToast(`Copied: ${cmd}`);
      } catch {
        showToast(cmd);
      }
    });
  });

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

    // 1. Border-Break Hero Physics
    if (heroSection) {
      const heroTop = heroSection.offsetTop;
      const heroTravel = Math.max(1, heroSection.offsetHeight - vh);
      const p = reducedMotion ? 1 : clamp01((scrollY - heroTop) / heroTravel);

      // Windup slightly backward [0..0.08], then rush inward to hit wall at p=0.38
      let charge = 0;
      if (p < 0.08) {
        charge = -(p / 0.08) * 0.08;
      } else {
        const rush = clamp01((p - 0.08) / 0.3);
        // Quadratic ease-in impact rush
        charge = -0.08 + 1.08 * (rush * rush);
      }

      // Impact flash & crack wave peaks around collision [0.32..0.60]
      let impact = 0;
      if (p >= 0.30 && p <= 0.44) {
        impact = clamp01((p - 0.30) / 0.12);
      } else if (p > 0.44 && p <= 0.68) {
        impact = 1 - clamp01((p - 0.44) / 0.24);
      }

      // Border shatters outward [0.38..0.72]
      const shatter = clamp01((p - 0.38) / 0.34);

      // Revealed NoBorders open stage [0.44..0.78]
      const stageOpen = clamp01((p - 0.44) / 0.34);

      root.style.setProperty('--charge', charge.toFixed(4));
      root.style.setProperty('--impact', impact.toFixed(4));
      root.style.setProperty('--shatter', shatter.toFixed(4));
      root.style.setProperty('--stage-open', stageOpen.toFixed(4));

      if (borderLayer) {
        borderLayer.classList.toggle('is-cleared', shatter >= 0.92);
      }
    }

    // 2. Morphing Floating Pill Navbar
    if (navPill) {
      navPill.classList.toggle('is-compact', scrollY > 120);

      const probeY = 48;
      const lightSections = ['#gate', '#how-to-use', '.speed-cream', '#features', '.faq-lime-header', '.faq-list-wrap'];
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
  window.addEventListener('resize', requestScrollUpdate, { passive: true });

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
})();

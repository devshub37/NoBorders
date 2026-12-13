(() => {
  const root = document.documentElement;
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Elements
  const navPill = document.getElementById('navPill');
  const menuOpenBtn = document.getElementById('menuOpenBtn');
  const menuCloseBtn = document.getElementById('menuCloseBtn');
  const menuDrawer = document.getElementById('menuDrawer');
  const drawerLinks = document.querySelectorAll('[data-drawer-link]');

  const heroSection = document.getElementById('hero');
  const curtainLayer = document.getElementById('curtainLayer');
  const scrollOpenBtn = document.getElementById('scrollOpenBtn');

  const gateSection = document.getElementById('gate');
  const gateYesBtn = document.getElementById('gateYesBtn');
  const gateNoBtn = document.getElementById('gateNoBtn');
  const gateResponse = document.getElementById('gateResponse');
  const gateResponseText = document.getElementById('gateResponseText');

  const wheelSection = document.getElementById('how-to-use');
  const wheelTabs = Array.from(document.querySelectorAll('.wheel-tab'));
  const wheelLitGrad = document.getElementById('wheelLitGrad');

  const faqList = document.getElementById('faqList');
  const copyBtns = document.querySelectorAll('.copy-cmd');
  const toast = document.getElementById('toast');

  const STEP_COLORS = ['#7EB5D6', '#F2BD78', '#89B886', '#EC5D4F'];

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
  drawerLinks.forEach((link) => {
    link.addEventListener('click', () => setMenuOpen(false));
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && menuDrawer?.classList.contains('is-open')) {
      setMenuOpen(false);
    }
  });

  // Hero "SCROLL TO LINK" smooth reveal scroll
  scrollOpenBtn?.addEventListener('click', () => {
    if (!heroSection) return;
    const targetY = heroSection.offsetTop + Math.max(420, heroSection.offsetHeight - window.innerHeight * 1.15);
    window.scrollTo({ top: targetY, behavior: reducedMotion ? 'auto' : 'smooth' });
  });

  // Interactive Pink Gate (Port Research decision gate)
  gateYesBtn?.addEventListener('mouseenter', () => gateSection?.classList.add('tilt-left'));
  gateYesBtn?.addEventListener('mouseleave', () => gateSection?.classList.remove('tilt-left'));
  gateNoBtn?.addEventListener('mouseenter', () => gateSection?.classList.add('tilt-right'));
  gateNoBtn?.addEventListener('mouseleave', () => gateSection?.classList.remove('tilt-right'));

  gateYesBtn?.addEventListener('click', () => {
    if (gateResponse && gateResponseText) {
      gateResponseText.textContent =
        'Nice — scroll into the 4-step wheel below to pair your phone and mount it straight into Finder or File Explorer in under 30 seconds.';
      gateResponse.hidden = false;
    }
    const target = document.getElementById('how-to-use');
    target?.scrollIntoView({ behavior: reducedMotion ? 'auto' : 'smooth' });
  });

  gateNoBtn?.addEventListener('click', () => {
    if (gateResponse && gateResponseText) {
      gateResponseText.textContent =
        'Why upload a 4 GB video over the internet just to move it 6 inches from your phone to your laptop? NoBorders transfers directly over Wi-Fi or Hotspot with zero cloud quotas.';
      gateResponse.hidden = false;
    }
  });

  // Loopsii Semicircular Rotational Wheel tab jumping
  wheelTabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      if (!wheelSection) return;
      const idx = Number(tab.dataset.stepTarget || 0);
      const maxTravel = Math.max(1, wheelSection.offsetHeight - window.innerHeight);
      const targetProgress = idx / 3;
      const targetY = wheelSection.offsetTop + maxTravel * targetProgress;
      window.scrollTo({ top: targetY, behavior: reducedMotion ? 'auto' : 'smooth' });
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

  // Main scroll animation frame loop (Hero Curtains + Navbar + Semicircular Wheel)
  let ticking = false;

  function updateOnScroll() {
    ticking = false;
    const scrollY = window.scrollY || window.pageYOffset;
    const vh = window.innerHeight || 900;

    // 1. Hero Curtain Progress (0 at top -> 1 when curtains fully parted)
    if (heroSection) {
      const heroTop = heroSection.offsetTop;
      const heroTravel = Math.max(1, heroSection.offsetHeight - vh);
      const raw = (scrollY - heroTop) / (heroTravel * 0.68);
      const open = reducedMotion ? 1 : Math.min(1, Math.max(0, raw));
      root.style.setProperty('--curtain-open', open.toFixed(4));
      if (curtainLayer) {
        curtainLayer.classList.toggle('is-cleared', open >= 0.88);
      }
    }

    // 2. Morphing Floating Pill Navbar (compact + contrast detection)
    if (navPill) {
      navPill.classList.toggle('is-compact', scrollY > 120);

      // Switch navbar theme to light-ink mode when over light sections (Gate, Wheel, Speed Cream, Features, FAQ List)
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

    // 3. Loopsii Semicircular Rotational Wheel Physics
    if (wheelSection) {
      const rect = wheelSection.getBoundingClientRect();
      const maxTravel = Math.max(1, wheelSection.offsetHeight - vh);
      const progress = Math.min(1, Math.max(0, -rect.top / maxTravel));
      const stepDeg = parseFloat(getComputedStyle(wheelSection).getPropertyValue('--step-deg')) || 40;
      const maxAngle = 3 * stepDeg; // 4 cards -> 0 to -120deg (or -132 / -144 on mobile)
      const wheelDeg = -progress * maxAngle;

      wheelSection.style.setProperty('--wheel', wheelDeg.toFixed(3));

      // Active step index & lit arc transition glow
      const stepFloat = progress * 3;
      const activeIdx = Math.min(3, Math.max(0, Math.round(stepFloat)));
      const frac = Math.abs(stepFloat - Math.round(stepFloat)); // 0 at center, 0.5 mid-transition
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
  updateOnScroll();
})();

Expires: 2026-12-16 (campaign add-on, source katharina/ph-r3-common.txt; extend or delete by commit)

=== COMMON PART (all four round-3 designers) ===

Rules: /Users/jochen/workspaces/ws-work-planning/coordination/katharina/_std-1125.txt and /Users/jochen/workspaces/ws-work-planning/coordination/katharina/_rules-common.txt are binding. DESIGN-MOCKUP job only: no repo changes, no git, no pushes, no deploys, no provider accounts, no CDN, no downloads. No external fonts, images, video or audio from the web: system fonts only (zero font bytes is part of the speed budget), inline SVG, CSS, small self-written Canvas 2D or a tiny WebGL fragment shader; audio only synthesised in the browser with Web Audio, user-started.

PRODUCT: podcast hosting on pdcst.app, built on the open-source django-cast. International: English main language, German second; DE/EN switch on every page that keeps the page/step. Customer podcasts live at <name>.pdcst.app. Prices are placeholders: entry plan 9 €/$9/£8 per month, yearly option; show EUR and USD. Required pages, in both languages: landing, pricing, 5-step onboarding (account → podcast name/address → plan → payment → first episode). The payment step is a clearly marked fake form (country select, optional EU VAT ID, "tax calculated at checkout"), no processor scripts. File layout: English at the folder root (index.html, pricing.html, start.html), German in de/ (index.html, preise.html, start.html), shared CSS/JS allowed.

HEADLINE GUIDELINE (owner's favourite): "Your podcast is yours. We just host it." / "Dein Podcast gehört dir. Wir hosten ihn nur." Use it as the hero headline or a close variant. Never use the words Pult, Desk or anything with "Funk" as a name.

HISTORY: Round 2 was rejected as slop: literal prop metaphors (rubber stamps, wood grain, parcel slips, paper), fake textures, cream/pastel colours, soft rounded "friendly" UI. The owner then rated a board of 25 real reference sites. Screenshots: /Users/jochen/workspaces/ws-podcast-hosting/refboard/shots/<slug>.png (full res) and refboard/refs.json (descriptions). LOOK AT the screenshots of your references before designing. Read refboard/notes.md for the analysis.

OWNER VERDICT ON THE BOARD (his words, condensed):
- 6 Igloo (igloo.png): technical type and hairline measurement lines – explicitly highlighted.
- 5 Lusion (lusion.png): very classy, mainly through the animated top image. Transfer that in a LIGHT form.
- 7 basement (basement.png): interesting (white wireframe on black, HUMAN/MACHINE toggle, live "Online (4)").
- 8 Active Theory (activetheory.png): too wild overall, but he loves the organic micro-animations: a menu or slider bends/flexes when you move it, things behave organically.
- 9 Lando Norris (landonorris.png): NO liquid effect (used it elsewhere, wrong for hosting). Something that feels like WAVES is welcome, an animation that looks impressive. Fine contour lines as an elegant element.
- 10 Three.js Punk (threejspunk.png): mainly the technical type (narrow technical wordmark, mono).
- 16 Grilli Type (grilli.png): very interesting, typographically exciting, also the colours.
- 18 HUXLEY (huxley.png): very cool. The fine elements, the small protruding corner marks on boxes, the tension between super-bold and super-thin. Open to a strong image motif done like that.
- 19 The Pudding, afterlife of pi (pudding-pi.png): super exciting typographic execution and handling; a model to follow.
- 23 Rauno (rauno.png, rauno-2.png): the slightly artificial feel and the colour combination are liked; alternative scrolling is cool but questionable for a page that must sell a simple service fast.
- 24 Devouring Details (devouring-details.png): library feel and colour combination liked, but reads like an art catalogue – needs more selling power.
- OUT: 1–4 (PostHog "extremely awful"), 11, 12 (too retro), 13–15 (toys, not design elements), 17, 20, 21 (too technical), 25.

HARD REQUIREMENTS (the owner's, non-negotiable):
1. Very, very fast. No loader/preloader/intro gate. No heavy 3D scenes, no video, no big raster images.
2. Content starts at the top: the hero shows real content immediately (headline, one-line offer, price or CTA visible in the first viewport at 375×667 and 1440×900). No big empty stage with a gimmick before the content.
3. Animation yes, but light: CSS/SVG or a small Canvas 2D (or tiny WebGL fragment shader ≤ 4 KB, only if it starts after first paint, with a static SVG/CSS fallback). Never blocking. Pause when off-screen (IntersectionObserver) or tab hidden. prefers-reduced-motion → fully static, still good-looking frame.
4. Banned: stamps, wood, paper, post/parcel, retro radio, fake textures, skeuomorphism, soft pastels, "friendly" big rounding, liquid/blob effects, glassmorphism, stock-photo vibes, generic SaaS gradient hero, emoji icons.

PERFORMANCE BUDGET (measured, every page, both languages):
- Lighthouse mobile default throttling: LCP ≤ 1.0 s, FCP ≤ 0.9 s, TBT ≤ 50 ms, CLS ≤ 0.02, performance ≥ 98, accessibility ≥ 95.
- Landing page total transfer ≤ 60 KB gzip; JS ≤ 12 KB gzip per page, loaded with defer/type=module, nothing render-blocking except one small CSS (inlining critical CSS is fine); no raster image above 30 KB; no web fonts.
- Measure with: /Users/jochen/workspaces/ws-podcast-hosting/round3/tools/perf.sh <your-folder> <page>   (e.g. index.html, de/index.html, pricing.html …). It prints perf/a11y/LCP/FCP/TBT/CLS/transfer. Run it for all six pages; numbers vary ±0.05 s, take the median of 3 runs for the landing pages. The floor for a bare one-request page is about LCP 0.75 s, so keep the landing to one HTML request plus at most 2 small files before LCP.
- Screenshots: node /Users/jochen/workspaces/ws-podcast-hosting/round3/tools/shots.mjs <your-folder> <your-folder>/shots index.html de/index.html pricing.html start.html  – produces 320/375/768/1440/1920 first-viewport shots, full-page shots and a 375 reduced-motion shot, and prints HORIZONTAL OVERFLOW if any. Look at them yourself and fix what is off. Also check the keyboard path (visible focus) and contrast (WCAG AA).

QUALITY BAR: Awwwards Site-of-the-Day level, but selling a simple service fast. Every design element must measure, play, show or explain something about hosting; nothing decorative that pretends to be an object. Copy: short, concrete, confident, a little dry wit; no buzzwords. Write German natively (not translated-sounding).

DELIVERABLES in your folder:
- the six pages (EN root + de/), shared CSS/JS;
- shots/ from shots.mjs; delete shots you do not need, keep at least: index-375-top, index-1440-top, index-1440-full, de_index-375-top, index-375-reduced-top, pricing-1440-top, start-375-full; also save copies named exactly: cover.png = de_index-1440-top, cover-en.png = index-1440-top, landing-375.png = de_index-375-top, landing-375-en.png = index-375-top (the overview page uses exactly these four names);
- README.md (German): name of the direction, which board numbers it builds on and what exactly it takes from each (2–3 numbers), the animation and how it stays cheap, a table of the measured budget numbers for all six pages, known gaps.
- Final message in German, short: direction name, references, measured numbers for both landing pages, what is open.
A separate critic (Opus 5.5) will compare your screenshots with the reference screenshots and re-measure the budget; slop or a missed budget goes back to you. Better to have fewer, perfectly executed elements.

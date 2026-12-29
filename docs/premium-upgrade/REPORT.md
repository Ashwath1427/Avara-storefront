# AVARA storefront: premium upgrade

Branch `feature/avara-storefront-premium-upgrade`, based on `main` at `7cedf92e8c63f125cf8906a862803fa7a2ddb84a` (the emergency phone pause). The work and the before measurements started from `61b16f0`.
Not pushed, merged or deployed when this was written. Publication needs Ashwath's approval and the independent review.

## 1. Audit

- FastAPI (`storefront/server.py`) builds every public page. `index.html` is the shared shell; `home.html` is placed inside it for `/`; plain pages get the shell's header and footer.
- `main` is what the live site runs: all 10 public pages built from it were byte-identical to production. The GitHub default branch, `master`, is 186 commits behind.
- Problems found: about 320 lines of CSS inline in the shell and repeated in every page, then overridden with `!important`; `/about` had a different header, font and footer; the home page showed no picture of the product; wide gaps; the pricing table scrolled sideways on phones; 6 axe accessibility findings.
- Existing server issue, not changed: `/media/avara-study-quiz-setup.mp4` answers 500 because the file is not in the repository. No page links to it.
- `security_tests/test_quotas_134.py` cannot be collected on `main` either: it imports a file that was never committed.

## 2. Design

- Final design: spatial 3D. On the home page one live 3D scene runs behind the hero, the features and "You stay in charge": the real app screens turn, each feature brings its own screen forward, and a solid AVARA mark closes the sequence. The plans page (`/classic`) shows the same mark. Cards on every public page are glass slabs that tilt under a mouse.
- `spatial.js` is WebGL2 without a library. Drag, click or use the tabs. It starts after the page has loaded, stops off screen and stays still with reduced motion. Without a graphics chip, WebGL2 or JavaScript the normal layout and pictures are shown.
- Near-black green and platinum buttons stay. The accent is now the emerald of the app. The instrument dial of the app's Home screen is the recurring motif.
- One cached stylesheet and one small presentation script for the public pages. Fonts: the existing self-hosted Manrope and DM Mono.
- App pictures are the ones already published on avara-ai.pages.dev (AVARA for Windows with made-up data). A line under them says that phone features are paused.
- Everything is readable without JavaScript and without animation.

## 3. Changed files

| File | Change |
| --- | --- |
| `site3d/store/storefront.css` | new: design system |
| `site3d/store/storefront.js` | new: showcase, contents list, copy button, menu closing |
| `site3d/store/spatial.css`, `site3d/store/spatial.js` | new: 3D scene, glass slabs |
| `site3d/store/spatial-layout.js` | new: chooses the 3D layout before the page is drawn |
| `site3d/store/dial.svg` | new: dial motif, shown when the 3D scene is not |
| `site3d/theme.css` | only the `body.has-chrome` rules, which style the Privacy Notice |
| `index.html` | inline CSS removed, header and footer |
| `home.html` | new hero, features, privacy promises, plan list, founders, closing call |
| `about.html` | shared header and footer, founders, contents list |
| `setup.html`, `changelog.html`, `terms.html`, `reviews.html` | stylesheet and layout class; wording unchanged except one label removed on reviews |

## 4. What was kept

Compared page by page with the starting commit:

- Titles, descriptions, canonical addresses, Open Graph tags, Search Console tag and structured data: identical on all 10 pages.
- Inline account, download and form scripts, form fields and element ids: identical. No id was removed, so old links to sections still work.
- `robots.txt`, `sitemap.xml`, `reward.js`, `plan-time.js` and the guide file: identical.
- `privacy.html`: byte-identical to the approved version (a test enforces this). Terms, setup and changelog: every word kept.
- `server.py`, all other Python, migrations, installer lists, and the Owner, ASP, phone, payment and Drive picker pages: not touched.
- The sign-out and downgrade warning, the Mac pause and the phone pause are all still shown.

## 5. Tests

- Existing suites: 566 passed, 0 failed, the same as before the change (`test_quotas_134.py` excluded, see above).
- Browser checks, 194 of 194 in each of Chromium, Firefox and WebKit (Safari's engine): 10 pages at 320, 375, 390, 430, 768, 1024, 1440 and 1920 px for overflow, clipped text and console errors; menu, keyboard, dialogs, plan switch, sign-up, sign-in, sign-out and review with made-up data on a throwaway local database; reduced motion; no JavaScript.
- axe: 0 findings on 10 pages (6 before).
- Links: every internal link and anchor works; external links answer 200.

- Chromium's layout checks ran both with and without a graphics chip. 3D scene on an Apple M1: 60 frames a second; dragging, clicking, pause, off-screen stop, reduced motion and the no-WebGL layout all checked.
- The Content Security Policy is unchanged and reports nothing new.

Lighthouse 12, home page, local server without compression, graphics chip on, median of 3 runs:

| Page | Before: score, LCP, size | After: score, LCP, size |
| --- | --- | --- |
| Home, mobile | 97, 2.44 s, 218 KB | 93, 2.72 s, 432 KB |
| Home, desktop | 100, 0.52 s, 218 KB | 100, 0.64 s, 627 KB |

Accessibility and SEO are 100. Layout shift is 0 on mobile and 0.001 on desktop. The added weight is the app pictures used by the scene. Other pages were not measured again with the 3D styles.

## 6. Known limits

- The 3D scene has not been tried on a low-cost Android phone; it lowers its own resolution when frames are slow.
- Tested with browser engines on a Mac, not on physical iPhones or Android phones, nor in the branded Safari app.
- The Mac card on the home page still has a "Download for Apple Silicon Mac" link while the download is paused. That text comes from `server.py`.
- The payment, phone, Owner and ASP pages keep their present design.
- Render's cold start (about 20 s on the first visit seen during the audit) is a hosting limit, not changed here.

## 7. Deployment and rollback

1. Rebase on the newest approved `main`. If `index.html` conflicts, keep `main`'s scripts and wording and this branch's header, footer and stylesheet links.
2. Run the suites above, then have the independent review.
3. After Ashwath's approval, merge with a merge commit. No environment, database or infrastructure change is needed.
4. Check `/`, `/classic`, `/account.html`, `/setup.html` and one download.
5. Rollback: `git revert -m 1 <merge commit>`, or redeploy the previous Render deploy. No data is involved.

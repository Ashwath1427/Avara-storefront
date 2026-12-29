# AVARA storefront: premium upgrade

Branch `feature/avara-storefront-premium-upgrade`, based on `main` at `61b16f04c3904254fcf048331da61ffca47a28f6`.
Not pushed, merged or deployed when this was written. Publication needs Ashwath's approval and the independent review.

## 1. Audit

- FastAPI (`storefront/server.py`) builds every public page. `index.html` is the shared shell; `home.html` is placed inside it for `/`; plain pages get the shell's header and footer.
- `main` is what the live site runs: all 10 public pages built from it were byte-identical to production. The GitHub default branch, `master`, is 186 commits behind.
- Problems found: about 320 lines of CSS inline in the shell and repeated in every page, then overridden with `!important`; `/about` had a different header, font and footer; the home page showed no picture of the product; wide gaps; the pricing table scrolled sideways on phones; 6 axe accessibility findings.
- Existing server issue, not changed: `/media/avara-study-quiz-setup.mp4` answers 500 because the file is not in the repository. No page links to it.
- `security_tests/test_quotas_134.py` cannot be collected on `main` either: it imports a file that was never committed.

## 2. Design

- Near-black green and platinum buttons stay. The accent is now the emerald of the app. The instrument dial of the app's Home screen is the recurring motif.
- One cached stylesheet and one small presentation script for the public pages. Fonts: the existing self-hosted Manrope and DM Mono.
- App pictures are the ones already published on avara-ai.pages.dev (AVARA for Windows with made-up data). A line under them says that phone features are paused.
- Everything is readable without JavaScript and without animation.

## 3. Changed files

| File | Change |
| --- | --- |
| `site3d/store/storefront.css` | new: design system |
| `site3d/store/storefront.js` | new: showcase, contents list, copy button, menu closing |
| `site3d/store/dial.svg` | new: dial motif |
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

Lighthouse 12, local server with gzip. Home: median of 3 runs. Others: 1 run, so small differences are noise.

| Page | Before: score, LCP, size | After: score, LCP, size |
| --- | --- | --- |
| Home, mobile | 96, 1.99 s, 150 KB | 99, 1.95 s, 255 KB |
| Home, desktop | 100, 0.56 s, 150 KB | 100, 0.62 s, 266 KB |
| Plans, mobile | 97, 2.00 s, 151 KB | 97, 2.02 s, 130 KB |
| Account, mobile | 100, 1.55 s, 132 KB | 99, 1.69 s, 111 KB |
| Setup, mobile | 97, 1.88 s, 65 KB | 100, 1.77 s, 129 KB |

Accessibility and best practices are 100 throughout, layout shift is 0. The home page is about 105 KB heavier because it now shows the product.

## 6. Known limits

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

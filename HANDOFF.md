# CloudVault handoff

## State
- Backend done and tested: 90 tests pass on real PostgreSQL + MinIO (`docker compose run --rm test`).
- Accounts, MFA, folders, versions, trash, resumable uploads, sharing, links, file requests, teams, comments,
  realtime (SSE at /api/events), presence, visual duplicates, assistant, insights, admin, Razorpay module.
- Duplicate detector evaluation: docs/duplicate-evaluation.json (script: scripts/evaluate_duplicates.py).

## NOT done
- **Web UI: nothing exists yet.** web/package.json is an empty placeholder, so the production Docker image
  does not build and the app cannot be used in a browser.
- Browser end-to-end tests, vercel.json, render.yaml, deployment.
- README.md and PROJECT_GUIDE.md still describe the ORIGINAL app. docs/CONFIGURATION.md and
  docs/DUPLICATE_DETECTION.md are referenced in code but not written. scripts/e2e_dedup.py is outdated.
- Not tried against real services: Brevo mail, hosted AI, ClamAV, Razorpay, Backblaze B2.

## Prompt to continue
> Read HANDOFF.md, app/api/*.py and tests/conftest.py in d:\Projects\CloudVault. The backend is finished and tested;
> do not rewrite it. Continue with:
> 1. Build the web UI in web/ (React + TypeScript + Vite, output web/dist). Same-origin /api calls, header
>    `X-CloudVault: 1` on every write, live updates from /api/events. Light-first plus dark mode, navy/violet,
>    premium and distinctive, responsive, accessible. Pages: landing, login/register/verify/reset, overview, drive
>    (grid/list, drag and drop, bulk actions, preview, details, versions, comments), recent, starred, shared,
>    by-me, trash, duplicates review (side-by-side compare, zoom, keep/remove, undo), assistant, insights, activity,
>    teams, settings/security/privacy/plan, admin, public link page /s/<token>. Command palette and upload dock
>    with resume. Only real API data.
> 2. Build the production image, run it with docker compose, and test the main journeys in a real browser.
> 3. Add vercel.json (proxy /api to Render, SPA fallback) and render.yaml (free Docker service), for a Rs 0 stack:
>    Vercel + Render + Neon Postgres + Backblaze B2 + optional Brevo mail and a free AI key.
> 4. Rewrite README and write the missing docs, push to my private GitHub repo, and guide me through deployment.

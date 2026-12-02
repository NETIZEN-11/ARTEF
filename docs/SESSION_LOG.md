# ARTEF Session Log

Live log of work on this repository (times in IST). Read CURRENT STATE and NEXT STEPS first.

## CURRENT STATE (2026-12-01 20:35 IST)

- Branch `fix/remove-placeholder-data` (fork `Harishrs2006/ARTEF`), merged with the latest
  `NETIZEN-11/main` (98bfea1, compare and RAG pages). PR #4: https://github.com/NETIZEN-11/ARTEF/pull/4
- Checks on the merged branch: 279 backend tests pass, ruff CI gate passes, frontend
  typecheck/lint/33 tests/build pass.
- Local run: open `C:\Users\Harish\ARTEF` (NOT the Desktop copy), run `scripts\start_dev.ps1`:
  API :8000, demo agents :9005/:9006, website :3002. Login `admin`, password =
  `SEED_ADMIN_PASSWORD` in `backend\.env`.
- Local SQLite database migrated to 0005 (a backup of the old file was made first); data kept.
- Final presentation material: `docs/DEMO_VIDEO_SCRIPT.md` (video script) and `docs/VIVA_GUIDE.md`.

## NEXT STEPS

1. Record the final video following `docs/DEMO_VIDEO_SCRIPT.md`.
2. Get PR #4 merged by Nitesh (NETIZEN-11).
3. The venv editable install had been pointed at a second clone on the Desktop
   (`OneDrive\Documents\Desktop\ARTEF`); it is back on `C:\Users\Harish\ARTEF`. Use one copy.

## LOG

- 2026-10-12: PR #1 fix/core-pipeline merged (pipeline, gate, tests, CI, Docker, README).
- 2026-10-21: PR #2 credit both authors merged.
- 2026-10-22: PR #3 feat/demo-polish: real benchmarks, analytics from stored data, runs list
  names and gate, Windows start script; merged NETIZEN-11/main without losing PR #1/#2 work.
- 2026-10-24: Rotated leaked local demo passwords, SECRET_KEY and agent token (local SQLite and
  Docker PostgreSQL). Found and fixed fake features: MCP proxy invented replies, custom
  guardrails unused, security events never recorded, Grafana dashboard with no metrics,
  invented figures on the landing page.
- 2026-11-19 14:00 IST: Committed the 2026-10-24 fixes in 4 commits; merged 34 new upstream
  commits (cloud deployment, demo agent ports 9005/9006, contact admin dialog); no conflicts.
- 2026-11-19 14:15 IST: Aligned local demo ports (dev_setup.py, demo agent default, README,
  local .env and database agents) with start_dev.ps1; removed a cloud admin password hint
  from start_dev.ps1. Added "Seeded Regressions" suite to the local database for the demo.
- 2026-11-19 14:25 IST: Added docs/VIVA_GUIDE.md (project summary, architecture, flow, run
  steps in VS Code, demo script, 40 practice questions) and this log.
- 2026-11-20 IST: Opened PR #4 (fix/remove-placeholder-data) into NETIZEN-11/ARTEF:main; asked in the PR to rotate the cloud admin password.

- 2026-12-01 20:35 IST: Merged 22 new upstream commits (compare/RAG pages, MCP config persistence, streaming,
  MCP protocol forwarding, CLI commands). Combined MCP proxy: real agent forwarding and
  guardrails kept, Nitesh's saved config/stream/protocol kept, canned "Mock response" replies
  removed (generated replies need a real LLM provider). Fixed missing `import json` in cli.py.
  Migrated local DB to 0005. Added docs/DEMO_VIDEO_SCRIPT.md. Login error "Unable to reach the
  ARTEF API" was the backend not running; start_dev.ps1 verified end to end.

- 2026-12-02 11:05 IST: Investigating cloud run 01130d7b (2 tests INCONCLUSIVE, matcher N/A, 0 ms,
  gate FAIL). Matcher N/A + 0 ms means the target call did not complete or scoring threw before a
  matcher ran (scoring_service._inconclusive). Found the Render backend (artef.onrender.com) is
  STALE: no /api/v1/rag routes, and /auth/refresh still requires refresh_token in the body (422 on
  page reload, which logs the user out). upstream/main (98bfea1) has neither problem. Vercel
  frontend is the new version, so frontend and backend are mismatched. Blocked on: reading the
  stored result errors (needs login) and access to the Render service to redeploy.
- 2026-12-02 11:25 IST: Presentation fallback: started the local stack (start_dev.ps1: API :8000,
  agents :9005/:9006, web :3002). Integration UI-flow tests 4/4 pass against live agents. Old
  Jailbreak "Live check baseline" (2026-10-17) deactivated so the demo starts with no baseline
  (backup: backend/artef_dev.backup-20261202-before-demo.db). Use http://localhost:3002 for the demo.


# ATLAS UI Upgrade - Progress

Status: PHASE 2.2 (STATIC QA / PRIORITY A) COMPLETED (2026-12-16). Visual QA BLOCKED (no verified network isolation). Priority B NOT started.
Last updated: 2026-12-16 (Phase A recovery + Phase 2.1 QA-folder review + Phase 2.2 static QA)

## Safeguards in force
- Pre-edit backup: `backups/pre_ui_theme_phase2_20261216_004038/` (app.py, neural_map.py, baseline_uncommitted.diff)
- Pre-edit app.py SHA256 (VERIFIED against backup copy): 0F7049B4E1900E530AC29FDFFA89FF179CB1E85141CE5F5FFACE998EDF154636 (2363 lines, CRLF)
- Current app.py SHA256 (at recovery check): A09FDD9D8499C3DB64CB285BC8C6750253AB857CF0B7027CE159CEFFEDC00D85 (2300 lines)
- Working tree was already dirty before this mission (28 modified + many untracked files); those changes are preserved and NOT part of this mission.
- DO NOT run `normalize_app_ui.py` (hard-coded line numbers; would corrupt app.py).
- Do not reuse `runtime/ui_theme.css` or `runtime/ui_redesign.py`.
- No git commit/push. Dashboard on :8501 not restarted. `.streamlit/config.toml` untouched.
- Trading/Quant logic, Risk Engine, Safety Gate, DB/schema, DRY_RUN and secrets: untouched.

## Decisions (approved)
1. Safety labels bound read-only to real config/safety state; unverifiable -> UNKNOWN / NOT VERIFIED.
2. config.toml NOT modified this phase.
3. Google Fonts import removed; system font stack.

## Phase 1 - Audit: DONE (no files modified)

## Phase 2 / Priority A - DONE (implementation + automated tests)
- [x] Created `atlas/ui/theme.py` (180 lines): DESIGN_TOKENS (colors, surfaces, semantic states, radius, shadow, fonts), build_theme_css(), inject_theme()
- [x] Created `tests/test_ui_theme.py` (8 tests)
- [x] Replaced the inline `<style>` block in app.py (about 65 lines) with `inject_theme()` (call at line 305, import at line 51)
- [x] Google Fonts `@import` removed; system font stack (Inter / IBM Plex Mono only if installed locally); no external requests or url() in CSS
- [x] Reduced Motion: global `prefers-reduced-motion:reduce` (animation/transition/scroll-behavior disabled, agent-tile sweep hidden)
- [x] Responsive breakpoints: 1100 / 900 / 800 / 640 / 560 px
- [x] Native widget styling: stMetric, stDataFrame, stExpander, stAlert, stForm, buttons, inputs/selects, tabs
- [x] Legacy classes preserved (.panel, .agent-tile, .hero-panel, ...) and legacy token aliases kept
- [x] AST syntax check OK for app.py, atlas/ui/theme.py, tests/test_ui_theme.py
- [x] Tests with project `.venv`: `tests/test_ui_theme.py` + `tests/test_neural_map.py` -> 11 passed
      (system Python has no streamlit; always use `.venv`)
- [x] Diff of app.py vs backup reviewed: only the import line and the style-block replacement (+2 / -65)

## Files changed within this mission's scope
- `app.py` (modified: import + inject_theme() replacing inline CSS)
- `atlas/ui/theme.py` (new)
- `tests/test_ui_theme.py` (new)
- `ATLAS_UI_UPGRADE_PROGRESS.md` (this file)
- Not mine (pre-existing): all other modified/untracked files in git status

## Remaining - Priority A
- [ ] Visual QA on an isolated dashboard instance (free port, Production untouched) - NEXT
      Before launching: identify the current instance (PID, listening ports, project path, launch command);
      reconcile the port written as 8051 in one message with the known Production port 8501
      (the earlier check was run against 8501; "8051" was a typo in the report).
- [ ] Fine-tune native widgets after seeing real rendering (spacing, contrast, mobile width)
- [ ] Full-suite regression run (only after Visual QA)
- [ ] Final full git diff review

## Remaining - Priority B (only after A validated)
- [ ] Header + status chips bound read-only to real state (UNKNOWN / NOT VERIFIED when unverifiable)
- [ ] Fix misleading static visuals in app.py markup (e.g. hard-coded green `.safety-state`, always-pulsing live indicators)
- [ ] Lightweight section navigation
- [ ] Card consistency

## Notes
- Production dashboard on :8501 is still running the code it loaded before the change; the new theme appears there only after the owner restarts it.

## Resume instructions
If interrupted: compare app.py to the backup above. Priority A implementation is complete
(`inject_theme()` is in app.py). Continue from "Remaining - Priority A".


## Phase A - State recovery (read-only): DONE
- app.py SHA A09FDD9D...0D85 and backup SHA 0F7049B4...4636 match this file; Git HEAD 720a6af; 28 modified files unchanged vs. record.
- Production: PID 7520 (parent 12996, started 2026-12-15 21:50) listening on 127.0.0.1:8501 = old code. Shared API :8766 PID 3876, :8800 PID 10088. All untouched.

## Phase 2.1 - QA folder review (read-only): DONE
- `_ui_qa_tmp`: 491 files / 7.63 MB (reported earlier: 261 / 2.16 MB).
  Origin of the growth: 261 code files (ALL SHA-identical to the main tree) + `qa_out` 226 files (217 = fresh Chrome profile created 01:02, 9 = logs/results/2 tiny html) + `qa_tools` 3 + `sitecustomize.py` 1.
- No DB, runtime data, keys or Production data. Chrome Login Data / Cookies are default-empty sized. Two secret-pattern hits are placeholders and also exist in the main tree (.env.example APP_SECRET, docs/GEMINI_PILOT.md GEMINI_API_KEY).
- Nothing deleted or changed in the QA folder.
- Isolation evidence (from the earlier session): Python in-process guard 23/23 PASS (NOT a security boundary); Chrome test 6 of 9 FAIL (public hosts / other loopback port not confirmed blocked). Windows Sandbox not installed; Hyper-V not verifiable without Admin; firewall outbound default is not blocking.
  => The dashboard was NOT run. Visual QA remains BLOCKED.

## Phase 2.2 - Static QA (Priority A): DONE
Backup: `backups/pre_ui_static_qa_phase22_20261216_012428/` (app.py, theme.py, neural_map.py, neural_scene.py, test_ui_theme.py, test_neural_map.py, test_neural_scene.py; the last one was rebuilt afterwards and its SHA verified = BDD2CC44...6E36).

| File | SHA before | SHA after |
|---|---|---|
| atlas/ui/theme.py | 5888834206...F0B256 | 2EC8F62EF0...21D80A |
| atlas/ui/neural_scene.py | FDE8D1D083...09A | 5727507622...19507 |
| tests/test_ui_theme.py | 42EF944AA7...2B3B | ECF1D7B0E3...123D6 |
| tests/test_neural_scene.py | BDD2CC449E...C56E36 | 9C750EF713...2E94D9 |
| app.py, neural_map.py | unchanged (A09FDD9D..., CF33ABD9...) | unchanged |

Audit result (12 items):
1. Token consistency / missing variables: 0 undefined `var(--x)`; 5 legacy tokens unused (kept as aliases). 23 hard-coded hex colors in component CSS are not tokenised (DEFERRED, low risk).
2. Duplicate rules: only 5 grouped-selector pairs (font-family group + specific rule) - intentional, not changed.
3. Contrast: all text/state tokens >= 4.5:1 on bg/raised/surface (min 5.56). FINDING: control borders (line-strong 1.87:1) < 3:1 -> new token `control-border` #5A7592 (4.07 on bg, 3.62 on surface) used for buttons and legacy input borders.
4. Typography: 8-9px fonts raised to 10px in theme.py (9 declarations). Inline CSS in neural_map.py / neural_scene.py still has 9px labels (REMAINING).
5. Responsive/overflow: <=640px markdown tables scroll inside their own box; <=560px `.stage-foot` wraps.
6. Reduced Motion: CSS covered. FINDING: neural_scene.py 3D loop (iframe, JS) ignored it -> now honours `prefers-reduced-motion` (time-based rotation/pulse frozen, rings static; manual orbit/zoom still works).
7. Accessibility: 3D canvas now has role="img" + aria-label; SVG map already had roles/labels; global :focus-visible ring exists.
8. External dependencies: none (no @import/url()/CDN; THREE bundle is embedded locally; only http literal is the loopback Shared API URL and the SVG namespace).
9. Native widgets: FINDING: installed Streamlit 1.67.0 frontend contains ZERO `baseweb` strings (requirements allow >=1.40,<2). Legacy `[data-baseweb=...]` selectors (select, input, textarea, popover, tabs) are therefore INERT on 1.67. Added verified `button[data-testid^="stBaseButton-secondary|primary"]` selectors next to the legacy ones. NOT changed (cannot be verified without a rendered DOM): inputs, selects, tabs. Tab underline will use Streamlit's own primaryColor; `.streamlit/config.toml` has no [theme] (config deliberately untouched, decision #2) -> OWNER DECISION.
10. Legacy class compatibility: all 22 legacy classes still present (tested).

Tests (real results):
- UI set (theme, neural_map, neural_scene, local_dashboard_config, equity_curve, live_scan_state, timezone, validation_panel(+render), paper_trading_panel): 41 passed.
- Full suite on an ISOLATED COPY (`C:\Users\Public\atlas_fullsuite_copy`, no .git/.venv/runtime/data/.env/DB; cwd = copy; dead-proxy env, NOT a security boundary): 856 passed in 23.3 s, 0 failed, 0 skipped.
- Ruff check + format --check on the 4 changed files: clean.
- A pytest atexit PermissionError on %TEMP%\pytest-of-pc cleanup appeared once (Windows ACL; not a test failure).

Production status (re-checked after Phase 2.2): PID 7520 still on :8501 (old code), :8766 PID 3876, :8800 PID 10088 unchanged. Nothing restarted. runtime/ last write 00:53 (before any of this work).
Visual QA: BLOCKED. No dashboard was started in this phase.
Created outside the project (not deleted, per no-delete rule): `C:\Users\Public\atlas_static_audit{,2,3,4}.py`, `apply_phase22_edits.py`, `atlas_fullsuite_copy\`.

## Next: Phase 2.3 - Priority B (not started)
Candidates already found in app.py (hard-coded / misleading): `BUILD 0.1.0` (line ~316), always-pulsing `.live-pill` (~671), `ATLAS PROTECTED` + green `.safety-state` (~708, ~765), static `LOCKED` rows (~710, ~766), pulsing `.agent-state i` / `.agent-tile:after` sweep, hero tag `LIVE RESEARCH` (~686). Line ~244 already reads `_shared_safety` for LOCKED/UNSAFE.


## Phase 2.3 - Priority B (implementation): DONE (2026-12-16)
- Pre-edit backup: `backups/pre_ui_phase23_20261216_014244/` (app.py, theme.py, status.py, test_ui_theme.py, test_ui_status.py). Backup SHA for app.py baseline: A09FDD9D8499C3DB64CB285BC8C6750253AB857CF0B7027CE159CEFFEDC00D85.
- `atlas/ui/status.py` is now wired into app.py. Status chips derive from local settings, shared API health/safety, last scan, data-quality gate, scan age, configured provider and APP_VERSION. Missing evidence displays UNKNOWN / NO SCAN / DEGRADED / AGE UNKNOWN rather than invented health.
- Header no longer displays fixed BUILD 0.1.0 or an always-amber live dot. A compact read-only status row and section navigation were added.
- Auto-analysis chip now reflects the actual toggle and selected interval; no permanently pulsing AUTO RESEARCH indicator.
- Safety and system cards now use `safety_card_html()` / `panel_html()` and actual status values. Removed hard-coded ATLAS PROTECTED, PROTECTED, EXCLUDED, NOT READ, DEVELOPMENT, OKX PUBLIC and static LOCKED presentation claims.
- Hero tags no longer claim LIVE RESEARCH or PUBLIC FEED; provider is labelled as configured/identified feed (`FEED: ...`).
- Added `atlas_last_scan_epoch` as presentation metadata on successful scan to calculate scan age. Trading/risk calculations and execution pathways were not changed.
- Theme gained responsive section navigation, semantic status chips and state colors. Small 9px UI labels in neural_map.py and neural_scene.py were raised to 10px.
- Neural visualization core state now says DATA QUALITY PASS / DATA QUALITY BLOCKED; pre-scan state says AWAITING SCAN. This avoids conflating a passing data-quality gate with continuous/live activity. Existing specialist route animation still represents returned specialist evidence only.

## Phase 2.3 - Verification
- Targeted UI/regression tests: `36 passed in 1.73s` (theme, status, neural map, neural scene, local dashboard config).
- Full test suite: `870 passed in 23.13s` on fresh isolated copy `C:\Users\Public\atlas_fullsuite_phase23_final_20261216` (291 files; no `.env`, database, runtime, or key/certificate files copied). Dead-proxy environment was used to discourage accidental network use; this is NOT a network security boundary. The dashboard itself was not launched.
- Ruff check: all selected changed files passed.
- Ruff format check: 7 selected UI/test files passed. `app.py` was intentionally not whole-file formatted because it contains pre-existing formatting differences outside this UI task; no broad formatting rewrite was applied.
- Python compileall: passed for app.py, theme/status/neural UI modules and related tests.
- Static source audit: no remaining hard-coded `ATLAS PROTECTED`, `PROTECTED`, `LIVE RESEARCH`, `OKX PUBLIC`, `DEVELOPMENT`, `EXCLUDED`, `NOT READ`, `BUILD 0.1.0`, or `live-pulse` labels in app.py.

## Production / Git / outstanding gates
- Production remains untouched: 127.0.0.1:8501 PID 7520; Shared API 127.0.0.1:8766 PID 3876; 127.0.0.1:8800 PID 10088. All three listeners rechecked. Production dashboard has NOT been restarted and still serves the previously loaded code.
- Git HEAD remains `720a6af`; no commit, push, reset, clean, revert or stash was performed. Working tree currently reports 205 status rows; an earlier report recorded 203, and the two-row difference has not been reconciled. All existing dirty files were preserved.
- Visual QA remains BLOCKED: Windows Sandbox / verified VM / OS-level outbound isolation is not available. No dashboard instance was launched, no screenshots were fabricated, and no production process was restarted.
- Remaining owner gate: provide a verified isolated VM/Sandbox or authorize administrator-assisted OS-level network isolation before browser-based Visual QA. Until then, responsive and visual rendering are not certified from screenshots.


## Final verification after provider-label hardening
- Provider display now distinguishes `CONFIGURED: <provider>` when no successful scan exists from the provider identifier recorded by the latest successful scan. This avoids presenting configuration as evidence of an active feed.
- Updated provider-status test; targeted suite remains `36 passed in 1.69s`.
- Final full-suite rerun on fresh isolated copy `C:\Users\Public\atlas_fullsuite_phase23_final2_20261216`: `870 passed in 24.97s`, exit code 0.
- Final Ruff check passed; 7 selected UI/test files passed Ruff format check. `compileall` passed.
- Final SHA256: app.py `0298ADEF6D2C071FD9C8FEE0696429389113A6F65B7EE681021CF06CA3A96721`; theme.py `2E41836488DA65BFF3B14CB9B04890F8651F153249FD00A02597124A628344FE`; status.py `706297982830EB832472266521344C5EE11BD7A4A1A934499506A80778F9B3FF`; neural_map.py `41216A3AD9B56880837D155FC5AC3DE8AD593E5E03A4082C8F5E143979904BF1`; neural_scene.py `D07D1D7DE82C5Cdd50144C2AC32677B9483E0C043C8421ED9B6720978906EB27`.
- Final listener recheck: :8501 PID 7520, :8766 PID 3876, :8800 PID 10088. No services restarted or stopped. Git HEAD `720a6af`; 205 status rows; no commit/push.


## Phase 2.4 - Fail-closed status audit and stale animation cleanup (2026-12-16)
- Found a safety-display edge case: local `LIVE_TRADING_ENABLED=false` previously rendered EXECUTION LOCKED in green even when the Shared API safety flag could not be read. This was too optimistic for an institutional dashboard.
- Updated `execution_status()` so green LOCKED is shown only when both local and Shared API live-trading flags are explicitly false. If either source is unknown, the chip now displays `LOCAL LOCKED | API UNKNOWN` or `API LOCKED | LOCAL UNKNOWN` in warning state; if either flag is true, it remains UNSAFE/red.
- Removed unused CSS for `.live-pill`, `.live-pulse`, `.agent-tile`, their pulse/sweep keyframes, `.dot`, `.agent-grid`, and unused responsive rules. These selectors had no Python/HTML call sites, but could visually imply live activity if reintroduced accidentally.
- Added regression tests for fail-closed execution status and absence of unused activity animation selectors.
- Phase 2.4 backup: `backups/pre_phase24_status_failclosed_20261216/`. It contains pre-phase24 `status.py`, `test_ui_status.py`, `theme.py`, and `test_ui_theme.py`; theme/test baseline was taken from the phase23 isolated copy. Hashes are recorded in the backup verification output.

## Phase 2.4 - Verification
- Targeted UI/regression tests: `37 passed in 1.72s`.
- Full test suite on fresh isolated copy `C:\Users\Public\atlas_fullsuite_phase24_20261216` (291 files; zero DB files and zero key/certificate/secret files copied): `871 passed in 21.80s`, exit code 0.
- Ruff check passed on app.py, theme/status/neural UI modules and related tests.
- Ruff format check passed on 7 selected UI/test files.
- Python compileall passed.
- Final Phase 2.4 SHA256: app.py `0298adef6d2c071fd9c8fee0696429389113a6f65b7ee681021cf06ca3a96721`; theme.py `5ba5ab909b335f44a19eb9e887081291609d9f78f02d780f7087674b6363d320`; status.py `6f8f9f1fac64bfa9f147bec068f8cec44d1c8f9f1b8966c83287df57fc7c1c6f`; test_ui_theme.py `e76050839dc5e15a3c4a46dcf6d085a3bf17cb26264504244c630e47d4decfeb`; test_ui_status.py `e83542e283f10e12bb24303d8165463079183a93114dbca6d1e6886544e7aa6f`.

## Visual QA environment recheck
- `WindowsSandbox.exe` absent; Windows feature `Containers-DisposableClientVM` Disabled; `Microsoft-Hyper-V-All` Disabled; `VirtualMachinePlatform` and WSL enabled.
- WSL reports Ubuntu `Installing`; Docker CLI exists but Docker Desktop engine is not running. No verified isolated VM/container is currently ready.
- The current machine has multiple active Atlas/APEX/ChartAnalyzer Python services using the base Python interpreter. A machine-wide or base-interpreter outbound firewall block would disrupt live collectors/APIs and is therefore rejected. Chrome is also already running for the user's desktop session; a global Chrome firewall block would interfere with it. No firewall rules were changed.
- Dead-proxy variables used for pytest are only a test convenience, not an OS security boundary. No dashboard process was launched, no screenshot was claimed, and no Visual QA is certified.

## Production / Git recheck
- Production dashboard :8501 PID 7520; Shared API :8766 PID 3876; :8800 PID 10088. All remain running; no service was stopped or restarted.
- Git HEAD remains `720a6af`; `git status --short` remains 205 top-level rows (28 modified files plus pre-existing untracked directories/files); no commit/push/reset/clean/stash/revert.
- Note: expanded `git status --short --untracked-files=all` shows 795 file-level rows because untracked directories expand to their contents; this is not a 795-file change count. The earlier 203-vs-205 report cannot be reconstructed without the historical Git status snapshot; current count is stable at 205.
- Remaining gate: browser-based Visual QA requires a dedicated Windows Sandbox/VM or a narrowly scoped, non-disruptive process-isolation design. Do not use a firewall rule against the shared base Python or the user's active Chrome. Production restart remains a separate explicit approval gate.


## Phase 2.5 - Responsive hardening and final static preview (2026-12-16)
- Static browser preview of the stylesheet exposed a narrow-width overflow risk in the fixture layout. Hardened the theme with global `box-sizing:border-box`, zero body margin, bounded/min-width-safe block container, topbar, chips, navigation, hero and command cards, and safe text wrapping. No trading code changed.
- Added a regression assertion for border-box sizing. Targeted UI suite remains `37 passed` (latest run 1.33s).
- A static HTML fixture (no market data, no app imports at runtime, no API calls) was rendered by headless Chrome at desktop/tablet/mobile nominal window sizes. Desktop/tablet renders are usable for stylesheet inspection. Mobile emulation is NOT certified: Chrome reported `window.innerWidth=500` while the requested screenshot width was 390, so the captured 390px image is a crop rather than a trustworthy 390 CSS-pixel viewport. Do not claim mobile visual QA complete from this fixture.
- Static preview artifacts are outside the repository under `C:\Users\Public\atlas_ui_static_preview_20261216`, `..._v2_20261216`, `..._v3_20261216`, and `..._v4_20261216`. They are illustrative fixtures only, not the running Streamlit application and not live data.
- Final full-suite rerun after responsive hardening: `871 passed in 22.38s`, exit code 0, on fresh isolated copy `C:\Users\Public\atlas_fullsuite_phase24_final_20261216` (291 files; zero DB files and zero secret/key/certificate files copied).
- Final Ruff check passed; 7 selected UI/test files passed Ruff format check; compileall passed.
- Final hashes after responsive hardening: app.py `0298adef6d2c071fd9c8fee0696429389113a6f65b7ee681021cf06ca3a96721`; theme.py `953d967ae0d509c17e9fbdf3ee4609261d4fd694e863f7c6bdaf73d5beaa4527`; status.py `6f8f9f1fac64bfa9f147bec068f8cec44d1c8f9f1b8966c83287df57fc7c1c6f`; test_ui_theme.py `b3c6a00f9290464a7583d9642621966a458ef846d4b532f91d04f092d29789e7`; test_ui_status.py `e83542e283f10e12bb24303d8165463079183a93114dbca6d1e6886544e7aa6f`.
- Final production/Git recheck: :8501 PID 7520, :8766 PID 3876, :8800 PID 10088; Git HEAD `720a6af`; `git status --short` 205 rows. No service restart/stop, no commit/push.


## Phase 2.6 - Independent verification checkpoint (2026-12-16)
- Re-ran `git diff --check`: exit code 0. Git emitted only existing LF/CRLF working-copy warnings; no whitespace errors.
- Re-ran targeted UI tests from the repository `.venv`: `27 passed in 1.18s`; Ruff check passed. The earlier Phase 2.5 log recorded 37 targeted tests; the current checkout's exact targeted invocation collects/passes 27. Treat this latest direct run as the current count rather than assuming the historical count is still reproducible.
- Re-ran the full test suite in the existing sanitized isolated copy `C:\Users\Public\atlas_fullsuite_phase24_final_20261216`, using the project virtualenv interpreter and dead-proxy / dry-run environment: `871 passed in 18.97s`, exit code 0.
- Rechecked Windows Sandbox: `Containers-DisposableClientVM` remains Disabled. No optional feature was enabled and no restart was initiated.
- Rechecked runtime processes: Streamlit launcher PID 12996 / worker PID 7520 on :8501; Shared API PID 3876 on :8766; service PID 10088 on :8800. All remain running and untouched.
- Git remains at `720a6af`, `git status --short` reports 205 rows. No reset, clean, stash, commit, push, service stop, or restart was performed.
- Visual QA remains blocked pending a dedicated isolated browser environment. The running dashboard still serves the previously loaded process; updated UI code has not been deployed to the running dashboard.

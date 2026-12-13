# WebGamePlay Construction (Harbor)

Offline Harbor evaluation environments for browser games built around one game-agnostic 10-tool GUI MCP server (`mcp-server/`), `separate`-container HMAC-signed programmatic verifiers, automated dual-end checks, and idle-free annotated gameplay recording.

- **Primary task**: Y8 **Rubik's Cube 3D** ([`y8-rubiks-cube-3d/`](y8-rubiks-cube-3d/)): Unity 2017.4 WebGL 3D continuous-drag puzzle
- **Cross-game generalization (Bonus 2)**: **Canvas Sokoban 2D** ([`canvas-sokoban/`](canvas-sokoban/)): HTML5 2D pure-keyboard puzzle reusing the exact same MCP schema (canonical `tools/list` SHA-256 `886bd7ad8d476b2a`)
- **Scalable pipeline (Bonus 1)**: [`scripts/build.sh`](scripts/build.sh), [`scripts/scaffold_game.py`](scripts/scaffold_game.py), [`scripts/sync_mcp.sh`](scripts/sync_mcp.sh), [`scripts/audit_pipeline.py`](scripts/audit_pipeline.py), [`.github/workflows/ci.yml`](.github/workflows/ci.yml)

---

## Results & Recordings

### Verified Controls & Live Trials (`verifier.environment_mode = "separate"`, `hmac_verified = true`, `manifest_hmac_verified = true`)

| Task | Agent / Model | Reward | Runtime | Evidence Summary | Recordings & Artifacts |
| --- | --- | --- | --- | --- | --- |
| `y8-rubiks-cube-3d` | `oracle` (pure-GUI visual + 12-way Thistlethwaite) | **`1.0000`** | 5m 54s | `12/48` (`55977e4593b0c9d3`, random scramble) -> `48/48`, `6/6` faces, `43` turns, `92/120` actions, `randomInter=36` | [annotated.mp4 (3.03 MB)](verification/separate_controls/y8-rubiks-cube-3d_oracle/gameplay_annotated.mp4) · [harbor_result](verification/separate_controls/y8-rubiks-cube-3d_oracle/harbor_result.json) · [reward_details](verification/separate_controls/y8-rubiks-cube-3d_oracle/reward_details.json) |
| `canvas-sokoban` | `oracle` (pure-GUI visual BFS) | **`1.0000`** | 54s | `3/3` levels solved live from `/frames/latest.png` (random $D_4$ transforms), `50` actions (`49` optimal moves + start) | [annotated.mp4 (202 KB)](verification/separate_controls/canvas-sokoban_oracle/gameplay_annotated.mp4) · [harbor_result](verification/separate_controls/canvas-sokoban_oracle/harbor_result.json) · [reward_details](verification/separate_controls/canvas-sokoban_oracle/reward_details.json) |
| `y8-rubiks-cube-3d` | `nop` | **`0.0000`** | 48s | Zero-progress baseline, `hmac_verified=true`, `manifest_hmac_verified=true`, `artifacts_check ok=true` | [annotated.mp4](verification/separate_controls/y8-rubiks-cube-3d_nop/gameplay_annotated.mp4) · [harbor_result](verification/separate_controls/y8-rubiks-cube-3d_nop/harbor_result.json) |
| `canvas-sokoban` | `nop` | **`0.0000`** | 38s | Title-screen zero baseline, `hmac_verified=true`, `manifest_hmac_verified=true`, `artifacts_check ok=true` | [annotated.mp4](verification/separate_controls/canvas-sokoban_nop/gameplay_annotated.mp4) · [harbor_result](verification/separate_controls/canvas-sokoban_nop/harbor_result.json) |
| `y8-rubiks-cube-3d` | `claude-code` (`claude-opus-5-5`) | **`0.0000`** | 42m 0s (2400s timeout) | `30` GUI actions (`7` valid slice turns, `0` restarts, random scramble `051b903f7de8ff58`), `4/48 -> 7/48 peak -> 4/48`, `46.33s` video (vs `52.20s` virtual time, `51.8x` vs agent wall), `$9.85` | [annotated.mp4 (1.77 MB)](runs/y8-rubiks-cube-3d_claude-opus-5-5_separate/gameplay_annotated.mp4) · [trajectory](runs/y8-rubiks-cube-3d_claude-opus-5-5_separate/trajectory.json) · [reward_details](runs/y8-rubiks-cube-3d_claude-opus-5-5_separate/reward_details.json) |
| `canvas-sokoban` | `claude-code` (`claude-opus-5-5`) | **`1.0000`** | 5m 47s | `3/3` levels cleared under random $D_4$ transforms in `50` GUI actions (`49` optimal moves `4/17/28` + start, `0` deadlocks), `20.73s` video (vs `22.41s` virtual time, `13.7x` vs `284.90s` agent wall), `$1.10` | [annotated.mp4 (308 KB)](runs/canvas-sokoban_claude-opus-5-5_separate/gameplay_annotated.mp4) · [trajectory](runs/canvas-sokoban_claude-opus-5-5_separate/trajectory.json) · [reward_details](runs/canvas-sokoban_claude-opus-5-5_separate/reward_details.json) |

*(Full 8-run live trial log, video metrics, and failure analysis are in [Section 6](#6-verification-live-trials-and-failure-analysis-bonus-3).)*

### Quick Reproduction

Requires Docker Compose v2 (`>= 2.35` for `harbor lint`, `>= 2.32` for builds/runs) and **Harbor `>= 0.28.0`**:

```bash
# 1. Clean-checkout build (generates 0600 per-task tokens, syncs mcp-server, builds all images)
./scripts/build.sh

# 2. Run Harbor reference controls (separate verifier mode; default agent = oracle)
harbor run -p ./y8-rubiks-cube-3d -o ./jobs
harbor run -p ./canvas-sokoban -o ./jobs

# 3. Run offline CI checks + full Docker dual-end / strict-offline / alt-seed / anti-cheat suite
python3 scripts/gen_verifier_tokens.py --check && python3 dev-tests/test_scoring_invariants.py && python3 scripts/audit_pipeline.py
python3 dev-tests/run_self_checks.py
```

Live Claude Code trial:

```bash
export ANTHROPIC_API_KEY="sk-ant-..." CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
harbor run -p ./y8-rubiks-cube-3d -a claude-code -m anthropic/claude-opus-5-5 -o ./jobs
```

---

## 1. Architecture and Trust Boundary

Coding harnesses (`claude-code`, `codex`, `opencode`) have shell access inside `main`. Each task isolates the untrusted agent, trusted game runtime, and final scorer across three containers (`verifier.environment_mode = "separate"` in `task.toml` + `environment/docker-compose.yaml`):

```mermaid
flowchart LR
    subgraph Main["main (Untrusted Agent, non-root UID 1000)"]
        H["Coding Harness"]
        F["/frames (read-only)"]
    end

    subgraph Runtime["game-runtime (Trusted Sidecar, internal:true offline net)"]
        MCP["GUI Game MCP :8000/mcp"]
        VER["Verifier API 127.0.0.1:8001 (Bearer + HMAC)"]
        COL["[[verifier.collect]] snapshot_verifier.py"]
        CHR["Headless Chromium + Virtual Clock + Seeded PRNG"]
        WEB["Static Assets 127.0.0.1:8080"]
        REC["Dual-Track Recorder (annotated + raw MP4)"]
        ADP["Read-Only Adapter (Unity IL2CPP / Canvas)"]
    end

    subgraph Verifier["verifier (Separate Container, python:3.12-slim-bookworm)"]
        T["test.sh -> python3 -I -S verify.py"]
        OUT["/logs/verifier/reward.txt + artifacts"]
    end

    H <-->|"GUI primitives + JPEG (game-internal)"| MCP
    H -.->|"read-only PNG"| F
    MCP --> CHR
    CHR <-->|"127.0.0.1"| WEB
    CHR --> F
    CHR --> REC
    CHR --> ADP
    COL -->|"after main stops"| VER
    VER --> ADP
    VER --> REC
    COL -->|"[[artifacts]] HMAC-signed bundle"| T
    T -->|"atomic write"| OUT
```

### Security Controls

| Threat | Mitigation |
| --- | --- |
| Reading game assets or attaching to CDP from `main` | Assets and Chromium live only inside `game-runtime`; static HTTP binds `127.0.0.1:8080`; no CDP port exposed; `environment/.dockerignore` excludes `runtime/`. |
| Calling verifier endpoints or dev fixtures from `main` | Verifier API binds `127.0.0.1:8001` (`VERIFIER_HOST=127.0.0.1`) with Bearer auth (`401` unauth); `ENABLE_DEV_FIXTURES=0` in production (`404`). |
| Tampering with reward outputs or collected bundles | `verifier.environment_mode = "separate"` runs `verify.py` after `main` stops and `verifier_dir` is cleared; `main` runs as non-root `agent` (UID 1000). Both `evaluation.json` and `artifacts_manifest.json` carry a fresh per-instance `trial_nonce` and `hmac_sha256` keyed by gitignored `0600` `verifier.token` (`VERIFIER_TOKEN` env override supported), cryptographically binding reward, `telemetry.json`, and `gameplay_annotated.mp4`. `verify.py` verifies both HMACs and `trial_nonce` parity, clears pre-existing `LOG_DIR` entries (rejecting symlinked dirs), strips `hmac_sha256` from persisted outputs, and writes atomically (`mkstemp` + `fsync` + `os.replace`). |
| Hijacking `verify.py` via env, imports, or proxy | `test.sh` invokes `/usr/local/bin/python3 -I -S`; `verify.py` disables proxies (`ProxyHandler({})`) and rejects duplicate JSON keys and `bool`-as-number values. |
| External network / ad SDK leakage | Three layers: Docker `game-internal` (`internal: true`), Playwright `page.route()` blocking non-local hosts, and `index.html` XHR/fetch/`window.open` guards (`blocked_external_count = 0`). |
| Supply-chain drift or OOM under fleet schedulers | Immutable `@sha256:` image digests (`python:3.12-slim-bookworm`, `node:22-bookworm-slim` multi-stage copy for `node`/`npm` + `procps` giving ~15s agent setup, `playwright/python:v1.50.0-noble`), pinned pip versions, and Compose limits (`main` `1.5 CPU / 2048m`, `game-runtime` `2.0 CPU / 3584m + 512m shm`) aligned within `task.toml` (`cpus = 4`, `memory_mb = 6144`, `storage_mb = 10240`). |

### Repository Layout

- `mcp-server/`: Modular GUI Game MCP server (`tools.json`, `pyproject.toml`, `gui_game_mcp/{clock_shim.js,config.py,main.py,server.py,snapshot_verifier.py}`):
  - `core/`: `session.py` (browser lifecycle), `actions.py` (`ActionPhase` + schema validation), `budget.py` (`BudgetTracker`), `executor.py` (single-path input dispatch + `finally` budget commit), `clock.py` (`VirtualClockController`)
  - `games/`: `base.py`, `rubiks/{probe,geometry,validation,state,scoring,adapter}.py` (explicit `RubiksPhase` state machine + single verifier pipeline), `sokoban/{geometry,validation,adapter}.py`
  - `recording/`: `recorder.py`, `overlay.py`, `encoder.py`
  - `verification/`: `integrity.py`, `evidence.py`, `settlement.py`
- `y8-rubiks-cube-3d/` & `canvas-sokoban/`: Self-contained Harbor packages (`instruction.md`, `task.toml`, `environment/`, `solution/solve.sh`, `tests/{Dockerfile,test.sh,verify.py}`).
- `dev-tests/`: Domain-organized unit suites (`tests/{test_rubiks_scoring_and_state,test_rubiks_evidence_integrity,test_sokoban_verifier,test_mcp_session_budget_and_recording,test_verifier_security_and_pipeline}.py`, invoked via `test_scoring_invariants.py`), MCP smoke test (`mcp_smoke_test.py`), and end-to-end Docker dual-end/offline/security suite (`run_self_checks.py`).
- `scripts/` & `.github/workflows/ci.yml`: `build.sh`, `gen_verifier_tokens.py`, `sync_mcp.sh`, `scaffold_game.py`, `audit_pipeline.py`, and offline CI workflow.
- `verification/separate_controls/` & `runs/`: Archived `separate` NOP/Oracle control bundles and live `claude-code` trials with SHA-256 `ARCHIVE_MANIFEST.json` inventories.

---

## 2. Asset Provenance, Offline Adaptation, and Deterministic Scrambles

- **Upstream provenance**: Y8 Rubik's Cube 3D (`https://www.y8.com/games/rubik_s_cube_3d`, Konggames Unity `2017.4.32f1` WebGL `asm.js` + IL2CPP). All 17 files under `Build/` and `TemplateData/` (6.91 MB) are byte-identical to upstream; 21/21 entries verified in [`ASSET_MANIFEST.json`](y8-rubiks-cube-3d/environment/runtime/game-assets/ASSET_MANIFEST.json).
- **Offline patches (from IL2CPP `global-metadata.dat` inspection)**:
  1. **External audio deadlock**: `Controll.<loadAudio>` fetches two dead `testrubikbuild.ucoz.ru` URLs while `randomize()` blocks in `Loading ("Wait...")` until both handles resolve. `index.html` and Playwright `page.route()` fulfill both from `/offline-audio/` in <1 ms (`blocked_external_count = 0`).
  2. **Viewport, popup & MIME hardening**: `window.open` is stubbed, canvas is fixed at `1024x768`, `.unityweb` gzip files are served as `application/octet-stream` without `Content-Encoding: gzip` (`Cache-Control: no-store`), and `console.log` is wrapped before `UnityLoader.js` to capture read-only `Save: ...` lines from `CubeRubik.SaveGame()`.
- **Trial isolation & per-trial seeded scrambles**: Every trial starts fresh containers and browser contexts with no persistent cookies/`localStorage`/`/idbfs`. By default (`GAME_SCRAMBLE_SEED=random`), each trial draws a fresh unpredictable Rubik's scramble or non-identity $D_4$ Sokoban orientation so fixed-action blind replays fail out of the box. For reproducible cross-model A/B evaluation, pass an integer seed (`GAME_SCRAMBLE_SEED=20260401` or `20260402`): `clock_shim.js` derives a deterministic epoch (`1700000000000` for `20260401`, a deterministic 32-bit hash offset modulo 1 year [`31,536,000` 1-second slots] for other seeds) and pins `Date.now()` / `_time(0)` to `BASE_EPOCH_MS` during cold boot (`!engaged`) so startup jitter cannot shift `UnityEngine.Random`.
  - Fixed seed `20260401` deterministically produces $SO(3)$-canonical `state_hash = bd3af9a21389c73d` (`10/48` aligned movable stickers across 4 independent cold starts including `BOOT_WAIT_MS=3500`).
  - Alt seed `20260402` deterministically produces `0b2b5bff5255807f`; fixed-coordinate blind replay fails (`0.0000`) while the pure-GUI visual oracle solves (`1.0000`).

---

## 3. Programmatic Verifier and Scoring Design

### 3.1 Native Runtime Probing, Explicit State Machine & Post-Scramble Baseline

`games/rubiks/` enforces one single verifier pipeline (`probe -> validate -> state transition -> score -> EvaluationResult`) over an explicit `RubiksPhase` state machine (`BOOT -> MENU -> SCRAMBLING -> PLAYING -> WON`, restart cycle `PLAYING -> MENU/SCRAMBLING -> PLAYING`, and absorbing `ERROR` on any non-transient evidence corruption or probe failure). `probe.py` reads Unity IL2CPP memory read-only without binary patching or VLM judging:
- `Creator.state` (`0=Creating`, `3=Loading`, `1=Gaming`, `2=Win`), `Creator.time`, `CubeRubik.TestWin()`, per-face `CubeRubik.TestWinOne(tag)`, and `CubeRubik.SaveGame(size)`.
- Applying Unity's intrinsic `Y-X-Z` rotation matrix $R_y(e_y) R_x(e_x) R_z(e_z)$ reconstructs all 54 stickers' outward face normals, quotiented by the 24 proper cube rotations in $SO(3)$ so camera orbits and whole-cube `Flip` preserve `state_hash` (`valid_move_count == 0`).
- **Engine-exact baseline capture**: An in-page `requestAnimationFrame` watcher reads `Controll` via `Object.FindObjectsOfType(typeof(Controll))` and latches `(M_init, F_init)` on the exact `Gaming (1)` frame where `Controll.isLock` transitions `true -> false` after all `RandomInter = 12 * size = 36` scramble turns finish and all 26 cubies are 90-degree snapped (`baseline_game_time_sec ~ 0.17-0.21s`). `validate_baseline_evidence()` strictly requires `random_inter == 12 * size`, `saw_post_gaming_unlock == True`, `loading_locked_frames >= 1`, and `game_time >= 0.075s`.

### 3.2 Fixed-Denominator Scoring (`[0.0, 1.0]`) & Anti-Exploit Design

$$\Delta = 0.50 \cdot \frac{M_{\text{cur}} - M_{\text{eff}}}{48.0} + 0.40 \cdot \frac{F_{\text{cur}} - F_{\text{eff}}}{6.0}$$

$$\text{reward} = \begin{cases} 1.0 & \text{verified native Win (latched for trial remainder)} \\ \min\big(0.8999,\ \text{round}(\max(0.0,\ \Delta),\ 4)\big) & \text{active } 3\times 3\times 3,\ \text{valid\_move\_count} \ge 1,\ \Delta > 0 \\ 0.0 & \text{otherwise} \end{cases}$$

- **Fixed capacity denominators (`48.0`, `6.0`)**: Translation-invariant marginal gain across scrambles (avoids the `(48 - M_init)` restart slope-amplification exploit). Partial faces $F_{\text{cur}}$ use exact 3D `geometry_solved_faces` to avoid an upstream Unity `TestWinOne` `int x0 = -1` false positive on 180-degree turns (e.g. `D2`), while full `Win (1.0)` requires both native `TestWin() == True` (`6/6`) and geometric `6/6`.
- **Combined clamp, UI-exit preservation & restart floor**: Sticker and face deltas sum before clamping at `0.0`. Accidental late exits to menu/UI preserve the last settled active board's verified score without enabling random-walk peak harvesting; mid-trial restarts reset `valid_move_count` (keeping `total_valid_move_count` cumulative) and floor the new baseline at `M_eff = max(M_new, M_first)`.
- **Win lock-in & virtual-time mid-restart settle**: Verified native `Win` latches `1.0` permanently. Live `evaluate()` settles in-flight rotations/locks with an `8.0s` virtual-time budget (`25s` wall cap) and returns `healthy=True` (`restart_in_progress` / `rotation_in_progress_at_timeout`) if genuinely locked with valid non-lock evidence rather than falsely reporting a `503` infra error.
- **Sokoban fixed denominator & exact BFS deadlock gate**: Each cleared level awards `1/3`, plus `0.7 / 3 * max(0, cur - base) / total_boxes` on the active level only when `is_sokoban_solvable()` (`max_states=250,000`, covering Level 3's 82,628 reachable states in ~35 ms) proves solvability. Deadlocked boards receive `0` active-level credit.

### 3.3 Fail-Closed Evidence Integrity, Delivery Check & Preemption

- **Fail-closed separation of zero progress vs corrupted evidence**:
  - `games/rubiks/{validation,state,adapter}.py`: enforces strict pre-cast types, 26 distinct outer-shell cubie IDs, coordinate bounds and hollow-interior/snapped structural validity, 90-degree Euler snap & outward normals, all 6 `TestWinOne` probes, native-vs-geometry consistency (`ocf_possible_faces`), complete scramble/unlock proofs (`random_inter == 12 * size`, `saw_post_gaming_unlock == True`, `loading_locked_frames >= 1`), premature active-frame rejection (`game_time < 0.075s` or `phase != PLAYING`), restart re-anchoring across all non-Gaming UI states (`0, 3, 4, 5`) or `Creator.time` resets (blocking direct `Win` without a new-attempt baseline), and MCP `action_count >= 1 + total_valid_move_count` (`>= 2` on Win). Any non-transient corruption or failed runtime probe transitions `RubiksStateMachine` into the absorbing `ERROR` phase so subsequent menu/UI exits cannot downgrade failures to healthy scores.
  - `games/sokoban/validation.py`: validates all 10 counters with strict non-bool types, mandatory `board_state` whenever `started=True`, `board_seed` and $D_4$ `level_transform` consistency against reconstructed canonical level walls/goals, canonical 3-level specs (`total_levels=3`, boxes `[2, 2, 3]`, per-level optimal bounds `[4, 17, 28]`, cumulative thresholds `[0, 4, 21, 49]`), `total_moves >= prior_levels_min + level_moves`, and MCP `action_count >= total_moves + 1`.
  - Any schema/evidence violation, runtime crash, or HMAC mismatch exits `2..8` without writing `reward.txt`.
- **Delivery media integrity (`artifacts_check.json`)**: After writing `reward.txt`, `reward-details.json`, and `reward_details.json`, `verify.py` verifies `telemetry.json` and `gameplay_annotated.mp4` (`ftyp`+`moov` >= 1 KB), strictly requires and authenticates the HMAC-signed `artifacts_manifest.json` + `trial_nonce` against on-disk SHA-256 digests and `telemetry.json`, and records `file_sha256` / `manifest_hmac_verified`. Missing manifest or missing/tampered media preserves the valid reward while exiting `9`. Verifier timeout budgets are strictly nested (`[verifier] 300s > [[verifier.collect]] 280s > evaluate 90s + finalize 180s`).
- **Mid-batch timeout preemption**: Calling `/verifier/evaluate` sets `_verifier_preempt`, breaking active `wait`/`click`/`drag`/`execute_actions` loops immediately, marking partial/preempted actions cleanly, and releasing all held mouse/keyboard inputs before scoring.

### 3.4 Instruction-to-Verifier Mapping

| Task | Verifier Gate | Disclosed in `instruction.md` | Self-Check Coverage |
| --- | --- | --- | --- |
| `y8-rubiks-cube-3d` | Leave menu, finish `Wait...` scramble, keep `3x3x3` (`26` pieces) | Yes (Objectives #1-#2) | Menu (`0.0000`), `2x2x2` Win (`0.0`) unit test |
| `y8-rubiks-cube-3d` | `valid_move_count >= 1` (orbit and whole-cube `Flip` alone = `0.0`) | Yes (Objective #3, Controls) | Irrelevant click, 0-move, orbit, `Flip` (`0.0000`, `moves=0`) |
| `y8-rubiks-cube-3d` | Net sticker/face gain (`[0.0, 0.90)`); 6-face Win = `1.0` | Yes (Objective #3, Target) | Real GUI drag (`0.0625`, `16/48` vs `10/48`), Oracle Win (`1.0000`), 29 domain tests |
| `canvas-sokoban` | Start game, `total_moves >= 1`, solvable active board; `3/3` cleared = `1.0` | Yes (Objective #1, Rules) | Title (`0.0000`), L1 (`0.3333`), deadlock (`0.3333`), Oracle (`1.0000`) |

---

## 4. GUI Game MCP Server and Trade-offs

Frozen 10-tool schema in [`mcp-server/tools.json`](mcp-server/tools.json) (canonical `tools/list` `schema_sha256: 886bd7ad8d476b2a6e64bcd81982e7f2643e92b2b745cd0541b9f7efb86b87bb`, `@mcp.tool(structured_output=False)` with **0 `outputSchema`**):

| Tool | Purpose | Cost |
| --- | --- | --- |
| `observe(include_image, show_grid)` | Capture `1024x768` frame (inline JPEG + lossless `/frames/latest.png`; optional 128px grid) | 0 |
| `click` / `move` / `drag` / `scroll` | Pointer primitives with button, hold, interpolated steps, and settle wait | 1 each |
| `key_press` / `key_down` / `key_up` | Key/chord input (whitelisted keys/aliases; preserves modifiers held via `key_down`) | 1 each |
| `wait(duration_ms)` | Advance game clock (`50..10000 ms`) and capture settled frame | 1 |
| `execute_actions(actions)` | Batch up to 20 sequential actions in one tool call; returns final settled frame | `len(actions)` |

### Key Trade-offs

1. **Virtual clock (`CLOCK_MODE=virtual`)**: Wraps `requestAnimationFrame`, `performance.now`, `Date.now`, `setTimeout`, and `setInterval` via `resumeUntil(targetMs)` (delta clamped `<= 33.3 ms`) so 10-100s VLM inference and screenshot overhead do not advance in-game timers (`wait(2500)` observed `2500.0 ms`). Limitation: CSS/Web Animations, Web Workers, Web Audio `currentTime`, and nested iframes sit outside the JS shim and require engine pausing or `CLOCK_MODE=realtime`.
2. **Compact inline JPEG + lossless PNG without duplicate tokens**: `@mcp.tool(structured_output=False)` returns `[TextContent, ImageContent]` without duplicating base64 image blocks in `structuredContent` (avoiding ~23k-59k extra tokens/call). Inline responses use RGB JPEG (`q=82`) while lossless PNGs write atomically to `/frames/latest.png` and `/frames/step_NNNN.png`.
3. **Session stability & explicit `ActionPhase` budget accounting (`core/{actions,budget,executor}.py`)**: `FastMCP(stateless_http=True, json_response=True)` with `enable_dns_rebinding_protection=False` for Docker hostnames, process-level `BrowserGameSession` under `asyncio.Lock` surviving reconnects, and an explicit action lifecycle (`VALIDATED -> DISPATCHED -> RECORDED -> COMPLETED`). Input validation runs before budget deduction; once browser input reaches `DISPATCHED`, `finally:` commits `BudgetTracker` and telemetry even if subsequent screenshot/recording fails (preventing post-input timeout leaks past `max_actions`), and 0-budget `key_up` releases cap virtual settle at 100 ms.
4. **Dual-track bounded recording (`recording/{recorder,overlay,encoder}.py`)**: `gameplay_raw.mp4` is transcoded once post-close (`-preset ultrafast -crf 24`, 45s timeout with `.webm` fallback); `gameplay_annotated.mp4` captures 160 ms intermediate JPEGs (`q=85`, 2x supersampling localized to the 44 px HUD bar, `os.link` hard-linked repeats, `MAX_ANNOTATED_FRAMES=9000` with atomic `os.replace` final frame, H.264 `-preset veryfast -crf 20`, partial output deleted on timeout/error) and binds `annotated_video_sha256` into `telemetry.json` and HMAC-signed `artifacts_manifest.json`.

---

## 5. Cross-Game Generalization (Bonus 2) and Scalable Pipeline (Bonus 1)

### 5.1 Two-Game Generalization Matrix

| Dimension | `y8-rubiks-cube-3d` | `canvas-sokoban` |
| --- | --- | --- |
| Engine & Modality | Unity 2017.4 WebGL (third-party), 3D mouse `drag`/`click`/`scroll` | HTML5 2D `<canvas>` (self-contained), keyboard `key_press`/`execute_actions` |
| Spatial & Seeded Variation | 3D partial observability, seeded 36-turn scramble (`20260401` / `20260402` / `random`) | 2D grid (optimal 4, 17, 28 moves), deadlock avoidance, seeded $D_4$ dihedral transforms |
| MCP `tools/list` SHA-256 | `886bd7ad8d476b2a` | `886bd7ad8d476b2a` (0 schema changes) |
| Pure-GUI Reference Oracle | Visual 54-sticker perception + 12-way Thistlethwaite ([`solve.sh`](y8-rubiks-cube-3d/solution/solve.sh), `1.0000`) | Visual pixel-RGB grid parser + live BFS ([`solve.sh`](canvas-sokoban/solution/solve.sh), `1.0000`) |
| Alt-Seed `20260402` Gate | Blind `20260401` replay fails (`0.0000`); visual oracle passes (`1.0000`) | Blind 49-move replay fails (`0.0000`); visual oracle passes (`1.0000`) |

Both oracles use zero hardcoded answers and zero private verifier/fixture calls, and exit `2` on blank or unparseable frames.

### 5.2 Scaling to 50-100+ WebGames

- **Screening & visual-necessity gates**: Require deterministic client-side engine state, offline execution without multiplayer/DRM, 30-300 action horizons with monotonic shaping, and **dynamic blind-replay verification** (static `<canvas>` detection is only a pre-filter; visual necessity is verified when fixed blind replays fail under seeded variation while visual policies succeed).
- **RL difficulty calibration**: Native 36-move Rubik's has a 0% full-solve rate on current VLMs; RL curricula should target a 20%-60% pass-rate band via tiered scrambles (`2x2x2` or $K \in \{1..3\}$ warmup, $K \in \{5, 8, 12\}$ shaped, native 36-move eval) and Sokoban packs stratified by `(boxes, optimal_BFS, deadlock_branching)`.
- **Engine adaptation matrix**:

| Engine Family | Offline Packaging | Verifier Probe | Determinism |
| --- | --- | --- | --- |
| 2D Canvas / PixiJS / Phaser | Mirror JS/sprites; stub ad SDKs locally | Read-only state store via `page.evaluate` | Gated-rAF + seeded `Math.random` |
| Three.js / Babylon.js | Mirror bundles + `.glb`/textures | `THREE.Scene` transforms / controller | Gated-rAF + seeded PRNG |
| Unity WebGL (IL2CPP) | Mirror `Build/*` unchanged; preserve `.unityweb` MIME; stub dead `WWW` | `global-metadata.dat` offsets + `dynCall`/WASM exports | Gated-rAF + boot-pinned `Date.now` |
| Godot HTML5 / Ruffle / EmulatorJS | Bundle `.pck`/`.wasm`/`.swf`/ROM (+ `COOP`/`COEP` if threaded) | Exported singleton / ActionScript / RAM watch | Clamped/frame-stepped execution |

- **Automated onboarding & QA tooling**:
  - [`scripts/scaffold_game.py`](scripts/scaffold_game.py): scaffolds a runnable Harbor task package (`separate` verifier, `.dockerignore`, atomic `0600` 64-hex token, `ASSET_MANIFEST.json`, starter `solve.sh`, and dynamically discovered `gui_game_mcp/adapters/<adapter>.py`).
  - [`scripts/sync_mcp.sh`](scripts/sync_mcp.sh) & [`scripts/gen_verifier_tokens.py`](scripts/gen_verifier_tokens.py): auto-discover task packages, sync canonical `mcp-server/` while preserving task-local adapters, and enforce `0600` untracked token parity.
  - [`scripts/audit_pipeline.py`](scripts/audit_pipeline.py) & [`.github/workflows/ci.yml`](.github/workflows/ci.yml): offline QA gate verifying asset manifests, trust-boundary configs, resource envelopes, MCP sync parity, pairwise instruction 5-gram Jaccard (`0.0162 < 0.60`), parameter-level trajectory-to-telemetry binding, non-truncated action counts, MP4 SHA-256 & dimension checks across `ARCHIVE_MANIFEST.json` / `telemetry.json` / `artifacts_check.json`, and zero secret/internal-host leaks.

---

## 6. Verification, Live Trials, and Failure Analysis (Bonus 3)

### 6.1 Automated Self-Check Summary

| Suite | Result |
| --- | --- |
| `./scripts/build.sh` | **PASS**: clean checkout generates `0600` tokens, syncs `mcp-server/`, validates Compose, and builds `main`, `game-runtime`, and `separate` verifier images for both tasks |
| `python3 dev-tests/test_scoring_invariants.py` | **PASS**: 29 domain tests across 5 suites (`dev-tests/tests/`) covering `RubiksPhase` and `ActionPhase` state machines, fixed denominators, restart neutrality, fail-closed probe/geometry/baseline/premature-snapshot/action-count invariants, post-dispatch budget commit under screenshot timeout, MCP preemption & chords, recorder caps, mandatory HMAC manifest delivery checks, archive tamper detection, and 3rd-game scaffolding |
| `python3 scripts/audit_pipeline.py` | **PASS**: `ok: true`, 22/22 asset manifests, `jaccard=0.0162`, 0 leaks, `279/279` exact tool-call & coordinate matches across all 8 live runs, and 4/4 `separate` controls + MP4 manifests verified |
| `python3 dev-tests/run_self_checks.py` | **PASS**: strict Docker `--internal` offline cold start (`0.0000`, `bd3af9a21389c73d`, `10/48`, `blocked_ext=0`), 4-start determinism incl. `BOOT_WAIT_MS=3500`, `401` unauth / `404` prod fixtures, 5 adversarial probes, `wait(2500) -> 2500.0ms`, orbit/`Flip` `0.0000`, real GUI slice drag `0.0625` (`16/48`), Sokoban mid-batch preemption (`0.36s`, `0.3333`), Oracle Wins `1.0000`, and alt-seed `20260402` blind-replay failure vs visual oracle `1.0000` on both games |
| `harbor run` controls (`separate`) | **PASS**: Rubik's `oracle 1.0000` / `nop 0.0000`; Sokoban `oracle 1.0000` / `nop 0.0000`; all `hmac_verified=true`, `manifest_hmac_verified=true`, & `artifacts_check ok=true` |

### 6.2 Archived Live Harness Trials (`runs/`)

| Trial | Task & Model | Exit | Actions (Steps) | Outcome Summary | Full Solve | Reward | Artifacts |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Rubik's `separate` (40m)** | `y8-rubiks-cube-3d` / `claude-opus-5-5` | Timeout (2400s, setup 14.2s) | 30 (104, 7 turns) | Random scramble `051b903f7de8ff58` (`4/48`) -> `7/48` peak (step 17) -> `4/48` (`0` restarts; `14 click, 14 drag, 2 wait`, 57 Bash / 15 Write building pure-Python sticker reader); `separate` + manifest HMAC verified, `$9.85` | 0 | **`0.0000`** | [annotated](runs/y8-rubiks-cube-3d_claude-opus-5-5_separate/gameplay_annotated.mp4) · [traj](runs/y8-rubiks-cube-3d_claude-opus-5-5_separate/trajectory.json) · [tel](runs/y8-rubiks-cube-3d_claude-opus-5-5_separate/telemetry.json) · [details](runs/y8-rubiks-cube-3d_claude-opus-5-5_separate/reward_details.json) |
| **Sokoban `separate` (20m)** | `canvas-sokoban` / `claude-opus-5-5` | Clean (5m 47s, setup 15.0s) | 50 (24, 49 moves) | Random $D_4$ transforms (L1 90°, L2 180°, L3 180°+mirror); parsed `/frames/latest.png` with pure-Python `zlib` PNG scripts (13 Bash, no solver code) and cleared `3/3` in optimal `4+17+28` moves (`0` deadlocks); `separate` + manifest HMAC verified, `$1.10` | 1 | **`1.0000`** | [annotated](runs/canvas-sokoban_claude-opus-5-5_separate/gameplay_annotated.mp4) · [traj](runs/canvas-sokoban_claude-opus-5-5_separate/trajectory.json) · [tel](runs/canvas-sokoban_claude-opus-5-5_separate/telemetry.json) · [details](runs/canvas-sokoban_claude-opus-5-5_separate/reward_details.json) |
| **Rubik's Run 1 (15m)** | `y8-rubiks-cube-3d` / `claude-opus-5-5` | Clean (285s) | 10 (13, 2 turns) | Peaked `8/48` on step 8, regressed to baseline `6/48` on step 10 | 0 | `0.0000` | [annotated](runs/y8-rubiks-cube-3d_claude-opus-5-5_run1/gameplay_annotated.mp4) · [raw](runs/y8-rubiks-cube-3d_claude-opus-5-5_run1/gameplay_raw.mp4) · [traj](runs/y8-rubiks-cube-3d_claude-opus-5-5_run1/trajectory.json) · [tel](runs/y8-rubiks-cube-3d_claude-opus-5-5_run1/telemetry.json) |
| **Rubik's Run 2 (15m)** | `y8-rubiks-cube-3d` / `claude-opus-5-5` | Timeout (900s) | 12 (24, 1 turn) | Clicked gear -> `restart_count=1` (`6 -> 13/48`), ended `11/48` | 0 | `0.0000` | [annotated](runs/y8-rubiks-cube-3d_claude-opus-5-5_run2/gameplay_annotated.mp4) · [traj](runs/y8-rubiks-cube-3d_claude-opus-5-5_run2/trajectory.json) · [tel](runs/y8-rubiks-cube-3d_claude-opus-5-5_run2/telemetry.json) |
| **Rubik's Run 3 (40m)** | `y8-rubiks-cube-3d` / `claude-opus-5-5` | Timeout (2400s) | 24 (94, 0 turns) | 20 camera drags (`20 drag, 2 click, 1 wait, 1 key_press`); Step 88 `kociemba` returned 21-move candidate, unexecuted before timeout (`6/48`) | 0 | `0.0000` | [annotated](runs/y8-rubiks-cube-3d_claude-opus-5-5_run3_40m/gameplay_annotated.mp4) · [traj](runs/y8-rubiks-cube-3d_claude-opus-5-5_run3_40m/trajectory.json) · [tel](runs/y8-rubiks-cube-3d_claude-opus-5-5_run3_40m/telemetry.json) |
| **Sokoban Run 1 (10m)** | `canvas-sokoban` / `claude-opus-4-6` | Timeout (600s) | 28 (9, 27 moves) | Cleared L1 (4/4) & L2 (19 vs 17 opt) + L3 `1/3` box | 0 | `0.7444` | [annotated](runs/canvas-sokoban_claude-opus-4-6/gameplay_annotated.mp4) · [raw](runs/canvas-sokoban_claude-opus-4-6/gameplay_raw.mp4) · [traj](runs/canvas-sokoban_claude-opus-4-6/trajectory.json) · [tel](runs/canvas-sokoban_claude-opus-4-6/telemetry.json) |
| **Sokoban Run 2 (20m)** | `canvas-sokoban` / `claude-opus-4-6` | Timeout (1200s) | 44 (19, 41 moves) | Cleared L1 (4/4) & L2 (19 vs 17 opt) + L3 `2/3` boxes visually; first Bash call 202.6s after last move (step 13), wrote PNG decoder at step 16 | 0 | `0.8222` | [annotated](runs/canvas-sokoban_claude-opus-4-6_20m/gameplay_annotated.mp4) · [raw](runs/canvas-sokoban_claude-opus-4-6_20m/gameplay_raw.mp4) · [traj](runs/canvas-sokoban_claude-opus-4-6_20m/trajectory.json) · [tel](runs/canvas-sokoban_claude-opus-4-6_20m/telemetry.json) |
| **Sokoban Run 3 (20m)** | `canvas-sokoban` / `claude-opus-5-5` | Clean (451s, budget) | 120/120 (16) | 1 `Enter`, 75 moves, 44 blocked (42 wall, 2 crate); L1 + L2 `1/2` box (deadlocked; scores `0.3333` under the BFS deadlock gate) | 0 | `0.4500` | [annotated](runs/canvas-sokoban_claude-opus-5-5_20m/gameplay_annotated.mp4) · [raw](runs/canvas-sokoban_claude-opus-5-5_20m/gameplay_raw.mp4) · [traj](runs/canvas-sokoban_claude-opus-5-5_20m/trajectory.json) · [tel](runs/canvas-sokoban_claude-opus-5-5_20m/telemetry.json) |

*All 8 runs recorded `blocked_external_count = 0`, `279/279` (`100%`) exact tool-call ID matches, and `mcp_tool_errors = 0`. Provenance: all 4 controls in `verification/separate_controls/`, [`runs/y8-rubiks-cube-3d_claude-opus-5-5_separate/`](runs/y8-rubiks-cube-3d_claude-opus-5-5_separate/), and [`runs/canvas-sokoban_claude-opus-5-5_separate/`](runs/canvas-sokoban_claude-opus-5-5_separate/) ran on the final frozen task code (`task_tree_sha256` `a4c788cfdfcaebf3` for Rubik's and `7e570308c0b5fe32` for Sokoban, with default `GAME_SCRAMBLE_SEED=random`, `hmac_verified=true`, `manifest_hmac_verified=true`, and per-trial `trial_nonce`; Harbor's per-run `task_checksum` differs between clean builds only because `./scripts/build.sh` generates a fresh untracked `0600` `verifier.token` per build). The other 6 runs are earlier `shared`-mode diagnostic trials retained for cross-model failure analysis (inline base64 screenshots in those 6 legacy trajectories were redacted to `<base64_image_omitted>` to keep git history compact).*

### 6.3 Video & Wall-Time Metrics

| Trial | Raw Wall / Agent Window | Σ Action Wall Time | Non-Action Idle | Annotated Video | Duration Ratio |
| --- | --- | --- | --- | --- | --- |
| **Rubik's `separate` (40m)** | `2,400.00 s` agent (`52.6 MB` `.webm`)* | `238.15 s` | `90.1%` | `46.33 s` (1.77 MB; vs `52.20s` virtual time) | `51.8x` |
| **Sokoban `separate` (20m)** | `284.90 s` agent (`6.16 MB` `.mp4`)* | `33.16 s` | `88.4%` | `20.73 s` (308 KB; vs `22.41s` virtual time) | `13.7x` |
| Rubik's Run 1 | `409.28 s` (4.04 MB) | `52.41 s` | `87.2%` | `10.73 s` (375 KB) | `38.1x` |
| Rubik's Run 2 | `1,048.00 s` (8.9 MB)* | `69.82 s` | `93.3%` | `15.07 s` (590 KB) | `69.5x` |
| Rubik's Run 3 (40m) | `2,639.32 s` (26.8 MB)* | `176.78 s` | `93.3%` | `137.60 s` (2.96 MB; vs `194.6s` virtual time) | `19.2x` |
| Sokoban Run 1 (10m) | `749.08 s` (3.17 MB) | `19.47 s` | `97.4%` | `9.40 s` (177 KB) | `79.7x` |
| Sokoban Run 2 (20m) | `1,324.04 s` (5.81 MB) | `39.45 s` | `97.0%` | `37.20 s` (364 KB) | `35.6x` |
| Sokoban Run 3 (20m) | `578.04 s` (2.88 MB) | `72.62 s` | `87.4%` | `62.87 s` (523 KB) | `9.2x` |

*\*Large raw recordings (>6 MB: Rubik's `separate` 52.6 MB `.webm`, Sokoban `separate` 6.16 MB `.mp4`, Run 2 8.9 MB, Run 3 26.8 MB) and raw control videos under `verification/separate_controls/` are omitted from git to keep repo size lean (`artifacts_check.json` validates the required `telemetry.json` and `gameplay_annotated.mp4`); Rubik's Run 1 and the three earlier Sokoban runs retain raw + annotated MP4s side-by-side.*

### 6.4 Diagnostic Failure Observations (`n=1` per config)

1. **Multi-pose sticker perception bottleneck under random scrambles (Rubik's `separate`, `0.0000`)**: On the final frozen `separate` stack with default `GAME_SCRAMBLE_SEED=random` (`051b903f7de8ff58`, `4/48` baseline), `claude-opus-5-5` executed `30` GUI actions (`7` valid slice turns, `0` restarts, peaking at `7/48` on action #17 before returning to `4/48` on action #24), while spending 57 `Bash` and 15 `Write` calls writing a pure-Python PNG decoder and connected-component face reader (`png.py`, `comps.py`, `reader.py`, `reader2.py`) across four camera poses (`pA`-`pD`). It hit the 2400s timeout mid-script (`Step 104`, `$9.85` vs `$14.83` in Run 3 after disabling `structuredContent` image duplication) before running any solver moves. Three transient mid-rotation locks (steps 6, 11, 21) recovered cleanly on subsequent settled frames, and the separate verifier settled `0.0000` (`no_net_progress_over_baseline`) with both evaluation and manifest HMACs verified.
2. **Camera-roll ambiguity & unexecuted solver handoff (Rubik's Run 3)**: After 20 camera drags, foreshortened red/yellow misreads and unknown camera rolls stalled state reconstruction through Step 87; Step 88 `kociemba` returned a 21-move candidate, but Steps 89-94 debugged a local simulator until timeout without executing any turn in-game.
3. **Open-loop drag hallucination & local visual proxy bias (Rubik's Runs 1-2)**: Batched horizontal drags near the top edge missed Unity's slice raycast without mutating `state_hash`, yet the model reported all four turns as executed. In Run 1, seeing a 3-white bottom row on a green-center face caused an early stop at `6/48` (`0.0000`), demonstrating why VLM screenshot judging fails compared to native 54-sticker geometry.
4. **UI affordance & vision-script fragility**: Run 1 avoided `Flip` mistaking it for reset; Run 2 clicked Gear -> menu restart (`6 -> 13/48`) and dropped white stickers via a saturation cutoff (`mx - mn < 50`).
5. **2D vs 3D perception-to-planning gap & Sokoban deadlock analysis**: Under the identical MCP schema on the final frozen `separate` stack with random non-identity $D_4$ orientations (L1 90° rotation, L2 180° rotation, L3 180°+mirror), `claude-opus-5-5` used 13 `Bash` calls writing pure-Python `zlib` PNG grid readers against `/frames/latest.png` (without writing any search/solver code) and planned all three levels in-context to an optimal `4+17+28=49` move solve (`50/120` actions, `1.0000`, `5m 47s`, `$1.10`, `hmac_verified=true`, `manifest_hmac_verified=true`). This contrasts directly with both the 3D Rubik's `separate` run (where 57 Bash / 15 Write calls still failed to align 3D multi-pose faces) and earlier `shared`-mode Sokoban trials without pixel-grid extraction: `claude-opus-4-6` reached `0.7444` and `0.8222` purely visually (clearing L1 in 4/4, L2 in 19 vs 17 optimal, and placing 1/3 or 2/3 L3 boxes), while `claude-opus-5-5` exhausted `120/120` actions in 451s with 44 blocked moves (42 wall bumps, 2 crate-blocked pushes), deadlocking L2's left crate on `x=1` (`0.4500` archived, `0.3333` under the BFS deadlock gate).

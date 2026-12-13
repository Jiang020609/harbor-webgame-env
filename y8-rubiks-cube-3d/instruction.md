# Rubik's Cube 3D (Offline WebGamePlay Benchmark)

You are playing an offline 3D Rubik's Cube puzzle game (`Rubik's Cube 3D`) inside an isolated browser viewport (`1024×768` pixels, coordinate origin `(0, 0)` at top-left) controlled exclusively through the `gui-game` MCP server.

## Objective
1. Start a **`3×3×3`** game from the main menu (**do not** change the cube size away from `3×3×3`; other sizes will not receive credit).
2. Wait for the initial scramble (`Wait...`) to complete so the cube enters active play with the timer visible.
3. Solve as much of the `3×3×3` Rubik's Cube as possible (full completion = all 6 faces monochromatic; partial objective credit is awarded for net improvement above the initial scrambled state in center-aligned stickers and completed faces).

## Controls & Environment
- **Observation**: Call `observe()` first to view the initial screen. You may pass `observe(show_grid=True)` at any time to overlay a 128px coordinate ruler grid for aiming clicks and drags (observing does not consume action budget).
- **Screenshots**: Every MCP action returns the updated screenshot directly and updates the read-only image file `/frames/latest.png`.
- **Cube Interaction**: Interact with the 3D cube using mouse clicks and drags via the MCP tools to rotate cube slices, orbit the camera (dragging on empty background), and zoom (`scroll`). Use visual feedback from screenshots to calibrate drag direction, distance, and timing, and to identify on-screen UI icons (such as flipping the cube orientation vs. returning to the main menu).
- **Scoring Target**: On a `3×3×3` cube, each face's target color is defined by its **center sticker**. Progress is scored by net improvement above the initial scrambled baseline in center-aligned movable stickers and completed faces (full 6-face solve = `1.0`). Camera-only orbits and whole-cube orientation flips do not count as slice moves; returning to the main menu starts a new scramble if you restart.
- **Scramble Wait**: After starting a game, the cube performs a 36-turn scramble while showing `Wait...`. Use `wait(...)` until the scramble finishes and the active gameplay timer appears.
- **Virtual Clock**: The game clock pauses automatically while you think between tool calls and advances only during GUI actions and `wait()` calls.
- **Action Budget**: You have a budget of **120 GUI actions** (`observe` is free). You may use `execute_actions([...])` to batch sequential actions when appropriate.

## Rules
- Play strictly through the `gui-game` MCP tools based on visual observations of the game screen.
- Do not attempt to inspect container internals, game files, or scoring artifacts.
- When you have solved the cube (or exhausted your plan/budget), summarize your strategy and observations and finish the run.

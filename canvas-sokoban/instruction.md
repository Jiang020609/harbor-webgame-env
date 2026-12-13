# Canvas Sokoban 2D (Cross-Game Generalization Benchmark)

You are playing an offline 2D HTML5 Canvas Sokoban puzzle game inside an isolated browser viewport (`1024×768`) using the **exact same `gui-game` MCP server** as the 3D Rubik's Cube task (zero tool schema changes).

## Objective
1. Start the game from the title screen by pressing `Enter` or `Space` (`key_press(key="Enter")`).
2. Push every orange wooden crate (`$`) onto a green circular target pad (`.`) to clear all **3 warehouse levels**.
   - Orange crate = not on target; green crate = placed on target.
   - Blue circle = player; grey bricks = immovable walls.

## Controls
- **Pure keyboard puzzle**:
  - `ArrowUp`, `ArrowDown`, `ArrowLeft`, `ArrowRight` (or `w`, `a`, `s`, `d`): move player / push adjacent crate.
  - `z`: undo the last move on the current level.
  - `r`: restart the current level if you get stuck.
- **Batching tip**: You can use `execute_actions([...])` to send a planned sequence of `key_press` moves in a single tool call (up to 20 actions per call).
- **Action Budget**: 120 GUI actions (`observe` is free).

## Rules
- Interact strictly via the `gui-game` MCP tools based on the game screen.
- Scoring awards partial progress for cleared levels and net crate placements, and `1.0` upon clearing all 3 levels.

# Changelog

## 0.1.1 (2026-12-30)

- A listed pattern that matched no file was dropped without a word. `plan` and `files` now name it, and `plan` also names listed files that are not in the last commit, which may be new or misspelled. `--json` has them under `absent`.
- `files = ["."]` was taken for a file named `.`, so such a task ran side by side with everything. It now means the whole repository.
- In Markdown, items below an empty `files:` or `after:` were read as description, and a comma inside `{a,b}` cut the pattern in two.
- File and function names with a Korean or Japanese particle attached, such as `cart.py` followed directly by a particle, were not recognized.
- A very long task name stopped `plan -o` halfway with "File name too long". Long names are now shortened in file and branch names.
- A brief listed every file of a listed folder, for the agent and for all others in the wave. It now shows the folder.

## 0.1.0 (2026-12-30)

First release: `plan` proposes waves and writes a brief for each agent, `files` shows the estimate for each task, `check` compares finished branches with the plan and tries the merges, and `backtest` measures the predictions on a repository's own history.

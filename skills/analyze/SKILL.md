---
name: analyze
description: Analyze a Minecraft server plugin project (Paper, Spigot/Bukkit, Folia, Velocity, BungeeCord) once and persist the result in .universal-plugins/ANALYSIS.md — architecture, conventions to preserve, extension recipes, live dependency/platform versions, bugs and vulnerabilities — then refresh only what changed on later runs. Use at the start of work on a Minecraft plugin codebase, when asked to analyze, audit, review or security-check one, or when the universal-plugins session note says the analysis is missing or stale.
context: fork
---

# Analyze a Minecraft plugin project

Goal: one durable, compact knowledge file (`.universal-plugins/ANALYSIS.md`) that any later session reads instead of re-exploring the code. Spend tokens once, then update incrementally.

`upl` is this plugin's CLI (on PATH after session start). If the shell cannot find it, call `bash <plugin-root>/bin/upl …`, where `<plugin-root>` is two levels above this skill's directory.

## 1. Decide the mode

```bash
upl analysis status
```

- **Up to date**: read `.universal-plugins/ANALYSIS.md`, answer from it, stop. Do not re-read source files.
- **Files changed** → incremental update (section 3).
- **Missing** → full analysis (section 2).

## 2. Full analysis

1. `upl scan` — build system, modules, platform API, descriptors, packages, roles (main, listeners, commands, GUIs, storage), events, threading, integrations, and rule-based findings. Saved to `.universal-plugins/facts.md`. Trust these facts; do not re-derive them with grep or file reads.
2. `upl deps` — current vs latest versions from live repositories (Maven repos declared in the build, Gradle plugin portal, PaperMC Fill API: supported MC versions and their Java requirement). Version statements in the analysis must come from this output or another live source, never from memory. When unsure whether an API exists or is deprecated in the targeted version, check the live docs (`https://jd.papermc.io/paper/<mc-version>/`, `https://docs.papermc.io`) instead of guessing.
3. If a Gradle wrapper or Maven is available: `upl build --lint --skip-tests`. The compiler reports real deprecation/removal warnings against the exact API jar, which is better than any hand-written list. Skip this if the build fails for environmental reasons, and note that in the analysis.
4. Read the code selectively:
   - the main class (and bootstrap/loader if present) completely: it shows lifecycle and wiring;
   - one representative file per role from the facts (command, listener, service, storage, config, GUI), then grep (`-n`, narrow globs) for the remaining instances of the pattern rather than opening every file;
   - for large projects, aim to understand each package's responsibility from 1–2 files.
5. Triage findings. For every high/medium finding, read only the lines around it (Read with offset/limit). Confirmed findings go into the Findings table. False positives go into `.universal-plugins/suppress.txt` as `RULE-ID path/glob[:line]  # reason`, or as an inline `// universal-plugins:ignore RULE-ID` when editing that file anyway, so they never resurface.
6. Look for what regex rules cannot see, in the code you read:
   - authorization: permission checks on every command, subcommand, tab completion and GUI action; no op-only logic that trusts `isOp`;
   - GUI/item exploits: GUI identified by title instead of `InventoryHolder`; `InventoryClickEvent` not cancelled for every click type (shift, number key, double-click collect, offhand swap), missing `InventoryDragEvent` handling; items identified by display name/lore instead of PDC keys → duplication/spoofing;
   - threading: blocking I/O (DB, HTTP, file) in event handlers or commands on the main/region thread; shared mutable state touched from async events or tasks; Folia region ownership;
   - lifecycle and leaks: tasks, listeners, pools and executors not closed in `onDisable`; per-player data not cleared on quit; behaviour on `/reload` or plugin re-enable;
   - data integrity: check-then-act races in economy/transactions, unsaved data on shutdown, concurrent saves;
   - input handling: negative, NaN, huge or overflowing numeric arguments; player text reaching MiniMessage/legacy formatting, commands, SQL or file paths;
   - version fragility: NMS/reflection, material/registry names, APIs flagged by `upl build --lint`.
7. Write the file: `upl analysis init` creates `.universal-plugins/ANALYSIS.md` from the template; fill every section.
   - Dense bullets, `path:line` references, no pasted code, no repetition of `facts.md`.
   - **Conventions to preserve** and **Extension recipes** matter most: they let future changes match the existing architecture (how services are reached, how commands, listeners, config keys, messages and storage are added, threading model, naming, error handling).
   - Findings table: stable IDs (`F-001`…), severity, area, location, issue and fix direction, status (`open` / `fixed` / `accepted` / `false-positive`).
   - Target 150–300 lines; at most 400 for very large projects.
8. `upl analysis snapshot` records file hashes so later sessions know exactly what changed.

## 3. Incremental update

1. `upl scan --changed` shows findings only for files changed since the snapshot (facts are recomputed for the whole project).
2. Read only the changed or added files, plus a caller or two when a public signature changed.
3. Edit only the affected sections of `ANALYSIS.md`: architecture lines for touched packages, conventions or recipes if a pattern changed, findings (mark resolved ones `fixed`, add new ones with the next free ID).
4. Run `upl deps` only if build files changed.
5. `upl analysis snapshot`.

## 4. Report back

Return at most 15 lines: one-sentence architecture summary, the highest-severity open findings (ID, location, one line each), notable version problems, and the path `.universal-plugins/ANALYSIS.md`. The details live in the file, so do not repeat them.

---
name: server
description: Build, deploy, run and debug a Minecraft plugin on real local Paper or Folia test servers, including multi-server Velocity networks for cross-server plugins. An in-server agent shows live state, exceptions with the responsible plugin, which listener cancelled an event, and slow listeners. Plays the plugin through the real Minecraft client (launched from the user's installed launcher files, driven with keyboard/mouse input and screenshots) or through scripted mineflayer bots, with RCON console commands and condensed log analysis with known-error diagnosis. Use when asked to test, run, reproduce, debug or verify a Minecraft plugin in-game, check startup or runtime errors, or confirm a fix actually works.
---

# Test and debug on a real server

`upl` is this plugin's CLI (on PATH after session start). If the shell cannot find it, call `bash <plugin-root>/bin/upl …`, where `<plugin-root>` is two levels above this skill's directory. Everything it creates lives in `.universal-plugins/`, and runtime files are git-ignored automatically.

If `.universal-plugins/ANALYSIS.md` exists, read it first: it names the commands, listeners and known findings worth exercising.

## Setup (once per project)

```bash
upl server setup                      # Paper build matching the project's API version, else newest supported
upl server setup --version latest     # or an exact version, --platform folia, --channel any, --memory 3G, --java PATH
```

Setup checks the required Java version against live PaperMC data and verifies the jar checksum. The server binds to 127.0.0.1 in offline mode with RCON on a random password. Starting it requires accepting the Minecraft EULA: **ask the user once** whether they agree to https://aka.ms/MinecraftEULA, and only then rerun setup with `--accept-eula`.

Dependencies the plugin needs at runtime:
```bash
upl server addplugin luckperms placeholderapi        # Modrinth slug, then Hangar
upl server addplugin hangar:ViaVersion modrinth:vaultunlocked https://…/Plugin.jar ./libs/Other.jar
```

## See inside the server: the agent

Every Paper/Folia test server (1.20+) gets UplAgent, a small plugin that is your eyes and hands inside the server. Use it before guessing.

```bash
upl agent                        # report: TPS/MSPT, DISABLED plugins, exceptions (with plugin + trace), cancelled events, slow listeners, deadlocks
upl agent events [--type exception|cancelled|slow-listener|command|gui-click|login|kick ...] [--player P] [--grep RE] [--since ID]
upl agent wait --type exception --timeout 30    # block until something happens
upl agent player Tester          # location, health, inventory (names, lore, enchants, PDC), open GUI, scoreboard sidebar, permissions
upl agent gui Tester             # the open GUI: title, InventoryHolder class, every slot
upl agent look Tester | block X Y Z | entities Tester --radius 10 | world
upl agent plugin MyPlugin        # listeners (Event@priority method), commands, tasks, services, channels, data files, listener time
upl agent config MyPlugin [path] | files MyPlugin [path]
upl agent inspect MyPlugin economy.balances[Tester]   # live internal state by reflection (fields, getters, [index]); --set VALUE changes a field
upl agent perf | threads         # listener time per plugin; server-thread stack and deadlocks when the server hangs
upl agent sudo Tester /shop buy 1          # run a command or chat exactly as if the player typed it
upl agent click Tester 13 --click shift_left   # synthetic InventoryClickEvent (listeners only, no vanilla item movement)
upl agent interact Tester [--left]         # synthetic PlayerInteractEvent on the looked-at block
upl agent perm Tester shop.admin [true|false|unset]
```

- Every `cmd`, client and bot action also prints new agent events (`agent:` block), so you usually see *why* something happened without asking, e.g. `InventoryClickEvent cancelled by MyPlugin (com.x.ShopListener#onClick @high) for Tester`.
- Listener tracing wraps other plugins' listeners to attribute cancels and time; `upl agent trace off` (or `upl config agent.trace=off`) disables it. `upl config agent=off` removes the agent entirely.
- Exception traces mark frames in the project's packages with `>` once `upl scan` has run.

## Several servers (networks)

For plugins that run on many servers and talk to each other (BungeeCord/Velocity messaging, shared databases, proxy plugins):

```bash
upl network setup --servers lobby,game1,game2   # creates missing backends (copies of main) + a Velocity proxy in front
upl -S all server deploy --build                # builds once; Paper jars go to backends, Velocity jars (velocity-plugin.json) to the proxy
upl network start | status | stop
upl bot start Alice                             # joins through the proxy and lands on the first backend
upl -S game1 bot start Bob                      # joins, then /server game1
upl bot switch Alice game2
upl -S game1 cmd "list"  |  upl -S all cmd "plugins"  |  upl -S all logs  |  upl -S game1 agent
upl server list | upl -S NAME server setup ... | upl server remove NAME [--files]
```

- `-S NAME` (or `UPL_SERVER=NAME`) targets one server; `-S all` works for server start/stop/restart/status/deploy/addplugin, `cmd` and `logs`. Without `-S` the target is `main`, the original server (or the running proxy when main is not running).
- Backends use BungeeCord forwarding (`spigot.yml bungeecord: true`, set on start), so players must come through the proxy; `--forwarding none` keeps direct joins possible.
- Velocity has no console: run proxy commands as a player (`/server`, `/glist`) and read `upl -S proxy logs`. Velocity 4 needs Java 25; setup finds an installed JDK automatically.
- After a client or bot action on a network, logs and agent events of every running server are shown, labelled by server.

## Choose how to play-test (once per project)

Console commands (`upl cmd`) are always allowed. Playing as a player needs the user's permission:

1. `upl config tester`: if it prints a value, use it and skip this section.
2. Otherwise run `upl client detect`. It lists the launchers found (Minecraft Launcher, MultiMC, Prism Launcher), the installed game clients (versions installed by the official launcher, MultiMC and Prism instances, CurseForge, Modrinth App), whether each client matches the server version, and whether test bots can run.
3. Ask the user once which to use. Offer only the available options, with the **real game client first and recommended** when one was detected:
   - **Real game**: opens Minecraft on their desktop. It takes keyboard and mouse focus while acting, and they can watch every step.
   - **Test bots**: headless mineflayer players. Nothing appears on screen.
   - **Console only**.
4. Save the answer: `upl config tester=client` (or `bot`, `console`). If the user names a specific client, also save `upl config client.via=direct|launcher|multimc|prism` and `client.version=…` or `client.instance=…`.

## The debug loop

1. `upl server deploy --build` builds (tests skipped), copies the plugin jar (replacing older versions of it), restarts the server and prints startup problems with a `diagnosis:` line for known failures. For a quick compile check without deploying, use `upl build` (`--lint` adds deprecation and removal warnings).
2. Exercise the feature with the chosen tester (sections below), the console (`upl cmd "mycmd reload" "give Tester diamond 3"`), and `upl wait "regex" --timeout 30` for asynchronous outcomes.
3. Read the result. Every action prints what came back: chat received by the player, the server log lines it produced, and `diagnosis:` lines. In condensed stack traces, `>` marks frames in the project's own packages, so open those `file:line`s first.
4. Fix the code, `upl server deploy --build`, and repeat the same exercise to confirm.

### Keep slow commands short

Make slow commands finish sooner. Still run every test and check you normally would, just as often, including the slow ones.

- Run slow work that doesn't depend on each other at the same time in one tool call, for example checks on different servers (`-S game1`, `-S game2`). For a network, `upl -S all server deploy --build` builds once and restarts the running servers together, and `upl network start` starts them together.
- Don't overlap builds of the same project (they share output files), or commands on the same server (each one consumes the new log lines, so the results get mixed up).
- When you write a script to check or measure something, make it finish in about a minute, unless you need a longer run to get a reliable answer.
- Don't save time in a way that could overload the computer, damage the user's project, or make the results less reliable. Still ask the user wherever this skill says to.

## Real game client

```bash
upl client launch --op           # starts the game, joins the test server (the proxy on a network), waits until the player is in
upl client wait                  # after the user pressed Play in a launcher, or after launch --no-wait
upl client install               # only add the server's version to a launcher (--launcher official|multimc|prism)
upl client chat /shop open       # opens chat, types, sends; prints received chat + server log
upl client shot                  # screenshot → .universal-plugins/shots/*.png; then Read the file to see it
upl client slot 13 --rows 6      # click slot 13 of an open 6-row chest GUI (computed, no guessing)
upl client slot 13 --hover       # hover to show the tooltip, then `client shot --crop x,y,w,h` to read it
upl client click 480 300 [--right|--shift|--hover]   # coordinates in the last screenshot
upl client key esc | e | 1 | f3 | f3+b               # keys and combos; `key w --hold 2` walks forward
upl client look 90 -20           # turn right 90°, look up 20°
upl client chatlog [--all]       # chat received since the last call
upl client status | stop
```

- Launch prefers a client that matches the server version, searching the official Minecraft Launcher first, then MultiMC, then the other launchers (Prism, CurseForge, Modrinth App, TLauncher).
  - A version installed by the official launcher (or CurseForge, Modrinth) starts directly, with an offline profile named `Tester` (`--name`) and a separate game folder (`~/.cache/universal-plugins/client/game`), so the user's settings are untouched.
  - A MultiMC or Prism instance starts through its launcher with the user's own account and joins automatically.
- If no installed client matches the server, launch first adds one to the highest-priority launcher present (tell the user what it created; `--no-install` skips this):
  - In the official launcher it adds an installation named "Universal Plugins <version>" (backing up `launcher_profiles.json`). The user selects it, presses Play and joins `127.0.0.1:<port>` once. After the launcher has downloaded the version, later launches start automatically.
  - In MultiMC or Prism it creates an instance named "Universal Plugins <version>", which the launcher downloads and starts with the user's account.
  - Universal Plugins never downloads the game itself and never reads account files.
- If MultiMC lives in an unusual folder, set `upl config client.multimc=<path to MultiMC executable>` (or `client.prism=…`).
- If the chosen client version still differs from the server (for example with `--no-install`), launch says so. Install `viaversion` (newer client) or `viaversion viabackwards` (older client) with `addplugin`, restart, and launch again.
- Save tokens: the chat and server log printed after every action usually answer the question. Screenshot only when visual state matters (GUIs, items, scoreboards, titles, holograms, particles, blocks). Add `--shot` to an action to capture right after it. Use `--crop` (coordinates of the previous screenshot) for details, and `--scale 0.5` for a cheap overview.
- Close GUIs (`key esc`) before `chat`. If a screenshot shows the pause menu or a dialog, dismiss it first. `click` coordinates and `--crop` always refer to the most recent screenshot.
- For a chest GUI, slot numbers follow the window order: container slots first, then the 27 inventory slots, then the 9 hotbar slots. This matches the bot numbering.
- If the join fails, launch stops early with the reason (refused by the server or proxy, version mismatch, or stuck at "Connecting" for 45s) and a screenshot of what the game shows. Read the screenshot, fix the cause, `upl client stop`, launch again.
- When launch says the user must press Play in their launcher, it returns at once: tell the user, then run `upl client wait`.
- Tell the user before a long session that the game window will take focus while actions run.

## Test bots

```bash
upl bot install                  # once, needs Node.js 22+
upl bot start Tester --op
upl bot chat Tester /mycmd arg
upl bot click Tester 13 [--right|--shift]   # also: close, hotbar N, use, use-block, look x y z, attack
upl bot state Tester             # position, health, gamemode, inventory and the open window
upl bot stop [Tester]
```

Each bot action prints the chat, actionbar and title messages received, the open GUI (slots, names, lore) and new server log lines. If the server is newer than mineflayer supports, the error names the newest supported version. Install `viaversion viabackwards`, restart, and start the bot with `--version <supported>`.

## Logs without wasting tokens

- `upl logs` shows only lines added since the last `logs`, `cmd`, client or bot call, condensed and deduplicated (`×N`).
- `upl logs --all` shows the whole current log at WARN and above. Narrow it with `--grep REGEX`, `--plugin Name`, `--level error`, `--limit N`.
- `upl logs --tail 50 --raw` is for when exact raw lines are needed. Never `cat` the log files.

## Other commands

| Need | Command |
|------|---------|
| Is it up? TPS, MSPT, players, plugins | `upl server status` |
| Start, stop, restart | `upl server start`, `upl server stop`, `upl server restart` |
| server.properties | `upl server props` (list), `upl server props view-distance=8` |
| Fresh world | `upl server stop && upl server reset-world` |
| Live platform versions | `upl versions paper` (or `folia`, `velocity`) |

## Notes

- Prefer a restart (`deploy`) over `/reload`, which leaves stale state and gives misleading results.
- Paper bundles spark: `upl cmd "spark tps"` and `upl cmd "spark health"` are local. `spark profiler` uploads results to spark.lucko.me, so ask the user before running it.
- When finished, close the game and bots and stop the servers (`upl client stop`, `upl bot stop`, `upl server stop` or `upl network stop`) unless the user wants them running. Record what was verified in the "Runtime verification" section of `.universal-plugins/ANALYSIS.md` (one line per check), and update the status of affected findings.

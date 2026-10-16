# Universal Plugins

**A Minecraft plugin workshop for Claude Code.** Universal Plugins helps Claude understand a Paper, Spigot, Folia, Velocity or BungeeCord plugin once and remember it. It also lets Claude test the plugin the way a player would, in the real game.

- **Analyze once, reuse everywhere.** The project is analyzed into `.universal-plugins/ANALYSIS.md`: architecture, conventions to preserve, extension recipes, dependency versions, bugs and vulnerabilities. Each new session gets a one-line note saying the file exists and which files changed since it was written, so Claude reads it instead of re-exploring the code and refreshes only the changed parts.
- **Live data, not memory.** Platform versions, support status and Java requirements come from the PaperMC API. Library and Gradle plugin versions come from the repositories in your build. Deprecations come from the compiler running against your real API jar.
- **A real test server.** Universal Plugins downloads and runs a Paper or Folia server, deploys your plugin, runs console commands and condenses the logs: stack traces are deduplicated, your own frames are marked, and known errors are explained.
- **An agent inside the server.** UplAgent, a Kotlin plugin installed on every test server, shows Claude what is really happening: exceptions with the responsible plugin, which listener cancelled an event, slow listeners, GUI clicks, logins and kicks, live player, inventory, GUI, block and entity state, and any plugin's internal fields by reflection. It also acts: commands as a player, synthetic clicks, permissions.
- **Multi-server networks.** `upl network setup --servers lobby,game` creates several Paper/Folia backends behind a Velocity proxy, for plugins that talk across servers. Any command targets one server with `-S NAME` or all of them with `-S all`.
- **Play-tests in the real game.** Claude launches the Minecraft client you already have installed, joins the test server, types commands, clicks GUI slots, moves and looks around, and reads screenshots and the chat to see what actually happens. Headless mineflayer bots are available as a lighter option.

## Install

```text
/plugin marketplace add shake/universal-plugins
/plugin install universal-plugins@universal-plugins
```

Restart the session. The `upl` command is then available to Claude in the shell.

**Requirements:**
- Python 3.10+ (no pip packages).
- A JDK for your target Minecraft version (`upl versions` shows which).

**Optional, for in-game testing:**
- **Real game:** Minecraft: Java Edition with the Minecraft Launcher, MultiMC, Prism Launcher, CurseForge or the Modrinth App, on Windows or Linux/X11.
- **Test bots:** Node.js 22+.

## How Claude uses it

| Skill | What it does |
|-------|--------------|
| `universal-plugins:analyze` | Full or incremental analysis into `.universal-plugins/ANALYSIS.md`. It runs in a separate context, so code reading never fills your conversation; only a short summary comes back. |
| `universal-plugins:server` | Build → deploy → play-test → read logs → fix → redeploy. |

In-game testing is optional, and Claude asks before using it. The first time it is needed, Claude shows what is available on your machine and asks which tester you allow:
- the real game (recommended when detected);
- test bots;
- console only.

Your answer is saved per project (`upl config tester=…`), and you can change it any time.

### Real game client

- **Finding a client:** Universal Plugins looks for a client matching the server version, searching the official Minecraft Launcher first, then MultiMC, then the other launchers (Prism Launcher, CurseForge, Modrinth App, TLauncher).
  - **Official launcher version:** started directly with an offline test profile and a separate game folder, so your settings and worlds stay untouched.
  - **MultiMC or Prism instance:** started through the launcher with your own account and joins the server automatically.
- **Missing version:** if no installed client matches, Universal Plugins adds one to the highest-priority launcher you have.
  - **Official launcher:** a "Universal Plugins <version>" installation. Your `launcher_profiles.json` is backed up first. You press Play once, and after that it starts automatically.
  - **MultiMC or Prism:** a "Universal Plugins <version>" instance that the launcher downloads and starts with your account.
  - `upl client install` does this on its own, and `--no-install` turns it off.
- **Never downloaded:** the game is downloaded only by your launcher. Universal Plugins never downloads it and never reads account files.
- **Version mismatch:** if you skip installing and the versions differ, Universal Plugins tells you to add ViaVersion and ViaBackwards to the test server.
- **During testing:** the game window takes focus while Claude acts, so you can watch each step. The chat the player receives is captured after every action, so Claude needs a screenshot only when something has to be seen.

## CLI

```text
global: -S/--server NAME targets one server (default main; `all` where supported), -C/--project DIR

upl scan [--changed] [--full]       facts + rule findings → .universal-plugins/facts.md, .universal-plugins/scan.json
upl deps [--refresh]                current vs latest versions (live, cached 6 h)
upl versions [paper|folia|velocity] live platform versions, support status, Java minimum
upl analysis [status|init|snapshot] analysis file lifecycle and change tracking
upl build [--lint] [--skip-tests]   build with condensed errors, deprecations and artifacts

upl server setup [--version auto|latest|X] [--platform paper|folia] [--accept-eula]
upl server start|stop|restart|status
upl server deploy [JAR] [--build] [--no-restart]
upl server addplugin <modrinth-slug|hangar:slug|URL|jar>...
upl server props [key | key=value ...]
upl server reset-world
upl cmd "<console command>"... [--wait S]
upl logs [--all] [--grep RE] [--plugin NAME] [--level L] [--tail N --raw] [--peek]
upl wait "<regex>" [--timeout S]

upl client detect | install [--launcher official|multimc|prism] [--version V]
upl server list | remove NAME [--files]
upl network setup [--servers a,b] [--proxy NAME] [--port P] [--forwarding legacy|none] | status | start | stop | restart

upl agent [report|status|players|player P|gui P|look P|block X Y Z|entities|world|plugins|plugin NAME|config PLUGIN [PATH]
           |files PLUGIN [PATH]|inspect TARGET [PATH] [--set V]|events|wait|perf|threads|trace on|off
           |sudo P TEXT|click P SLOT|interact P|perm P NODE [true|false|unset]]

upl client launch [--via direct|launcher|multimc|prism] [--no-install] [--no-wait] [--version V] [--instance I] [--name N] [--op]
upl client wait [--timeout S]
upl client chat TEXT | key KEY[+KEY]... [--hold S] | look YAW PITCH
upl client click X Y [--right|--shift|--hover] | slot N [--rows R] [--right|--shift|--hover]
upl client shot [--scale S] [--crop x,y,w,h] | chatlog [--all] | status | stop

upl bot install | list | start NAME [--op] [--version V] | switch NAME SERVER | stop [NAME]
upl bot state|messages|chat|click|close|hotbar|use|use-block|look|attack NAME ...

upl config [tester=client|bot|console] [agent=on|off] [agent.trace=on|off] [client.via=…] [client.version=…] [client.instance=…] [client.name=…] [client.multimc=PATH]
```

## Static rules

The scanner strips comments and string contents before matching. It tracks async regions by brace depth and recognises hops back to the main thread. False positives can be suppressed in `.universal-plugins/suppress.txt` (`RULE path/glob[:line]`) or inline with `// universal-plugins:ignore RULE`.

| Area | Rules |
|------|-------|
| Security | `SEC-SQL-CONCAT`, `SEC-CMD-INJECT`, `SEC-MINIMESSAGE-INJECT`, `SEC-PROCESS-EXEC`, `SEC-DESERIALIZATION`, `SEC-SCRIPT-EVAL`, `SEC-HARDCODED-SECRET`, `SEC-PLAIN-HTTP`, `SEC-TRUST-ALL`, `SEC-SET-OP`, `SEC-PATH-TRAVERSAL` |
| Threading | `CONC-ASYNC-BUKKIT-API`, `CONC-THREAD-SLEEP`, `CONC-BLOCKING-WAIT`, `CONC-UNMANAGED-THREAD`, `FOLIA-BUKKIT-SCHEDULER` |
| API / leaks | `LEAK-ENTITY-REFERENCE`, `API-OFFLINE-PLAYER-BY-NAME`, `API-SERVER-INTERNALS` |
| Descriptor | `DESC-NO-MAIN`, `DESC-MAIN-NOT-FOUND`, `DESC-NO-API-VERSION`, `DESC-API-VERSION-FLOAT`, `DESC-PAPER-COMMANDS`, `DESC-COMMAND-UNDECLARED`, `DESC-UNEXPANDED-PLACEHOLDER` |
| Build | `BUILD-SERVER-API-BUNDLED`, `BUILD-NO-RELOCATION`, `BUILD-LEGACY-SHADOW` |
| Hygiene | `ERR-EMPTY-CATCH`, `ERR-PRINT-STACKTRACE`, `ERR-STDOUT` |

The rules are a cheap first pass. The analyze skill then has Claude confirm each finding and look for issues that regular expressions cannot catch:
- authorization gaps;
- GUI duplication exploits;
- blocking I/O on game threads;
- lifecycle leaks;
- transaction races.

## Files in your project

```text
.universal-plugins/ANALYSIS.md   curated analysis (commit it)
.universal-plugins/facts.md      generated facts and findings (commit optional)
.universal-plugins/state.json    snapshot hashes used for change detection
.universal-plugins/suppress.txt  accepted false positives
.universal-plugins/servers/      further servers and proxies (-S NAME), git-ignored
.universal-plugins/server/       test server; git-ignored along with shots/, client.json, config.json, bots/ and other runtime files
```

## The agent plugin

Source in `agent/` (Kotlin, Paper API 1.20.1, Java 17 bytecode, Folia-aware); the built jar ships as `universal_plugins/assets/upl-agent.jar`. Rebuild it with `cd agent && ./gradlew deploy`. It listens on 127.0.0.1 only, with a random token written to `plugins/UplAgent/agent.json`, and is meant for local test servers only.

## License

MIT

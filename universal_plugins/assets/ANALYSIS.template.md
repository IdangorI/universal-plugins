# {name} — project analysis

> Maintained by the universal-plugins plugin. Source of truth for architecture and known issues; read this instead of re-exploring the code.
> Machine facts live in `.universal-plugins/facts.md` (regenerate with `upl scan`). Snapshot: run `upl analysis status` to see what changed since.

## Overview
- Purpose:
- Platform / target MC / Java:
- Build & packaging:

## Architecture
<!-- Modules and layers, how they depend on each other. One line per package: responsibility. -->

### Lifecycle
<!-- onLoad/bootstrap → onEnable order (what is created, registered, loaded) → onDisable cleanup. -->

### Data flow
<!-- Player action → listener/command → service → storage; caches and their invalidation; threads involved. -->

## Conventions to preserve
<!-- Concrete rules a new change must follow: service access (DI/singleton/registry), command framework,
     message/localization handling (Adventure/MiniMessage/legacy), config access, storage API, threading model,
     naming, error handling, logging. -->

## Extension recipes
<!-- Exact files/steps: add a command, add a listener, add a config key/message, add a stored field/table, add a GUI. -->

## Dependencies & versions
<!-- From `upl deps` (live data). Note anything outdated, unsupported or risky. -->

## Findings
| ID | Sev | Area | Location | Issue | Status |
|----|-----|------|----------|-------|--------|

## Runtime verification
<!-- What was tested on the test server (upl server/bot), date, result. -->

## Open questions

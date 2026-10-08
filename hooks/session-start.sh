#!/usr/bin/env bash
root="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
if [ -n "${CLAUDE_ENV_FILE:-}" ] && ! grep -qs "universal-plugins-path" "$CLAUDE_ENV_FILE"; then
  printf 'export PATH="%s/bin:$PATH"  # universal-plugins-path\n' "$root" >> "$CLAUDE_ENV_FILE"
fi
bash "$root/bin/upl" hook session 2>/dev/null
exit 0

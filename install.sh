#!/usr/bin/env bash
# Install claude-worker symlinks and skill links into the current user's home.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
chmod +x "$REPO_DIR/claude-worker" "$REPO_DIR/claude-worker-sync"

mkdir -p "$HOME/.local/bin" "$HOME/.config/claude-worker" \
         "$HOME/.agents/skills/claude-worker" "$HOME/.claude/skills/claude-worker"

ln -sf "$REPO_DIR/claude-worker" "$HOME/.local/bin/claude-worker"
ln -sf "$REPO_DIR/claude-worker-sync" "$HOME/.local/bin/claude-worker-sync"
ln -sf "$REPO_DIR/SKILL.md" "$HOME/.agents/skills/claude-worker/SKILL.md"
ln -sf "$REPO_DIR/SKILL.md" "$HOME/.claude/skills/claude-worker/SKILL.md"

if [ ! -f "$HOME/.config/claude-worker/config.toml" ]; then
  cp "$REPO_DIR/config.example.toml" "$HOME/.config/claude-worker/config.toml"
  echo "Created $HOME/.config/claude-worker/config.toml (edit allowed_roots as needed)"
else
  echo "Kept existing $HOME/.config/claude-worker/config.toml"
fi

echo "Installed. Make sure ~/.local/bin is on PATH, then run: claude-worker doctor"
echo "Optional auto-sync to GitHub: see README section 'Sync with GitHub'."

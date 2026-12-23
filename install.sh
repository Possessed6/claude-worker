#!/usr/bin/env bash
# Install claude-worker symlinks, skill copies and Codex metadata into the
# current user's home. Also re-syncs the two SKILL.md copies from this repo.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
chmod +x "$REPO_DIR/claude-worker" "$REPO_DIR/claude-worker-sync"

mkdir -p "$HOME/.local/bin" "$HOME/.config/claude-worker" \
         "$HOME/.agents/skills/claude-worker" \
         "$HOME/.claude/skills/claude-worker"

ln -sf "$REPO_DIR/claude-worker" "$HOME/.local/bin/claude-worker"
ln -sf "$REPO_DIR/claude-worker-sync" "$HOME/.local/bin/claude-worker-sync"

# Scheme B: two independent regular SKILL.md files (kept identical by this
# installer; doctor checks consistency and reference copies). Avoids relying on
# symlink handling by each agent host.
install -m 644 "$REPO_DIR/SKILL.md" "$HOME/.agents/skills/claude-worker/SKILL.md"
install -m 644 "$REPO_DIR/SKILL.md" "$HOME/.claude/skills/claude-worker/SKILL.md"

# On-demand reference files and templates must be deployed next to both skill
# copies so relative references/... links resolve in each agent host.
for skill_dir in "$HOME/.agents/skills/claude-worker" "$HOME/.claude/skills/claude-worker"; do
  mkdir -p "$skill_dir/references"
  install -m 644 "$REPO_DIR"/references/*.md "$skill_dir/references/"
done

if [ -f "$REPO_DIR/agents/openai.yaml" ]; then
  mkdir -p "$HOME/.agents/skills/claude-worker/agents"
  install -m 644 "$REPO_DIR/agents/openai.yaml" "$HOME/.agents/skills/claude-worker/agents/openai.yaml"
fi

# Deployment docs stay beside config.toml; never overwrite an existing config.toml.
install -m 644 "$REPO_DIR/README.md" "$HOME/.config/claude-worker/README.md"
install -m 644 "$REPO_DIR/PRIVACY.md" "$HOME/.config/claude-worker/PRIVACY.md"

if [ ! -f "$HOME/.config/claude-worker/config.toml" ]; then
  install -m 600 "$REPO_DIR/config.example.toml" "$HOME/.config/claude-worker/config.toml"
  echo "Created $HOME/.config/claude-worker/config.toml (edit allowed_roots as needed)"
else
  echo "Kept existing $HOME/.config/claude-worker/config.toml"
fi

echo "Installed. Make sure ~/.local/bin is on PATH, then run: claude-worker doctor"
echo "Optional auto-sync to GitHub: see README section 'Sync with GitHub'."

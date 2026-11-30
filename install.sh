#!/usr/bin/env bash
# Registers this kit's plugins with an agent harness without a plugin manager.
#
#   ./install.sh deps                                      install jq/ruby/rubocop/hunk where missing
#   ./install.sh claude      --user          [--only ...]  ~/.claude/settings.json
#   ./install.sh claude      --project <dir> [--only ...]  <dir>/.claude/settings.json (cloud sessions)
#   ./install.sh codex       --user          [--only ...]  ${CODEX_HOME:-~/.codex}/hooks.json
#   ./install.sh codex       --project <dir> [--only ...]  <dir>/.codex/hooks.json
#   ./install.sh antigravity --user          [--only ...]  ${ANTIGRAVITY_CONFIG_DIR:-~/.gemini/config}/hooks.json
#   ./install.sh antigravity --project <dir> [--only ...]  <dir>/.agents/hooks.json
#   ./install.sh git-identity --user|--project <dir>       configure Git commit identity
#   ./install.sh git-signing  --user|--project <dir>       configure remote Git signing
#   ./install.sh status [dir]                              show what is registered where
#   ./install.sh list                                      list the plugins
#
# --only takes a comma-separated list of plugins (see `list`); default is all.
# AGENT_HOOKS_GIT_NAME and AGENT_HOOKS_GIT_EMAIL opt in to setting Git identity.
#
# Each plugins/<name>/hooks/hooks.json is the plugin's own hook file, used
# as-is by /plugin (Claude Code) and /plugins (Codex). Here those files are
# merged into the harness settings with ${CLAUDE_PLUGIN_ROOT} made absolute.
# Re-running is idempotent: every entry pointing at runtime/hook.sh is
# replaced, so moving the kit or narrowing --only is fine.
#
# Pick one route per harness, the plugin manager or this script, not both, or
# every hook runs twice.
set -euo pipefail
KIT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

die() { echo "install.sh: $*" >&2; exit 1; }
say() { printf '  %s\n' "$*"; }

need_jq() { command -v jq >/dev/null || die "jq is required (./install.sh deps)"; }

all_plugins() { for p in "$KIT"/plugins/*/; do basename "$p"; done; }

SCOPE="" DIR="" ONLY=""
parse_args() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --user) SCOPE=user ;;
      --project) SCOPE=project; DIR=${2:-}; shift
                 [ -d "$DIR" ] || die "--project needs an existing directory"
                 DIR=$(cd "$DIR" && pwd) ;;
      --only) ONLY=${2:-}; shift ;;
      *) die "unknown argument: $1" ;;
    esac
    shift
  done
  [ -n "$SCOPE" ] || die "expected --user or --project <dir>"
  [ -n "$ONLY" ] || ONLY=$(all_plugins | paste -sd, -)
  local p
  for p in ${ONLY//,/ }; do [ -d "$KIT/plugins/$p" ] || die "no such plugin: $p (./install.sh list)"; done
}

# The selected plugins' hooks, one {Event: [groups]} object.
selected_hooks() {
  local p f
  for p in ${ONLY//,/ }; do
    f=$KIT/plugins/$p/hooks/hooks.json
    [ -f "$f" ] || continue
    jq --arg root "$KIT/plugins/$p" \
      '.hooks | walk(if type == "object" and has("command")
                     then .command |= gsub("\\$\\{CLAUDE_PLUGIN_ROOT\\}"; $root) else . end)' "$f"
  done | jq -s 'reduce .[] as $h ({}; reduce ($h | keys[]) as $e (.; .[$e] += $h[$e]))'
}

# Merges our hooks into a settings/hooks file, dropping earlier copies of ours.
merge_hooks() {
  local file=$1 extra=${2:-'{}'} ours tmp
  mkdir -p "$(dirname "$file")"
  [ -s "$file" ] || echo '{}' > "$file"
  ours=$(selected_hooks)
  tmp=$(mktemp)
  jq --argjson ours "$ours" --argjson extra "$extra" '
    def mine: (.command? // "") | test("/runtime/hook\\.sh|/adapters/(claude-code|codex|skill-retro)\\.sh|/plugins/git-account/scripts/session-start\\.py|/plugins/skill-retro/scripts/skill-retro\\.sh|/plugins/transcript-stream/scripts/transcript-stream\\.py");
    . * $extra
    | .hooks //= {}
    | .hooks |= with_entries(.value |= [ .[] | .hooks |= map(select(mine | not)) | select(.hooks | length > 0) ])
    | reduce ($ours | keys[]) as $ev (.; .hooks[$ev] += $ours[$ev])
    | .hooks |= with_entries(select(.value | length > 0))' "$file" > "$tmp"
  mv "$tmp" "$file"
  say "plugins ${ONLY//,/, } -> $file"
}

# Antigravity hooks.json: top-level keys are hook names, PreToolUse/PostToolUse
# keep {matcher, hooks}, while SessionStart/Stop/PreInvocation/PostInvocation
# are flat handler lists.
selected_antigravity_hooks() {
  local p f
  for p in ${ONLY//,/ }; do
    f=$KIT/plugins/$p/hooks/hooks.json
    [ -f "$f" ] || continue
    jq --arg name "agent-hooks-$p" --arg root "$KIT/plugins/$p" '
      def map_matcher:
        if . == "Write|Edit|MultiEdit|apply_patch" then "write_file|edit_file"
        elif . == "Bash" then "run_command"
        else (. // "*") end;
      def handler:
        {type: (.type // "command"),
         command: (.command | gsub("\\$\\{CLAUDE_PLUGIN_ROOT\\}"; $root)),
         timeout: .timeout}
        | with_entries(select(.value != null));
      (.hooks // {})
      | with_entries(
          if .key == "PreToolUse" or .key == "PostToolUse" then
            .value |= [ .[] | {matcher: (.matcher | map_matcher), hooks: [ .hooks[] | handler ]} ]
          else
            .value |= [ .[] | (.hooks? // [.])[] | handler ]
          end)
      | if length > 0 then {($name): .} else {} end' "$f"
  done | jq -s 'add // {}'
}

merge_antigravity_hooks() {
  local file=$1 ours tmp
  mkdir -p "$(dirname "$file")"
  [ -s "$file" ] || echo '{}' > "$file"
  ours=$(selected_antigravity_hooks)
  tmp=$(mktemp)
  jq --argjson ours "$ours" '
    def mine_cmd: (.command? // "") | test("/runtime/hook\\.sh|/plugins/git-account/scripts/session-start\\.py|/plugins/skill-retro/scripts/skill-retro\\.sh|/plugins/transcript-stream/scripts/transcript-stream\\.py");
    def mine_entry: (.key | startswith("agent-hooks-")) or ([.value | .. | objects | select(mine_cmd)] | length > 0);
    with_entries(select(mine_entry | not)) + $ours' "$file" > "$tmp"
  mv "$tmp" "$file"
  say "plugins ${ONLY//,/, } -> $file"
}

link_skills() {
  local dest=$1 repo=${2:-} p s name linked=false
  for s in "$dest"/*; do
    [ -L "$s" ] || continue
    case "$(readlink "$s")" in
      "$KIT"/plugins/*/skills/*) rm "$s" ;;
    esac
  done
  for p in ${ONLY//,/ }; do
    for s in "$KIT/plugins/$p/skills"/*/; do
      [ -f "$s/SKILL.md" ] || continue
      name=$(basename "$s")
      if [ -e "$dest/$name" ] && [ ! -L "$dest/$name" ]; then
        say "skill $name: keeping existing $dest/$name"
        continue
      fi
      mkdir -p "$dest"
      ln -sfn "${s%/}" "$dest/$name"
      say "skill $name -> $dest/$name"
      [ -n "$repo" ] && keep_out_of_git "$repo" "${dest#"$repo"/}/$name"
      linked=true
    done
  done
  if [ "$linked" = true ] && command -v hunk >/dev/null; then
    local hunk_skill
    hunk_skill=$(hunk skill path 2>/dev/null || true)
    if [ -n "$hunk_skill" ] && { [ ! -e "$dest/hunk-review/SKILL.md" ] || [ "$(readlink "$dest/hunk-review/SKILL.md" 2>/dev/null || true)" = "$hunk_skill" ]; }; then
      mkdir -p "$dest/hunk-review"
      ln -sfn "$hunk_skill" "$dest/hunk-review/SKILL.md" && say "skill hunk-review -> $dest/hunk-review"
      [ -n "$repo" ] && keep_out_of_git "$repo" "${dest#"$repo"/}/hunk-review/SKILL.md"
    fi
  fi
}

# A cloud session's work repo gets our settings in its own .claude/ - keep
# that out of the agent's commits.
keep_out_of_git() {
  local repo=$1 rel=$2
  git -C "$repo" rev-parse --git-dir >/dev/null 2>&1 || return 0
  [ -e "$repo/$rel" ] || [ -L "$repo/$rel" ] || return 0
  if git -C "$repo" rev-parse --verify --quiet ":$rel" >/dev/null; then
    git -C "$repo" update-index --skip-worktree -- "$rel"
    say "$rel is tracked: marked skip-worktree so our edits stay out of commits"
    say "  undo with: git -C $repo update-index --no-skip-worktree $rel && git -C $repo checkout $rel"
  else
    local ex
    ex="$(git -C "$repo" rev-parse --git-path info/exclude)"
    case "$ex" in /*) ;; *) ex="$repo/$ex" ;; esac
    mkdir -p "$(dirname "$ex")"
    grep -qxF "/$rel" "$ex" 2>/dev/null || echo "/$rel" >> "$ex"
    say "$rel added to $(basename "$ex") (untracked, ignored locally)"
  fi
}

configure_git_identity() {
  local name=${AGENT_HOOKS_GIT_NAME:-} email=${AGENT_HOOKS_GIT_EMAIL:-} role
  [ -n "$name$email" ] || return 0
  [ -n "$name" ] && [ -n "$email" ] \
    || die "set both AGENT_HOOKS_GIT_NAME and AGENT_HOOKS_GIT_EMAIL"
  local args=(--global)
  if [ "$SCOPE" = project ]; then
    git -C "$DIR" rev-parse --git-dir >/dev/null 2>&1 || die "not a Git repository: $DIR"
    args=(--local)
    if [ "$(git -C "$DIR" config --bool --get extensions.worktreeConfig || true)" = true ]; then
      args=(--worktree)
    fi
  fi
  for role in user author committer; do
    git -C "${DIR:-$KIT}" config "${args[@]}" --replace-all "$role.name" "$name"
    git -C "${DIR:-$KIT}" config "${args[@]}" --replace-all "$role.email" "$email"
  done
  say "Git ${args[0]} commit identity: $name <$email>"
}

validate_git_signing() {
  [ -n "${AGENT_HOOKS_SIGN_URL:-}${AGENT_HOOKS_SIGN_PROGRAM:-}${AGENT_HOOKS_SIGN_KEY_FILE:-}${AGENT_HOOKS_SIGN_TOKEN_FILE:-}${AGENT_HOOKS_SIGN_AUTH:-}" ] || return 0
  python3 "$KIT/scripts/git-signing.py" validate
}

configure_git_signing() {
  [ -n "${AGENT_HOOKS_SIGN_URL:-}${AGENT_HOOKS_SIGN_PROGRAM:-}${AGENT_HOOKS_SIGN_KEY_FILE:-}${AGENT_HOOKS_SIGN_TOKEN_FILE:-}${AGENT_HOOKS_SIGN_AUTH:-}" ] || return 0
  local scope=global
  if [ "$SCOPE" = project ]; then
    git -C "$DIR" rev-parse --git-dir >/dev/null 2>&1 || die "not a Git repository: $DIR"
    scope=local
    if [ "$(git -C "$DIR" config --bool --get extensions.worktreeConfig || true)" = true ]; then
      scope=worktree
    fi
  fi
  python3 "$KIT/scripts/git-signing.py" configure --scope "$scope" --directory "${DIR:-$KIT}"
}

install_claude() {
  need_jq; parse_args "$@"
  validate_git_signing
  configure_git_identity
  configure_git_signing
  local prefs
  prefs=$(cat "$KIT/config/claude-settings.json")
  if [ -n "${AGENT_HOOKS_GIT_NAME:-}" ]; then
    prefs=$(jq --arg name "$AGENT_HOOKS_GIT_NAME" --arg email "$AGENT_HOOKS_GIT_EMAIL" '
      .env = {GIT_AUTHOR_NAME: $name, GIT_AUTHOR_EMAIL: $email,
              GIT_COMMITTER_NAME: $name, GIT_COMMITTER_EMAIL: $email}' <<< "$prefs")
  fi
  if [ "$SCOPE" = user ]; then
    merge_hooks "$HOME/.claude/settings.json" "$prefs"
    link_skills "$HOME/.claude/skills"
  else
    merge_hooks "$DIR/.claude/settings.json" "$prefs"
    keep_out_of_git "$DIR" .claude/settings.json
    link_skills "$DIR/.claude/skills" "$DIR"
  fi
}

install_codex() {
  need_jq; parse_args "$@"
  validate_git_signing
  configure_git_identity
  configure_git_signing
  if [ "$SCOPE" = user ]; then
    merge_hooks "${CODEX_HOME:-$HOME/.codex}/hooks.json"
    link_skills "${CODEX_HOME:-$HOME/.codex}/skills"
  else
    merge_hooks "$DIR/.codex/hooks.json"
    keep_out_of_git "$DIR" .codex/hooks.json
  fi
  say "Codex skips new or changed hooks until you trust them: run /hooks in Codex once."
}

install_antigravity() {
  need_jq; parse_args "$@"
  validate_git_signing
  configure_git_identity
  configure_git_signing
  local agy_dir=${ANTIGRAVITY_CONFIG_DIR:-$HOME/.gemini/config}
  if [ "$SCOPE" = user ]; then
    merge_antigravity_hooks "$agy_dir/hooks.json"
    link_skills "$agy_dir/skills"
  else
    merge_antigravity_hooks "$DIR/.agents/hooks.json"
    keep_out_of_git "$DIR" .agents/hooks.json
    link_skills "$DIR/.agents/skills" "$DIR"
  fi
}

install_deps() {
  local sudo=""
  [ "$(id -u)" = 0 ] || { command -v sudo >/dev/null && sudo="sudo"; }
  local missing=()
  for c in jq git ruby python3; do command -v "$c" >/dev/null || missing+=("$c"); done
  if [ ${#missing[@]} -gt 0 ]; then
    if command -v apt-get >/dev/null; then
      local pkgs=()
      for c in "${missing[@]}"; do
        case "$c" in ruby) pkgs+=(ruby-full build-essential) ;; *) pkgs+=("$c") ;; esac
      done
      $sudo apt-get update -qq && DEBIAN_FRONTEND=noninteractive $sudo apt-get install -y -q --no-install-recommends "${pkgs[@]}"
    elif command -v brew >/dev/null; then
      brew install "${missing[@]}"
    else
      die "install these yourself: ${missing[*]}"
    fi
  fi
  command -v rubocop >/dev/null || gem install rubocop --no-document || $sudo gem install rubocop --no-document
  if ! command -v hunk >/dev/null && command -v npm >/dev/null; then
    npm install -g hunkdiff || $sudo npm install -g hunkdiff || say "hunk not installed (optional)"
  fi
  for c in jq git ruby python3 rubocop hunk; do
    command -v "$c" >/dev/null && say "ok   $c" || say "MISSING $c"
  done
}

status() {
  local f agy_dir=${ANTIGRAVITY_CONFIG_DIR:-$HOME/.gemini/config}
  for f in "$HOME/.claude/settings.json" "${CODEX_HOME:-$HOME/.codex}/hooks.json" "${1:-.}/.claude/settings.json" "${1:-.}/.codex/hooks.json"; do
    [ -r "$f" ] || continue
    echo "$f"
    jq -r '.hooks // {} | to_entries[] | .key as $e | .value[] | (.matcher // "*") as $m
           | .hooks[] | select(.command | test("/runtime/hook\\.sh|/plugins/git-account/scripts/session-start\\.py|/plugins/skill-retro/scripts/skill-retro\\.sh|/plugins/transcript-stream/scripts/transcript-stream\\.py"))
           | "  \($e) \($m) -> \(.command | sub(".*/plugins/"; ""))"' "$f"
  done
  for f in "$agy_dir/hooks.json" "${1:-.}/.agents/hooks.json"; do
    [ -r "$f" ] || continue
    echo "$f"
    jq -r 'to_entries[] | select(.key | startswith("agent-hooks-"))
           | .value | to_entries[] | select(.key != "enabled") | .key as $e
           | .value[] | if has("hooks") then (.matcher // "*") as $m | .hooks[] | "  \($e) \($m) -> \(.command | sub(".*/plugins/"; ""))"
                        else "  \($e) * -> \(.command | sub(".*/plugins/"; ""))" end' "$f"
  done
  if git -C "${1:-.}" rev-parse --git-dir >/dev/null 2>&1; then
    echo "Git identity in ${1:-.} (includes environment overrides):"
    printf '  author: '
    git -C "${1:-.}" var GIT_AUTHOR_IDENT
    printf '  committer: '
    git -C "${1:-.}" var GIT_COMMITTER_IDENT
    python3 "$KIT/scripts/git-signing.py" status --directory "${1:-.}"
  fi
}

list() {
  local p
  for p in $(all_plugins); do
    printf '  %-18s %s\n' "$p" "$(jq -r .description "$KIT/plugins/$p/.claude-plugin/plugin.json")"
  done
}

cmd=${1:-}; shift || true
case "$cmd" in
  deps)        install_deps ;;
  claude)      install_claude "$@" ;;
  codex)       install_codex "$@" ;;
  antigravity) install_antigravity "$@" ;;
  git-identity) parse_args "$@"; configure_git_identity ;;
  git-signing) parse_args "$@"; configure_git_signing ;;
  status)      status "$@" ;;
  list)        list ;;
  *) sed -n '2,17p' "$0"; exit 1 ;;
esac

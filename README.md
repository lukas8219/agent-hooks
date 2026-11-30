# agent-hooks

Plugins of guards and skills for coding agents. Install only the ones you
want. They work across Claude Code, Codex, and Antigravity, because every check
runs on a neutral event and never sees the harness's own payload.

| Plugin | Hook | What it does |
|---|---|---|
| `git-account` | session start/resume | Configures your Git identity and optional remote signing from saved environment variables. |
| `coding-ruby` | after an edit | RuboCop on the changed lines only. Advisory. |
| | before `git commit` | Denies the commit when the lines it adds have offenses. Catches `git add -A && git commit` and `commit -a`. `--no-verify` bypasses. |
| | before an edit / after a shell command | No new comments in Ruby, found by Ripper rather than a regex. |
| `coding-crystal` | after an edit | Ameba on the changed lines only. Advisory. |
| | before `git commit` | Denies the commit when the lines it adds have Ameba issues. Catches `git add -A && git commit` and `commit -a`. `--no-verify` bypasses. |
| | before an edit / after a shell command | No new comments in Crystal, found by Crystal's parser. |
| `coding-python` | before an edit / after a shell command | No new comments in Python, found by `tokenize`. |
| `feature-graph` | | Includes `/feature-graph` to build the cross-repo graph in Neo4j and `/verify-changed` to plan verification and run local tests for a diff. |
| `skill-retro` | when the assistant stops | Includes `/skill-retro` and asks the model to offer a reusable skill when the turn revealed a repeatable workflow or lesson. |
| `transcript-stream` | when the assistant stops | Publishes incremental transcript deltas per `conversationId` to a LavinMQ stream over HTTP (`x-stream-filter-value` tagged). |

## Layout

```
runtime/                     the one source of the hook code
  hook.sh                    entry point: hook.sh <check> [--lang ruby,python,crystal]
  checks/                    the logic, harness-neutral: stdin = neutral event, exit 0/2/3
  lib/                       common.sh (the contract, git helpers), render.sh (-> hook JSON)
plugins/<name>/
  .claude-plugin/plugin.json Claude Code manifest
  plugin.json                Codex manifest
  hooks/hooks.json           the plugin's hooks, shared by both harnesses
  runtime/                   copy of runtime/, made by scripts/sync-runtime.sh
  skills/<skill>/SKILL.md     related skills and their supporting files
.claude-plugin/marketplace.json   Claude Code marketplace
.agents/plugins/marketplace.json  Codex marketplace
install.sh                   hooks without a plugin manager (and the web setup)
web/setup.sh                 setup script for Claude Code on the web
CLAUDE.md                    instructions for the alternative manual cloud installer
tests/run.sh                 end-to-end tests
```

Each coding hook plugin carries its own copy of `runtime/`, because both harnesses copy
only the plugin directory into their cache, and Codex drops symlinks on the
way. Edit `runtime/` and run `scripts/sync-runtime.sh`. `tests/run.sh` fails
while any copy is stale.
`git-account` instead carries its own setup and signing adapter in `scripts/`;
it works from an isolated plugin cache without the top-level installer.

## Install

Dependencies: `jq`, `git`, `ruby`, `python3`, `rubocop` (and `hunk`, optional).
`./install.sh deps` installs whatever is missing.

Crystal hooks additionally require `crystal` for comment checks and `ameba`
for linting. On macOS, install them with `brew install crystal ameba`.
For other platforms, follow the [Crystal installation instructions](https://crystal-lang.org/install/)
and [Ameba installation instructions](https://github.com/crystal-ameba/ameba#installation).
The hooks prefer a project's executable `bin/ameba` over `ameba` on PATH and
respect its `.ameba.yml`. The comment parser is compiled on first use and
cached under `${XDG_CACHE_HOME:-$HOME/.cache}/agent-hooks`; changes to the
helper or Crystal version rebuild it. Syntax errors stop comment extraction
at the point the parser cannot continue. Comment extraction parses source
without executing it.

Commit linting checks staged Crystal content; files missing from the working
tree are skipped, as with the Ruby hooks.

**Claude Code:**

```sh
/plugin marketplace add lukas8219/agent-hooks
/plugin install git-account@agent-hooks
/plugin install coding-ruby@agent-hooks     # and/or coding-python
/plugin install coding-crystal@agent-hooks
/plugin install feature-graph@agent-hooks
/plugin install skill-retro@agent-hooks
```

**Codex:**

```sh
codex plugin marketplace add lukas8219/agent-hooks
codex plugin add git-account@agent-hooks
codex plugin add coding-ruby@agent-hooks    # or pick in /plugins
codex plugin add coding-crystal@agent-hooks
codex plugin add feature-graph@agent-hooks
codex plugin add skill-retro@agent-hooks
```

For hook plugins, open `/hooks` in Codex once and trust the hooks. Installing
a plugin doesn't trust its hooks. Installing `feature-graph` includes both skills.

The former `skills` plugin is now named `feature-graph`. If you installed it
through a plugin manager, uninstall `skills` and install `feature-graph`.

**Without a plugin manager (Claude, Codex, Antigravity):** `./install.sh
claude|codex|antigravity --user [--only transcript-stream,coding-ruby]` writes
the hooks into the harness settings (`~/.gemini/config/hooks.json` for all
Antigravity processes on the machine, or `<dir>/.agents/hooks.json` with
`--project <dir>`) and links the selected skills. Rerunning updates existing
skill links and removes this checkout's links for unselected plugins. Use the
plugin manager or the script, not both, or every hook runs twice.
`./install.sh list` shows the plugins, and `./install.sh status [repo]` shows
what is registered where.

**Claude Code on the web (preferred):** add this marketplace at
[claude.ai/customize/plugins](https://claude.ai/customize/plugins), enable
`git-account` and any coding plugins you want, then start a new session.
Plugins installed only on your local computer do not automatically apply to
cloud sessions. See [Claude's cloud plugin installation](https://code.claude.com/docs/en/plugins/install#install-a-plugin).
Save the identity and signing variables below in the cloud environment. The
plugin's `SessionStart` hook applies them without asking the agent to run an
installer. `web/setup.sh` now only provisions dependencies by default. The
private bridge client and public key still need to be provisioned separately.

For the alternative manual route, set `AGENT_HOOKS_INSTALL_MODE=manual` in both
`web/setup.sh` and the environment's saved variables. Setup then appends the
manual `CLAUDE.md` instructions and configures Git when variables are available.
Those instructions install hooks into each work repo's `.claude/settings.json`
and keep it out of Git. Use one route per plugin to avoid duplicate hooks.
When switching from the previous generated setup script, replace it with
dependency/client provisioning only and start a fresh cloud session; do not
retain the old `agent-hooks-signing-bootstrap` instructions to run the installer.

### Git commit identity

To use your account for web commits, add both variables to the web
environment's saved variables before starting a new session:

```sh
AGENT_HOOKS_GIT_NAME="Your Name"
AGENT_HOOKS_GIT_EMAIL="your-verified-email@example.com"
```

Use an email associated with your GitHub account, or your GitHub-provided
`noreply` address. GitHub identifies commit authors by email, independently of
the credentials used to push. The existing `attribution.commit: ""` setting
only removes Claude's co-author trailer; it does not change Git's author or
committer. See [Git's identity settings](https://git-scm.com/docs/git-config#Documentation/git-config.txt-username),
[GitHub's commit email instructions](https://docs.github.com/en/account-and-profile/how-tos/email-preferences/setting-your-commit-email-address),
and [Claude's attribution setting](https://code.claude.com/docs/en/settings-reference#attributioncommit).

The `git-account` startup hook applies identity in the session's working
repository, including explicit author
and committer settings that could otherwise override `user.name` / `user.email`.
It uses worktree config when enabled and leaves global Git config unchanged.
In Claude, it appends safely quoted
`GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME`, and
`GIT_COMMITTER_EMAIL` exports to `CLAUDE_ENV_FILE`, preserving existing content.
This overrides inherited defaults in subsequent Bash calls without editing
the project's Claude settings. See [SessionStart environment persistence](https://code.claude.com/docs/en/hooks#persist-environment-variables).
If the harness does not provide an environment file, inherited `GIT_AUTHOR_*`
and `GIT_COMMITTER_*` values must match; the hook reports conflicts. For other
repositories opened later in the session, run the Git-only installer in each.

The alternative Claude installer sets
`GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME`, and
`GIT_COMMITTER_EMAIL` in Claude settings so inherited defaults do not take
precedence. Other environment settings are preserved. Verify from a fresh
Bash tool call with `./install.sh status .`; it prints the effective author
and committer. If the launcher still overrides them, set those four variables
in the saved web environment too and restart the session.

Saved environment variables are loaded after the web setup script runs. In
manual mode, to also configure global Git identity during setup, export the two
`AGENT_HOOKS_GIT_*` values in the setup script itself. Otherwise setup leaves
global identity unchanged. The plugin configures the session repository at startup.

The same opt-in works with `install.sh claude|codex --user|--project <repo>`.
To configure only Git, including when using the plugin manager:

```sh
AGENT_HOOKS_GIT_NAME="Your Name" \
AGENT_HOOKS_GIT_EMAIL="your-verified-email@example.com" \
  ./install.sh git-identity --project /path/to/repo
```

Use `--user` for global Git config. Neither variable set leaves identity
unchanged; supplying only one is an error. The Git-only and Codex installers
do not alter the calling shell: any existing `GIT_AUTHOR_*` / `GIT_COMMITTER_*`
exports must match your intended identity. The `git-account` plugin runs setup
on `SessionStart`; the other plugins do not configure Git. These settings affect future commits;
existing commits and GitHub authentication are unchanged.

### Remote Git commit signing

The `git-account` plugin configures the remote signing client on `SessionStart`,
including resumed sessions. It uses the same settings as the alternative
Claude and Codex installers.
First run the signing bridge and Lima tunnel on your trusted Mac, and provision
the bridge's executable `signing/git-sign.py` and your **public** Ed25519 key in
the cloud environment. The bridge and its deployment remain in the separate
private repository. The plugin does not start the Mac, create a signing
session, download the private repository, or export a private key.

Set the following variables in the saved cloud environment. For a local
session, export them before starting the agent:

```dotenv
AGENT_HOOKS_SIGN_URL=https://your-signing-tunnel.example.com
AGENT_HOOKS_SIGN_PROGRAM=/opt/git-signing-bridge/signing/git-sign.py
AGENT_HOOKS_SIGN_KEY_FILE=/opt/git-signing-bridge/key.pub
AGENT_HOOKS_SIGN_TOKEN_FILE=/run/secrets/git-signing-token
```

Enable `git-account`, then start a new session. In Claude Code Web, use
`AGENT_HOOKS_SIGN_AUTH=proxy` and a Network secret as described below instead
of the token-file setting. The secret's host must exactly match the tunnel
hostname, with header `Authorization`, prefix `Bearer`, and the token as its
value. The token stays outside the VM. See [Claude network secrets](https://code.claude.com/docs/en/cloud-environments#add-network-secrets).

For manual setup, run `./install.sh claude --project "$PWD"`, use `codex`
instead of `claude` for Codex, or use `git-signing` to configure signing
without registering hooks.
Use `--user` for global Git configuration. Project installation uses worktree
configuration when enabled. Set the Git identity variables above to the name
and email authorized by the bridge; signing setup does not infer an identity
from the public key.

The token file must already exist, be readable only by its owner (mode 600 or
400), and live outside Git repositories. Provision its contents through a
protected secret mechanism. Never put a token in the URL, command arguments,
settings JSON, or chat. The installer validates an HTTPS origin, executable
client, public key, and authorization configuration before changing Git or
installing hooks. It does not contact the service or request a signature during
installation.

If an HTTP secret proxy injects `Authorization: Bearer <session-token>` for the
exact signing hostname, use this instead of a local token file:

```sh
unset AGENT_HOOKS_SIGN_TOKEN_FILE
export AGENT_HOOKS_SIGN_AUTH=proxy
```

Proxy configuration and the network allowlist must be provisioned separately.
The installer cannot verify that the proxy injects the header. To switch back
to a token file, unset `AGENT_HOOKS_SIGN_AUTH` (or set it to `token-file`) and
provide `AGENT_HOOKS_SIGN_TOKEN_FILE` again.

All three of `URL`, `PROGRAM`, and `KEY_FILE` are required when opting in, plus
either a token file or explicit proxy mode. With no signing variables set,
installation leaves existing signing settings unchanged, including previously
enabled remote signing. Partial or invalid settings fail installation.

The startup hook enables `commit.gpgsign`, selects SSH signing, and points Git
at the adapter inside its installed plugin. It persists the URL, client/public-key paths, authorization
mode, and token **path** in Git config; it never reads or saves the token's
contents. Keep the plugin and the configured files at their installed
paths. Later commits use the saved configuration even if setup variables are
absent or stale. Ordinary local signature verification still uses `ssh-keygen`.
`./install.sh status .` reports signing configuration without contacting the
bridge; an actual signed commit is needed to verify connectivity and access.

When the bridge is unavailable, access expires, or the token file disappears,
signing fails and Git aborts the commit. The error tells the agent to ask the
user to renew authorization on the trusted Mac. The adapter does not renew its
own authorization or silently retry unsigned. It does not prevent an explicit
`--no-gpg-sign` or a Git configuration change; agents must not use those to
bypass a requested signature.

`SessionStart` itself cannot block a session. If signing was requested but its
configuration is invalid, the hook records a failed setup and enables Git's
signing requirement, so commits fail until a successful startup repairs it.
It also tells the agent to fix setup before committing. If Git config is
unwritable, the hook can only report that failure. With no opt-in variables,
it leaves existing identity and signing settings unchanged.

For renewal, create a fresh bridge session and replace the protected token
file or proxy secret. Replacing a token at the same path needs no reinstall.
If the tunnel hostname, public key, client path, or token path changed, save
the complete updated variables and start a new session, or rerun the Git-only
installer in an existing session. Quick Tunnel hostnames can
change on restart. Keep the Mac, 1Password, bridge, and tunnel available while
the cloud agent signs commits.

Saved variables and network secrets are available after Claude starts, so the
startup hook performs configuration then. Setup scripts only provision files
and dependencies. For Codex, enable the plugin where hook execution is supported
and trust its hooks with `/hooks`; scripts must exist in the execution
environment. The Git-only installer remains available where plugin hooks are
not deployed. See [Codex plugin hooks](https://developers.openai.com/plugins/build/plugins).
Harness-specific cloud proxy delivery and network policy still need testing
inside the actual cloud environment.

## Extending

- **New check:** add `runtime/checks/<name>.sh`, which reads the neutral event
  (documented at the top of `runtime/lib/common.sh`) and exits 0, 2 or 3.
  Wire it into a plugin's `hooks/hooks.json`, run
  `scripts/sync-runtime.sh`, and add cases to `tests/run.sh`.
- **New language:** add it to `lang_for` (and to `extract` for comments), then
  add a `plugins/coding-<language>/` that passes `--lang <language>`.
- **New skill:** add `plugins/<plugin>/skills/<skill>/SKILL.md` to the plugin
  that owns its workflow. For a new plugin, add both manifests and an entry
  in each marketplace. Keep supporting files inside the plugin.
- **New harness:** teach `normalize` in `runtime/hook.sh` its tool names. If
  its response JSON differs, add a renderer beside `runtime/lib/render.sh`.

## Feature graph skills

`/feature-graph` maps the repo it runs in into a Neo4j knowledge graph:
features, the files they touch, how to verify them, and the interfaces (HTTP
routes, AMQP exchanges, shared tables, gems) the repo exposes or consumes. Run
it once in each repo. Repos link up through shared interfaces: a route that
account-console exposes and customer-console calls becomes one `Interface`
node with an edge from each side. `/verify-changed` reads that graph for the
branch's diff, prints a verification plan that includes other repos to test
or change, and runs the local tests. It never writes to the graph.

Both skills belong to the `feature-graph` plugin and share
`plugins/feature-graph/skills/feature-graph/scripts/graph.py`, a stdlib-only
client for the Neo4j Query API. The model and payload are in
`plugins/feature-graph/skills/feature-graph/references/schema.md`.

Both skills use [AIP v0.3a3](https://github.com/zach-blumenfeld/aip/tree/v0.3a3),
the version evaluated in the [AIP paper](https://arxiv.org/html/2606.04781v1).
Their `SKILL.md` bodies are YAML procedures with typed inputs/outputs, named steps,
and explicit dependencies. Each bundles the unchanged upstream procedure schema
and original instructions in `source/`. AIP describes these execution procedures;
the repository feature graph's Neo4j data model is unchanged. Mapping confirmation
precedes all graph writes, including index initialization. Verification uses a
read-only command adapter and deterministic Git change collection.

Validate the skills offline with:

```sh
python3 -m pip install -r tests/requirements.txt
python3 scripts/validate-aip.py
python3 -B -m unittest discover -s tests -p 'test_aip.py'
```

The test dependencies are only needed for development; the installed graph
clients still use Python's standard library. `tests/run.sh` includes these AIP
checks. They verify the pinned schema, dependencies, typed data flow, bundled
paths, approval ordering, and read-only commands. The upstream AIP validator can
also be run against either skill directory from a checkout of tag `v0.3a3`.
This is conformance to that specification, not a claim of runtime-enforced graph
traversal, certification, or improved task success without behavioral evaluation.

| Env var | |
|---|---|
| `NEO4J_URI` | `neo4j+s://…` (Aura), `neo4j://host:7687` or `http(s)://host:port` |
| `NEO4J_USERNAME`, `NEO4J_PASSWORD` | used by `/feature-graph` |
| `NEO4J_READ_USERNAME`, `NEO4J_READ_PASSWORD` | optional read-only user for `/verify-changed` |
| `NEO4J_DATABASE` | default `neo4j` |

In Claude Code on the web, set these in the environment's variables. With
`NEO4J_URI` set, `tests/run.sh` also runs a round trip against the database
(it creates and then deletes `test-fg/*` nodes).

## LavinMQ transcript stream

`transcript-stream` runs on every `Stop` event, tracks the last published line
per `conversationId`, and publishes only newly appended transcript steps to
LavinMQ's HTTP API (`POST /api/exchanges/{vhost}/{exchange}/publish`) using
Python's standard library. Messages carry `delivery_mode: 2` and set
`x-stream-filter-value` so consumers on a LavinMQ stream queue
(`x-queue-type: stream`) can filter by `conversationId` on the broker. When
`LAVINMQ_URL` is unset or LavinMQ is unreachable, the hook fails open without
advancing the cursor, so the next `Stop` delivers any missed steps.

| Env var | |
|---|---|
| `LAVINMQ_URL` | `http(s)://host:15672` or `amqp(s)://user:pass@host/vhost` |
| `LAVINMQ_USERNAME`, `LAVINMQ_PASSWORD` | Basic auth credentials (default `guest`/`guest` when absent from URL) |
| `LAVINMQ_VHOST` | Virtual host (default `/`, or path from `amqp(s)://`) |
| `LAVINMQ_EXCHANGE` | Exchange name (default `amq.default`) |
| `LAVINMQ_STREAM`, `LAVINMQ_ROUTING_KEY` | Target stream queue / routing key (default `antigravity-transcripts`) |
| `LAVINMQ_STREAM_FILTER` | Optional comma-separated filter tags prepended to `conversationId` in `x-stream-filter-value` |
| `LAVINMQ_ENSURE_STREAM` | Set `true` to declare the durable stream queue via HTTP `PUT /api/queues/...` if missing |
| `LAVINMQ_TRANSCRIPT_MODE` | `compact` (default, `transcript.jsonl`) or `full` (`transcript_full.jsonl` when present) |
| `LAVINMQ_MAX_STEPS` | Optional max steps per HTTP publish batch (`0` = all new steps in one message) |
| `LAVINMQ_STATE_DIR` | Cursor state directory (defaults to `PLUGIN_DATA` or `~/.local/state/agent-hooks/transcript-stream`) |

## Notes

- The `skill-retro` Stop hook asks the model to assess the turn and get user
  approval before creating a skill. The bundled skill documents the Hugging
  Face `upskill` workflow: `upskill generate <task> --from <trace> --output
  <dir>`. The CLI does not support `--from-session`.
- Set `SKILL_MARKETPLACE_REPO` to the marketplace repository path/name to guide
  destination selection for broadly reusable skills. It defaults to
  `marketplace`; project-specific skills belong in the current repository.
- Lint and comment checks fail open. A missing linter, a crashed check or an unknown payload
  lets the action through.
- Codex reports edits as `apply_patch` with the raw patch. `hook.sh` turns each
  file section into a before/after pair. Some Codex builds have been reported
  to fire PreToolUse on `apply_patch` without enforcing the deny
  (openai/codex#27833). The post-shell check still catches comments on the
  next shell command.
- The post-shell comment check compares the work tree against HEAD. If
  uncommitted code already has comments, it keeps flagging them until they are
  removed or committed. Set `NO_NEW_COMMENTS_SCOPE=new-code` to flag only
  comments inside newly added code.

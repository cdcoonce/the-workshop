# afk inbox

How the afk morning state reaches a session, and how to switch it on for a machine. The engine module is `plugins/workbench/machinery/engine/afk_inbox.py`.

## What it shows

- The session-start hook prints a `## afk inbox` section: one header line and the pointer `Run /standup for the items.`
- `/standup` prints the full digest in a `## afk inbox` block, in every mode, marked as data read from GitHub.
- Each of them prints nothing when afk is clean or the feature is not configured on the machine.

## Config

The config file is `~/.workshop/afk-inbox/afk-inbox.toml`. An absent file switches the feature off: no output and no process.

- `afk_checkout`: required. An absolute path to the afk-agent-system checkout.
- `timeout_seconds`: optional, default 10. A finite number greater than 0.

Example file:

```toml
afk_checkout = "/absolute/path/to/afk-agent-system"
timeout_seconds = 10
```

## Warning line

When the file, the checkout or the run has a problem, the feature prints one line instead: `afk inbox unknown: <cause>`. The cause is one of:

- `config unreadable`: the file is not valid TOML, `afk_checkout` is missing or not an absolute path, or `timeout_seconds` is not a finite number greater than 0.
- `checkout missing`: `afk_checkout` is not a directory.
- `timed out`: the run exceeded `timeout_seconds`.
- `failed`: the run could not start or exited with an error.

Nothing from the process's output or from an exception appears in that line.

## Owner steps outside this repository

1. Add a permission allow rule in the vault's own settings for the `uv run python "<engine>/afk_inbox.py"` command, so `/standup` does not prompt.
2. Add the capability to the vault's capabilities index.

---
name: tmux-pair
description: Share a tmux session with the user so both can type commands and read the same pane. Use when the user says "tmux", "pair", "check the pane", "run it in tmux", or wants to work in a shared shell.
---

# Shared tmux session

Default session: `pair` (the user attaches with `tmux attach -t pair`).

## Start (only if missing)
```bash
tmux has-session -t pair 2>/dev/null || tmux new-session -d -s pair -x 200 -y 50
```
Then tell the user to run `tmux attach -t pair`.

## Send
```bash
tmux send-keys -t pair 'cmd here' Enter     # literal text: add -l, then send Enter separately
tmux send-keys -t pair C-c                  # keys: C-c, C-d, Escape, q, Up, etc.
```
For text with quotes or `$`, use `send-keys -l -- "$text"` so tmux doesn't parse it.

## Read
```bash
<skill dir>/wait.sh pair [timeout_s] [lines]   # wait for the prompt to return, print the tail
tmux capture-pane -p -t pair                   # visible screen now
tmux capture-pane -p -t pair -S -500           # with scrollback
```
`wait.sh` sits next to this file. For long-running commands (servers, `tail -f`, REPLs), don't wait: send the
command, then capture-pane after a moment.
When the user says "check the pane", capture it before doing anything else. They may have typed something.

## Hand a command to the user
When the user must run a command themselves (sudo, a login, a step you aren't allowed to run), open a named window
and type it without Enter:
```bash
tmux new-window -t pair -n <what-it-does>
tmux send-keys -t pair:<what-it-does> -l -- "$cmd"
```
Tell the user the window name. Read the result with capture-pane; never ask them to paste it.

## Layout
Put long-lived processes in their own window (`tmux new-window -t pair -n server -c <dir>`) and target them as `pair:server`.
Keep window 0 for the conversation. Kill only windows you created, and never kill the session without asking.

## Rules
- Commands sent to the pane bypass the agent's permission prompts, so apply the same judgment you would in a
  normal shell. Never send destructive, outward-facing or hardware-controlling commands (deploys, service
  restarts, deletes, pushes) without the user's explicit go-ahead for that specific command.
- Don't paste secrets into the pane, and don't echo env files.
- Don't interrupt (C-c) something the user started unless they ask.

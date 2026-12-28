#!/usr/bin/env bash
# Usage: wait.sh <target> [timeout_s] [lines]
# Waits until the pane is back at a shell prompt and output is stable, then prints the last N lines.
t=${1:-pair}; timeout=${2:-60}; lines=${3:-60}
shells="bash zsh sh fish"
end=$((SECONDS+timeout)); prev=""
while (( SECONDS < end )); do
  cmd=$(tmux display -p -t "$t" '#{pane_current_command}')
  cur=$(tmux capture-pane -p -t "$t" | sed '/^$/d' | tail -n "$lines")
  if [[ " $shells " == *" $cmd "* && "$cur" == "$prev" ]]; then echo "$cur"; exit 0; fi
  prev=$cur; sleep 0.5
done
echo "$cur"; echo "[wait.sh: timed out after ${timeout}s; pane running: $cmd]"; exit 1

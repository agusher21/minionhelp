#!/bin/bash
# Run one MinionHelp demo step, streaming combined output to its log file.
# Usage: demo-step.sh <step>   (step = version | q1 | q2 | q3)
# The log is truncated at start so the terminal page can tail it cleanly.
# Model: SandBase deepseek/deepseek-v4.1-flash:free (Vella's funded key,
# SANDBASE_API_KEY in ~/.hermes/.env, mapped to OPENAI_COMPATIBLE_API_KEY
# in the server environment; key value never printed). Groq daily budgets
# were exhausted on the 5 Dec 07:30 run — SandBase is the retry lane.
# --timeout 600, --verify 1 for Q1, --verify 1 for Q2/Q3 (shorter turns,
# less memory). Turns take ~4 min on this reasoning model.
set -u
STEP="${1:?step required}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOGDIR="/tmp/minionhelp-video"
mkdir -p "$LOGDIR"
LOG="$LOGDIR/$STEP.log"
: > "$LOG"
PY=".venv/bin/python"  # relative: the script cds to $ROOT first, so the
# terminal shows a short readable command line.

run() {
    echo "\$ $*" | tee -a "$LOG"
    # stdbuf keeps the dots + lines flowing; 2>&1 merges stderr (progress)
    stdbuf -oL -eL "$@" >> "$LOG" 2>&1
    echo "[exit=$?]" | tee -a "$LOG"
}

cd "$ROOT" || exit 1
case "$STEP" in
    version)
        run "$PY" minionhelp.py version
        ;;
    q1)
        run "$PY" minionhelp.py --provider sandbase --model deepseek/deepseek-v4.1-flash:free \
            --user demo-q1d --timeout 600 \
            ask "How do I configure the Cortensor provider in OpenMinion?" \
            --verify 1
        ;;
    q2)
        echo "\$ printf 'yes\n' | .venv/bin/python minionhelp.py --provider sandbase --model deepseek/deepseek-v4.1-flash:free --user demo-q2b --timeout 600 ask \"I get ConfigManagerError...\" --verify 1" | tee -a "$LOG"
        printf 'yes\n' | stdbuf -oL -eL "$PY" minionhelp.py \
            --provider sandbase --model deepseek/deepseek-v4.1-flash:free \
            --user demo-q2b --timeout 600 \
            ask "I get ConfigManagerError: config file not found: .openminion/agents.json in a fresh folder. What do I do?" \
            --verify 1 >> "$LOG" 2>&1
        echo "[exit=$?]" | tee -a "$LOG"
        ;;
    q3)
        run "$PY" minionhelp.py --provider sandbase --model deepseek/deepseek-v4.1-flash:free \
            --user demo-q3b --timeout 600 \
            ask "What is the difference between Agent.run and Agent.run_stream, and when does approval_callback fire?" \
            --verify 1
        ;;
    *)
        echo "unknown step: $STEP" | tee -a "$LOG"
        exit 2
        ;;
esac

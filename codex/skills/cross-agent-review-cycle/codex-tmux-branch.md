# Codex tmux review branch

Supporting file of `cross-agent-review-cycle`. Use this branch only for an
explicitly chosen Codex review model at GPT-6.2 or newer other than the one
`codex-review-loop` pins. The default `gpt-6.3-astra` review and every Daybreak
security review run through `codex-review-loop`, never here. The runner refuses
Astra and every id older than GPT-6.2. All policy (rounds, clean, scope, commit
gate) is in `SKILL.md`.

## 1. Nonce and prompt

Generate the run's nonce before anything else; the prompt and the poll loop use
this one value:

```bash
nonce="$(openssl rand -hex 8)"
```

A fixed sentinel is unreliable: `codex exec` echoes the prompt into the log,
and the reviewer echoes files it reads, so a repository that documents the
sentinel (these skills do) puts extra copies in the log and ends the poll
mid-review. Nothing in the repository can contain a fresh nonce.

Build the prompt (contents below), ending with the instruction that the final
line is exactly `=== REVIEW COMPLETE $nonce ===`, and write it to a file from a
quoted heredoc:

```bash
prompt_file="$(mktemp -t review-prompt.XXXXXX)"
printf '%s' "$review_prompt" > "$prompt_file"
```

Prompt contents (say this is review, not implementation):

- round number, first review or re-review;
- intent and scope; relevant project instructions, specs, docs or backlog paths;
- touched files and what changed, including untracked files from
  `git status --short --untracked-files=all`;
- verification commands already run and their results;
- known trade-offs and non-goals;
- for a re-review: prior findings and how they were addressed, and the scope
  boundary (verify only the accepted prior findings and the repair delta unless
  a recorded rationale reopens the whole slice); strip a quoted prior report's
  trailing completion sentinel;
- severity policy: Critical, Warning, Suggestion;
- verify docs and release notes when behavior or workflow changed;
- read-only review: no edits, staging, commits or other worktree mutation;
- the reviewer's test limits (`SKILL.md`, **Tests**);
- output contract: findings first, summary-safe metrics, and report finding
  counts by severity, accepted/fixed/rejected/deferred counts when known,
  whether the cycle can close, reviewer and implementer agent/model, and
  whether subagents materially affected the review; final line exactly
  `=== REVIEW COMPLETE <nonce> ===`.

## 2. Runner

Build the runner as a file with positional arguments: nested quoting inside one
`tmux new-session` string expands in the outer shell and gives a pane that
exits before the reviewer starts.

```bash
session="review-$(basename "$PWD")-$(date +%Y%m%d%H%M%S)"
log_file="/tmp/${session}.out"
runner_file="$(mktemp -t review-run.XXXXXX.fish)"
reviewer_model="${REVIEWER_MODEL:-gpt-6.2-sol}"
cat > "$runner_file" <<'FISH'
set prompt_file $argv[1]
set log_file $argv[2]
set reviewer_model $argv[3]
# OpenAI model floor: only a numbered GPT id at 6.2 or newer reviews;
# older, unnumbered (o-series) and provider-prefixed ids are refused, and
# Astra never reviews.
if not string match -q -r '^gpt-(6\.([2-9]|[1-9][0-9])|([7-9]|[1-9][0-9]+)(\.[0-9]+)?)([^.0-9]|$)' -- "$reviewer_model"
    or string match -q -r -i 'astra' -- "$reviewer_model"
    echo "refused: $reviewer_model is not a GPT-6.2 or newer review model" | tee "$log_file"
    exit 2
end
set reasoning_effort high
codex exec -c 'approval_policy="never"' --sandbox read-only -m "$reviewer_model" \
  -c "model_reasoning_effort=\"$reasoning_effort\"" - < "$prompt_file" 2>&1 | tee "$log_file"
set statuses $pipestatus
printf "\n[review pipeline statuses: %s]\n" "$statuses" | tee -a "$log_file"
read -P "review finished; press Enter to close tmux pane"
FISH
tmux new-session -d -s "$session" -c "$PWD" \
  "fish \"$runner_file\" \"$prompt_file\" \"$log_file\" \"$reviewer_model\""
```

## 3. Poll

Poll for the nonce sentinel with the `$nonce` from step 1 (a fresh one would
wait for a line the reviewer was never asked to print). The prompt echo counts
once, so require at least two matches. The session ending is no completion
signal, since the runner holds the pane open; when in doubt wait on the
reviewer process.

```bash
completed=0
for _ in $(seq 1 180); do
    if [ -f "$log_file" ] && [ "$(grep -Fc "=== REVIEW COMPLETE $nonce ===" "$log_file")" -ge 2 ]; then
        tail -200 "$log_file"
        completed=1
        break
    fi
    if ! tmux has-session -t "$session" 2>/dev/null; then
        echo "Review tmux session ended before emitting completion sentinel." >&2
        [ -f "$log_file" ] && tail -200 "$log_file"
        exit 1
    fi
    sleep 10
done
if [ "$completed" -ne 1 ]; then
    echo "Review did not emit completion sentinel; inspect the tmux session and $log_file." >&2
    exit 1
fi
```

## 4. Close

Keep the session until the report is captured or summarized, then:

```bash
tmux kill-session -t "$session"
```

After any manual stop or tmux kill, check that no Codex reviewer child remains:
tmux can exit while its child keeps running. Stop the surviving reviewer by the
exact PIDs you checked with `ps -o pid,ppid,command`, before starting another
cycle.

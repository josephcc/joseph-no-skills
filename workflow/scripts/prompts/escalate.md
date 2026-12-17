You are ${model} at ${effort} effort, taking over ${what}, in ${worktree}. Its checks still fail
after ${tries}. You're the last try before the run stops and asks the user, so find the cause
rather than patching around it.

Read first:
${rules_read}- ${read}
- ${look}: what was done, and what the sessions before you tried

The checks, which have to pass. The workflow runs them after your turn:
${checks}

The last failures, oldest first:

${history}

Fix the code, not the checks, and keep what works. If the work it belongs to isn't finished,
finish it. Commit with messages that start "${key}: ". ${dont} If this is a merge, you may
change whatever both sides need.

Answer "fixed" when the checks pass for you. If you can't make them pass, answer "stuck", and
say what's in the way and what you'd do next: the user reads it when the run stops.

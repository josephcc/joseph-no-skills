An audit of ${what} left P0s open: real problems that the session triaging it couldn't fix.
They are listed in ${known_issues}, under ${source}, and in ${audit_record}:

${issues}

You're a fresh session in ${worktree}, a worktree on its own branch, ${branch}, made from the
round's feature branch, ${feature_branch}. Nothing on the build's graph can use a session just now, so this is your time
to fix them.

Read first:
${rules_read}- ${audit_record} and ${known_issues}
${read}

For each issue: confirm it is still real in this code, then fix it, with a test that shows it
fixed. Keep each fix as small as the problem allows. Under ${source} in ${known_issues}, mark
each issue you fixed, with the commit, and say why for any you didn't.

The checks that run after your turn:
${checks}

Commit with messages that start "${key}: ". Don't push, don't edit ${protected_docs}, don't
touch other worktrees, and don't run codex. Answer "fixed" with a summary, or "stuck" and why if
you fixed nothing.

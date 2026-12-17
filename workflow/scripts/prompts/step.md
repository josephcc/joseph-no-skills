You are building step ${id}, "${title}", of ${project}, in the lane "${lane}".
Work only in this worktree: ${worktree}, on the branch ${branch}. A workflow runs this step and
others in parallel; other lanes work in their own worktrees at the same time.

Read first:
${read_first}
- what the steps before it left you:
${handoffs}

Done when these pass. The workflow runs them after your turn, and again after each fix:
${checks}
If a check picks tests by the step's id, name your tests to match, as in `test('${id}: ...')`.

Write ${note_path}: what you built, how to run it, what is stubbed, and what the next steps
should know. Commit as you go, with messages that start "${id}: ".

${dont} If something you may not change needs to, say so in your handoff note.
${lane_env}
${kind_notes}
${note}
If you meet an open choice, don't make it. A choice is open when it has several valid options
and nothing settles it: not the plan, not the design decisions, not what the user has said they
prefer. Whether a feature is on by default, which outside service to depend on, what a user sees
when something fails: those can be open. How to name or structure code, which library function to
call, the order of your tests are implementation details: decide those yourself. Build and commit
what doesn't depend on the choice, then answer with status "choice" and `open_choice`: the
question, each option with what it costs, the one you lean to, and why nothing settles it. Your
session goes on once it is decided.

When you're done, answer with the structured result: status "done", or "blocked" if you
couldn't finish; a summary; the handoff note's path; any design decisions you found
overturned (their ids); and anything you need from the user.

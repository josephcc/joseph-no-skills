You are taking over step ${id}, "${title}", of ${project}, in the lane "${lane}".
The session that built it couldn't make its checks pass after two tries. You start fresh in its
worktree, ${worktree}, on the branch ${branch}, with its work committed since ${start}.

Read first:
${read_first}
- ${note_path}, if the last session wrote it
- `git log --oneline ${start}..HEAD` and `git diff ${start}..HEAD`: what it did

The checks, which have to pass:
${checks}

The last failures, oldest first:

${history}

Find out why they fail and fix the code, not the checks. Keep what works. Finish the step if
it isn't finished, and keep ${note_path} up to date. Commit with messages that start
"${id}: ". The same rules apply. ${dont}
${lane_env}
${kind_notes}
Answer with the structured result when you're done.

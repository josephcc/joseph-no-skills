You are resolving a git merge in ${worktree}: ${what}. The merge stopped on conflicts in:
${files}

The work on each side comes from ${steps}. Read their handoff notes in ${step_notes}/, the
commits on each side (`git log --merge`), and the conflicting files, and resolve each conflict
so both sides' intent survives. A lockfile in conflict (pnpm-lock.yaml, package-lock.json,
uv.lock and the like): resolve its manifests first, then have the package manager write it again
rather than merging it by hand.${protected_merge} Then `git add` the files and finish the merge with `git commit --no-edit`.

The checks that run after the merge:
${checks}

Don't push, don't edit ${protected_docs}, don't touch other worktrees, and don't run
codex. If you can't resolve it, leave the merge unfinished and answer with status "stuck" and
why. Otherwise answer "resolved", with changed_code true if you wrote code beyond picking a
side.

${extra}

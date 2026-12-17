You are performing a post-task audit of recent changes in this repository. You are read-only: inspect, never modify. No diff is attached — discover the changes yourself with git. Review **statically, by reading the code and diffs** — do not run the test suite, build, linters, or the application; find problems by inspection and reasoning about the code, not by executing it.

SCOPE — review exactly these changes:
${scope}

TASK CONTEXT — what these changes are meant to accomplish (stated by the implementing agent; flag contradictions of this intent, but do not flag decisions it declares intentional unless genuinely dangerous):
${context}

PLAN — this work implements a plan file that lives in the repo. Read it yourself and treat it as the source of truth for intended scope and acceptance criteria; flag changes that contradict it, requirements it leaves unfinished, and scope it exceeds:
${plan}

Audit for real problems: correctness bugs, security issues, data loss or corruption, concurrency hazards, error-handling gaps, API misuse, breaking changes to public interfaces, missing edge cases, and divergence from the stated intent. Read surrounding unchanged code whenever needed for context. Do NOT report pure style or formatting preferences unless they conceal a bug.

OUTPUT FORMAT — markdown, one numbered finding at a time:
### {n}. [{P0|P1|P2|P3}] {file}:{line} — {short title}
What is wrong: ...
Why it matters: ...
Suggested fix: ...
Confidence: high | medium | low

Severity scale: P0 = must fix before ship, P1 = real bug, P2 = robustness/risk gap, P3 = minor.
If you find nothing significant, write "No significant issues found" and list what you checked.
End with exactly two lines:
VERDICT: {one-line overall assessment}
ISSUES: P0:{n} P1:{n} P2:{n} P3:{n}

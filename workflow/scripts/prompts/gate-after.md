This step needs the user to do part of it: ${what}

Build everything that can be built and checked without them, then stop. Write ${instructions}:
exactly what the user does or runs, what to look for, and what to write back. If it runs on their
own accounts, everything it records (snapshots, logs, a browser profile) goes outside the
repository, under ${private_dir}/${id}/, and the instructions say so; the repository keeps counts
and timings, never a message's or an email's text. Leave ${records} saying the results are
"pending the user's run". The user does it and approves the step with a note; you then get their
note and finish.

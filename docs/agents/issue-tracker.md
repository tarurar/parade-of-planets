# GitHub Issues

Use `gh` from this clone. Before filing the first issue in a session, run
`gh repo view --json nameWithOwner` and confirm the target is
`tarurar/parade-of-planets`. If it differs, ask the user before filing.

## Issues and specs

- Publish with `gh issue create --title "..." --body-file -`. Use a heredoc for multiline text.
- Fetch a ticket with `gh issue view <n> --json number,title,body,labels,comments`.
- List open issues with `gh issue list --state open --json number,title,body,labels,comments`. Filter by `--label` as needed.
- Change labels with `gh issue edit <n> --add-label "..."` or `--remove-label "..."`.
- Comment with `gh issue comment <n> --body "..."`. Post the explanation before running `gh issue close <n>`, even if the issue may already be closed.

## Parents and blockers

- Create a child with `gh issue create --parent <parent>` or link it later with `gh issue edit <parent> --add-sub-issue <child>`.
- Use `gh issue create --blocked-by <n>,<n>` or `gh issue edit <child> --add-blocked-by <blocker>`.
- Check `gh issue view <n> --json blockedBy`. Work can start when all blockers are closed.
- If native links are unavailable, list children in the parent’s task list and put `Part of #<parent>` and any `Blocked by: #<n>` lines at the top of the child.

## Pull requests

**PRs as a request surface: no.**

Keep external PRs out of triage unless this flag changes to `yes`.
If enabled, use the same labels and states with `gh pr`. Read the body,
comments and diff. For an ambiguous number, try `gh pr view <n>` first,
then `gh issue view <n>`.

## Wayfinding

Use one `wayfinder:map` issue with Notes, Decisions so far and Fog sections.
Link child issues in map order and label each `wayfinder:research`,
`wayfinder:prototype`, `wayfinder:grilling` or `wayfinder:task`.

Take the first open, unassigned child with no open blockers. Claim it with
`gh issue edit <n> --add-assignee @me` before starting. Comment with the
answer, close the child and add a summary and link under Decisions so far.

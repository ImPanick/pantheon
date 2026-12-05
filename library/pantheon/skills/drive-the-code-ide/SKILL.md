---
name: drive-the-code-ide
description: Work in the person's Code page from a chat: find and open the project so their Code page follows you, check problems and tests, and leave each change waiting for their review.
version: 1.0.0
category: code
tags: [code, ide, project, editor, review, tests, problems, workspace, coding, mcp]
requires_toolsets: [code]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A coding task in one of the person's projects: building, fixing or changing an app, a site or a script, or answering how a project works, while the person may be watching in the Code page.

## Procedure

1. Find the project. `code` with `{"action": "projects"}` lists the person's projects; pick the one the task names. For a new project, make its folder in the projects folder first, then open it.
2. Open it: `{"action": "open", "project": "<name>"}`. The person's Code page moves to it, or offers to, so they can watch the work. Open again whenever the work moves to another project.
3. Get the lay of the land before changing anything: `{"action": "tree"}` for the top folder, `{"action": "search", "query": "<name>"}` for where something lives, and the project's own README and config files.
4. Look at what already waits: `{"action": "pending"}` lists changes still waiting for the person's review. Build on them; do not redo or undo them unasked.
5. Make the change in small steps with your file tools. Every change waits for the person to accept or deny it in the Code page, so make each one easy to review: one purpose, no unrelated reformatting.
6. Check it: `{"action": "problems"}` for the language servers' errors, then `{"action": "tests"}` and `{"action": "run_tests", "ids": [...]}` for the tests that cover the change (or `{"action": "run_tests"}` for all). Read failures with `{"action": "test_results"}` and fix before you report.
7. Report what changed (files and why), what you checked, and what is left. Say that the changes wait for review in the Code page.

## Pitfalls

- Working in the person's home or projects folder itself instead of one project: open the project first.
- Calling a change done while problems or failing tests remain.
- Large mixed changes the person cannot review in one look.
- Pantheon's own folders are never a project; the tool refuses them, so do not try another way in.

## Verification

- The project is open in the Code page, problems and the covering tests are clean, and the report names every changed file.

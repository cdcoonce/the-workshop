---
name: jira-items
description: Create Jira items consistently, singly or from a task list. Use when asked to add a Jira item or ticket, or put tasks in Jira.
---

# Jira Items

Add Jira items the same way every time: right type, existing epic, board labels, assigned to the requester, proofread before anything is created. Rules for types, epics, labels and titles: [references/conventions.md](references/conventions.md). Reading a task list and recording keys: [references/task-list.md](references/task-list.md).

## 1. Connect and read the board

1. Find a connector that exposes Jira tools. If none does, or calls return 403 (a connector holding only Confluence scopes does this), stop. Name the missing connector or scope, tell the user to authorize it, keep any draft, create nothing. Do not work around it with a browser or raw API calls.
2. Resolve the cloud id and the requester's account id (`atlassianUserInfo`). The project is the one the request names, else DAA1.
3. Read the board live: issue types, existing epics, labels in use. Never trust a remembered list.

## 2. Shape the items

- One item or a task list? For a list, select and map lines per `task-list.md`.
- Pick type, epic, labels and description per `conventions.md`. A small step or an ask of someone is a Subtask under a parent Story.
- No epic fits: propose new epics once, grouped by project, in the preview.

## 3. Preview and approval

- One item: show type, epic, labels, assignee and description in the reply.
- Two or more: write a draft file grouped by epic (location in `task-list.md`).
- Wait for approval before creating anything. A request to "add" them is not approval, and a deadline does not waive it; the proofread is the point.

## 4. Create

Order: epics, then Stories, Tasks and Bugs under their epic, then Subtasks under their parent. Assignee is the requester unless the request names someone else. Due dates go in the due date field.

After each create, write the new key beside that item in the draft. On any error stop at the first failure and report the keys created so far. To resume, create only the items with no key. Never recreate from the top: there is no delete tool, so a repeat leaves duplicates.

## 5. Verify

Search the new keys once and check type, assignee and parent against the draft. The create response does not show the parent link, so it is not proof. Report mismatches plainly, including any unassigned or unlinked item.

## 6. Record

In the vault, write each key on its project note, not on the task line (`task-list.md`). Tell the user the keys, the epics created, and that new issues land in the project's default status.

## Out of scope

Status changes and worklogs, comments on existing issues, triage of incoming tickets, bulk edits of existing issues, and duplicate search before creating (a batch re-run resumes by key instead).

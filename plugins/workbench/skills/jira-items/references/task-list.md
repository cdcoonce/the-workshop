# Task List

How to turn a task list into Jira items. Written for the vault's `work/Tasks.md`; any other list is treated the same way after the user confirms which items count.

## Format of the source

`work/Tasks.md` holds one-liners: `- [ ] Title (due YYYY-MM-DD) [[project-note]]`, titles at most 90 characters, one trailing wikilink to the project note. Sections: Today, Active (a heading per project), Waiting On, Someday, Done.

## Which lines qualify

- File open lines under Today and Active.
- Skip Waiting On (the next move is someone else's), Someday, and Done.
- Skip lines already in Jira, such as titles that name an existing key.
- Housekeeping lines ("Recheck...", "Verify...") are notes to self. Ask before filing them; do not file by default.

## Mapping a line

- Title: the line without the wikilink. Move `(due YYYY-MM-DD)` into the due date field.
- Epic: the project the line sits under; match it to an existing epic by name.
- Description: facts from the linked project note only. Write "unknown" over guessing.
- An "Ask X" or "Request X" line becomes a Subtask under a Story built from the goal it serves.

## The draft file

For two or more items, write `thinking/YYYY-MM-DD-jira-draft.md` in the vault, grouped by epic, one entry per item with type, title, labels and description, plus a link to `[[work/Tasks]]`. As items are created, add each key beside its entry so a re-run can resume. Outside the vault, put the draft where the user names.

## Recording keys

After the verify search, write each key on the linked project note, in its Decisions or status section, for example `Jira: DAA1-77 Fall25 load follow-ups`. Do not edit the task line: `Tasks.md` stays one-liners with no extras, because status and history belong on the project note. Keep the project note valid (frontmatter and wikilinks intact).

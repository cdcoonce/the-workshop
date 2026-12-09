# Conventions

Rules that make items come out the same every time. The board's own state is read live on every run; this file holds only the rules, never lists of epics or labels, which go stale.

## Read the board live

- Issue types: the project's issue type metadata. Do not assume a type exists.
- Existing epics: search `project = <KEY> AND issuetype = Epic`.
- Labels in use: search recent issues and collect their labels. Search results can be very large; save them to a file and query with `jq` instead of reading them whole.

## Type rules

| Type    | Use for                                                               | Example                                        |
| ------- | --------------------------------------------------------------------- | ---------------------------------------------- |
| Story   | A deliverable someone can see working                                 | Onboard a site, replace a data pull, plan a cutover |
| Task    | Plain work with no visible deliverable                                | Add a timeout, open an MR, file an issue       |
| Bug     | A defect or leftover error                                            | Fix broken navigation, resolve an error alert  |
| Subtask | A small step, or an ask of someone, under a parent Story or Task      | Request a missing row from a colleague         |

An "ask X" item is always a Subtask. If no parent exists, create the parent Story from the goal the ask serves; never leave an orphan ask.

## Epics

- One epic per project or workstream. An ongoing product is a fine epic.
- Reuse an existing epic whose summary matches the project. Propose a new epic only when none fits, and only in the preview, never silently.
- A single unrelated item may stay standalone with no epic.

## Labels

- 1 to 3 per item: the topic plus the technology (for example Snowflake, Dagster, OneStream).
- Reuse the board's existing spelling and capitalization. Add a new label only when nothing in use fits.

## Titles and descriptions

- Titles: sentence case, verb first. Add a topic prefix ("SAP:") only where the board already uses that prefix for the topic.
- Descriptions: one or two sentences using only facts from the source. Write "unknown" rather than invent.

## Assignee

The requester, resolved from the connector's user info, unless the request names someone else. Never leave an item unassigned.

## Tool notes

- `parent` on create links a Story, Task or Bug to its epic and a Subtask to its parent (confirmed by search; the response itself omits it).
- Labels and `duedate` go in `additional_fields`. The Subtask type name is `Subtask`.
- New issues land in the project's default status. Move one only when asked, per `comments.md`.

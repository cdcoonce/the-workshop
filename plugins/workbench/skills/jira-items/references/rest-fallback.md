# REST fallback (no Jira connector)

Use this only when no connector exposes Jira tools. A connector stays the first choice.

## Token

- An Atlassian API token for the requester, stored in the OS keychain. On macOS: service `jira-api-token`, account the requester's Atlassian email.
- If it is missing, tell the user how to create one (Atlassian account settings, API tokens) and how to store it. The token can go from the clipboard straight to the keychain (`security add-generic-password -U -a <email> -s jira-api-token -w "$(pbpaste)"`). Never ask them to paste it into the chat.
- Never print, log or echo the token, never write it to a file, and never put it in a command's arguments where other processes can see it. Read it from the keychain inside the script that makes the call.
- Do not rely on harness secret injection unless a check shows the value actually arrives (a length check, never the value). Some harnesses store secrets but inject empty values.

## Calls

- Base: `https://<site>.atlassian.net/rest/api/3/`, basic auth with the requester's email and the token.
- Check the connection with `GET myself` and confirm the display name before anything else.
- Search: `GET search/jql` with `jql`, `fields` and `maxResults`. The older `search` endpoint is retired.
- Create: `POST issue`. Comment: `POST issue/<key>/comment` with an Atlassian Document Format body. Edit a comment: `PUT issue/<key>/comment/<id>`.
- Status: `GET issue/<key>/transitions`, then `POST` the chosen transition id, then read the issue back.
- Every gate in SKILL.md still applies: preview and approval, resume by key, verify by search.

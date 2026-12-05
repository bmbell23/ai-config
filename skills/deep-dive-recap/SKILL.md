---
name: deep-dive-recap
description: Recap a deep-dive meeting (one topic = one Jira ticket) into its tickets. Reads the Teams transcript a few hours after the meeting ends, splits it by topic, and posts one Jira comment per ticket named in the meeting (what was discussed, the decision, next steps with owners, due dates). Topics without a ticket are proposed for Brandon's `go`, never filed. No "For you", no Confluence notes, no retry. Args are `<title> | <start ISO>`. Use when agent-bus runs `deep-dive-recap` (queued by `meeting-plan`), or when asked to "recap the deep-dive".
---

# Deep-dive recap

The deep-dive is the team's room for topics too big for standup. Its rule: one topic is one Jira ticket, named up front. Brandon doesn't attend, so the tickets are the record. This run is the safety net: it posts what was said to each ticket. The topic owners still own their next steps.

Runs on Sonnet, once, `deep_dive.delay_h` hours after the meeting ends. Args: `<title> | <start ISO>`, as `meeting-plan` writes them. With no `| <start>`, use the most recent occurrence of `<title>` that has already ended.

## Config

Read `../meeting-recap/meeting-recap.local.yaml` (gitignored; copy it from the `.example` next to it). This skill uses `tz` and the `deep_dive` block. Every key is optional; these are the defaults:

```yaml
deep_dive:
  titles: [Deep-Dive]        # title substrings meeting-plan sends here instead of meeting-recap
  delay_h: 3                 # hours after the meeting's end
  projects: [SFAP, MLAI, DO, DCO, DDNDO, DOR, EXR]   # project keys that count when said or pasted
  jira_url: https://jira.example.com                 # for links; none = plain keys
```

## 1. Transcript

Follow meeting-recap §1 (`../meeting-recap/SKILL.md`) steps 1, 2, 4 and 5, with two changes:

- **Window.** The event's `meetingTranscriptUrl` carries `start`/`end` for the scheduled slot. Swap them for `<start> − 30 min` and now, so an early start or an overrun isn't lost. Keep only the cues inside that window.
- **No retry.** If the transcript isn't ready, you have no access, there's no transcript URL, or no cues fall in the window (nobody came, or nobody recorded), reply with this one line and stop. Write nothing and queue no `[[at:]]`:
  `No transcript for ‹title› ‹date›: ‹why›. Nothing posted. Rerun with !deep-dive-recap ‹args›.`

## 2. Ticket keys

Collect every key named in this meeting, from three places:

1. **Transcript.** Speech-to-text writes a key as `OPS-123`, `OPS 123`, `ops 123` or `O.P.S. 123`. Search the cue text with `python3 -I`, using the configured projects, longest first:
   ```python
   P = "|".join(sorted(projects, key=len, reverse=True))
   L = "|".join(r"\.?\s?".join(p) for p in sorted(projects, key=len, reverse=True))  # O.P.S. / O P S
   rx = re.compile(rf"\b({P}|{L})\.?\s*[-–]?\s*(\d{{2,6}})\b", re.I)
   ```
   Normalize the project part (strip dots and spaces, upper-case it). Record the key, `HH:MM`, and the speaker.
2. **Meeting chat.** The event's `onlineMeeting.joinUrl` holds the chat id: URL-decode it and take `19:meeting_…@thread.v2`. Run `chat_message_search` with query `*` from `<start> − 30 min` to now, and keep the hits whose `chatId` is that id. If a summary is cut off, `read_resource` its `uri`. Take keys and `…/browse/<KEY>` links.
3. **Event body.** Keys or links in an agenda, if there is one.

Check each key with `get_issue` (fields `summary,status,assignee`), and drop the ones that 404. Speech-to-text makes false hits ("we ran ops 300 times" becomes OPS-300). Keep a key heard only in the transcript only if its summary fits what was being discussed around it. Keys from the chat or the body count as named.

## 3. Topics

Squash the transcript as meeting-recap §2 says: merge consecutive cues into `HH:MM Name: gist`, drop filler, and follow the room-mic rule. Then cut it into topics. A topic starts when someone names a ticket or changes the subject, and runs until the next one. Fold a short aside (under ~2 min, no decision or next step) into its neighbour or drop it.

For each topic keep:
- **Ticket**: the key named for it (§2). If two keys come up in one topic, the ticket is the one the discussion is about, and the comment mentions the other. If one key spans two topics, post one comment that covers both.
- **Discussed**: 2–5 bullets of substance.
- **Decision**: what was agreed and by whom, or "none recorded".
- **Next steps**: `Owner: action (due ‹date›)`. Give a due date only if one was said. Turn relative dates into a date from the meeting day and keep the words, e.g. `due Fri 2026-12-04 ("by Friday")`. If no owner was named, write `(owner inferred)` or `owner unclear`.
- **Open questions** left unanswered. A line that names Brandon or asks him something goes here as `For Brandon: ‹ask›` and also in the reply. There's no For you section: he wasn't there.
- **People**: who spoke on it.

## 4. Jira comments

Post one comment per ticket with `add_comment` (plain text: a blank line starts a paragraph, `- ` starts a bullet). Comments post as Brandon, so the first line says it's automated:

```
Deep-dive recap (automated, from the Teams transcript): ‹title›, ‹YYYY-MM-DD HH:MM› UTC

Discussed:
- …

Decision: ‹one line, or "none recorded"›

Next steps:
- ‹Owner›: ‹action› (due ‹date› | no date given)

Open questions:
- …

People: ‹names›
Next steps stay with the topic owner. Reply here to correct anything.
```

Leave out **Open questions** if there are none.

- **Rerun-safe.** Before posting, read the ticket's latest comments (`execute_rest_api` GET `issue/<KEY>/comment` with params `orderBy=-created`, `maxResults=20`). If one already starts `Deep-dive recap (automated` with the same date and time, skip that ticket and mark it "already posted".
- Quote at most one sentence. No raw transcript, no @mentions, no email addresses.
- Only add the comment. Don't change status, fields, assignee or links.
- If a comment fails, carry on with the rest and put the key and the exact error in the reply.

## 5. Topics without a ticket

The rule is "no ticket, no topic", so Brandon wants to see these. For each one:
- Search the way meeting-recap §3 "Find a ticket" does. If there's a clear open match, list it under **Likely tickets**. Post nothing there yet.
- If nothing matches, list it under **Proposed tickets** as `title · type · teammate` (meeting-recap §3 "Make a ticket"). File nothing.

When Brandon replies `go` in this thread (`go`, `go 1,3`, or "go, but 2 is OPS-12"):
- post the §4 comment to each Likely ticket he kept (reread the transcript for those topics if this turn doesn't have it);
- draft each Proposed ticket as a `[[ticket-draft: @<agent>]]` block, exactly as meeting-recap §3 says, with the topic's recap in the body.

## 6. Reply

Penny posts this to Brandon:

```
**‹title›** · ‹date› ‹HH:MM›–‹HH:MM› ‹tz› · ‹N› topics · ‹M› tickets updated
- [KEY](‹jira_url›/browse/KEY) ‹summary›: ‹decision or next step, one line› · posted | already posted | failed: ‹error›
**For Brandon:** ‹HH:MM Name: ask → KEY›   (only if any)
**Likely tickets** (not named in the meeting; reply `go` to post there): ‹n. topic → KEY summary›
**Proposed tickets** (no ticket named; reply `go` to file): ‹n. title · type · teammate›
```

Number the Likely and Proposed lists in one sequence, so `go 1,3` can only mean one thing. Name teammates without an `@`, since an `@` would wake them.

## Don'ts
- Don't file tickets, and don't post on Likely tickets, before Brandon's `go`.
- Don't write Confluence pages, post to Teams, or send mail.
- Don't queue retries.
- Don't invent owners, dates or decisions. If the transcript doesn't say, write "unclear".

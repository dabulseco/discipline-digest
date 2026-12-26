# Cybersecurity news knowledge base: design

Date: 2026-12-25
Status: approved by the owner

Items marked **(call)** are the designer's proposals, not something the owner asked for. Everything else was requested or agreed in conversation.

## Intent

The owner writes and creates resources about cybersecurity. They want a continually updated collection of news and learning standards to draw from while writing. What they need is usually spread over several entries on a topic, not found in one article.

The app will later be shared on GitHub with faculty in the AI-STEPS project, as an example of what they can do for their own work. It must therefore be installable and understandable by someone who is not a developer.

## Goals

1. Send the app links, or plain search text, with little effort.
2. Have it read each page or PDF, summarize it with three models, and have a primary model merge the results.
3. Store results so they can be searched, filtered, sorted, categorized and displayed dynamically.
4. Create cited briefs that combine many entries on a topic or a typed question.
5. Search the web on demand and on schedules created in the UI.
6. Share one collection between machines and people through a Google Drive folder that each user configures.
7. Run on macOS, Windows 11 and Linux, with a Streamlit UI and Ollama models.

## Non-goals for version one

- Google sign-in inside the app, or use of the Drive API.
- Storage on a hosted website.
- Capturing links from a phone.
- User accounts or permissions; access is whatever the Drive folder allows.
- Reading scanned PDFs (OCR), logging in to sites, or getting past paywalls.
- Topic pages that rewrite themselves.
- Other subject areas. The owner chose cybersecurity only, so categories, prompts and brief sections can be fixed in the code. Faculty in other fields would adapt the code.
- Separate records for individual learning standards. The owner chose to store standards as documents.

## Anti-goals

- Presenting model output as verified fact. Agreement between three models is not verification.
- Losing the trail from a statement in a brief to its source.
- Making the user do setup or filing before the app is useful.
- Hard-coding the owner's paths, models or accounts.

## Approaches considered

| Approach | Trade-off |
|---|---|
| A. Searchable library only | Simplest, but the user does all the combining |
| **B. Library plus topic briefs on demand (chosen by the owner)** | Each brief takes minutes, but it directly serves writing across entries |
| C. Topic pages that update themselves | Always ready, but uses models constantly and errors build up through rewrites |

Storage: the owner chose Google Drive only, for now. JSON files were recommended over Google Sheets because entries are nested and long source text can exceed the Sheets limit of 50,000 characters per cell. The owner accepted Google Drive for desktop over in-app Google sign-in, which would need Google developer credentials.

## Overall shape

```text
Streamlit app  ----+
                   +--> shared core --> Ollama
Background worker -+         |--> shared Drive folder (JSON + text; the record)
 (started by the OS)         +--> local app data (index, queue, settings, logs)
```

- The core holds all logic. The app and worker are thin layers over it, so the core can be tested without either.
- The Drive folder is the only permanent record of entries, topics, incidents and briefs.
- Each machine has a local SQLite index (keyword search plus embeddings). It can be deleted and rebuilt from the Drive folder. SQLite files never go in Drive.

## Shared folder

```text
<chosen folder>/
  collection.json            format version, collection id, name
  items/<id>.json            one entry
  sources/<id>.md            extracted text (page markers for PDFs)
  topics/<id>.json           one topic
  incidents/<id>.json        one real-world incident
  briefs/<id>.json           one version of one brief
  briefs/<id> <title> v<n>.docx, .html   copies to use elsewhere; made once and never overwritten
```

Ids are the date plus a random suffix, for example `2026-12-25-a1b2c3d4`.

**Entry fields**

- `id`, `format_version`, `revision`, `created_at`, `updated_at`, `deleted`
- `kind`: `news`, `report`, `guidance`, `standard` or `other`
- `title`, `url`, `canonical_url`, `publisher`, `published_on` (may be unknown), `retrieved_at`
- `origin`: pasted link, pasted text, on-demand search or a named schedule
- `topic_ids`, `incident_id`, `tags`
- `organizations`, `sectors`, `attack_types`, `audience`
- `grade_levels`, `skills` (standards only)
- `summary`: overview, key facts, lessons, and points where drafts disagreed
- each key fact has: statement, supporting passage, page if known, and `passage_found` (true or false)
- `drafts`: for each model, its name, whether it is cloud, time, status and output
- `primary_model`, `user_notes`, `edited_fields`

Fields the user edits are listed in `edited_fields`, and reprocessing does not overwrite them. **(call)**

**Topics** have a stable id, name, description, status (`active`, `suggested`, `merged`) and `merged_into`. Entries refer to topic ids, so a rename or merge changes only topic files. The app follows `merged_into` when displaying and searching.

**Sync rules (call)**

- Write to a temporary file, then rename it into place.
- Different entries never share a file, so simultaneous additions do not collide.
- Before saving an edit, compare `revision` with the file on disk. If it changed, show both versions and ask.
- Drive may create conflict copies. If two files contain the same `id`, use the higher revision, then the later `updated_at`, and list the conflict in Settings. Never delete a copy automatically.
- Duplicate links are detected by canonical URL (tracking parameters such as `shem` and `utm_*` removed). If two machines add the same URL at once, the index shows the earlier entry and flags the other.
- Delete sets `deleted: true`, so the deletion syncs and can be undone.
- Unreadable or half-synced files are skipped, reported and retried. Files with a newer format version are read-only.

## First run and settings

1. Check that Ollama is reachable and list installed models.
2. Ask for the shared Drive link. Validate that it looks like a Drive folder link, then offer to open it in the browser with instructions for adding it to Drive for desktop.
3. Ask for the matching local folder, as a typed or pasted path. Suggest any Google Drive locations found on the machine.
4. Check that the folder exists and is writable. If it is empty, create the collection; if it holds one, open it. If it holds unrelated files, explain and ask for another folder.

The app cannot prove that the link and the local folder match, or that Drive has uploaded a file. It must say so and ask the user to confirm that `collection.json` appears online. **(call)** The link is optional, so the app also works with an ordinary local folder.

Linux has no official Drive client. The README explains rclone as one option.

Settings, API keys and logs stay in the operating system's per-user app folder and are never written to Drive or the repository.

## Models

- List only models installed in Ollama on that machine, including cloud ones.
- Offer models that Ollama reports as able to generate text. Hide embedding and image models. Also hide models whose names show a narrow purpose such as OCR or safety classification, with a "show all text models" switch. **(call)**
- Label cloud models "cloud: article text leaves this computer".
- Three draft dropdowns and one primary dropdown. The three drafts must be different models. The primary may be one of them. **(call)**
- With only one or two suitable models installed, the app works with those and says so. **(call)**
- An embedding dropdown lists installed embedding models. Without one, search uses keywords only.
- Models run one after another by default. **(call)** A setting allows running them together on machines with enough memory.
- If a saved model is no longer installed, ask for a replacement; do not switch silently. Background jobs wait and show the reason.

## Adding content

The Add page accepts:

- One or many lines. Lines that are web addresses are links; other lines are search text. This handles `notes.txt` as it stands.
- An uploaded `.txt` file in the same form.
- An uploaded PDF, or pasted text with an optional address, for sites that block automated reading.
- A browser bookmark button that opens the app with the current page's address filled in. The user still has to press Add, so another site cannot add links silently. **(call)**

Show the parsed lines before processing. Links join a queue with visible states: waiting, reading, summarizing, merging, done, needs attention.

## Processing one entry

1. **Fetch.** Only `http` and `https`; refuse addresses on private networks, including after redirects. Set time and size limits. Identify as an ordinary generic client with no personal details. If blocked, mark "needs attention" and offer paste. Do not attempt to get around the block.
2. **Extract** the main text and metadata from HTML, or text by page from PDF. If there is too little text, stop and ask rather than summarize a cookie notice.
3. **Draft.** Each of the three models gets the same source and returns the same structured form. Split long documents into parts that fit the model, extract from each part, then combine.
4. **Merge.** The primary model receives the three drafts and relevant source passages. It produces the final entry and records disagreements.
5. **Check in code.** Validate the form, retrying once if invalid. Check that each supporting passage really occurs in the source, and flag those that do not.
6. **File.** Assign topics, look for a matching incident, save, and update the index.

If one model fails, continue with the other two and mark the entry. If fewer than two of three drafts succeed, or the merge fails, keep the source and mark it for retry. **(call)**

Web text is untrusted. Prompts present it as material to analyze, models get no tools, and the app displays it as text, never as active HTML.

### Learning standards

- A standards source is stored as one document-level entry with a summary, grade levels and skills. Exact wording stays searchable in the saved source text.
- For `standard` entries, the summary covers purpose, structure, grade levels and main skill areas instead of attack details and lessons.
- When a page links to standards documents, the app lists those links and offers to add them. It never follows them automatically. Example: `https://cyber.org/initiatives/standards` is an overview page whose standards are in a linked PDF.
- In a brief, standards appear in their own "related learning standards" section and are not treated as events.

## Topics and incidents

- Starter topics: ransomware, data breaches, phishing and scams, education sector, AI and security, learning standards.
- Models choose one or more existing topics. If none fits, they may suggest a new one. The entry is saved and searchable immediately, with the suggestion marked "new".
- The user can approve, rename or merge at any time. Ignored suggestions block nothing.
- Entries about the same event are grouped into an incident. The app compares organizations, dates and meaning; the primary model confirms likely matches. The user can split or join groups. **(call)** Uncertain matches stay separate and appear as suggestions.

## Library

- Search by keywords and, when available, by meaning.
- Filter by topic, kind, date, sector, attack type, organization, publisher, audience, grade level and status. Sort by date added, date published or relevance.
- View as a table or by incident.
- The entry page shows the final summary, key facts with passages, source text and link, the drafts side by side, edit controls, and "read again".
- "Read again" updates the entry with a new revision. **(call)**
- Export the filtered list as CSV or JSON.

## Briefs

1. The user picks a topic or types what they are writing about, and optionally a date range.
2. The app proposes matching entries, grouped by incident. The user includes or excludes them.
3. The three models draft from the selected entries and the primary merges, as with entries. A "primary only, faster" switch is offered. **(call)**
4. Sections: what happened, patterns, what changed over time, what reports and guidance say, where sources disagree, gaps in the collection.
5. Every point cites entries, such as [1][4]. Code checks that citations refer to selected entries and flags points with none.
6. Repeat coverage of one incident counts as one event, with all its sources listed.
7. The primary then writes the executive summary and the title from the finished points. A title that the user typed is kept.
8. Each summary sentence names the points that support it. Code checks that there is one, that it has the sentence's figures, and that every point is used. The summary comes first: if it needs something that no point says, a point is added rather than the summary cut. The model gets one chance to correct what does not match. After that, unsupported sentences are flagged and unused points go under "Other details, not in the summary".

Briefs save the question, filters, entry ids and revisions, models and text. They show how many new matching entries have arrived since. Each is also saved as a Word file and a web page.

**Refresh** repeats the original search over the whole collection. It shows the original selection plus new matches (ticked and marked "new"), and keeps earlier exclusions unticked. After the user reviews the list, the brief is written again from the entries, never from the old brief, and saved as a new version. **(call)**

Each brief version stores its own copy of the cited facts, supporting passages, titles and links. If an entry is later edited, read again or deleted, the old brief still shows exactly what it relied on, with a "source entry has changed" note. Old revisions of whole entries are not kept. **(call)**

If the selection is too large for a model, summarize it in groups and keep the citations. Tell the user when this happens.

## Web search

- Search goes through a replaceable provider. The default needs no account; a provider with a user-supplied key and a self-hosted option can be chosen in Settings. **(call)** No-account search can be unreliable or rate-limited, so failures must be visible.
- The UI states that search terms leave the machine.
- On demand: show results, and the user ticks which to process.
- Scheduled: search text or a news feed address, frequency (daily, chosen weekdays, or weekly), time, date window, and maximum new entries per run (default 5). **(call)** Results are processed automatically, or held for review if the user prefers.
- Skip links already in the collection.

## Schedules and the background worker

- The Streamlit app does not need to be open. The computer must be on and awake, and Ollama must be available.
- The operating system starts a short-lived worker every 15 minutes: launchd on macOS, Task Scheduler on Windows, a systemd user timer on Linux. It runs due schedules, processes the queue and exits. **(call)**
- The Schedules page has turn-on and turn-off controls, says what will be installed, and shows the last run, next run and errors.
- "Process now" in the app uses the same worker code. A lock prevents two workers on one machine.
- Schedules belong to the machine on which they were created, so shared users do not all run the same search. **(call)**
- A missed run is done once when the computer is next available, not once per missed time.
- Interrupted jobs return to the queue.

## Screens

Pages: **Library** (home), **Add**, **Briefs**, **Topics**, **Schedules**, **Settings**.

```text
Library | Add | Briefs | Topics | Schedules | Settings
------------------------------------------------------
Search [ attacks on schools                        ]
Topic [All v]  Kind [All v]  Dates [6 months v]  [More filters]

Date        Title                      Topics        Sources
2026-12-20  University outages         Education     3
2026-12-18  ...                        Ransomware    1
                          [Create brief from these]
```

Use built-in Streamlit elements only. If something is truly missing, write a small component in this project using HTML, CSS and JavaScript. Do not add third-party Streamlit components.

## Packaging

- Python, with a conda environment file and a `requirements.txt` with pinned versions. **(call)**
- One start command per operating system.
- README: what it does, setup on each system, Google Drive steps, choosing models for the computer's memory, privacy (cloud models and search), limits of AI summaries, and copyright. Shared source text is for the group's private reference, not republication.
- The repository contains no collected articles, settings, keys or personal paths.
- Before release, run the owner's registry check on `requirements.txt` if the registry is available. It was missing from its expected location on 2026-12-25.

## Testing and acceptance

Automated tests use saved sample pages and a fake Ollama, so they need neither network nor models. Cover link parsing, extraction, passage checks, sync conflicts, topic merges, schedules, missed runs, and citation checks.

Version one is acceptable when:

1. `notes.txt` can be pasted in unchanged. Its one search and six links, including two PDFs, each finish or show a clear reason and a paste option.
2. An entry added on one machine appears on another through Drive.
3. A brief on a typed question combines several entries, and each citation opens the right entry.
4. A scheduled search runs with the Streamlit app closed.
5. Deleting the local index loses nothing.
6. A new user can set it up from the README on macOS, Windows 11 and Linux.

## Left to the builder

Library choices, prompt wording, time and size limits, matching thresholds, visual styling within Streamlit, and code organization within the shape above.

# Several disciplines in one app: design

Date: 2026-12-26
Status: waiting for the owner's review

Items marked **(call)** are the designer's proposals. The rest was requested or agreed in conversation.
This replaces the non-goal "Other subject areas" in the design of 2026-12-25.

## Intent

The app works well for cybersecurity. The owner wants the same for other disciplines, such as Biology, each with its own content, folders and topics, without copying the app or adding much complexity.

## Goals

1. Switch between disciplines in one window.
2. Keep everything of a discipline apart: entries, topics, events, briefs, waiting work, search index and notes to check.
3. Add a discipline from the app, without editing code.
4. Leave the existing Cybersecurity collection, its files and its results as they are.

## Non-goals

- Searching across disciplines, briefs that combine them, and moving entries between them.
- Different models for each discipline.
- Editing the instructions to the models in the app.
- Renaming the code package, which stays `cybernews`.

## Approaches

| Approach | Trade-off |
|---|---|
| A. Clone the app | Least work now. Clones would share one queue, index and settings unless changed, and every later fix is repeated |
| B. One copy of the code, started once for each discipline | Fixes are made once, but there are several windows and it is easy to start the wrong one |
| **C. One app with a discipline picker (chosen by the owner)** | More to build and test at the start; everything after that is done once |

## What the user sees

```text
[ Biology v ]   Library | Add | Briefs | Topics | Settings
```

- **Picker** above the pages. It is shown once there are two disciplines. Switching opens the Library of the other one. The app opens with the one used last. **(call)**
- **Settings** has two parts: "This discipline" (name, folder, Drive link, notes to check) and "All disciplines" (models, Ollama).
- **Add a discipline**, in Settings:
  1. Name, such as "Biology".
  2. Subject in a few words, such as "biology and the life sciences". The models are told this.
  3. An empty folder on this computer, usually in Google Drive.
  4. Category label: what "Attack type" is for this discipline, such as "Research area".
  5. Starter topics, one per line. **Suggest topics** asks the primary model for about eight, to edit before saving.
  6. Notes to check, on a Mac.
- **Joining a shared one**: choosing a folder that already holds a collection takes its name, subject, label and topics from there. Nothing is typed again.
- **Remove from this computer** takes a discipline off the list. Its shared folder is never touched. It is refused while work is unfinished.

## Where things are kept

Shared folder, one for each discipline, with the same layout as now. `collection.json` gains a profile:

```json
{"format_version": 2, "id": "...", "name": "Biology",
 "profile": {"subject": "biology and the life sciences", "category_label": "Research area"}}
```

A collection without a profile is Cybersecurity and stays at version 1, unchanged. New disciplines use version 2, so that an older copy of the app says it needs updating instead of filing Biology as cybersecurity. **(call)**

On this computer:

```text
settings.json               models, Ollama address, the list of disciplines, the last one used
runner.lock, logs/          one for the whole app
queue.sqlite, index.sqlite  Cybersecurity, where they are now
disciplines/<id>/           queue and index of each added discipline
```

The existing queue and index stay where they are, because the queue holds full paths to waiting files. **(call)**
Settings in the present form are read as a list with one discipline. The old file is kept as `settings.before-disciplines.json`.

## How it works

- **The choice belongs to the browser tab**, not only to the settings. Two tabs can show two disciplines, and a link added in one never lands in the other. The address of a page includes the discipline, so that a citation in a brief opens the right entry.
- **One background runner** serves all disciplines, one job at a time, taking a job from each in turn. A long list of Biology links does not hold up a Cybersecurity brief for more than one job. If one folder is unavailable, the others carry on. **(call)**
- **The turning icon** names the discipline if it is not the one on the screen.

## Instructions to the models

- Cybersecurity keeps its present wording, letter for letter. A test compares it.
- Other disciplines use a general wording with the subject filled in:

| Now | General |
|---|---|
| "a cybersecurity knowledge base" | "a knowledge base about {subject}" |
| attack types, such as "ransomware" | categories within the subject, under the chosen label |
| who was affected, how the attackers got in, costs | what happened or was found, who or what it concerns, how it was done or came about, figures, limits, consequences |
| same event: the same victim, attacked at the same time | same event: the same discovery, study, outbreak or incident, with its main subject named |

- The checks stay the same for all: passages, figures, dates, citations, and the match between summary and points.
- The brief sections stay the same for all. Whether they suit another subject is judged in the trial. **(call)**
- The category is stored in the existing field `attack_types`, so entries, index and exports need no change of format. Only its label differs. **(call)**

## If something goes wrong

- A folder that is missing or still syncing affects only its own discipline.
- The same folder cannot be added twice.
- Setting up a discipline either finishes or leaves the folder empty, as now.
- If topics cannot be suggested, the user types them.

## How it is built

Each step leaves a working app and is tested before the next.

1. **Separate storage**: list of disciplines, own queue and index, runner that serves all. No visible change.
2. **Profiles and wording**: profile in `collection.json`, general instructions, labels. Cybersecurity results unchanged.
3. **Picker and setup**: the picker, "Add a discipline", joining a shared one, removing one, and the Settings page in two parts.
4. **Trial with Biology**: about ten public sources of several kinds and two briefs, in a test folder. The wording is corrected from what goes wrong.

## How we know it is right

- All present tests still pass, and Cybersecurity prompts are identical.
- Work added for two disciplines at once ends up in the right folder every time, also after an interruption.
- Settings and collection from today open unchanged, tried on a copy.
- In the trial, each fact has a passage found in its source, each brief has figures and citations that pass the checks, and the owner finds the topics and sections useful.

Not covered by this: Windows and Linux, which are part of Plan 3.

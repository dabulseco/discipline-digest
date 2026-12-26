# Plan 2: real-world check, 2026-12-26

Run on macOS (Apple silicon) in a temporary folder with 11 public reports: the six links in `notes.txt` and five more.
Two further links could not be read, and the app said why.
Most checks used cloud models in Ollama for speed; one brief used local models only.

| Check | Result |
|---|---|
| Three real events with two reports each | All three grouped correctly; nothing else was grouped |
| Five invented look-alikes (same attacker, same victim at another time, a lawsuit, an unnamed victim) | Correct with two cloud primary models and one local one, after a fix |
| Five searches that avoid the entry's own words | The wanted entry came first every time, with each of three embedding models. Word search found one |
| Briefs from a topic and from a question | 8 to 9 seconds with cloud models |
| Brief with local models, one limited to 8K of context | 85 seconds for 11 entries; it said that it read them in groups. No invented dates or figures; one "disagreement" was not really one |
| "Primary model only" | 6 seconds, with fewer patterns and gaps found |
| One brief compared with its cited facts | One invented date; the skills it linked to a standard were not in the facts given. Both addressed |
| Links in one brief | All 11 opened the right entry |
| Edit, read again, delete, undo | The edit survived; briefs showed "changed" and "deleted" correctly |
| One entry changed on two computers (simulated conflict file) | Both versions shown; choosing one kept it and set the other aside |
| Brief refreshed | Progress shown, then version 2 listed |
| Local index deleted | Rebuilt; search by meaning returned after "Prepare now" |
| Collection made by plan 1's code | Opened with no errors |
| Third-party Streamlit components | None. The owner's registry script was not found, so its check could not run |

## Problems found and fixed

- A model called a report with an unnamed victim the same event. It must now name the victim, or the match is only suggested.
- A brief dated an attack by the day the article came out. The prompt now rules this out; code cannot detect it.
- "Entry 1 reports..." set off a false number warning.
- Models were asked to link skills to standards without being given the skills.

## Independent review

One reviewer read all the changes and found nothing critical and nine important problems. All nine are fixed, each with a test that failed first:

- An entry could be cut from what a model read when the one before it was too long.
- Library filters were reset when new entries arrived, and a brief could then use everything.
- After "Read again" failed, choosing the other way of reading did nothing.
- An edit kept by Google Drive as a conflict copy could be overwritten.
- "Save my version" could replace a version that was never shown.
- The event check could undo what a person decided while it was running.
- Other parts of the app could be locked out while files were still downloading from Google Drive.
- Saved briefs did not open while entries for a new brief were being chosen.
- Refreshing a brief hid its progress.

Three smaller ones are fixed too: the label for sources that have not synced yet, a topic rename undone by editing its description, and dates before 1970.

## Not checked

- Windows, Linux, and two computers sharing a folder through Google Drive.
- Collections of several hundred real entries.
- Every point in every brief. The checks in code catch missing citations and numbers, not a misread sentence.

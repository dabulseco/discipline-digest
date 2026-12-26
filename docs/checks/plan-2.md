# Plan 2: real-world check, 2026-12-26

Run on macOS (Apple silicon) in a temporary folder with 11 public reports: the six links in `notes.txt` and five more.
Two further links could not be read, and the app said why.
Most checks used cloud models in Ollama for speed; one brief used local models only.

| Check | Result |
|---|---|
| Three real events with two reports each | All three grouped correctly; nothing else was grouped |
| Five invented look-alikes (same attacker, same victim at another time, a lawsuit, an unnamed victim) | Correct with two primary models, after a fix |
| Five searches that avoid the entry's own words | The wanted entry came first every time, with each of three embedding models. Word search found one |
| Briefs from a topic and from a question | 8 to 9 seconds with cloud models |
| Brief with local models, one limited to 8K of context | 86 seconds for 11 entries; it said that it read them in groups |
| "Primary model only" | 6 seconds, with fewer patterns and gaps found |
| One brief compared with its cited facts | One invented date; the skills it linked to a standard were not in the facts given. Both addressed |
| Links in one brief | All 11 opened the right entry |
| Edit, read again, delete, undo | The edit survived; briefs showed "changed" and "deleted" correctly |
| Local index deleted | Rebuilt; search by meaning returned after "Prepare now" |
| Collection made by plan 1's code | Opened with no errors |
| Third-party Streamlit components | None. The owner's registry script was not found, so its check could not run |

## Problems found and fixed

- A model called a report with an unnamed victim the same event. It must now name the victim, or the match is only suggested.
- A brief dated an attack by the day the article came out. The prompt now rules this out; code cannot detect it.
- "Entry 1 reports..." set off a false number warning.
- Models were asked to link skills to standards without being given the skills.

## Not checked

- Windows, Linux, and two computers sharing a folder through Google Drive.
- Collections of several hundred real entries.
- Every point in every brief. The checks in code catch missing citations and numbers, not a misread sentence.

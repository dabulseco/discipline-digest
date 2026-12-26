# Titles, and points that support the summary: checks, 2026-12-26

| Check | Result |
|---|---|
| Automated tests | 487 passed |
| Four real briefs from 4 or 11 public reports, cloud models | 11 to 17 seconds; each title says what its summary says |
| Points not covered by the first summary | 2 of 4 briefs had two each; the second try covered them all |
| Summary sentences without support in the points | None by the app's checks |
| Length of the summaries | 217 to 368 words |

The app checks figures and that each point is used. Whether a point truly supports a sentence is the model's word.

## What limited the number of points, 2026-12-26

The same 11 public reports, cloud models, one run each. Embeddings are not used to extract or to write; whole texts are read.

| Setup | Facts kept | Points | Words in the summary |
|---|---|---|---|
| "4 to 10 facts" per source, "one point for each event" | 89 | 19 (first version of this branch) | 348 |
| Same facts, several points for each event | 89 | 51 | 537 |
| Every distinct fact, several points for each event | 196 | 49 | 530 |
| The same, final wording, three runs | 196 | 51, 57, 51 | 524, 490, 416 |

Reading long sources in smaller parts did not give more facts for the 10 shorter sources. It was not measured for the long one, because Ollama stopped responding.
In the longest report (14,220 words), 8 of 31 passages could not be found word for word; the app marks these.
Not checked: the fuller instructions with local models.

Found and corrected in the wording: two summaries said that a school district was breached through a flaw that the source only says
the group is known to use. The final wording did not repeat this in three runs, but no code can detect such a mistake.

## Section "What reports and guidance say", 2026-12-26

Before it, a yearly report and a guidance article were cited in none of three briefs. With it, two real briefs cited all 11 entries, had 71 and 64 points
(15 of them in the new section), and their summaries of 519 and 560 words cover it. In each, one point stayed outside the summary and was set apart.

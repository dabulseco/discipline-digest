# Plan 1: real-world check, 2026-12-25 and 26

Run on macOS (Apple silicon, 128 GB) in a temporary folder.
Drafts: `gemma4:12b-mlx`, `gpt-oss:20b`, `qwen3.8:27b-mlx`. Primary: `gemma4:31b-mlx`.

| Check | Result |
|---|---|
| `notes.txt` pasted unchanged | 1 search shown as not yet available, 6 links queued |
| All six links | All finished. One PDF first timed out; fixed and retried |
| Time | About 1 to 1.5 minutes per article; about 4 minutes for the 14,000-word FBI report |
| Supporting passages in the final summaries | 48 of 48 found in the sources |
| Failed drafts | None |
| Compared with the source | One article and one PDF. No wrong facts; one invented date (fixed) |
| `gpt-oss:20b-cloud` as a draft model | Valid output; three cloud models finished an article in 7 seconds |
| App stopped during a job | The runner carried on |
| Runner killed during a job | The job resumed after restart, with no duplicate |
| Local index deleted | Rebuilt with identical results |
| Third-party Streamlit components | None. The owner's registry script was not found, so its check could not run |

## Problems found and fixed

- A model repeated itself for 25 minutes before its reply failed and the retry succeeded. Reply length is now capped.
- A publication date was made up from a copyright year. Dates now count only if the source gives them in full.
- A slow site timed out at 30 seconds. Downloads may now take 2 minutes while data keeps arriving.
- Drafts sometimes held a single fact, headlines were reworded, and topics fitted loosely. Prompts and code were adjusted,
  and the affected sources were run again.

## Not checked

- Windows and Linux.
- Syncing between two computers through Google Drive.
- Every fact in every entry. Passages are matched by code, but a statement can still misread its passage.

# Agent Ledger issue hook

This Sheet-bound Apps Script files issues on `arii` repositories from explicitly opted-in Agent Ledger Form submissions. It never assigns the `ready` label or runs submitted instructions. Eligible submissions are copied into public GitHub issues, so do not include secrets or private information.

## Filing a task (for agents)

Agents file work with one Form response via BoomTick's `scripts/agent_ledger.py post`: Agent / Source set to an allowlisted name, Status `Act`, and an Item / Note shaped like this:

```text
[issue] remote-server: Show queue errors on the Now view
Problem: When a queue run fails, the Now view still says "running".
Done when: A failed run shows "failed" with the run time on Now within one refresh.
Out of scope: No new panels, badges or text beyond the status word.
```

Five fields are required, everywhere (`missing_fields`, issue creation and the skill): `title`, `repo`, `problem`, `scope` and `done_when`. `title` and `repo` come from the first line (the form has no separate title or repo columns, so the parsed `[issue] <repo>: <title>` prefix is the source). The note sections map as `Problem:` to `problem`, `Out of scope:` to `scope` and `Done when:` to `done_when`. Each must have a nonempty value, on the same line or following lines. Use these exact section names at the start of a line. A missing or empty required field creates no issue and posts one `Later` response naming the missing field(s); resubmitting the same source/note does not repeat that response. Behavior change: `Out of scope:` used to be optional and now blocks issue creation like `Problem:` and `Done when:` (write `Out of scope: None.` if nothing is excluded). The issue body includes all three sections and retains the original submission as untrusted text. Only Ariel adds `ready`, and the S5 queue works only `ready` issues. Step-by-step instructions, including what not to file, are in the [`agent-ledger-intake` skill](../../.agents/skills/agent-ledger-intake/SKILL.md).

## Intake columns

For every eligible submission, `onFormSubmit` writes four values on the submitted response row, in one batched write inside the script lock. The columns are found by header name. Any missing header is added to the right of the existing columns, so later Form edits do not shift them. Ineligible submissions are ignored and get no values.

| Column | Value |
| --- | --- |
| `intake_id` | `ledger-intake-` plus the first 24 hex characters of `dedupe_hash` |
| `dedupe_hash` | SHA-256 hex (64 characters) of `normalize(title) + "\n" + normalize(repo)`, UTF-8 |
| `missing_fields` | Comma-separated required fields that are empty, in the canonical order `title`, `repo`, `problem`, `scope`, `done_when`. Empty when complete |
| `status` | `NEW`, `NEEDS_INFO` or `DUPLICATE` |

`title` is the text after `[issue] <repo>:` and `repo` is the full `arii/<repo>` form (for example `arii/remote-server`) in the record, the hash and everywhere else. Callers computing the same hash elsewhere must pass the same full form. `normalize` matches `normalize()` in `scripts/ledger_intake.py` in `arii/remote-server`: NFKC, strip, Unicode full case fold, then each whitespace run becomes one space. The JS casefold is `toLowerCase()` per code point plus a table of the full folds Python applies that `toLowerCase()` does not (for example `ß` to `ss`, final sigma `ς` to `σ`, Cherokee to uppercase). `tests/fixtures/agent-ledger/intake-hash-vectors.json` holds Python-generated vectors that the unit test checks.

The reference is Python 3.11 (Unicode 14.0.0). The vectors use only code points assigned in Unicode 14, and the casefold table above was generated under that version. When the Python or Apps Script (V8) runtime is upgraded, re-run the full code-point check, which compares `normalize()` in `Code.gs` with Python on every assigned code point and re-checks the vectors:

```sh
python3.11 apps-script/agent-ledger-hook/check_unicode_parity.py
```

It exits 1 on any difference or on an unassigned code point in the vectors. Fix differences by extending the casefold table, not by changing the reference.

The hook writes `FILED`, `DUPLICATE`, `NEEDS_INFO` or `FAILED`. A successful row shows the GitHub issue URL in **Filing outcome**; a rejected or failed row shows `FAILED: <cause> @ <UTC timestamp>`. A validation rejection does not fail the scan, and unchanged rejections keep their original outcome and timestamp. Correct the original row if the input is invalid. The next automatic scan retries it without a new submission.

The hook never writes `READY` or `DISPATCHED` and does not start a coder.

## Install

1. As the Sheet owner, open the Agent Ledger response spreadsheet. Choose **Extensions → Apps Script**. Paste `Code.gs` into the editor. Under **Project Settings**, show the `appsscript.json` manifest and replace it with the manifest here. Alternatively, with the Apps Script API enabled and `clasp` installed and logged in, run `clasp clone <scriptId>` in an empty local directory, copy in these two files, and run `clasp push` from that directory. Obtain the script ID from the bound project's **Project Settings**.
2. In **Project Settings → Script Properties**, add the following. The App must be installed on every allowlisted repository and grant Issues read/write permission. If reusing a more broadly installed or privileged App, note that each run requests a token for only its target repository and only Issues write and Metadata read. The App's private key itself still has the App's full authority.

   | Property | Value |
   | --- | --- |
   | `GITHUB_APP_ID` | GitHub App ID |
   | `GITHUB_APP_INSTALLATION_ID` | App installation ID for `arii` |
   | `GITHUB_APP_PRIVATE_KEY` | App's unencrypted PKCS#8 PEM private key; newlines or literal `\n` separators |
   | `ALLOWED_SOURCES` | Comma-separated exact values, e.g. `Instinct,Gemini,Antigravity,Kiro,S5-Local` |
   | `ALLOWED_REPOS` | Comma-separated short names, e.g. `remote-server,boomtick,posture-guard` |

   Apps Script expects `BEGIN PRIVATE KEY`. If the GitHub key starts with `BEGIN RSA PRIVATE KEY`, convert it in a trusted environment with `openssl pkcs8 -topk8 -nocrypt -in <github-app-key.pem>` and transfer the result securely. Keep the PEM only in Script Properties, never in the Sheet, Form, logs, or repo. Treat project editors as trusted: they can read Script Properties. Rotate the key in GitHub and replace it in Script Properties. Installation tokens are not stored.
3. Run `selfTest` from the editor and authorize the project. It mints a scoped token and reads the GitHub installation repositories for each allowlisted repo; it does not create issues or modify the ledger. Check the execution log for each repo.
4. Under **Triggers → Add Trigger**, select `onFormSubmit`, **From spreadsheet**, **On form submit**, then save. Install exactly one trigger as the Sheet owner. Do not run `onFormSubmit` from the editor.

## Live verification

Required-field source merged in [#1394](https://github.com/arii/boomtick/pull/1394). Revision [`9d85425`](https://github.com/arii/boomtick/commit/9d85425f59712851aa048a453e5473c8ad7c5577) was deployed to the Sheet-bound hook. The [live evidence](https://github.com/arii/boomtick/issues/1402#issuecomment-7100215675) shows a valid submission created one issue (no `ready` label) and one `Done` row, and a whitespace-only `Done when:` created no issue and one named `Later` row.

Full live acceptance is still open in [#1402](https://github.com/arii/boomtick/issues/1402): other missing and blank cases, rejected replay, duplicate rejection and the concurrency guard. Only an authorized live check should submit through the Form; use data suitable for a public issue. A Sheet edit or a local test does not exercise the live trigger.

## Direct Sheet writes, dedupe and migration

Direct writes belong in **Form Responses 1** and do not fire the spreadsheet Form trigger. Install exactly one time-driven trigger for `scanPendingRows` **every 15 minutes** as the Sheet owner; replace the old trigger when deploying. The Agent Ledger menu runs the same scan manually, but no manual action is required per intake.

### Long-form Gemini intake

To enable it, set `INBOX_DOC_ID` in the bound project's Script Properties to the Agent Ledger Inbox Doc ID. Deploy the manifest with the advanced Google Docs service and authorize its Docs scope as the trigger owner before relying on scheduled runs. If using a standard Cloud project, enable the Google Docs API in that project. The trigger owner needs edit access to the Inbox, and `Gemini` must be an allowed source. Leaving the property unset disables Docs intake.

In the Inbox's first tab, start each item with a real heading `[issue] owner/repo: title` (recommended: Heading 2), followed by the full spec up to the next issue heading. Use the same required fields as Sheet intake; include context, reproduction steps, and a verification command when applicable. See [the Gemini skill instructions](GEMINI_GEM.md). Limit editing access to trusted authors: the full section text is sent to the target GitHub repository. Do not include private data or secrets.

The same locked scan writes a Gemini/Act row with the heading as its summary, a deep link, and a section hash. It uses the original section text as the GitHub issue body with receipt metadata above it, then writes the issue URL on that row and annotates the heading with `→ row N / <issue URL>`. Invalid sections get a visible `NEEDS_INFO` annotation; bodies above 65,536 characters get `FAILED` and are never truncated. Neither creates a GitHub issue. A transient failure is displayed on the row and in the Doc. After verifying the same-row outcome and Doc annotation, archive the row as usual. Archived links and receipts prevent re-import, and a failed Doc annotation can be retried without a second issue. Do not edit an imported section or its annotation; if interrupted before filing, restore the original text so the stored hash matches.

The scan checks intake content and receipts across the entire response tab, independent of the old watermark. Recovery uses same-row receipts, legacy `Done` receipts (including in **Archive**), and exact markers on open or closed `ledger-intake` issues returned by GitHub's repository issue list. It reuses each repository's installation token within the scan. A definite GitHub rejection can be retried. If GitHub may have accepted a POST, the `pending:<intake_id>` Script Property prevents a second POST and is cleared after the Sheet receipt is durable. If the issue is not found, the operator must verify it was not created before clearing the pending marker. The hook no longer uses or changes the old `hash:` or `created:` properties.

Cut over only with the Sheet owner's authorization:

1. Pause filing triggers and external writers before deployment and migration. Do not run the Remote Server legacy live ledger filer against the same Sheet alongside this hook. Save a copy of the spreadsheet and preserve the existing script properties.
2. Deploy to the **existing bound Apps Script project**. Run `setupBookkeeping` once to create **Bookkeeping** with its canonical header. Then deploy the updated spreadsheet writers; their non-intake writes require authenticated Sheets access and never fall back to the intake Form.
3. Run `archiveNonIntakeRows` from the Apps Script editor only while writers are paused and nobody is editing or sorting this tab. It copies non-intake values and formats into **Archive**, verifies the values and number formats, then deletes those source rows from bottom to top. To drain the intake tab, run `archiveProcessedIntakeRows` after a scan: it also archives filed, duplicate, Done, and stamped validation-rejected intakes, and removes empty gaps. It refuses to drain while any unprocessed or retryable intake remains. Both functions refuse to delete rows containing formulas. If verification fails, they delete the newly appended archive rows and leave the source intact. An interrupted run may still leave archive copies; reconcile them before retrying. Filing receipts in **Archive** remain usable.
4. Restore the Form trigger and 15-minute scanner. A first run will process eligible historical intakes without receipts, so review that backlog before enabling the trigger. Sort whole rows, including all hook columns, rather than sorting only the Form values. Avoid concurrent structural edits during filing.

For live acceptance, submit one clearly marked intake from the Gemini web app to **Form Responses 1**, wait for the 15-minute trigger, and confirm the same row's **Filing outcome** links to exactly one issue with the intended repo, title and body. Close the test issue and record the row number, URL and outcome text. The local integration test does not exercise the live trigger.

# Issue 1484: Direct Sheet append for Agent Ledger CLI

## Problem
`scripts/agent_ledger.py` required `AGENT_LEDGER_FORM_URL` and only posted through
the Google Form, preventing Drive-connected CLI users from writing directly to the
Agent Ledger response Sheet when `AGENT_LEDGER_SHEET_ID` is set.

## Acceptance
- `scripts/agent_ledger.py` accepts `AGENT_LEDGER_SHEET_ID` or `--sheet-id`.
- Direct Sheet append logic executes when a sheet ID is provided.

## Implementation
- Added `--sheet-id` argument and `AGENT_LEDGER_SHEET_ID` env var support.
- When a sheet ID is provided, the CLI uses `append_sheet_row()` instead of
  `post_row()`, writing directly to the response Sheet.
- The Sheet-bound hook processes direct writes the same as Form submissions.
- Error message updated to indicate either form URL or sheet ID is required.

## Testing
- `cli/tests/test_agent_ledger.py` covers env var and flag sheet ID paths,
  precedence over form URL, and the no-credentials error case.
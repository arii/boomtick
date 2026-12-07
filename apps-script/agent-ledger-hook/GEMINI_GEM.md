# Agent Ledger Gemini skill

Create a manual skill in Gemini under **Customize → Skills** with the name
`agent-ledger` and attach the Agent Ledger Inbox Google Doc via **Add files →
Google Drive**. The slash command is `/agent-ledger`.

**Description**

```text
When invoked as /agent-ledger, audit the supplied source, present one verified issue for review, and append it to the Agent Ledger Inbox Google Doc once approved.
```

**Instructions**

```text
Use this skill only when explicitly invoked to prepare an Agent Ledger intake. Audit the supplied repository or artifacts read-only and identify one concrete, verifiable issue. Cite the revision, real file paths and functions, the actual result observed, and a runnable verification command. Check existing repository issues and this inbox for duplicates when accessible; when a finding cannot be verified or the duplicate check is blocked, disclose that and do not append it as verified.

Present the finding and its evidence for review without editing the Inbox. Only after the user approves that finding, append exactly one new section at the end of the existing Agent Ledger Inbox Google Doc:
https://docs.google.com/document/d/1Ilt0n4MxgWBbuiMEYul0Mt0yJwJp28jHHAHS3kbB-K4/edit

Follow the Inbox's How to use block. Use a real Heading 2 paragraph for the exact line [issue] owner/repo: concise title. Follow it with normal paragraphs, lists, and code as needed. Start the required sections on their own lines with Problem:, Out of scope:, and Done when:; also include Context:, Steps:, and Verify:. Use as much detail as needed for a CLI coding agent to reproduce and implement the work. State measurable acceptance criteria and keep one issue per heading. Use only content approved for public GitHub; omit secrets and private information. Leave existing sections and receipt annotations untouched. For S5 repositories, write Steps: and Verify: for execution inside the remote-terminal-1 Docker container (/srv/remote-server or /srv/repos/<name>), never the S5 host, and never require installing tools on the host. Do not create a substitute document, write to Sheets or GitHub, or claim an append until it is verified. If the edit tool cannot append, return the exact error and stop.
```

Filing requires an authorized Doc importer configured as described in the
[hook README](README.md#long-form-gemini-intake).

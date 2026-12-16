# Changelog

## [0.14.0](https://github.com/arii/boomtick/compare/mcp-v0.13.1...mcp-v0.14.0) (2026-12-13)


### Features

* capped TwT-backed structured extraction and td ai review (fixes tech-dancer[#4855](https://github.com/arii/boomtick/issues/4855)) ([#1588](https://github.com/arii/boomtick/issues/1588)) ([40edc4c](https://github.com/arii/boomtick/commit/40edc4c5cd7119357a065d18485942fbf448556c))
* **mcp:** expose td ux diff as flat-schema td_ux_diff tool ([#1598](https://github.com/arii/boomtick/issues/1598)) ([#1599](https://github.com/arii/boomtick/issues/1599)) ([5155902](https://github.com/arii/boomtick/commit/5155902a2b58718ae972815a67d220d6d1840027))
* **mcp:** flatten github_pr and run_workflow input schemas, no $defs/$ref ([#1581](https://github.com/arii/boomtick/issues/1581)) ([#1585](https://github.com/arii/boomtick/issues/1585)) ([45f0c6e](https://github.com/arii/boomtick/commit/45f0c6eb2932b3cc8a3d1bd63e29f62d4abd46e0))
* **review:** split capped PR reviews into ceiling-fitting chunks ([#1592](https://github.com/arii/boomtick/issues/1592)) ([a2f297c](https://github.com/arii/boomtick/commit/a2f297c2250ff10e94c06be243a623394ee4d52b))
* **review:** summarize deleted, lockfile, generated and snapshot files as file-level headers; add --quote-only ([#1597](https://github.com/arii/boomtick/issues/1597)) ([8362652](https://github.com/arii/boomtick/commit/836265207cf04aeed1c1828ba1c38621fb9d8c51))
* **td:** resumable issue workflow with in-worktree checklist, shared check plan, head-bound receipts and a durable $5 issue ledger ([#1621](https://github.com/arii/boomtick/issues/1621)) ([bbf5b6e](https://github.com/arii/boomtick/commit/bbf5b6ed84b51c6a6201cc029e5e01a0c5059667))
* **workflows:** TwT-backed verify_and_review, issue_brief, triage_to_issue with sessionId/maxCostUsd caps and exact-head receipts; move agent-ledger-intake private ([#1613](https://github.com/arii/boomtick/issues/1613)) ([#1614](https://github.com/arii/boomtick/issues/1614)) ([efc0092](https://github.com/arii/boomtick/commit/efc00925f5411a1acb170347a9fd4232c9450195))


### Bug Fixes

* **cli:** GitHub cache in XDG user cache, never the target checkout ([#1608](https://github.com/arii/boomtick/issues/1608)) ([#1609](https://github.com/arii/boomtick/issues/1609)) ([46ee3e1](https://github.com/arii/boomtick/commit/46ee3e18d07eccc59d855b254197c50cf6ff25f1))
* **mcp:** boomtick-mcp --help prints usage and exits without starting the server ([#1617](https://github.com/arii/boomtick/issues/1617)) ([#1618](https://github.com/arii/boomtick/issues/1618)) ([175e414](https://github.com/arii/boomtick/commit/175e414e4af6098c956777ef8c8df7f7e0e4a40c))
* **review:** ground findings in exact diff hunks; explicit td ux diff exit codes ([#1602](https://github.com/arii/boomtick/issues/1602)) ([#1603](https://github.com/arii/boomtick/issues/1603)) ([f7c9214](https://github.com/arii/boomtick/commit/f7c92146cafb64df5fb9f42f319c318d3e95c107))
* **review:** request native JSON Schema output; report truncation/malformed/schema-mismatch distinctly ([#1610](https://github.com/arii/boomtick/issues/1610)) ([9d21a1d](https://github.com/arii/boomtick/commit/9d21a1da0ba9c8b8b6c0bb4eb1ce5489757a380f))
* **review:** return a verdict with dropped-finding counts when no findings are grounded ([#1611](https://github.com/arii/boomtick/issues/1611)) ([#1612](https://github.com/arii/boomtick/issues/1612)) ([ebf8f81](https://github.com/arii/boomtick/commit/ebf8f816d3af5dcf9c733ef94d0f686e259ad660))
* **review:** review the full PR patch via the chunk planner; budget-gated by total quote ([#1593](https://github.com/arii/boomtick/issues/1593)) ([8eaa76d](https://github.com/arii/boomtick/commit/8eaa76d4d159b37639888eb13262eb07b685d3e1))
* **td:** strict unknown flags, loud --quote-review, structured-issue validation, ux diff exit ([#1600](https://github.com/arii/boomtick/issues/1600)) ([#1601](https://github.com/arii/boomtick/issues/1601)) ([9cbcac1](https://github.com/arii/boomtick/commit/9cbcac198eda78e803a2d7b612ce6d6e6c2e3650))
* **workflows:** route AI review through TwT route:coding without hardcoded model lists ([#1619](https://github.com/arii/boomtick/issues/1619)) ([#1627](https://github.com/arii/boomtick/issues/1627)) ([7bf3047](https://github.com/arii/boomtick/commit/7bf304724841500261a98563acdc6ea9c43521e1))

## [0.13.1](https://github.com/arii/boomtick/compare/mcp-v0.13.0...mcp-v0.13.1) (2026-11-25)


### Bug Fixes

* resolve open issues (MCP smoke, packed install, td install, spec headings, billing status) ([#1372](https://github.com/arii/boomtick/issues/1372)) ([56d16f4](https://github.com/arii/boomtick/commit/56d16f4e9cc9c25e4a36bae9e31ef3bbe7228bc2))

## [0.13.0](https://github.com/arii/boomtick/compare/mcp-v0.12.0...mcp-v0.13.0) (2026-11-20)


### Features

* add LangGraph.js workflows package with run_workflow MCP gateway ([#1263](https://github.com/arii/boomtick/issues/1263)) ([ad3b686](https://github.com/arii/boomtick/commit/ad3b68612750e2d39e6d65ebcff6aad650112e91))
* consolidate MCP tool surface with typed schemas and explicit modes ([#1259](https://github.com/arii/boomtick/issues/1259)) ([5a4d93c](https://github.com/arii/boomtick/commit/5a4d93c7f280e2862bfb383b1c5166cf0becec44))


### Bug Fixes

* audit batch [#1226](https://github.com/arii/boomtick/issues/1226) [#1227](https://github.com/arii/boomtick/issues/1227) [#1228](https://github.com/arii/boomtick/issues/1228) (fail-closed schemas, model catalog, receipt cap) ([#1229](https://github.com/arii/boomtick/issues/1229)) ([1804df8](https://github.com/arii/boomtick/commit/1804df80b32870d94366930b66f144a292fc41e8))
* audit batch [#1231](https://github.com/arii/boomtick/issues/1231) [#1232](https://github.com/arii/boomtick/issues/1232) [#1233](https://github.com/arii/boomtick/issues/1233) [#1234](https://github.com/arii/boomtick/issues/1234) [#1235](https://github.com/arii/boomtick/issues/1235) + [#1236](https://github.com/arii/boomtick/issues/1236) verified cuts ([#1237](https://github.com/arii/boomtick/issues/1237)) ([4a200e4](https://github.com/arii/boomtick/commit/4a200e44875c2b55e93e3ced05f87480dc87f245))
* fail loud on repo-resolve and sessions-unknown gate + provider scorecard ([#1216](https://github.com/arii/boomtick/issues/1216)) ([1aae0ba](https://github.com/arii/boomtick/commit/1aae0ba3a90270eb330c28396bebdd825649f78f))
* fail loudly on unresolvable MCP repos; default to caller's repo; register remote-server ([#1240](https://github.com/arii/boomtick/issues/1240)) ([b100282](https://github.com/arii/boomtick/commit/b100282b95523e5210835c326bd08085d2748ee2))
* **lint:** resolve blocking Fallow findings ([#1291](https://github.com/arii/boomtick/issues/1291)) ([0ac111d](https://github.com/arii/boomtick/commit/0ac111d4f83143c38e29c2c1c5e4c540f180ca38))
* make the MCP server survive a missing or slow td (audit H1+H4) ([#1242](https://github.com/arii/boomtick/issues/1242)) ([2bcdb73](https://github.com/arii/boomtick/commit/2bcdb7340abcfe4633568ee17e15c833a8e2ffbb))
* **mcp:** allow concurrent HTTP MCP clients ([#1288](https://github.com/arii/boomtick/issues/1288)) ([1035a18](https://github.com/arii/boomtick/commit/1035a18bdc257f486c3c78ba38ec840c3f1e700a))
* **mcp:** derive repo_test defaults from package scripts; refresh testing docs ([#1286](https://github.com/arii/boomtick/issues/1286)) ([6cb5bf4](https://github.com/arii/boomtick/commit/6cb5bf4f1135e6420bee84cce178c59b4f604231))
* **mcp:** vendor workflows dist so packed tarballs are standalone-installable ([#1269](https://github.com/arii/boomtick/issues/1269)) ([ad150a0](https://github.com/arii/boomtick/commit/ad150a04da4f7639cef461d74803d40e374ede1f))
* mtime-based context staleness and deterministic RAG health signal in boomtick_health ([#1251](https://github.com/arii/boomtick/issues/1251)) ([7be98ba](https://github.com/arii/boomtick/commit/7be98ba355b8771785afb9608f6f4f70e93c2a76))
* name github_issue/github_create_issue in td degrade warning ([#1270](https://github.com/arii/boomtick/issues/1270)) ([3e970a5](https://github.com/arii/boomtick/commit/3e970a570aee0a550ec6409de769c201c9a5b900))
* pin MCP transport selection explicitly and harden HTTP handler (audit H5) ([#1249](https://github.com/arii/boomtick/issues/1249)) ([9a44d38](https://github.com/arii/boomtick/commit/9a44d3876522cd25a9756637b8bc748d57751733))
* raise reviewed MCP dependency security floors ([#1343](https://github.com/arii/boomtick/issues/1343)) ([9aea513](https://github.com/arii/boomtick/commit/9aea513f7a691bbcfc38811991119a4e8e26b589))
* reject wrong submission branch before commit and push ([#1345](https://github.com/arii/boomtick/issues/1345)) ([7807370](https://github.com/arii/boomtick/commit/7807370abce9da9a4bfe1d8ebdd0e38ad1d9ae9e))
* restore workflows/MCP package boundary so the publish job can bundle mcp/dist ([#1268](https://github.com/arii/boomtick/issues/1268)) ([d3680c4](https://github.com/arii/boomtick/commit/d3680c4f5406c4df58f8b4365a3d966bfe8f2e53))
* terminate POSIX command groups after timeout ([#1347](https://github.com/arii/boomtick/issues/1347)) ([26006ba](https://github.com/arii/boomtick/commit/26006baaff1c09f70b7cc55bc4923ec7d6085229))
* type the unvalidated MCP boundaries (part of [#1222](https://github.com/arii/boomtick/issues/1222)) ([#1224](https://github.com/arii/boomtick/issues/1224)) ([45e15ff](https://github.com/arii/boomtick/commit/45e15ffdf04400dfbe880c2a5fcd52ab3e6e0819))
* unify receipt directory resolution so submit_pr finds td.* receipts ([#1239](https://github.com/arii/boomtick/issues/1239)) ([222ea10](https://github.com/arii/boomtick/commit/222ea10375dc00dfbadf989feaeb4af143c64d10))

## [0.12.0](https://github.com/arii/boomtick/compare/mcp-v0.11.1...mcp-v0.12.0) (2026-11-20)


### Features

* add LangGraph.js workflows package with run_workflow MCP gateway ([#1263](https://github.com/arii/boomtick/issues/1263)) ([ad3b686](https://github.com/arii/boomtick/commit/ad3b68612750e2d39e6d65ebcff6aad650112e91))
* consolidate MCP tool surface with typed schemas and explicit modes ([#1259](https://github.com/arii/boomtick/issues/1259)) ([5a4d93c](https://github.com/arii/boomtick/commit/5a4d93c7f280e2862bfb383b1c5166cf0becec44))


### Bug Fixes

* audit batch [#1226](https://github.com/arii/boomtick/issues/1226) [#1227](https://github.com/arii/boomtick/issues/1227) [#1228](https://github.com/arii/boomtick/issues/1228) (fail-closed schemas, model catalog, receipt cap) ([#1229](https://github.com/arii/boomtick/issues/1229)) ([1804df8](https://github.com/arii/boomtick/commit/1804df80b32870d94366930b66f144a292fc41e8))
* audit batch [#1231](https://github.com/arii/boomtick/issues/1231) [#1232](https://github.com/arii/boomtick/issues/1232) [#1233](https://github.com/arii/boomtick/issues/1233) [#1234](https://github.com/arii/boomtick/issues/1234) [#1235](https://github.com/arii/boomtick/issues/1235) + [#1236](https://github.com/arii/boomtick/issues/1236) verified cuts ([#1237](https://github.com/arii/boomtick/issues/1237)) ([4a200e4](https://github.com/arii/boomtick/commit/4a200e44875c2b55e93e3ced05f87480dc87f245))
* fail loudly on unresolvable MCP repos; default to caller's repo; register remote-server ([#1240](https://github.com/arii/boomtick/issues/1240)) ([b100282](https://github.com/arii/boomtick/commit/b100282b95523e5210835c326bd08085d2748ee2))
* **lint:** resolve blocking Fallow findings ([#1291](https://github.com/arii/boomtick/issues/1291)) ([0ac111d](https://github.com/arii/boomtick/commit/0ac111d4f83143c38e29c2c1c5e4c540f180ca38))
* make the MCP server survive a missing or slow td (audit H1+H4) ([#1242](https://github.com/arii/boomtick/issues/1242)) ([2bcdb73](https://github.com/arii/boomtick/commit/2bcdb7340abcfe4633568ee17e15c833a8e2ffbb))
* **mcp:** allow concurrent HTTP MCP clients ([#1288](https://github.com/arii/boomtick/issues/1288)) ([1035a18](https://github.com/arii/boomtick/commit/1035a18bdc257f486c3c78ba38ec840c3f1e700a))
* **mcp:** derive repo_test defaults from package scripts; refresh testing docs ([#1286](https://github.com/arii/boomtick/issues/1286)) ([6cb5bf4](https://github.com/arii/boomtick/commit/6cb5bf4f1135e6420bee84cce178c59b4f604231))
* **mcp:** vendor workflows dist so packed tarballs are standalone-installable ([#1269](https://github.com/arii/boomtick/issues/1269)) ([ad150a0](https://github.com/arii/boomtick/commit/ad150a04da4f7639cef461d74803d40e374ede1f))
* mtime-based context staleness and deterministic RAG health signal in boomtick_health ([#1251](https://github.com/arii/boomtick/issues/1251)) ([7be98ba](https://github.com/arii/boomtick/commit/7be98ba355b8771785afb9608f6f4f70e93c2a76))
* name github_issue/github_create_issue in td degrade warning ([#1270](https://github.com/arii/boomtick/issues/1270)) ([3e970a5](https://github.com/arii/boomtick/commit/3e970a570aee0a550ec6409de769c201c9a5b900))
* pin MCP transport selection explicitly and harden HTTP handler (audit H5) ([#1249](https://github.com/arii/boomtick/issues/1249)) ([9a44d38](https://github.com/arii/boomtick/commit/9a44d3876522cd25a9756637b8bc748d57751733))
* restore workflows/MCP package boundary so the publish job can bundle mcp/dist ([#1268](https://github.com/arii/boomtick/issues/1268)) ([d3680c4](https://github.com/arii/boomtick/commit/d3680c4f5406c4df58f8b4365a3d966bfe8f2e53))
* type the unvalidated MCP boundaries (part of [#1222](https://github.com/arii/boomtick/issues/1222)) ([#1224](https://github.com/arii/boomtick/issues/1224)) ([45e15ff](https://github.com/arii/boomtick/commit/45e15ffdf04400dfbe880c2a5fcd52ab3e6e0819))
* unify receipt directory resolution so submit_pr finds td.* receipts ([#1239](https://github.com/arii/boomtick/issues/1239)) ([222ea10](https://github.com/arii/boomtick/commit/222ea10375dc00dfbadf989feaeb4af143c64d10))

## [0.11.1](https://github.com/arii/boomtick/compare/mcp-v0.11.0...mcp-v0.11.1) (2026-11-08)


### Bug Fixes

* fail loud on repo-resolve and sessions-unknown gate + provider scorecard ([#1216](https://github.com/arii/boomtick/issues/1216)) ([1aae0ba](https://github.com/arii/boomtick/commit/1aae0ba3a90270eb330c28396bebdd825649f78f))

## [0.11.0](https://github.com/arii/boomtick/compare/mcp-v0.10.0...mcp-v0.11.0) (2026-11-06)


### Features

* mega rollup — close [#1142](https://github.com/arii/boomtick/issues/1142), [#1143](https://github.com/arii/boomtick/issues/1143), [#1139](https://github.com/arii/boomtick/issues/1139), [#1140](https://github.com/arii/boomtick/issues/1140) ([#1154](https://github.com/arii/boomtick/issues/1154)) ([f409dbc](https://github.com/arii/boomtick/commit/f409dbc91076be0ea4903ae6d45c0e8bdd8a2957))

## [0.10.0](https://github.com/arii/boomtick/compare/mcp-v0.9.0...mcp-v0.10.0) (2026-11-03)


### Features

* **cli:** local session parity — td agent run, session, skill ([#1102](https://github.com/arii/boomtick/issues/1102)) ([aa2e473](https://github.com/arii/boomtick/commit/aa2e47345bde1da4aa3be8685a7d010e8d2a9a63))
* **mcp:** adopt pre-existing worktree schemas for lifecycle tools ([cbc0537](https://github.com/arii/boomtick/commit/cbc0537a2f1d8b9855154d883953b310356d1ca9))
* **mcp:** agent_merge_approved → agent_submit_pr (no agent merge authority) ([#1105](https://github.com/arii/boomtick/issues/1105)) ([71d8393](https://github.com/arii/boomtick/commit/71d8393fe0b90a00113af9cba908f830c7ae4398))
* **mcp:** real execution in agent_dispatch sessions ([129743b](https://github.com/arii/boomtick/commit/129743b0135c4a3129f3afd8fcd7a125acf26e59))
* **mcp:** real execution in agent_dispatch sessions ([#1096](https://github.com/arii/boomtick/issues/1096)) ([523c957](https://github.com/arii/boomtick/commit/523c9570bf169ca17431ea54e54054afba63c04d))
* **mcp:** skill_list/skill_read session tools ([#1101](https://github.com/arii/boomtick/issues/1101)) ([b9aeb67](https://github.com/arii/boomtick/commit/b9aeb671d0025b8452497045cb939d7969042036))
* **mcp:** worktree_create/list/remove session tools ([66e05c3](https://github.com/arii/boomtick/commit/66e05c350b47e118926720e183723a9563f2f473))
* **mcp:** worktree_create/list/remove session tools ([#1100](https://github.com/arii/boomtick/issues/1100)) ([a3d10a6](https://github.com/arii/boomtick/commit/a3d10a6c63b51716088a5ab71bb1faff0b6af96f))


### Bug Fixes

* **mcp:** wrap bare arrays in createSuccessResult ([537085d](https://github.com/arii/boomtick/commit/537085ddfe3eb57ea0d27063cb74c2a50d2f0271))
* **mcp:** wrap bare arrays in createSuccessResult ([#1088](https://github.com/arii/boomtick/issues/1088)) ([a7d87ee](https://github.com/arii/boomtick/commit/a7d87ee088c91b26d96c7c1e844baee51f004e3c))

## [0.9.0](https://github.com/arii/boomtick/compare/mcp-v0.8.1...mcp-v0.9.0) (2026-11-02)


### Features

* **cli:** add td gh pr-view and run-jobs commands ([a6100d7](https://github.com/arii/boomtick/commit/a6100d7d19e849892cd4120aa5020474a8fe3d40)), closes [#1082](https://github.com/arii/boomtick/issues/1082) [#1083](https://github.com/arii/boomtick/issues/1083)
* **cli:** add td gh pr-view and run-jobs commands ([#1085](https://github.com/arii/boomtick/issues/1085)) ([64bc1c4](https://github.com/arii/boomtick/commit/64bc1c484503fec98bc840f5ae5d1d2b883c7062))

## [0.8.1](https://github.com/arii/boomtick/compare/mcp-v0.8.0...mcp-v0.8.1) (2026-11-02)


### Bug Fixes

* **mcp:** load stack .env so jules_* tools see JULES_API_KEY ([#1072](https://github.com/arii/boomtick/issues/1072)) ([e8e0bc7](https://github.com/arii/boomtick/commit/e8e0bc757cb5c8a1bc7fc5dc639d45aa3939d715))
* **mcp:** strip emoji from agent-discuss verification status strings ([#1070](https://github.com/arii/boomtick/issues/1070)) ([3388c42](https://github.com/arii/boomtick/commit/3388c421f2eebc2186510b43b763ebd2e6a1c368))
* **td:** stop build-repo-context clobbering cli-schema.json ([#1069](https://github.com/arii/boomtick/issues/1069)) ([ecf952e](https://github.com/arii/boomtick/commit/ecf952e0b853b2fe7e92386d8f51d67d7c599f43))

## [0.8.0](https://github.com/arii/boomtick/compare/mcp-v0.7.4...mcp-v0.8.0) (2026-11-02)


### Features

* **contract:** machine-readable front-matter in AGENT_CONTRACT.md with shared dependency caching ([c5a4790](https://github.com/arii/boomtick/commit/c5a479065f9817279f4fdd21c1bfca8ef62da7b7))
* **contract:** machine-readable front-matter in AGENT_CONTRACT.md with shared dependency caching ([78317bf](https://github.com/arii/boomtick/commit/78317bf187ba32b0cf1dcd5152d3f5502dc3224d))
* **contract:** machine-readable front-matter in AGENT_CONTRACT.md with shared dependency caching ([#1047](https://github.com/arii/boomtick/issues/1047)) ([507464b](https://github.com/arii/boomtick/commit/507464bd8daa3cc81a504e8df65c3e2bdf0e465f))
* **mcp:** agent_discuss fixed-topic protocol ([#1044](https://github.com/arii/boomtick/issues/1044)) ([946897d](https://github.com/arii/boomtick/commit/946897d9d4f2c0fa2fce66d5847e63f690baecd3))
* **mcp:** agent_dispatch with worktree-scoped sessions (agent_status, agent_logs) ([ae10c37](https://github.com/arii/boomtick/commit/ae10c37ee04a116fef953f98c91e3d90a013d4e6))
* **mcp:** agent_dispatch with worktree-scoped sessions (agent_status, agent_logs) ([2817fe4](https://github.com/arii/boomtick/commit/2817fe45b5f9d631098c0a35539bd41ebd874483))
* **mcp:** agent_dispatch with worktree-scoped sessions (agent_status, agent_logs) ([f201ab0](https://github.com/arii/boomtick/commit/f201ab0a86c43f0967699ca10bce456d290b4904))
* **mcp:** agent_dispatch with worktree-scoped sessions (agent_status, agent_logs) ([82f6684](https://github.com/arii/boomtick/commit/82f668454c076b4806002f21100fd038a41f741a))
* **mcp:** agent_dispatch with worktree-scoped sessions (agent_status, agent_logs) ([#1046](https://github.com/arii/boomtick/issues/1046)) ([df5313e](https://github.com/arii/boomtick/commit/df5313e830d40a2fec7170fae50dc103816a1e07))
* **mcp:** worktree lifecycle tools ([d1d3fb4](https://github.com/arii/boomtick/commit/d1d3fb42a56a3530c793503e9b7972d8307057d9))
* **mcp:** worktree lifecycle tools (worktree_create, worktree_list, worktree_remove) ([#1042](https://github.com/arii/boomtick/issues/1042)) ([1ca2ae1](https://github.com/arii/boomtick/commit/1ca2ae15010f062f7e2bed9f4da0bac89991c00a))


### Bug Fixes

* **mcp:** clarify repo override param description and surface errors in repo_get_workflow_runs (fixes [#1025](https://github.com/arii/boomtick/issues/1025)) ([818342e](https://github.com/arii/boomtick/commit/818342ebf224d727e4581271b9263194d72e0e34))
* **mcp:** clarify repo override param description and surface errors in repo_get_workflow_runs [skip-scope-check] ([#1051](https://github.com/arii/boomtick/issues/1051)) ([6ab5003](https://github.com/arii/boomtick/commit/6ab5003735696faa3c3d26ba0a0d6454dd3baca3))
* **mcp:** restore worktree schema models and align session manager types ([2629dc6](https://github.com/arii/boomtick/commit/2629dc6aa11379238099f6dd42b143a98b385d3a))
* **repair-flow:** improve branch observability, conflict accuracy, repo overrides ([#1058](https://github.com/arii/boomtick/issues/1058)) ([8f96ef8](https://github.com/arii/boomtick/commit/8f96ef8c2071e1db0b7ed1056c9640f03b4e7f3c))

## [0.7.4](https://github.com/arii/boomtick/compare/mcp-v0.7.3...mcp-v0.7.4) (2026-11-01)


### Bug Fixes

* **mcp:** sanitize tool names to conform with MCP client tool naming regex ([#1031](https://github.com/arii/boomtick/issues/1031)) ([cb13f04](https://github.com/arii/boomtick/commit/cb13f040a5ff7559e68edbd28dde6b54fdd709e3))

## [0.7.3](https://github.com/arii/boomtick/compare/mcp-v0.7.2...mcp-v0.7.3) (2026-11-01)


### Bug Fixes

* **ci:** include workspace unit and script tests in vitest config ([#1022](https://github.com/arii/boomtick/issues/1022)) ([80de0f8](https://github.com/arii/boomtick/commit/80de0f8d710637294b06c9302dc59468fc703ef4))
* **mcp:** align resource URI schemes with MCP server discovery and add context status check tool ([#1016](https://github.com/arii/boomtick/issues/1016)) ([522cae1](https://github.com/arii/boomtick/commit/522cae149cf302a6c66c8c0f20e17309fa483173))
* **mcp:** wrap jules.list_sessions response in object ([#1013](https://github.com/arii/boomtick/issues/1013)) ([0e14e8d](https://github.com/arii/boomtick/commit/0e14e8d09d4880a281ff5153ac56be61dff848bd))

## [0.7.2](https://github.com/arii/boomtick/compare/mcp-v0.7.1...mcp-v0.7.2) (2026-10-29)


### Bug Fixes

* **mcp:** remove legacy repo://agent-contract resource while retaining underscore variant ([fce9e3b](https://github.com/arii/boomtick/commit/fce9e3b6d09c6a80d714f548d0c3a4fb919ef787))

## [0.7.1](https://github.com/arii/boomtick/compare/mcp-v0.7.0...mcp-v0.7.1) (2026-10-29)


### Bug Fixes

* **mcp:** resolve ecosystem_repos without requiring local path existence during isolated test runs ([53ab66a](https://github.com/arii/boomtick/commit/53ab66ab6503c93ff07bfd4e525a5f490df16386))
* **mcp:** resolve target workspace dynamically in repo.create_branch and worktree tools ([#990](https://github.com/arii/boomtick/issues/990)) ([cd2f34e](https://github.com/arii/boomtick/commit/cd2f34ea8607f037b855d41f899bf5152dc13c1f))

## [0.7.0](https://github.com/arii/boomtick/compare/mcp-v0.6.2...mcp-v0.7.0) (2026-10-29)


### Features

* **aggregate:** agent onboarding, multi-repo context, and sequential orchestration ([#1001](https://github.com/arii/boomtick/issues/1001)) ([7060777](https://github.com/arii/boomtick/commit/7060777195a84d391b5098226ce06a04ddefcd9a))
* **aggregate:** pure-node container, review runner hardening, mcp modernization, and offline dag engine ([#1002](https://github.com/arii/boomtick/issues/1002)) ([056503c](https://github.com/arii/boomtick/commit/056503c8c21b5bd99f3b9d874ee7fac25972362a))
* **mcp:** modernize boomtick-mcp with typed outputSchema, resources interface, and streamable HTTP transport ([26401df](https://github.com/arii/boomtick/commit/26401df06774e9de7756a375e0080810cc35926e))


### Bug Fixes

* **mcp:** resolve active repository dynamically across workspaces ([#981](https://github.com/arii/boomtick/issues/981)) ([9a757ea](https://github.com/arii/boomtick/commit/9a757ea5d1a878861e69bee4e36201849f7a03e4))

## [0.6.2](https://github.com/arii/boomtick/compare/mcp-v0.6.1...mcp-v0.6.2) (2026-10-28)


### Bug Fixes

* **ci:** fix release pipeline schema generation and issue quality check on automated alerts [skip-scope-check] ([#956](https://github.com/arii/boomtick/issues/956)) ([a0e6114](https://github.com/arii/boomtick/commit/a0e6114e33dac799313f36f363de6008477cebfe))
* **cli:** Eliminate runtime sys.path mutations in schema_gen.py ([#967](https://github.com/arii/boomtick/issues/967)) ([e1654de](https://github.com/arii/boomtick/commit/e1654dec8cf4af0da08d0808ee815e39cb9ab634))

## [0.6.1](https://github.com/arii/boomtick/compare/mcp-v0.6.0...mcp-v0.6.1) (2026-10-23)


### Bug Fixes

* **mcp:** mount missing handlers for github_get_pr_reviews, github_get_pr_commits, and repo_get_workflow_runs [skip-scope-check] ([#916](https://github.com/arii/boomtick/issues/916)) ([60a2851](https://github.com/arii/boomtick/commit/60a2851a2f2d5ac8010422796573b7ea20bb6767))

## [0.6.0](https://github.com/arii/boomtick/compare/mcp-v0.5.0...mcp-v0.6.0) (2026-10-22)


### Features

* aggregate PRs 908, 893, 895, 896, 897, 898 (canonical td migration, modern MCP, multi-target release, code intelligence, container suggestions) ([#910](https://github.com/arii/boomtick/issues/910)) ([3636191](https://github.com/arii/boomtick/commit/36361910cf0a2d9b8648a951e3338143520bb664))

## [0.5.0](https://github.com/arii/boomtick/compare/mcp-v0.4.2...mcp-v0.5.0) (2026-10-19)


### Features

* **tooling:** add PR reviews, PR commits, workflow runs inspection, and repo overrides ([#834](https://github.com/arii/boomtick/issues/834)) ([42a8638](https://github.com/arii/boomtick/commit/42a8638add4ce8278dedacd6d8d14acc9e0a3bb9))

## [0.4.2](https://github.com/arii/boomtick/compare/mcp-v0.4.1...mcp-v0.4.2) (2026-10-12)


### Bug Fixes

* **mcp:** map tool JSON Schema to parameters object in sync-mcp-schemas ([#802](https://github.com/arii/boomtick/issues/802)) ([a57a9ae](https://github.com/arii/boomtick/commit/a57a9aef32109242882d682fcbd1a9ff0a81cffe))
* **mcp:** resolve identifier regex, commit patch, timeout, and parameter casing bugs ([#815](https://github.com/arii/boomtick/issues/815)) ([1f3b232](https://github.com/arii/boomtick/commit/1f3b232d8550fa87eac2dd974bfd67252a8f4da1))
* **mcp:** support dynamic repo context resolution and --repo forwarding across workspaces ([#811](https://github.com/arii/boomtick/issues/811)) ([f7e1665](https://github.com/arii/boomtick/commit/f7e166594f170843b7f2e267fab119c631bf3c83))

## [0.4.1](https://github.com/arii/boomtick/compare/mcp-v0.4.0...mcp-v0.4.1) (2026-09-22)


### Bug Fixes

* **cli,mcp:** improve workspace config resolution and github repo detection ([#787](https://github.com/arii/boomtick/issues/787)) ([0103e90](https://github.com/arii/boomtick/commit/0103e904d30213cc336a1ce9567ad59257494236))

## [0.4.0](https://github.com/arii/boomtick/compare/mcp-v0.3.7...mcp-v0.4.0) (2026-09-04)


### Features

* **impact:** add targeted route and viewport options for visual diff… ([#775](https://github.com/arii/boomtick/issues/775)) ([c767fd4](https://github.com/arii/boomtick/commit/c767fd47063ce6a1078a728c3af79bcf18e2c5c5))

## [0.3.7](https://github.com/arii/boomtick/compare/mcp-v0.3.6...mcp-v0.3.7) (2026-08-17)


### Bug Fixes

* **ci:** remove submodule-pinned action refs from impact-analysis ([#723](https://github.com/arii/boomtick/issues/723)) ([d6e0494](https://github.com/arii/boomtick/commit/d6e0494fe8ac781777fb1546bb3c0f0102074a5c))
* ensure impact analysis posts PR comments and sends Jules messages ([#724](https://github.com/arii/boomtick/issues/724)) ([a52cc8e](https://github.com/arii/boomtick/commit/a52cc8e220def8bf2057b4da1b596e80fc0eed1f))
* resolve script fallback paths in mcp impact-analysis action ([#716](https://github.com/arii/boomtick/issues/716)) ([b29dd06](https://github.com/arii/boomtick/commit/b29dd067da2b45fc8410ca26e34a8c74626fe937))

## [0.3.6](https://github.com/arii/boomtick/compare/mcp-v0.3.5...mcp-v0.3.6) (2026-08-13)


### Bug Fixes

* **ai:** add gemini fallback logic to AIClient ([5cc87cc](https://github.com/arii/boomtick/commit/5cc87cc79e65df79db98bc27e679d14ffdd2d18d))
* **ai:** add gemini fallback logic to AIClient ([3ba37ec](https://github.com/arii/boomtick/commit/3ba37ec50a7447a9517e9f0029ff05ee01adf4d8))
* resolve td-cli not found in impact-analysis CI action ([#508](https://github.com/arii/boomtick/issues/508)) ([702643f](https://github.com/arii/boomtick/commit/702643f9d0d2447ae7baf20d22d553a7dfbae777))

## [0.3.5](https://github.com/arii/boomtick/compare/mcp-v0.3.4...mcp-v0.3.5) (2026-08-05)


### Bug Fixes

* **ci:** add missing setup and install to impact-analysis action ([#433](https://github.com/arii/boomtick/issues/433)) ([cbfb073](https://github.com/arii/boomtick/commit/cbfb073ee8a817194a9cd147d249debecb152263))

## [0.3.4](https://github.com/arii/boomtick/compare/mcp-v0.3.3...mcp-v0.3.4) (2026-07-21)


### Bug Fixes

* **actions:** use proper relative paths for composite actions ([#272](https://github.com/arii/boomtick/issues/272)) ([bba0e52](https://github.com/arii/boomtick/commit/bba0e52d68510e1a9905dc9675b4f74d052a4a2b))

## [0.3.3](https://github.com/arii/boomtick/compare/mcp-v0.3.2...mcp-v0.3.3) (2026-07-20)


### Bug Fixes

* resolve ERR_MODULE_NOT_FOUND when running check-visual-changes.ts ([#259](https://github.com/arii/boomtick/issues/259)) ([54f4a2f](https://github.com/arii/boomtick/commit/54f4a2f842517d4de31cf201efbeb6fdf5a57c94))

## [0.3.2](https://github.com/arii/boomtick/compare/mcp-v0.3.1...mcp-v0.3.2) (2026-07-17)


### Bug Fixes

* pass jules_api_key env to impact analysis steps ([#151](https://github.com/arii/boomtick/issues/151)) ([a4744ee](https://github.com/arii/boomtick/commit/a4744eeed2d665eb87053f828551a1136259b0fc))

## [0.3.1](https://github.com/arii/boomtick/compare/mcp-v0.3.0...mcp-v0.3.1) (2026-07-17)


### Bug Fixes

* resolve workflow audit failures and consolidate automation ([#110](https://github.com/arii/boomtick/issues/110)) ([aa3682b](https://github.com/arii/boomtick/commit/aa3682b966cc3de6639f0a895bfafffb89106fcb))

## [0.3.0](https://github.com/arii/boomtick/compare/mcp-v0.2.1...mcp-v0.3.0) (2026-07-15)


### Features

* **cli:** Add tool to fetch PR and review comments natively ([#3355](https://github.com/arii/boomtick/issues/3355)) ([7c98b80](https://github.com/arii/boomtick/commit/7c98b8097b51066abc2c97ab16582a451565b626))
* Consolidate CI setup logic into composite action ([#3073](https://github.com/arii/boomtick/issues/3073)) ([ac9012f](https://github.com/arii/boomtick/commit/ac9012f4ec377c29fada9f71d1091854394d96c0))
* consolidated package extraction for boomtick-pkg ([#3491](https://github.com/arii/boomtick/issues/3491)) ([8e33e34](https://github.com/arii/boomtick/commit/8e33e34e4ca2711d1468944c0f8294386bf26445))
* Handle missing node_modules gracefully in verify:schemas script ([#3438](https://github.com/arii/boomtick/issues/3438)) ([b9645a8](https://github.com/arii/boomtick/commit/b9645a8d9846dbafab2ca5a1c6951005ad862af1))
* **mcp:** add dedicated github.get_pr tool ([#3277](https://github.com/arii/boomtick/issues/3277)) ([a74dc79](https://github.com/arii/boomtick/commit/a74dc79e1d7d1a4ade89852c28a16ec5b834ea30))
* migrate release workflows to boomtick-pkg and setup symlinks wi… ([#3614](https://github.com/arii/boomtick/issues/3614)) ([0b31b7c](https://github.com/arii/boomtick/commit/0b31b7c7869beea22d47d5b0834eb3f99243a464))
* Unified Python Core Engine Consolidation ([#3166](https://github.com/arii/boomtick/issues/3166)) ([0dad8bb](https://github.com/arii/boomtick/commit/0dad8bbdf3e331e25a5b106c35d95ee38bf0c012))


### Bug Fixes

* add state parameter to github.issue_update MCP schema ([#3205](https://github.com/arii/boomtick/issues/3205)) ([5642e83](https://github.com/arii/boomtick/commit/5642e833dcf66cdd309a489a4935f247fe9a5f1e))
* **ci:** handle missing AI logs gracefully in verify-metrics ([#3554](https://github.com/arii/boomtick/issues/3554)) ([5e0c346](https://github.com/arii/boomtick/commit/5e0c34659d6344ff7a79a86dc88d06bee8b96998))
* **ci:** handle missing AI logs gracefully in verify-metrics ([#3580](https://github.com/arii/boomtick/issues/3580)) ([b126289](https://github.com/arii/boomtick/commit/b126289e565c403a1a84ba5160b40223ea8ccce7))
* **ci:** pass --ignore-scripts to impact build main ([#53](https://github.com/arii/boomtick/issues/53)) ([7160e49](https://github.com/arii/boomtick/commit/7160e494992764d9d95f0dadd0c5c5d23f199428))
* **ci:** pass --ignore-scripts to impact build main ([#55](https://github.com/arii/boomtick/issues/55)) ([4a5d1d9](https://github.com/arii/boomtick/commit/4a5d1d989f21fd62627e28027624b1bb4982127b))
* detect-antipatterns.mjs path resolution and impact-analysis-utils eslint errors ([#52](https://github.com/arii/boomtick/issues/52)) ([797475e](https://github.com/arii/boomtick/commit/797475ef8b93c5d74627d329e7bf842852a374c8))
* **mcp:** use sessionId for jules tools to avoid PR ID confusion ([#3286](https://github.com/arii/boomtick/issues/3286)) ([0c4147b](https://github.com/arii/boomtick/commit/0c4147b8cdd98160f0422dcf73ec8b35164176bf))
* **mcp:** use z.input instead of z.infer for CreateBranchInputSchema ([#3094](https://github.com/arii/boomtick/issues/3094)) ([baeaf41](https://github.com/arii/boomtick/commit/baeaf41a0333b73dc597a72c876e87c4dd4a1ae3))
* path resolution and linting issues in impact analysis ([#49](https://github.com/arii/boomtick/issues/49)) ([2b23a39](https://github.com/arii/boomtick/commit/2b23a39848e4c012d7c94b633c0627cad85619f6))
* resolve ModuleNotFoundError in Jules session creation and isolate python env ([#3442](https://github.com/arii/boomtick/issues/3442)) ([6870392](https://github.com/arii/boomtick/commit/6870392b6a1f5784110d9a75a1e6b972cf297775))
* Resolve tester findings and update progress documentation ([#3191](https://github.com/arii/boomtick/issues/3191)) ([1cfea38](https://github.com/arii/boomtick/commit/1cfea3813129f9289122a12f80c543103a541f6a))

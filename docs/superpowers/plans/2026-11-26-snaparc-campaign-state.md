# SnapArc campaign state — replacement PLAN turn 2
Canonical scope: 2026-11-26-snaparc-cdpa-goal.txt, 2026-11-26-snaparc-campaign-rules.md, approved floating spec and plan in this directory. Original base 2f8ef9427989c7dce5e9a3f859a0155403913aa0; last verified pre-ledger HEAD e94e763d987a3f36413d5dc8a8d43bbd5963dcd6. Main ref equals base. This ledger's own checkpoint SHA is obtained with git log -1 --format=%H -- this file (cannot embed self hash).
Predecessor cdpa-idem-018ea368fa8619892293f56f STOPPED; replacement cdpa-20261126-035007-ebf260c0 RUNNING PLAN, route_seq 2/max_routes 8 per GET /api/tasks. No duplicate submission; no replay of accepted DEV2. No product change yet; untracked regression preserved.
## Checklist
- DONE intake, independent AUDIT and reconciled PLAN2 contract; predecessor reports 1–5.
- PARTIAL baseline: 12 passive withdrawn runs, 3 each 0/1/5/6 windows, 30s, harness SHA256 5A95D416EC6FA52E10D4F2339F514278F6E100D639E688954F1B9926FC8B84CE; baseline.json SHA256 359889066C2DFF643B430EC688A9A72E886C7CDBF217C04C07965566373BD285. Process exit unavailable; visible/native and comparative measurements open.
- PARTIAL lifecycle RED tests/gui/test_floating_window_lifecycle.py SHA256 2969911EE3C95440E39BB78630036EAA7B6F7F6BE62EABBF154A1BFCB8A3AE55; prior 2 failed/1 passed/2 deselected. No GREEN.
- OPEN N01 show, N02 hide foreground, N03 raise obscured, N04 X preservation, N05 latch, N06 debounce, N07 restart, N08 revision/slow I/O, N09 failure/corrupt, N10 archive, N11 STT identity.
- OPEN W01 cap/deadlock, W02 isolation, W03 worker, W04 topology/clamp, W05 corner conflicts, W06 protected workflows.
- OPEN M01 formats, M02 Vietnamese alignment, M03 offline Mermaid, M04 streaming, M05 exact copy, M06 responsiveness/themes/security.
- PARTIAL P01; independent TEST and REVIEW OPEN. No acceptance PASS.
## Evidence and decisions
Prior baseline focused suite 61 pass/1 fail; isolated failing node 1 pass; possible collection contamination not proven. No new tests by PLAN. DEV interrupted twice before implementation; changed approach: PLAN now archives durable reports and checkpoints ledger itself, eliminating repeated prerequisite delegation. Next DEV must start lifecycle repair directly after reading archive and verifying ownership, then checkpoint each slice. Use retained MD start_process in exact workspace (one-shot shell ENOENT), cleared Python environment and offline settings from predecessor PLAN2. No M365 conflict identified/advice claimed. No push/release or live user data.
## Report inventory
All paths relative to exact worktree. Durable API archive root .plan/snaparc-floating-notes-202611262/durable/; file names below are exact. GET /api/tasks/{id}, GET returned material_url; untruncated content written UTF-8 and verified text equality. Five predecessor report hashes match original files in .plan/snaparc-floating-notes-20261126/ (same role/turn order). Five additional rows are handoff references, not missing substantive reports. Current two role reports match originals in .plan/snaparc-floating-notes-202611262/. API archive captures all available rows at PLAN2 pre-report; no claim of unseen chat transcript access.
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_1.txt` SHA256 7CF75B64B1216EE1D9DFF46F196A1BF4517F6B338210F438D22772D546690B43
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_2.txt` SHA256 C41D40FF97FFD52AE79A084CEB0751D16B322587EAD41C60DD18FA2938AA7DFC
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_handoff-hop-2.txt` SHA256 359F7961CA5B86D481FCDA18E3FE8897398660818953AA75F6BCBD89F9513199
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_handoff-hop-4.txt` SHA256 F62C95877E31B5FD083315A6FE281A760167E93AA98916757293CD2479AE584B
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_runtime-current-handoff.txt` SHA256 888392CDF9220474D525C884034BC4948E55A0F35C3AD7FFBC66FB6D86994FCB
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_1.txt` SHA256 EED6A2446EAF6BDB4413F6A86E42959094BAE93D5FDF649E0232640BF1D24662
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_2.txt` SHA256 AEDAD6DBA531DB50AC2435FB41BF965F3EDA89C3E2D5151980CBFF5DAFA0F679
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_3.txt` SHA256 EDE5559B4AABC043BD77A68C1839C82E2E8B4E7D1D0E4E98A9DEEEDE66E3FBED
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_4.txt` SHA256 A5593A5BDDDACBDA6781B27C2EA4E628AFD3958C3C004BC19534D11B2A1363DE
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_5.txt` SHA256 AF9A3285BC62523969DEE52AD9A4D15B3CFD4AD9FCE67B73A823F3F8DEF4231D
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_handoff-hop-2.txt` SHA256 47CA99648B4B0CFC5C22495A34ED9673812D4142B75291312CB897562946E5C6
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_handoff-hop-3.txt` SHA256 4517F6854A1A09ABAB037A591EBFF0EB5345411ECD6C1F296F93D0E3E8228BF4
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_handoff-hop-5.txt` SHA256 6D0866271CD511C24181E40BAE06920D60ECD069E92CBEB890255C151B2747A5
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_handoff-hop-7.txt` SHA256 F5DB9789FFE5647117698404253BFDED901AB9B1CEA1118763440BBC776020D8
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-idem-018ea368fa8619892293f56f_handoff-hop-8.txt` SHA256 BAAD9921CBAD25EE7AA2351AB18659A495792FFA723E143B939055B8CE43F22B

## PLAN turn 3 recovery checkpoint
Fresh HEAD 1261f248950bd490c9d97424b9b0fb3eb0ef6f6d; main unchanged; only existing untracked lifecycle regression, hash unchanged. Current task RUNNING PLAN route_seq 4/max_routes 8; predecessor STOPPED. DEV2 interrupted without product edits or tests. No new acceptance PASS. Changed strategy: next DEV exclusively bounded Slice 1 lifecycle implementation, checkpoint and route TEST for independent focused evidence; later slices remain mandatory, successor coordination before budget exhaustion. No new writer or duplicate Send. No M365 conflict or advice.
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_3.txt` SHA256 AF88DD77B3CCD4B4EBCCDA38FCE5E7CA5D81988D8F52EDB734FBE88F4F7A9086
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_4.txt` SHA256 968A61B9BCCCB54D8AACB006B733FDCB0C454E571A9CF76BB2FF6C6A6E414166
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_handoff-hop-5.txt` SHA256 CC62A293A2E3950375D1247293637A554DF03F55E667D3DCE9F669A66FE30ECD
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_handoff-hop-7.txt` SHA256 C8756ADFB780E74BCA9D6F6468507C6D93BC209B8BB019BE79CEFEE13828CAA8

## PLAN turn 4 budget exhaustion
Fresh HEAD c0751c40a3c9309f49b5f4afbbbb20f7fec347ec; clean status; main unchanged at base. Current task RUNNING PLAN route_seq 8/max_routes 8, predecessor STOPPED. Slice 1 candidate commits 2152d6a and c0751c4. Independent TEST on 2152d6a: 5 focused, 21 GUI, 56 protected tests plus 3 subtests reported passing; native 2 PASS/3 FAIL (constructor orphan, reentrant cap overflow, failed guard victim unregistered). DEV corrective c0751c4 reports 13 focused PASS and all five native probes PASS; independent recheck and REVIEW of corrected SHA remain mandatory. W01/W06 PARTIAL; W02-W05, N01-N11, M01-M06 OPEN; P01 PARTIAL. No M365 conflict/advice. No DONE.
Continuation request: authorized coordinator must dispatch exactly one ordinary successor after this task relinquishes write ownership. Team snaparc-floating-notes-202611263; deterministic idempotency key snaparc-floating-notes-20261126-generation-3; predecessor cdpa-20261126-035007-ebf260c0. Do not depend on DONE from this paused task. Full goal and rules plus ledger and all indexed reports must be supplied. First independent TEST/REVIEW corrected lifecycle, then remaining slices and full acceptance. No duplicate writer.
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_5.txt` SHA256 C41AA6D4EAF7C125E2AB3FD5BE83C0E3264F39401FE3947A7846317DCD13F845
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_6.txt` SHA256 1499FFC84224D3EBACBFF95D81ECD3F26650C8FFB921BF7206C45C23F5A30E74
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_7.txt` SHA256 68A91C6FA6758AC7844638C74ABFE11B7412BA56E38FE95D343C5D41E6659052
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_8.txt` SHA256 BD6F69D361C3191D44B4C3EC403BBEA014A2F7A186C75BEE24A771DFD08B52C2
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_handoff-hop-10.txt` SHA256 D9D3D681B4582174A2330DAB2635124E80D0124695B76DC8E41B2851B28755A4
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_handoff-hop-11.txt` SHA256 A1ED2035A695A61A6B2FDA5E0D3DB3FBB870D764812D7D83041D70A23FDBB269
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_handoff-hop-12.txt` SHA256 995BD6C4539ED686B884AC3680F3E3A5A05BED936E7C738FD9F9675D1EE70839
- `.plan/snaparc-floating-notes-202611262/durable/cdpa-20261126-035007-ebf260c0_handoff-hop-8.txt` SHA256 1491355E37E61E83360AD62A905BAEE9BF82138E7FD6AEB229669F7733B32C58

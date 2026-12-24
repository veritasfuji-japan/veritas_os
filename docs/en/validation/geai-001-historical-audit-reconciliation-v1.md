# GEAI-001 — historical audit reconciliation ledger v1

2026-12-21. **DRAFT INVESTIGATION RECORD / OPEN / NO APPROVAL OR MERGE WAIVER.**

Scope: PRs #2679–#2723; reference main `f3cdd6d834fd59d5933d2eb22611d2e615e3f73a`.
45 inspected, 44 merged, 35 merged with a failed historical-review check
on the observed final PR head, nine merged with historical-review skipped,
one open. These are observed check states, not a count of authenticated
exception approvals. Older PRs outside this interval are not assessed.
The severity P0 is a proposed governance priority, not a confirmed
execution incident.

## Source-bound inventory

F = merged, historical job failed; S = merged, historical job skipped;
O = open, historical job failed at observed historical head. For F,
the retrieved job logs showed HTTP 404 in artifact metadata lookup
after historical pytest passed (4 cases for #2680, 12 for other F rows).
No claim of a specific cause for every 404. All F rows have exception
authorization UNKNOWN and change-impact assessment INCOMPLETE.
A skipped check is neither historical success nor evidence of authorization.
Source links identify live GitHub records; this ledger is not an archival
copy of those logs.

| PR | Observed head | Merge commit | Historical job | Status |
| --- | --- | --- | --- | --- |
| [#2679](https://github.com/veritasfuji-japan/veritas_os/pull/2679) | `6811606c0c911a33cf98000a98fe244a8357fa6f` | `36ead540118a92ac6705fa557474fd5d5b54c4cb` | [154165121849](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50011710128/job/154165121849) | F |
| [#2680](https://github.com/veritasfuji-japan/veritas_os/pull/2680) | `b01d831eeef8091b572fcbcbf55ce49d0c127aab` | `e08cfcb98476c2e34444057a4c73428c4e37230e` | [153425042532](https://github.com/veritasfuji-japan/veritas_os/actions/runs/49798624441/job/153425042532) | F |
| [#2681](https://github.com/veritasfuji-japan/veritas_os/pull/2681) | `df8117d8cf758eb52ed6d1ff5798f405c95dbad2` | `e0de2eaf55fd3d3c174bb4073cc126458da99fa8` | [153941875423](https://github.com/veritasfuji-japan/veritas_os/actions/runs/49944723382/job/153941875423) | S |
| [#2682](https://github.com/veritasfuji-japan/veritas_os/pull/2682) | `4920a6c9a86885e118abc1a597bc005aa1ae8107` | `4f02485a51c55998674ba484e4c8a441dc12ab4b` | [154212720860](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50025337675/job/154212720860) | F |
| [#2683](https://github.com/veritasfuji-japan/veritas_os/pull/2683) | `268919e91fb2f7e6ec17283e1c1c6800b6e77e57` | Not merged | [155700979225](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50461089221/job/155700979225) | O |
| [#2684](https://github.com/veritasfuji-japan/veritas_os/pull/2684) | `137606c21c55a48a186652e86f60c441b13886d1` | `d5ce385de6cdae367d0ed669796d9caa475937fd` | [154259318232](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50038308968/job/154259318232) | S |
| [#2685](https://github.com/veritasfuji-japan/veritas_os/pull/2685) | `f93f5f065c13f0ff45d33cb067cb071c380ccfc5` | `d21c1ac457826895160c2c9fe8b4a8d1ab512ddc` | [154352481665](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50066288151/job/154352481665) | F |
| [#2686](https://github.com/veritasfuji-japan/veritas_os/pull/2686) | `b797d399fac615b5f15ffc5b49163184a36d5a71` | `6adedb09631928b6ca3c466ffb3a1defe5317cfe` | [154396058734](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50079192556/job/154396058734) | F |
| [#2687](https://github.com/veritasfuji-japan/veritas_os/pull/2687) | `8321c487056d4e9185d9c89ffc44c3c9ef6395bb` | `f4dd706eb86f65c4208371c7770417ffb05dec2a` | [154427129613](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50088011274/job/154427129613) | F |
| [#2688](https://github.com/veritasfuji-japan/veritas_os/pull/2688) | `9ed4b0e8b6b52fe83de307c42ad97280e41be128` | `0b06ebfe4d4d8669a32ddac0543dd6e3d8a0c6c0` | [154813397009](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50197856478/job/154813397009) | F |
| [#2689](https://github.com/veritasfuji-japan/veritas_os/pull/2689) | `f43ca213f54a700a597f1f006eb01862f9b8ffdd` | `f24463bdc0aba5a894e7367f8e0574cdbb1da999` | [154834025524](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50203604538/job/154834025524) | F |
| [#2690](https://github.com/veritasfuji-japan/veritas_os/pull/2690) | `aeecfe91517169d602e0dbf25964664ca9d0c1c8` | `6487844e97bd3aec45c1f0af1a98662b152cc11c` | [154852709190](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50209433989/job/154852709190) | F |
| [#2691](https://github.com/veritasfuji-japan/veritas_os/pull/2691) | `b15f3406cc9e08c4b7ce45e431fe76a5c9a1d590` | `7918ee559f7d528c10e6c11c3dd44749b98699a3` | [154879642036](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50217606359/job/154879642036) | F |
| [#2692](https://github.com/veritasfuji-japan/veritas_os/pull/2692) | `bb65d7d6fc1c12f0771daedf54b994078af0d5bd` | `eabce2828d86795d74b4a92987f9d6ef1e39bf4b` | [154920182327](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50230785006/job/154920182327) | F |
| [#2693](https://github.com/veritasfuji-japan/veritas_os/pull/2693) | `c34f5f6e4b0158bd7fd48a18411792ed740211a3` | `fcdf8afcf3b691487af4f5748aaffb79cfaf3448` | [154933846110](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50234404186/job/154933846110) | F |
| [#2694](https://github.com/veritasfuji-japan/veritas_os/pull/2694) | `ccbe1e11403f0fc3c078f296c78e9dc7eb05cb80` | `3fcb61ad44b884269d1cc7884d5e8359e643ad61` | [154969288541](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50245708202/job/154969288541) | F |
| [#2695](https://github.com/veritasfuji-japan/veritas_os/pull/2695) | `dab3fe95b246380785c1b93b2ede7b9b86621496` | `c158c148d49c04a769c191c15edbf80901ff3bd7` | [155016578103](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50259811446/job/155016578103) | F |
| [#2696](https://github.com/veritasfuji-japan/veritas_os/pull/2696) | `657675bf9cf4efafc7d115f5533fb00c3a251dc0` | `5282cee7e0e433b205729e2e945696934c091380` | [155054412605](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50270671842/job/155054412605) | F |
| [#2697](https://github.com/veritasfuji-japan/veritas_os/pull/2697) | `1b31fcc6fcf6a67caf4c8bb15f8f2b7577a961b5` | `0f24b8a40582e161f760ffc26c220cf7c54548ff` | [155101191817](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50284549478/job/155101191817) | F |
| [#2698](https://github.com/veritasfuji-japan/veritas_os/pull/2698) | `f93f2bdbd56c5ac5e36560d0be7fcc2ad31e09e3` | `969be3b256038e2aaed0d715ce3bc11752df136b` | [155126918431](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50291381554/job/155126918431) | F |
| [#2699](https://github.com/veritasfuji-japan/veritas_os/pull/2699) | `7db2a1e0678d2840eca64de9ba5136e7e4100a8d` | `0d80af27f4dad9a00e92fef528a63551026b37a1` | [155272645522](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50334416553/job/155272645522) | F |
| [#2700](https://github.com/veritasfuji-japan/veritas_os/pull/2700) | `a11baaa4d29e951ff4665d45dae97951f4fa64c7` | `31611fac67394c6ac50eb63ebdb48c6a281582ee` | [155295849281](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50341433078/job/155295849281) | F |
| [#2701](https://github.com/veritasfuji-japan/veritas_os/pull/2701) | `290d2acd5f65d380765471086fd1373fe5f4f4d2` | `0785f6fb99abf18b997a9ea9a1db27b8847b319a` | [155324002508](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50349667931/job/155324002508) | F |
| [#2702](https://github.com/veritasfuji-japan/veritas_os/pull/2702) | `dc7852a3f6b549f214f70a08363489a224848c7d` | `15f9c2b8a7c087d754fb3cb4e3bf5b83e78a0f1f` | [155396826981](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50370285632/job/155396826981) | F |
| [#2703](https://github.com/veritasfuji-japan/veritas_os/pull/2703) | `8d4587660d27049aac4f038fed182b349aa30d08` | `42f52ec10ee0be9f731541cdac0246a61d205284` | [155556798748](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50416677447/job/155556798748) | F |
| [#2704](https://github.com/veritasfuji-japan/veritas_os/pull/2704) | `c6b6c47f2de0832bdaa8981380fc936ee41f4fe9` | `041843eac2a8f057795173601ccae35c92c05552` | [155578443308](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50423028405/job/155578443308) | F |
| [#2705](https://github.com/veritasfuji-japan/veritas_os/pull/2705) | `4edcb6865b51eff0d5268d34d262b150182ef0b8` | `f58eeb2fb50653a90d7736b28b883221b0bab9a2` | [155617694173](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50434695918/job/155617694173) | F |
| [#2706](https://github.com/veritasfuji-japan/veritas_os/pull/2706) | `aca9736d45f5c1c7005f53243c1320665fa0ef7d` | `b255957fac64765e86c77081aa08cab4b8f6392f` | [155661013489](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50448470576/job/155661013489) | F |
| [#2707](https://github.com/veritasfuji-japan/veritas_os/pull/2707) | `287b841ac95527f2d98a00d41182ee88dd29cebd` | `cee2b0a5523cb653e6b7415e3a0c5a807e61e42e` | [155680903241](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50454642117/job/155680903241) | F |
| [#2708](https://github.com/veritasfuji-japan/veritas_os/pull/2708) | `c844fb5212ed7ac69969f0cd29dbc83d8b8af6bf` | `a27b8998e4e14b06c6dc1ea07bbcc8120a83f902` | [155715535072](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50465665836/job/155715535072) | F |
| [#2709](https://github.com/veritasfuji-japan/veritas_os/pull/2709) | `5500ec286ecbc3583c3e1d73d2f9fc7eb464ddca` | `34b7598cacc993355225b67d378edbe65fa05e68` | [155767655370](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50482547408/job/155767655370) | F |
| [#2710](https://github.com/veritasfuji-japan/veritas_os/pull/2710) | `2aa04bf454c753e824ccfa5e5ffc0704659c9847` | `5d42d70e35d57ad528145e41fee0287327951f64` | [155997045161](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50556382996/job/155997045161) | F |
| [#2711](https://github.com/veritasfuji-japan/veritas_os/pull/2711) | `542188493d0316d9fe50186e9fe25637ef429895` | `bc180072c22203b93b83091eadd9d5fd2d5a7e40` | [156126568986](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50597918026/job/156126568986) | F |
| [#2712](https://github.com/veritasfuji-japan/veritas_os/pull/2712) | `24b00a0b18e2cabc1d6639a2725d618cde4e5cbe` | `b3b1d23e7d8fa84c4a2d56f09660653f9d291c7c` | [156201171690](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50621834477/job/156201171690) | F |
| [#2713](https://github.com/veritasfuji-japan/veritas_os/pull/2713) | `72e11515ae57309874a4aba80bd7de683d5227c2` | `f4a24ea9ff7769c91f49d60e070d71fc54c129d4` | [156216216768](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50626544039/job/156216216768) | F |
| [#2714](https://github.com/veritasfuji-japan/veritas_os/pull/2714) | `673e0fb103ae24e5beb2fac95b0076aa20029097` | `c15d40f90ac99afa5770e162b6f2bf93ec1feb34` | [156232649663](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50631420706/job/156232649663) | F |
| [#2715](https://github.com/veritasfuji-japan/veritas_os/pull/2715) | `5782c82d4dc0a93c78ac025b62c6bd0e308dae54` | `690b8f7acccabee28b4e3548219c8a51824cb34b` | [156266096788](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50642221746/job/156266096788) | S |
| [#2716](https://github.com/veritasfuji-japan/veritas_os/pull/2716) | `e9688f416be41f2caaed2a7c3d401bfa9f72a9cc` | `692a451666d6e345e2d88f979550b22b3b3ac187` | [156255145541](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50639064367/job/156255145541) | F |
| [#2717](https://github.com/veritasfuji-japan/veritas_os/pull/2717) | `e280e6f4e45f00588a765f6fe7c1c75778e471b4` | `d94fb823ca322950aa5c75af176f392758d4e0e9` | [156282689000](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50647722902/job/156282689000) | S |
| [#2718](https://github.com/veritasfuji-japan/veritas_os/pull/2718) | `3bd19803c34bad1ec44e8523bcf228bae4221278` | `1fe8d7ccda896df02390c1c67dc7478d4cf76466` | [156304680881](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50654840247/job/156304680881) | S |
| [#2719](https://github.com/veritasfuji-japan/veritas_os/pull/2719) | `83537c79a830f6f8765441d95b0b312f94595f46` | `38a2c946ccb33909cb51d135b76814dd4c35306d` | [156319194278](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50659529739/job/156319194278) | S |
| [#2720](https://github.com/veritasfuji-japan/veritas_os/pull/2720) | `b21f3e045f505466f793d480e87c966bba471580` | `2b801a07d8c76b4bcd29d099b74c71cc03035305` | [156340792240](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50665920764/job/156340792240) | S |
| [#2721](https://github.com/veritasfuji-japan/veritas_os/pull/2721) | `c528eeef48f316457ac3bd71f07b3ff50467ce4b` | `3ffd2cf6f647e23db7ededf0ec0424dd418d42a7` | [156435462209](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50696394527/job/156435462209) | S |
| [#2722](https://github.com/veritasfuji-japan/veritas_os/pull/2722) | `36b0f3b99906687bd5c2f1ae1bcdcae8c12fe9a7` | `f3cdd6d834fd59d5933d2eb22611d2e615e3f73a` | [156514481125](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50721129383/job/156514481125) | S |
| [#2723](https://github.com/veritasfuji-japan/veritas_os/pull/2723) | `d549c0b25f6e5f48c76de4949e42e0c515e7900d` | `6e68ee1ad87c6c2c42240279330071617d4e0e88` | [156491423988](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50713974494/job/156491423988) | F |

#2683 subsequently updated to `c3e004375900337de929f1fb2215f4ebbf6584cd`;
still draft, 94 success / one failed historical check
([job 156575926600](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50740926028/job/156575926600)).
This does not alter the retrospective counts.

## Observed boundaries and unresolved conditions

- #2679 separately failed candidate retrieval of 5B ID 10536845406
  ([job 154162693870](https://github.com/veritasfuji-japan/veritas_os/actions/runs/50011709908/job/154162693870));
  404 after recorded retention deadline, consistent with expiry, not proof of deletion.
- #2679 records original 5A unavailable and private preservation of original
  5B–D. Seven-archive integrity was previously recorded; fresh readback not
  performed in this review. Reproduction never equals original recovery.
- All 35 F PR changed-file lists were examined: four primarily CAGE
  (#2679, #2680, #2716, #2723), one CPU runtime (#2682), 30 TrustLog
  (#2685–#2714, including shared E2E CI change #2710).
  Selected related diffs of six PRs examined, not exhaustive source review.
- The comparison between #2679 merge and reference main found identical
  Git blobs and returned contents for five verifier/observer modules and
  three records (transition, candidate and custody observation).
  Direct imports inspected; no direct TrustLog implementation import found
  in those modules. This does not prove transitive or runtime isolation.
- Full check pagination for heads with more than 100 checks, merge-time
  chronology and formal exception authorization still require reconciliation.
  The failure occurred before merge for #2679, #2680, #2682 and #2685–#2694
  based on observed check timestamps; remaining F rows require explicit
  timestamp reconciliation. No inference of a protection bypass from a
  failed optional check alone.
- Observed required checks on main: test (py3.11), test (py3.12);
  non-admin enforcement. No protection change authorized by this ledger.

## Disposition and closure requirements

Retain historical failure records. Do not rerun until green as a substitute
for missing original evidence. No blanket revert or blanket exception.
Reconcile each F record with actual merge-time results, approval scope,
approver and evidence; retain UNKNOWN where no verified record exists.
Assess applicable change impact, including indirect dependencies and
shared workflow/environment controls; correct individual defects if found.
Restore seven exact private archives and verify with the frozen verifier;
ask CAGE whether original 5A can be recovered. Separately review #2683
and any successor trust/approval implementation. Adoption must never
retroactively satisfy historical retrieval or confer execution authority.

Product development resumption requires a separately reviewed impact
policy and applicable required checks; it is distinct from bilateral
CAGE successor adoption. Hold #2724/#2725 and keep #2683 draft pending
review; these are recommendations, not enforced branch restrictions.

GEAI-001 OPEN; CAGE successor BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL.
No measurement admission, joint execution, execution authority, production
readiness or endorsement. No independent attestation. This record itself
is not an approval, signature, recovery receipt or evidence of closure.

## Reconciliation supplement — 2026-12-22 JST

**DRAFT / observational record only.** This supplement preserves the earlier
snapshot and supersedes its unresolved readback, check pagination and chronology
items only. It does not close GEAI-001, establish merge authority, or certify a
historical exception.

### Exact reference and chronology readback

The 44 merged PR head/merge pairs and all 45 historical check IDs, run links
and conclusions matched the source-bound inventory. #2683 remains open;
its old head/check pair was retrieved and its updated head is recorded above.
The check-run API was queried per recorded head with per_page=100 and page 2
where required. Counts matched total_count for every head, including #2689,
#2698 and #2700–#2704. These are returned check-run snapshots, not a complete
archive of every attempt, status transition, or merge-time protection setting.
For all 35 F rows the recorded check completion preceded merged_at by
1304–34240 seconds. Nine S rows remain skipped;
no historical pass is inferred. Among the returned checks, the only additional
failure beyond the listed historical checks was #2679's already-recorded
candidate-live-source-archives job. The open O row uses its historical head.

All timestamps below are UTC. Review counts describe submitted reviews, not
exception approvals. See each source-bound PR and job link in the earlier table.

| PR | Historical status | Check completed_at | PR merged_at | Checks read/total | Review submissions |
| --- | --- | --- | --- | --- | --- |
| #2679 | F | 2026-12-17T08:40:47Z | 2026-12-17T09:52:54Z | 100/100 | 0 |
| #2680 | F | 2026-12-16T12:40:26Z | 2026-12-16T13:51:05Z | 95/95 | 0 |
| #2681 | S | 2026-12-17T00:48:47Z | 2026-12-17T03:22:04Z | 96/96 | 1 COMMENTED |
| #2682 | F | 2026-12-17T10:00:14Z | 2026-12-17T10:55:14Z | 97/97 | 0 |
| #2683 | O | 2026-12-19T07:43:17Z | Not merged | 95/95 | 0 |
| #2684 | S | 2026-12-17T11:15:06Z | 2026-12-17T13:35:17Z | 97/97 | 0 |
| #2685 | F | 2026-12-17T13:47:05Z | 2026-12-17T14:40:03Z | 97/97 | 0 |
| #2686 | F | 2026-12-17T14:46:59Z | 2026-12-17T15:22:16Z | 97/97 | 0 |
| #2687 | F | 2026-12-17T15:29:31Z | 2026-12-18T01:00:11Z | 97/97 | 0 |
| #2688 | F | 2026-12-18T01:08:50Z | 2026-12-18T01:38:34Z | 98/98 | 0 |
| #2689 | F | 2026-12-18T01:53:26Z | 2026-12-18T02:22:12Z | 101/101 | 0 |
| #2690 | F | 2026-12-18T02:34:22Z | 2026-12-18T03:26:33Z | 97/97 | 0 |
| #2691 | F | 2026-12-18T03:37:55Z | 2026-12-18T04:31:18Z | 97/97 | 0 |
| #2692 | F | 2026-12-18T05:18:14Z | 2026-12-18T05:39:58Z | 97/97 | 0 |
| #2693 | F | 2026-12-18T05:48:45Z | 2026-12-18T07:05:56Z | 97/97 | 0 |
| #2694 | F | 2026-12-18T07:11:52Z | 2026-12-18T08:42:53Z | 97/97 | 0 |
| #2695 | F | 2026-12-18T08:50:11Z | 2026-12-18T09:51:04Z | 97/97 | 0 |
| #2696 | F | 2026-12-18T09:59:52Z | 2026-12-18T11:16:50Z | 98/98 | 0 |
| #2697 | F | 2026-12-18T11:24:54Z | 2026-12-18T11:58:43Z | 97/97 | 0 |
| #2698 | F | 2026-12-18T12:13:11Z | 2026-12-18T16:05:13Z | 102/102 | 0 |
| #2699 | F | 2026-12-18T16:13:38Z | 2026-12-18T16:41:45Z | 97/97 | 0 |
| #2700 | F | 2026-12-18T16:49:35Z | 2026-12-18T17:24:16Z | 104/104 | 0 |
| #2701 | F | 2026-12-18T17:33:30Z | 2026-12-18T18:20:30Z | 106/106 | 0 |
| #2702 | F | 2026-12-18T19:24:01Z | 2026-12-18T19:59:07Z | 109/109 | 0 |
| #2703 | F | 2026-12-19T00:17:56Z | 2026-12-19T01:04:21Z | 106/106 | 1 COMMENTED |
| #2704 | F | 2026-12-19T01:11:08Z | 2026-12-19T02:54:26Z | 111/111 | 0 |
| #2705 | F | 2026-12-19T03:02:43Z | 2026-12-19T04:00:42Z | 97/97 | 0 |
| #2706 | F | 2026-12-19T05:23:17Z | 2026-12-19T05:49:35Z | 97/97 | 0 |
| #2707 | F | 2026-12-19T06:33:01Z | 2026-12-19T07:15:33Z | 97/97 | 0 |
| #2708 | F | 2026-12-19T08:33:37Z | 2026-12-19T09:08:00Z | 97/97 | 0 |
| #2709 | F | 2026-12-19T11:37:32Z | 2026-12-19T12:34:26Z | 97/97 | 2 COMMENTED |
| #2710 | F | 2026-12-19T23:58:27Z | 2026-12-20T07:20:00Z | 97/97 | 0 |
| #2711 | F | 2026-12-20T07:47:30Z | 2026-12-20T08:33:57Z | 97/97 | 0 |
| #2712 | F | 2026-12-20T11:56:59Z | 2026-12-20T12:37:46Z | 97/97 | 0 |
| #2713 | F | 2026-12-20T12:49:06Z | 2026-12-20T13:18:22Z | 97/97 | 0 |
| #2714 | F | 2026-12-20T13:35:49Z | 2026-12-20T14:03:18Z | 97/97 | 0 |
| #2715 | S | 2026-12-20T15:16:37Z | 2026-12-20T16:01:27Z | 95/95 | 0 |
| #2716 | F | 2026-12-20T14:45:25Z | 2026-12-20T15:12:17Z | 96/96 | 0 |
| #2717 | S | 2026-12-20T16:05:41Z | 2026-12-20T17:06:08Z | 98/98 | 0 |
| #2718 | S | 2026-12-20T17:11:13Z | 2026-12-20T17:52:42Z | 98/98 | 0 |
| #2719 | S | 2026-12-20T17:54:41Z | 2026-12-20T18:51:30Z | 98/98 | 0 |
| #2720 | S | 2026-12-20T18:59:09Z | 2026-12-20T23:42:37Z | 98/98 | 0 |
| #2721 | S | 2026-12-20T23:45:22Z | 2026-12-21T00:17:22Z | 98/98 | 0 |
| #2722 | S | 2026-12-21T03:29:05Z | 2026-12-21T04:04:59Z | 96/96 | 0 |
| #2723 | F | 2026-12-21T02:27:20Z | 2026-12-21T03:25:20Z | 96/96 | 0 |

### Recorded review/exception boundary

The repository issue listing reported zero conversation comments for every
one of these 45 PRs. All 45 PR review collections were read: 42 empty,
four COMMENTED submissions across three PRs, zero APPROVED submissions.
The four inline comments were CodeQL diagnostics, not exception approvals:
#2681 review 6376726652 / comment 4950325888 (alert 451);
#2703 review 6417335629 / comment 4982674696 (alert 452);
#2709 reviews 6422704295 and 6422837096 / comments 4987151599 and 4987262366
(alerts 453 and 454). Their presence does not establish approval or resolution.
The 45 current PR bodies were retrieved and screened for exception/waiver,
historical failure and approval language. No authenticated, exact-candidate
historical-failure exception record was established. This is bounded to the
retrieved GitHub records; private/out-of-band decisions, deleted records,
body edit history, admin audit logs, and historical effective branch rules
were not verified. All F exception authorization remains UNKNOWN, not proven
unauthorized. A merge with a failed check alone does not prove bypass of a
required check. No retrospective approval is manufactured here.

### Private evidence readback

Seven exact private archive copies were retrieved and re-read against the
fixed reference main's transition, candidate and custody observation records.
All seven byte counts, SHA-256 values and ZIP CRC checks matched. Five internal
runtime-report SHA-256 values and both supporting source.commit values matched.
The pinned validation merge is 2dbfd3600273dcbfa9c08f993805a547e01696bb.
No new live runtime replay, independent storage attestation, current GitHub
availability or second-store readback is claimed. Original 5A remains missing;
reproduction remains separately identified. No private storage paths, IDs,
raw ZIPs or private receipts are committed. This does not constitute dual
approval or adoption of a successor baseline.

### Remaining work and disposition

Per-PR semantic/indirect change-impact assessment remains incomplete.
Current/historical effective protection and exception authority remain unknown.
Separate #2683 trust enrollment and bilateral successor approval; #2727
recovery/admission design and independently enforced rehearsal remain pending.
#2728–#2730 BRI investigation is parked without approval or merge; #2730's
new PostgreSQL probe was not run on its stacked base, and its E2E check failed.
Do not treat a partial repair as green or expand this incident into an
unbounded product-development program. No new PR or protection change is
requested by this supplement. GEAI-001 OPEN; CAGE successor BLOCKED;
Measurement Admission and Joint Execution NO-GO.

## Bounded change-impact supplement — 2026-12-22 JST

**DRAFT / static scope assessment, not merge acceptance.** Reference main
`f3cdd6d834fd59d5933d2eb22611d2e615e3f73a`; prior ledger head `efd22e93de00b65ccf21597f6c22c033b4790c6e`.
All 35 F PR patches were retrieved across the available changed-file pages;
no returned file patch was absent. The review inspected file identities,
change hunks, affected modules/workflows, and selected existing shared code
diffs. This is not exhaustive semantic review of every changed line, complete
runtime reachability analysis, or proof of isolation from all indirect effects.

D = direct CAGE evidence/verifier/routing or associated CI change (4 PRs).
I = other product, TrustLog, shared governance, infrastructure or rehearsal
change (31 PRs); no direct historical-input/verifier change identified in the
returned diff, not an independent exemption or a conclusion of no impact.
Formal exception authorization remains UNKNOWN for all F rows.

| PR | Changed files | Impact scope | Observed changed boundary |
| --- | ---: | --- | --- |
| #2679 | 20 | D | Custody records, five offline verifiers/observer, new workflows; additive legacy custody test; shared Redis CI change |
| #2680 | 5 | D | Historical router, scope workflow, legacy trigger changes; routing is candidate-controlled |
| #2682 | 11 | I | Separate CPU image/dependency profile, runtime entrypoint, inspection scripts and CI |
| #2685 | 5 | I | Existing witness verifier error-count optimization; scaling tests/benchmark |
| #2686 | 5 | I | Pinned ledger linkage and isolated benchmark/CI |
| #2687 | 4 | I | Freshness-bound snapshot verification |
| #2688 | 5 | I | Observed source linkage and current-head checks |
| #2689 | 7 | I | Composed verification; existing witness and linkage refactor |
| #2690 | 4 | I | Pinned HTTPS head observer |
| #2691 | 4 | I | Durable SQLite head history |
| #2692 | 4 | I | Signed clock observation |
| #2693 | 4 | I | Operational snapshot verification |
| #2694 | 4 | I | Loopback custody HTTPS service |
| #2695 | 4 | I | Trust epoch pins |
| #2696 | 5 | I | Durable epoch store and epoch verification refactor |
| #2697 | 4 | I | Independent pin adoption |
| #2698 | 5 | I | Operational epoch observation and integration |
| #2699 | 4 | I | Signed epoch status |
| #2700 | 6 | I | Authenticated epoch observation, custody service and operational checks |
| #2701 | 5 | I | Shared external clock challenge lifecycle and signed clock observation |
| #2702 | 7 | I | Custody mTLS access, observer, operational verification |
| #2703 | 5 | I | Custody transport deadline and service |
| #2704 | 4 | I | Verifier transport deadline |
| #2705 | 3 | I | Cross-process rehearsal tests/workflow; no production module changed |
| #2706 | 4 | I | Cross-host preflight reference script and workflow |
| #2707 | 4 | I | Cross-host local measurement and dedicated workflow |
| #2708 | 4 | I | Rehearsal provider transport and dedicated workflow |
| #2709 | 4 | I | Rehearsal provider service and dedicated workflow |
| #2710 | 8 | I | Measured TLS identity; shared Decision-to-Effect E2E listener/health preflight change |
| #2711 | 4 | I | Measured role inputs and dedicated workflow |
| #2712 | 4 | I | Measured public configuration and dedicated workflow |
| #2713 | 3 | I | Integrated rehearsal tests/workflow; no production module changed |
| #2714 | 4 | I | Provider identity separation rehearsal and dedicated workflow |
| #2716 | 2 | D | Exact RCEC architecture-document path added to scope allowlist |
| #2723 | 2 | D | Exact RCEC inventory script/manifest paths added to scope allowlist |

### Fixed historical and successor inputs

Read back original anchor 9b03feb46010220db5c7cbd2714ee83a332ab4e7
and reference main directly. Returned content and Git blob identity matched
for the following three historical inputs:

- artifacts/cage/phase5e-review-manifest.json: f6e63a3d0ac48f2b054ba60e49240f2abb071ed5
- docs/en/validation/veritas-cage-phase5e-review-packet.md: 0227144197d1f6db438ad00598522d6095b043f4
- tests/governance/test_cage_phase5e_review_packet.py: 164f0fb6aacd4d6dc79d5fd1e6f6d938f89709ff

The legacy workflow changed from d0f9d428c6773034253db6f00db62b1de3f1a701
to de89ec3e14a6525b3059a1b6525b48d093cbc713. Exact returned content matched
an independently applied two-part transformation: replace push/PR triggers
with workflow_dispatch/workflow_call/weekly schedule; add the original-custody
test to the legacy pytest command. No other content difference observed.
The metadata query still checks the frozen artifact IDs/name/digest and
workflow identity; historical HTTP 404 remains a failure, not a pass.
The scope workflow 4611b75fa46ce768cf0834d421fcd1077c90e2a1 and router
9302973d457e8202a596892149a1c1c62c3429fa remain candidate-controlled.
#2716/#2723 add only three exact allowlist paths in the router and tests;
path classification is not independent content/semantic adjudication.

Compare #2679 merge 36ead540118a92ac6705fa557474fd5d5b54c4cb to reference
main: ahead 133, behind 0, 143 returned net changed paths. The only CAGE-named
paths in that comparison are the scope router and scope test. No net changes
listed to common Python package initializers, root dependency/test config,
or CAGE workflow files; the separate CPU requirements file is new.
Net comparison is not proof that no transient change occurred in history.
Direct retrieval at both commits independently matched returned contents and
Git blob identities for all eight previously listed successor files:

| File | Git blob at both revisions |
| --- | --- |
| scripts/governance/verify_cage_baseline_transition.py | ec7a2ad4713f2f3b556d36f34ed4166cc0ad2912 |
| scripts/governance/verify_cage_phase5_custody_audit.py | 43352d5ed7a2deaf94485a49393cbae20d341535 |
| scripts/governance/verify_cage_phase5_original_custody.py | 11141bd45a170531985585f237eee0439149e3f9 |
| scripts/governance/verify_cage_phase5_rebaseline.py | a42f017143c85cd3cdcb299aa2c32b5f8977d4a2 |
| scripts/governance/observe_cage_phase5_live_availability.py | ba05b93575b8d5a12b4a57ddbe3f6645326d64b7 |
| artifacts/cage/phase5e-baseline-transition-v1.json | 2f209a4de0f33581aaa1cba7c16eef280bec14ea |
| artifacts/cage/phase5e-rebaseline-candidate-v1.json | 4e4851a65abcb43e02531579a411a1cab16c9cb2 |
| artifacts/cage/phase5-custody-observation-2026-12-16.json | 94d5d4a6e6817aa016fe743352d2029f6fc4b2e0 |

### Indirect boundaries and residuals

The five inspected verifier/observer modules import standard-library modules
and each other (custody audit -> transition -> rebaseline -> original custody;
live observer -> transition). No direct import of changed TrustLog, external
clock, CPU runtime or rehearsal code was observed. Historical and scope CI
install pytest 9.0.3 rather than the product package; the separate historical
5A reproduction checks out a pinned historical VERITAS revision and CAGE SHA.
This is bounded static evidence, not an independently executed dependency
closure, runner integrity attestation, or full runtime compatibility result.
The scope router does not prove candidate-controlled imports, runner,
workflow producers or all other shared paths are trustworthy.
#2685 counts per-row witness verification errors by list length delta;
#2689 introduces shared linkage callbacks while the old entrypoint still
calls the original linkage resolver. #2701 changes the shared clock proof
registry, expiry and capacity behavior. #2710 changes the separate E2E
listener from wildcard to loopback with port and liveness preflight; the
historical CAGE metadata workflow is not modified by these four PRs.
These are real product/shared-control changes; their general correctness,
production assurance and cross-system execution effects are outside this
bounded CAGE historical-evidence review. No new defect disposition from
mere path membership. No automatic rollback, approval, exception or product
release is inferred.

### Recovery disposition

The observed static changes do not explain recovery of missing original 5A
or remove the need for independently approved successor adoption. Keep
historical retrieval failure distinct from private seven-archive custody.
Prioritize #2683 bilateral trust-root and exact-candidate approval design,
then #2727 independently enforced recovery admission rehearsal. The bounded
impact map is sufficient to identify these next review dependencies; it is
not sufficient to mark all 35 PRs fully semantically cleared. Retain those
remaining qualification requirements and UNKNOWN exception status. BRI
remains parked. GEAI-001 OPEN; CAGE baseline BLOCKED; no Measurement
Admission, Joint Execution, production readiness or endorsement.

## Prospective product-recovery status supplement — 2026-12-24 JST

**Observational supplement / GEAI-001 OPEN / no retrospective approval.**
Preserve the original 45-PR interval, tables, counts and December 22 observations
above. The following later events update the product-recovery disposition only;
they do not rewrite any historical check, exception status or evidence result.

### Observed product integration

Reference main: `7dbbecff7c137ef4c88636fc43def30d01f7d394`.
Four subsequent product-repair PRs are recorded separately from the original
45-PR interval. The table records returned GitHub merge objects and completed
post-merge push workflow snapshots, not new attestations of archived bytes.

| PR | Scope | Merge commit | Post-merge CI run | Push workflows (success/failure) |
| --- | --- | --- | --- | --- |
| [#2734](https://github.com/veritasfuji-japan/veritas_os/pull/2734) | Node dependencies and i18n | `2bb12bd9bb70c69b440a45b534d2ac0eb4a87837` | [51474661452](https://github.com/veritasfuji-japan/veritas_os/actions/runs/51474661452) | 34/4 |
| [#2732](https://github.com/veritasfuji-japan/veritas_os/pull/2732) | RCEC listener/health preflight | `348cd1854ec4419bfab1559fd5ed0b03c8fe30b1` | [51482029372](https://github.com/veritasfuji-japan/veritas_os/actions/runs/51482029372) | 35/4 |
| [#2731](https://github.com/veritasfuji-japan/veritas_os/pull/2731) | Python dependency security repair | `14a35e04608b1a0292937d775f9e9d4ad2e0e143` | [51492887713](https://github.com/veritasfuji-japan/veritas_os/actions/runs/51492887713) | 35/4 |
| [#2729](https://github.com/veritasfuji-japan/veritas_os/pull/2729) | Local-generation Bind UUID redaction repair | `7dbbecff7c137ef4c88636fc43def30d01f7d394` | [51514528134](https://github.com/veritasfuji-japan/veritas_os/actions/runs/51514528134) | 35/4 |

The maintainer's prospective Owner-Controlled Development Recovery v1.0
decision permits bounded ordinary-product repairs under existing required
checks and assurance boundaries; non-required failures require an individual
risk disposition. This description records the operating decision, not an
authenticated historical exception, signed admission policy, independent
approval or new enforcement mechanism. It does not authorize retroactive
approval, administrator bypass, broad CAGE exceptions or release publication.

At the reference main, the returned branch summary still lists
test (py3.11) and test (py3.12) as required checks (app ID 15368).
Both succeeded in CI run 51514528134. Its dependency-audit failed on Pillow
13.0.0 (GHSA-rr9w-vmjp-9cg9), as did the full/optional Python audit in
Security Gates run 51514528132. CPU run 51514528165 completed 117 tests
successfully before a dependency audit reported one vulnerability; the
package was not identified in the inspected CPU log. Historical CAGE run
51514528108 passed 12 tests and then failed artifact metadata lookup with
HTTP 404. RCEC run 51514528064 succeeded (54 + 47 + 1 tests and the existing
effect/reconciliation assertions). These are bounded observations, not proof
of unrestricted product safety. The four failed workflow names remain
visible. No historical failure is converted to PASS.

The GHCR publication workflow was observed as disabled_manually. Keep the
release decision separate; this document does not authorize re-enabling it.
No new external publication, production readiness or complete dependency
closure is established.

### Updated disposition without closing the incident

- #2729 is merged after a bounded RED/GREEN repair of locally generated Bind
  identifiers; reconstructed and externally supplied identifier provenance
  and physical WORM guarantees remain outside that repair. Do not treat the
  entire earlier BRI investigation as closed.
- #2727 was closed without merge at
  `27d576a6a1aa9381f32c740089c6f4c383df0184`; the proposed independent
  admission design remains a reference, not a deployed gate.
- #2683 remains open and Draft; successor adoption remains
  BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL. No trust enrollment or activation.
- #2724 and #2725 remain open and Draft, subject to separate review. No
  historical-routing exemption or scope-policy promotion is granted here.
- #2733 was closed without merge; the Dependabot comment states that the
  dependencies are no longer updatable and the PR is no longer needed.

The original 35 F exception authorizations remain UNKNOWN. The nine S rows
remain skipped. The earlier private-archive readback is retained as a dated
observation; no fresh archive readback is claimed by this supplement.
Original 5A recovery, complete per-PR semantic/indirect impact assessment,
historical effective protection and authenticated exception reconciliation
remain unresolved. GEAI-001 remains OPEN. CAGE successor adoption, Measurement
Admission and Joint Execution remain blocked/no-go. No release authorization,
execution authority, independent attestation or historical waiver is created
by this document or by its possible integration into main.

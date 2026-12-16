# CAGE historical evidence gate isolation — proposed

Date: 2026-12-16. Base: `9b03feb46010220db5c7cbd2714ee83a332ab4e7`.
This proposal separates the historical Phase 5E artifact availability audit
from current product CI. It does not adopt a replacement baseline.

## Existing blocker

The frozen Phase 5E manifest requires historical artifact 10478654845,
which returned HTTP 404. The previous workflow runs on every PR and main
push, even if the change cannot alter the historical packet. The historical
failure remains real; an unrelated product test cannot repair it.

PR #2678 (health endpoint hardening) and PR #2679 (CAGE custody and transition)
remain separate. The former is product-scoped; the latter is audit-scoped.
The #2679 proposed mixed evidence baseline remains unapproved.

## Routing policy

- The original live audit job, token scope, artifact API checks, test,
  manifest, source selection and packet generation remain byte-for-byte
  unchanged. Only invocation triggers are changed: reusable workflow,
  manual dispatch and weekly scheduled audit (Monday 03:17 UTC).
- The new always-on PR/main-push scope workflow uses a complete local Git
  diff with full history, not GitHub's truncated paths-filter/file list.
  Both sides of renames are evaluated. PR source and synthetic merge parents
  must match the event. No missing history, unknown path or empty diff earns
  an exemption.
- A conservative product-path allowlist excludes CAGE-named files and
  unknown paths. The current 22 paths in #2678 are covered. Product paths
  are not asserted to be independent of all CAGE runtime behavior: the
  current Phase 5A–5D runtime workflows and product CI remain unchanged.
  The classification is solely for the frozen historical Phase 5E packet.
- Any CAGE or unknown path invokes the real historical live audit through
  a separately named reusable workflow caller. No continue-on-error or
  replacement artifact is used. Frozen manifest, review document, original
  manifest tests and workflow body are compared against the pinned anchor.
  The only permitted additive historical job change is the exact #2679
  additional custody-test invocation, which retains the original test.
- For product-only changes the scope report explicitly records
  `legacy_live_gate_satisfied: null`, `phase5e_review_ready: false`,
  and `execution_authority: false`. A passing scope check is not a live
  audit pass. The audit is not invoked by this router on product-only PRs.
  Scheduled/manual audit results remain separately visible.

## Branch protection and adoption prerequisites

The effective main branch protection and repository/organization rulesets
must be inspected by a repository administrator before merging this change.
The available repository connector confirms admin permission but does not
expose the effective required checks; admin permission is not evidence of
the current protection policy. No protection setting is changed here.

If the old exact check context is required globally, the trigger separation
may leave that check absent/pending on product-only PRs. Do not bypass
it, mark it successful artificially, remove it unilaterally, or treat a
skipped reusable job as approval. Establish a reviewed required-check policy
that distinguishes product scope from CAGE technical review, with the
scope-policy result required and independently protected. The actual
historical audit remains mandatory for CAGE packet readiness; the proposed
mixed baseline remains locked pending verified approval.

This isolation PR itself is audit-scoped and is expected to report the
existing historical 404. The routing change needs explicit maintainer
review; it is not an all-green historical verification.

After approved isolation merge, update #2678 and #2679 from main and
recheck actual source-bound scopes and all required CI. #2678 should route
product-only if its diff remains the same. #2679 should still run the
historical live audit. Do not merge based on this prediction alone.

Unknown or broader product work (including dependency/container changes)
is intentionally conservative and may require an explicit scope-policy
review. This proposal does not change a runtime security boundary, authorize
external effects, claim original recovery, grant review approval, or assert
production readiness. No new reviewer key, approval record, or evidence
replacement is introduced.

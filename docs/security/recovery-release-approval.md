# Explicit recovery-release approval (ETR-06E-4)

The reference verifier authenticates [signed recovery trust evidence](signed-recovery-trust-evidence.md)
against the independently expected recovery context. Only an authentic
`VERIFIED` observation of a non-revoked root is eligible for an approval
statement. The detached Ed25519 signature must verify with the independently
configured approver key. An approver key equal to the evidence or root rotation
key is rejected. Key ownership, custody and authorization of the approving
operator remain deployment responsibilities.

The canonical payload uses domain `veritas.recovery-release-approval/v1` and
the explicit decision `APPROVE_RECOVERY_RELEASE`. It binds the deployment, root,
challenge, exact evidence signature digest, evidence and approver key digests,
and the validity window. The verifying caller supplies trusted UTC seconds and
the independently pinned keys and context. The signed window is checked as
`issued_at <= now < expires_at`. Its duration is selected by the approving
operator's deployment policy.

Successful verification authenticates the approval statement. The reference
verifier performs no database mutation. The existing restore flag, execution
fence and effect ledger keep their current behavior. The separate Sandbox
restore reconciliation script retains its existing contract and is outside
this reference verifier's scope. To apply an approval, a later integration
must recheck live recovery and revocation state and define atomic single-use
consumption. This verifier alone supplies neither single-use enforcement nor a
freshness guarantee for the underlying observation. It does not authorize a
dispatch or retry.

The PostgreSQL Evidence Gate preserves the 85 existing cases and adds 16 named
cases for approval authenticity, independent keys, scope and window checks,
ineligible observations, and preservation of pending recovery and effect
ledger state after verification.

export interface HealthResponse {
  ok: boolean;
  status: "ok" | "degraded" | "unavailable";
}

export interface ApiError {
  code: string;
  message: string;
}

/**
 * Runtime check for `/health` response payloads.
 */
export function isHealthResponse(value: unknown): value is HealthResponse {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const response = value as Record<string, unknown>;

  return (
    Object.keys(response).length === 2 &&
    typeof response.ok === "boolean" &&
    (response.status === "ok" ||
      response.status === "degraded" ||
      response.status === "unavailable") &&
    response.ok === (response.status === "ok")
  );
}

export {
  isChatRequest,
  isCritiqueItem,
  isDebateView,
  isDecideRequest,
  isDecideResponse,
  isDecisionAlternative,
  isEvidenceItem,
  isEvoTips,
  isFujiDecision,
  isGateOut,
  isMemoryEraseRequest,
  isMemoryGetRequest,
  isMemoryPutRequest,
  isMemorySearchRequest,
  isPersonaState,
  isRequestLogResponse,
  isStageMetrics,
  isTrustFeedbackRequest,
  isTrustLog,
  isTrustLogItem,
  isTrustLogsResponse,
  isValuesOut,
} from "./decision";

export type {
  ChatRequest,
  ComplianceConfigBody,
  ComplianceConfigResponse,
  Context,
  CritiqueItem,
  CritiqueSeverity,
  DebateView,
  DecideRequest,
  DecideResponse,
  DecideResponseMeta,
  DecisionAlternative,
  DecisionStatus,
  DeploymentReadinessResponse,
  EvidenceItem,
  EvoTips,
  FujiDecision,
  GateOut,
  GovernancePolicyHistoryResponse,
  MemoryEraseRequest,
  MemoryGetRequest,
  MemoryGetResponse,
  MemoryKind,
  MemoryPutRequest,
  MemoryPutResponse,
  MemorySearchRequest,
  Option,
  PersonaState,
  PolicyHistoryEntry,
  ReplayResponse,
  RequestLogResponse,
  ResponseStyle,
  RetentionClass,
  StageHealth,
  StageMetrics,
  SystemHaltRequest,
  SystemHaltResponse,
  SystemHaltStatusResponse,
  SystemResumeRequest,
  SystemResumeResponse,
  TimeHorizon,
  TrustFeedbackRequest,
  TrustFeedbackResponse,
  TrustLog,
  TrustLogItem,
  TrustLogsResponse,
  TrustVerifyResponse,
  ValuesOut,
  VerificationResult,
  ContinuationClaimStatus,
  ContinuationRevalidationStatus,
  ContinuationStateSummary,
  ContinuationReceiptSummary,
  ContinuationOutput,
} from "./decision";

export type {
  AuditLevel,
  AutoStop,
  FujiRules,
  BindAdjudicationPolicyConfig,
  DriftScoringConfig,
  GovernancePolicy,
  GovernancePolicyResponse,
  LogRetention,
  PsidConfig,
  RevocationConfig,
  RiskThresholds,
  ShadowValidationConfig,
  WatConfig,
} from "./governance";

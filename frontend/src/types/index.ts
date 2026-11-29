export interface Identity {
  username: string;
  token: string;
  role: "agent" | "ops";
  display_name: string;
}

export interface EligibilitySnapshot {
  eligible: boolean;
  reasons: string[];
}

/** Referral as shown in an agent's queue: contact details arrive only after claiming. */
export interface OfferReferral {
  id: number;
  external_id: string;
  customer_name: string;
  state: string;
  postal_code: string;
  estimated_price: number;
  intent_level: "browsing" | "warm" | "hot";
  status: string;
  created_at: string;
}

export interface Offer {
  id: number;
  referral: OfferReferral;
  score: number;
  score_explanation: Record<string, number>;
  eligibility_snapshot: EligibilitySnapshot;
  status: string;
  offered_at: string;
  expires_at: string;
  responded_at: string | null;
}

export interface ClaimResponse {
  status: "claimed";
  claim_id: number;
  referral_id: number;
  notification_sent: boolean;
  warning?: string;
}

export interface OpsOfferSummary {
  id: number;
  agent: string;
  score: number;
  status: string;
  offered_at: string;
  expires_at: string;
}

export interface OpsEvent {
  id: number;
  event_type: string;
  actor: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface OpsReferral {
  id: number;
  external_id: string;
  customer_name: string;
  state: string;
  postal_code: string;
  estimated_price: number;
  intent_level: string;
  status: string;
  assigned_agent: { id: number; name: string; email: string } | null;
  age_minutes: number;
  offers: OpsOfferSummary[];
  /** Full timeline is fetched on demand from /api/ops/referrals/<id>/events/. */
  event_count: number;
  created_at: string;
}

export interface OpsReferralPage {
  count: number;
  limit: number;
  offset: number;
  next_offset: number | null;
  results: OpsReferral[];
}

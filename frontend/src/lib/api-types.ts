export interface Account {
  id: string;
  github_username: string | null;
  display_name: string | null;
  github_verified: boolean;
}

export interface Session {
  user_id: string;
  access_token: string;
  token_type: "bearer";
  expires_at: string;
}

export const preferenceLists = [
  "skills", "programming_languages", "frameworks", "interests", "learning_goals",
  "preferred_contribution_types", "required_languages", "required_labels",
  "required_repositories", "required_conditions", "excluded_technologies",
  "excluded_contribution_types", "excluded_labels", "excluded_languages",
  "excluded_repositories", "preferred_repositories", "additional_preferences",
] as const;

export type ListField = (typeof preferenceLists)[number];
export type PreferenceField = ListField | "experience_level" | "preferred_difficulty" | "min_stars";
export type PreferenceValue = string[] | string | number | null;
export type Preferences = Record<ListField, string[]> & {
  experience_level: string | null;
  preferred_difficulty: string | null;
  min_stars: number | null;
};
export type Profile = Preferences & { id: string; user_id: string; profile_version: number; created_at: string; updated_at: string };
export interface PreferenceUpdate {
  field: PreferenceField;
  operation: "ADD" | "REMOVE" | "REPLACE" | "CLEAR" | "NO_CHANGE";
  value?: PreferenceValue;
  scope?: "persistent" | "temporary";
}
export interface PreferenceChange {
  field_name: PreferenceField;
  operation: PreferenceUpdate["operation"];
  previous_value: PreferenceValue;
  new_value: PreferenceValue;
}

export interface Conversation {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  is_archived: boolean;
}

export type AvailabilityStatus =
  | "verified_open_unassigned" | "stored_open_unassigned" | "unverified"
  | "closed" | "assigned" | "locked" | "not_found_or_inaccessible"
  | "ineligible" | "verification_failed";

export interface Availability {
  status: AvailabilityStatus;
  checked_at: string | null;
  source: "github" | "cache" | "failed" | "stored";
}

export type RankingMethod = "personalized_llm" | "hybrid_retrieval";
export type Difficulty = "beginner" | "intermediate" | "advanced" | "unknown";

export interface Recommendation {
  recommendation_item_id: string | null;
  issue_id: number;
  number: number;
  title: string;
  url: string;
  repository: { id: number; full_name: string; language: string | null };
  labels: string[];
  overall_match_score: number | null;
  scores: Record<"skill_compatibility" | "interest_alignment" | "learning_value" |
    "difficulty_suitability" | "repository_health" | "issue_freshness", number> | null;
  explanation: {
    reasons: string[];
    evidence: { source: "title" | "body" | "label"; excerpt: string }[];
    uncertainties: string[];
  } | null;
  matching_skills: string[];
  potential_missing_skills: string[];
  learning_opportunities: string[];
  estimated_difficulty: Difficulty;
  availability: Availability;
  ranking_method: RankingMethod;
}

export interface RecommendationResponse {
  recommendation_run_id: string | null;
  request_id: string;
  recommendations: Recommendation[];
  ranking_method: RankingMethod;
  partial: boolean;
  limitations: string[];
  processing_ms: number;
}

export interface Message {
  id: number;
  role: "user" | "assistant";
  content: string;
  sequence_number: number;
  request_id: string;
  created_at: string;
  recommendation?: RecommendationResponse | null;
  candidates?: AgentCandidate[];
  warnings?: string[];
  clarification_question?: string | null;
}

export interface AgentCandidate {
  issue_id: number;
  title: string;
  url: string;
  repository: string;
  language: string | null;
  labels: string[];
  availability: "stored_open_unassigned" | "verified_open_unassigned";
  verified_at?: string | null;
}

export interface ChatResponse {
  status: "results" | "clarification" | "partial" | "no_results" | "error";
  message: string;
  request_id: string;
  conversation_id: string | null;
  clarification_question: string | null;
  partial: boolean;
  warnings: string[];
  candidates: AgentCandidate[];
  recommendation?: RecommendationResponse | null;
}

export const explicitFeedback = [
  ["helpful", "Helpful"], ["not_helpful", "Not helpful"], ["not_interested", "Not interested"],
  ["too_difficult", "Too difficult"], ["too_easy", "Too easy"],
  ["wrong_technology", "Wrong technology"], ["already_unavailable", "Already unavailable"],
] as const;

export type ExplicitFeedback = (typeof explicitFeedback)[number][0];
export type FeedbackType = ExplicitFeedback | "viewed" | "opened_on_github" | "bookmarked";
export interface Feedback {
  id: string;
  recommendation_item_id: string;
  feedback_type: FeedbackType;
  reason: string | null;
  comment: string | null;
  created_at: string;
  updated_at: string;
  issue_title?: string | null;
  issue_url?: string | null;
}
export interface FeedbackPage { items: Feedback[]; limit: number; offset: number; has_more: boolean }

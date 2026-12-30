export interface AgentSession {
  conversation_id: string;
}

export interface SlashTarget {
  kind: "skill" | "scene" | "subagent";
  asset_key: string;
  name: string;
}

export interface SlashCandidate extends SlashTarget {
  description: string;
}

export interface SubAgentSummary {
  agent_key: string;
  name: string;
  description: string;
}

export interface AvailableAgentView {
  agent_id: string;
  agent_key: string;
  name: string;
  description: string;
  is_default: boolean;
  subagents: SubAgentSummary[];
  show_scene: boolean;
  show_skill: boolean;
  show_subagent: boolean;
}

export interface AvailableAgentsResponse {
  default_agent_key: string;
  items: AvailableAgentView[];
}

export interface FeedbackOption {
  label: string;
  description: string;
}

export interface TurnFeedbackOptions {
  error_types: FeedbackOption[];
  max_error_types: number;
  max_error_type_length: number;
  max_correction_length: number;
}

export interface TurnFeedbackRecord {
  id: string;
  conversation_id: string;
  run_id: string;
  rating: "up" | "down";
  error_types: string[];
  correction_text: string;
  create_time: string;
}

export interface ChatCapabilities {
  support_vision: boolean;
  max_image_bytes: number;
  max_images_per_message: number;
  accepted_mime_types: string[];
}

export interface ChatAttachment {
  attachment_id: string;
  conversation_id: string;
  original_name: string;
  mime_type: string;
  size_bytes: number;
  preview_url?: string;
}

export type MessageKind =
  | "input"
  | "meta"
  | "system"
  | "assistant"
  | "tool_use"
  | "tool_result"
  | "ask"
  | "error"
  | "memory_compaction"
  | "image_analysis";

export interface ChatMessage {
  message_id: string;
  conversation_id: string;
  role: string;
  kind: MessageKind;
  content: string;
  payload: Record<string, unknown>;
  run_id: string;
  request_id: string;
  sequence?: number;
  created_at?: string;
  transient?: boolean;
}

export interface RunTimingSummary {
  duration_ms: number;
  prepare_ms: number;
  image_analysis_ms: number;
  compaction_ms: number;
  ttft_ms: number | null;
  llm_ms: number;
  llm_calls: number;
  tool_ms: number;
  tool_calls: number;
  wall_ms: number | null;
}

export interface RunTimingView {
  status: string;
  duration_ms: number | null;
  approximate?: boolean;
  started_at?: string | null;
  finished_at?: string | null;
  timing?: RunTimingSummary | null;
}

export interface MessagePage {
  conversation_id: string;
  messages: ChatMessage[];
  has_more: boolean;
  next_before_sequence: number | null;
  run_state: string | null;
  pending_ask: Record<string, unknown> | null;
  agent_key?: string;
  agent_name?: string;
  feedback_by_run?: Record<string, TurnFeedbackRecord>;
  run_timings?: Record<string, RunTimingView>;
  duration_ms?: number | null;
  approximate?: boolean;
  timing?: RunTimingSummary | null;
}

export interface ConversationState {
  conversation_id: string;
  run_state: string | null;
  run_id: string | null;
  pending_ask: Record<string, unknown> | null;
}

export interface AskOption {
  label: string;
  description: string;
  preview?: string | null;
}

export interface AskQuestion {
  question: string;
  header: string;
  options: AskOption[];
  multiSelect: boolean;
}

export interface PendingAsk {
  askId: string;
  toolCallId: string;
  questions: AskQuestion[];
  timeoutSeconds: number;
  expiresAt?: string;
}

export interface StreamEvent {
  id?: string;
  event: string;
  data: Record<string, unknown>;
}

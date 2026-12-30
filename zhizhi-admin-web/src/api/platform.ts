import { fetchJson } from "@/api/http";
import type { AdminScopeRef } from "@/types/admin";

// --- Variables ---

export interface VariableDefinition {
  key: string;
  name: string;
  description: string;
  category: "system" | "session" | "custom";
  example: string;
  generated?: boolean;
  quoted: boolean;
  prompt_allowed: boolean;
}

export interface CustomVariableRecord {
  key: string;
  name: string;
  description: string;
  value: unknown;
  version: number;
  update_time: string | null;
}

export interface VariableCatalogResponse {
  builtin: VariableDefinition[];
  custom: CustomVariableRecord[];
}

export function listVariables(): Promise<VariableCatalogResponse> {
  return fetchJson<VariableCatalogResponse>("/api/admin/variables");
}

export function createVariable(payload: {
  key: string;
  name: string;
  description: string;
  value: unknown;
  version?: number;
}): Promise<CustomVariableRecord> {
  return fetchJson<CustomVariableRecord>("/api/admin/variables", {
    method: "POST",
    body: { ...payload, version: payload.version ?? 0 },
  });
}

export function updateVariable(
  key: string,
  payload: {
    key: string;
    name: string;
    description: string;
    value: unknown;
    version: number;
  },
): Promise<CustomVariableRecord> {
  return fetchJson<CustomVariableRecord>(`/api/admin/variables/${encodeURIComponent(key)}`, {
    method: "PUT",
    body: payload,
  });
}

export function deleteVariable(key: string, version: number): Promise<{ deleted: boolean }> {
  return fetchJson<{ deleted: boolean }>(`/api/admin/variables/${encodeURIComponent(key)}`, {
    method: "DELETE",
    body: { version },
  });
}

// --- MCP Management ---

export type McpProfile = "generic" | "business_data";

export interface McpHeaderSpec {
  name: string;
  source: "static" | "variable";
  variable_key: string;
  has_value: boolean;
}

export interface McpHeaderInput {
  name: string;
  source: "static" | "variable";
  value?: string | null;
  variable_key?: string;
}

export interface McpServerRecord {
  id: string;
  name: string;
  endpoint_url: string;
  profile: McpProfile;
  host: string;
  verify_tls: boolean;
  timeout_seconds: number;
  refresh_interval_seconds: number;
  status: "active" | "inactive";
  headers: McpHeaderSpec[];
  variables: Record<string, unknown>;
  discovery_error: string;
  refreshed_at: string | null;
  version: number;
}

export interface McpToolRecord {
  id: string;
  server_id: string;
  remote_name: string;
  name: string;
  custom_name: string | null;
  model_name?: string;
  display_name: string;
  original_description: string;
  custom_description: string;
  input_schema: Record<string, unknown>;
  model_input_schema?: Record<string, unknown> | null;
  configuration_error?: string;
  argument_bindings: Record<string, string>;
  enabled: boolean;
  available: boolean;
  version: number;
}

export interface McpPageResponse {
  servers: McpServerRecord[];
  tools: McpToolRecord[];
  variables: VariableDefinition[];
}

export function getMcpPage(): Promise<McpPageResponse> {
  return fetchJson<McpPageResponse>("/api/admin/mcp");
}

export function createMcpServer(payload: {
  name: string;
  endpoint_url: string;
  profile: McpProfile;
  host?: string;
  verify_tls: boolean;
  timeout_seconds: number;
  refresh_interval_seconds: number;
  status: "active" | "inactive";
  headers: McpHeaderInput[];
  variables?: Record<string, unknown>;
  version?: number;
}): Promise<McpServerRecord> {
  return fetchJson<McpServerRecord>("/api/admin/mcp/servers", {
    method: "POST",
    body: { ...payload, version: payload.version ?? 0 },
  });
}

export function updateMcpServer(
  serverId: string,
  payload: {
    name: string;
    endpoint_url: string;
    profile: McpProfile;
    host?: string;
    verify_tls: boolean;
    timeout_seconds: number;
    refresh_interval_seconds: number;
    status: "active" | "inactive";
    headers: McpHeaderInput[];
    variables?: Record<string, unknown>;
    version: number;
  },
): Promise<McpServerRecord> {
  return fetchJson<McpServerRecord>(`/api/admin/mcp/servers/${encodeURIComponent(serverId)}`, {
    method: "PUT",
    body: payload,
  });
}

export function syncMcpServer(serverId: string): Promise<{ synced: boolean }> {
  return fetchJson<{ synced: boolean }>(
    `/api/admin/mcp/servers/${encodeURIComponent(serverId)}/sync`,
    { method: "POST" },
  );
}

export function deleteMcpServer(serverId: string, version: number): Promise<{ deleted: boolean }> {
  return fetchJson<{ deleted: boolean }>(`/api/admin/mcp/servers/${encodeURIComponent(serverId)}`, {
    method: "DELETE",
    body: { version },
  });
}

export function updateMcpTool(
  toolId: string,
  payload: {
    display_name: string;
    custom_name: string;
    custom_description: string;
    argument_bindings: Record<string, string>;
    enabled: boolean;
    version: number;
  },
): Promise<McpToolRecord> {
  return fetchJson<McpToolRecord>(`/api/admin/mcp/tools/${encodeURIComponent(toolId)}`, {
    method: "PUT",
    body: payload,
  });
}

// --- Prompts & Two-Level Fragment Groups ---

export interface ConditionDefinition {
  key: string;
  name: string;
  description: string;
}

export interface PromptCatalogResponse {
  variables: VariableDefinition[];
  conditions: ConditionDefinition[];
  example_tools: string[];
}

export interface PromptFragmentGroup {
  id: string;
  name: string;
  parent_id: string | null;
  sort_order: number;
  version: number;
  update_time: string | null;
}

export interface PromptReference {
  id: string;
  name: string;
}

export interface PromptFragment {
  id: string;
  name: string;
  description: string;
  group_id: string | null;
  tags: string[];
  content: string;
  status: "active" | "inactive";
  version: number;
  references: PromptReference[];
  update_time: string | null;
}

export interface PromptCompositionItem {
  key: string;
  label: string;
  fragment_id: string | null;
  content: string;
  condition_key: string;
  negate: boolean;
}

export interface SystemPromptDefinition {
  id: string;
  name: string;
  description: string;
  status: "active" | "inactive";
  static_items: PromptCompositionItem[];
  dynamic_items: PromptCompositionItem[];
  version: number;
  update_time: string | null;
}

export interface PromptLibraryResponse {
  groups: PromptFragmentGroup[];
  fragments: PromptFragment[];
  prompts: SystemPromptDefinition[];
}

export interface PromptPreviewResponse {
  static_text: string;
  dynamic_text: string;
  full: string;
  items: Array<{
    key: string;
    section: "static" | "dynamic";
    label: string;
    included: boolean;
    condition_key: string;
    condition_result: boolean;
    reason: string;
    content: string;
  }>;
  conditions: Record<string, boolean>;
  errors: string[];
  simulated: boolean;
}

export function getPromptCatalog(): Promise<PromptCatalogResponse> {
  return fetchJson<PromptCatalogResponse>("/api/admin/prompts/catalog");
}

export function getPromptLibrary(): Promise<PromptLibraryResponse> {
  return fetchJson<PromptLibraryResponse>("/api/admin/prompts");
}

export function createPromptGroup(payload: {
  name: string;
  parent_id?: string | null;
  sort_order?: number;
}): Promise<PromptFragmentGroup> {
  return fetchJson<PromptFragmentGroup>("/api/admin/prompts/groups", {
    method: "POST",
    body: { ...payload, version: 0 },
  });
}

export function updatePromptGroup(
  groupId: string,
  payload: {
    name: string;
    parent_id?: string | null;
    sort_order: number;
    version: number;
  },
): Promise<PromptFragmentGroup> {
  return fetchJson<PromptFragmentGroup>(`/api/admin/prompts/groups/${encodeURIComponent(groupId)}`, {
    method: "PUT",
    body: payload,
  });
}

export function deletePromptGroup(groupId: string, version: number): Promise<{ deleted: boolean }> {
  return fetchJson<{ deleted: boolean }>(`/api/admin/prompts/groups/${encodeURIComponent(groupId)}`, {
    method: "DELETE",
    body: { version },
  });
}

export function createPromptFragment(payload: {
  name: string;
  description: string;
  group_id: string | null;
  tags: string[];
  content: string;
  status: "active" | "inactive";
}): Promise<PromptFragment> {
  return fetchJson<PromptFragment>("/api/admin/prompts/fragments", {
    method: "POST",
    body: { ...payload, version: 0 },
  });
}

export function updatePromptFragment(
  fragmentId: string,
  payload: {
    name: string;
    description: string;
    group_id: string | null;
    tags: string[];
    content: string;
    status: "active" | "inactive";
    version: number;
  },
): Promise<PromptFragment> {
  return fetchJson<PromptFragment>(
    `/api/admin/prompts/fragments/${encodeURIComponent(fragmentId)}`,
    { method: "PUT", body: payload },
  );
}

export function deletePromptFragment(
  fragmentId: string,
  version: number,
): Promise<{ deleted: boolean }> {
  return fetchJson<{ deleted: boolean }>(
    `/api/admin/prompts/fragments/${encodeURIComponent(fragmentId)}`,
    { method: "DELETE", body: { version } },
  );
}

export function createPromptTemplate(payload: {
  name: string;
  description: string;
  status: "active" | "inactive";
  static_items: PromptCompositionItem[];
  dynamic_items: PromptCompositionItem[];
}): Promise<SystemPromptDefinition> {
  return fetchJson<SystemPromptDefinition>("/api/admin/prompts/templates", {
    method: "POST",
    body: { ...payload, version: 0 },
  });
}

export function updatePromptTemplate(
  promptId: string,
  payload: {
    name: string;
    description: string;
    status: "active" | "inactive";
    static_items: PromptCompositionItem[];
    dynamic_items: PromptCompositionItem[];
    version: number;
  },
): Promise<SystemPromptDefinition> {
  return fetchJson<SystemPromptDefinition>(
    `/api/admin/prompts/templates/${encodeURIComponent(promptId)}`,
    { method: "PUT", body: payload },
  );
}

export function deletePromptTemplate(
  promptId: string,
  version: number,
): Promise<{ deleted: boolean }> {
  return fetchJson<{ deleted: boolean }>(
    `/api/admin/prompts/templates/${encodeURIComponent(promptId)}`,
    { method: "DELETE", body: { version } },
  );
}

export function previewPromptTemplate(payload: {
  prompt: {
    name: string;
    description: string;
    status: "active" | "inactive";
    static_items: PromptCompositionItem[];
    dynamic_items: PromptCompositionItem[];
    version: number;
  };
  context: {
    tool_names: string[];
    variables: Record<string, string>;
  };
}): Promise<PromptPreviewResponse> {
  return fetchJson<PromptPreviewResponse>("/api/admin/prompts/preview", {
    method: "POST",
    body: payload,
  });
}

// --- Unified Resource Grants ---

export type ResourceType =
  | "model"
  | "data_source"
  | "git"
  | "skill"
  | "scene"
  | "files"
  | "mcp_tool"
  | "system_prompt"
  | "agent";

export interface ResourceEntry {
  id: string;
  name: string;
  subtitle: string;
  status: string;
  group_name: string;
  extra: Record<string, unknown>;
}

export interface ResourceGrantRecord {
  id: string;
  resource_type: ResourceType;
  resource_id: string;
  tenant_id: string;
  scope_type: "tenant" | "organization_unit";
  organization_unit_id: string;
  include_descendants: boolean;
  status: "active" | "inactive";
  version: number;
}

export interface GrantCatalogResponse {
  resources: ResourceEntry[];
  grants: ResourceGrantRecord[];
  grant_scope_labels: Record<string, string>;
  can_edit: boolean;
}

export interface GrantTreeNode {
  scope_type: "tenant" | "organization_unit";
  organization_unit_id: string;
  parent_id: string | null;
  name: string;
  code: string;
  granted: boolean;
  include_descendants: boolean;
  inherited: boolean;
  version: number;
}

export interface GrantTreeResponse {
  tenant_id: string;
  resource_type: ResourceType;
  resource_id: string;
  can_edit: boolean;
  supports_descendants?: boolean;
  nodes: GrantTreeNode[];
}

export function listResourceGrants(
  scope: AdminScopeRef,
  resourceType: ResourceType,
): Promise<GrantCatalogResponse> {
  return fetchJson<GrantCatalogResponse>("/api/admin/resource-grants/list", {
    method: "POST",
    body: { scope, resource_type: resourceType },
  });
}

export function getResourceGrantTree(
  tenantId: string,
  resourceType: ResourceType,
  resourceId: string,
): Promise<GrantTreeResponse> {
  return fetchJson<GrantTreeResponse>("/api/admin/resource-grants/tree", {
    method: "POST",
    body: { tenant_id: tenantId, resource_type: resourceType, resource_id: resourceId },
  });
}

export function saveResourceGrantTree(payload: {
  tenant_id: string;
  resource_type: ResourceType;
  resource_id: string;
  nodes: Array<{
    scope_type: "tenant" | "organization_unit";
    organization_unit_id: string;
    granted: boolean;
    include_descendants: boolean;
    version?: number;
  }>;
}): Promise<GrantTreeResponse> {
  return fetchJson<GrantTreeResponse>("/api/admin/resource-grants/tree", {
    method: "PUT",
    body: payload,
  });
}

// --- Multi-Agent Management ---

export interface SlashMenuSettings {
  show_scene: boolean;
  show_skill: boolean;
  show_subagent: boolean;
}

export interface SubAgentDefinition {
  agent_id?: string;
  agent_key: string;
  name: string;
  description: string;
  prompt_id: string;
  model_id: string;
  enabled: boolean;
  tool_groups: Record<string, boolean>;
  tools_mode: "all" | "selected";
  tool_names: string[];
  mcp_mode: "all" | "selected";
  mcp_tool_ids: string[];
  skills_mode: "all" | "selected";
  skill_asset_keys: string[];
  startup_skill_asset_key: string;
  max_iterations: number;
  timeout_seconds: number;
}

export interface MainAgentConfig {
  prompt_id: string;
  model_id: string;
  vision_model_id: string;
  auto_title_enabled: boolean;
  title_model_id: string;
  tool_groups: Record<string, boolean>;
  tools_mode: "all" | "selected";
  tool_names: string[];
  mcp_mode: "all" | "selected";
  mcp_tool_ids: string[];
  skills_mode: "all" | "selected";
  skill_asset_keys: string[];
  startup_skill_asset_key: string;
  max_iterations: number;
  slash_menu: SlashMenuSettings;
}

export interface ManagedAgentConfig {
  main: MainAgentConfig;
  subagents: SubAgentDefinition[];
  max_delegations: number;
}

export interface ManagedAgentView {
  id: string;
  tenant_id: string;
  owner_scope_type: "tenant" | "organization_unit";
  owner_organization_unit_id: string;
  owner_label: string;
  is_owner: boolean;
  granted_here: boolean;
  can_edit: boolean;
  agent_key: string;
  name: string;
  description: string;
  status: "active" | "inactive";
  config: ManagedAgentConfig;
  version: number;
}

export interface AgentPageResponse {
  scope: AdminScopeRef;
  can_edit: boolean;
  agents: ManagedAgentView[];
  default_agent: {
    mode: "inherit" | "configured";
    agent_id: string;
    effective_agent_id: string;
    inherited_agent_id: string;
    version: number;
  };
  options: {
    models: Array<{
      id: string;
      name: string;
      provider: string;
      model_name: string;
      support_vision: boolean;
      status: string;
    }>;
    prompts: Array<{ id: string; name: string; description: string; status: string }>;
    mcp_tools: Array<{
      id: string;
      name: string;
      model_name: string;
      server_id: string;
      server_name: string;
      enabled: boolean;
    }>;
    skills: Array<{ asset_key: string; name: string; description: string }>;
    tool_groups: Array<{ key: string; label: string; tools: string[] }>;
  };
}

export function listAgentsPage(scope: AdminScopeRef): Promise<AgentPageResponse> {
  return fetchJson<AgentPageResponse>("/api/admin/agents/list", {
    method: "POST",
    body: scope,
  });
}

export function createAgent(
  tenantId: string,
  payload: {
    scope_type: "tenant" | "organization_unit";
    organization_unit_id: string;
    agent_key: string;
    name: string;
    description: string;
    status: "active" | "inactive";
    config: ManagedAgentConfig;
    grant_to_owner: boolean;
    include_descendants: boolean;
  },
): Promise<ManagedAgentView> {
  return fetchJson<ManagedAgentView>("/api/admin/agents", {
    method: "POST",
    query: { tenant_id: tenantId },
    body: payload,
  });
}

export function updateAgent(
  agentId: string,
  payload: {
    name: string;
    description: string;
    status: "active" | "inactive";
    config: ManagedAgentConfig;
    version: number;
  },
): Promise<ManagedAgentView> {
  return fetchJson<ManagedAgentView>(`/api/admin/agents/${encodeURIComponent(agentId)}`, {
    method: "PUT",
    body: payload,
  });
}

export function cloneAgent(
  agentId: string,
  payload: {
    scope_type: "tenant" | "organization_unit";
    organization_unit_id: string;
    agent_key: string;
    name: string;
    grant_to_owner: boolean;
    include_descendants: boolean;
  },
): Promise<ManagedAgentView> {
  return fetchJson<ManagedAgentView>(`/api/admin/agents/${encodeURIComponent(agentId)}/clone`, {
    method: "POST",
    body: payload,
  });
}

export function deleteAgent(agentId: string, version: number): Promise<{ deleted: boolean }> {
  return fetchJson<{ deleted: boolean }>(`/api/admin/agents/${encodeURIComponent(agentId)}`, {
    method: "DELETE",
    body: { version },
  });
}

export function saveDefaultAgent(
  tenantId: string,
  payload: {
    scope_type: "tenant" | "organization_unit";
    organization_unit_id: string;
    mode: "inherit" | "configured";
    agent_id: string;
    version: number;
  },
): Promise<{ mode: string; agent_id: string; version: number }> {
  return fetchJson<{ mode: string; agent_id: string; version: number }>("/api/admin/agents/default", {
    method: "PUT",
    query: { tenant_id: tenantId },
    body: payload,
  });
}

export function previewAgentPrompt(
  agentId: string,
  context: {
    tool_names?: string[];
    variables?: Record<string, string>;
  } = {},
  promptId?: string,
  subagentKey?: string,
): Promise<PromptPreviewResponse> {
  const query: Record<string, string> = {};
  if (promptId) query.prompt_id = promptId;
  if (subagentKey) query.subagent_key = subagentKey;
  return fetchJson<PromptPreviewResponse>(
    `/api/admin/agents/${encodeURIComponent(agentId)}/preview-prompt`,
    {
      method: "POST",
      query: Object.keys(query).length ? query : undefined,
      body: {
        tool_names: context.tool_names ?? [],
        variables: context.variables ?? {},
      },
    },
  );
}

// --- Global Config, Runtime Monitor & Dashboard Summary ---

export type PlatformConfigSection =
  | "context_compaction"
  | "conversation_runtime"
  | "sync_scheduler"
  | "media_workspace"
  | "security";

export type MicroCompactToolMode = "all" | "selected";

export interface ContextCompactionConfig {
  full_compaction_enabled: boolean;
  full_compaction_wall_time_seconds: number;
  full_compaction_summary_max_chars: number;
  full_compaction_trigger_percent: number;
  full_compaction_target_percent: number;
  full_compaction_hard_limit_percent: number;
  full_compaction_max_output_tokens: number;
  micro_compact_keep_recent_tool_results: number;
  micro_compact_tool_mode: MicroCompactToolMode;
  micro_compact_tool_names: string[];
  micro_compact_excluded_tool_names: string[];
}

export interface ConversationRuntimeConfig {
  sse_heartbeat_interval_seconds: number;
  ask_user_timeout_seconds: number;
  run_lease_ttl_seconds: number;
  pending_ask_cleanup_interval_seconds: number;
  state_cache_ttl_seconds: number;
  snapshot_refresh_interval_seconds: number;
  business_data_max_tool_result_bytes: number;
}

export interface SyncSchedulerConfig {
  mcp_scan_interval_seconds: number;
  mcp_max_concurrency: number;
  mcp_validate_output_schema: boolean;
  scene_git_dispatch_interval_seconds: number;
  scene_git_command_timeout_seconds: number;
}

export interface MediaWorkspaceConfig {
  max_image_bytes: number;
  max_images_per_message: number;
  pending_attachment_ttl_hours: number;
  media_cleanup_interval_seconds: number;
  workspace_max_file_bytes: number;
  workspace_max_skill_package_bytes: number;
  workspace_max_scene_package_bytes: number;
  workspace_max_listing_entries: number;
}

export interface SecurityConfig {
  login_throttle_enabled: boolean;
  login_throttle_max_failures: number;
  login_throttle_window_seconds: number;
  login_throttle_lockout_seconds: number;
}

export interface SectionConfigMap {
  context_compaction: ContextCompactionConfig;
  conversation_runtime: ConversationRuntimeConfig;
  sync_scheduler: SyncSchedulerConfig;
  media_workspace: MediaWorkspaceConfig;
  security: SecurityConfig;
}

export interface PlatformConfigSectionState<
  K extends PlatformConfigSection = PlatformConfigSection,
> {
  section: K;
  config: SectionConfigMap[K];
  version: number;
  update_time: string | null;
}

export type GlobalConfigSections = {
  [K in PlatformConfigSection]: PlatformConfigSectionState<K>;
};

export interface MicroCompactBuiltinToolItem {
  name: string;
  recommended_excluded: boolean;
}

export interface MicroCompactBuiltinToolGroup {
  key: string;
  label: string;
  tools: MicroCompactBuiltinToolItem[];
}

export interface MicroCompactMcpToolItem {
  id: string;
  model_name: string;
  display_name: string;
  remote_name: string;
}

export interface MicroCompactMcpServerGroup {
  server_id: string;
  server_name: string;
  tools: MicroCompactMcpToolItem[];
}

export interface MicroCompactToolCatalog {
  default_excluded_tool_names: string[];
  builtin_groups: MicroCompactBuiltinToolGroup[];
  mcp_servers: MicroCompactMcpServerGroup[];
}

export function getPlatformGlobalConfig(): Promise<GlobalConfigSections> {
  return fetchJson<GlobalConfigSections>("/api/admin/global-config");
}

export function getMicroCompactTools(): Promise<MicroCompactToolCatalog> {
  return fetchJson<MicroCompactToolCatalog>("/api/admin/global-config/micro-compact-tools");
}

export function savePlatformGlobalConfigSection<K extends PlatformConfigSection>(
  section: K,
  payload: { config: SectionConfigMap[K]; version: number },
): Promise<PlatformConfigSectionState<K>> {
  return fetchJson<PlatformConfigSectionState<K>>(
    `/api/admin/global-config/${encodeURIComponent(section)}`,
    {
      method: "PUT",
      body: payload,
    },
  );
}

export {
  getRuntimeMonitorOverview,
  type AggregatedRoleMetrics,
  type RuntimeInstanceMetrics,
  type RuntimeInstanceView,
  type RuntimeMonitorOverview,
  type RuntimeMonitorSummary,
  type ServiceRole,
  type ServiceRoleSummary,
} from "@/api/runtimeMonitor";

import { fetchJson } from "@/api/http";

export type ServiceRole = "web-api" | "admin-api" | "data-mcp" | "worker";

export interface ProcessMetrics {
  rss_bytes: number;
  uptime_seconds: number;
  open_fds: number | null;
}

export interface EventLoopMetrics {
  running: boolean;
  current_ms: number;
  max_ms: number;
  sample_count: number;
}

export interface DbPoolMetrics {
  pool_type: string;
  checked_out: number;
  checked_in: number;
  overflow: number;
  capacity: number;
}

export interface LaneMetrics {
  running: number;
  capacity: number;
  queued: number;
  queue_capacity: number;
  rejected_total: number;
  admission_timeout_total: number;
  failed_total: number;
  oldest_running_seconds: number;
  max_execution_seconds: number;
  saturated_seconds: number;
}

export interface LoggingQueueMetrics {
  queued: number;
  capacity: number;
  dropped_total: number;
  listener_alive: boolean;
}

export interface AdmissionMetrics {
  active: number;
  capacity: number;
  queued: number;
  queue_capacity: number;
  admitted_total: number;
  rejected_total: number;
}

export interface ByteBudgetMetrics {
  used_bytes: number;
  capacity_bytes: number;
}

export interface OutboundHttpPoolMetrics {
  active: number;
  idle: number;
  queued: number;
  capacity: number;
  keepalive_capacity: number;
}

export interface DataMcpPoolItem {
  source_id: string;
  revision: number;
  capacity: number;
  active: number;
  draining: boolean;
}

export interface DataMcpMetrics {
  active_pools: number;
  max_active_pools: number;
  used_pool_capacity: number;
  max_pool_capacity: number;
  active_queries: number;
  pools: DataMcpPoolItem[];
}

export interface ScheduledJobMetrics {
  job_id: string;
  task_name: string;
  interval_seconds: number | null;
  last_run_at: string | null;
  last_status: "idle" | "running" | "ok" | "error";
  run_count: number;
  failure_count: number;
}

export interface WorkerMetrics {
  consumer_instances: number;
  connected_consumers: number;
  active_tasks: number;
  handled_total: number;
  failed_total: number;
  dead_letter_total: number;
  scheduled_jobs: ScheduledJobMetrics[];
}

export interface RuntimeInstanceMetrics {
  process: ProcessMetrics;
  event_loop: EventLoopMetrics | null;
  db_pool: DbPoolMetrics | null;
  blocking_lanes: Record<string, LaneMetrics>;
  logging_queue: LoggingQueueMetrics | null;
  agent_turns: AdmissionMetrics | null;
  memory_budgets: Record<string, ByteBudgetMetrics>;
  http_io: Record<string, AdmissionMetrics>;
  outbound_http_pools: Record<string, OutboundHttpPoolMetrics>;
  data_mcp: DataMcpMetrics | null;
  worker: WorkerMetrics | null;
  agent_snapshot_version: string;
}

export interface RuntimeInstanceView {
  instance_id: string;
  service_role: ServiceRole;
  hostname: string;
  pid: number;
  status: "online" | "offline";
  ready: boolean;
  readiness_reasons: string[];
  age_seconds: number;
  started_at: string;
  reported_at: string;
  agent_snapshot_version: string;
  metrics: RuntimeInstanceMetrics;
}

export interface AggregatedRoleMetrics {
  total_rss_bytes: number;
  max_event_loop_current_ms: number | null;
  max_event_loop_max_ms: number | null;
  db_pool: DbPoolMetrics | null;
  blocking_lanes: Record<string, LaneMetrics>;
  logging_queue: LoggingQueueMetrics | null;
  agent_turns: AdmissionMetrics | null;
  memory_budgets: Record<string, ByteBudgetMetrics>;
  http_io: Record<string, AdmissionMetrics>;
  outbound_http_pools: Record<string, OutboundHttpPoolMetrics>;
  data_mcp: DataMcpMetrics | null;
  worker: WorkerMetrics | null;
  snapshot_versions: string[];
}

export interface ServiceRoleSummary {
  role: ServiceRole;
  label: string;
  description: string;
  online_instances: number;
  ready_instances: number;
  offline_instances: number;
  degraded_instances: number;
  aggregated: AggregatedRoleMetrics;
  instances: RuntimeInstanceView[];
}

export interface RuntimeMonitorSummary {
  total_instances: number;
  online_instances: number;
  ready_instances: number;
  offline_instances: number;
  degraded_instances: number;
  total_rss_bytes: number;
  total_active_turns: number;
  total_queued_turns: number;
}

export interface RuntimeMonitorOverview {
  generated_at: string;
  heartbeat_interval_seconds: number;
  online_threshold_seconds: number;
  summary: RuntimeMonitorSummary;
  services: ServiceRoleSummary[];
}

export function getRuntimeMonitorOverview(
  includeOffline = false,
): Promise<RuntimeMonitorOverview> {
  return fetchJson<RuntimeMonitorOverview>("/api/admin/runtime-monitor", {
    query: { include_offline: includeOffline ? "true" : "false" },
  });
}

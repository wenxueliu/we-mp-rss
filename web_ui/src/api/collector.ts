import http from "./http";

/** 采集器信息 */
export interface CollectorInfo {
  name: string;
  status: "idle" | "running";
  last_sync: {
    status: string;
    items_fetched: number;
    items_total: number;
    error_message: string | null;
    synced_at: string;
  } | null;
  full_sync_cron: string;
  incremental_sync_cron: string;
}

/** 采集元数据 */
export interface SyncMetadata {
  id: number;
  source: string;
  sync_type: string;
  last_status: string;
  items_fetched: number;
  items_total: number;
  error_message: string | null;
  started_at: string;
  completed_at: string;
  created_at: string;
}

/** 同步触发结果 */
export interface SyncResult {
  source: string;
  sync_type: string;
  status: string;
  items_fetched: number;
  items_total: number;
  error_message: string | null;
}

/** 异步任务触发结果 */
export interface TaskResult {
  task_id: number;
  source: string;
  sync_type: string;
  status: string;
  message: string;
}

/** 采集任务 */
export interface CollectorTaskItem {
  id: number;
  source: string;
  sync_type: string;
  status: "pending" | "processing" | "completed" | "failed";
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string | null;
}

/** 采集源状态 */
export interface CollectorStatus {
  name: string;
  status: "idle" | "running";
  last_sync: {
    status: string;
    items_fetched: number;
    items_total: number;
    error_message: string | null;
    synced_at: string;
  } | null;
  full_sync_cron: string;
  incremental_sync_cron: string;
  registered_at?: string;
}

/** 列出所有已注册采集源及其状态 */
export const listCollectors = () => {
  return http.get<Record<string, CollectorInfo>>("/wx/collector/sources");
};

/** 触发采集同步（异步：写入任务队列） */
export const triggerSync = (
  source: string,
  syncType: "incremental" | "full",
) => {
  return http.post<TaskResult>(`/wx/collector/${source}/sync`, null, {
    params: { sync_type: syncType },
  });
};

/** 查询采集任务列表 */
export const listTasks = (source?: string, limit = 20) => {
  const params: Record<string, any> = { limit };
  if (source) params.source = source;
  return http.get<CollectorTaskItem[]>("/wx/collector/tasks", { params });
};

/** 查询单个采集任务 */
export const getTask = (taskId: number) => {
  return http.get<CollectorTaskItem>(`/wx/collector/tasks/${taskId}`);
};

/** 查询采集源同步元数据历史 */
export const queryMetadata = (source: string, limit = 20) => {
  return http.get<SyncMetadata[]>(`/wx/collector/${source}/metadata`, {
    params: { limit },
  });
};

/** 获取采集源状态 */
export const getCollectorStatus = (source: string) => {
  return http.get<CollectorStatus>(`/wx/collector/${source}/status`);
};

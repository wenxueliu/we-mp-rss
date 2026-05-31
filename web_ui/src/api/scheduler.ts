import http from "./http";

/** 采集计划 */
export interface CollectorSchedule {
  id: number;
  source: string;
  sync_type: "incremental" | "full";
  cron_expr: string;
  enabled: boolean;
  last_run_at: string | null;
  created_at: string;
  updated_at: string;
}

/** 获取所有采集计划 */
export const listSchedules = () => {
  return http.get<CollectorSchedule[]>("/wx/collector/schedules");
};

/** 创建采集计划 */
export const createSchedule = (params: {
  source: string;
  sync_type: string;
  cron_expr: string;
  enabled?: boolean;
}) => {
  return http.post<CollectorSchedule>("/wx/collector/schedules", null, {
    params,
  });
};

/** 更新采集计划 */
export const updateSchedule = (
  id: number,
  params: {
    source?: string;
    sync_type?: string;
    cron_expr?: string;
    enabled?: boolean;
  },
) => {
  return http.put<CollectorSchedule>(`/wx/collector/schedules/${id}`, null, {
    params,
  });
};

/** 删除采集计划 */
export const deleteSchedule = (id: number) => {
  return http.delete(`/wx/collector/schedules/${id}`);
};

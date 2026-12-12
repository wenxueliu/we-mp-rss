import http from './http'
import type {
  ConfigSectionsResponse,
  ConfigTestResult,
} from '@/types/configManagement'

export const fetchConfigSections = () => {
  return http.get<ConfigSectionsResponse>('/wx/configs')
}

export const saveConfigValues = (values: Record<string, unknown>) => {
  return http.put('/wx/configs', { values })
}

export const resetConfigOverrides = (paths: string[]) => {
  return http.post('/wx/configs/reset', { paths })
}

export const testConfigSection = (
  section: string,
  values?: Record<string, unknown>
) => {
  return http.post<ConfigTestResult>('/wx/configs/test', { section, values })
}

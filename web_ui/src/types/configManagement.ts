export interface ConfigField {
  key: string
  value: string
  type: 'bool' | 'int' | 'float' | 'str' | 'list'
  secret: boolean
  masked: string
  has_value: boolean
  env: boolean
  overridden: boolean
  source?: string | null
}

export interface ConfigSection {
  name: string
  fields: ConfigField[]
}

export interface ConfigSectionsResponse {
  sections: ConfigSection[]
  config_path: string
  overrides_path: string
}

export interface ConfigTestResult {
  ok: boolean
  message?: string
  latency_ms?: number
  model?: string
  usage?: Record<string, number>
  answer?: Record<string, unknown>
}

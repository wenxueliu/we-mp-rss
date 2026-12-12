<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import {
  fetchConfigSections,
  resetConfigOverrides,
  saveConfigValues,
  testConfigSection,
} from '@/api/configManagement'
import type {
  ConfigField,
  ConfigSection,
  ConfigTestResult,
} from '@/types/configManagement'

const SECTION_LABELS: Record<string, string> = {
  server: '服务',
  db: '数据库',
  notice: '通知',
  recommend: '推荐模块',
  webhook: 'Webhook',
  token: '授权',
  secret: '密钥',
  cascade: '级联',
  safe: '安全',
  rss: 'RSS',
}

const sections = ref<ConfigSection[]>([])
const form = reactive<Record<string, any>>({})
const original = reactive<Record<string, any>>({})
const loading = ref(false)
const savingGroup = ref('')
const search = ref('')
const overridesPath = ref('')
const configPath = ref('')
const error = ref('')

const testing = ref(false)
const testResult = ref<ConfigTestResult | null>(null)

const initForm = (fields: ConfigField[]) => {
  for (const field of fields) {
    if (field.secret) {
      form[field.key] = ''
      original[field.key] = ''
    } else if (field.type === 'bool') {
      const value = String(field.value).toLowerCase() === 'true'
      form[field.key] = value
      original[field.key] = value
    } else {
      form[field.key] = field.value
      original[field.key] = field.value
    }
  }
}

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    const res = await fetchConfigSections()
    sections.value = res.sections || []
    configPath.value = res.config_path
    overridesPath.value = res.overrides_path
    for (const section of sections.value) {
      initForm(section.fields)
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '加载配置失败'
  } finally {
    loading.value = false
  }
}

const groupKey = (field: ConfigField) => {
  const parts = field.key.split('.')
  return parts.length >= 3 ? parts.slice(0, 2).join('.') : parts[0]
}

const groupedSections = computed(() => {
  const keyword = search.value.trim().toLowerCase()
  return sections.value
    .map((section) => {
      const groups: Record<string, ConfigField[]> = {}
      for (const field of section.fields) {
        if (
          keyword &&
          !field.key.toLowerCase().includes(keyword) &&
          !String(field.value).toLowerCase().includes(keyword)
        ) {
          continue
        }
        const key = groupKey(field)
        if (!groups[key]) groups[key] = []
        groups[key].push(field)
      }
      return {
        name: section.name,
        label: SECTION_LABELS[section.name] || section.name,
        groups: Object.entries(groups).map(([name, fields]) => ({ name, fields })),
      }
    })
    .filter((section) => section.groups.length > 0)
})

const groupLabel = (name: string) => {
  if (name === 'recommend.jev') return 'JEV 兴趣打分'
  if (!name.includes('.')) return '基础设置'
  return name
}

const fieldLabel = (field: ConfigField, group: string) => {
  if (field.key.startsWith(group + '.')) {
    return field.key.slice(group.length + 1) || field.key
  }
  return field.key
}

const isDirty = (field: ConfigField) => {
  if (field.secret) {
    return Boolean(form[field.key])
  }
  if (field.type === 'bool') {
    return form[field.key] !== original[field.key]
  }
  return String(form[field.key] ?? '') !== String(original[field.key] ?? '')
}

const saveGroup = async (group: string, fields: ConfigField[]) => {
  const values: Record<string, unknown> = {}
  for (const field of fields) {
    if (isDirty(field)) {
      values[field.key] = form[field.key]
    }
  }
  if (Object.keys(values).length === 0) {
    Message.info('没有修改')
    return
  }

  savingGroup.value = group
  try {
    await saveConfigValues(values)
    Message.success('已保存并生效')
    await load()
  } catch (err) {
    Message.error(err instanceof Error ? err.message : '保存失败')
  } finally {
    savingGroup.value = ''
  }
}

const resetGroup = (fields: ConfigField[]) => {
  initForm(fields)
}

const resetOverride = async (field: ConfigField) => {
  try {
    await resetConfigOverrides([field.key])
    Message.success('已恢复默认值')
    await load()
  } catch (err) {
    Message.error(err instanceof Error ? err.message : '恢复失败')
  }
}

const testJev = async () => {
  testing.value = true
  testResult.value = null
  try {
    const values = {
      api_key: form['recommend.jev.api_key'] || '',
      base_url: form['recommend.jev.base_url'] || '',
      model: form['recommend.jev.model'] || '',
      timeout: form['recommend.jev.timeout'] || '',
    }
    testResult.value = await testConfigSection('recommend.jev', values)
  } catch (err) {
    testResult.value = {
      ok: false,
      message: err instanceof Error ? err.message : '测试失败',
    }
  } finally {
    testing.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="config-page">
    <a-card :bordered="false" class="header-card">
      <div class="header-row">
        <div>
          <h2 class="page-title">配置信息</h2>
          <div class="paths">
            <span>配置文件：{{ configPath }}</span>
            <span>页面保存到：{{ overridesPath }}</span>
          </div>
        </div>
        <a-space>
          <a-input
            v-model="search"
            class="search-input"
            placeholder="搜索配置项"
            allow-clear
          />
          <a-button :loading="loading" @click="load">
            <template #icon><icon-refresh /></template>
            刷新
          </a-button>
        </a-space>
      </div>
      <a-alert v-if="error" type="error" show-icon class="mt">{{ error }}</a-alert>
      <a-alert type="info" show-icon class="mt">
        页面保存的修改写入独立覆盖文件，不会改动 config.yaml 及其注释；保存后立即生效。
      </a-alert>
    </a-card>

    <a-spin :loading="loading" style="width: 100%">
      <a-card
        v-for="section in groupedSections"
        :key="section.name"
        :bordered="false"
        class="section-card"
      >
        <template #title>{{ section.label }}</template>

        <div
          v-for="group in section.groups"
          :key="section.name + ':' + group.name"
          class="group"
        >
          <div class="group-header">
            <div class="group-title">
              {{ groupLabel(group.name) }}
              <a-tag v-if="group.name === 'recommend.jev'" color="arcoblue" size="small">
                JEV
              </a-tag>
            </div>
            <a-space>
              <a-button
                v-if="group.name === 'recommend.jev'"
                size="small"
                :loading="testing"
                @click="testJev"
              >
                测试连接
              </a-button>
              <a-button size="small" @click="resetGroup(group.fields)">
                重置
              </a-button>
              <a-button
                type="primary"
                size="small"
                :loading="savingGroup === group.name"
                @click="saveGroup(group.name, group.fields)"
              >
                保存
              </a-button>
            </a-space>
          </div>

          <a-alert
            v-if="group.name === 'recommend.jev' && testResult"
            :type="testResult.ok ? 'success' : 'error'"
            show-icon
            closable
            class="test-result"
            @close="testResult = null"
          >
            <template v-if="testResult.ok">
              连接成功（{{ testResult.latency_ms }}ms），模型 {{ testResult.model }}，
              消耗 {{ testResult.usage?.input_tokens ?? '?' }} tokens
            </template>
            <template v-else>{{ testResult.message || '连接失败' }}</template>
          </a-alert>

          <a-form layout="vertical" :model="form">
            <a-row :gutter="24">
            <a-col
              v-for="field in group.fields"
              :key="field.key"
              :xs="24"
              :sm="12"
              :xl="8"
            >
              <a-form-item :label="fieldLabel(field, group.name)" class="field">
                <a-input-password
                  v-if="field.secret"
                  v-model="form[field.key]"
                  :placeholder="
                    field.has_value
                      ? `已配置 ${field.masked}，留空保持不变`
                      : '未配置，请输入'
                  "
                  allow-clear
                />
                <a-switch
                  v-else-if="field.type === 'bool'"
                  v-model="form[field.key]"
                />
                <a-textarea
                  v-else-if="field.type === 'list'"
                  v-model="form[field.key]"
                  :auto-size="{ minRows: 2, maxRows: 4 }"
                />
                <a-input v-else v-model="form[field.key]" />

                <div class="field-meta">
                  <span class="field-key">{{ field.key }}</span>
                  <span class="field-tags">
                    <a-tag v-if="field.env" size="small" color="orange">
                      环境变量
                    </a-tag>
                    <a-tag v-if="field.overridden" size="small" color="green">
                      已覆盖
                    </a-tag>
                    <a-link
                      v-if="field.overridden"
                      class="reset-link"
                      @click="resetOverride(field)"
                    >
                      恢复默认
                    </a-link>
                  </span>
                </div>
              </a-form-item>
            </a-col>
            </a-row>
          </a-form>
        </div>
      </a-card>
    </a-spin>
  </div>
</template>

<style scoped>
.config-page {
  padding: 20px;
}

.header-card,
.section-card {
  margin-bottom: 16px;
  background: var(--pure-white);
}

.header-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.page-title {
  margin: 0 0 8px;
  font-size: 20px;
  font-weight: 600;
  color: var(--near-black);
}

.paths {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12px;
  color: var(--slate-gray);
}

.mt {
  margin-top: 12px;
}

.search-input {
  width: 220px;
}

.group + .group {
  margin-top: 20px;
  padding-top: 20px;
  border-top: 1px dashed var(--border-lavender);
}

.group-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.group-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--near-black);
}

.field {
  margin-bottom: 12px;
}

.field :deep(.arco-form-item-content-flex) {
  display: block;
}

.field-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 2px;
}

.field-tags {
  display: flex;
  align-items: center;
  gap: 6px;
}

.reset-link {
  font-size: 11px;
}

.field-key {
  font-family: monospace;
  font-size: 11px;
  color: var(--slate-gray);
  word-break: break-all;
}

.test-result {
  margin-bottom: 12px;
}

@media (max-width: 768px) {
  .config-page {
    padding: 12px;
  }

  .header-row {
    flex-direction: column;
    align-items: stretch;
  }

  .header-row > .arco-space {
    width: 100%;
  }

  .search-input {
    width: 100%;
  }

  .section-card :deep(.arco-card-body) {
    padding: 16px;
  }

  .group-header {
    flex-wrap: wrap;
    align-items: flex-start;
  }

  .group-header > .arco-space {
    width: auto;
    margin-left: auto;
  }

  .group-header .arco-btn {
    min-width: 72px;
  }

  .field-key {
    display: none;
  }

  .field-meta {
    justify-content: flex-start;
  }
}
</style>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api, DOC_TYPE_LABELS, isAbnormal, type DocumentDetail, type FindingKind, type Person } from '@/api'

// Original on the left, what the AI read on the right, so values can be checked side by side.
const props = defineProps<{ id: string }>()
const doc = ref<DocumentDetail>()
const person = ref<Person>()
const fileUrl = ref('')
const error = ref('')
const editing = ref<string | null>(null) // `${kind}:${id}`
const draft = ref<Record<string, any>>({})

const isPdf = computed(() => doc.value?.mimeType === 'application/pdf')
const isImage = computed(() => doc.value?.mimeType.startsWith('image/') && doc.value.mimeType !== 'image/heic')
const nameMismatch = computed(() => {
  const onDoc = doc.value?.patientNameOnDoc?.toLowerCase()
  const name = person.value?.name.toLowerCase()
  if (!onDoc || !name) return false
  return !name.split(/\s+/).some((part) => part.length > 1 && onDoc.includes(part))
})

const columns: Record<FindingKind, { key: string; label: string; type?: 'number' | 'date' }[]> = {
  observations: [
    { key: 'name', label: 'Test' },
    { key: 'value', label: 'Value', type: 'number' },
    { key: 'valueText', label: 'Text' },
    { key: 'unit', label: 'Unit' },
    { key: 'refText', label: 'Range' },
    { key: 'effectiveDate', label: 'Date', type: 'date' },
  ],
  medications: [
    { key: 'name', label: 'Medication' },
    { key: 'dose', label: 'Dose' },
    { key: 'frequency', label: 'Frequency' },
    { key: 'route', label: 'Route' },
    { key: 'status', label: 'Status' },
  ],
  conditions: [
    { key: 'name', label: 'Condition' },
    { key: 'icd10', label: 'ICD-10' },
    { key: 'onsetDate', label: 'Onset', type: 'date' },
    { key: 'status', label: 'Status' },
  ],
  allergies: [
    { key: 'substance', label: 'Substance' },
    { key: 'reaction', label: 'Reaction' },
    { key: 'severity', label: 'Severity' },
  ],
  immunizations: [
    { key: 'vaccine', label: 'Vaccine' },
    { key: 'doseNumber', label: 'Dose' },
    { key: 'date', label: 'Date', type: 'date' },
  ],
}
const titles: Record<FindingKind, string> = {
  observations: 'Results',
  medications: 'Medications',
  conditions: 'Conditions',
  allergies: 'Allergies',
  immunizations: 'Immunizations',
}
const kinds = Object.keys(columns) as FindingKind[]

async function load() {
  doc.value = await api.document(Number(props.id))
  person.value = await api.person(doc.value.personId)
}

async function loadFile() {
  if (fileUrl.value) URL.revokeObjectURL(fileUrl.value)
  fileUrl.value = ''
  try {
    fileUrl.value = URL.createObjectURL(await api.file(Number(props.id)))
  } catch (e) {
    error.value = `Couldn't load the original: ${(e as Error).message}`
  }
}

watch(
  () => props.id,
  async () => {
    error.value = ''
    await load().catch((e) => (error.value = e.message))
    await loadFile()
  },
  { immediate: true },
)
onBeforeUnmount(() => fileUrl.value && URL.revokeObjectURL(fileUrl.value))

async function patchDoc(p: Record<string, unknown>) {
  doc.value = await api.updateDocument(Number(props.id), p)
}

function startEdit(kind: FindingKind, row: Record<string, any>) {
  editing.value = `${kind}:${row.id}`
  draft.value = { ...row }
}

async function saveEdit(kind: FindingKind, id: number) {
  const patch: Record<string, unknown> = {}
  for (const c of columns[kind]) {
    let v = draft.value[c.key]
    if (v === '') v = null
    if (c.type === 'number' && v != null) v = Number(v)
    patch[c.key] = v
  }
  try {
    await api.updateFinding(kind, id, patch)
    editing.value = null
    await load()
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function remove(kind: FindingKind, id: number) {
  if (!confirm('Remove this row? The original file is not changed.')) return
  await api.deleteFinding(kind, id)
  await load()
}

async function reprocess() {
  if (!confirm('Read this document again? Edits you made to its values will be replaced.')) return
  await api.reprocess(Number(props.id))
  await load()
}

const canReread = computed(() => !!doc.value && !doc.value.missing && (doc.value.stale || doc.value.status === 'failed'))
</script>

<template>
  <div v-if="doc">
    <div class="page-head">
      <div>
        <RouterLink v-if="person" :to="`/people/${person.id}/documents`" class="small">← {{ person.name }}</RouterLink>
        <h1 style="margin: 0.2rem 0 0">{{ doc.title ?? doc.originalName }}</h1>
        <div class="muted small mono">{{ doc.path }}</div>
      </div>
      <div class="row">
        <a v-if="fileUrl" :href="fileUrl" :download="doc.path.split('/').pop()"><button>Download original</button></a>
        <button v-if="canReread" @click="reprocess">Read again</button>
        <button v-if="doc.status === 'ready'" :class="{ primary: !doc.verified }" @click="patchDoc({ verified: !doc.verified })">
          {{ doc.verified ? '✓ Checked' : 'Mark as checked' }}
        </button>
      </div>
    </div>
    <p v-if="error" class="error">{{ error }}</p>

    <div class="doc-layout">
      <div class="card viewer">
        <iframe v-if="fileUrl && isPdf" :src="fileUrl" title="Original document"></iframe>
        <img v-else-if="fileUrl && isImage" :src="fileUrl" alt="Original document" />
        <div v-else class="empty">
          {{ fileUrl ? "This file type can't be previewed here. Use Download original." : 'Loading original…' }}
        </div>
      </div>

      <div class="stack">
        <div v-if="doc.status === 'queued' || doc.status === 'processing'" class="notice">Reading this document… refresh in a moment.</div>
        <div v-if="doc.missing" class="notice danger">
          This file is no longer in the watched folders (deleted, or moved somewhere MedVault doesn't watch). Its values are kept below.
        </div>
        <div v-if="doc.status === 'failed'" class="notice danger">Couldn't read it: {{ doc.error }}</div>
        <div v-if="doc.stale && !doc.missing" class="notice">
          Read with an older AI setup ({{ doc.aiModel }}). These values stay until you choose <b>Read again</b>.
        </div>
        <div v-if="nameMismatch" class="notice danger">
          The name on this document is "{{ doc.patientNameOnDoc }}", not {{ person?.name }}. Check it belongs here.
        </div>
        <div v-if="doc.status === 'ready' && !doc.verified" class="notice">
          Read by kb with {{ doc.aiModel }}. Compare the values with the original, fix anything wrong, then mark it as checked.
        </div>

        <div class="card form-grid" style="margin: 0">
          <label class="span-2">Title <input :value="doc.title ?? ''" @change="patchDoc({ title: ($event.target as HTMLInputElement).value })" /></label>
          <label>Date <input type="date" :value="doc.docDate ?? ''" @change="patchDoc({ docDate: ($event.target as HTMLInputElement).value || null })" /></label>
          <label>
            Type
            <select :value="doc.docType ?? 'other'" @change="patchDoc({ docType: ($event.target as HTMLSelectElement).value })">
              <option v-for="(label, key) in DOC_TYPE_LABELS" :key="key" :value="key">{{ label }}</option>
            </select>
          </label>
          <label class="span-2">Issued by <input :value="doc.provider ?? ''" @change="patchDoc({ provider: ($event.target as HTMLInputElement).value || null })" /></label>
          <label class="span-2">Summary <textarea :value="doc.summary ?? ''" @change="patchDoc({ summary: ($event.target as HTMLTextAreaElement).value })"></textarea></label>
        </div>

        <template v-for="kind in kinds" :key="kind">
          <div v-if="doc.findings[kind].length" class="card">
            <h2>{{ titles[kind] }}</h2>
            <table>
              <thead>
                <tr>
                  <th v-for="c in columns[kind]" :key="c.key">{{ c.label }}</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="row in doc.findings[kind] as Record<string, any>[]"
                  :key="row.id"
                  :class="{ abnormal: kind === 'observations' && isAbnormal(row.flag) }"
                >
                  <template v-if="editing === `${kind}:${row.id}`">
                    <td v-for="c in columns[kind]" :key="c.key">
                      <input v-model="draft[c.key]" class="cell-input" :type="c.type ?? 'text'" step="any" />
                    </td>
                    <td class="row">
                      <button class="small primary" @click="saveEdit(kind, row.id)">Save</button>
                      <button class="small" @click="editing = null">Cancel</button>
                    </td>
                  </template>
                  <template v-else>
                    <td v-for="c in columns[kind]" :key="c.key" :class="{ value: c.key === 'value' }">
                      {{ row[c.key] ?? '' }}
                      <span v-if="c.key === 'value' && row.flag && row.flag !== 'normal'" class="badge" :class="row.flag">{{ row.flag }}</span>
                    </td>
                    <td class="row" style="flex-wrap: nowrap">
                      <span v-if="row.page" class="muted small">p{{ row.page }}</span>
                      <button class="small" @click="startEdit(kind, row)">Edit</button>
                      <button class="small danger" @click="remove(kind, row.id)">✕</button>
                    </td>
                  </template>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

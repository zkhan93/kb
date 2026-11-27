<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import FolderPicker from '@/components/FolderPicker.vue'
import LabChart from '@/components/LabChart.vue'
import {
  age,
  api,
  DOC_TYPE_LABELS,
  fmtValue,
  isAbnormal,
  type DocumentRow,
  type ExtractionStatus,
  type LabSeries,
  type Person,
  type Summary,
} from '@/api'

const props = defineProps<{ id: string; tab?: string }>()
const personId = computed(() => Number(props.id))
const tab = computed(() => props.tab ?? 'summary')

const summary = ref<Summary>()
const docs = ref<DocumentRow[]>([])
const labs = ref<LabSeries[]>([])
const extraction = ref<ExtractionStatus>()
const reextracting = ref(false)
const person = computed<Person | undefined>(() => summary.value?.person)
const error = ref('')
const picking = ref(false)
const checking = ref(false)
let poll: ReturnType<typeof setInterval> | undefined

const pending = computed(
  () => docs.value.some((d) => d.status === 'queued' || d.status === 'processing') || (extraction.value?.counts.pending ?? 0) > 0,
)
const redoable = computed(() => (extraction.value?.counts.stale ?? 0) + (extraction.value?.counts.failed ?? 0))

async function reextract() {
  reextracting.value = true
  error.value = ''
  try {
    await api.reextract(personId.value)
    await load()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    reextracting.value = false
  }
}
const numericLabs = computed(() => labs.value.filter((s) => s.points.some((p) => p.value != null)))
const today = new Date().toISOString().slice(0, 10)
const printPage = () => window.print()

async function load() {
  const id = personId.value
  const [s, d, l, x] = await Promise.all([api.summary(id), api.documents(id), api.labs(id), api.extraction(id)])
  summary.value = s
  docs.value = d
  labs.value = l
  extraction.value = x
}

// While documents are being read, refresh so they appear as soon as they're ready.
watch(pending, (p) => {
  clearInterval(poll)
  if (p) poll = setInterval(load, 4000)
})
watch(personId, () => void load().catch((e) => (error.value = e.message)), { immediate: true })
onBeforeUnmount(() => clearInterval(poll))

async function checkNow() {
  checking.value = true
  try {
    await api.scan()
    await load()
  } finally {
    checking.value = false
  }
}

async function saveSettings(p: Partial<Person>) {
  error.value = ''
  try {
    await api.updatePerson(personId.value, p)
    await load()
  } catch (e) {
    error.value = (e as Error).message
  }
}

const addPath = (p: string) => saveSettings({ paths: [...(person.value?.paths ?? []), p] }).then(() => (picking.value = false))
const removePath = (p: string) => saveSettings({ paths: (person.value?.paths ?? []).filter((x) => x !== p) })

function trend(l: Summary['labs'][number]) {
  const a = l.previous?.value
  const b = l.latest.value
  if (a == null || b == null || a === b) return ''
  return b > a ? '↑' : '↓'
}
</script>

<template>
  <div v-if="person">
    <div class="page-head">
      <div class="row">
        <div class="avatar">{{ person.name[0] }}</div>
        <div>
          <h1 style="margin: 0">{{ person.name }}</h1>
          <div class="muted">
            {{ [person.relation, age(person.birthDate), person.sex].filter(Boolean).join(' · ') }}
            <span v-if="person.birthDate"> · born {{ person.birthDate }}</span>
          </div>
        </div>
      </div>
      <div class="row no-print">
        <span v-if="summary?.unverifiedDocuments" class="badge unverified">{{ summary.unverifiedDocuments }} to review</span>
        <button v-if="tab === 'summary'" @click="printPage">Print for doctor</button>
      </div>
    </div>

    <nav class="tabs no-print">
      <RouterLink :to="`/people/${id}`" :class="{ active: tab === 'summary' }">Summary</RouterLink>
      <RouterLink :to="`/people/${id}/documents`" :class="{ active: tab === 'documents' }">
        Documents ({{ docs.length }})
      </RouterLink>
      <RouterLink :to="`/people/${id}/labs`" :class="{ active: tab === 'labs' }">Lab trends</RouterLink>
      <RouterLink :to="`/people/${id}/settings`" :class="{ active: tab === 'settings' }">Settings</RouterLink>
    </nav>
    <p v-if="error" class="error">{{ error }}</p>
    <div v-if="redoable" class="notice row no-print" style="justify-content: space-between; margin-bottom: 1rem">
      <span>
        <template v-if="extraction?.counts.stale">{{ extraction.counts.stale }} document(s) were read with an older AI setup. </template>
        <template v-if="extraction?.counts.failed">{{ extraction.counts.failed }} couldn't be read. </template>
        Their current values stay until you re-extract.
      </span>
      <button class="small primary" :disabled="reextracting" @click="reextract">{{ reextracting ? 'Asking kb…' : 'Re-extract' }}</button>
    </div>
    <p v-else-if="extraction?.counts.pending" class="muted small no-print">kb is reading {{ extraction.counts.pending }} document(s)…</p>

    <!-- Summary: the one page to hand a doctor. Built from stored values, each linked to its source. -->
    <section v-if="tab === 'summary' && summary" class="stack">
      <p class="print-only muted">Health summary printed {{ today }} from MedVault. Values transcribed from the linked documents.</p>
      <div v-if="summary.unverifiedDocuments" class="notice no-print">
        {{ summary.unverifiedDocuments }} document(s) were read by AI and not yet checked. Open them from Documents to confirm the values.
      </div>
      <div class="grid-2">
        <div class="card">
          <h2>Current medications</h2>
          <table v-if="summary.medications.length">
            <tbody>
              <tr v-for="m in summary.medications" :key="m.id">
                <td><b>{{ m.name }}</b> {{ m.dose }}<div class="muted small">{{ [m.frequency, m.route].filter(Boolean).join(', ') }}</div></td>
                <td class="small"><RouterLink :to="`/documents/${m.documentId}`">{{ m.docDate ?? 'source' }}</RouterLink></td>
              </tr>
            </tbody>
          </table>
          <p v-else class="muted">None recorded.</p>
        </div>
        <div class="card">
          <h2>Conditions</h2>
          <table v-if="summary.conditions.length">
            <tbody>
              <tr v-for="c in summary.conditions" :key="c.id">
                <td><b>{{ c.name }}</b> <span v-if="c.icd10" class="muted small">{{ c.icd10 }}</span></td>
                <td class="small"><RouterLink :to="`/documents/${c.documentId}`">{{ c.docDate ?? 'source' }}</RouterLink></td>
              </tr>
            </tbody>
          </table>
          <p v-else class="muted">None recorded.</p>
          <h2 style="margin-top: 1rem">Allergies</h2>
          <p v-if="!summary.allergies.length" class="muted">None recorded.</p>
          <div v-for="a in summary.allergies" :key="a.id">
            <b>{{ a.substance }}</b> <span class="muted">{{ [a.reaction, a.severity].filter(Boolean).join(', ') }}</span>
          </div>
        </div>
      </div>

      <div class="card">
        <h2>Latest results</h2>
        <table v-if="summary.labs.length">
          <thead>
            <tr><th>Test</th><th>Latest</th><th>Date</th><th>Previous</th><th>Range</th></tr>
          </thead>
          <tbody>
            <tr v-for="l in summary.labs" :key="l.name" :class="{ abnormal: isAbnormal(l.latest.flag) }">
              <td>{{ l.name }}</td>
              <td class="value">{{ fmtValue(l.latest) }} {{ trend(l) }}</td>
              <td class="small"><RouterLink :to="`/documents/${l.latest.documentId}`">{{ l.latest.date ?? '—' }}</RouterLink></td>
              <td class="small muted">{{ l.previous ? `${fmtValue(l.previous)} (${l.previous.date ?? '?'})` : '—' }}</td>
              <td class="small muted">
                {{ l.latest.refLow != null || l.latest.refHigh != null ? `${l.latest.refLow ?? ''}–${l.latest.refHigh ?? ''}` : '' }}
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="muted">No lab results yet.</p>
      </div>

      <div v-if="summary.immunizations.length" class="card">
        <h2>Immunizations</h2>
        <div v-for="i in summary.immunizations" :key="i.id">
          <b>{{ i.vaccine }}</b> <span class="muted">{{ [i.doseNumber, i.date].filter(Boolean).join(' · ') }}</span>
        </div>
      </div>
    </section>

    <!-- Documents -->
    <section v-if="tab === 'documents'" class="stack">
      <div class="card row" style="justify-content: space-between">
        <div>
          <div v-if="person.paths.length" class="small">
            Reading from <span v-for="(p, i) in person.paths" :key="p"><span class="mono">{{ p }}</span>{{ i < person.paths.length - 1 ? ', ' : '' }}</span>
            and their sub-folders. Add or reorganise files there in your storage app; changes are picked up every minute.
          </div>
          <div v-else class="small">
            No folders chosen yet. <RouterLink :to="`/people/${id}/settings`">Pick the folders</RouterLink> that hold {{ person.name }}'s records.
          </div>
        </div>
        <button class="small" :disabled="checking" @click="checkNow">{{ checking ? 'Checking…' : 'Check now' }}</button>
      </div>

      <div class="card">
        <table v-if="docs.length">
          <thead>
            <tr><th>Date</th><th>Document</th><th>Type</th><th>Status</th></tr>
          </thead>
          <tbody>
            <tr v-for="d in docs" :key="d.id">
              <td class="small">{{ d.docDate ?? '—' }}</td>
              <td>
                <RouterLink :to="`/documents/${d.id}`">{{ d.title ?? d.originalName }}</RouterLink>
                <div class="muted small">{{ d.provider }}</div>
                <div class="muted mono">{{ d.path }}</div>
                <div v-if="d.error" class="error small">{{ d.error }}</div>
              </td>
              <td class="small">{{ d.docType ? DOC_TYPE_LABELS[d.docType] : '' }}</td>
              <td>
                <span v-if="d.missing" class="badge missing" title="No longer in the watched folders; its values are kept">file gone</span>
                <span v-else-if="d.status !== 'ready'" class="badge" :class="d.status">{{ d.status }}</span>
                <span v-else class="badge" :class="d.verified ? 'verified' : 'unverified'">{{ d.verified ? 'checked' : 'to review' }}</span>
                <span v-if="d.stale && !d.missing" class="badge queued" title="Read with an older AI setup">older reading</span>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="muted">No documents yet.</p>
      </div>
    </section>

    <!-- Lab trends -->
    <section v-if="tab === 'labs'">
      <p v-if="!numericLabs.length" class="card empty">No numeric results yet.</p>
      <div class="chart-grid">
        <div v-for="s in numericLabs" :key="s.name" class="card">
          <div class="row" style="justify-content: space-between">
            <h3>{{ s.name }}</h3>
            <span class="muted small">{{ s.points.length }} result(s)</span>
          </div>
          <LabChart :series="s" />
        </div>
      </div>
    </section>

    <!-- Settings -->
    <section v-if="tab === 'settings'" class="card form-grid">
      <label>
        Name
        <input :value="person.name" @change="saveSettings({ name: ($event.target as HTMLInputElement).value })" />
      </label>
      <label>
        Relation
        <input :value="person.relation ?? ''" @change="saveSettings({ relation: ($event.target as HTMLInputElement).value || null })" />
      </label>
      <label>
        Date of birth
        <input type="date" :value="person.birthDate ?? ''" @change="saveSettings({ birthDate: ($event.target as HTMLInputElement).value || null })" />
      </label>
      <label>
        AI that reads their documents
        <select :value="person.aiProvider ?? ''" @change="saveSettings({ aiProvider: (($event.target as HTMLSelectElement).value || null) as Person['aiProvider'] })">
          <option value="">Server default</option>
          <option value="claude">Claude (cloud, most accurate)</option>
          <option value="ollama">Ollama (local, stays on your network)</option>
          <option value="mock">Mock (testing only)</option>
        </select>
        <span class="small">kb does the reading. Changing this marks existing documents as an older reading until you re-extract.</span>
      </label>
      <label class="span-2">
        Notes
        <textarea :value="person.notes ?? ''" @change="saveSettings({ notes: ($event.target as HTMLTextAreaElement).value || null })"></textarea>
      </label>
      <div class="span-2">
        <label>Folders with their records</label>
        <p class="muted small" style="margin: 0.2rem 0 0.5rem">Sub-folders are included. Files are only read, never moved or changed.</p>
        <div class="chips" style="margin-bottom: 0.5rem">
          <span v-for="p in person.paths" :key="p" class="chip mono">
            {{ p }} <button type="button" title="Stop watching" @click="removePath(p)">✕</button>
          </span>
          <button v-if="!picking" type="button" class="small" @click="picking = true">+ Add folder</button>
        </div>
        <FolderPicker v-if="picking" :exclude="person.paths" @pick="addPath" />
      </div>
    </section>
  </div>
</template>

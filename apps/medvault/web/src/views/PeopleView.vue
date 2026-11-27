<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import FolderPicker from '@/components/FolderPicker.vue'
import { age, api, type Person } from '@/api'

const people = ref<Person[]>([])
const adding = ref(false)
const error = ref('')
const blank = () => ({ name: '', relation: '', birthDate: '', sex: '', paths: [] as string[] })
const draft = reactive(blank())

onMounted(async () => (people.value = await api.people()))

async function add() {
  error.value = ''
  try {
    await api.createPerson({
      name: draft.name,
      relation: draft.relation || null,
      birthDate: draft.birthDate || null,
      sex: draft.sex || null,
      paths: draft.paths,
    })
    Object.assign(draft, blank())
    adding.value = false
    people.value = await api.people()
  } catch (e) {
    error.value = (e as Error).message
  }
}
</script>

<template>
  <div class="page-head">
    <h1>People</h1>
    <button @click="adding = !adding">{{ adding ? 'Cancel' : 'Add person' }}</button>
  </div>

  <form v-if="adding" class="card form-grid" @submit.prevent="add">
    <label>Name <input v-model="draft.name" required /></label>
    <label>Relation <input v-model="draft.relation" placeholder="mother, friend…" /></label>
    <label>Date of birth <input v-model="draft.birthDate" type="date" /></label>
    <label>
      Sex
      <select v-model="draft.sex">
        <option value="">—</option>
        <option value="female">Female</option>
        <option value="male">Male</option>
        <option value="other">Other</option>
      </select>
    </label>
    <div class="span-2">
      <label>Folders with their records</label>
      <p class="muted small" style="margin: 0.2rem 0 0.5rem">
        Pick where their reports live in your storage. Sub-folders are included. Files are only read, never moved or changed.
      </p>
      <div class="chips" style="margin-bottom: 0.5rem">
        <span v-for="p in draft.paths" :key="p" class="chip mono">
          {{ p }} <button type="button" title="Stop watching" @click="draft.paths = draft.paths.filter((x) => x !== p)">✕</button>
        </span>
      </div>
      <FolderPicker :exclude="draft.paths" @pick="(p) => draft.paths.push(p)" />
    </div>
    <p v-if="error" class="error span-2">{{ error }}</p>
    <button class="primary span-2" :disabled="!draft.name">Add</button>
  </form>

  <div v-if="!people.length && !adding" class="card empty">No one here yet. Add yourself or a family member to start.</div>

  <div class="people-grid">
    <RouterLink v-for="p in people" :key="p.id" :to="`/people/${p.id}`" class="card person-card">
      <div class="avatar">{{ p.name[0] }}</div>
      <div>
        <div class="person-name">{{ p.name }}</div>
        <div class="muted">{{ [p.relation, age(p.birthDate)].filter(Boolean).join(' · ') }}</div>
        <div class="muted mono">{{ p.paths.length ? p.paths.join(', ') : 'No folders yet' }}</div>
      </div>
    </RouterLink>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, type FolderListing } from '@/api'

// Browse storage folders (read-only) and choose one to watch.
const props = defineProps<{ exclude?: string[] }>()
const emit = defineEmits<{ pick: [path: string] }>()

const listing = ref<FolderListing>()
const error = ref('')
const loading = ref(false)

async function open(path: string) {
  loading.value = true
  error.value = ''
  try {
    listing.value = await api.folders(path)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loading.value = false
  }
}

onMounted(() => open(''))
</script>

<template>
  <div class="picker">
    <div class="row picker-head">
      <button type="button" class="small" :disabled="listing?.parent == null || loading" @click="open(listing!.parent!)">↑ Up</button>
      <span class="mono">{{ listing?.path || 'Folders kb shares with MedVault' }}</span>
      <span v-if="listing?.path" class="muted small">{{ listing.documentCount }} document(s) inside</span>
      <button
        type="button"
        class="small primary"
        style="margin-left: auto"
        :disabled="!listing || !listing.path || props.exclude?.includes(listing.path)"
        @click="emit('pick', listing!.path)"
      >
        Watch this folder
      </button>
    </div>
    <p v-if="error" class="error small">{{ error }}</p>
    <ul class="picker-list">
      <li v-for="f in listing?.folders ?? []" :key="f.path">
        <button type="button" class="link" @click="open(f.path)">📁 {{ f.name }}</button>
        <span class="muted small"> {{ f.documentCount }}</span>
      </li>
      <li v-if="listing && !listing.folders.length" class="muted small">
        {{ listing.path ? 'No sub-folders' : 'kb shares no folders with MedVault yet. Grant some with kb app add.' }}
      </li>
    </ul>
  </div>
</template>

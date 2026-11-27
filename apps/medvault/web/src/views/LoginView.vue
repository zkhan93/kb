<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '@/api'

const router = useRouter()
const password = ref('')
const error = ref('')
const busy = ref(false)

async function submit() {
  busy.value = true
  error.value = ''
  try {
    await api.login(password.value)
    await router.push({ name: 'people' })
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <form class="card login" @submit.prevent="submit">
    <h1>MedVault</h1>
    <p class="muted">Your family's medical records, read from your own storage.</p>
    <label>
      Password
      <input v-model="password" type="password" autocomplete="current-password" autofocus />
    </label>
    <p v-if="error" class="error">{{ error }}</p>
    <button class="primary" :disabled="busy || !password">Sign in</button>
  </form>
</template>

<script setup lang="ts">
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'
import { api } from './api'

const route = useRoute()
const router = useRouter()

function logout() {
  api.logout()
  void router.push({ name: 'login' })
}
</script>

<template>
  <header v-if="route.name !== 'login'" class="topbar no-print">
    <RouterLink to="/" class="brand">MedVault</RouterLink>
    <nav>
      <RouterLink to="/">People</RouterLink>
      <button class="link" @click="logout">Sign out</button>
    </nav>
  </header>
  <main class="container">
    <RouterView />
  </main>
</template>

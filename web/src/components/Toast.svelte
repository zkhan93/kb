<script lang="ts">
  import { toasts } from '../lib/toast.svelte';
</script>

<div class="toast" class:show={toasts.shown} role="status" aria-live="polite">
  {#if toasts.kind === 'bad'}<b>Failed. </b>{/if}{toasts.message}
</div>

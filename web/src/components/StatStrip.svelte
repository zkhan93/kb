<script lang="ts">
  import type { Overview } from '../lib/api';
  import { bytes } from '../lib/format';

  let { overview }: { overview: Overview | null } = $props();

  // Deduplication is the headline number for this architecture, so it is the
  // one cell that gets the accent colour: versions we did not have to process.
  const cells = $derived(
    overview
      ? [
          { k: 'Sources', v: overview.sources },
          { k: 'Documents', v: overview.documents_active, note: 'tracked now' },
          { k: 'Tombstoned', v: overview.documents_tombstoned, note: 'history kept' },
          { k: 'Versions', v: overview.versions, note: 'content states' },
          { k: 'Unique content', v: overview.content_objects, note: bytes(overview.content_bytes) },
          { k: 'Reused content', v: overview.content_reuse, note: 'processing skipped', accent: true },
          { k: 'Artifacts', v: overview.artifacts, note: 'derived' },
          { k: 'Events', v: overview.events, note: 'in the log' },
        ]
      : [],
  );
</script>

<div class="strip">
  {#each cells as c (c.k)}
    <div class="stat" class:is-accent={c.accent}>
      <span class="stat-k">{c.k}</span>
      <div class="stat-v">{c.v ?? 0}</div>
      {#if c.note}<span class="stat-n">{c.note}</span>{/if}
    </div>
  {/each}
</div>

<script lang="ts">
  /**
   * The seam future plugins appear through. A vector-store or PageIndex
   * processor shows up here with its own coverage the moment it registers, so
   * "is it running, and over how much?" is answerable without reading code.
   */
  import type { Processor } from '../lib/api';

  let { processors }: { processors: Processor[] } = $props();
</script>

<div class="procs">
  {#if !processors.length}
    <div class="empty">No processors registered.</div>
  {/if}
  {#each processors as p (p.name)}
    <div class="proc" class:off={!p.registered}>
      <div class="proc-top">
        <span class="proc-name">{p.name}</span>
        <span class="proc-ver">{p.version}</span>
        <span class="proc-cov">{p.covered}/{p.total}</span>
      </div>
      <div class="bar">
        <i style="width:{p.total ? Math.round((100 * p.covered) / p.total) : 0}%"></i>
      </div>
      <div class="proc-req">
        {#if !p.registered}
          replaced — results kept from before a settings change, reused if you switch back
        {:else if p.requires.length}
          needs {p.requires.join(', ')}
        {:else}
          runs on raw content
        {/if}
      </div>
    </div>
  {/each}
</div>

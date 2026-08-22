<script lang="ts">
  import type { DocumentRow } from '../lib/api';
  import { ago, splitPath } from '../lib/format';

  let {
    documents,
    selected,
    hasSources,
    onopen,
  }: {
    documents: DocumentRow[];
    selected: string | null;
    hasSources: boolean;
    onopen: (id: string) => void;
  } = $props();
</script>

<div class="scroll">
  <table>
    <thead>
      <tr>
        <th>Document</th><th>Current path</th><th>Source</th>
        <th class="num">Ver</th><th class="num">Paths</th><th class="num">Artifacts</th>
        <th>State</th><th>Last seen</th>
      </tr>
    </thead>
    <tbody>
      {#if !documents.length}
        <tr>
          <td colspan="8">
            <div class="empty">
              {hasSources
                ? 'Nothing tracked yet. Use “Scan now” on a source to index it.'
                : 'Nothing tracked yet. Add a source first, then scan it.'}
            </div>
          </td>
        </tr>
      {/if}
      {#each documents as d (d.document_id)}
        {@const parts = splitPath(d.path)}
        <tr
          tabindex="0"
          class:sel={selected === d.document_id}
          onclick={() => onopen(d.document_id)}
          onkeydown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              onopen(d.document_id);
            }
          }}
        >
          <td class="docid">{d.document_id.slice(0, 8)}</td>
          <td class="pathcell" class:gone={d.status === 'deleted'} title={d.path}>
            <span class="dir">{parts[0]}</span>{parts[1]}
          </td>
          <td>{d.source_id}</td>
          <td class="num">{d.versions}</td>
          <td class="num">{d.locations}</td>
          <td class="num">{d.artifacts}</td>
          <td>
            <span class="chip {d.status === 'deleted' ? 'c-gone' : 'c-reuse'}">
              {d.status === 'deleted' ? 'tombstoned' : 'active'}
            </span>
          </td>
          <td title={d.last_seen_at ?? ''}>{ago(d.last_seen_at)}</td>
        </tr>
      {/each}
    </tbody>
  </table>
</div>

<script lang="ts">
  /**
   * The identity spine: one document_id, with every path, version, artifact
   * and event hanging off it. This is the whole argument of the system in one
   * view — the id at the top never changes while everything below it churns.
   */
  import type { DocumentDetail } from '../lib/api';
  type Detail = DocumentDetail;
  import { ago, bytes, stamp } from '../lib/format';
  import { costOf, labelOf } from '../lib/cost';

  let { doc }: { doc: DocumentDetail } = $props();

  // Older APIs did not send `current`; treat a missing flag as current.
  const current = $derived(doc.artifacts.filter((a) => a.current !== false));
  const superseded = $derived(doc.artifacts.filter((a) => a.current === false));

  function why(detail: Record<string, unknown> | null): string | null {
    if (!detail) return null;
    if (typeof detail.cause === 'string') return detail.cause;
    if (detail.tombstone) return 'source object disappeared';
    if (detail.processing === 'reusable') return 'identical content already processed';
    return null;
  }
</script>

<div class="sect">
  <div class="sect-h">Identity</div>
  <dl class="kv">
    <dt>state</dt>
    <dd>
      {doc.status === 'deleted'
        ? 'tombstoned — record and intelligence retained'
        : 'active'}
    </dd>
    <dt>first seen</dt><dd>{stamp(doc.first_seen_at)}</dd>
    <dt>last seen</dt><dd>{stamp(doc.last_seen_at)}</dd>
    {#if doc.deleted_at}<dt>deleted</dt><dd>{stamp(doc.deleted_at)}</dd>{/if}
    <dt>paths held</dt><dd>{doc.locations.length}</dd>
    <dt>content states</dt><dd>{doc.versions.length}</dd>
  </dl>
</div>

<div class="sect">
  <div class="sect-h">What happened to this document</div>
  <div class="spine">
    {#each doc.events.slice().reverse() as e, i (i)}
      {@const cost = costOf(e.event_type)}
      <div class="node n-{cost}">
        <div class="node-top">
          <span class="chip c-{cost}">{labelOf(e.event_type)}</span>
          <span class="node-when" title={e.occurred_at ?? ''}>{ago(e.occurred_at)}</span>
        </div>
        <div class="node-body">
          {#if e.previous_path && e.path}
            {e.previous_path}<span class="arrow">&nbsp;&nbsp;→&nbsp;&nbsp;</span>{e.path}
          {:else}
            {e.path || e.previous_path || ''}
          {/if}
        </div>
        {#if why(e.detail)}<div class="proc-req">{why(e.detail)}</div>{/if}
      </div>
    {/each}
  </div>
</div>

<div class="sect">
  <div class="sect-h">Every path it has had</div>
  <table class="rows">
    <tbody>
      {#each doc.locations as l (l.path + l.valid_from)}
        <tr>
          <td class={l.is_current ? 'cur' : ''}>{l.path}</td>
          <td class="hash">
            {l.is_current ? 'current' : `until ${l.valid_to ? stamp(l.valid_to) : ''}`}
          </td>
        </tr>
      {/each}
    </tbody>
  </table>
</div>

<div class="sect">
  <div class="sect-h">Content versions</div>
  <table class="rows">
    <tbody>
      {#each doc.versions as v (v.version_id)}
        <tr>
          <td class={v.is_current ? 'cur' : ''}>v{v.sequence}</td>
          <td class="hash">{v.content_hash.slice(0, 16)}</td>
          <td>{bytes(v.size)}</td>
          <td class="hash">{v.is_current ? 'current' : ''}</td>
        </tr>
      {/each}
    </tbody>
  </table>
</div>

{#snippet artifact(a: Detail['artifacts'][number])}
  <div class="art">
    <div class="art-top">
      <span class="art-name">{a.artifact_type}</span>
      <span class="art-proc">{a.processor}@{a.processor_version}</span>
      <span class="art-proc">keyed on {a.content_hash.slice(0, 12)}</span>
    </div>
    <pre>{JSON.stringify(a.data, null, 2)}</pre>
  </div>
{/snippet}

<div class="sect">
  <div class="sect-h">Derived intelligence ({current.length})</div>
  {#if !doc.artifacts.length}
    <div class="proc-req">Nothing derived yet.</div>
  {:else if !current.length}
    <div class="proc-req">Nothing derived with the current settings yet. The next scan fills it in.</div>
  {/if}
  <!-- Reached through the content hash, not the document: identical bytes in
       two sources share one artifact. Keyed by the artifact's own id: several
       can share a processor and type (one summary per extractor ever used). -->
  {#each current as a (a.id)}{@render artifact(a)}{/each}

  {#if superseded.length}
    <details class="superseded">
      <summary>
        {superseded.length} earlier {superseded.length === 1 ? 'result' : 'results'}, kept from
        before a settings change
      </summary>
      <div class="proc-req">
        Not used now. Kept so that switching back costs nothing; nothing kb derives is deleted.
      </div>
      {#each superseded as a (a.id)}{@render artifact(a)}{/each}
    </details>
  {/if}
</div>

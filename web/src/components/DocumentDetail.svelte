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

  /** Pages of extracted text. Older artifacts may only carry `text`. */
  function pagesOf(data: Record<string, unknown>): string[] {
    if (Array.isArray(data.pages)) return data.pages.map((p) => String(p ?? ''));
    return typeof data.text === 'string' && data.text ? [data.text] : [];
  }

  /** Display only: docling marks where a picture was with an HTML comment. */
  function readable(text: string): string {
    return text.replace(/<!--\s*image\s*-->/g, '[image]').replace(/\n{3,}/g, '\n\n');
  }

  /** How page text is shown: rendered markdown, or exactly what was extracted. */
  let textView = $state<'preview' | 'text'>('preview');

  // The markdown renderer is loaded on first use rather than with the page: it
  // is most of the bundle, and only this drawer needs it. Until it arrives the
  // page shows as text.
  let renderMarkdown = $state<((text: string) => string) | null>(null);
  $effect(() => {
    import('../lib/markdown').then((m) => (renderMarkdown = m.renderMarkdown));
  });

  function methodLabel(method: unknown): string {
    if (method === 'docling') return 'read by docling';
    if (method === 'decode') return 'plain text, read directly';
    return 'plain text';
  }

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
  {@const data = (a.data ?? {}) as Record<string, unknown>}
  <div class="art">
    <div class="art-top">
      <span class="art-name">{a.artifact_type}</span>
      <span class="art-proc">{a.processor}@{a.processor_version}</span>
      <span class="art-proc">keyed on {a.content_hash.slice(0, 12)}</span>
    </div>

    {#if a.artifact_type === 'extracted_text'}
      {@const pages = pagesOf(data)}
      <div class="art-facts">
        {#if data.supported === false}
          <span class="bad">No text: {String(data.reason ?? 'this format is not read')}</span>
        {:else}
          <span>{methodLabel(data.method)}</span>
          <span>{pages.length} {pages.length === 1 ? 'page' : 'pages'}</span>
          <span>{Number(data.chars ?? 0).toLocaleString()} characters</span>
          {#if data.status === 'partial_success'}<span class="warn">partly converted</span>{/if}
          <span class="view-switch" role="group" aria-label="Show page text as">
            <button class:on={textView === 'preview'} aria-pressed={textView === 'preview'}
              onclick={() => (textView = 'preview')}>Preview</button>
            <button class:on={textView === 'text'} aria-pressed={textView === 'text'}
              onclick={() => (textView = 'text')}>Text</button>
          </span>
        {/if}
      </div>
      {#each pages as text, i (i)}
        <details class="page" open={i === 0}>
          <summary>Page {i + 1}{pages.length > 1 ? ` of ${pages.length}` : ''}</summary>
          {#if text.trim() && textView === 'preview' && renderMarkdown}
            <!-- Safe to insert: renderMarkdown escapes all raw HTML and refuses
                 script and data links (see lib/markdown.ts). -->
            <div class="page-md">{@html renderMarkdown(text)}</div>
          {:else if text.trim()}
            <div class="page-text">{readable(text)}</div>
          {:else}
            <div class="proc-req">No text on this page.</div>
          {/if}
        </details>
      {/each}
    {:else}
      <dl class="art-fields">
        {#each Object.entries(data) as [key, value] (key)}
          <dt>{key.replace(/_/g, ' ')}</dt>
          {#if typeof value === 'string'}
            <dd class="page-text">{value || '—'}</dd>
          {:else if typeof value === 'number' || typeof value === 'boolean' || value === null}
            <dd>{value === null ? '—' : String(value)}</dd>
          {:else}
            <dd><pre>{JSON.stringify(value, null, 2)}</pre></dd>
          {/if}
        {/each}
      </dl>
    {/if}

    <details class="raw">
      <summary>Raw data</summary>
      <pre>{JSON.stringify(a.data, null, 2)}</pre>
    </details>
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

<script lang="ts">
  import type { Source } from '../lib/api';
  import { api } from '../lib/api';
  import { ago } from '../lib/format';
  import { behaviour, CAPABILITY_CHIPS, tierNote } from '../lib/behaviour';
  import { toast } from '../lib/toast.svelte';

  let {
    source,
    onedit,
    onchanged,
  }: { source: Source; onedit: (s: Source) => void; onchanged: () => Promise<void> } = $props();

  const caps = $derived(source.capabilities ?? {});
  const delta = $derived(!!caps.change_feed);
  const settings = $derived(
    Object.entries(source.config ?? {}).filter(([k]) => !/_ref$/.test(k)),
  );

  let scanning = $state(false);

  async function scan() {
    scanning = true;
    try {
      const r = await api.sync(source.id);
      const counts = Object.entries(r.counts ?? {});
      const what = counts.length
        ? counts.map(([k, v]) => `${v} ${k.replace(/^Document/, '').toLowerCase()}`).join(', ')
        : 'nothing changed';
      // Say when a pass picked up after an interrupted one. On a large corpus
      // this is the difference between "it resumed" and "it started over",
      // and there is no other way to tell from the outside.
      const carried = [
        r.hashes_reused ? `${r.hashes_reused} already hashed` : '',
        r.backfilled ? `${r.backfilled} processed from an earlier pass` : '',
      ].filter(Boolean);
      toast(
        `${source.id}: ${what}` + (carried.length ? ` · resumed: ${carried.join(', ')}` : '.'),
      );
      await onchanged();
    } catch (e) {
      toast((e as Error).message, 'bad');
    } finally {
      scanning = false;
    }
  }

  async function remove() {
    const tracked = source.documents_active || 0;
    const warn = tracked
      ? `Delete "${source.id}"?\n\nIt tracks ${tracked} document(s). They will be tombstoned — ` +
        'their history and derived work are kept, because artifacts belong to content, ' +
        'not to a source. Nothing is deleted in the provider.'
      : `Delete "${source.id}"? It tracks no documents.`;
    if (!confirm(warn)) return;
    try {
      const r = await api.deleteSource(source.id, tracked > 0);
      toast(
        `Removed ${source.id}` +
          (r.tombstoned_documents ? `. ${r.tombstoned_documents} document(s) tombstoned.` : '.'),
      );
      await onchanged();
    } catch (e) {
      toast((e as Error).message, 'bad');
    }
  }

  async function edit() {
    try {
      // Refetch: the card was rendered from the list payload, and the form
      // needs the credential presence flags for this one source.
      onedit(await api.source(source.id));
    } catch (e) {
      toast((e as Error).message, 'bad');
    }
  }
</script>

<div class="src">
  <div class="src-top">
    <span class="src-id">{source.id}</span>
    <span class="src-kind">{source.kind}</span>
    <span
      class="mode {delta ? 'mode-delta' : 'mode-scan'}"
      title={delta
        ? 'This provider reports what changed since the last cursor, so a sync reads only the difference.'
        : 'This provider has no change feed, so every sync re-lists the whole tree and deletions are found by comparing against the register.'}
    >{delta ? 'Delta sync' : 'Full scan'}</span>
  </div>

  <div class="caps">
    {#each CAPABILITY_CHIPS as chip (chip.key)}
      {@const on = !!caps[chip.key]}
      <span class="cap" class:on title={on ? chip.on : chip.off}>{chip.label}</span>
    {/each}
  </div>

  <div class="behaviour">
    {#each behaviour(caps).slice(0, 2) as b (b.key)}
      <div class="beh" class:warn={b.warn}><b>{b.key}</b><span>{b.text}</span></div>
    {/each}
  </div>

  <dl class="vitals">
    <dt>last sync</dt>
    <dd class={source.last_synced_at ? '' : 'stale'}>
      {source.last_synced_at ? ago(source.last_synced_at) : 'never'}
    </dd>
    <dt>cursor</dt>
    <dd>
      {source.has_cursor
        ? Object.keys(source.cursor).join(', ') || 'held'
        : 'none — next sync is a full crawl'}
    </dd>
    <dt>tracking</dt>
    <dd>{source.documents_active} active · {source.documents_tombstoned} tombstoned</dd>
  </dl>

  {#each source.credentials ?? [] as c (c.key)}
    <div
      class="cred"
      title={c.present
        ? 'The referenced secret is available to this process. Its value is never stored or shown.'
        : 'This source references a secret that is not present, so sync will fail.'}
    >
      <i class="dot" class:on={c.present}></i>
      <span class="cred-key">{c.key.replace(/_ref$/, '')}:</span>
      <span>{c.ref}</span>
      <span class="cred-key">{c.present ? 'resolves' : 'not set'}</span>
    </div>
  {/each}

  {#if settings.length}
    <details class="cfg">
      <summary>Connection settings</summary>
      <dl class="kv">
        {#each settings as [k, v] (k)}
          <dt>{k.replace(/_/g, ' ')}</dt>
          <dd>{Array.isArray(v) ? v.join(', ') : String(v)}</dd>
        {/each}
        <dt>capability tier</dt>
        <dd>{source.tier ?? '?'} of 3 — {tierNote(source.tier)}</dd>
      </dl>
    </details>
  {/if}

  {#if (source.inline_secrets ?? []).length}
    <div class="notice">
      Secret stored inline in config: {source.inline_secrets.join(', ')}. Move it to a reference
      such as env:KB_SECRET so it stays out of the database and backups.
    </div>
  {/if}

  <div class="src-act">
    <button class={scanning ? 'busy' : ''} disabled={scanning} onclick={scan}>
      {scanning ? 'Scanning…' : 'Scan now'}
    </button>
    <button onclick={edit}>Edit</button>
    <button class="danger" onclick={remove}>Delete</button>
  </div>
</div>

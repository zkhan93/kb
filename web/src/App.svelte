<script lang="ts">
  import type { DocumentDetail as Detail, DocumentRow, Kind, Overview, Processor, Source } from './lib/api';
  import { api, ApiError, token } from './lib/api';
  import { splitPath } from './lib/format';
  import { toast } from './lib/toast.svelte';

  import StatStrip from './components/StatStrip.svelte';
  import SourceCard from './components/SourceCard.svelte';
  import SourceForm from './components/SourceForm.svelte';
  import ExtractionSettings from './components/ExtractionSettings.svelte';
  import ProcessorGrid from './components/ProcessorGrid.svelte';
  import DocumentTable from './components/DocumentTable.svelte';
  import DocumentDetail from './components/DocumentDetail.svelte';
  import Drawer from './components/Drawer.svelte';
  import Toast from './components/Toast.svelte';

  let overview = $state<Overview | null>(null);
  let sources = $state<Source[]>([]);
  let processors = $state<Processor[]>([]);
  let contentObjects = $state(0);
  let documents = $state<DocumentRow[]>([]);
  let matched = $state(0);
  let fatal = $state<string | null>(null);

  let q = $state('');
  let fSource = $state('');
  let fStatus = $state('');

  let selected = $state<string | null>(null);
  let detail = $state<Detail | null>(null);

  let kinds = $state<Kind[] | null>(null);
  let configuring = $state(false);
  let settingsOpen = $state(false);
  let editing = $state<Source | null>(null);

  async function loadDocs() {
    const r = await api.documents({ source: fSource, status: fStatus, q: q.trim() });
    documents = r.documents;
    matched = r.matched;
  }

  async function refresh() {
    try {
      const [o, s, p] = await Promise.all([api.overview(), api.sources(), api.processors()]);
      overview = o;
      sources = s.sources;
      processors = p.processors;
      contentObjects = p.content_objects;
      await loadDocs();
      fatal = null;
    } catch (e) {
      // A 401 is a configuration answer, not an outage: the API was started
      // with a token and this browser does not have it.
      fatal =
        e instanceof ApiError && e.status === 401
          ? 'This API requires a bearer token. Add it below to continue.'
          : `Cannot reach the API: ${(e as Error).message}`;
    }
  }

  // Debounced path filter: typing should not issue a request per keystroke.
  let timer: ReturnType<typeof setTimeout>;
  function onFilter() {
    clearTimeout(timer);
    timer = setTimeout(() => loadDocs().catch((e) => toast((e as Error).message, 'bad')), 160);
  }

  async function openDoc(id: string) {
    selected = id;
    try {
      detail = await api.document(id);
    } catch (e) {
      toast((e as Error).message, 'bad');
      selected = null;
    }
  }

  function closeDoc() {
    selected = null;
    detail = null;
  }

  async function openConfig(source: Source | null) {
    try {
      if (!kinds) kinds = (await api.kinds()).kinds;
      editing = source;
      configuring = true;
    } catch (e) {
      toast((e as Error).message, 'bad');
    }
  }

  function closeConfig() {
    configuring = false;
    editing = null;
  }

  function toggleTheme() {
    const root = document.documentElement;
    const cur = root.getAttribute('data-theme');
    const next =
      cur === 'dark'
        ? 'light'
        : cur === 'light'
          ? 'dark'
          : matchMedia('(prefers-color-scheme:dark)').matches
            ? 'light'
            : 'dark';
    root.setAttribute('data-theme', next);
    localStorage.setItem('kb.theme', next);
  }

  let tokenInput = $state('');
  async function useToken() {
    token.set(tokenInput.trim() || null);
    tokenInput = '';
    await refresh();
  }

  $effect(() => {
    const saved = localStorage.getItem('kb.theme');
    if (saved) document.documentElement.setAttribute('data-theme', saved);
    refresh();
  });

  const scrimOpen = $derived(!!selected || configuring || settingsOpen);
  const titleParts = $derived(splitPath(detail?.path));
</script>

<svelte:window
  onkeydown={(e) => {
    if (e.key === 'Escape') {
      closeDoc();
      closeConfig();
      settingsOpen = false;
    }
  }}
/>

<header class="masthead">
  <div class="masthead-in">
    <div class="wordmark">kb<span>/</span>register</div>
    <div class="tagline">Document identity across providers</div>
    <div class="masthead-actions">
      <button onclick={toggleTheme} title="Switch between light and dark">Theme</button>
      <button onclick={() => openConfig(null)}>Add source</button>
      <button onclick={() => (settingsOpen = true)}>Settings</button>
      <button onclick={refresh}>Refresh</button>
    </div>
  </div>
</header>

<main class="ledger">
  {#if fatal}
    <section class="pane">
      <div class="pane-hd"><span class="pane-ttl">Not connected</span></div>
      <div class="fail">{fatal}</div>
      <div class="filters">
        <input
          type="search"
          bind:value={tokenInput}
          placeholder="Bearer token (only if the API was started with one)"
          aria-label="Bearer token"
        />
        <button onclick={useToken}>Connect</button>
      </div>
    </section>
  {/if}

  <StatStrip {overview} />

  <div class="cols">
    <div>
      <section class="pane">
        <div class="pane-hd">
          <span class="pane-ttl">Connected sources</span>
          <span class="pane-sub">{sources.length ? `${sources.length} configured` : ''}</span>
        </div>
        {#if !sources.length}
          <div class="empty">
            No sources yet.
            <button class="linky" onclick={() => openConfig(null)}>Add a source</button>
            — a local folder, or a Nextcloud/OpenCloud share over WebDAV.
          </div>
        {:else}
          {#each sources as s (s.id)}
            <SourceCard source={s} onedit={(src) => openConfig(src)} onchanged={refresh} />
          {/each}
        {/if}
      </section>
    </div>

    <div>
      <section class="pane">
        <div class="pane-hd">
          <span class="pane-ttl">Processing pipeline</span>
          <span class="pane-sub">{contentObjects ? `${contentObjects} content objects` : ''}</span>
        </div>
        <ProcessorGrid {processors} />
      </section>

      <section class="pane">
        <div class="pane-hd">
          <span class="pane-ttl">Tracked documents</span>
          <span class="pane-sub">{matched} {matched === 1 ? 'document' : 'documents'}</span>
        </div>
        <div class="filters">
          <input
            type="search"
            bind:value={q}
            oninput={onFilter}
            placeholder="Filter by path"
            aria-label="Filter by path"
          />
          <select bind:value={fSource} onchange={() => loadDocs()} aria-label="Source">
            <option value="">All sources</option>
            {#each sources as s (s.id)}<option value={s.id}>{s.id}</option>{/each}
          </select>
          <select bind:value={fStatus} onchange={() => loadDocs()} aria-label="State">
            <option value="">Active and tombstoned</option>
            <option value="active">Active only</option>
            <option value="deleted">Tombstoned only</option>
          </select>
        </div>

        <DocumentTable {documents} {selected} hasSources={sources.length > 0} onopen={openDoc} />

        <div class="legend">
          <span><b>Event colour shows cost.</b></span>
          <span><i class="swatch" style="background:var(--cost-work)"></i>Content changed — processors ran</span>
          <span><i class="swatch" style="background:var(--cost-free)"></i>Renamed or moved — bookkeeping only</span>
          <span><i class="swatch" style="background:var(--cost-reuse)"></i>Restored or deduplicated — work reused</span>
          <span><i class="swatch" style="background:var(--cost-gone)"></i>Tombstoned — intelligence retained</span>
        </div>
      </section>
    </div>
  </div>
</main>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div
  class="scrim"
  class:open={scrimOpen}
  onclick={() => {
    closeDoc();
    closeConfig();
    settingsOpen = false;
  }}
></div>

<Toast />

<Drawer
  open={configuring}
  label="Source configuration"
  title={editing ? `Edit ${editing.id}` : 'Add a source'}
  subtitle={editing
    ? 'Read-only against the provider. Nothing here can write to it.'
    : 'Read-only against the provider. Test before saving.'}
  onclose={closeConfig}
>
  {#if kinds}
    <SourceForm
      {kinds}
      {editing}
      onsaved={async () => {
        closeConfig();
        await refresh();
      }}
    />
  {/if}
</Drawer>

<Drawer
  open={settingsOpen}
  label="Settings"
  title="Text extraction"
  subtitle="Kept in kb and edited here — not in environment variables."
  onclose={() => (settingsOpen = false)}
>
  {#if settingsOpen}
    <ExtractionSettings onsaved={refresh} />
  {/if}
</Drawer>

<Drawer open={!!detail} label="Document detail" onclose={closeDoc}>
  {#snippet header()}
    <div>
      <div class="d-ttl">
        <span class="dir">{titleParts[0]}</span>{titleParts[1] || '(no current path)'}
      </div>
      <div class="d-sub">
        {detail?.document_id} · {detail?.source_id} ·
        {detail?.source_object_id ?? 'no provider id'}
      </div>
    </div>
  {/snippet}
  {#if detail}<DocumentDetail doc={detail} />{/if}
</Drawer>

<script lang="ts">
  /**
   * Schema-driven on purpose. Every field comes from /api/kinds, so adding a
   * connector adds a line to the factory's SCHEMA and this form grows a field
   * on its own. It is the one lesson ManifoldCF pays for daily: its connector
   * set effectively froze partly because each connector shipped its own
   * hand-written UI.
   *
   * Secrets go up under `secrets` and never come back down: the API has no
   * endpoint that returns one. An existing credential is reported only as
   * present, so the field says "stored" and a blank leaves it alone.
   */
  import type { CheckResult, Kind, Source, SourceBody } from '../lib/api';
  import { api } from '../lib/api';
  import { behaviour } from '../lib/behaviour';
  import { toast } from '../lib/toast.svelte';

  let {
    kinds,
    editing,
    onsaved,
  }: {
    kinds: Kind[];
    editing: Source | null;
    onsaved: () => Promise<void>;
  } = $props();

  const isRef = (k: string) => k.endsWith('_ref');
  const refBase = (k: string) => k.replace(/_ref$/, '');

  /* Seeded once from `editing`, on purpose. The drawer only renders its body
     while open, so every open mounts a fresh form — there is no stale instance
     to keep in sync, and a reactive re-seed here would fight the typist. */
  /* svelte-ignore state_referenced_locally */
  let id = $state(editing?.id ?? '');
  /* svelte-ignore state_referenced_locally */
  let kind = $state(editing?.kind ?? kinds[0]?.kind ?? '');
  /* svelte-ignore state_referenced_locally */
  let name = $state(editing?.name ?? '');
  let values = $state<Record<string, string>>({});
  let secrets = $state<Record<string, string>>({});
  let probe = $state<CheckResult | null>(null);
  let testing = $state(false);
  let saving = $state(false);

  const schema = $derived(kinds.find((k) => k.kind === kind)?.fields ?? {});
  const stored = $derived(new Set((editing?.credentials ?? []).map((c) => refBase(c.key))));

  /** Seed the plain fields from the source being edited, and reset when the
   *  kind changes — a webdav `url` means nothing to a local_folder. */
  $effect(() => {
    const config = (editing?.kind === kind && editing?.config) || {};
    const next: Record<string, string> = {};
    for (const [key, hint] of Object.entries(schema)) {
      if (isRef(key)) continue;
      const v = config[key];
      if (v !== undefined && v !== null) {
        next[key] = String(v);
        continue;
      }
      // An enum field with no value would bind to nothing and be omitted from
      // the payload, so the connector would silently get its own default
      // rather than the one the operator can see selected. Show the first
      // choice and mean it.
      next[key] = choicesFrom(hint)?.[0] ?? '';
    }
    values = next;
    secrets = {};
    probe = null;
  });

  /**
   * Pull the choices out of a schema hint like
   * "nextcloud | owncloud | opencloud | generic — generic has no stable file ids"
   * so an enum field renders as a select without the schema needing a type
   * system. A hint that is prose stays a free-text input.
   */
  function choicesFrom(hint: string): string[] | null {
    const head = String(hint).split('—')[0].trim();
    if (!head.includes('|')) return null;
    const parts = head.split('|').map((x) => x.trim()).filter(Boolean);
    return parts.length > 1 && parts.every((p) => /^[a-z0-9_-]+$/.test(p)) ? parts : null;
  }

  function body(): SourceBody {
    const config: Record<string, unknown> = {};
    for (const [k, raw] of Object.entries(values)) {
      const v = raw.trim();
      if (v === '') continue;
      config[k] = v === 'true' ? true : v === 'false' ? false : v;
    }
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(secrets)) if (v) out[k] = v;
    return { kind, name: name.trim() || undefined, config, secrets: out };
  }

  async function test() {
    testing = true;
    try {
      probe = await api.checkUnsaved(body());
    } catch (e) {
      probe = { ok: false, summary: (e as Error).message, capabilities: null };
    } finally {
      testing = false;
    }
  }

  async function save() {
    saving = true;
    try {
      if (editing) {
        await api.updateSource(editing.id, body());
        toast(`Saved ${editing.id}.`);
      } else {
        const trimmed = id.trim();
        if (!trimmed) throw new Error('an id is required');
        await api.createSource({ id: trimmed, ...body() });
        toast(`Added ${trimmed}. Nothing is indexed until you scan it.`);
      }
      await onsaved();
    } catch (e) {
      toast((e as Error).message, 'bad');
    } finally {
      saving = false;
    }
  }
</script>

<div class="cfg">
  <div class="cfg-note">
    The source is never modified. This platform only reads, and keeps its own record of what it
    saw — so a rename in the provider costs nothing here.
  </div>

  <div class="fld">
    <label for="cfg-id">id</label>
    <input id="cfg-id" bind:value={id} disabled={!!editing} />
    <span class="hint">Lowercase letters, digits, dot, dash, underscore.</span>
  </div>

  <div class="fld">
    <label for="cfg-kind">kind</label>
    <select id="cfg-kind" bind:value={kind} disabled={!!editing}>
      {#each kinds as k (k.kind)}<option value={k.kind}>{k.kind}</option>{/each}
    </select>
    <span class="hint">
      {editing
        ? 'The kind cannot change: the documents already tracked belong to this connector’s identity space.'
        : 'Which provider this source reads from.'}
    </span>
  </div>

  <div class="fld">
    <label for="cfg-name">name</label>
    <input id="cfg-name" bind:value={name} />
    <span class="hint">How it appears in the register.</span>
  </div>

  <div class="cfg">
    {#each Object.entries(schema) as [key, hint] (key)}
      {#if isRef(key)}
        {@const base = refBase(key)}
        {@const already = stored.has(base)}
        <div class="fld secret">
          <label for={`f-${key}`}>{base.replace(/_/g, ' ')}</label>
          <input
            id={`f-${key}`}
            type="password"
            autocomplete="new-password"
            placeholder={already ? '•••••••• stored' : ''}
            bind:value={secrets[base]}
          />
          <span class="hint">
            {already
              ? 'A credential is stored. Leave blank to keep it; type to replace it.'
              : hint}
          </span>
        </div>
      {:else}
        {@const choices = choicesFrom(hint)}
        <div class="fld">
          <label for={`f-${key}`}>{key.replace(/_/g, ' ')}</label>
          {#if choices}
            <select id={`f-${key}`} bind:value={values[key]}>
              {#each choices as c (c)}<option value={c}>{c}</option>{/each}
            </select>
          {:else}
            <input id={`f-${key}`} bind:value={values[key]} />
          {/if}
          <span class="hint">{hint}</span>
        </div>
      {/if}
    {/each}
  </div>

  <!-- The check result, said in the same plain language as the source cards:
       what this source will cost, and how identity will be resolved. -->
  <div class="probe" class:show={!!probe} class:good={probe?.ok} class:bad={probe && !probe.ok}>
    {#if probe}
      <span class="ttl">{probe.ok ? 'Reached the source' : 'Could not use this source'}</span>
      <span class="says">{probe.summary}</span>
      {#if probe.capabilities}
        <div class="behaviour">
          {#each behaviour(probe.capabilities) as b (b.key)}
            <div class="beh"><b>{b.key}</b><span>{b.text}</span></div>
          {/each}
        </div>
      {/if}
    {/if}
  </div>

  <div class="cfg-actions">
    <button disabled={testing} onclick={test}>{testing ? 'Testing…' : 'Test connection'}</button>
    <span class="spacer"></span>
    <button disabled={saving} onclick={save}>
      {saving ? 'Saving…' : editing ? 'Save changes' : 'Save source'}
    </button>
  </div>
</div>

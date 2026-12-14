<script lang="ts">
  /**
   * Where kb gets text from. Configuration lives in kb and is edited here, not
   * in environment variables: pointing kb at a different docling server is a
   * form submit, not a redeploy.
   *
   * The test runs from kb's side, not the browser's. That distinction is the
   * whole reason the localhost warning exists: inside a container, localhost
   * is the container.
   */
  import type { DoclingCheck, ExtractionSettings } from '../lib/api';
  import { api } from '../lib/api';
  import { toast } from '../lib/toast.svelte';

  let { onsaved }: { onsaved: () => Promise<void> } = $props();

  let loaded = $state<ExtractionSettings | null>(null);
  let enabled = $state(false);
  let url = $state('');
  let timeout = $state('600');
  let doOcr = $state(true);
  let forceOcr = $state(false);
  let ocrEngine = $state('easyocr');
  let tableMode = $state('fast');

  let probe = $state<DoclingCheck | null>(null);
  let testing = $state(false);
  let saving = $state(false);
  let failure = $state<string | null>(null);

  async function load() {
    try {
      const s = await api.extractionSettings();
      loaded = s;
      enabled = s.docling.enabled;
      url = s.docling.url;
      timeout = String(s.docling.timeout_seconds);
      doOcr = s.docling.options.do_ocr;
      forceOcr = s.docling.options.force_ocr;
      ocrEngine = s.docling.options.ocr_engine;
      tableMode = s.docling.options.table_mode;
    } catch (e) {
      failure = (e as Error).message;
    }
  }

  $effect(() => {
    load();
  });

  /** Options that change the extracted text — and so re-extract everything. */
  const optionsChanged = $derived(
    !!loaded &&
      (doOcr !== loaded.docling.options.do_ocr ||
        forceOcr !== loaded.docling.options.force_ocr ||
        ocrEngine !== loaded.docling.options.ocr_engine ||
        tableMode !== loaded.docling.options.table_mode ||
        enabled !== loaded.docling.enabled),
  );

  async function test() {
    testing = true;
    try {
      probe = await api.checkDocling(url.trim() || undefined);
    } catch (e) {
      probe = { ok: false, url, message: (e as Error).message };
    } finally {
      testing = false;
    }
  }

  async function save() {
    saving = true;
    try {
      loaded = await api.saveDocling({
        enabled,
        url: url.trim(),
        timeout_seconds: Number(timeout),
        options: {
          do_ocr: doOcr,
          force_ocr: forceOcr,
          ocr_engine: ocrEngine,
          table_mode: tableMode,
          pdf_backend: loaded?.docling.options.pdf_backend ?? 'dlparse_v4',
        },
      });
      toast(
        loaded.active === 'docling'
          ? 'Saved. The next scan extracts text through docling.'
          : 'Saved. Text extraction is the local decoder (plain text only).',
      );
      await onsaved();
    } catch (e) {
      toast((e as Error).message, 'bad');
    } finally {
      saving = false;
    }
  }
</script>

<div class="cfg">
  {#if failure}
    <div class="fail">{failure}</div>
  {:else if !loaded}
    <div class="cfg-note">Loading…</div>
  {:else}
    <div class="cfg-note">
      kb sends each file to a docling-serve you run, and keeps the page-structured text it returns.
      No models run inside kb. Plain-text files are read here and never sent.
      <br />
      Now extracting with:
      <b>{loaded.active === 'docling' ? `docling ${loaded.docling.server_version ?? ''}` : 'local decoder (plain text only)'}</b>
    </div>

    <div class="fld">
      <label for="dl-enabled">use docling</label>
      <select id="dl-enabled" bind:value={enabled}>
        <option value={false}>off — plain-text files only</option>
        <option value={true}>on — PDFs, office files, images</option>
      </select>
      <span class="hint">Off, a PDF is tracked but has no text.</span>
    </div>

    <div class="fld">
      <label for="dl-url">server URL</label>
      <input id="dl-url" bind:value={url} placeholder="http://host.docker.internal:5001" />
      <span class="hint">
        As kb sees it. If kb runs in Docker and docling on the same machine, use
        host.docker.internal rather than localhost. Moving the server re-extracts nothing.
      </span>
    </div>

    <div class="fld">
      <label for="dl-timeout">timeout (seconds)</label>
      <input id="dl-timeout" inputmode="numeric" bind:value={timeout} />
      <span class="hint">Per file. A long scanned PDF on CPU can take minutes.</span>
    </div>

    <div class="fld">
      <label for="dl-ocr">OCR</label>
      <select id="dl-ocr" bind:value={doOcr}>
        <option value={true}>on — read scanned pages and photos</option>
        <option value={false}>off — embedded text only</option>
      </select>
      <span class="hint">Born-digital PDFs never need it; scans do.</span>
    </div>

    <div class="fld">
      <label for="dl-force">force OCR</label>
      <select id="dl-force" bind:value={forceOcr}>
        <option value={false}>no — trust embedded text</option>
        <option value={true}>yes — OCR every page</option>
      </select>
      <span class="hint">Only for PDFs whose embedded text is garbage. Much slower.</span>
    </div>

    <div class="fld">
      <label for="dl-engine">OCR engine</label>
      <select id="dl-engine" bind:value={ocrEngine}>
        {#each loaded.choices.ocr_engine as c (c)}<option value={c}>{c}</option>{/each}
      </select>
      <span class="hint">Must be installed in your docling-serve image.</span>
    </div>

    <div class="fld">
      <label for="dl-table">tables</label>
      <select id="dl-table" bind:value={tableMode}>
        {#each loaded.choices.table_mode as c (c)}<option value={c}>{c}</option>{/each}
      </select>
      <span class="hint">Accurate rebuilds complex tables better, at more cost.</span>
    </div>

    {#if optionsChanged}
      <div class="cfg-note warn">
        Saving this changes how text is produced, so every document is re-extracted on the next scan.
      </div>
    {/if}

    <div class="probe" class:show={!!probe} class:good={probe?.ok} class:bad={probe && !probe.ok}>
      {#if probe}
        <span class="ttl">{probe.ok ? 'Reached docling' : 'Could not reach docling'}</span>
        <span class="says">{probe.message}</span>
      {/if}
    </div>

    <div class="cfg-actions">
      <button disabled={testing || !url.trim()} onclick={test}>
        {testing ? 'Testing…' : 'Test connection'}
      </button>
      <span class="spacer"></span>
      <button disabled={saving} onclick={save}>{saving ? 'Saving…' : 'Save settings'}</button>
    </div>
  {/if}
</div>

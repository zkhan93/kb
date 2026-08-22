# web — the kb inspector UI

A Vite + Svelte 5 application. It is a *client* of the kb API, not a part of it:
it reaches the platform only over `/api`, using the same public endpoints a
script or an MCP server would. Nothing here is generated from the Python
source, and nothing here can import it.

```
src/
  main.ts               mount
  App.svelte            the shell: layout, data loading, drawer state
  app.css               design tokens and every class name used below
  lib/
    api.ts              the only module that knows HTTP exists
    behaviour.ts        capabilities -> plain-language consequences
    cost.ts             event type -> cost class (the system's central idea)
    format.ts           bytes, relative time, path splitting
    toast.svelte.ts     one transient message at a time
  components/
    StatStrip.svelte    the corpus at a glance
    SourceCard.svelte   one configured source: capabilities, vitals, actions
    SourceForm.svelte   add/edit a source — fields generated from /api/kinds
    ProcessorGrid.svelte  registered processors and their coverage
    DocumentTable.svelte  the register
    DocumentDetail.svelte the identity spine for one document
    Drawer.svelte       right-hand panel
    Toast.svelte        the message
```

## Running it

From the repository root, `make dev` starts this app and the API together and
stops both with one Ctrl-C. That is the usual loop. Directly:

```bash
npm install
npm run dev      # http://localhost:5173, proxies /api to the Python process
npm run build    # -> dist/, which the Python process will serve at /
npm run check    # svelte-check; also runs as part of build
```

The proxy target defaults to `http://127.0.0.1:8000`; override with `KB_API`.

Node 20.19+ (see `.nvmrc` at the repository root).

## Two rules worth keeping

**Only relative `/api` URLs.** A hardcoded host works in development and breaks
the moment the bundle is served from anywhere else. `src/lib/api.ts` is the only
place a URL is built, and a test in `tests/test_web_serving.py` fails the build
if an absolute API URL appears anywhere in `src/`.

**No field lists by hand.** `SourceForm.svelte` generates its inputs from
`/api/kinds`, so adding a connector means adding a line to the factory's
`SCHEMA` — not editing this app. ManifoldCF's connector set effectively froze
partly because every connector shipped its own hand-written UI; that is a
mistake worth not making twice.

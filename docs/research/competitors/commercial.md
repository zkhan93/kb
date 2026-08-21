# Commercial / SaaS competitive survey

**Question:** is "connect to any store, keep durable file identity, enrich with local AI, self-hosted" a
solved commercial problem? Evidence from vendor docs, pricing pages, changelogs and funding
announcements. Everything below is cited; anything not verifiable from a primary source is marked
`unverified`.

Date of survey: **August 2026**.

---

## 1. Enterprise search platforms — Glean, Atolio

### 1.1 Glean

**Identity.** Glean is the only vendor in this whole survey that publishes an identity *contract*, and
it pushes the obligation onto the integrator. Indexing API, verbatim: *"The id should be stable,
meaning that the same document must keep the same id across uploads."*
And the fallback, which is the load-bearing detail: *"If an id is not provided, we use a hash of the
viewURL as the id"*
([developers.glean.com](https://developers.glean.com/api-info/indexing/getting-started/index-documents)).
A URL-hash identity breaks on rename or move. `viewURL` additionally *"must also match the urlRegex
specified while creating the datasource"* — so a file that moves across a URL namespace can break
ingestion outright.

For *native* connectors, moves are classified as updates rather than creations: *"These events include
creates (adds), updates (content/metadata/permissions), moves/renames, and deletes"*
([docs.glean.com/connectors/crawling-faq](https://docs.glean.com/connectors/crawling-faq)), and
*"Updates and deletes don't increase 'items synced'"*. **No Glean document states that derived work
(embeddings, verification state, activity edges) survives a rename or move** — `unverified`.
Glean's patents are about permission-aware ranking, not identity: US 11,593,409; US 11,790,104;
US 11,995,135 ([patents.justia.com](https://patents.justia.com/assignee/glean-technologies-inc)).

**Sync.** Webhooks + timestamp-diff crawls, *not* provider delta tokens. *"Glean performs an
incremental crawl of each connector every 24 hours"*; *"For connectors that don't provide deletion
notifications, stale content is identified and removed during the next scheduled full crawl"* — full
crawl intervals **6 hours to 28 days**
([crawling-faq](https://docs.glean.com/connectors/crawling-faq),
[crawling-and-learning](https://docs.glean.com/get-started/review/crawling-and-learning)).
Deletion events only exist for a named subset: *"such as SharePoint, Google Drive, Box, Slack, and
Confluence"*. At least one connector has **no incremental crawl at all** — Affinity is full-crawl only
([docs](https://docs.glean.com/connectors/native/affinity/)). Glean never names Graph `delta`,
Drive `changes.list`, or Dropbox cursors anywhere in its docs.

**History.** None. There is an `updated:` recency filter and `my:history` (your own views, 6-month cap)
([advanced-search-filter](https://docs.glean.com/user-guide/advanced/advanced-search-filter)) — no past
versions, no past locations. The full-crawl model actively *deletes* stale content.

**Self-hosting.** Two models, both cloud, both vendor-operated
([about-deployment](https://docs.glean.com/get-started/prepare/about-deployment)):
*"Glean Hosted"* — *"a true SaaS service, where you don't have any infrastructure responsibility"* (GCP);
and *"Customer Hosted"* — *"Glean deploys its tenant as a managed service in isolation within your own
cloud environment (GCP, AWS)"*. Even then *"Glean still operates in an isolated VPC controlled by
Glean"* ([cloud-prem](https://docs.glean.com/security/cloud-prem/)). Glean's internal term is
literally **"cloud-prem"**. There is a bridge for on-prem *sources*
([connecting-to-onprem-datasources](https://docs.glean.com/security/cloud-prem/gcp/connecting-to-onprem-datasources))
— on-prem data, cloud engine. **No on-prem. No air-gap. No customer-operated Kubernetes.**
Marketing claims Azure ([platform/security](https://www.glean.com/platform/security)); the deployment
doc lists only GCP and AWS — discrepancy, `unverified`. FedRAMP status `unverified` (Carahsoft reseller
listing exists: [carahsoft.com/glean](https://www.carahsoft.com/glean)).

**Price.** No list price. Vendr, from 174 analysed purchases / 55 handled deals:
*"Avg Contract Value: $98,890"*, range **$29,880–$208,897**, and *"Glean typically requires minimum user
commitments, often starting around 100–250 users"* ([vendr.com/marketplace/glean](https://www.vendr.com/marketplace/glean)).
The widely-circulated $45–50/user/mo + $15 AI add-on + 10%-of-ARR support figures all trace to
competitor SEO pages (gosearch, onyx, eesel, coworker) — **do not cite; `unverified`.**

**Data handling.** Content stays in the deployment; *retrieved chunks go to a frontier model*.
*"a RAG architecture that minimizes LLM data exposure"* — note "minimizes", not eliminates — and
*"Zero-retention agreements with model providers"*, i.e. a contractual not architectural control
([platform/security](https://www.glean.com/platform/security)). Model list: OpenAI, Gemini, Anthropic,
Amazon Nova, Glean's own Waldo, GLM via Fireworks/Baseten
([administration/llms](https://docs.glean.com/administration/llms)). BYOK exists but is cloud-locked:
*"provider access is limited to cloud-native providers because cross-cloud access is not supported"*,
and *"If your Glean deployment is hosted by Glean but uses a customer key for the Glean Assistant,
models from Vertex AI and Bedrock will not be available."* **No self-hosted / open-weights model option.**

**Connectors.** Marketing says *"275+ out-of-the-box connectors"*
([glean.com/connectors](https://www.glean.com/connectors)); Glean's own recruiting boilerplate says
*"With over 100 enterprise SaaS connectors"* ([careers](https://www.glean.com/careers)) — a 2.75x gap in
first-party copy. Three classes: Native, Push API (*"Ideal for custom applications, self-hosted
environments, or systems behind firewalls"*), Partner (*"Built and maintained by Glean technology
partners"*) ([connectors/about](https://docs.glean.com/connectors/about)). Maintenance-cost evidence:
Glean staffs a **management layer** on connectors — open req *"Tech Lead Manager, Connectors"*, Bangalore
([greenhouse](https://job-boards.greenhouse.io/gleanwork/jobs/4673225005)).

**Market.** Series F **$150M at $7.2B**, 10 Jun 2025, led by Wellington; *"Over 850 team members
worldwide"* ([glean.com/blog](https://www.glean.com/blog/glean-series-f-announcement)). ~**$768M** total
raised across 6 rounds ([sacra.com/c/glean](https://sacra.com/c/glean/)). ARR **$100M** (FY Jan-2025) →
**$200M** (Dec 2025) → **$300M** (reported, May 2026; aggregator-sourced, `unverified`)
([futurumgroup](https://futurumgroup.com/insights/glean-doubles-arr-to-200m-can-its-knowledge-graph-beat-copilot/)).
**No new priced round in 14 months despite ARR roughly tripling.**

### 1.2 Atolio — the closest thing to our quadrant

**Self-hosting: real, and documented, including air-gapped.**
*"Deploy Atolio in your own AWS, Azure, or GCP environment, or on-premises with Red Hat OpenShift"*
([atolio.com](https://atolio.com/)); *"The Atolio deployment and all of your data reside entirely
within your own AWS, Azure, or GCP environment, solely under your control"*
([atolio.com/security](https://atolio.com/security)); and explicitly
*"Deployment guides for Atolio on Kubernetes you operate yourself, on-premise or air-gapped, where you
supply the cluster and deploy Atolio with Helm"*
([docs.atolio.com/deployment/on-premise](https://docs.atolio.com/deployment/on-premise)).
Shipped, versioned software (docs at **v4.24**), not a managed service. AWS Marketplace: *"Atolio is
deployed entirely within your Amazon VPC using Amazon EKS, Amazon Route 53, and Amazon S3"*
([listing](https://aws.amazon.com/marketplace/pp/prodview-56ibsdbyszcvs)).
Via Carahsoft (26 Mar 2026): procurement *"whether on-premise, in a Government cloud or in air-gapped
Kubernetes deployments"* ([atolio.com/news](https://atolio.com/news)).

**Data handling — the strongest quote in this survey:** *"No indexed content or query data leaves your
infrastructure boundary to reach Atolio-operated systems"*, and *"All documents, metadata, embeddings,
and AI model outputs are processed and stored within your cloud perimeter"*
([security](https://atolio.com/security), [atolio.com](https://atolio.com/)). Models are the customer's:
*"Private Azure-hosted OpenAI, OpenAI (direct), Google Gemini, Anthropic Claude, AWS Bedrock,
watsonx.ai studio, as well as self-hosted / open-source models like Meta's Llama"*. Note the careful
scope of the no-egress claim: it says Atolio never sees the data, not that no third-party model API is
called. No SOC 2 / ISO mentioned anywhere on the security page — `unverified`.

**Sync.** A stronger architectural claim than Glean's: *"Each connector monitors its source system for
changes and propagates updates to the Atolio index on a rolling basis, without full re-crawls"*
([connectors](https://atolio.com/connectors)). Corroborated for Google by the OAuth scopes requested —
`drive.readonly` **and `drive.activity.readonly`** — with *"Content and updates are streamed as changes
are detected"* ([docs](https://docs.atolio.com/configure-sources/google/)). But no named delta
primitive, no per-connector intervals, no documented deletion detection — `unverified`.

**Identity and history: nothing published at all.** No document-ID contract, no rename/move semantics,
no version or prior-location surface anywhere on atolio.com or docs.atolio.com. No patents located.

**Price — a rare published number.** AWS Marketplace: 1-month contract, single dimension
*"Number of Monthly Users"*, **$10,000.00 per month** — read literally a **$120k/yr floor**
([listing](https://aws.amazon.com/marketplace/pp/prodview-56ibsdbyszcvs)). Connectors, ingest and LLM
search are included; **token usage is billed customer-to-model-provider, outside the Atolio contract** —
structurally different from Glean's bundled inference. A separate services listing bundles *"guided
deployment, guided configuration of connectors, and direct access to deployment engineers"*
([listing](https://aws.amazon.com/marketplace/pp/prodview-ryndqt4vyluvc)) — i.e. self-host carries a
real professional-services attach.

**Connectors: ~42 shipping** (48 listed, 6 "coming soon"), enumerated from
[atolio.com/connectors](https://atolio.com/connectors) — Atlassian, GitHub/GitLab/Linear, Drive/OneDrive/
SharePoint, Slack/Teams/Zoom/Zulip, Gmail/Outlook, Salesforce/HubSpot, Zendesk/ServiceNow, Notion,
Datadog/Gong, and four identity providers. Their own page under-claims at *"30+"*. Against Glean's
conservative first-party number that is ~2.5x behind; against the marketing number, ~6.5x.

**Market.** **$24M total, Series A announced 8 Sep 2025**, led by Translink with IBM Ventures and
Bloomberg Beta; *"has won multiple seven-figure contracts in the past three quarters alone"*
([BusinessWire](https://www.businesswire.com/news/home/20250908690068/en/Atolio-Raises-$24M-in-Total-Funding-to-Scale-Private-AI-Powered-Enterprise-Search)).
Founded 2019, same year as Glean. **~21 employees** ([CB Insights](https://www.cbinsights.com/company/atolio)).
Alive and accelerating: **$1.25M USAF SBIR Direct-to-Phase-II**, 1 Dec 2025
([news](https://atolio.com/news/atolio-awarded-1-25-million-us-air-force-sbir-direct-to-phase-ii-contract-to-advance-ai-powered-organizational-search-and-intelligence));
Carahsoft public-sector distribution Mar 2026; partners for sovereign EU (DataLounges), DoD/IC
air-gapped (Tomahawk), IBM sovereign AI.

**Capital/headcount asymmetry with Glean: ~32x and ~40x.** Atolio's only defensible wedge is the
deployment boundary — and it is a real one.

---

## 2. Connectors-as-a-service for RAG — LlamaCloud, Ragie, Graphlit, Carbon, Vectara

**Two of the five are dead or dying.** Carbon.ai was acquired by Perplexity and wound down;
Graphlit announced a wind-down in July 2026.

### 2.1 Identity — a gap of *silence*

- **Vectara is explicit, and the news is bad.** *"the file name is used as the document ID"* for raw
  file uploads, and the indexer *"does not support updates yet, so an error is returned when a different
  document is uploaded for the same document ID"*, returning 409 when *"a document already exists in the
  corpus with the same document ID, yet the contents ... are different"*
  ([file-upload API](https://docs.vectara.com/docs/1.0/rest-api/file-upload)). **A rename in the source
  produces a new document and orphans the old one.**
- **Ragie** dedups by external id — Airbyte's destination confirms you *"must supply an
  `external_id_field`"* ([airbyte docs](https://docs.airbyte.com/integrations/destinations/ragie)) — and
  the sync *"can detect new files, updated files, and deleted files"*; *"every time a document is synced
  by its connection, its metadata will be updated"*
  ([docs.ragie.ai/docs/connections](https://docs.ragie.ai/docs/connections)). It has one genuinely
  relevant primitive, **Metadata Overlays**, which *"ensure that modifications to metadata are not
  overwritten by future connection syncs."* **Rename and move: not documented.**
- **Graphlit** identified everything by GUID and claimed cross-source dedup (*"Same file in Slack and
  Drive = one copy in your knowledge base"*), with the sharpest deletion semantics in the set: **Archive**
  mode *"preserve[s] ingested content even if the source deletes it"* vs **Mirror** which
  *"synchronize[s] with the source, including deletions"*
  ([feeds docs](https://docs.graphlit.dev/platform/feeds.md)). Rename/move: silent.
- **LlamaCloud: total silence.** The data-sources docs contain no mention of document ids, dedup,
  deletion detection, or rename/move
  ([data_sources](https://developers.llamaindex.ai/python/cloud/llamacloud/integrations/data_sources/)).
  The configured unit for Drive is a *folder ID* — itself move-fragile.

**No vendor in this set binds identity to a provider-native immutable file id.**

### 2.2 Sync — all polling, zero change tokens

- **Ragie:** *"Ragie performs a sync for all connections every 4 hours"* ([docs](https://docs.ragie.ai/docs/connections)).
- **LlamaCloud:** *"Only `no scheduled sync`, `6 hours`, `12 hours` and `24 hours` are available"*
  ([ui guide](https://developers.llamaindex.ai/python/cloud/llamacloud/guides/ui)) — and this guide now
  sits under a **"Deprecated"** nav section.
- **Graphlit:** best granularity — `schedulePolicy` recurrence, *"30 seconds to hours between checks"*.
- **Vectara:** **no managed connectors at all.** `vectara-ingest` is a self-run Docker crawler:
  *"designed to be used within a Docker container, so that a crawl job can be run anywhere"*, with
  *"an `incremental` mode that keeps the corpus in sync with the source while skipping unchanged work"*
  ([github.com/vectara/vectara-ingest](https://github.com/vectara/vectara-ingest)) — **content
  fingerprinting, not provider-id identity.**

Nobody documents Drive `changes.list` page tokens, Graph delta, or Dropbox cursors. Ragie's 4h and
LlamaCloud's 6h floors are hard freshness ceilings.

### 2.3 Version / location history

**Absent from all five as a product feature.** Graphlit retained *"Temporal context (when created, when
ingested)"* but published no version-retrieval API or prior-path record.

### 2.4 Self-hosting

- **LlamaCloud: genuinely strong, with one fatal caveat.** *"LlamaParse, LlamaExtract, and the complete
  LlamaCloud platform"* self-host by Helm on Kubernetes ≥1.28 across AWS/Azure/GCP with
  *"Full Web UI and API"* ([self_hosting](https://developers.llamaindex.ai/llamaparse/self_hosting/),
  [run-llama/helm-charts](https://github.com/run-llama/helm-charts)); gated to Enterprise plans with a
  license key. **It requires an OpenAI or Azure OpenAI key and calls out to OpenAI/Anthropic/Google —
  so it cannot be air-gapped.** No local/open-weights path.
- **Vectara: most flexible, priced accordingly** — published tiers, verbatim: *"SaaS: Starting at
  $100K/year"*, *"VPC: Starting at $250K/year"*, *"On-prem: Starting at $500K/year"*
  ([vectara.com/pricing](https://www.vectara.com/pricing)).
- **Ragie:** SaaS only ([pricing](https://www.ragie.ai/pricing)). `/security` 404s — no public trust
  centre, no published SOC 2, no sub-processor list, no documented model providers. Material enterprise
  gap; `unverified`.
- **Graphlit:** SaaS only; SDKs open source, platform closed.

**Category trap worth naming:** LlamaIndex-the-OSS-framework (MIT, LlamaHub loaders) is **not**
LlamaCloud, and `vectara-ingest` is not a managed connector service. Comparisons putting "LlamaHub 500+"
against "Ragie 18" are category errors.

### 2.5 Pricing

- **LlamaCloud** ([pricing](https://www.llamaindex.ai/pricing)): Free $0 (10K credits); Starter **$50/mo**
  (40K credits); Pro **$500/mo** (400K credits, PAYG to $5,000/mo); Enterprise custom with
  *"SaaS or Hybrid cloud deployment"*. *"1,000 credits = $1.25"*; *"Basic Parsing: as low as 1 credit"*
  per page, rising steeply for VLM parsing (exact per-mode table `unverified`).
- **Ragie** ([pricing](https://www.ragie.ai/pricing)): Free; Starter **$100/mo** (10k pages); Pro
  **$500/mo** (60k pages); overages **$0.02/page fast, $0.05 hi-res**, storage $0.002/page/mo. The
  standout: *"First connector is free, and then $250 per additional connector / month."* Ten sources =
  **$2,250/mo in connector tax alone**, before pages. Effective connector count ~17–18
  ([connectors](https://www.ragie.ai/connectors)); exact GA count `unverified`.
- **Graphlit** ([pricing](https://www.graphlit.com/pricing)): Hobby *"$49/month + usage"*, Starter
  *"$199/month + usage"*, Growth *"$999/month + usage"* — with *"SLA (coming soon)"* and
  *"SOC 2 (coming soon)"* that never shipped.
- **Vectara:** $100K/$250K/$500K per year, each including a *"Forward-Deployed AI Engineer"*. Any
  sub-$100K Vectara number is stale.

### 2.6 Data handling and models

- **LlamaCloud:** *"LlamaParse uses models from OpenAI, Anthropic, and Google."* BYO-key incl. Bedrock
  and Vertex; self-hosted uses your own object storage. **No local model path.**
- **Vectara:** owns the stack most fully — proprietary **Boomerang** retrieval and **Mockingbird**
  generative models, plus a stated **"Bring Your Own Model"** on all paid tiers. SOC 2 Type II + HIPAA
  ([Security at Vectara](https://www.vectara.com/legal/security-at-vectara)). FedRAMP applies to its
  underlying clouds, not to Vectara — do not repeat as a Vectara certification.
- **Ragie / Graphlit:** model providers and compliance posture not published — `unverified`.

### 2.7 Connector counts

**Graphlit 30+** (feeds: S3/Blob/GCS, SharePoint/OneDrive/Drive/Dropbox/Box, Slack/Teams/Discord/X,
Gmail/Outlook, Linear/Jira/GitHub, Notion/Intercom/Zendesk, web/RSS/podcast/YouTube/Reddit, calendars,
Fireflies/Fathom transcripts, Attio/Salesforce) — **built by a ~3-person company.**
**Ragie ~17–18. LlamaCloud exactly 9** managed sources (Azure Blob, Box, Confluence, File Upload, Drive,
Jira, OneDrive, S3, SharePoint). **Vectara: zero managed connectors**, ~10 self-run crawler types.

### 2.8 Market signal — consolidation is already happening here

- **Carbon.ai — dead.** Acquired by **Perplexity, announced 18 Dec 2024**
  ([TechCrunch](https://techcrunch.com/2024/12/18/perplexity-acquires-carbon-to-connect-ai-search-to-your-work-files/));
  standalone product wound down on a ~3-month clock; Ragie ran a poaching page at
  [ragie.ai/carbon](https://www.ragie.ai/carbon). The marketing domain still resolves — not a live product.
- **Graphlit — winding down, July 2026.** Founder Kirk Marple: *"After five years, I'm making the hard
  call to wind down Graphlit"* and *"What I couldn't do was turn that into a profitable, scalable
  business"*
  ([LinkedIn](https://www.linkedin.com/posts/kirkmarple_after-five-years-im-making-the-hard-call-activity-7479908273509294080-aBv9)).
  Formal [sunset page](https://www.graphlit.com/legal/sunset): *"Free-tier customers should export
  before August 1, 2026"*; *"After the applicable customer offboarding window closes, accounts and
  project data are scheduled for deletion."* And the best single line on RAG lock-in anywhere:
  *"Embeddings and vector indexes are model-specific, chunking-specific, index-specific, and not
  generally portable."* Raised ~$3.5–4M seed as Unstruk Data; ran at ~3 employees.
- **LlamaIndex — strongest.** $19M Series A, 4 Mar 2025, Norwest + Greylock
  ([PRNewswire](https://www.prnewswire.com/news-releases/llamaindex-secures-19-million-series-a-to-power-enterprise-grade-knowledge-agents-302390936.html));
  strategic minority investments from **Databricks Ventures and KPMG Ventures** (May 2025); ~105 staff
  Jun 2026 (Tracxn, `unverified`).
- **Ragie — quiet.** **$5.5M seed, 13 Aug 2024**, Craft Ventures (David Sacks wrote the memo)
  ([craftventures.com](https://www.craftventures.com/articles/why-we-invested-in-ragie)).
  **No follow-on round found as of Aug 2026** — two years on a seed.
- **Vectara — no acquisition; moved upmarket.** $28.5M seed (2023) + **$25M Series A, 16 Jul 2024**
  (FPV, Race Capital, Samsung Next)
  ([BusinessWire](https://www.businesswire.com/news/home/20240716489550/en/Vectara-Secures-%2425-Million-Series-A-Funding-to-Advance-the-Trustworthiness-of-Retrieval-Augmented-Generation-with-New-Mockingbird-LLM)).
  The 2025–26 story is repositioning to *"governed, grounded, auditable AI agents"* and a six-figure
  price floor, vacating the mid-market. Total-funding discrepancy ($53.5M disclosed vs $73.5M per
  Tracxn) `unverified`.

---

## 3. Hyperscalers — Microsoft Copilot connectors, Google Gemini Enterprise, Amazon Q/Kendra

**Three of the brief's premises turned out wrong and are corrected here:** Amazon **Q Business is also closed
to new customers**, not just Kendra; **Google Cloud Search has no retirement notice** (do not write
"retired"); and **Microsoft's connector index quotas are no longer published** at all.

### 3.1 Identity

**Microsoft — a developer-asserted opaque string with no immutability guarantee.**
`externalItem.id` is *"Developer-provided unique ID of the item within the containing externalConnection.
Must be alphanumeric and a maximum of 128 characters. Required."*
([API ref](https://learn.microsoft.com/en-us/graph/api/resources/externalconnectors-externalitem)).
The docs **never say "immutable"**; the burden is handed to the connector author: *"You can use the primary
key from your data source as the item ID or derive it from one or more fields"*
([manage-items](https://learn.microsoft.com/en-us/graph/connecting-external-content-manage-items)).
No ETag, no `If-Match`, no version field, **no rename/move/tombstone primitive anywhere in the API**.
There is also **no `delta` on external items** — connectors are push-only
([delta overview](https://learn.microsoft.com/en-us/graph/delta-query-overview)).
So a rename survives only if the connector's id derivation ignores name and path; path-keyed sources (file
shares, SharePoint Server, websites) produce **a new item plus an orphan**, and the orphan lingers until
*"items that aren't rediscovered during crawls for 28 days are automatically removed"*
([manage-connector](https://learn.microsoft.com/en-us/microsoft-365/copilot/connectors/manage-connector)).
Derived work does not survive a new id: `acl` is a required per-ingest property and `activities` is
*"a transient property… You can only write to this property"*. `url` is presentation metadata, and
*"URL changes take effect in Copilot results after the next scheduled full crawl."*

**Google — the legacy product was rigorous; the successor threw it away.**
Cloud Search had genuine optimistic concurrency: *"The indexing system stores the version from the
datasource as a byte string and compares the Item version in the index to the version of the queued Item
using lexical ordering. Cloud Search Indexing won't index or delete any queued item with a version value
that is less than or equal to the version of the currently indexed item"*
([items ref](https://developers.google.com/cloud-search/docs/reference/rest/v1/indexing.datasources.items)),
with versioned deletes and queue-flipping sweeps for deletion detection
([queues guide](https://developers.google.com/workspace/cloud-search/docs/guides/queues)).
**Vertex AI Search / Gemini Enterprise `Document` marks `id` and `name` "Immutable" but has no version
field and no ETag at all** — full property set `id, name, schemaId, content, structData, jsonData,
parentDocumentId, aclInfo, derivedStructData, indexTime, indexStatus`. **Last writer wins.** A clean
regression. And `autoGenerateIds` is worse: *"Document.ids are automatically generated based on the hash
of the payload, where IDs may not be consistent during multiple imports"* — content-hash identity that
duplicates on every edit. `reconciliationMode: FULL` *"Calculates diff and replaces the entire document
dataset."*
The one bright spot is upstream, not in the search layer: *"File IDs are stable throughout the life of the
file, even if the file name changes"*
([Drive about-files](https://developers.google.com/workspace/drive/api/guides/about-files)) — but path is
stored as ordinary mutable metadata (`containerName` / `structData`), so **a move overwrites the old
location with no record that it changed.**

**AWS — global uniqueness, path-derived in practice.**
*"A identifier of the document in the index. Note, each document ID must be unique per index. You cannot
create a data source to index your documents with their unique IDs and then use the `BatchPutDocument` API
to index the same documents, or vice versa"*
([Document.Id](https://docs.aws.amazon.com/kendra/latest/APIReference/API_Document.html)); and
*"Document IDs are global to an index and must be unique per index"*
([S3 connector](https://docs.aws.amazon.com/kendra/latest/dg/data-source-s3.html)). Upsert semantics for
`BatchPutDocument` are **not documented**. For S3 the natural key is the object key, so **a rename or move
is delete + insert**: new document, orphaned old one, derived work lost. AWS's answer is a blunt safety net
rather than identity continuity — *"If the number of documents to be deleted exceeds the configured
threshold percentage, the delete phase will be skipped"*
([connector concepts](https://docs.aws.amazon.com/amazonq/latest/qbusiness-ug/connector-concepts.html)).

### 3.2 Sync — incremental is systematically weaker than it sounds

**Microsoft states the limitation outright**
([Copilot connectors FAQ](https://learn.microsoft.com/en-us/microsoft-365/copilot/connectors/frequently-asked-questions)):
*"An incremental crawl: - Only updates items that changed since the last crawl. - **Doesn't handle
deletions, so items removed from the data source remain in the index.** - **Incremental crawls don't
currently support processing of updates to permissions.**"* Hence the instruction
*"Run full crawls periodically to maintain sync accuracy"*
([deployment-overview](https://learn.microsoft.com/en-us/microsoft-365/copilot/connectors/deployment-overview)).
And *"Some connectors don't support incremental crawls"* — **Microsoft publishes no per-connector crawl
matrix, which is itself a finding.** Verified full-crawl-only cases: Enterprise Websites
(*"Incremental crawl is only supported when the sitemap crawling option is selected"*) and Azure DevOps
work items (*"Group membership changes are reflected during full crawls"*). Crawls starve each other:
*"Only one category of crawl - scheduled or on-demand - can run on a connection at any time."*

**Google.** The Cloud Search SDK's "incremental" strategy still enumerates everything —
`ListingConnector` *"Scans the entire repository to determine the status of each item, then indexes only
new or updated items"*
([content connector guide](https://developers.google.com/workspace/cloud-search/docs/guides/content-connector));
the index is the checkpoint store, not a source change token. The real delta lives in Drive's changes API
(`changes.getStartPageToken`, `newStartPageToken`, `includeRemoved`
— [manage-changes](https://developers.google.com/workspace/drive/api/guides/manage-changes)).
Gemini Enterprise has a **30-minute floor**: `refreshInterval` *"The minimum is 30 minutes and maximum is
7 days"*; `incrementalRefreshInterval` defaults to 3h and is *"Applicable to only 3P connectors"*;
`syncMode: STREAMING` admits *"The streaming feature is not supported yet."* Real-time sync is 5
connectors, all preview (Jira Cloud, Confluence Cloud, OneDrive, SharePoint Online, ServiceNow)
([release notes](https://docs.cloud.google.com/gemini/enterprise/docs/release-notes)). ACLs sync on a
separate `identityRefreshInterval` of *"at least 30 minutes and at most 7 days"* — **permission
revocations can lag content by a week.** The customer's "sync since" control was **removed**.

**AWS has the cleanest published taxonomy and a naming trap.** Console modes: *"Full sync… New or
modified content sync… New, modified, or deleted content sync… Change log"*. But in the API,
**`FULL_CRAWL` means incremental** — *"`FORCED_FULL_CRAWL` to freshly index all content… `FULL_CRAWL` to
index only new, modified, and deleted content"*. And *"Available sync mode features vary across data source
connectors"* with, again, **no published matrix**. ACLs refresh only on crawl: *"To capture ACL changes…
re-sync your data source regularly."*

### 3.3 Version / location history — verified absent by schema enumeration

- **Microsoft:** `externalItem` has exactly four properties (`acl`, `content`, `id`, `properties`). No
  version, no eTag, no previous path. *"When an indexed user and tenant level document is updated, the
  changes are immediately indexed"* — overwrite, not append
  ([semantic index](https://learn.microsoft.com/en-us/microsoftsearch/semantic-index-for-copilot)),
  and on the same page *"Archived SharePoint Data | Not supported."* Near-miss to pre-empt: the Veeva
  Vault connector indexes *"version histories"* — that is a version-**label string** on the current item,
  not retrievable prior content.
- **Google:** all 29 version/revision matches in the entire Discovery Engine v1 discovery document refer
  to **Gemini model versions**, not documents. `parentDocumentId` *"Currently supports at most two level
  document hierarchy"* — it cannot even model a deep path, let alone its history.
- **AWS:** `_version` is *"An identifier for the specific version of a document"* — a facetable metadata
  string. No `as-of` parameter on Retrieval or Query. S3 object versioning is not traversed.
- **The source/search distinction the brief asked for, confirmed:** SharePoint version history
  ([overview](https://learn.microsoft.com/en-us/sharepoint/version-overview)) and Drive revisions
  (*"Purgeable revisions are typically preserved for 30 days"*) are **source-system** features that stop
  at the index boundary. You can ask Drive what a file looked like last week. **You cannot ask any of
  these three search layers what the index said last week, what the document's previous text was, or
  where the file used to live.** Time-travel retrieval and path lineage do not exist in this category.

### 3.4 Deployment — no customer-hosted index exists anywhere here

| | Index location | Customer-run component | Customer-hosted index? |
|---|---|---|---|
| Microsoft | M365 tenant region, Microsoft cloud | **Graph connector agent** (on-prem, Windows) | **No** |
| Google (Gemini Ent.) | Google Cloud (`global`/`us`/`eu`/5 in-country) | none — connectors are Google-run SaaS | **No** |
| Google (Cloud Search) | Google cloud | **Connector SDK on customer infra** | **No** |
| AWS | **Customer's own AWS account and region** | everything in-account | Closest of the three |

- Microsoft: *"When data enters the Microsoft cloud through the Copilot connectors platform, it's stored in
  the region where your Microsoft 365 tenant is located"*; *"Microsoft hosts the indexing pipeline in the
  cloud for most connectors."* The on-prem agent is a crawler, not an index — decisive quote:
  *"the agent crawls the data and communicates with the Microsoft 365 Copilot connector services to push
  data to the index. The data indexed through Microsoft 365 Copilot connectors is in the same location"*
  ([agent FAQ](https://learn.microsoft.com/en-us/microsoft-365/copilot/connectors/connector-agent-frequently-asked-questions)).
  Requirements: Windows, 8 cores, 16 GB RAM, *"40-GB Disk space for 5M items and 9GB/Million items after
  5M"*, **max 3 connections per agent**, *"Proxy authentication isn't supported"*, and reinstalling the
  agent means *"delete your connections and create new ones."*
- Google: Cloud Search's connector genuinely ran in-customer (*"A connector can be a separate program, a
  script that runs in its own process"*) but pushed to `cloudsearch.googleapis.com`. Gemini Enterprise
  reverses that — connectors are Google-run SaaS, which is why the schema exposes `staticIpAddresses`,
  `egressFqdns`, `privateConnectivityProjectId`. VPC-SC is a perimeter, not a customer index, and Google
  says the default is public: *"Gemini Enterprise applications are made publicly accessible to the public
  internet"*
  ([VPC-SC doc](https://docs.cloud.google.com/gemini/enterprise/docs/use-vpc-service-controls)).
  Residency also costs capability: choosing `us`/`eu` over `global` forfeits *"the latest model versions,
  and the most up-to-date features."*
- AWS is architecturally closest — the index is a regional resource in the customer's own account with
  customer KMS keys — but VPC config exists *"to index content stored in data sources running in your
  private cloud"*, not to relocate the index
  ([Kendra VPC](https://docs.aws.amazon.com/kendra/latest/dg/vpc-configuration.html)), and
  *"Not all Amazon Kendra data source connectors support Amazon VPC."*

### 3.5 Pricing

- **Microsoft:** Copilot enterprise add-on **$30/user/mo paid yearly** ($31.50 monthly); Copilot Business
  add-on **$18/user/mo** promotional against $21 list
  ([pricing](https://www.microsoft.com/en-us/microsoft-365-copilot/pricing)). Critically:
  *"**Indexing of synced connector data incurs no extra cost for tenants with Microsoft 365 licenses**"*
  and *"connector grounding in Copilot is included, and no extra charges apply. Advanced features such as
  semantic search require at least one Microsoft 365 Copilot license"*
  ([prerequisites](https://learn.microsoft.com/en-us/microsoft-365/copilot/connectors/prerequisites)).
  **The quota model the brief asked about is gone** — `microsoftsearch/licensing` now redirects to a
  numberless page; the 50M-items/tenant and 500-items/license figures are `unverified` and should not be
  cited. Live limits: **item size 30 MB** (*"typically 10% of the original file size… 30 MB translates to
  10,000 pages of parsed content"*), 128 schema properties, 100,000 external groups/tenant
  ([API limits](https://learn.microsoft.com/en-us/graph/connecting-external-content-api-limits)).
- **Google:** no pricing page exists (`gemini-enterprise/pricing` 404s). Product page: Business
  *"Starting at $21 USD per seat per month"* with *"25 GiB storage and data indexing per seat (pooled)"*,
  1–300 seats; Standard/Plus *"Starting at $30 USD per seat per month"*, up to 75 GiB/seat.
  **The security paywall is the story: CMEK, VPC-SC, data residency and HIPAA/FedRAMP High are
  Standard/Plus only**, and Business gets only *"select, segment-relevant connectors."* Underlying Agent
  Search PAYG: **$1.50/1,000 queries** Standard, **$4.00/1,000** Enterprise, **+$4.00/1,000** advanced
  generative answers, index storage ≈**$5.00/GB/month**, with *"A request or query is defined as any API
  call."* Subscription floor: *"Minimum monthly commitment: 1000 queries per minute (QPM) and 50 GB."*
- **AWS:** Q Business **Lite $3, Pro $20 per user/mo** — but the index bills hourly on top: Starter
  **$0.140/hr/unit**, Enterprise **$0.264/hr/unit**, each unit *"20,000 documents or 200 MB of extracted
  text, whichever comes first"* and *"100 hours of connector usage per month."* Kendra: GenAI Enterprise
  base index **$0.32/hr**; **Basic Enterprise base index $1.40/hr ≈ $1,022/month** before connector hours;
  connector charges **$30/index/month** (GenAI) or **$0.35/hr syncing + $1 per 1M documents scanned**
  (Basic) ([Kendra pricing](https://aws.amazon.com/kendra/pricing/)). The $3/$20 headline is misleading in
  isolation by an order of magnitude.

### 3.6 Data handling

- **Microsoft** is the strongest on paper for a confidential corpus *inside* M365: *"Data generated by
  indexing remains within your company's tenant"*, stored in *"an isolated and protected customer's tenant
  container"*, with connector data explicitly in scope; **Customer Key/BYOK supported** for the connector
  index (*"Microsoft doesn't have (or need) access to partner encryption keys"*), and three separate
  no-training commitments including *"Prompts, responses, and data accessed through Microsoft Graph aren't
  used to train foundation LLMs"*
  ([privacy](https://learn.microsoft.com/en-us/microsoft-365/copilot/microsoft-365-copilot-privacy)).
  Two cracks: inference roams — *"Microsoft Copilot calls to the LLM are routed to the closest data centers
  in the region, but also can call into other regions where capacity is available"*, and
  *"**Models provided by Anthropic as a subprocessor are currently excluded from the EU Data Boundary**"*;
  and classification does not inherit — *"External source systems might use proprietary or non-standard
  classification models that don't automatically map to Purview labels."*
- **Google:** strongest training restriction — *"Google won't use your data to train or fine-tune any
  AI/ML models without your prior permission or instruction"*
  ([data governance](https://cloud.google.com/vertex-ai/generative-ai/docs/data-governance)) — but
  **retention is not zero by default**: *"To achieve zero data retention, customers must take specific
  actions"*, and in-memory caching of *"inputs, outputs, and derived data"* with a 24-hour TTL is **on by
  default**. CMEK is *"not retroactive"* (*"Any app or data connector created prior to that will remain
  unprotected"*) and is Standard/Plus-only.
- **AWS:** the cleanest single sentence in the category — *"Amazon Q Business does not use customer data
  for service improvement or for improving underlying LLMs"*
  ([service improvement](https://docs.aws.amazon.com/amazonq/latest/qbusiness-ug/service-improvement.html)).
  CMK supported, with two sharp caveats: *"KMS keys are not supported for the Amazon Q Business Starter
  index"* and migrating to CMK means *"you will have to re-create your application environment."*
- **None of the three offers a customer-controlled or local model for the search layer.** Content is
  processed by vendor-hosted models in every case.

### 3.7 Connector counts — counted, not quoted

| Vendor | Counted (Aug 2026) | Vendor's own claim |
|---|---|---|
| Microsoft | **~85 unique Microsoft-built + ~147 partner listings ≈ 232 rows** | *"over 100 prebuilt connectors"* |
| Google Gemini Enterprise | **117 third-party = 19 GA + 98 preview** | none published |
| Google Cloud Search (legacy) | **105 = 8 Google + 97 partner** | — |
| AWS Q Business | **25** | — |
| AWS Kendra | **37 listed** | *"32 native connectors"* / *"43 enterprise sources"* |

Caveats that matter more than the headline: Microsoft's partner rows are *connector × publisher*
(Confluence Cloud alone from BA Insight, Accenture, RheinInsights and ServiceNow; BA Insight 49 rows,
Accenture 34), and *"these connectors are built and supported by partners, and support models vary."*
**Only 16% of Google's 117 are GA**, and the preview tail is consumer SaaS (AllTrails, Trivago, Viator,
Taskrabbit) — not systems of record; for legacy Cloud Search, *"The connectors in this Connector Directory
provided by third party partners are not provided by Google. Google makes no promises or commitments
about the performance, quality, or content."* **AWS's own three published counts (32, 37, 43) disagree
with each other**, and 11 of the 37 are database variants.

### 3.8 Status — AWS has effectively exited

- **Amazon Kendra:** *"we have made the decision to put Amazon Kendra into **Maintenance Mode, effective
  June 30, 2026**. As of this date, there is no new feature or capability development for the service, and
  **as of July 30, 2026, the service is no longer open to new customers**"*
  ([availability change](https://docs.aws.amazon.com/kendra/latest/dg/kendra-availability-change.html)).
  The recommended path is Bedrock Managed Knowledge Bases, and AWS publishes the cliff itself:
  **"Native connectors | Kendra: 32+ connectors | BMKB: 7 connectors."** Features needing workarounds per
  AWS: *"Query Suggestions, Faceted Search, Custom Synonyms, Spell Checking, Incremental Learning, and
  Custom Document Enrichment."*
- **Amazon Q Business:** *"**Amazon Q Business is no longer open to new customers.**… We recommend that
  customers migrate their Q Business applications… on Amazon Quick"*
  ([availability change](https://docs.aws.amazon.com/amazonq/latest/qbusiness-ug/qbusiness-availability-change.html)).
  The page carries **no date** — the widely-reported 31 Jul 2026 cutoff is `unverified`. Migration is
  "bring your own index" with hard limits (*"a maximum of two Amazon Q Business indexes per region, and
  this quota cannot be increased"*, *"Once indexes are selected and saved, they cannot be directly
  unselected"*) and an **AWS-admitted security regression**: *"In a non-IDC implementation, all Amazon
  Quick users automatically receive access to connected Q Business indexes… you lose the per-user and
  per-group access distinctions that Q Business enforced at the index level."* Connector gaps are pushed
  onto MCP, which *"cannot be used as knowledge base data sources for document indexing."*
- **Google:** the Agentspace rename is official and dated — release notes, **9 Oct 2025**:
  *"Gemini Enterprise: Google Agentspace is part of Gemini Enterprise — The Google Agentspace experience in
  the Google Cloud console and the default application is referred to as Gemini Enterprise."*
  A larger rebrand followed: **Vertex AI Search → "Agent Search on Gemini Enterprise Agent Platform"**
  ([name changes](https://docs.cloud.google.com/gemini-enterprise-agent-platform/vertex-ai-name-changes)).
  **Google Cloud Search has NO retirement notice** — API, SDK docs and connector directory are live
  (docs updated 22 Jul 2026). The citable fact is a redirect chain:
  `workspace.google.com/products/cloud-search/` → `cloud.google.com/products/agentspace/` →
  `cloud.google.com/gemini-enterprise`. Accurate wording: **operational, unmarketed, no formal EOL.**
- **Microsoft:** renamed twice, retired nothing. *"Microsoft 365 Copilot connectors (formerly Microsoft
  Graph connectors)"* (in-doc from ms.date 2024-11-07), then *"Microsoft 365 Copilot is now named Microsoft
  Copilot"* (2026-07-09). The agent kept the old name (`aka.ms/gca`, `GcaHostService`) and the API
  namespace is unchanged (`microsoft.graph.externalConnectors`).

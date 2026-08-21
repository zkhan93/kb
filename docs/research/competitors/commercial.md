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

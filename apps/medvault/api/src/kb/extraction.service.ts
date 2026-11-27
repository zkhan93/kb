import { Inject, Injectable, Logger } from '@nestjs/common';
import { and, eq } from 'drizzle-orm';
import { z } from 'zod';
import { CONFIG } from '../config.js';
import type { AppConfig } from '../config.js';
import { DB } from '../db/db.module.js';
import type { Db } from '../db/db.module.js';
import * as s from '../db/schema.js';
import { EXTRACTION_SYSTEM_PROMPT, EXTRACTION_USER_PROMPT, Extraction, extractionSchema } from '../extraction/extraction.schema.js';
import { KbClient, KbProfileDefinition, parseScope, sha256Of } from './kb.client.js';

const JSON_SCHEMA = z.toJSONSchema(extractionSchema);
const PROFILE_PREFIX = 'medvault-p';

/**
 * kb does the reading. Each person has one kb profile: MedVault's extraction schema and
 * prompt, the AI model the person chose, and their folders as scope. MedVault turns kb's
 * results into findings. A changed model makes existing results stale (kb doesn't re-run
 * them on its own); "Re-extract" asks kb to backfill.
 */
@Injectable()
export class ExtractionService {
  private readonly log = new Logger('Extraction');

  constructor(
    @Inject(CONFIG) private readonly config: AppConfig,
    @Inject(DB) private readonly db: Db,
    private readonly kb: KbClient,
  ) {}

  profileName(personId: number) {
    return `${PROFILE_PREFIX}${personId}`;
  }

  personIdOf(profile: string | undefined): number | null {
    if (!profile?.startsWith(PROFILE_PREFIX)) return null;
    const id = Number(profile.slice(PROFILE_PREFIX.length));
    return Number.isInteger(id) ? id : null;
  }

  private definition(person: s.Person): KbProfileDefinition {
    const provider = person.aiProvider || this.config.AI_PROVIDER;
    const model: KbProfileDefinition['model'] =
      provider === 'claude'
        ? { provider: 'anthropic', name: this.config.CLAUDE_MODEL, effort: this.config.CLAUDE_EFFORT }
        : provider === 'ollama'
          ? { provider: 'ollama', name: this.config.OLLAMA_MODEL }
          : { provider: 'mock' };
    return {
      schema: JSON_SCHEMA,
      prompt: { system: EXTRACTION_SYSTEM_PROMPT, user: EXTRACTION_USER_PROMPT },
      model,
      inputs: ['pdf', 'images'],
      // An empty list means "nothing", so a person without folders costs nothing.
      scope: person.paths.map(parseScope).map((sc) => ({ source_id: sc.sourceId, path_prefix: sc.path })),
    };
  }

  /** Register or update a person's profile in kb. Idempotent; called on start and on every change. */
  async ensureProfile(person: s.Person) {
    const r = await this.kb.putProfile(this.profileName(person.id), this.definition(person));
    if (r.changed) this.log.log(`Profile for ${person.name} is now version ${r.version.slice(0, 12)}`);
    return r;
  }

  async status(personId: number) {
    const p = await this.kb.profile(this.profileName(personId));
    return p ? { profile: p.name, version: p.version, counts: p.counts } : null;
  }

  async reextract(personId: number, pathPrefix?: string) {
    return this.kb.backfill(this.profileName(personId), pathPrefix);
  }

  /**
   * Fetches kb's result for one kb document under the person's profile and applies it to
   * the MedVault document for those bytes.
   */
  async apply(personId: number, kbDocumentId: string): Promise<void> {
    const res = await this.kb.result(kbDocumentId, this.profileName(personId));
    if (!res) return;
    const file = await this.db.query.files.findFirst({
      where: and(eq(s.files.personId, personId), eq(s.files.kbDocumentId, kbDocumentId)),
    });
    if (!file?.documentId) return;
    const doc = await this.db.query.documents.findFirst({ where: eq(s.documents.id, file.documentId) });
    if (!doc) return;

    const run = res.run;
    // The run must be for these bytes; an edit creates a new document in MedVault.
    if (run && sha256Of(run.content_hash) !== doc.sha256) return;

    if (run?.status === 'done' && run.output && (res.status === 'current' || res.status === 'stale' || res.status === 'out_of_scope')) {
      const stale = res.status === 'stale';
      if (doc.kbRunId === run.run_id) {
        if (doc.stale !== stale || doc.error) await this.db.update(s.documents).set({ stale, error: null }).where(eq(s.documents.id, doc.id));
        return;
      }
      const parsed = extractionSchema.safeParse(run.output);
      if (!parsed.success) {
        await this.db
          .update(s.documents)
          .set({ status: 'failed', error: `kb returned output that doesn't match MedVault's schema: ${parsed.error.message.slice(0, 300)}` })
          .where(eq(s.documents.id, doc.id));
        return;
      }
      await this.save(doc.id, personId, run.provider, run.model_used ?? run.model_requested ?? run.provider, run.run_id, stale, parsed.data);
      return;
    }
    if (res.status === 'failed' || run?.status === 'failed') {
      const error = run?.error ?? 'kb could not read this document';
      // A failed re-read keeps the values from the last good read, flagged with the error.
      await this.db
        .update(s.documents)
        .set(doc.kbRunId ? { error } : { status: 'failed', error })
        .where(eq(s.documents.id, doc.id));
      return;
    }
    if (res.status === 'pending' && doc.status !== 'ready') {
      await this.db.update(s.documents).set({ status: 'processing', error: null }).where(eq(s.documents.id, doc.id));
    }
  }

  private async save(documentId: number, personId: number, provider: string, model: string, runId: string, stale: boolean, ex: Extraction) {
    const d = ex.document;
    const base = { personId, documentId };
    await this.db.transaction(async (tx) => {
      await tx
        .update(s.documents)
        .set({
          status: 'ready',
          error: null,
          verified: false,
          stale,
          kbRunId: runId,
          docDate: d.date,
          docType: d.doc_type,
          title: d.title,
          provider: d.provider,
          summary: d.summary,
          patientNameOnDoc: d.patient_name,
          aiProvider: provider,
          aiModel: model,
          extraction: ex,
        })
        .where(eq(s.documents.id, documentId));

      // A new run replaces what an earlier run produced for this document.
      for (const table of [s.observations, s.medications, s.conditions, s.allergies, s.immunizations]) {
        await tx.delete(table).where(eq(table.documentId, documentId));
      }

      if (ex.observations.length)
        await tx.insert(s.observations).values(
          ex.observations.map((o) => ({
            ...base,
            page: o.page,
            name: o.name,
            canonicalName: o.canonical_name || o.name,
            loinc: o.loinc,
            category: o.category,
            value: o.value,
            valueText: o.value_text,
            unit: o.unit,
            refLow: o.ref_low,
            refHigh: o.ref_high,
            refText: o.ref_text,
            flag: o.flag,
            effectiveDate: o.date ?? d.date,
          })),
        );
      if (ex.medications.length)
        await tx.insert(s.medications).values(
          ex.medications.map((m) => ({
            ...base,
            page: m.page,
            name: m.name,
            dose: m.dose,
            frequency: m.frequency,
            route: m.route,
            instructions: m.instructions,
            startDate: m.start_date ?? d.date,
            endDate: m.end_date,
            status: m.status,
          })),
        );
      if (ex.conditions.length)
        await tx.insert(s.conditions).values(
          ex.conditions.map((c) => ({ ...base, page: c.page, name: c.name, icd10: c.icd10, onsetDate: c.onset_date, status: c.status })),
        );
      if (ex.allergies.length)
        await tx.insert(s.allergies).values(
          ex.allergies.map((a) => ({ ...base, page: a.page, substance: a.substance, reaction: a.reaction, severity: a.severity })),
        );
      if (ex.immunizations.length)
        await tx.insert(s.immunizations).values(
          ex.immunizations.map((i) => ({ ...base, page: i.page, vaccine: i.vaccine, date: i.date ?? d.date, doseNumber: i.dose_number })),
        );
    });
  }
}

// Data model, shaped after the FHIR resources Fasten uses (Patient, DocumentReference,
// Observation, MedicationStatement, Condition, AllergyIntolerance, Immunization) but
// flattened for a family record. Every clinical row points at the document it came
// from, so any value can be traced back to the original file.
import {
  boolean,
  date,
  doublePrecision,
  index,
  integer,
  jsonb,
  pgTable,
  serial,
  text,
  timestamp,
  uniqueIndex,
} from 'drizzle-orm/pg-core';
import { sql } from 'drizzle-orm';

const timestamps = {
  createdAt: timestamp('created_at', { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp('updated_at', { withTimezone: true })
    .notNull()
    .defaultNow()
    .$onUpdate(() => new Date()),
};

export const people = pgTable('people', {
  id: serial('id').primaryKey(),
  name: text('name').notNull(),
  // Folders holding this person's records, as kb scopes "<source_id>:<path>", e.g.
  // "nextcloud:/Family/Ammi". Sub-folders included. The user organises the files in
  // their storage however they like; MedVault reads them only through kb.
  paths: text('paths').array().notNull().default(sql`'{}'::text[]`),
  birthDate: date('birth_date'),
  sex: text('sex'),
  relation: text('relation'),
  // Overrides AI_PROVIDER for this person ('claude' | 'ollama' | 'mock').
  aiProvider: text('ai_provider'),
  notes: text('notes'),
  ...timestamps,
});

export const DOCUMENT_STATUSES = ['queued', 'processing', 'ready', 'failed'] as const;
export type DocumentStatus = (typeof DOCUMENT_STATUSES)[number];

export const documents = pgTable(
  'documents',
  {
    id: serial('id').primaryKey(),
    personId: integer('person_id')
      .notNull()
      .references(() => people.id, { onDelete: 'cascade' }),
    // Where the original was last seen, "<source_id>:<path>". The same content can sit
    // at several paths; `files` lists them all.
    path: text('path').notNull(),
    // No file with this content is in the watched folders any more. Findings are kept.
    missing: boolean('missing').notNull().default(false),
    originalName: text('original_name').notNull(),
    sha256: text('sha256').notNull(),
    mimeType: text('mime_type').notNull(),
    sizeBytes: integer('size_bytes').notNull(),
    status: text('status').$type<DocumentStatus>().notNull().default('queued'),
    error: text('error'),
    // Set once a person has checked the extracted values against the original.
    verified: boolean('verified').notNull().default(false),

    docDate: date('doc_date'),
    docType: text('doc_type'),
    title: text('title'),
    provider: text('provider'),
    summary: text('summary'),
    patientNameOnDoc: text('patient_name_on_doc'),

    // Extraction is done by kb under this person's profile. These describe the kb run whose
    // output the findings came from.
    aiProvider: text('ai_provider'),
    aiModel: text('ai_model'),
    kbRunId: text('kb_run_id'),
    // The person's AI settings changed after this was read; "Re-extract" refreshes it.
    stale: boolean('stale').notNull().default(false),
    extraction: jsonb('extraction'),
    ...timestamps,
  },
  (t) => [
    uniqueIndex('documents_person_sha_idx').on(t.personId, t.sha256),
    index('documents_person_date_idx').on(t.personId, t.docDate),
  ],
);

/**
 * kb documents inside a person's folders, kept in step with kb's change feed. Maps each
 * kb document to the MedVault document for its content, so renames, moves and copies made
 * in storage reuse the existing extraction instead of running the AI again.
 */
export const files = pgTable(
  'files',
  {
    id: serial('id').primaryKey(),
    personId: integer('person_id')
      .notNull()
      .references(() => people.id, { onDelete: 'cascade' }),
    kbDocumentId: text('kb_document_id').notNull(),
    sourceId: text('source_id').notNull(),
    path: text('path').notNull(),
    sha256: text('sha256').notNull(),
    kbVersionId: text('kb_version_id').notNull(),
    documentId: integer('document_id').references(() => documents.id, { onDelete: 'set null' }),
    seenAt: timestamp('seen_at', { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [
    uniqueIndex('files_person_kbdoc_idx').on(t.personId, t.kbDocumentId),
    index('files_document_idx').on(t.documentId),
  ],
);

/** Small key/value state, e.g. how far the kb change feed has been read. */
export const settings = pgTable('settings', {
  key: text('key').primaryKey(),
  value: text('value').notNull(),
});

const clinical = {
  id: serial('id').primaryKey(),
  personId: integer('person_id')
    .notNull()
    .references(() => people.id, { onDelete: 'cascade' }),
  documentId: integer('document_id')
    .notNull()
    .references(() => documents.id, { onDelete: 'cascade' }),
  // 1-based page in the original where the AI found it, when known.
  page: integer('page'),
};

export const observations = pgTable(
  'observations',
  {
    ...clinical,
    name: text('name').notNull(), // as printed on the report
    canonicalName: text('canonical_name').notNull(), // normalized, used to chart trends
    loinc: text('loinc'),
    category: text('category'), // lab | vital | other
    value: doublePrecision('value'),
    valueText: text('value_text'),
    unit: text('unit'),
    refLow: doublePrecision('ref_low'),
    refHigh: doublePrecision('ref_high'),
    refText: text('ref_text'),
    flag: text('flag'), // high | low | normal | abnormal
    effectiveDate: date('effective_date'),
  },
  (t) => [index('observations_person_name_idx').on(t.personId, t.canonicalName)],
);

export const medications = pgTable('medications', {
  ...clinical,
  name: text('name').notNull(),
  dose: text('dose'),
  frequency: text('frequency'),
  route: text('route'),
  instructions: text('instructions'),
  startDate: date('start_date'),
  endDate: date('end_date'),
  status: text('status'), // active | stopped | unknown
});

export const conditions = pgTable('conditions', {
  ...clinical,
  name: text('name').notNull(),
  icd10: text('icd10'),
  onsetDate: date('onset_date'),
  status: text('status'), // active | resolved | unknown
});

export const allergies = pgTable('allergies', {
  ...clinical,
  substance: text('substance').notNull(),
  reaction: text('reaction'),
  severity: text('severity'),
});

export const immunizations = pgTable('immunizations', {
  ...clinical,
  vaccine: text('vaccine').notNull(),
  date: date('date'),
  doseNumber: text('dose_number'),
});

export type Person = typeof people.$inferSelect;
export type DocumentRow = typeof documents.$inferSelect;

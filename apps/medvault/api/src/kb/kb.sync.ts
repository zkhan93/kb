import { Inject, Injectable, Logger, OnApplicationBootstrap } from '@nestjs/common';
import { SchedulerRegistry } from '@nestjs/schedule';
import { and, eq, inArray, notInArray, sql } from 'drizzle-orm';
import { CONFIG } from '../config.js';
import type { AppConfig } from '../config.js';
import { DB } from '../db/db.module.js';
import type { Db } from '../db/db.module.js';
import * as s from '../db/schema.js';
import { isScannable } from '../ingest/files.js';
import { ExtractionService } from './extraction.service.js';
import { formatScope, isUnder, KbClient, parseScope, sha256Of } from './kb.client.js';

const CURSOR_KEY = 'kb.changes.after';

/** What MedVault needs to know about one kb document to track it. */
interface Seen {
  document_id: string;
  source_id: string;
  path: string;
  content_hash: string;
  version_id: string;
}

/**
 * Keeps MedVault in step with kb. kb watches storage and runs the extractions; MedVault
 * follows kb's change feed (polling is the contract), maps kb documents in each person's
 * folders onto MedVault documents, and applies results as `result.ready` events arrive.
 */
@Injectable()
export class KbSync implements OnApplicationBootstrap {
  private readonly log = new Logger('KbSync');
  private running: Promise<number> | null = null;

  constructor(
    @Inject(CONFIG) private readonly config: AppConfig,
    @Inject(DB) private readonly db: Db,
    private readonly kb: KbClient,
    private readonly extraction: ExtractionService,
    private readonly scheduler: SchedulerRegistry,
  ) {}

  onApplicationBootstrap() {
    const timer = setInterval(() => void this.poll().catch(() => {}), this.config.SCAN_INTERVAL_SECONDS * 1000);
    this.scheduler.addInterval('kb-sync', timer);
    void this.start();
  }

  /** Profiles first, so kb knows what to extract before MedVault reads the feed. */
  private async start() {
    try {
      for (const person of await this.db.query.people.findMany()) await this.extraction.ensureProfile(person);
    } catch (err) {
      this.log.warn(`Registering profiles with kb failed: ${err instanceof Error ? err.message : err}`);
    }
    await this.poll().catch(() => {});
  }

  /** Reads new changes from kb. Concurrent callers share one run. */
  poll(): Promise<number> {
    this.running ??= this.pollOnce().finally(() => (this.running = null));
    return this.running;
  }

  private async pollOnce(): Promise<number> {
    const people = await this.db.query.people.findMany();
    let after = Number((await this.db.query.settings.findFirst({ where: eq(s.settings.key, CURSOR_KEY) }))?.value ?? 0);
    const touched = new Set<number>();
    let count = 0;
    try {
      for (;;) {
        const page = await this.kb.changes(after);
        for (const c of page.changes) {
          count++;
          if (c.type === 'result.ready' || c.type === 'result.failed') {
            const personId = this.extraction.personIdOf(c.profile);
            if (personId != null) await this.extraction.apply(personId, c.document_id);
            continue;
          }
          if (c.type === 'deleted') {
            for (const id of await this.forget({ kbDocumentId: c.document_id })) touched.add(id);
            continue;
          }
          let seen: Seen | null =
            c.content_hash && c.version_id
              ? { document_id: c.document_id, source_id: c.source_id, path: c.path, content_hash: c.content_hash, version_id: c.version_id }
              : null;
          if (!seen) {
            // Renames and moves carry no hash: the bytes didn't change. Update what we track;
            // a document that moved into someone's folders is looked up in full.
            for (const id of await this.relocate(c.document_id, c.source_id, c.path, people)) touched.add(id);
            if (!people.some((p) => this.inScope(p, c.source_id, c.path))) continue;
            const meta = await this.kb.document(c.document_id);
            if (!meta || meta.status !== 'active') continue;
            seen = meta;
          }
          for (const person of people) {
            if (this.inScope(person, seen.source_id, seen.path)) {
              await this.track(person, seen);
              touched.add(person.id);
            } else if (await this.forget({ kbDocumentId: c.document_id, personId: person.id }).then((r) => r.length)) {
              touched.add(person.id); // moved out of this person's folders
            }
          }
        }
        // `next` can run past changes filtered out for this app; always store it.
        after = page.next;
        await this.saveCursor(after);
        if (!page.has_more) break;
      }
    } catch (err) {
      this.log.warn(`Reading kb changes failed: ${err instanceof Error ? err.message : err}`);
      throw err;
    } finally {
      for (const id of touched) await this.reconcile(id);
    }
    return count;
  }

  /** After a person's folders or AI choice change: update their kb profile, re-list their folders. */
  async personChanged(personId: number): Promise<number> {
    const person = await this.db.query.people.findFirst({ where: eq(s.people.id, personId) });
    if (!person) return 0;
    await this.extraction.ensureProfile(person);
    const present = new Set<string>();
    for (const scope of person.paths.map(parseScope)) {
      for (const d of await this.kb.allDocuments(scope.sourceId, scope.path)) {
        if (d.status !== 'active' || !this.inScope(person, d.source_id, d.path)) continue;
        present.add(d.document_id);
        await this.track(person, d);
      }
    }
    const known = await this.db.select({ k: s.files.kbDocumentId }).from(s.files).where(eq(s.files.personId, personId));
    const gone = known.map((r) => r.k).filter((k) => !present.has(k));
    if (gone.length) await this.db.delete(s.files).where(and(eq(s.files.personId, personId), inArray(s.files.kbDocumentId, gone)));
    await this.reconcile(personId);
    // A changed model leaves existing results stale; refresh those flags.
    for (const k of present) await this.extraction.apply(personId, k);
    return present.size;
  }

  private inScope(person: s.Person, sourceId: string, path: string): boolean {
    if (!isScannable(path)) return false;
    return person.paths.some((p) => {
      const sc = parseScope(p);
      return sc.sourceId === sourceId && isUnder(path, sc.path);
    });
  }

  /**
   * Records a kb document for a person and links it to the MedVault document for its bytes,
   * creating one if these bytes are new. Then picks up kb's result if there already is one
   * (kb reuses extractions of identical content, so copies are ready immediately).
   */
  private async track(person: s.Person, d: Seen) {
    const sha256 = sha256Of(d.content_hash);
    const display = formatScope({ sourceId: d.source_id, path: d.path });
    let doc = await this.db.query.documents.findFirst({
      where: and(eq(s.documents.personId, person.id), eq(s.documents.sha256, sha256)),
    });
    if (!doc) {
      const meta = await this.kb.document(d.document_id);
      if (!meta || meta.status !== 'active') return;
      [doc] = await this.db
        .insert(s.documents)
        .values({
          personId: person.id,
          path: display,
          originalName: meta.name,
          sha256,
          mimeType: meta.mime_type ?? 'application/octet-stream',
          sizeBytes: meta.size,
          status: 'queued',
        })
        .onConflictDoNothing()
        .returning();
      doc ??= await this.db.query.documents.findFirst({
        where: and(eq(s.documents.personId, person.id), eq(s.documents.sha256, sha256)),
      });
      if (!doc) return;
    }
    await this.db
      .insert(s.files)
      .values({ personId: person.id, kbDocumentId: d.document_id, sourceId: d.source_id, path: d.path, sha256, kbVersionId: d.version_id, documentId: doc.id, seenAt: new Date() })
      .onConflictDoUpdate({
        target: [s.files.personId, s.files.kbDocumentId],
        set: { sourceId: d.source_id, path: d.path, sha256, kbVersionId: d.version_id, documentId: doc.id, seenAt: new Date() },
      });
    if (doc.status !== 'ready') await this.extraction.apply(person.id, d.document_id);
  }

  /** Applies a rename or move to tracked files: new path, or forgotten if now out of scope. */
  private async relocate(kbDocumentId: string, sourceId: string, path: string, people: s.Person[]): Promise<number[]> {
    const rows = await this.db.select().from(s.files).where(eq(s.files.kbDocumentId, kbDocumentId));
    const touched: number[] = [];
    for (const row of rows) {
      const person = people.find((p) => p.id === row.personId);
      if (person && this.inScope(person, sourceId, path)) {
        await this.db.update(s.files).set({ sourceId, path, seenAt: new Date() }).where(eq(s.files.id, row.id));
      } else {
        await this.db.delete(s.files).where(eq(s.files.id, row.id));
      }
      touched.push(row.personId);
    }
    return touched;
  }

  private async forget(where: { kbDocumentId: string; personId?: number }): Promise<number[]> {
    const cond = where.personId
      ? and(eq(s.files.kbDocumentId, where.kbDocumentId), eq(s.files.personId, where.personId))
      : eq(s.files.kbDocumentId, where.kbDocumentId);
    const rows = await this.db.delete(s.files).where(cond).returning({ personId: s.files.personId });
    return rows.map((r) => r.personId);
  }

  private async saveCursor(after: number) {
    await this.db
      .insert(s.settings)
      .values({ key: CURSOR_KEY, value: String(after) })
      .onConflictDoUpdate({ target: s.settings.key, set: { value: String(after) } });
  }

  /** Documents with no file left are missing; ones still present point at a current path. */
  private async reconcile(personId: number) {
    const live = this.db
      .select({ id: sql<number>`${s.files.documentId}` })
      .from(s.files)
      .where(and(eq(s.files.personId, personId), sql`${s.files.documentId} is not null`));
    await this.db
      .update(s.documents)
      .set({ missing: true })
      .where(and(eq(s.documents.personId, personId), eq(s.documents.missing, false), notInArray(s.documents.id, live)));
    await this.db.execute(sql`
      update documents d set missing = false,
        path = (select f.source_id || ':' || f.path from files f where f.document_id = d.id order by f.seen_at desc limit 1)
      where d.person_id = ${personId} and exists (select 1 from files f where f.document_id = d.id)`);
  }
}

import { All, Controller, Inject, Post, Req, Res } from '@nestjs/common';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/streamableHttp.js';
import { and, eq, ilike, or, sql } from 'drizzle-orm';
import type { Request, Response } from 'express';
import { createHash, timingSafeEqual } from 'node:crypto';
import { z } from 'zod';
import { Public } from '../auth/auth.js';
import { CONFIG } from '../config.js';
import type { AppConfig } from '../config.js';
import { DB } from '../db/db.module.js';
import type { Db } from '../db/db.module.js';
import * as s from '../db/schema.js';
import { RecordsService } from '../records/records.service.js';

/**
 * MCP server so agents can ask about the family's health records: the organised,
 * reviewed data MedVault holds, each value linked to its source document.
 * Raw file content is kb's job, not this app's.
 *
 * Streamable HTTP, stateless: POST /api/mcp with `Authorization: Bearer <MCP_TOKEN>`.
 */
@Controller('mcp')
export class McpController {
  private readonly tokenHash: Buffer | null;

  constructor(
    @Inject(CONFIG) private readonly config: AppConfig,
    @Inject(DB) private readonly db: Db,
    private readonly records: RecordsService,
  ) {
    this.tokenHash = config.MCP_TOKEN ? createHash('sha256').update(config.MCP_TOKEN).digest() : null;
  }

  private authorized(req: Request): boolean {
    if (!this.tokenHash) return false;
    const header = req.headers.authorization ?? '';
    const given = createHash('sha256').update(header.startsWith('Bearer ') ? header.slice(7) : '').digest();
    return timingSafeEqual(given, this.tokenHash);
  }

  @Public()
  @Post()
  async handle(@Req() req: Request, @Res() res: Response) {
    if (!this.tokenHash) return res.status(404).json({ message: 'MCP is disabled. Set MCP_TOKEN to enable it.' });
    if (!this.authorized(req)) return res.status(401).json({ message: 'Unauthorized' });
    const server = this.buildServer();
    const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
    res.on('close', () => {
      void transport.close();
      void server.close();
    });
    await server.connect(transport);
    await transport.handleRequest(req, res, req.body);
  }

  @Public()
  @All()
  other(@Res() res: Response) {
    res.status(405).set('Allow', 'POST').json({ message: 'Use POST' });
  }

  private link(documentId: number) {
    return this.config.PUBLIC_URL ? `${this.config.PUBLIC_URL.replace(/\/+$/, '')}/documents/${documentId}` : undefined;
  }

  private buildServer(): McpServer {
    const server = new McpServer({ name: 'medvault', version: '0.1.0' });
    const json = (data: unknown) => ({ content: [{ type: 'text' as const, text: JSON.stringify(data, null, 2) }] });
    const note =
      'Values were transcribed from medical documents by AI. Those with verified=false have not been checked by a person yet. Not medical advice.';

    server.registerTool(
      'list_people',
      { title: 'List people', description: 'Everyone whose health records MedVault keeps, with their ids.' },
      async () => {
        const people = await this.db.query.people.findMany({ orderBy: (p, { asc }) => [asc(p.name)] });
        return json(people.map((p) => ({ id: p.id, name: p.name, relation: p.relation, birthDate: p.birthDate, sex: p.sex })));
      },
    );

    server.registerTool(
      'get_health_summary',
      {
        title: 'Health summary',
        description:
          'One person\'s current medications, active conditions, allergies, immunizations and latest lab results (with the previous value), as a doctor would want to see them.',
        inputSchema: { person_id: z.number().int().describe('From list_people') },
      },
      async ({ person_id }) => {
        const sm = await this.records.summary(person_id);
        return json({
          note,
          person: { id: sm.person.id, name: sm.person.name, birthDate: sm.person.birthDate, sex: sm.person.sex },
          medications: sm.medications.map((m) => ({ name: m.name, dose: m.dose, frequency: m.frequency, route: m.route, since: m.startDate, source: m.documentId, link: this.link(m.documentId) })),
          conditions: sm.conditions.map((c) => ({ name: c.name, icd10: c.icd10, status: c.status, source: c.documentId, link: this.link(c.documentId) })),
          allergies: sm.allergies.map((a) => ({ substance: a.substance, reaction: a.reaction, severity: a.severity })),
          immunizations: sm.immunizations.map((i) => ({ vaccine: i.vaccine, date: i.date, dose: i.doseNumber })),
          latestLabs: sm.labs.map((l) => ({
            test: l.name,
            unit: l.unit,
            latest: { value: l.latest.value ?? l.latest.valueText, date: l.latest.date, flag: l.latest.flag, source: l.latest.documentId },
            previous: l.previous ? { value: l.previous.value ?? l.previous.valueText, date: l.previous.date } : null,
            range: l.latest.refLow != null || l.latest.refHigh != null ? [l.latest.refLow, l.latest.refHigh] : null,
            results: l.count,
          })),
          documentsToReview: sm.unverifiedDocuments,
        });
      },
    );

    server.registerTool(
      'get_lab_history',
      {
        title: 'Lab history',
        description: 'Every recorded result of one test for a person, oldest first. Matches test names case-insensitively; lists the available tests if none match.',
        inputSchema: {
          person_id: z.number().int(),
          test: z.string().describe('e.g. "HbA1c", "LDL cholesterol", "Hemoglobin"'),
        },
      },
      async ({ person_id, test }) => {
        await this.records.person(person_id);
        const series = await this.records.labSeries(person_id);
        const q = test.trim().toLowerCase();
        const match = series.find((x) => x.name.toLowerCase() === q) ?? series.find((x) => x.name.toLowerCase().includes(q));
        if (!match) return json({ found: false, availableTests: series.map((x) => x.name) });
        return json({
          note,
          test: match.name,
          unit: match.unit,
          results: match.points.map((p) => ({ date: p.date, value: p.value ?? p.valueText, unit: p.unit, flag: p.flag, range: [p.refLow, p.refHigh], source: p.documentId, link: this.link(p.documentId) })),
        });
      },
    );

    server.registerTool(
      'list_documents',
      {
        title: 'List documents',
        description: 'A person\'s medical documents, newest first, optionally filtered by type or by words in the title, provider or summary.',
        inputSchema: {
          person_id: z.number().int(),
          doc_type: z
            .enum(['lab_report', 'prescription', 'discharge_summary', 'consultation_note', 'imaging_report', 'vaccination_record', 'referral', 'bill_or_insurance', 'other'])
            .optional(),
          query: z.string().optional(),
          limit: z.number().int().min(1).max(200).default(50),
        },
      },
      async ({ person_id, doc_type, query, limit }) => {
        const d = s.documents;
        const filters = [eq(d.personId, person_id), eq(d.status, 'ready')];
        if (doc_type) filters.push(eq(d.docType, doc_type));
        if (query) {
          const like = `%${query}%`;
          filters.push(or(ilike(d.title, like), ilike(d.provider, like), ilike(d.summary, like))!);
        }
        const rows = await this.db
          .select({ id: d.id, date: d.docDate, type: d.docType, title: d.title, provider: d.provider, summary: d.summary, path: d.path, verified: d.verified, missing: d.missing })
          .from(d)
          .where(and(...filters))
          .orderBy(sql`${d.docDate} desc nulls last`)
          .limit(limit);
        return json(rows.map((r) => ({ ...r, link: this.link(r.id) })));
      },
    );

    server.registerTool(
      'get_document',
      {
        title: 'Get document',
        description: 'One document\'s details and everything extracted from it: results, medications, conditions, allergies, immunizations, each with the page it came from.',
        inputSchema: { document_id: z.number().int() },
      },
      async ({ document_id }) => {
        const doc = await this.records.documentWithFindings(document_id);
        return json({ note, ...doc, link: this.link(doc.id) });
      },
    );

    return server;
  }
}

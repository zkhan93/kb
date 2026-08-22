/**
 * Cost classification — the system's central distinction, made visible.
 *
 * Only content changes are expensive. A rename or a move is bookkeeping: the
 * document keeps its identity, its versions, and every derived artifact. This
 * table is why the register is coloured the way it is.
 */
export type Cost = 'work' | 'free' | 'reuse' | 'gone';

export const COST: Record<string, Cost> = {
  DocumentCreated: 'work',
  DocumentContentChanged: 'work',
  DocumentRenamed: 'free',
  DocumentMoved: 'free',
  DocumentUnchanged: 'free',
  DocumentRestored: 'reuse',
  DocumentDuplicateLinked: 'reuse',
  DocumentDeleted: 'gone',
};

export const LABEL: Record<string, string> = {
  DocumentCreated: 'Created',
  DocumentContentChanged: 'Content changed',
  DocumentRenamed: 'Renamed',
  DocumentMoved: 'Moved',
  DocumentUnchanged: 'Unchanged',
  DocumentRestored: 'Restored',
  DocumentDuplicateLinked: 'Deduplicated',
  DocumentDeleted: 'Tombstoned',
};

export const costOf = (eventType: string): Cost => COST[eventType] ?? 'free';
export const labelOf = (eventType: string): string => LABEL[eventType] ?? eventType;

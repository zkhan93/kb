import type { Capabilities } from './api';

/**
 * Capabilities translated into consequences.
 *
 * The API reports a `tier` (1–3), but a bare number reads as a quality ranking
 * of the connector when it is really a statement about what the provider's API
 * offers. So the UI says what will actually happen instead, in these three
 * sentences, and mentions the tier only inside the settings fold.
 */
export type Behaviour = { key: string; text: string; warn: boolean };

export function behaviour(caps: Capabilities): Behaviour[] {
  return [
    {
      key: 'identity',
      text: caps.stable_object_id
        ? 'Matched on the provider’s file id. Renames and moves are exact.'
        : 'Matched on content hash. A file edited and moved in the same pass reads as a delete plus a new file.',
      warn: !caps.stable_object_id,
    },
    {
      key: 'each sync',
      text: caps.change_feed
        ? 'Only what changed since the last cursor is requested.'
        : caps.propagating_collection_marker
          ? 'No change feed, but folder etags propagate — unchanged subtrees are skipped, so an idle scan is one request.'
          : 'No change feed, so every sync re-lists everything and deletions are found by comparing against the register.',
      warn: !caps.change_feed && !caps.propagating_collection_marker,
    },
    {
      key: 'changes',
      text: caps.hash_without_download
        ? 'Detected from listing metadata. No bytes are read unless content actually changed.'
        : 'Confirmed by reading the file, so a sync costs bandwidth even when nothing changed.',
      warn: !caps.hash_without_download,
    },
  ];
}

/** The four capability chips, with what each one means either way. */
export const CAPABILITY_CHIPS: {
  key: keyof Capabilities;
  label: string;
  on: string;
  off: string;
}[] = [
  {
    key: 'stable_object_id',
    label: 'provider file ids',
    on: 'The provider issues an id that survives rename and move, so identity is a lookup.',
    off: 'No durable provider id, so identity is resolved by matching content hashes.',
  },
  {
    key: 'change_feed',
    label: 'incremental changes',
    on: 'Changes since a stored cursor can be requested directly.',
    off: 'No change feed, so every sync enumerates everything.',
  },
  {
    key: 'hash_without_download',
    label: 'hashes in listing',
    on: 'Listing metadata carries a content hash, so a change is detected without reading bytes.',
    off: 'No hash in listing, so confirming a change means reading the file.',
  },
  {
    key: 'permissions',
    label: 'permissions',
    on: 'Per-object access control can be read from the provider.',
    off: 'The provider does not report access control here.',
  },
];

export const tierNote = (tier: number | null | undefined): string =>
  tier === 1
    ? 'ids, change feed and listing hashes all available'
    : tier === 2
      ? 'some of ids, change feed, listing hashes'
      : 'none of ids, change feed, listing hashes';

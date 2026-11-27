import path from 'node:path/posix';

/** File types the extractors can read, or that are worth reporting as unreadable. */
export const SCANNED_EXTENSIONS = new Set(['.pdf', '.jpg', '.jpeg', '.png', '.webp', '.gif', '.heic', '.heif', '.tif', '.tiff']);

export function isScannable(fileName: string): boolean {
  return SCANNED_EXTENSIONS.has(path.extname(fileName).toLowerCase());
}

/** Detects the real file type from its first bytes; storage servers often report octet-stream. */
export function sniffMime(data: Buffer, fallback: string): string {
  const hex = data.subarray(0, 12).toString('hex');
  if (data.subarray(0, 5).toString('latin1') === '%PDF-') return 'application/pdf';
  if (hex.startsWith('ffd8ff')) return 'image/jpeg';
  if (hex.startsWith('89504e47')) return 'image/png';
  if (hex.startsWith('47494638')) return 'image/gif';
  if (data.subarray(0, 4).toString('latin1') === 'RIFF' && data.subarray(8, 12).toString('latin1') === 'WEBP') return 'image/webp';
  const brand = data.subarray(4, 12).toString('latin1');
  if (brand.startsWith('ftypheic') || brand.startsWith('ftypheix') || brand.startsWith('ftypmif1')) return 'image/heic';
  if (hex.startsWith('49492a00') || hex.startsWith('4d4d002a')) return 'image/tiff';
  return fallback || 'application/octet-stream';
}

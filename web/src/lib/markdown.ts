/**
 * Markdown → HTML for extracted document text.
 *
 * The input is text pulled out of the user's own files, so it is untrusted: an
 * HTML file or a crafted PDF can carry markup or a `javascript:` link. Two
 * settings make the output safe to insert with {@html}:
 *
 *   - `html: false` — any raw HTML in the text is escaped and shown, never
 *     interpreted. A `<script>` in a document reads as the characters `<script>`.
 *   - markdown-it's default link validation — `javascript:`, `vbscript:` and
 *     `file:` URLs, and `data:` URLs other than images, are not turned into links.
 *
 * `linkify` and `typographer` stay off: they add nothing for documents, and
 * linkify and smartquotes are where markdown-it's known slow paths have been.
 */
import MarkdownIt from 'markdown-it';

const md = new MarkdownIt({ html: false, linkify: false, typographer: false, breaks: false });

// Links in a document point at the outside world: open them in a new tab, and
// give the page nothing of ours (no opener, no referrer).
const defaultLinkOpen =
  md.renderer.rules.link_open ??
  ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options));
md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  tokens[idx].attrSet('target', '_blank');
  tokens[idx].attrSet('rel', 'noopener noreferrer');
  return defaultLinkOpen(tokens, idx, options, env, self);
};

/** Docling marks a picture's place with an HTML comment; with HTML off it would
 *  show literally, so name it instead. */
function withoutImageMarkers(text: string): string {
  return text.replace(/<!--\s*image\s*-->/g, '*[image]*');
}

export function renderMarkdown(text: string): string {
  return md.render(withoutImageMarkers(text));
}

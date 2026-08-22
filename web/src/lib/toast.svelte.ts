/**
 * One transient message at a time. Deliberately not a queue: a queue makes the
 * user wait to read the failure that matters.
 */
export type ToastKind = 'ok' | 'bad';

export const toasts = $state<{ message: string; kind: ToastKind; shown: boolean }>({
  message: '',
  kind: 'ok',
  shown: false,
});

let timer: ReturnType<typeof setTimeout> | undefined;

export function toast(message: string, kind: ToastKind = 'ok'): void {
  toasts.message = message;
  toasts.kind = kind;
  toasts.shown = true;
  clearTimeout(timer);
  timer = setTimeout(() => (toasts.shown = false), kind === 'bad' ? 6000 : 3200);
}

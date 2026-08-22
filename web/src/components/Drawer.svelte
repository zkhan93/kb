<script lang="ts">
  /** A right-hand drawer with a scrim. Escape and scrim clicks close it. */
  import type { Snippet } from 'svelte';

  let {
    open = false,
    label,
    title,
    subtitle,
    onclose,
    header,
    children,
  }: {
    open?: boolean;
    label: string;
    title?: string;
    subtitle?: string;
    onclose: () => void;
    header?: Snippet;
    children: Snippet;
  } = $props();

  let panel = $state<HTMLElement | null>(null);
  $effect(() => {
    if (open) panel?.focus();
  });
</script>

<aside class="drawer" class:open aria-label={label} tabindex="-1" bind:this={panel}>
  <div class="drawer-hd">
    {#if header}
      {@render header()}
    {:else}
      <div>
        <div class="d-ttl">{title}</div>
        {#if subtitle}<div class="d-sub">{subtitle}</div>{/if}
      </div>
    {/if}
    <button class="x" onclick={onclose} aria-label="Close">Close</button>
  </div>
  <div class="drawer-body">
    {#if open}{@render children()}{/if}
  </div>
</aside>

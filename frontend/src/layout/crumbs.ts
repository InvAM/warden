/**
 * Page breadcrumbs live in the shell's top bar, but each page knows its own trail. PageHeader publishes
 * its `crumbs` here; the top bar subscribes. An external store (not React state in a parent) so publishing
 * never re-renders the page that published.
 */
import { useLayoutEffect, useSyncExternalStore, type ReactNode } from "react";

export interface Crumb {
  label: ReactNode;
  to?: string;
}

let current: { owner: symbol; crumbs: Crumb[] } | null = null;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Crumbs published by the page on screen, or null when it published none. */
export function usePublishedCrumbs(): Crumb[] | null {
  return useSyncExternalStore(subscribe, () => current?.crumbs ?? null);
}

/** Publish this page's trail to the top bar while mounted. */
export function usePublishCrumbs(crumbs: Crumb[] | undefined) {
  useLayoutEffect(() => {
    if (!crumbs || crumbs.length === 0) return;
    const owner = Symbol("crumbs");
    current = { owner, crumbs };
    emit();
    return () => {
      if (current?.owner === owner) {
        current = null;
        emit();
      }
    };
  });
}

// The one piece of state shared between the islands and the vanilla map: which
// CHE is selected. Selecting never navigates; it keeps ?equipment=<id> in the
// address bar with history.replaceState (other query parameters, e.g. site_id,
// are kept), so a reload or a shared link opens the same machine.

export type Listener = (id: number | null) => void;

export interface Selection {
  get(): number | null;
  select(id: number | null): void;
  subscribe(listener: Listener): () => void;
}

export function parseEquipmentId(search: string): number | null {
  const raw = new URLSearchParams(search).get("equipment");
  if (raw === null || !/^\d+$/.test(raw.trim())) return null;
  const id = Number(raw.trim());
  return id > 0 ? id : null;
}

export function urlWithEquipment(href: string, id: number | null): string {
  const url = new URL(href);
  if (id === null) url.searchParams.delete("equipment");
  else url.searchParams.set("equipment", String(id));
  return `${url.pathname}${url.search}${url.hash}`;
}

export function createSelection(win: Window, initial: number | null): Selection {
  let current = initial;
  const listeners = new Set<Listener>();
  return {
    get: () => current,
    select(id) {
      if (id === current) return;
      current = id;
      win.history.replaceState(win.history.state, "", urlWithEquipment(win.location.href, id));
      listeners.forEach((listener) => listener(id));
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

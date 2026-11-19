// Event IDs are monotonically increasing database integers. A full projection
// is authoritative, including removal of events the current user cannot see.
export function mergeEvents(previous, view) {
  if (view.eventsDelta !== true)
    return Array.isArray(view.events) ? view.events.slice() : [];
  const byId = new Map(previous.map((event) => [event.id, event]));
  for (const event of view.events || []) byId.set(event.id, event);
  return [...byId.values()].sort((a, b) => a.id - b.id);
}

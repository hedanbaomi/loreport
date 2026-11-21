// Event IDs are monotonically increasing database integers. A full projection
// is authoritative, including removal of events the current user cannot see.
export function mergeEvents(previous, view) {
  if (view.eventsDelta !== true)
    return Array.isArray(view.events) ? view.events.slice() : [];
  const incoming = Array.isArray(view.events) ? view.events : [];
  if (!incoming.length) return previous;
  let lastId = previous.length ? previous[previous.length - 1].id : -Infinity;
  let appendOnly = true;
  for (let i = 0; i < incoming.length; i++) {
    const id = incoming[i].id;
    if (!(id > lastId)) {
      appendOnly = false;
      break;
    }
    lastId = id;
  }
  if (appendOnly) return previous.concat(incoming);
  const byId = new Map(previous.map((event) => [event.id, event]));
  for (const event of incoming) byId.set(event.id, event);
  return [...byId.values()].sort((a, b) => a.id - b.id);
}

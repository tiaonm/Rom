// Route identities, not UI labels, decide whether a request is published.
export function isPublishedRequest(input, method, routes) {
  const path = new URL(typeof input === 'string' ? input : input.url).pathname;
  return routes.some(route => route.method === method.toUpperCase()
    && new RegExp('^' + route.path.split('/').map(segment => /^\{[^}]+\}$/.test(segment)
      ? '[^/]+' : segment.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('/') + '$').test(path));
}

export function withControlSession(input, sessionId) {
  const url = new URL(typeof input === 'string' ? input : input.url);
  if (!url.searchParams.has('session_id')) return input;
  url.searchParams.set('session_id', sessionId);
  return typeof input === 'string' ? url.href : new Request(url.href, input);
}

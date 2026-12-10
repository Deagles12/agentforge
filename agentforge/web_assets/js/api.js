export const $ = id => document.getElementById(id);
export const num = value => value == null ? '—' : Number(value).toLocaleString('uk-UA');
export const cost = value => value == null ? '—' : '$' + Number(value).toFixed(4);
export const date = value => value == null ? '—' : new Date(value * 1000).toLocaleString('uk-UA');
export function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}
export function notice(message = '') {
  $('notice-text').textContent = message;
  $('notice').hidden = !message;
}
let project = '';
try { project = localStorage.getItem('agentforge.project') || ''; } catch {}
export const getProject = () => project;
export function setProject(root) {
  project = root || '';
  try { localStorage.setItem('agentforge.project', project); } catch {}
}
export const projectQuery = () => project ? 'project=' + encodeURIComponent(project) : '';
const meta = name => document.querySelector(`meta[name="agentforge-${name}"]`)?.content || '';
const token = meta('token');
export const streamTicket = meta('stream');
const inFlight = new Map();
export function api(path, data) {
  const options = data === undefined ? {headers: {'X-AgentForge-Token': token}} : {
    method: 'POST',
    headers: {'X-AgentForge': 'dashboard', 'Content-Type': 'application/json'},
    // mutating routes act on the default workspace unless the body names the project
    body: JSON.stringify(project && data && typeof data === 'object' && !Array.isArray(data) && !('project' in data) ? {...data, project} : data),
  };
  // POST routes match the raw path, so only reads carry project=
  const scoped = data === undefined && project ? path + (path.includes('?') ? '&' : '?') + projectQuery() : path;
  // A write may change any read. Never join a request that pre-dates it.
  if (data !== undefined) inFlight.clear();
  else if (inFlight.has(scoped)) return inFlight.get(scoped);
  const request = (async () => {
    const response = await fetch('/api/' + scoped, options);
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw Object.assign(Error(result.error || 'Не вдалося виконати запит.'), {status: response.status});
    return result;
  })();
  if (data === undefined) {
    inFlight.set(scoped, request);
    const release = () => { if (inFlight.get(scoped) === request) inFlight.delete(scoped); };
    request.then(release, release);
  }
  return request;
}
export function action(fn) {
  return async () => {
    notice();
    try { await fn(); }
    catch (error) { notice(error.message); }
  };
}
export function details(entries) {
  const list = element('dl');
  for (const [name, value] of entries) list.append(element('dt', name), element('dd', value ?? '—'));
  return list;
}

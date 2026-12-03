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
  $('notice').textContent = message;
  $('notice').hidden = !message;
}
export async function api(path, data) {
  const options = data === undefined ? {} : {
    method: 'POST',
    headers: {'X-AgentForge': 'dashboard', 'Content-Type': 'application/json'},
    body: JSON.stringify(data),
  };
  const response = await fetch('/api/' + path, options);
  const result = await response.json();
  if (!response.ok) throw Error(result.error || 'Не вдалося виконати запит.');
  return result;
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

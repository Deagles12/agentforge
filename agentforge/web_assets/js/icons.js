const paths = {
  plus:'M12 5v14M5 12h14',
  close:'m6 6 12 12M18 6 6 18',
  check:'m5 12 4 4L19 6',
  reload:'M20 7v5h-5M4 17v-5h5m10-2a8 8 0 0 0-14-3m0 7a8 8 0 0 0 14 3',
  menu:'M3 6h18M3 12h18M3 18h18',
  overview:'M3 3h8v8H3zM14 3h7v8h-7zM3 14h8v7H3zM14 14h7v7h-7z',
  agents:'M12 7v5m-7 4v-4h14v4M9 2h6v5H9zM2 16h6v5H2zM16 16h6v5h-6z',
  tasks:'M9 5h11M9 12h11M9 19h11M3 5h2m-2 7h2m-2 7h2',
  terminal:'M3 4h18v16H3zM7 8l4 4-4 4m6 0h4',
  usage:'M4 19h16M7 16v-4m5 4V8m5 8V4',
  clock:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM12 6v6l4 2',
  settings:'M4 7h16M4 17h16M8 4v6m8 4v6',
  cloud:'M6 18a4 4 0 0 1-1-8 6 6 0 0 1 11-3 5.5 5.5 0 0 1 1 11H6Z',
  database:'M4 6c0-4 16-4 16 0s-16 4-16 0Zm0 0v12c0 4 16 4 16 0V6M4 12c0 4 16 4 16 0',
  folder:'M3 5h7l2 3h9v11H3z',
  branch:'M6 8v10m0-3h5l7-7M8 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm12 0a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM8 20a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z',
  stream:'M3 8h17m-4-4 4 4-4 4M21 16H4m4-4-4 4 4 4',
};

export function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns,'svg');
  for (const [key,value] of Object.entries({
    viewBox:'0 0 24 24',width:14,height:14,fill:'none',stroke:'currentColor',
    'stroke-width':1.6,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true',
  })) svg.setAttribute(key,value);
  const path = document.createElementNS(ns,'path');
  path.setAttribute('d',paths[name] || paths.terminal);
  svg.append(path);
  return svg;
}

for (const node of document.querySelectorAll('[data-icon]')) node.append(icon(node.dataset.icon));

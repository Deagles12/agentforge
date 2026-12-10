const unique = rows => [...new Map(rows.filter(row=>row?.id != null)
  .map(row=>[String(row.id),row])).values()];

export function topologyWorkers(snapshot) {
  const all = new Map();
  for (const worker of [...(snapshot.agents || []),...(snapshot.finished_agents || [])]) {
    if (worker?.id == null || all.has(String(worker.id))) continue;
    all.set(String(worker.id),worker);
  }
  return [...all.values()];
}

// A web run can coexist with native sessions. Count only facts belonging to this run.
export function runWorkers(snapshot) {
  const id = snapshot.run?.id;
  if (id == null) return [];
  return unique([...(snapshot.tasks || []),...(snapshot.finished_agents || []),...(snapshot.agents || [])]
    .filter(task=>task.run_id === id));
}

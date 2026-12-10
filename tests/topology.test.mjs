import {readFile} from 'node:fs/promises';
import test from 'node:test';
import assert from 'node:assert/strict';

const source = new URL('../agentforge/web_assets/js/topology.js', import.meta.url);
const read = async () => {
  const body = await readFile(source, 'utf8').catch(err => {
    if (err.code !== 'ENOENT') throw err;
    return '';
  });
  return import('data:text/javascript;base64,' + Buffer.from(body).toString('base64'));
};

test('topology keeps live executions first without duplicating the same worker', async () => {
  const {topologyWorkers} = await read();
  const snapshot = {
    agents: [{id:'b', status:'running'}, {id:'c', status:'retry_wait'}],
    finished_agents: [{id:'b', status:'completed'}, {id:'a', status:'completed'}],
  };
  assert.deepEqual(topologyWorkers(snapshot).map(({id, status})=>[id,status]), [
    ['b','running'], ['c','retry_wait'], ['a','completed'],
  ]);
});

test('session totals use the current run and preserve separate retry outcomes', async () => {
  const {runWorkers} = await read();
  const snapshot = {
    run:{id:'r'},
    agents:[{id:'1',run_id:'r',status:'running'},{id:'x',run_id:'other',status:'running'}],
    tasks:[{id:'1',run_id:'r',status:'queued'},{id:'2',run_id:'r',status:'retry_wait'},{id:'3',run_id:'r',status:'recovery_exhausted'}],
  };
  const result = runWorkers(snapshot);
  assert.deepEqual(result.map(task=>task.status).sort(),['recovery_exhausted','retry_wait','running']);
  assert.deepEqual(runWorkers({...snapshot,run:{id:null}}),[]);
});

test('task chart covers pending retries and does not double-count exhausted tasks', async () => {
  const {taskStatusSlices} = await import('../agentforge/web_assets/js/topology.js');
  const result = taskStatusSlices({total:5,queued:1,running:1,retry_wait:1,failed:2,recovery_exhausted:1});
  assert.deepEqual(Object.fromEntries(result.map(([key,count])=>[key,count])),
    {queued:1,running:1,retry_wait:1,failed:1,recovery_exhausted:1});
});

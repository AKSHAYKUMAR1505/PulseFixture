import React, {useEffect,useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import './style.css';

async function api(path, options={}) {
  const res = await fetch(path,{...options, headers:{'Content-Type':'application/json', ...options.headers}});
  const data = await res.json().catch(()=>null);
  if (!res.ok) {
    const detail=data?.detail;
    throw new Error(typeof detail==='string'?detail:Array.isArray(detail)?detail.map(x=>x.msg).join('; '):'API error '+res.status);
  }
  return data;
}
const fmt = iso => iso ? new Date(iso).toLocaleString() : 'Not scheduled';
const label = state => ({up:'Up',down:'Down',unknown:'Not checked'}[state] ?? state);
function Badge({state}){return <span className={'badge '+state}>{label(state)}</span>}

function App(){
  const [monitors,setMonitors]=useState(null), [selection,setSelection]=useState(null), [history,setHistory]=useState(null);
  const [transport,setTransport]=useState(null), [url,setUrl]=useState(''), [interval,setInterval]=useState('60');
  const [simulation,setSimulation]=useState('');
  const [error,setError]=useState(''), [historyError,setHistoryError]=useState(''), [message,setMessage]=useState('');
  const [busy,setBusy]=useState(false), [refreshing,setRefreshing]=useState(false);
  const historyToken=useRef(0), listToken=useRef(0), pending=useRef(false);
  const active=monitors?.find(m=>m.id===selection);
  async function loadList(){
    const token=++listToken.current;
    setRefreshing(true);setError('');
    try {
      const [health,list]=await Promise.all([api('/health'),api('/monitors')]);
      if(token!==listToken.current)return;
      setTransport(health.transport);setMonitors(list);
      setSelection(old=>list.some(m=>m.id===old)?old:list[0]?.id??null);
    } catch(e){if(token===listToken.current){setTransport(null);setError(e.message)}}
    finally{if(token===listToken.current)setRefreshing(false)}
  }
  async function loadHistory(id){
    const token=++historyToken.current;
    setHistory(null);setHistoryError('');
    if(id===null)return;
    try {
      const [checks,events]=await Promise.all([api('/monitors/'+id+'/checks'),api('/monitors/'+id+'/events')]);
      if(token===historyToken.current)setHistory({id,checks,events});
    }catch(e){if(token===historyToken.current)setHistoryError(e.message)}
  }
  useEffect(()=>{loadList()}, []);
  useEffect(()=>{loadHistory(selection);return()=>{historyToken.current++}},[selection]);
  async function run(action,success, nextId){
    if(pending.current)return;
    pending.current=true;setBusy(true);setMessage('');setError('');
    try{
      const result=await action();
      if(nextId)setSelection(result.id);
      setMessage(success(result));
      await loadList();
      await loadHistory(nextId?result.id:selection);
      return true;
    }catch(e){setError(e.message);return false}
    finally{pending.current=false;setBusy(false)}
  }
  async function register(event){
    event.preventDefault();
    const seconds=Number(interval);
    if(!Number.isInteger(seconds)||seconds<30||seconds>86400){setError('Interval must be a whole number between 30 and 86400 seconds.');return}
    const sequence=simulation.trim()?simulation.split(',').map(value=>value.trim().toLowerCase()):null;
    if(sequence&&(sequence.length>20||sequence.some(value=>!['up','down'].includes(value)))){setError('Simulation must contain 1–20 comma-separated up or down outcomes.');return}
    if(await run(()=>api('/monitors',{method:'POST',body:JSON.stringify({url:url.trim(),interval_seconds:seconds,simulation_sequence:sequence})}),r=>'Monitor #'+r.id+' is registered. Duplicate registration keeps its existing schedule and fixture.',true)){setUrl('');setSimulation('')}
  }
  async function refresh(){await loadList();await loadHistory(selection)}
  return <main>
    <header><div className="brand"><div className="logo" aria-hidden="true">PF</div><div><h1>PulseFixture</h1><p>Phase 3 • local monitoring dashboard</p></div></div><span className="mode">SIMULATED ONLY</span></header>
    <section className="notice"><strong>No website traffic is sent.</strong> This private learning dashboard uses the Phase 2 API's simulated transport. The default simulated check records 200 and 25ms; optional fixtures define synthetic outcomes. Results are not measured Internet uptime. <code>{transport?'API: '+transport:'API: unverified'}</code></section>
    <div className="summary">
     <article><span>Monitors</span><strong>{monitors?.length??'—'}</strong></article>
     <article><span>Up</span><strong>{monitors?.filter(m=>m.state==='up').length??'—'}</strong></article>
     <article><span>Down</span><strong>{monitors?.filter(m=>m.state==='down').length??'—'}</strong></article>
     <article><span>Not checked</span><strong>{monitors?.filter(m=>m.state==='unknown').length??'—'}</strong></article>
    </div>
    {error&&<div role="alert" className="error">{error} {transport===null&&'Check that the local API is running and try Refresh.'}</div>}
    {message&&<p role="status" className="success">{message}</p>}
    <section className="panel"><h2>Add monitor</h2><form onSubmit={register}>
      <label>Target URL<input value={url} onChange={e=>setUrl(e.target.value)} type="url" placeholder="https://example.com/" maxLength={2048} required/></label>
      <label>Interval (seconds)<input value={interval} onChange={e=>setInterval(e.target.value)} type="number" min="30" max="86400" step="1" required/></label>
      <label>Simulation sequence (optional)<input value={simulation} onChange={e=>setSimulation(e.target.value)} type="text" placeholder="down, down, up" maxLength={160}/></label>
      <button disabled={busy||refreshing||transport!=='simulated'} type="submit">Add monitor</button>
    </form><p className="muted">Use a non-sensitive synthetic example URL. Registration stores a URL, not a live connection. Enter up to 20 comma-separated outcomes (up or down); each check advances one step and the last outcome holds. Leave blank for the default healthy simulation.</p></section>
    <section className="panel"><div className="section-head"><h2>Monitored endpoints</h2><div className="actions"><button disabled={busy||refreshing} className="secondary" onClick={refresh}>Refresh</button><button disabled={busy||refreshing||transport!=='simulated'} onClick={()=>run(()=>api('/worker/tick',{method:'POST'}),r=>'Worker processed '+r.processed+' due monitor(s).')}>Run worker tick</button></div></div>
      {refreshing&&<p role="status">Loading monitors…</p>}
      {!monitors&&!refreshing&&<p className="muted">No data loaded.</p>}
      {monitors?.length===0&&<p className="empty">No monitors yet. Add a synthetic URL above to begin.</p>}
      {!!monitors?.length&&<div className="table-scroll"><table><thead><tr><th>Endpoint</th><th>Status</th><th>Interval</th><th>Next due</th></tr></thead><tbody>{monitors.map(m=><tr key={m.id} className={selection===m.id?'selected':''}><td><button className="link" disabled={busy||refreshing} onClick={()=>setSelection(m.id)} aria-pressed={selection===m.id}>{m.url}</button></td><td><Badge state={m.state}/></td><td>{m.interval_seconds??'—'} s</td><td>{fmt(m.due_at)}</td></tr>)}</tbody></table></div>}
    </section>
    <section className="panel"><div className="section-head"><div><h2>Monitor details</h2><p className="muted">{active?.url??'Select a monitor to view its checks.'}</p></div>{active&&<button disabled={busy||refreshing||transport!=='simulated'} onClick={()=>run(()=>api('/monitors/'+active.id+'/check',{method:'POST'}),r=>'Simulated check #'+r.check_id+' completed.')}>Run simulated check</button>}</div>
    {active&&<><p><Badge state={active.state}/></p>{active.simulation&&<p className="muted">Fixture: {active.simulation.sequence.join(', ')}. Next check: {active.simulation.sequence[active.simulation.next_index]} (step {active.simulation.next_index+1}/{active.simulation.sequence.length}; final step holds).</p>}{historyError?<p className="error" role="alert">{historyError}</p>:history?.id!==active.id?<p role="status">Loading history…</p>:<>
      <h3>Check history</h3>{!history.checks.length?<p className="empty">No checks recorded yet.</p>:<div className="table-scroll"><table><thead><tr><th>Checked at</th><th>Status</th><th>HTTP</th><th>Time</th><th>Attempts</th><th>Detail</th></tr></thead><tbody>{history.checks.map(c=><tr key={c.id}><td>{fmt(c.checked_at)}</td><td><Badge state={c.state}/></td><td>{c.status_code??'—'}</td><td>{c.latency_ms} ms</td><td>{c.attempts}</td><td>{c.detail}</td></tr>)}</tbody></table></div>}
      <h3>Incident and recovery events</h3>{!history.events.length?<p className="empty">No incidents or recoveries recorded.</p>:<ul>{history.events.map(e=><li key={e.id}>{fmt(e.created_at)} — {e.kind}</li>)}</ul>}
    </>}</>}
    </section><footer>Local only • no authentication • no background monitoring • <a href="/docs">Explore API documentation</a></footer>
  </main>
}
createRoot(document.getElementById('root')).render(<App/>);

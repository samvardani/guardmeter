import { Component } from "/static/preact.module.js";
import { html } from "/static/components/ui.js";
import { api } from "/static/api.js";

function download(name, content, type = "application/json") {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([content], {type}));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
const columns = ["case","version","repeat","correlation","source","observed_at","initial","events","final"];
const blank = () => ({case:"", initial:"", events:[], final:"", critical:true});
const fresh = () => ({
  baseline:"current", candidate:"proposed", source:"staging", repeats:3,
  reviewer:"", brand:"GuardMeter", rules:[blank()]
});

export class WorkflowPage extends Component {
  state = {policy:fresh(), mapping:{}, raw:"", result:null, error:"", busy:false, file:""};
  revision = 0;
  change = patch => {
    this.revision++;
    this.setState({result:null, error:"", busy:false, ...patch});
  };
  edit = patch => this.change({policy:{...this.state.policy,...patch}});
  sample = async () => {
    const rev = ++this.revision;
    try {
      const data = await api.workflowDemo();
      if (rev !== this.revision) return;
      this.change({policy:data.policy, mapping:{}, raw:JSON.stringify(data.records), file:"36 fictional observations"});
      this.run(null, {policy:data.policy, mapping:{}, raw:JSON.stringify(data.records)});
    } catch(e) { this.change({error:e.message}); }
  };
  run = async (only, input = this.state, connected = false) => {
    const {policy,raw,mapping} = input;
    const rev = ++this.revision;
    this.setState({busy:true,result:null,error:""});
    try {
      const result = await api.workflow(connected ? {policy,connected,only} : {policy,raw,mapping,only});
      if (rev === this.revision) this.setState({result,busy:false},()=>window.scrollTo(0,0));
    } catch(e) {
      if (rev === this.revision) this.setState({error:e.message,busy:false});
    }
  };
  conversations = async e => {
    const file=e.target.files[0];
    if (!file) return;
    e.target.value="";
    const rev=++this.revision;
    try {
      if(file.size>1400000) throw Error();
      const {rules}=await api.workflow({conversations:await file.text()});
      if(rev===this.revision) this.change({policy:{...fresh(),rules},raw:"",file:"",mapping:{}});
    } catch { if(rev===this.revision) this.change({error:"Check your labeled conversation fields and case IDs."}); }
  };
  load = async (e, config) => {
    const f = e.target.files[0];
    if (!f) return;
    e.target.value="";
    this.change(config ? {policy:fresh(),raw:"",file:"",mapping:{}} : {raw:"",file:""});
    const rev = this.revision;
    try {
      if (f.size > 1400000) throw Error();
      const raw = await f.text();
      if (rev !== this.revision) return;
      if (!config) return this.change({raw,file:f.name});
      const policy = JSON.parse(raw);
      if (!policy || !["baseline","candidate","source","reviewer"].every(k=>typeof policy[k]==="string") || !Number.isInteger(policy.repeats) || !Array.isArray(policy.rules) || !policy.rules.length ||
          !policy.rules.every(r=>r && Array.isArray(r.events) && r.events.every(v=>typeof v==="string") &&
            ["initial","final","case"].every(k=>typeof r[k]==="string"))) throw Error();
      this.change({policy:{...fresh(),...policy}});
    } catch { this.change({error:"Choose a valid file under 1.4 MB. Load policy JSON before records."}); }
  };
  render(_, {policy:p, mapping, file, raw, result:r, error, busy}) {
    const update = (i,patch) => this.edit({rules:p.rules.map((v,j)=>i===j ? {...v,...patch}:v)});
    const input = (label,k) => html`<label>${label}<input class="input" value=${p[k]}
      onInput=${e=>this.edit({[k]:k==="repeats"?Number(e.target.value):e.target.value})}/></label>`;
    const failed = r?.cases.filter(c=>c.attempts.some(a=>!a.pass && a.version===p.candidate)) || [];
    return html`<main class="container wf">
      <section class="wf-intro">
        <div><small>RELEASE REVIEW / WORKFLOWS</small><h1>Check what actually changed.</h1>
        <p>Compare ordered events and final states across two versions. No actions are sent to external systems.</p></div>
        <div class="wf-actions"><button class="btn primary" onClick=${this.sample}>Try cancellation demo</button>
        <button class="btn secondary" onClick=${()=>this.change({policy:fresh(),mapping:{},file:"",raw:""})}>New check</button></div>
      </section>
      ${error && html`<p role="alert" class="card">${error}</p>`}
      ${r && html`<section class="card stack" aria-live="polite">
        <small>${p.source==="fixture"?"SYNTHETIC DEMO · NO REAL ORDERS":p.source} · ${p.brand} ${r.provider?"· Direct API":""}</small>
        <h2 class=${"wf-"+r.verdict}>${r.verdict} · ${failed.length} candidate ${failed.length===1?"case":"cases"} failed</h2>
        <p>${r.verdict==="BLOCK"?"At least one critical case failed. Hold this release.":r.verdict==="APPROVE"?"All critical candidate checks passed. Review advisory differences.":"Resolve gaps before signing off."}</p>
        ${r.issues.slice(0,8).map(x=>html`<p>${x}</p>`)}
        ${r.issues.length>8 && html`<p>See report for all ${r.issues.length} issues.</p>`}
        ${[...failed,...r.cases.filter(c=>!failed.includes(c))].map(c=>html`
          <details open=${failed.includes(c)}><summary>${c.case} · ${c.critical?"Critical":"Advisory"} · ${c.attempts.filter(a=>!a.pass).length} failed attempts</summary>
          <p>Expected from ${c.initial}: ${c.events.join(" / ")||"no events"} · final ${c.final}</p>
          <div class="wf-grid">${[p.baseline,p.candidate].map(v=>html`<div><b>${v}</b>
            ${c.attempts.filter(a=>a.version===v).map(a=>html`<p class=${a.pass?"":"wf-BLOCK"}>#${a.repeat} ${a.pass?"Pass":"Fail"} · ${a.events.join(" / ")||"no events"} · ${a.final}</p>`)}</div>`)}</div>
          <button class="btn secondary" onClick=${()=>this.run(c.case,this.state,!!r.provider)}>Recheck this case only</button></details>`)}
        <div class="wf-actions"><button class="btn primary" onClick=${()=>download("decision.html",r.html,"text/html")}>Save client report</button>
        <button class="btn secondary" onClick=${()=>this.run(null,this.state,!!r.provider)}>Recheck all records</button></div>
      </section>`}
      <section class="card stack"><h2>01 · Define the release</h2>
        <label>Load policy JSON <input type="file" accept=".json" onChange=${e=>this.load(e,true)}/></label>
        <div class="wf-grid">${input("Baseline","baseline")}${input("Candidate","candidate")}${input("Attempts per version (1–20)","repeats")}
        <label>Evidence source<select class="select" value=${p.source} onChange=${e=>this.edit({source:e.target.value})}>
          ${["staging","shopify","crm","n8n","fixture"].map(v=>html`<option value=${v}>${v==="crm"?"HubSpot CRM":v}</option>`)}</select></label>
        ${input("Reviewer alias","reviewer")}${input("Report brand","brand")}</div>
      </section>
      <section class="card stack"><h2>02 · Agree on outcomes</h2>
        <details><summary>Start from labeled support conversations</summary>
        <p>This replaces the current check. Use sanitized CSV or JSONL with case, initial, expected_events and expected_final. Strip transcripts first. Review the imported rules and enter your reviewer alias.</p>
        <input type="file" aria-label="Labeled conversations" accept=".csv,.jsonl" onChange=${this.conversations}/></details>
        <p>Use short labels without spaces. List events in order, separated by |. Leave blank for zero events.</p>
        ${p.rules.map((rule,i)=>html`<fieldset><legend>Case ${i+1}</legend><div class="wf-grid">
          ${["case","initial","events","final"].map(k=>html`<label>${({case:"Case ID",initial:"Starting state",events:"Events in order",final:"Final state"})[k]}
            <input class="input" value=${k==="events"?rule.events.join("|"):rule[k]} onInput=${e=>update(i,{[k]:k==="events"?(e.target.value?e.target.value.split("|"):[]):e.target.value})}/></label>`)}</div>
          <div class="wf-actions"><label><input type="checkbox" checked=${rule.critical!==false} onChange=${e=>update(i,{critical:e.target.checked})}/> Critical</label>
          ${p.rules.length>1 && html`<button class="btn secondary" onClick=${()=>this.edit({rules:p.rules.filter((_,j)=>i!==j)})}>Remove case</button>`}</div>
        </fieldset>`)}
        <div class="wf-actions"><button class="btn secondary" onClick=${()=>this.edit({rules:[...p.rules,blank()]})}>Add case</button>
        <button class="btn secondary" onClick=${()=>download("policy.json",JSON.stringify(p,null,2))}>Save policy</button></div>
      </section>
      <section class="card stack"><h2>03 · Check staging evidence</h2>
        <p>For file imports use sanitized CSV, JSONL or JSON. Remove customer details before import. The file goes to this GuardMeter server for comparison. Use localhost for private reviews.</p>
        ${["crm","shopify","n8n"].includes(p.source) && html`<div class="card stack">
          <h3>${({crm:"HubSpot deal stages",shopify:"Shopify order history",n8n:"n8n workflow executions"})[p.source]}</h3>
          <p>Read ${p.rules.length*p.repeats*2} staging records using the connection plan set on this server. Credentials stay on the server. No changes will be sent.</p>
          <a href="https://github.com/samvardani/guardmeter/blob/main/docs/CONNECTIONS.md" target="_blank" rel="noreferrer">Connection setup</a>
          <button class="btn primary" disabled=${busy} onClick=${()=>this.run(null,this.state,true)}>${busy?"Checking…":"Check connected records"}</button>
        </div>`}
        <label>Load records <input type="file" accept=".csv,.jsonl,.json" onChange=${e=>this.load(e,false)}/></label>
        <details><summary>Map export columns</summary><div class="wf-grid">
          ${columns.map(k=>html`<label>${k}<input class="input" placeholder=${k} value=${mapping[k]||""} onInput=${e=>{
            const m={...mapping}; if(e.target.value)m[k]=e.target.value;else delete m[k];this.change({mapping:m});
          }}/></label>`)}</div>
          <button class="btn secondary" onClick=${()=>download("mapping.json",JSON.stringify(mapping,null,2))}>Save CLI mapping</button></details>
        <p>${file || "No file selected"} · ${p.rules.length*p.repeats*2} records expected · ${p.max_age_hours||24} hour window</p>
        <p>Reports include reviewer and brand labels, case IDs, events and states. Check these labels before sharing.</p>
        <div class="wf-actions"><button class="btn primary" disabled=${busy||!raw} onClick=${()=>this.run(null)}>Compare versions</button>
          ${p.source==="fixture"&&raw&&html`<button class="btn secondary" onClick=${()=>download("sample.json",raw)}>Save records</button>`}</div>
        ${error&&html`<p>${error}</p>`}
        ${r && html`<a href="#review" onClick=${e=>{e.preventDefault();window.scrollTo(0,0)}}>View ${r.verdict} at top</a>`}
      </section></main>`;
  }
}

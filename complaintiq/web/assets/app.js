import {number, percent, category, el, table, bars, drawTrend} from './charts.js';

const $ = id => document.getElementById(id);
const filters = $('filters');
const pages = new Map([['overview','Overview'],['classifier','Classifier'],['assistant','Assistant'],['evidence','Evidence']]);
let config, activeScope, productRows = [], trendRows = [], grain = 'monthly', smaller = false;
let generation = 0, trendGeneration = 0, controller, trendController;
const dateText = iso => new Intl.DateTimeFormat('en-US',{timeZone:'UTC',month:'short',day:'numeric',year:'numeric'}).format(new Date(iso));
const day = (value, offset) => new Date(Date.parse(value)+offset*86400000).toISOString().slice(0,10);
const examples = {
  card:'Synthetic example: My credit card was charged twice for one purchase. I disputed the duplicate charge, but it is still on my statement.',
  credit:'Synthetic example: My credit report shows a delinquent account that I never opened. I disputed the account and asked the credit bureau to correct the report.',
  mortgage:'Synthetic example: My mortgage servicer applied my monthly payment to the wrong account and incorrectly added a late fee to my home loan.'
};

function notice(id, message, error = false) {
  const box = $(id); box.textContent = message; box.hidden = !message; box.classList.toggle('error',error);
}
async function api(path, {body, signal, timeout = 15000} = {}) {
  const deadline = AbortSignal.timeout(timeout);
  const response = await fetch(path, {method:body ? 'POST':'GET', headers:body ? {'Content-Type':'application/json'} : {},
    body:body ? JSON.stringify(body) : undefined, cache:'no-store', signal:signal ? AbortSignal.any([signal,deadline]) : deadline});
  const data = await response.json();
  return {status:response.status, ok:response.ok, data};
}
function route(focus = false) {
  const target = location.hash.slice(1);
  if (target === 'main') return;
  const current = pages.has(target) ? target : 'overview';
  for (const id of pages.keys()) { $(id).hidden = id !== current; }
  for (const item of document.querySelectorAll('nav a')) {
    if (item.hash === `#${current}`) item.setAttribute('aria-current','page'); else item.removeAttribute('aria-current');
  }
  $('crumb').textContent = pages.get(current);
  document.title = `ComplaintIQ · ${pages.get(current)}`;
  if (focus) {
    $('main').focus({preventScroll:true});
    requestAnimationFrame(() => window.scrollTo(0,0));
  }
  redraw();
}
function filterScope() {
  if (config.profile === 'public') {
    return {start:config.start_date,through:day(config.end_date_exclusive,-1),params:new URLSearchParams()};
  }
  const values = new FormData(filters);
  const start = values.get('start'), through = values.get('through');
  if (!start || !through || start > through) throw new Error('Invalid date range');
  const params = new URLSearchParams({start_date:start,end_date:day(through,1)});
  for (const key of ['product','state','submission_channel']) if (values.get(key)) params.set(key,values.get(key));
  return {start,through,params};
}
function resetFilters() {
  filters.elements.start.value = config.start_date;
  filters.elements.through.value = day(config.end_date_exclusive,-1);
  for (const key of ['product','state','submission_channel']) filters.elements[key].value = '';
}
async function configure() {
  try {
    const {ok,data} = await api('/v1/ui/config'); if (!ok) throw new Error('Configuration unavailable');
    config = data;
    for (const name of ['start','through']) {
      filters.elements[name].min = config.start_date;
      filters.elements[name].max = day(config.end_date_exclusive,-1);
    }
    $('coverage').textContent = `${dateText(config.start_date)} – ${dateText(day(config.end_date_exclusive,-1))}`;
    const opts = {product:config.products,state:config.states,submission_channel:config.channels};
    for (const [name, options] of Object.entries(opts)) {
      for (const value of options) {
        const option = el('option',category(value,name)); option.value = value; filters.elements[name].append(option);
      }
    }
    $('assistant-availability').textContent = config.assistant_enabled ? 'Local model configured' : 'Local assistant unavailable';
    if (config.profile === 'public') {
      filters.hidden = true;
      $('daily').hidden = true;
      $('state-heading').textContent = 'Complaints by region';
      $('state-description').textContent = 'U.S. Census regions, other jurisdictions and missing state';
      $('state-summary').textContent = 'View all region data';
      $('public-scope').hidden = false;
    }
    if (config.profile === 'demo') {
      $('snapshot-label').textContent = 'Synthetic walkthrough';
      $('demo-scope').hidden = false;
    }
    if (['public','demo'].includes(config.profile)) {
      for (const [id, status] of [['classify-form','classify-status'],['assistant-form','assistant-status']]) {
        $(id).querySelectorAll('textarea,button').forEach(control => {control.disabled = true;});
        notice(status,'Available in the full local profile. This demo serves aggregate analytics.');
      }
      $('assistant-availability').textContent = 'Full local profile only';
    }
    filters.querySelector('button[type=submit]').disabled = false;
    $('reset').disabled = false;
    resetFilters(); await loadAnalytics();
  } catch {
    $('analytics-results').hidden = true;
    notice('analytics-status','Could not load the local data configuration. Reload this page to retry.',true);
    $('assistant-availability').textContent = 'Local service status unavailable';
  }
}
function redraw() { if (activeScope) drawTrend($('chart'),trendRows,grain,activeScope.start,activeScope.through); }
function setTrend(rows) {
  trendRows = rows;
  $('chart-empty').hidden = rows.length > 0;
  $('trend-table').replaceChildren(table(['Period','Complaints','Timely','Untimely','Unknown'], rows.map(item => [item.period_start,
    number(item.complaint_count),number(item.timely_response_count),number(item.untimely_response_count),number(item.unknown_response_count)]),'Complaint trend'));
  redraw();
}
function ranked(id, rows, dim, count) {
  $(`${id}-chart`).replaceChildren(bars(rows.slice(0,count), rows, dim));
  $(`${id}-table`).replaceChildren(table(['Category','Complaints','Share'],rows.map(row => [category(row.category,dim),number(row.complaint_count),percent(row.complaint_share)]),`${dim} distribution`));
}
function products() {
  const view = smaller ? productRows.slice(1) : productRows;
  $('product-chart').replaceChildren(bars(view.slice(0,5),view,'product'));
  const toggle = $('scale-product'); toggle.hidden = productRows.length < 2;
  toggle.setAttribute('aria-pressed',String(smaller));
  toggle.textContent = smaller ? `Restore ${category(productRows[0]?.category,'product')}` : 'Compare smaller categories';
}
async function loadAnalytics() {
  if (!config) return;
  let scope;
  try { scope = filterScope(); } catch { notice('analytics-status','Choose a start date on or before the through date.',true); return; }
  controller?.abort(); trendController?.abort();
  controller = new AbortController();
  const request = ++generation, trendRequest = ++trendGeneration;
  const options = {signal:controller.signal};
  const params = scope.params.toString();
  $('analytics-results').setAttribute('aria-busy','true');
  notice('analytics-status','Loading complaint metrics…');
  try {
    const result = await Promise.all([
      api(`/v1/analytics/kpis?${params}`, options), api(`/v1/analytics/quality?${params}`, options),
      api(`/v1/analytics/trends?${params}&grain=${grain}`, options),
      ...['product','state','submission_channel'].map(dim => api(`/v1/analytics/distributions?${params}&dimension=${dim}`, options))
    ]);
    if (request !== generation) return;
    if (result.some(item => !item.ok)) throw new Error('Analytics unavailable');
    const [kpi,quality,trend,product,state,channel] = result.map(item => item.data);
    activeScope = scope;
    $('stat-count').textContent = number(kpi.complaint_count);
    $('stat-timely').textContent = percent(kpi.timely_response_rate);
    $('stat-untimely').textContent = number(kpi.untimely_response_count);
    $('stat-state').textContent = number(quality.missing_state_count);
    $('stat-period').textContent = `${dateText(scope.start)} – ${dateText(scope.through)}`;
    $('stat-unknown').textContent = `${number(kpi.unknown_response_count)} unknown status`;
    ranked('product',product,'product',5); ranked('state',state,'state',5); ranked('channel',channel,'submission_channel',5);
    productRows = product; smaller = false; products();
    $('analytics-results').hidden = false;
    if (trendRequest === trendGeneration) setTrend(trend); else void loadTrend();
    notice('analytics-status',kpi.complaint_count ? '' : 'No complaints match the selected filters.');
  } catch {
    if (request !== generation) return;
    $('analytics-results').hidden = true;
    notice('analytics-status','Local analytics is unavailable. Check API readiness and retry Apply.',true);
  } finally { if (request === generation) $('analytics-results').setAttribute('aria-busy','false'); }
}
async function loadTrend() {
  if (!activeScope) return;
  trendController?.abort(); trendController = new AbortController();
  const request = ++trendGeneration, parent = generation;
  const status = $('chart-empty'); status.textContent = 'Loading trend…'; status.hidden = false;
  trendRows = []; redraw();
  try {
    const result = await api(`/v1/analytics/trends?${activeScope.params}&grain=${grain}`,{signal:trendController.signal});
    if (request !== trendGeneration || parent !== generation) return;
    if (!result.ok) throw new Error('Trend unavailable');
    status.textContent = 'No trend data in this selection.'; setTrend(result.data);
  } catch {
    if (request === trendGeneration && parent === generation) status.textContent = 'Could not load the trend. Select a period to retry.';
  }
}

function facts(items) {
  const list = el('dl',null,'fact-list');
  for (const [name,value] of items) { const row = el('div'); row.append(el('dt',name),el('dd',value)); list.append(row); }
  return list;
}
async function classify(event) {
  event.preventDefault();
  const button = event.currentTarget.querySelector('button[type=submit]'), input = $('narrative');
  const text = input.value.trim();
  if (!text || text.length > 12000) {notice('classify-status','Enter between 1 and 12,000 characters.',true); return;}
  button.disabled = true; $('classification').replaceChildren(); notice('classify-status','Running the local classifier…');
  try {
    const {ok,status,data} = await api('/v1/classify',{body:{narrative:text}});
    if (!ok) {notice('classify-status',status === 503 ? 'The local classifier or its frozen artifacts are unavailable.' : 'Classification failed. Check the input and retry.',true); return;}
    const review = data.human_review ? 'Human review required' : 'Eligible under the review policy';
    $('classification').append(el('span',review,`tag${data.human_review ? ' warn' : ''}`),
      facts([['Predicted product',data.predicted_category ?? 'Unavailable'],['Calibrated confidence',percent(data.calibrated_confidence)],['Model version',data.model_version]]));
    notice('classify-status','');
  } catch {notice('classify-status','Could not complete the local classification request. Retry when the API is available.',true);}
  finally {button.disabled = false;}
}
function renderAssistant(data) {
  const root = $('assistant-answer');
  const modes = {answered:'Grounded in snapshot',partial:'Partial answer',clarification:'Clarification needed',unsupported:'Outside supported scope',unavailable:'Unavailable',timeout:'Timed out',failed:'Answer unavailable'};
  const status = data.interpretation === 'documentation_only' ? 'From documentation' : (modes[data.status] ?? 'Answer unavailable');
  root.replaceChildren(el('span',status,`tag${data.status === 'answered' ? '' : ' warn'}`), el('p',data.response,'answer-text'));
  if (data.model) root.append(el('div',`${data.model} · ${data.provider} · ${data.tool_backend} tools`,'answer-meta'));
  if (data.numerical_evidence === 'validated_tool_results') {
    root.append(el('div','Numerical evidence comes from validated tool results for the applied scope.','answer-meta'));
    for (const item of data.metrics) {
      const {start_date,end_date,product,state,submission_channel,direction,limit} = item.scope;
      const scope = [start_date && end_date ? `${dateText(start_date)} through ${dateText(day(end_date,-1))}` : '',
        product && category(product,'product'), state && category(state,'state'), submission_channel && category(submission_channel,'submission_channel'),
        direction && limit ? `${direction === 'lowest' ? 'Bottom' : 'Top'} ${limit}` : ''].filter(Boolean);
      if (scope.length) root.append(el('div',scope.join(' · '),'answer-meta'));
    }
  }
  if (data.coverage_start && data.coverage_end_exclusive) root.append(el('div',`Snapshot: ${dateText(data.coverage_start)} – ${dateText(day(data.coverage_end_exclusive,-1))}`,'answer-meta'));
  if (data.sources?.length) {
    root.append(el('h3','Sources'));
    const list = el('ul');
    const allowed = 'https://www.consumerfinance.gov/data-research/consumer-complaints/';
    for (const source of data.sources) {
      const li = el('li');
      if (source.location === allowed) {
        const link = el('a',source.title); link.href = allowed; link.target = '_blank'; link.rel = 'noopener noreferrer'; li.append(link);
      } else li.append(el('span',source.title));
      li.append(el('span',` · ${source.chunk_id}`,'answer-meta')); list.append(li);
    }
    root.append(list);
  }
  if (data.tools_used?.length) root.append(el('h3','Tools executed'), el('p',data.tools_used.join(' · '),'answer-meta'));
  if (data.metrics?.length) {
    const detail = el('details'); detail.append(el('summary','Inspect verified metric values'));
    for (const item of data.metrics) {
      detail.append(el('h3',item.tool.replaceAll('_',' ')));
      detail.append(el('pre',JSON.stringify({scope:item.scope,values:item.values},null,2),'answer-text'));
    }
    root.append(detail);
  }
}
async function ask(event) {
  event.preventDefault();
  const button = event.currentTarget.querySelector('button[type=submit]');
  const question = $('question').value.trim();
  if (question.length < 3 || question.length > 1000) {notice('assistant-status','Enter a question from 3 to 1,000 characters.',true); return;}
  button.disabled = true; $('assistant-answer').replaceChildren(); notice('assistant-status','Checking the question with the local assistant…');
  try {
    const {data,status} = await api('/v1/assistant/query',{body:{question},timeout:95000});
    if (!data.status) throw new Error('Malformed response');
    renderAssistant(data); notice('assistant-status','');
    if (status === 503) $('assistant-availability').textContent = 'Local assistant unavailable';
    else if (status === 200 && config?.assistant_enabled) $('assistant-availability').textContent = 'Local model configured';
  } catch (error) {
    notice('assistant-status',error.name === 'TimeoutError' ? 'The local request timed out. Try a narrower question.' : 'Could not reach the local assistant. Check API readiness and retry.',true);
  } finally {button.disabled = false;}
}

window.addEventListener('hashchange',() => route(true));
for (const link of document.querySelectorAll('nav a, a.brand')) link.addEventListener('click',event => {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (location.hash !== link.hash) history.pushState(null,'',link.hash);
  route(true);
});
new ResizeObserver(redraw).observe($('chart'));
filters.querySelector('button[type=submit]').disabled = true; $('reset').disabled = true;
filters.addEventListener('submit',event => {event.preventDefault(); void loadAnalytics();});
$('reset').addEventListener('click',() => {if (config) {resetFilters(); void loadAnalytics();}});
for (const value of ['monthly','daily']) $(value).addEventListener('click',() => {
  grain = value; for (const item of ['monthly','daily']) $(item).setAttribute('aria-pressed',String(item === value));
  void loadTrend();
});
$('scale-product').addEventListener('click',() => {smaller = !smaller; products();});
const updateLength = () => {$('character-count').textContent = `${number($('narrative').value.length)} / 12,000 characters`;};
$('narrative').addEventListener('input',updateLength);
for (const button of document.querySelectorAll('[data-example]')) button.addEventListener('click',() => {$('narrative').value = examples[button.dataset.example]; updateLength(); $('narrative').focus();});
for (const button of document.querySelectorAll('[data-question]')) button.addEventListener('click',() => {$('question').value = button.dataset.question; $('question').focus();});
$('clear-text').addEventListener('click',() => {$('narrative').value = ''; updateLength(); $('narrative').focus();});
$('classify-form').addEventListener('submit',classify);
$('assistant-form').addEventListener('submit',ask);
route(); void configure();

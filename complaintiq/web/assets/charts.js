export const number = value => value == null ? '—' : new Intl.NumberFormat('en-US').format(value);
export const percent = value => value == null ? '—' : new Intl.NumberFormat('en-US', {style:'percent', maximumFractionDigits:2}).format(value);
const compact = new Intl.NumberFormat('en-US', {notation:'compact', maximumFractionDigits:1});
const dateLabel = (date, grain) => new Intl.DateTimeFormat('en-US', {timeZone:'UTC', month:'short', ...(grain === 'daily' ? {day:'numeric'} : {year:'numeric'})}).format(new Date(date));
const labels = {CHECKING_SAVINGS:'Checking or savings', CREDIT_OR_PREPAID_CARD:'Credit or prepaid card', DEBT_CREDIT_MANAGEMENT:'Debt or credit management', PERSONAL_PAYDAY_TITLE_ADVANCE:'Personal, payday or title loan', VEHICLE_LOAN_LEASE:'Vehicle loan or lease', MONEY_TRANSFER:'Money transfer services', CREDIT_CARD:'Credit card', CREDIT_REPORTING:'Credit reporting', POSTAL_MAIL:'Postal mail'};
export function category(value, dimension) {
  if (value == null || value === 'MISSING') return 'Missing';
  if (dimension === 'state') return value;
  return labels[value] ?? value.toLowerCase().replaceAll('_',' ').replace(/^./, c => c.toUpperCase());
}
export function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}
export function table(headers, rows, caption) {
  const grid = el('table');
  if (caption) grid.append(el('caption', caption, 'sr-only'));
  const title = el('tr');
  for (const item of headers) { const cell = el('th', item); cell.scope = 'col'; title.append(cell); }
  const head = el('thead'); head.append(title); grid.append(head);
  const body = el('tbody');
  for (const row of rows) {
    const line = el('tr');
    row.forEach((value, i) => { const cell = el(i ? 'td' : 'th', value); if (!i) cell.scope = 'row'; line.append(cell); });
    body.append(line);
  }
  grid.append(body);
  return grid;
}
export function bars(rows, scaleRows, dimension) {
  if (!rows.length) return el('p', 'No complaints in this selection.', 'fine-print');
  const limit = Math.max(...scaleRows.map(row => row.complaint_count), 1);
  const root = el('div', null, 'bars');
  for (const item of rows) {
    const row = el('div', null, 'bar-row');
    const label = el('div', null, 'bar-label');
    const count = el('strong', number(item.complaint_count)); count.append(el('small', percent(item.complaint_share)));
    label.append(el('span', category(item.category, dimension)), count);
    const track = el('div', null, 'bar-track'); track.setAttribute('aria-hidden','true');
    const fill = el('span', null, 'bar-value'); fill.style.width = `${100 * item.complaint_count / limit}%`;
    track.append(fill); row.append(label, track); root.append(row);
  }
  return root;
}
export function drawTrend(canvas, rows, grain, start, through) {
  const {width, height} = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext('2d'); ctx.scale(ratio, ratio);
  if (!rows.length) return;
  const left = 43, right = width - 18, top = 25, bottom = height - 29;
  const peak = Math.max(...rows.map(row => row.complaint_count));
  const unit = 10 ** Math.floor(Math.log10(Math.max(peak, 1) / 4));
  const step = Math.max(1, Math.ceil(peak / 4 / unit) * unit);
  const max = step * 4;
  const y = value => bottom - value / max * (bottom - top);
  ctx.font = '11px Segoe UI, sans-serif';
  ctx.textBaseline = 'middle';
  for (let i = 0; i < 5; i++) {
    const value = step*i;
    ctx.strokeStyle = '#e4ecee'; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(left,y(value)); ctx.lineTo(right,y(value)); ctx.stroke();
    ctx.fillStyle = '#526776'; ctx.textAlign = 'right'; ctx.fillText(compact.format(value),left-8,y(value));
  }
  const first = grain === 'daily' ? Date.parse(start) : Date.parse(rows[0].period_start);
  const last = grain === 'daily' ? Date.parse(through) : Date.parse(rows.at(-1).period_start);
  const plotLeft = left + 10, plotRight = right - 10;
  const x = value => first === last ? (plotLeft + plotRight) / 2 : plotLeft + (value - first) / (last - first) * (plotRight - plotLeft);
  const groups = [];
  for (const row of rows) {
    const stamp = Date.parse(row.period_start);
    if (!groups.length || (grain === 'daily' && stamp - groups.at(-1).at(-1).stamp > 86400000)) groups.push([]);
    groups.at(-1).push({x:x(stamp), y:y(row.complaint_count), stamp, row});
  }
  for (const points of groups) {
    const area = ctx.createLinearGradient(0, top, 0, bottom); area.addColorStop(0, '#a6ded1a0'); area.addColorStop(1, '#e6f5f144');
    ctx.beginPath(); ctx.moveTo(points[0].x, bottom); for (const point of points) ctx.lineTo(point.x, point.y);
    ctx.lineTo(points.at(-1).x, bottom); ctx.closePath(); ctx.fillStyle = area; ctx.fill();
    ctx.beginPath(); points.forEach((point,i) => i ? ctx.lineTo(point.x,point.y) : ctx.moveTo(point.x,point.y));
    ctx.strokeStyle = '#087e75'; ctx.lineWidth = 2.7; ctx.lineJoin = 'round'; ctx.stroke();
    if (grain === 'monthly' || points.length === 1) for (const point of points) {
      ctx.beginPath(); ctx.arc(point.x,point.y,3.5,0,2*Math.PI); ctx.fillStyle = '#087e75'; ctx.fill();
      if (grain === 'monthly') {
        ctx.textAlign = 'center'; ctx.font = '600 11px Segoe UI, sans-serif'; ctx.fillStyle = '#075e57';
        ctx.fillText(number(point.row.complaint_count), Math.min(right-22, Math.max(left+25,point.x)), point.y-12);
      }
    }
  }
  ctx.font = '11px Segoe UI, sans-serif'; ctx.fillStyle = '#526776'; ctx.textAlign = 'center';
  const ticks = grain === 'monthly' ? rows.map(row => Date.parse(row.period_start)) : [...new Set(Array.from({length:width < 450 ? 3 : 5}, (_,i) => {
    const count = width < 450 ? 2 : 4; return first + Math.round((last-first)/86400000*i/count)*86400000;
  }))];
  for (const stamp of ticks) ctx.fillText(dateLabel(stamp,grain), Math.min(width-34,Math.max(left+22,x(stamp))), height-12);
}

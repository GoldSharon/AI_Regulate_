export const officer = 'Compliance officer';
export const states = ['Compliance review', 'Owner review', 'Published', 'Rejected'];
export const regulatory = {
  RBI: { name: 'Reserve Bank of India', field: 'Banking', domain: 'rbi.org.in' },
  SEBI: {
    name: 'Securities and Exchange Board of India',
    field: 'Capital markets',
    domain: 'sebi.gov.in',
  },
  IRDAI: {
    name: 'Insurance Regulatory and Development Authority of India',
    field: 'Insurance',
    domain: 'irdai.gov.in',
  },
};
export const enc = (value) => encodeURIComponent(String(value));
export const finished = (task) => /^(done|complete|completed|closed)$/i.test(task.status);
export function overdue(task, today = new Date()) {
  const localDate = [
    today.getFullYear(),
    String(today.getMonth() + 1).padStart(2, '0'),
    String(today.getDate()).padStart(2, '0'),
  ].join('-');
  return (
    !finished(task) && /^\d{4}-\d{2}-\d{2}$/.test(task.due_date || '') && task.due_date < localDate
  );
}
export const citationKey = (item) =>
  JSON.stringify([item.source_id, item.clause, item.page, item.quote]);
export const fmtVersion = (value) =>
  value == null ? '—' : /^v/i.test(String(value)) ? String(value) : `v${value}`;
export function fmtDate(value, time = false) {
  if (!value) return 'Not set';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('en-GB', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    ...(time ? { hour: '2-digit', minute: '2-digit' } : { timeZone: 'UTC' }),
  });
}
export function go(page, detail = '', origin = '', section = '') {
  window.location.hash = [page, detail, origin, section]
    .filter((value) => value !== '')
    .map(enc)
    .join('/');
}
export function readRoute() {
  try {
    const [page, detail, origin, section] = location.hash.slice(1).split('/').map(decodeURIComponent);
    return [page || 'dashboard', detail || '', Object.hasOwn(regulatory, origin) ? origin : '', ['tasks', 'audit'].includes(section) ? section : ''];
  } catch {
    return ['dashboard', ''];
  }
}
export async function api(path, body, format = 'json') {
  const isForm = body instanceof FormData;
  const response = await fetch(
    `/api/${path}`,
    body === undefined
      ? { cache: 'no-store' }
      : {
          method: 'POST',
          headers: isForm ? undefined : { 'Content-Type': 'application/json' },
          body: isForm ? body : JSON.stringify(body),
        },
  );
  if (!response.ok) {
    const text = await response.text();
    let detail;
    try {
      const data = JSON.parse(text);
      detail = data.detail ?? data.error ?? data.message;
    } catch {
      if (!text.includes('<')) detail = text.trim().slice(0, 300);
    }
    if (Array.isArray(detail)) detail = detail.map((item) => item.msg ?? String(item)).join('; ');
    throw Object.assign(
      new Error(
        (typeof detail === 'string' && detail) ||
          `Request failed (${response.status}). Check the workspace service and try again.`,
      ),
      { status: response.status },
    );
  }
  if (format !== 'json') {
    if (response.headers.get('content-type')?.includes('text/html'))
      throw new Error('The service returned a web page instead of the requested file.');
    const blob = await response.blob();
    if (!blob.size || (format === 'pdf' && !(await blob.slice(0, 5).text()).startsWith('%PDF-')))
      throw new Error(`The service did not return a valid ${format.toUpperCase()} file.`);
    return blob;
  }
  if (response.status === 204) return null;
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    throw new Error('The workspace service returned an unreadable response.');
  }
}
export function validateWorkspace(data) {
  if (
    !data ||
    ['findings', 'sources', 'rules', 'controls', 'audit', 'tasks'].some(
      (key) => !Array.isArray(data[key]),
    )
  )
    throw new Error('Workspace response is incomplete. Please refresh.');
  return data;
}

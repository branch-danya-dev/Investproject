export type Money = string | null;
export const tabs = { home: 'Главная', assets: 'Портфель', forecast: 'Прогноз', ideas: 'Рекомендации' };
export type Page = keyof typeof tabs | 'settings';
export type Navigate = (page: Page) => void;

export const monthLabel = (key: string, short = false) => new Date(key + '-01T00:00:00Z')
  .toLocaleDateString('ru-RU', { month: short ? 'short' : 'long', year: short ? undefined : 'numeric', timeZone: 'UTC' })
  .replace(/ г\.$|\.$/, '');
export function stamp(value: Money) {
  return value ? new Date(value).toLocaleString('ru-RU', { timeZone: 'Europe/Moscow', day: '2-digit',
    month: 'short', hour: '2-digit', minute: '2-digit' }) + ' МСК' : 'Нет данных';
}
export const current = (expiry: Money, now: number) => !!expiry && Date.parse(expiry) > now;

type Quote = { book_at: string; ask_pct: string; annual_pct: string; fee: string; accrued: string; total: string;
  board: string; corporate?: { rating: string | null; spread_pct?: string; turnover: string } | null };
const numeric = (v: string | undefined) => typeof v === 'string' && /^\d+(\.\d+)?$/.test(v);
const positive = (v: string | undefined) => numeric(v) && /[1-9]/.test(v!);
export function priced(row: Quote, expires: Money, time: number) {
  const age = time - Date.parse(row.book_at);
  return current(expires, time) && age >= -3000 && age < 30000 && positive(row.ask_pct) &&
    positive(row.total) && numeric(row.fee) && numeric(row.accrued) && /^-?\d+(\.\d+)?$/.test(row.annual_pct) &&
    (row.board === 'TQOB' || (row.board === 'TQCB' && !!row.corporate?.rating &&
      numeric(row.corporate.spread_pct) && positive(row.corporate.turnover)));
}

export function scenarioBody(years: number, inputs: Record<'monthly' | 'reinvest' | 'annual' | 'fee', string>) {
  const clean = (s: string) => s.trim().replace(',', '.');
  const monthly = clean(inputs.monthly), reinvest = clean(inputs.reinvest), annual = clean(inputs.annual);
  const fee = clean(inputs.fee) || null;
  if (!/^\d{1,12}(\.\d{1,2})?$/.test(monthly) ||
      ![reinvest, annual, fee].every(n => n === null || /^(100(\.0{1,2})?|\d{1,2}(\.\d{1,2})?)$/.test(n))) return null;
  return { years, monthly, reinvest, annual, fee };
}

export function issuerWeights(rows: { issuer_id: Money; issuer: Money; share: Money }[]) {
  const totals = new Map<string, { name: string; weight: bigint }>();
  for (const r of rows) {
    if (!r.issuer_id || !r.issuer || !r.share || !numeric(r.share)) return null;
    const group = totals.get(r.issuer_id) ?? { name: r.issuer, weight: 0n };
    const [whole, fraction = ''] = r.share.split('.');
    group.weight += BigInt(whole + fraction.padEnd(10, '0').slice(0, 10));
    totals.set(r.issuer_id, group);
  }
  return [...totals.values()].sort((a,b) => Number(b.weight - a.weight))
    .map(g => ({ name: g.name, percent: Number(g.weight) / 1e10 }));
}

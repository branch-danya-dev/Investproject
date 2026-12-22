import { useState } from 'react';
import type { FormEvent } from 'react';

type Snapshot = Record<string, unknown>;
function text(value: unknown): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : '—';
}
const fields: [string, string][] = [
  ['isin', 'ISIN'], ['board', 'Режим торгов'], ['nominal', 'Текущий номинал (в валюте номинала)'],
  ['face_currency', 'Код валюты номинала'], ['settlement_currency', 'Валюта расчётов'],
  ['nominal_on_settlement', 'Номинал на дату расчётов'], ['lot_size', 'Размер лота'],
  ['accrued_interest', 'НКД на бумагу'], ['min_price_step', 'Шаг цены'],
  ['coupon_amount', 'Размер купона'], ['coupon_percent', 'Ставка купона, %'],
  ['next_coupon', 'Ближайший купон'], ['maturity_date', 'Погашение'],
  ['offer_date', 'Дата оферты (справочно)'], ['settlement_date', 'Дата расчётов'],
  ['last_price_pct', 'Последняя цена, % номинала'],
  ['exchange_yield_pct', 'Биржевая доходность, %'], ['yield_calculation_date', 'Дата расчёта доходности'],
  ['market_system_time', 'Время данных биржи'], ['received_at', 'Время получения (UTC)'],
];

export function MarketProbe() {
  const [secid, setSecid] = useState('SU26238RMFS4');
  const [board, setBoard] = useState('TQOB');
  const [result, setResult] = useState<Snapshot | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  async function load(event: FormEvent) {
    event.preventDefault();
    if (loading) return;
    setLoading(true); setError(''); setResult(null);
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 9000);
    try {
      const r = await fetch('/api/market/bonds/' + encodeURIComponent(secid.trim().toUpperCase()) +
        '?board=' + encodeURIComponent(board), {cache:'no-store', signal:controller.signal});
      const data: unknown = await r.json();
      if (typeof data !== 'object' || data === null || Array.isArray(data)) throw new Error('invalid_response');
      const body = data as Snapshot;
      if (!r.ok) {
        setError('Не удалось получить данные: ' + text(body.error));
        return;
      }
      if (body.source !== 'MOEX_ISS_PUBLIC' || body.execution_ready !== false ||
          body.secid !== secid.trim().toUpperCase() || body.board !== board || typeof body.isin !== 'string')
        throw new Error('invalid_response');
      setResult(body);
    } catch {
      setError('Нет корректного ответа от API или истекло время ожидания.');
    } finally { window.clearTimeout(timeout); setLoading(false); }
  }
  return <section className="panel market-panel">
    <span className="eyebrow">M3 / MOEX ISS</span>
    <h2>Проверка облигации</h2>
    <p>Публичные данные могут запаздывать. Не используются для исполнения заявок.</p>
    <form className="market-form" onSubmit={load}>
      <label>SECID / ISIN<input required pattern="[A-Za-z0-9]{1,36}" maxLength={36} value={secid}
        disabled={loading} onChange={e => {setSecid(e.target.value); setResult(null); setError('');}} /></label>
      <label>Режим торгов<select value={board} disabled={loading}
        onChange={e => {setBoard(e.target.value); setResult(null); setError('');}}>
        <option value="TQOB">TQOB — ОФЗ</option><option value="TQCB">TQCB — корпоративные</option>
      </select></label>
      <button disabled={loading}>{loading ? 'Загрузка…' : 'Получить данные'}</button>
    </form>
    {error && <p className="market-error" role="alert">{error}</p>}
    {result && <div aria-live="polite"><h2>{text(result.name)} · {text(result.secid)}</h2>
      <dl>{fields.map(([key,label]) => <div key={key}><dt>{label}</dt><dd>{text(result[key])}</dd></div>)}</dl>
      <p className="muted">«—» — поле не предоставлено. График выплат, стакан БКС и проверка единиц доступны через CLI.</p>
    </div>}
  </section>;
}

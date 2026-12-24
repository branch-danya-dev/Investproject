import { useEffect, useState } from 'react';
import { dateLabel } from './eventFormat';
import { amount } from './portfolioFormat';
import { BondCalculator } from './BondCalculator';
import { BondEvents } from './BondEvents';
import type { CalendarData } from './eventFormat';

export type Instrument = { secid: string; board: string; isin: string; name: string };
type Quality = { fresh: boolean; last_success: string | null; result: string; incomplete: boolean; source_time: string | null; source_stale: boolean | null };
type Event = { kind: string; date: string | null; amount: string | null; currency: string | null };
type Card = Instrument & Record<string, unknown> & {
  quality: Record<string, Quality>; schedule: Event[]; sync_pending: boolean; source: string;
  corporate_events: CalendarData;
};
type Registry = Record<string, { count: number; fresh: boolean; result: string; incomplete: boolean }>;
const fields = [
  ['nominal', 'Текущий номинал'], ['nominal_on_settlement', 'Номинал на дату расчётов'],
  ['settlement_date', 'Дата расчётов'], ['face_currency', 'Валюта номинала'], ['settlement_currency', 'Валюта расчётов'],
  ['lot_size', 'Размер лота'], ['accrued_interest', 'НКД'], ['min_price_step', 'Шаг цены'],
  ['coupon_amount', 'Размер купона'], ['coupon_percent', 'Ставка купона, %'],
  ['next_coupon', 'Ближайший купон'], ['maturity_date', 'Погашение'],
  ['last_price_pct', 'Последняя цена, % номинала'], ['exchange_yield_pct', 'Биржевая доходность, %'],
];
const kinds: Record<string, string> = { coupon: 'Купон', amortization: 'Амортизация', redemption: 'Погашение', offer: 'Оферта' };
const show = (v: unknown) => typeof v === 'string' || typeof v === 'number' ? String(v) : '—';
function display(v: unknown) {
  const value = show(v);
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return dateLabel(value);
  return /^-?\d+(\.\d+)?$/.test(value) ? amount(value) : value;
}
const path = (i: Instrument) => '/api/market/instruments/' + encodeURIComponent(i.secid) + '/' + encodeURIComponent(i.board);

export function MarketProbe({ instrument }: { instrument?: Instrument }) {
  const [query, setQuery] = useState(instrument?.secid ?? '');
  const [results, setResults] = useState<Instrument[]>([]);
  const [selected, setSelected] = useState<Instrument | null>(instrument ?? null);
  const [card, setCard] = useState<Card | null>(null);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [registry, setRegistry] = useState<Registry | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const timer = instrument ? undefined : window.setTimeout(async () => {
      try {
        const status = await fetch('/api/market/registry/status', { signal: controller.signal });
        if (status.ok && !controller.signal.aborted) setRegistry(await status.json());
        const r = await fetch('/api/market/instruments?q=' + encodeURIComponent(query), { signal: controller.signal });
        if (!r.ok) throw new Error();
        const list: Instrument[] = await r.json();
        if (!controller.signal.aborted) setResults(list);
      } catch { if (!controller.signal.aborted) setResults([]); }
    }, 300);
    const repeat = window.setInterval(() => setRevision(n => n + 1), 15000);
    return () => { controller.abort(); window.clearTimeout(timer); window.clearInterval(repeat); };
  }, [query, revision]);
  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let attempts = 0;
    async function load() {
      try {
        const r = await fetch(path(selected!), { signal: controller.signal, cache: 'no-store' });
        if (!r.ok) throw new Error();
        const value: Card = await r.json();
        if (controller.signal.aborted) return;
        setCard(value); setError('');
        if (value.sync_pending && attempts++ < 120) timer = window.setTimeout(load, 2000);
      } catch { if (!controller.signal.aborted) setError('Не удалось загрузить карточку.'); }
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [selected, revision]);
  async function refresh() {
    if (!selected) return;
    try {
      const r = await fetch(path(selected) + '/sync', { method: 'POST' });
      if (!r.ok) throw new Error();
      setRevision(n => n + 1);
    } catch { setError('Не удалось запустить обновление.'); }
  }
  async function refreshRegistry() {
    try {
      const r = await fetch('/api/market/registry/sync', { method: 'POST' });
      if (!r.ok) throw new Error();
      setRevision(n => n + 1);
    } catch { setError('Не удалось запустить обновление справочника.'); }
  }
  return <section className="panel market-panel">
    {!instrument && <><h2>Справочник облигаций</h2>
    <p>Публичные данные могут запаздывать. Из справочника заявки не отправляются.</p>
    <div className="panel-heading"><p className="muted">{registry
      ? Object.entries(registry).map(([board, st]) => board + ': ' + st.count +
        (st.fresh ? '' : ' · требует обновления')).join(' / ') : 'Проверка справочника…'}</p>
      <button onClick={refreshRegistry}>Обновить справочник</button></div>
    <div className="market-form"><label>Поиск по ISIN, SECID или названию
      <input value={query} onChange={e => setQuery(e.target.value)} maxLength={160} /></label></div>
    <div className="instrument-results">{results.map(i => <button key={i.secid + ':' + i.board}
      onClick={() => { setCard(null); setSelected(i); setError(''); }}>
      {i.name} · {i.secid} · {i.board}</button>)}</div>
    {!results.length && <p className="muted">Нет результатов. Первичная загрузка справочника может занять несколько минут.</p>}</>}
    {selected && !card && !error && <p>Загружаем условия выпуска…</p>}
    {error && <p className="market-error" role="alert">{error}</p>}
    {card && <div aria-live="polite"><div className="panel-heading"><h2>{card.name} · {card.board}</h2>
      <button onClick={refresh}>Обновить данные</button></div>
      <p className="muted">Источник {card.source} {card.sync_pending ? '· Обновление выполняется' : ''}</p>
      {Object.values(card.quality).some(q => !q.fresh || q.source_stale || q.incomplete || q.result === 'failed') &&
        <p className="warn">Есть неполные или устаревшие данные. Проверьте источники выпуска.</p>}
      <details><summary>Источники и время обновления</summary>
      {Object.entries(card.quality).map(([kind, q]) => <p key={kind} className={q.fresh ? 'muted' : 'market-error'}>
        {({spec:'Характеристики', quote:'Котировки', schedule:'Расписание'} as Record<string,string>)[kind]} ·
        {q.fresh ? ' актуально в локальном кэше' : ' данные устарели или ещё не получены'} · {q.last_success ?? 'нет данных'}
        {q.incomplete ? ' · неполные данные' : ''}{q.result === 'failed' ? ' · ошибка обновления' : ''}
        {q.source_stale ? ' · время источника устарело' : ''}
        {q.source_time ? ' · время источника ' + q.source_time : ''}</p>)}</details>
      {card.corporate_events && <BondEvents data={card.corporate_events} />}
      <BondCalculator key={path(card)} url={path(card).replace('/api/market/', '/api/portfolio/')} tick={show(card.min_price_step)}
        ready={card.quality.spec.fresh && !card.sync_pending} />
      <dl>{fields.map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{display(card[key])}</dd></div>)}</dl>
      <details className="issue-schedule">
        <summary>Все события MOEX на одну бумагу · {card.schedule.length}</summary>
        <p className="muted">Здесь сохранены и прошедшие даты, и старые строки при неполном обновлении. Актуальные сроки показаны в разделе «Оферты и погашения».</p>
        {!card.schedule.length && <p>Расписание не подтверждено.</p>}
        {card.schedule.map((e, n) => <p key={n}>{kinds[e.kind] ?? e.kind} · {dateLabel(e.date)} · {display(e.amount)} {e.currency ?? ''}</p>)}
      </details>
    </div>}
  </section>;
}

import { useEffect, useRef, useState } from 'react';
import { dateLabel } from './eventFormat';
import { fixedAmount } from './portfolioFormat';
import { formatted, rateLabel } from './bondScenario';
import { criteria, reasonLabel, remainingSeconds, type SelectionInputs } from './selection';

type Issue = { secid: string; name: string };
type Match = Issue & {
  isin: string; board: string; maturity: string; settlement: string; ask_pct: string; total: string;
  accrued: string; fee: string; remaining: string; annual_pct: string; profit: string;
  book_at: string; max_lots: number; limited_by: string;
};
type Comparison = {
  as_of: string; expires_at: string | null; matches: Match[]; rejected: (Issue & { reason: string })[];
  available: number; offset: number; count: number; reserve: string; fee_pct: string; fee_source: string;
};
type Response = Comparison | { error: string } | { pending: string; waiting: number; count: number };
type Props = {
  request: (path: string, method: string, body: object, signal: AbortSignal) => Promise<Response>;
  onFailure: (error: unknown) => void; investor: boolean; revision: string;
};
const clock = (iso: string) => new Date(iso).toLocaleTimeString('ru-RU', { timeZone: 'Europe/Moscow' });

function Option({ item }: { item: Match }) {
  return <article>
    <div className="panel-heading"><strong>{item.name}</strong><strong>{rateLabel(item.annual_pct)} годовых</strong></div>
    <p className="muted">{item.isin} · {item.secid} · {item.board}</p>
    <p>Один лот <b>{fixedAmount(item.total)}</b> · остаток {fixedAmount(item.remaining)}</p>
    <details>
      <summary>Цена и выплаты до {dateLabel(item.maturity)}</summary>
      <dl>
        <div><dt>Цена продавца, % номинала</dt><dd>{formatted(item.ask_pct)}%</dd></div>
        <div><dt>Стакан БКС, МСК</dt><dd>{clock(item.book_at)}</dd></div>
        <div><dt>Дата расчётов</dt><dd>{dateLabel(item.settlement)}</dd></div>
        <div><dt>НКД в стоимости лота</dt><dd>{fixedAmount(item.accrued)}</dd></div>
        <div><dt>Брокерская комиссия</dt><dd>{fixedAmount(item.fee)}</dd></div>
        <div><dt>Результат по графику до налогов</dt><dd>{fixedAmount(item.profit)}</dd></div>
        <div><dt>Доступно лотов по стакану и бюджету</dt><dd>{item.max_lots} · {
          item.limited_by === 'depth' ? 'предел стакана' : item.limited_by === 'budget' ? 'предел бюджета' : 'предел расчёта'}</dd></div>
      </dl>
    </details>
  </article>;
}

export function BondSelection({ request, onFailure, investor, revision }: Props) {
  const [values, setValues] = useState<SelectionInputs>({ budget: '', maturity: '', goal: '', minimum: '', fee: '' });
  const [result, setResult] = useState<Comparison | null>(null);
  const [page, setPage] = useState(0);
  const [status, setStatus] = useState('');
  const [pending, setPending] = useState(false);
  const [time, setTime] = useState(Date.now);
  const run = useRef<AbortController | null>(null);
  const timer = useRef<number | undefined>(undefined);

  function cancel() {
    run.current?.abort();
    window.clearTimeout(timer.current);
    setPending(false); setResult(null); setStatus('');
  }
  useEffect(() => {
    cancel();
    return () => { run.current?.abort(); window.clearTimeout(timer.current); };
  }, [revision]);
  useEffect(() => {
    if (!result?.expires_at) return;
    const id = window.setInterval(() => setTime(Date.now()), 500);
    return () => window.clearInterval(id);
  }, [result]);

  function update(field: keyof SelectionInputs, value: string) {
    cancel();
    setValues(previous => ({ ...previous, [field]: value }));
    setPage(0);
  }

  function start(next: number) {
    cancel();
    let body;
    try { body = criteria(values, next); }
    catch (e) { setStatus((e as Error).message); return; }
    const controller = new AbortController();
    run.current = controller;
    setPending(true); setPage(next); setStatus('Проверяем реестр и позиции…');
    const started = Date.now();
    async function poll(input: ReturnType<typeof criteria>) {
      try {
        const response = await request('/bond-selection', 'POST', input, controller.signal);
        if (controller.signal.aborted) return;
        if ('pending' in response && Date.now() - started < 360000) {
          const phase = response.pending === 'market' ? 'Загружаем графики MOEX' : 'Получаем стаканы БКС';
          const loadingRegistry = response.pending === 'registry';
          setStatus(loadingRegistry ? 'Обновляется реестр MOEX. Подбор продолжится автоматически, это может занять несколько минут.' :
            phase + ' · осталось ' + response.waiting + ' из ' + response.count);
          timer.current = window.setTimeout(() => void poll(input), loadingRegistry ? 5000 : 2000);
          return;
        }
        setPending(false);
        if ('pending' in response) setStatus('Не все данные получены. Повторите сравнение позже.');
        else if ('error' in response) setStatus(reasonLabel(response.error));
        else { setTime(Date.now()); setResult(response); setStatus(''); }
      } catch (e) {
        if (!controller.signal.aborted) {
          setPending(false); setStatus('Не удалось завершить сравнение.'); onFailure(e);
        }
      }
    }
    void poll(body);
  }

  const seconds = result?.expires_at ? remainingSeconds(result.expires_at, time) : 0;
  return <section className="selection" aria-labelledby="selection-title">
    <div className="panel-heading"><h3 id="selection-title">Подбор облигаций</h3><span className="eyebrow">ОФЗ-ПД · RUB</span></div>
    <p>Сравните по одному лоту рублёвых ОФЗ с постоянным купоном. Исключаем уже открытые позиции.
      Бюджет задаётся для расчёта, деньги на счёте не резервируются.</p>
    <form className="market-form" onSubmit={e => { e.preventDefault(); start(0); }}>
      <label>Бюджет, ₽<input inputMode="decimal" required placeholder="Сумма" value={values.budget}
        onChange={e => update('budget', e.target.value)} /></label>
      <label>Погашение до включительно<input type="date" required value={values.maturity}
        onChange={e => update('maturity', e.target.value)} /></label>
      <label>Минимум годовых, %<input inputMode="decimal" required placeholder="Порог доходности" value={values.minimum}
        onChange={e => update('minimum', e.target.value)} /></label>
      <label>Цель сравнения<select required value={values.goal} onChange={e => update('goal', e.target.value)}>
        <option value="">Выберите цель</option><option value="yield">Выше доходность</option>
        <option value="maturity">Раньше погашение</option></select></label>
      <label>Комиссия брокера, %<input inputMode="decimal" required={!investor} value={values.fee}
        placeholder={investor ? 'БКС «Инвестор» · 0%' : 'Укажите ставку'} onChange={e => update('fee', e.target.value)} /></label>
      <button className="compare" type="submit" disabled={pending}>Сравнить выпуски</button>
    </form>
    <p className="muted">По три выпуска в порядке погашения. Цель задаёт сортировку внутри группы. У каждого варианта свой расчёт на весь бюджет.</p>
    {status && <p role="status">{status}</p>}
    {pending && <button onClick={cancel}>Остановить сравнение</button>}
    {result && <>
      <p className="muted">{result.available ? 'Выпуски ' + (result.offset + 1) + '–' + (result.offset + result.count) +
        ' из ' + result.available : 'В этом диапазоне нет новых выпусков для сравнения'} · {clock(result.as_of)} МСК ·
        комиссия {formatted(result.fee_pct)}% {result.fee_source === 'manual' ? 'вручную' : 'по тарифу БКС'}</p>
      {result.expires_at && seconds === 0 ? <p className="payment-warning">{reasonLabel('expired')}</p> :
        result.matches.length > 0 ? <>
        <p className="selection-order">{values.goal === 'yield' ? 'Сначала выше доходность' : 'Сначала ближе погашение'} · цены ещё {seconds} с</p>
        {result.matches.map(item => <Option key={item.secid} item={item}/>)}
        <p className="muted">Доходность к погашению по датам выплат (XIRR), с НКД и комиссией, до налогов.
          Выплаты и цены могут измениться. Расчёт не гарантирует исполнение.</p>
      </> : <p>В этой группе нет подходящих выпусков по проверенным данным.</p>}
      <p className="reserve">Сохранить в резерве <b>{fixedAmount(result.reserve)}</b> · без покупки</p>
      {result.rejected.length > 0 && (!result.expires_at || seconds > 0) && <details open><summary>Причины исключения · {result.rejected.length}</summary>
        {result.rejected.map(r => <p key={r.secid}><b>{r.name}</b> · {reasonLabel(r.reason)}</p>)}</details>}
      <div className="selection-nav">
        {page > 0 && <button onClick={() => start(page - 1)}>Предыдущая группа</button>}
        {result.available > 0 && <button onClick={() => start(page)}>Обновить цены</button>}
        {result.offset + result.count < result.available && <button onClick={() => start(page + 1)}>Следующая группа</button>}
      </div>
    </>}
  </section>;
}

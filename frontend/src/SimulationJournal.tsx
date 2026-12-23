import { useEffect, useRef, useState } from 'react';
import { amount, fixedAmount } from './portfolioFormat';
import { reasonLabel, remainingSeconds } from './selection';
import type { SelectionRequest } from './SelectionRules';
import { progress, simulationAction, simulationReason, type JournalRun, type Snapshot } from './simulation';

type Props = {
  request: SelectionRequest; account: string; plan: Snapshot | null; time: number; busy: boolean;
  onFailure: (error: unknown) => void;
};
type Response = { account_revision: string; runs: JournalRun[] } | { error: string };
const date = (value: string) => new Date(value).toLocaleString('ru-RU', { timeZone: 'Europe/Moscow' });
const message = (code: string) => simulationReason(code) || reasonLabel(code);

function RecordView({ run }: { run: JournalRun }) {
  const waiting = run.status === 'pending';
  return <article>
    <div className="panel-heading"><b>{run.rule}</b><span role="status">{progress[run.status]}</span></div>
    <p className="muted">Запуск {date(run.started_at)} · план на {date(run.as_of)} МСК</p>
    <div className="forecast-totals">
      <div>Лотов в модели<strong>{run.filled} из {run.planned}</strong></div>
      <div>Сумма по плану<strong>{fixedAmount(run.total)}</strong></div>
      <div>{waiting ? 'Проверено на сумму' : 'Сумма в модели'}<strong>{fixedAmount(run.spent)}</strong></div>
      <div>Остаток бюджета<strong>{waiting ? 'Идёт расчёт' : fixedAmount(run.remaining)}</strong></div>
    </div>
    <p>Бюджет {fixedAmount(run.budget)} · комиссия {amount(run.fee_pct)}%
      {/[1-9]/.test(run.monthly_target) && ' · цель по купонам ' + fixedAmount(run.monthly_target) + ' в месяц'}</p>
    <details>
      <summary>Проверка по выпускам ({run.items.length})</summary>
      {run.items.map(({ name, isin, board, lots, ask_pct, total, book_at, result: r }) =>
        <article key={isin}>
          <div className="panel-heading"><b>{name}</b><strong>{r.lots === undefined ? 'Ожидание' : r.lots + ' из ' + lots + ' лот.'}</strong></div>
          <p>{isin} · {board} · лимит {amount(ask_pct)}% номинала · по плану {fixedAmount(total)}</p>
          <p className="muted">Стакан плана {date(book_at)} МСК{r.book_at && ' · повторный ' + date(r.book_at) + ' МСК'}</p>
          {r.ask_pct && <p>Новая цена продавца {amount(r.ask_pct)}% номинала</p>}
          {r.levels && <p>В модели {r.levels.map(l => l.lots + ' лот. по ' + amount(l.price_pct) + '%').join(', ')}</p>}
          {r.total && <p>Итого {fixedAmount(r.total)}, включая НКД {fixedAmount(r.accrued ?? null)} и комиссию {fixedAmount(r.fee ?? null)}.</p>}
          {r.reason && <p className="simulation-note">{message(r.reason)}</p>}
        </article>)}
    </details>
  </article>;
}

export function SimulationJournal({ request, account, plan, time, busy, onFailure }: Props) {
  const [runs, setRuns] = useState<JournalRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const controller = useRef<AbortController | null>(null);
  const timer = useRef<number | undefined>(undefined);

  function cancel() {
    window.clearTimeout(timer.current);
    controller.current?.abort();
  }
  async function load(planId?: string, polling = false) {
    cancel();
    const active = new AbortController();
    controller.current = active;
    if (!polling) setLoading(true);
    setError('');
    try {
      const body = planId ? { account_revision: account, plan_id: planId } : undefined;
      const data = await request('/simulations', body ? 'POST' : 'GET', body, active.signal) as Response;
      if (active.signal.aborted) return;
      if ('error' in data || data.account_revision !== account) {
        const code = 'error' in data ? data.error : 'account_changed';
        if (code === 'account_changed') setRuns([]);
        setError(message(code));
        return;
      }
      setRuns(data.runs);
      if (data.runs.some(run => run.status === 'pending')) {
        timer.current = window.setTimeout(() => void load(undefined, true), 1800);
      }
    } catch (e) {
      if (!active.signal.aborted) { setError('Не удалось получить журнал. Обновите его ещё раз.'); onFailure(e); }
    } finally {
      if (!active.signal.aborted) setLoading(false);
    }
  }
  useEffect(() => { void load(); return cancel; }, [account]);
  const action = simulationAction(plan, runs, time);
  return <section className="paper-journal" aria-label="Симуляция стратегии">
    <div className="panel-heading"><h4>Симуляция стратегии</h4><span className="eyebrow">Без заявок</span></div>
    <p>Повторно проверим объём в стакане БКС по цене плана или дешевле. Каждый запуск независим. Деньги и позиции на счёте не изменятся.</p>
    <div className="selection-nav">
      {action === 'ready' && plan && <button className="compare" disabled={loading || busy}
        onClick={() => void load(plan.simulation_id)}>Симулировать план на {fixedAmount(plan.total)} · {remainingSeconds(plan.expires_at!, time)} с</button>}
      <button disabled={loading} onClick={() => void load()}>Обновить журнал</button>
    </div>
    {action === 'no_plan' && <p className="muted">Для запуска нужен план с доступными лотами. Подходит и предпросмотр.</p>}
    {action === 'expired' && <p className="simulation-note">{message('plan_expired')}</p>}
    {action === 'recorded' && <p className="muted">Этот план уже в журнале. Для нового запуска пересчитайте план на новых котировках.</p>}
    {error && <p role="status" className="simulation-note">{error}</p>}
    {runs.length === 0 && !error && !loading && <p className="muted">В журнале пока нет симуляций.</p>}
    {runs.length > 0 && <>
      <RecordView run={runs[0]}/>
      {runs.length > 1 && <details><summary>Предыдущие запуски ({runs.length - 1})</summary>
        {runs.slice(1).map(run => <RecordView key={run.id} run={run}/>)}</details>}
      <p className="muted">Показано до 20 последних запусков. Очередь на бирже и изменение цены после снимка не моделируются.</p>
    </>}
  </section>;
}

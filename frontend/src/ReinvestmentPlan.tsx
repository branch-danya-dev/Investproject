import { useEffect, useRef, useState } from 'react';
import { CreditInfo, type Credit } from './BondSelection';
import { priced } from './desk';
import { fixedAmount } from './portfolioFormat';
import { formatted, rateLabel } from './bondScenario';
import { reasonLabel, remainingSeconds } from './selection';
import { amounts, blankStrategy, initialDraft, normalizeStrategy, planningMessage, sources, type Strategy } from './reinvestment';
import type { SelectionRequest } from './SelectionRules';
import { PortfolioProjection } from './PortfolioProjection';
import { SimulationJournal } from './SimulationJournal';
import { OrderReviewJournal } from './OrderReviewJournal';
import type { Projection } from './projection';

type Summary = {
  cash: string; locked: string; reserve: string; spendable: string; opening: string; used: string;
  unspent: string; available: string; today_spent: string; daily_left: string; started_at: string; as_of: string;
  credits: Record<keyof typeof sources, { count: number; received: string; allocated: string }>;
};
type Pick = {
  offered_lots: number; corporate?: Credit | null;
  review_id?: string;
  name: string; secid: string; isin: string; board: string; lots: number; units: number; ask_pct: string;
  total: string; fee: string; accrued: string; annual_pct: string; book_at: string; settlement: string;
  impacts: { name: string; before: string; after: string; cap: string }[];
};
type Scan = { checked: number; universe: number; passed: number; fresh?: number; started_at: string; final: boolean };
type Plan = { reason: string; comparison?: Projection } | { pending: string; count: number; waiting: number; scan?: Scan } | {
  scan: Scan | null; simulation_id?: string;
  items: Pick[]; skipped: { name: string; reason: string }[]; count: number; universe: number;
  page: number; offset: number; page_size: number; comparison: Projection; as_of: string;
  expires_at: string | null; total: string; remaining: string; budget: string; outside: string; goal: string;
};
type State = { account_revision: string; revision: string | null; library_revision: string | null;
  rules: string[]; settings: Strategy | null; enabled: boolean; summary?: Summary; plan?: Plan; reason?: string };
type Action = 'preview' | 'save' | 'pause' | 'plan';
export type Advice = { title: string; detail: string; available?: string; reserve?: string; rule?: string | null;
  loading: boolean };
type Props = { eligible: boolean; hold: boolean;
  children: (advice: Advice, panel: React.ReactNode, journals: React.ReactNode) => React.ReactNode;
  request: SelectionRequest; account: string | null; sync: string; onFailure: (e: unknown) => void };

const date = (v: string) => new Date(v).toLocaleString('ru-RU', { timeZone: 'Europe/Moscow' });
const message = (reason: string) => planningMessage(reason) || reasonLabel(reason);
const sourceKeys = Object.keys(sources) as (keyof typeof sources)[];
const amountKeys = Object.keys(amounts) as (keyof typeof amounts)[];

function Breakdown({ value: v }: { value: Summary }) {
  return <>
    <div className="panel-heading"><b>Доступно для плана</b><strong>{fixedAmount(v.available)}</strong></div>
    <p className="muted">С {date(v.started_at)} · данные БКС на {date(v.as_of)} МСК</p>
    <details>
      <summary>Как получился бюджет</summary>
      <dl>
        <div><dt>Из начального остатка</dt><dd>{fixedAmount(v.opening)}</dd></div>
        {sourceKeys.map(key => <div key={key}><dt>{sources[key]} · {v.credits[key].count} оп.</dt>
          <dd>{fixedAmount(v.credits[key].allocated)} из {fixedAmount(v.credits[key].received)}</dd></div>)}
        <div><dt>Потрачено из бюджета</dt><dd>{fixedAmount(v.used)}</dd></div>
        <div><dt>Неиспользованный бюджет</dt><dd>{fixedAmount(v.unspent)}</dd></div>
        <div><dt>Остаток БКС</dt><dd>{fixedAmount(v.cash)}</dd></div>
        <div><dt>Заблокировано</dt><dd>{fixedAmount(v.locked)}</dd></div>
        <div><dt>Резерв</dt><dd>{fixedAmount(v.reserve)}</dd></div>
        <div><dt>Свободно после резерва и блокировок</dt><dd>{fixedAmount(v.spendable)}</dd></div>
        <div><dt>Покупки и комиссии сегодня</dt><dd>{fixedAmount(v.today_spent)}</dd></div>
        <div><dt>Осталось по дневному лимиту</dt><dd>{fixedAmount(v.daily_left)}</dd></div>
      </dl>
      <p className="muted">Итог ограничен свободными деньгами, остатком бюджета и лимитом дня. Блокировки учитываются один раз.</p>
    </details>
  </>;
}

function Proposal({ plan, time, move, busy }: { plan: Plan; time: number; move: (page: number, restart?: boolean) => void; busy: boolean }) {
  if ('pending' in plan) return <div role="status" className="scan-state">
    {plan.scan && plan.scan.universe > 0 && <>
      <p>Проверено {plan.scan.checked} из {plan.scan.universe} · предварительно прошли {plan.scan.passed}</p>
      <progress aria-label="Поиск по всей выборке" max={plan.scan.universe} value={plan.scan.checked}/>
    </>}
    <p>{message('waiting_' + plan.pending)}{plan.count > 0 && ' · осталось ' + plan.waiting + ' из ' + plan.count}</p>
    {plan.scan && <p className="muted">Оставьте кабинет открытым. Результат появится после проверки всех групп и обновления цен выбранных выпусков.</p>}
  </div>;
  if ('reason' in plan) return <><p>{message(plan.reason)}</p>
    {plan.comparison && <PortfolioProjection value={plan.comparison}/>}
    {['page_changed', 'expired'].includes(plan.reason) && <button disabled={busy} onClick={() => move(0)}>Начать с первой группы</button>}</>;
  const seconds = plan.expires_at ? remainingSeconds(plan.expires_at, time) : 0;
  const expired = (!!plan.expires_at && seconds === 0) || plan.items.some(r => !priced(r, plan.expires_at, time));
  const end = plan.offset + plan.count;
  return <article>
    <div className="panel-heading">
      <b>{plan.scan ? 'Проверено ' + plan.scan.checked + ' из ' + plan.scan.universe :
        plan.count ? 'Выпуски ' + (plan.offset + 1) + '–' + end + ' из ' + plan.universe : 'Нет выпусков по условиям правила'}</b>
      {plan.scan && <button disabled={busy} onClick={() => move(0, true)}>Искать заново</button>}
      {!plan.scan && plan.universe > plan.page_size && <div className="period-nav">
        <button disabled={busy || plan.page === 0} onClick={() => move(plan.page - 1)}>← Назад</button>
        <button disabled={busy || end >= plan.universe} onClick={() => move(plan.page + 1)}>Следующие →</button>
      </div>}
    </div>
    {plan.scan ? <p className="muted">Поиск с {date(plan.scan.started_at)} МСК. Предварительно прошли {plan.scan.passed}.
      Подтверждены на финальных ценах {plan.scan.fresh}. Группы проверены последовательно. В плане до 12 выпусков.</p> :
      plan.universe > plan.page_size && <p className="muted">У каждой группы свой вариант на весь бюджет. При переходе он заменит текущий.</p>}
    {expired ? <div className="reserve"><p role="status">Цены устарели или неполны. Последний расчёт от {date(plan.as_of)} МСК.</p>
      <button disabled={busy} onClick={() => move(plan.page)}>Обновить цены</button></div> : <>
    <p><b>В плане {fixedAmount(plan.total)}</b> · останется {fixedAmount(plan.remaining)} из {fixedAmount(plan.budget)}</p>
    <p className="muted">Приоритет · {plan.comparison.coupon_goal && 'сократить дефицит купонов, затем '}
      {plan.goal === 'yield' ? 'выше доходность' : 'раньше погашение'}.
      {plan.expires_at && ' Цены ещё ' + seconds + ' с.'}</p>
    {/[1-9]/.test(plan.outside) && <p>Сверх бюджета выбранного правила останется {fixedAmount(plan.outside)}.</p>}
    {!plan.items.length && <p>Подходящих лотов с подтверждённой ценой нет. Сумма остаётся на следующий расчёт.</p>}
    {plan.items.map(r => <article key={r.secid}>
      <div className="panel-heading"><b>{r.name}</b><strong>{fixedAmount(r.total)}</strong></div>
      <p>{r.lots} лот. · {r.units} шт. · цена {formatted(r.ask_pct)}% номинала · {rateLabel(r.annual_pct)} годовых до налогов</p>
      <p>{r.isin} · {r.board} · расчёты {r.settlement.split('-').reverse().join('.')} · стакан БКС на {date(r.book_at)} МСК</p>
      <p>В сумме учтены НКД {fixedAmount(r.accrued)} и комиссия {fixedAmount(r.fee)}.</p>
      <p>По лучшей цене доступно {r.offered_lots} лот. {r.board === 'TQOB' && 'ОФЗ · фильтр корпоративных рейтингов не применяется.'}</p>
      {r.corporate && <CreditInfo data={r.corporate}/>}
      {r.impacts.map((g, i) => <p key={i}>{g.name} · до плана {fixedAmount(g.before)} · с этой строкой {fixedAmount(g.after)} из {fixedAmount(g.cap)}</p>)}
    </article>)}
    {plan.skipped.length > 0 && <details><summary>Почему исключены другие выпуски</summary>
      {plan.skipped.map((r, i) => <p key={i}>{r.name} · {message(r.reason)}</p>)}</details>}
    </>}
    {!expired && <PortfolioProjection value={plan.comparison}/>}
  </article>;
}

export function ReinvestmentPlan({ request, sync, account, onFailure, eligible, hold, children }: Props) {
  const [state, setState] = useState<State | null>(null);
  const [draft, setDraft] = useState<Strategy>(blankStrategy);
  const [editing, setEditing] = useState(false);
  const [status, setStatus] = useState('');
  const [version, reload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [time, setTime] = useState(Date.now);
  const [accountSync, setAccountSync] = useState('');
  const [confirm, setConfirm] = useState<Action | null>(null);
  const run = useRef<AbortController | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const draftOwner = useRef<State | null>(null);
  const previewRunning = useRef(false);

  function cancel() {
    run.current?.abort();
    window.clearTimeout(timer.current);
  }
  function change(field: keyof Strategy, value: string | null) {
    previewRunning.current = false;
    draftOwner.current = state;
    cancel(); setBusy(false); setConfirm(null); setStatus(''); setEditing(true);
    setDraft(old => ({ ...old, [field]: value }));
    setState(old => old && { ...old, plan: undefined, summary: undefined });
  }

  async function send(action: Action, snapshot: State, page = 0, restart = false) {
    if (!account || account !== snapshot.account_revision) return;
    let strategy: Strategy | undefined;
    if (action === 'save' || action === 'preview') {
      try { strategy = normalizeStrategy(draft); }
      catch (e) { setStatus((e as Error).message); return; }
    }
    if ((action === 'save' || action === 'pause') && confirm !== action) {
      cancel(); setConfirm(action); setStatus(''); return;
    }
    previewRunning.current = action === 'preview' && strategy?.search_mode === 'all';
    if (action === 'preview') draftOwner.current = snapshot;
    setSaving(action === 'save' || action === 'pause');
    cancel(); setBusy(true); setStatus(''); setConfirm(null);
    const controller = new AbortController();
    run.current = controller;
    let start = Date.now();
    let progress = '';
    const body = { action, page, restart, account_revision: account, revision: snapshot.revision,
      library_revision: snapshot.library_revision, strategy };

    async function poll() {
      try {
        const response = await request('/reinvestment', 'POST', body, controller.signal) as State | { error: string };
        if (controller.signal.aborted) return;
        body.restart = false;
        if ('error' in response || response.reason) {
          setStatus(message('error' in response ? response.error : response.reason!));
          setState(old => old && { ...old, plan: undefined, summary: undefined });
        } else if (action === 'save' || action === 'pause') {
          draftOwner.current = null;
          reload(n => n + 1);
        } else {
          setTime(Date.now());
          setState(old => response.plan && 'pending' in response.plan && !response.plan.scan && old?.plan && 'page' in old.plan &&
            page === old.plan.page && old.summary?.as_of === response.summary?.as_of ? old : response);
          if (response.plan && 'pending' in response.plan) {
            const current = response.plan.scan;
            if (current) {
              const checkpoint = [current.checked, current.final, response.plan.pending, response.plan.waiting].join('/');
              if (checkpoint !== progress) { progress = checkpoint; start = Date.now(); }
              setBusy(true);
            }
            if (Date.now() - start < 360000) {
              timer.current = window.setTimeout(() => void poll(), ['scan', 'final'].includes(response.plan.pending) ? 250 : 2500);
              return;
            }
            setStatus('Не все цены получены. Обновите расчёт позже.');
            setState({ ...response, plan: undefined });
          } else if (action === 'plan' && response.plan && 'expires_at' in response.plan) {
            const expires = response.plan.expires_at;
            const delay = expires ? Math.max(10000, Date.parse(expires) - Date.now() + 500) : 60000;
            timer.current = window.setTimeout(() => {
              if (document.visibilityState === 'visible') {
                start = Date.now();
                void poll();
              }
            }, delay);
          }
        }
        previewRunning.current = false; setBusy(false); setSaving(false);
      } catch (e) {
        if (!controller.signal.aborted) {
          previewRunning.current = false;
          setBusy(false); setSaving(false); setStatus('Не удалось получить расчёт. Обновите настройки.');
          setState(old => old && { ...old, plan: undefined, summary: undefined }); onFailure(e);
        }
      }
    }
    await poll();
  }

  useEffect(() => {
    const refresh = () => reload(n => n + 1);
    window.addEventListener('selection-rules-changed', refresh);
    return () => window.removeEventListener('selection-rules-changed', refresh);
  }, []);
  useEffect(() => {
    function resume() {
      if (document.visibilityState !== 'visible') return;
      setTime(Date.now());
      if (state?.enabled && !editing && !confirm && !saving) reload(n => n + 1);
    }
    document.addEventListener('visibilitychange', resume);
    return () => document.removeEventListener('visibilitychange', resume);
  }, [state?.enabled, editing, confirm, saving]);
  useEffect(() => {
    cancel(); setState(null); setEditing(false); setStatus(''); setBusy(false); setSaving(false); setConfirm(null);
    if (!account) return;
    const controller = new AbortController();
    run.current = controller;
    request('/reinvestment', 'GET', undefined, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      const data = result as State | { error: string };
      if ('error' in data || data.account_revision !== account) { setStatus(message('account_changed')); return; }
      setAccountSync(sync);
      const owner = draftOwner.current;
      if (owner?.account_revision === account && owner.revision === data.revision &&
          owner.library_revision === data.library_revision) {
        setEditing(true); setState({ ...data, summary: undefined });
        if (previewRunning.current) void send('preview', data);
        return;
      }
      draftOwner.current = null;
      setDraft(initialDraft(data.settings, data.enabled)); setState(data);
      if (data.reason) setStatus(message(data.reason));
      else if (eligible && !hold && data.enabled && data.settings?.rule && document.visibilityState === 'visible') void send('plan', data);
    }).catch(e => { if (!controller.signal.aborted) { setStatus('Не удалось загрузить настройки.'); onFailure(e); } });
    return cancel;
  }, [sync, account, version, hold, eligible]);
  const expiry = state?.plan && 'expires_at' in state.plan ? state.plan.expires_at : null;
  useEffect(() => {
    if (!expiry) return;
    const id = window.setInterval(() => setTime(Date.now()), 500);
    return () => window.clearInterval(id);
  }, [expiry]);

  const plan = accountSync === sync && state?.account_revision === account ? state.plan : undefined;
  const ready = eligible && !hold && !status && plan && 'items' in plan &&
    (!plan.items.length || (!!plan.expires_at && remainingSeconds(plan.expires_at, time) > 0)) &&
    plan.items.every(r => priced(r, plan.expires_at, time)) ? plan : null;
  const pick = !editing && state?.enabled && !busy && ready?.items[0];
  const waiting = !state && !!account && !status;
  const detail = hold ? 'Вы решили пропустить покупку в этом сеансе. Деньги остаются на счёте.' :
    !eligible ? 'Для подбора нужны связь с сервисами, сверенные операции и свежая оценка счёта.' :
    status || (waiting || busy ? 'Проверяем условия и доступные цены.' :
    editing ? 'Предпросмотр не меняет сохранённые правила.' :
    !state?.enabled ? 'План пока выключен. Выберите правило подбора и задайте денежный резерв.' :
    plan && 'reason' in plan ? message(plan.reason) :
    !state.settings?.rule ? message('no_rule') :
    pick ? pick.lots + ' лот. за ' + fixedAmount(pick.total) + ' · ' + rateLabel(pick.annual_pct) +
      ' годовых до налогов. Цены ещё ' + remainingSeconds(ready!.expires_at!, time) + ' с.' :
    'Нет подходящих выпусков с подтверждённой свежей ценой.');
  const advice = { title: pick ? 'Рассмотреть ' + pick.name : 'Оставить деньги на счёте', detail,
    loading: waiting, rule: state?.settings?.rule,
    available: eligible ? state?.summary?.available : undefined, reserve: state?.summary?.reserve ?? state?.settings?.reserve };
  const journals = <>
    {account && <OrderReviewJournal key={'review-' + account} request={request} account={account}
      busy={busy || saving || !!confirm} onFailure={onFailure}
      plan={state?.enabled && !editing ? ready : null}/>}
    {account && <SimulationJournal key={account} request={request} account={account} time={time}
      busy={busy || saving || !!confirm} onFailure={onFailure}
      plan={ready}/>}
  </>;
  const panel = <section className="selection reinvestment" aria-labelledby="plan-title">
    <div className="panel-heading"><h3 id="plan-title">План реинвестирования</h3>
      <span className="eyebrow">{!state ? 'Проверка счёта' : state.enabled ? 'Расчёт включён' : 'Расчёт выключен'}</span></div>
    <p>Сам расчёт плана не выставляет заявки и не резервирует деньги. Каждая отправка в БКС требует отдельного подтверждения.</p>
    {!account && <p>Для расчёта нужен подтверждённый счёт БКС. Дождитесь синхронизации.</p>}
    {eligible && state?.summary && <>
      {editing && <p className="selection-order">Предпросмотр без сохранения</p>}
      <Breakdown value={state.summary}/>
    </>}
    {state && <>
      {eligible && !hold && state.summary && <>
        {plan && <Proposal plan={plan} time={time} busy={busy}
          move={(page, restart) => void send(editing ? 'preview' : 'plan', state, page, restart)}/>}
        {!state.plan && !state.settings?.rule && <p>{message('no_rule')}</p>}
      </>}
      <details open={editing || !!state.reason}>
        <summary>Настроить распределение</summary>
        <p>Период начинается с последней сверки БКС при включении. Укажите, какую часть текущего остатка и будущих поступлений учитывать. Выводы, покупки и комиссии расходуют бюджет.</p>
        <div className="market-form">
          {amountKeys.map(key => <label key={key}>{amounts[key]}, ₽<input inputMode="decimal" value={draft[key]}
            disabled={saving || (key === 'opening' && state.enabled)} onChange={e => change(key, e.target.value)}/></label>)}
          {sourceKeys.map(key => <label key={key}>{sources[key]}, %<input inputMode="decimal" disabled={saving} value={draft[key]}
            onChange={e => change(key, e.target.value)}/></label>)}
          <label>Правило подбора<select disabled={saving} value={draft.rule || ''} onChange={e => change('rule', e.target.value || null)}>
            <option value="">Только бюджет</option>
            {draft.rule && !state.rules.includes(draft.rule) && <option value={draft.rule} disabled>Правило удалено</option>}
            {state.rules.map(name => <option key={name}>{name}</option>)}
          </select></label>
          <label>Охват поиска<select disabled={saving} value={draft.search_mode} onChange={e => change('search_mode', e.target.value)}>
            <option value="all">Вся выборка · один план</option><option value="group">По группам · до 12 выпусков</option>
          </select></label>
          <label>Цель по купонам, ₽ в месяц<input inputMode="decimal" disabled={saving} value={draft.monthly_target}
            onChange={e => change('monthly_target', e.target.value)}/></label>
        </div>
        <p>Цель действует на 12 полных месяцев со следующего месяца, до налогов. Учитываются купоны текущих и новых бумаг.
          Ноль отключает цель.</p>
        <p className="muted">Сначала выбираются лоты, которые сильнее сокращают месячные дефициты на рубль затрат.
          Остаток распределяется по приоритету правила. Полный поиск может занять несколько минут.</p>
        <p className="muted">Сохраните правило в «Подборе облигаций», чтобы подключить выпуски. Его бюджет дополнительно ограничит план. При изменении долей пересчитывается весь текущий период.</p>
        <div className="selection-nav">
          <button disabled={busy} onClick={() => { setEditing(true); void send('preview', state); }}>Предпросмотр</button>
          <button className="compare" disabled={busy} onClick={() => void send('save', state)}>
            {confirm === 'save' ? 'Подтвердить настройки' : state.enabled ? 'Сохранить изменения' : 'Включить расчёт'}</button>
        </div>
      </details>
      <div className="selection-nav">
        {state.enabled && !editing && <button disabled={busy} onClick={() => void send('plan', state)}>Обновить расчёт</button>}
        {state.enabled && <button disabled={busy} onClick={() => void send('pause', state)}>
          {confirm === 'pause' ? 'Подтвердить остановку' : 'Остановить расчёт'}</button>}
        {busy && !saving && <button onClick={() => { previewRunning.current = false; cancel(); setBusy(false); setState({ ...state, plan: undefined }); }}>Отменить запрос</button>}
      </div>
      {confirm && <p role="status">{confirm === 'pause' ? 'При следующем включении начнётся новый период. Стартовую сумму нужно будет проверить заново.' :
        'Сохранить условия для текущего счёта? Сохранение разрешает только расчёт плана.'}</p>}
    </>}
    {status && <p role="status">{status}</p>}
    {account && (status || editing || confirm) && <button disabled={saving} onClick={() => {
      previewRunning.current = false; draftOwner.current = null; reload(n => n + 1);
    }}>Загрузить сохранённые настройки</button>}
  </section>;
  return children(advice, panel, journals);
}

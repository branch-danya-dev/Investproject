import { useEffect, useRef, useState } from 'react';
import { amount, fixedAmount as rub } from './portfolioFormat';
import { reasonLabel } from './selection';
import { planningMessage } from './reinvestment';
import { simulationReason, progress } from './simulation';
import type { SelectionRequest } from './SelectionRules';
import { activity, blank, normalize, virtualLabel, type Comparison, type Entry, type Variant } from './virtual';

type Props = { request: SelectionRequest; account: string; onFailure: (e: unknown) => void };
const stamp = (v: string) => new Date(v).toLocaleString('ru-RU', { timeZone: 'Europe/Moscow' });
const day = (v: string) => v.split('-').reverse().join('.');
const reason = (v: string) => virtualLabel(v) || simulationReason(v) || planningMessage(v) || reasonLabel(v);
const letter = (index: number) => 'АБВГ'[index];
const pct = (value: string | null) => value === null ? 'Недоступно' : amount(value) + '%';
const kinds = { buy: 'Покупка', coupon: 'Купон', amortization: 'Амортизация', redemption: 'Погашение' };

function History({ entries, future = false }: { entries: Entry[]; future?: boolean }) {
  if (!entries.length) return <p>{future ? 'Предстоящих выплат нет.' : 'В модели ещё нет операций.'}</p>;
  return <div className="table-scroll">
    <table><thead><tr><th>Дата</th><th>Выпуск</th><th>Событие</th><th>Лоты</th><th>Сумма</th>
      {!future && <><th>Подробности</th><th>Остаток</th></>}</tr></thead>
      <tbody>{entries.map((event, index) => <tr key={index}>
        <td>{day(event.date)}</td><td>{event.name}</td><td>{kinds[event.kind]}</td>
        <td>{event.lots}</td><td>{rub(event.amount)}</td>
        {!future && <><td>{event.kind === 'buy' ? <>
          Из купонов {rub(event.from_coupons!)} · НКД {rub(event.accrued!)} · комиссия {rub(event.fee!)} · расчёты {day(event.settlement!)}
        </> : event.kind === 'coupon' ? 'На покупки ' + rub(event.eligible!) : 'Возврат номинала'}</td>
          <td>{rub(event.balance!)}</td></>}
      </tr>)}</tbody>
    </table>
  </div>;
}

const metrics: [string, (v: Variant) => string][] = [
  ['Стоимость с деньгами', v => rub(v.value)],
  ['Результат за период', v => rub(v.gain)],
  ['Доходность за период', v => pct(v.return_pct)],
  ['Разница с А', v => v.ordinal ? rub(v.delta) : 'База'],
  ['Облигации с НКД', v => rub(v.bonds)],
  ['Деньги', v => rub(v.cash)],
  ['Доступно для покупок', v => rub(v.available)],
  ['Купоны за период', v => rub(v.coupons)],
  ['Из купонов вложено', v => rub(v.reinvested)],
  ['Ждут покупки', v => rub(v.coupon_pool)],
  ['Оставлено деньгами', v => rub(v.reserved)],
  ['Возврат номинала', v => rub(v.principal)],
  ['Комиссии', v => rub(v.fees)],
  ['Цель на месяц', v => v.covered === null ? 'Выключена' : rub(v.config.target)],
  ['Цель по графику', v => v.covered === null ? '—' : v.covered + ' из 12 мес.'],
];

function Results({ data, enabled }: { data: Comparison; enabled: boolean }) {
  const [picked, setPicked] = useState(0);
  const selected = data.variants[picked] ?? data.variants[0];
  const criteria = selected.config.criteria;
  return <>
    <p>Стартовый капитал каждого варианта <b>{rub(selected.capital)}</b> · оценка на {stamp(data.as_of)} МСК</p>
    <div className="table-scroll scenario-matrix">
      <table aria-label="Сравнение виртуальных портфелей">
        <thead><tr><th>Показатель</th>{data.variants.map(v => <th key={v.ordinal} scope="col">
          <b>{letter(v.ordinal)} · {v.config.rule}</b><br/>{pct(v.config.reinvest_pct)} купонов на покупки
        </th>)}</tr></thead>
        <tbody>
          <tr><th scope="row">Подбор</th>{data.variants.map(v => <td key={v.ordinal}>
            {activity(v, enabled) || reason(v.status.reason)}</td>)}</tr>
          {metrics.map(([label, display]) => <tr key={label}>
            <th scope="row">{label}</th>
            {data.variants.map(v => <td key={v.ordinal}>{display(v)}</td>)}
          </tr>)}
        </tbody>
      </table>
    </div>
    {!data.complete && <p className="simulation-note">Для сравнения нужны свежие цены всех открытых выпусков. Дождитесь окончания подбора и проверки стаканов.</p>}
    <p className="muted">Доходность с начала сравнения до налогов, без пересчёта на год. Оценка по общим ценам MOEX с НКД. Стаканы для покупок проверяются последовательно.</p>
    <div className="selection-nav" role="group" aria-label="Подробности стратегии">
      {data.variants.map(v => <button key={v.ordinal} aria-pressed={selected.ordinal === v.ordinal}
        onClick={() => setPicked(v.ordinal)}>{letter(v.ordinal)} · {v.config.rule}</button>)}
    </div>
    <p>Приоритет — {criteria.goal === 'yield' ? 'доходность' : 'ближайшее погашение'}. Минимум {pct(criteria.min_annual_pct)} годовых,
      погашение до {day(criteria.maturity_by)}. Бюджет на день {rub(criteria.budget)}, на выпуск {rub(selected.config.limit)}.
      Комиссия {pct(criteria.fee_pct)}.</p>
    {selected.gap !== null && <p>Суммарная нехватка купонов в следующие 12 полных месяцев {rub(selected.gap)}.</p>}
    {enabled && <p className="muted">Следующая проверка с {stamp(selected.next_check)} МСК</p>}
    {selected.status.reasons?.map(code => <p key={code} className="simulation-note">{reason(code)}</p>)}
    <details><summary>Позиции ({selected.positions.length})</summary>
      {!selected.positions.length ? <p>Открытых позиций пока нет.</p> :
        <div className="table-scroll"><table><thead><tr><th>Выпуск</th><th>Лоты</th><th>Остаток номинала</th>
          <th>Стоимость с НКД</th><th>Цена на дату, МСК</th></tr></thead>
          <tbody>{selected.positions.map(p => <tr key={p.isin + p.secid}>
            <td>{p.name}<br/>{p.isin} · {p.board}</td><td>{p.lots}</td><td>{rub(p.nominal)}</td>
            <td>{rub(p.value)}</td><td>{p.quote_at ? stamp(p.quote_at) : 'Недоступно'}</td>
          </tr>)}</tbody></table></div>}
    </details>
    <details><summary>Виртуальные операции ({selected.entries.length})</summary>
      <History entries={[...selected.entries].reverse()}/>
    </details>
    <details><summary>Будущие выплаты ({selected.upcoming.length})</summary>
      <History entries={selected.upcoming} future/>
    </details>
    <details><summary>Проверки исполнения ({selected.cycle_count})</summary>
      <p className="muted">Последние 20 планов с доступными лотами</p>
      {selected.cycles.map(cycle => <article key={cycle.started_at}>
        <b>{stamp(cycle.started_at)} · {progress[cycle.status]}</b>
        <p>Лотов {cycle.filled} из {cycle.planned} · {rub(cycle.spent)}</p>
        {cycle.reasons.map(code => <p key={code}>{reason(code)}</p>)}
      </article>)}
    </details>
  </>;
}

export function VirtualPortfolios({ request, account, onFailure }: Props) {
  const [data, setData] = useState<Comparison | null>(null);
  const [draft, setDraft] = useState(blank);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [editing, setEditing] = useState(false);
  const [confirmation, setConfirmation] = useState(false);
  const key = useRef('');
  const current = useRef<AbortController | null>(null);
  const timer = useRef<number | undefined>(undefined);

  function cancel() {
    window.clearTimeout(timer.current);
    current.current?.abort();
  }

  async function load(selected?: string, action?: string, silent = false) {
    let body;
    if (action === 'start') {
      try {
        const input = normalize(draft, data?.rules ?? []);
        if (!confirmation) { setConfirmation(true); setError(''); return; }
        if (!key.current) key.current = crypto.randomUUID().replaceAll('-', '');
        body = { action, ...input, account_revision: account, library_revision: data?.library_revision, request_id: key.current };
      } catch (e) { setError((e as Error).message); return; }
    } else if (action) body = { action, account_revision: account, experiment: selected };
    cancel();
    const controller = new AbortController();
    current.current = controller;
    if (!silent) { setBusy(true); setError(''); }
    try {
      const path = '/virtual' + (!body && selected ? '?experiment=' + selected : '');
      const result = await request(path, body ? 'POST' : 'GET', body, controller.signal) as Comparison | { error: string };
      if (controller.signal.aborted) return;
      if ('error' in result || result.account_revision !== account) {
        const code = 'error' in result ? result.error : 'account_changed';
        if (code === 'account_changed') setData(null);
        setError(reason(code));
        setConfirmation(false);
        return;
      }
      setData(result);
      if (action === 'start') { setEditing(false); setConfirmation(false); setDraft(blank()); key.current = ''; }
      if (result.selected) {
        const waiting = result.variants.some(v => v.pending || ['searching', 'queued'].includes(v.status.reason));
        timer.current = window.setTimeout(() => void load(result.selected!, undefined, true), waiting ? 4500 : 30000);
      }
    } catch (e) {
      if (!controller.signal.aborted) { setError('Не удалось обновить виртуальные портфели. Повторите запрос.'); onFailure(e); }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  useEffect(() => {
    const refresh = () => { setConfirmation(false); void load(); };
    refresh();
    window.addEventListener('selection-rules-changed', refresh);
    return () => { cancel(); window.removeEventListener('selection-rules-changed', refresh); };
  }, [account]);
  function edit(value: typeof draft) {
    setDraft(value); setConfirmation(false); setError(''); key.current = '';
  }
  function change(index: number, field: string, value: string) {
    edit({ ...draft, variants: draft.variants.map((v, i) => i === index ? { ...v, [field]: value } : v) });
  }
  const active = data?.experiments.find(item => item.enabled);
  const selected = data?.experiments.find(item => item.id === data.selected);
  return <section className="selection virtual" aria-label="Виртуальные портфели">
    <div className="panel-heading"><h3>Виртуальные портфели</h3><span className="eyebrow">Без реальных сделок</span></div>
    <p>Сравните до четырёх вариантов с одинаковым стартовым капиталом. Для проверки эффекта реинвестирования выберите одно правило с разными долями купонов.</p>
    {error && <p className="simulation-note" role="status">{error}</p>}
    {!data && <button disabled={busy} onClick={() => void load()}>{busy ? 'Загрузка…' : 'Обновить'}</button>}
    {data && <>
      {!data.automatic && <p className="simulation-note">Фоновое обновление рынка выключено. Для автоматических покупок в модели включите его в настройках запуска.</p>}
      {data.experiments.length > 1 && <label>Сравнение<select disabled={busy} value={data.selected ?? ''}
        onChange={e => { setEditing(false); void load(e.target.value); }}>
        {data.experiments.map(item => <option key={item.id} value={item.id}>
          {stamp(item.started_at)} · {item.enabled ? 'Активно' : 'Пауза'} · {item.rules.join(' / ')}</option>)}
      </select></label>}
      {selected && <>
        <p><b>{selected.enabled ? 'Подбор включён' : 'Подбор на паузе'}</b> · старт {stamp(selected.started_at)} МСК</p>
        <div className="selection-nav">
          <button disabled={busy} onClick={() => void load(selected.id)}>Обновить оценку</button>
          {selected.enabled && <button disabled={busy} onClick={() => void load(selected.id, 'check')}>Проверить сейчас</button>}
          <button disabled={busy || (!selected.enabled && !!active)}
            onClick={() => void load(selected.id, selected.enabled ? 'pause' : 'resume')}>
            {selected.enabled ? 'Приостановить подбор' : 'Возобновить подбор'}</button>
        </div>
        <Results key={selected.id} data={data} enabled={selected.enabled}/>
        <p className="muted">Пауза останавливает новые планы. Начатые проверки завершаются, выплаты по имеющимся бумагам продолжаются.</p>
      </>}
      {active ? <p className="muted">Для нового сравнения приостановите активное. Сохранённые результаты останутся доступны.</p> :
        !data.rules.length ? <p className="reserve">Сначала сохраните правило в разделе «Подбор облигаций». Реальные деньги для запуска не нужны.</p> :
        selected && !editing ? <button disabled={busy} onClick={() => setEditing(true)}>Новое сравнение</button> :
        <fieldset className="virtual-setup" disabled={busy}>
          <legend>Новое сравнение</legend>
          <div className="market-form">
            <label>Начальный капитал, ₽<input inputMode="decimal" value={draft.capital}
              onChange={e => edit({ ...draft, capital: e.target.value })}/></label>
            <label>Лимит на выпуск за день, ₽<input inputMode="decimal" value={draft.limit}
              onChange={e => edit({ ...draft, limit: e.target.value })}/></label>
          </div>
          {draft.variants.map((v, i) => <fieldset key={i}>
            <legend>Вариант {letter(i)}</legend>
            <div className="market-form">
              <label>Правило {letter(i)}<select value={v.rule} onChange={e => change(i, 'rule', e.target.value)}>
                <option value="">Выберите правило</option>
                {data.rules.map(name => <option key={name}>{name}</option>)}
              </select></label>
              <label>Реинвестировать купонов, %<input inputMode="decimal" value={v.reinvest_pct}
                onChange={e => change(i, 'reinvest_pct', e.target.value)}/></label>
              <label>Цель по купонам, ₽ в месяц<input inputMode="decimal" value={v.target}
                onChange={e => change(i, 'target', e.target.value)}/></label>
            </div>
            {draft.variants.length > 1 && <button onClick={() => edit({ ...draft, variants: draft.variants.filter((_, n) => n !== i) })}>
              Убрать вариант {letter(i)}</button>}
          </fieldset>)}
          <p>До одного плана в день для каждого варианта. Бюджет правила ограничивает покупки за день. Цель действует на 12 полных месяцев со следующего месяца, ноль отключает её.</p>
          <p>Купоны зачисляются по графику, зафиксированному при покупке. Невложенная доля остаётся деньгами. Амортизация и погашение возвращаются в бюджет полностью.</p>
          {confirmation && <p className="reserve" role="status">Запустить фоновый подбор в модели? Правила и комиссия сохранятся на весь период. Приложение продолжит работу при закрытой вкладке, пока запущены локальные сервисы.</p>}
          <div className="selection-nav">
            {draft.variants.length < 4 && <button onClick={() => edit({ ...draft, variants: [...draft.variants, { rule: '', reinvest_pct: '100', target: '0' }] })}>Добавить вариант</button>}
            <button className="compare" onClick={() => void load(undefined, 'start')}>
              {confirmation ? 'Подтвердить виртуальный запуск' : 'Запустить сравнение'}</button>
            {(selected || confirmation) && <button onClick={() => { setEditing(false); setConfirmation(false); }}>Отмена</button>}
          </div>
        </fieldset>}
    </>}
  </section>;
}

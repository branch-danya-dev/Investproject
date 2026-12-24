import { useEffect, useState } from 'react';
import { current, monthLabel, scenarioBody, type Money } from './desk';
import { fixedAmount as rub, amount } from './portfolioFormat';
import { dateLabel } from './eventFormat';
import type { SelectionRequest } from './SelectionRules';
import { Icon } from './Icons';

const names = { coupon: 'Купоны', amortization: 'Амортизация', redemption: 'Погашения' };
const kinds = Object.keys(names) as (keyof typeof names)[];
type Month = { month: string; before: Record<keyof typeof names | 'total', Money>;
  events: { kind: keyof typeof names; secid: string; date: string; amount: Money }[];
  base: string; scenario: string; invested: string; interest: string; deposits: string; fees: string };
type Result = { missing?: string[]; months: Month[]; reason: string | null; capital: Money; as_of: string; fee: Money; current_until: Money };
const reasons: Record<string, string> = {
  sync: 'Дождитесь свежих данных по счёту.',
  valuation: 'Нужны полная рублёвая оценка портфеля, остатки и номиналы.',
  schedule: 'Есть пропуски в графике или неизвестные суммы. Проверьте выпуски в портфеле.',
  fee: 'Укажите комиссию покупки для сценария или подтвердите тариф в настройках.',
};
const fields = { monthly: 'В месяц, ₽', reinvest: 'Вложить, %', annual: 'Ставка в год, %', fee: 'Комиссия, %' };
const defaults = { monthly: '0', reinvest: '0', annual: '0', fee: '' };

function Trajectory({ months, initial }: { months: Month[]; initial: string }) {
  // Convert the already calculated series to coordinates only.
  const baseline = [Number(initial), ...months.map(m => Number(m.base))];
  const scenario = [Number(initial), ...months.map(m => Number(m.scenario))];
  const high = Math.max(...baseline, ...scenario), low = Math.min(...baseline, ...scenario);
  if (!(high > low)) return null;
  const points = (values: number[]) => values.map((value,i) =>
    (i * 400 / months.length) + ',' + (104 - 100 * (value - low) / (high - low))).join(' ');
  return <figure className="panel trajectory">
    <figcaption>Капитал по месяцам · модель</figcaption>
    <small className="split"><span>Старт · {rub(initial)}</span><span>Сценарий · {rub(months.at(-1)!.scenario)}</span></small>
    <svg viewBox="0 0 400 108" role="img" aria-label="Сценарий и удержание текущих бумаг">
      {[4,29,54,79,104].map(y => <path key={y} d={'M0 ' + y + 'H400'} stroke="var(--border)"/>)}
      <polyline points={points(scenario)} stroke="var(--accent)"/>
      <polyline points={points(baseline)} stroke="var(--cash)" strokeDasharray="5 5"/>
    </svg>
    <small className="split"><span>Сейчас</span><span>{monthLabel(months.at(-1)!.month)}</span></small>
    <div className="row"><i/>Без изменений <i/>Сценарий</div>
  </figure>;
}

function Calendar({ months }: { months: Month[] }) {
  const [offset, setOffset] = useState(0);
  const rows = months.slice(offset, offset + 12);
  const max = Math.max(...rows.map(m => Number(m.before.total)));
  return <>
    <div className="split"><div className="row"><Icon name="calendar"/><b>{monthLabel(rows[0].month)} — {monthLabel(rows[11].month)}</b></div>
      {months.length > 12 && <div className="switch">
        {Array.from({ length: months.length / 12 }, (_,i) => <button key={i} aria-pressed={i * 12 === offset}
          onClick={() => setOffset(i * 12)}>{i+1}-й год</button>)}</div>}</div>
    {max > 0 && <div className="bars" aria-hidden="true">{rows.map(m => <div key={m.month}>
      <div>{kinds.map(k => <span className={k} key={k} style={{ height: (Number(m.before[k]) * 100 / max) + '%' }}/>)}</div>
      <small>{monthLabel(m.month,true)}</small></div>)}</div>}
    <div className="calendar-grid headers"><span>Месяц</span>{kinds.map(k => <span key={k}><i className={k}/>{names[k]}</span>)}</div>
    {rows.map(m => {
      const row = <div className="calendar-grid"><span>{monthLabel(m.month,true)} {m.month.slice(2,4)}</span>
        {kinds.map(k => <span key={k}>{m.before[k] == null ? 'Н/д' : rub(m.before[k])}</span>)}</div>;
      return m.events.length ? <details key={m.month}><summary>{row}</summary>
        {m.events.map((e,i) => <p key={i}>{dateLabel(e.date)} · {e.secid} · {names[e.kind]} · {rub(e.amount)}</p>)}</details> :
        <div key={m.month}>{row}</div>;
    })}
  </>;
}

export function Forecast({ request, sync, investor, now, failed }: {
  request: SelectionRequest; sync: string; investor: boolean; now: number; failed: (error: unknown) => void;
}) {
  const [years, setYears] = useState(1);
  const [inputs, update] = useState(defaults);
  const [saved, save] = useState<{ key: string; schedule: string; result: Result } | null>(null);
  const [error, setError] = useState('');
  const [retry, refresh] = useState(0);
  const body = scenarioBody(years, inputs);
  const schedule = [sync, years, retry].join('/');
  const key = JSON.stringify([schedule, body]);
  const result = saved?.key === key ? saved.result : null;
  const calendar = saved?.schedule === schedule ? saved.result : null;
  const valid = current(calendar?.current_until ?? null, now);
  const months = valid ? calendar!.months : [];
  const empty = months.length && !calendar?.missing?.length && months.every(m =>
    !m.events.length && m.before.total != null);
  const end = months.at(-1);
  useEffect(() => {
    const controller = new AbortController();
    setError('');
    const timer = window.setTimeout(async () => {
      try {
        const response = await request('/forecast','POST',body ?? { ...defaults, fee:null, years },controller.signal) as Result;
        if (!controller.signal.aborted) save({ key, schedule, result:response });
      } catch (e) {
        if (!controller.signal.aborted) {
          setError('Не удалось получить график.'); failed(e);
        }
      }
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  },[key, failed]);

  return <div className="forecast-layout">
    <div><section className="panel schedule">
      <div className="split"><h2>Календарь выплат</h2><select aria-label="Горизонт" value={years} onChange={e => setYears(+e.target.value)}>
        {[1,2,3,4,5].map(n => <option value={n} key={n}>{n} {n === 1 ? 'год' : n === 5 ? 'лет' : 'года'}</option>)}</select></div>
      <p>По расписанию MOEX{calendar?.as_of && ' после ' + dateLabel(calendar.as_of)}. Амортизация и погашение возвращают номинал. Зачисления сверяются отдельно.</p>
      {error ? <button onClick={() => refresh(n => n + 1)}>{error} Повторить</button> :
        !calendar ? <p role="status">Загружаем расписание…</p> :
        !valid ? <p className="warn">{reasons.sync}</p> : <>
          {calendar.reason === 'schedule' && <p className="warn">Н/д означает, что сумма не подтверждена.</p>}
          {empty ? <div className="quiet-calendar">
            <div className="row"><Icon name="calendar"/><b>{monthLabel(months[0].month)} — {monthLabel(months.at(-1)!.month)}</b></div>
            <p>По текущим позициям в этом периоде выплат нет.</p>
            <details><summary>Посмотреть все месяцы</summary><Calendar key={years} months={months}/></details>
          </div> : <Calendar key={years} months={months}/>}
          {empty && result && !result.reason && inputs.monthly === '0' && <p className="note">
            Чтобы сравнить два варианта, укажите сумму ежемесячного пополнения в сценарии.</p>}
        </>}
    </section>
      {valid && body && result && !result.reason && result.capital && <Trajectory months={months} initial={result.capital}/>}
    </div>
    <section className="panel scenario">
      <div className="row"><span className="tile mint"><Icon name="forecast"/></span><span className="label">Модель · до налогов</span></div>
      <h2>Сценарий капитала</h2>
      <p>Сравните удержание бумаг с пополнениями и повторным вложением денег.</p>
      <div className="market-form">{(Object.keys(fields) as (keyof typeof fields)[]).map(k =>
        <label key={k}>{fields[k]}<input inputMode="decimal" maxLength={15} value={inputs[k]}
          placeholder={k === 'fee' ? investor ? 'БКС · 0 %' : 'Укажите' : undefined}
          onChange={e => update({ ...inputs, [k]:e.target.value })}/></label>)}</div>
      {!body ? <p className="warn">Введите сумму от нуля и проценты от 0 до 100, до двух знаков после запятой.</p> :
        !result ? <p role="status">{error || 'Пересчитываем сценарий…'}</p> :
        result.reason ? <p className="warn">{reasons[result.reason]}</p> :
        end && <>
          <small>К концу периода · {monthLabel(end.month)}</small>
          <div className="comparison"><div>Без изменений<b>{rub(end.base)}</b></div>
            <div>По сценарию<b>{rub(end.scenario)}</b></div></div>
          <dl><div><dt>Капитал сейчас</dt><dd>{rub(result!.capital)}</dd></div>
            <div><dt>Пополнения</dt><dd>{rub(end.deposits)}</dd></div>
            <div><dt>Вложено после комиссий</dt><dd>{rub(end.invested)}</dd></div>
            <div><dt>Доход новых вложений</dt><dd>{rub(end.interest)}</dd></div>
            <div><dt>Комиссии покупок</dt><dd>{rub(end.fees)}</dd></div></dl>
          <details><summary>Сравнение по месяцам</summary><div className="table-scroll">
            <table><thead><tr><th>Месяц</th><th>Без изменений</th><th>Сценарий</th></tr></thead>
              <tbody>{months.map(m => <tr key={m.month}><td>{monthLabel(m.month)}</td><td>{rub(m.base)}</td><td>{rub(m.scenario)}</td></tr>)}</tbody></table>
          </div></details>
        </>}
      <details><summary>Допущения и ограничения</summary>
        <p>{result?.fee != null ? 'Комиссия ' + amount(result.fee) + ' % · ' +
          (body?.fee != null ? 'указана вручную' : 'по подтверждённому тарифу') : 'Комиссия не задана.'}</p>
        <p>В конце каждого месяца, включая текущий, заданная доля пополнения, выплат и новых процентов вкладывается с учётом комиссии. Остальное остаётся деньгами. Текущий остаток не вкладывается.</p>
        <p>Новые вложения условно делимы. Ставка задана вами, проценты начисляются со следующего месяца по 1/12 ставки. Тариф «Инвестор» применяется только при подтверждении, введённая комиссия заменяет его в модели.</p>
        <p>До возврата номинала сохраняется сегодняшняя чистая цена в процентах. При возврате списывается соответствующая часть позиции. Текущий НКД вычитается при первом купоне, будущий НКД между купонами не моделируется.</p>
        <p>Налоговый режим не подтверждён. Изменения цен и ставок, дефолты и участие в офертах не моделируются. Итог не гарантирован.</p>
      </details>
      <button className="link" onClick={() => update(defaults)}>Сбросить сценарий</button>
    </section>
  </div>;
}

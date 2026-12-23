import { useState } from 'react';
import { fixedAmount } from './portfolioFormat';
import { formatted, rateLabel } from './bondScenario';
import { categories, chart, firstMonth, monthName, warningLabel, type Category, type Projection } from './projection';

const percent = (v: string | null) => v == null ? '—' : rateLabel(v);
const cash = (v: string | null) => v == null ? '—' : fixedAmount(v);
const kinds = Object.keys(categories) as Category[];

function MonthlyForecast({ windows, as_of }: Projection) {
  const [offset, setOffset] = useState(0);
  const [key, setKey] = useState<Category>('total');
  const [selected, select] = useState<number | null>(null);
  const index = Math.min(offset, windows.length - 1);
  const period = windows[index];
  const rows = period.months;
  const active = selected ?? firstMonth(rows, key);
  const month = rows[active];
  const bars = chart(rows, key);
  const events = month.events.filter(e => key === 'total' || e.kind === key);
  function jump(n: number) { setOffset(n); select(null); }

  return <section className="payouts" aria-label="Прогноз выплат по месяцам">
    <h4>Прогноз выплат по месяцам</h4>
    <div className="period-nav">
      <button disabled={!index} aria-label="Предыдущие 12 месяцев" onClick={() => jump(index - 1)}>←</button>
      <b>{monthName(rows[0].month)} – {monthName(rows[11].month)}</b>
      <button disabled={index === windows.length - 1} aria-label="Следующие 12 месяцев" onClick={() => jump(index + 1)}>→</button>
    </div>
    <div className="category-nav" role="group" aria-label="Вид выплат">
      {kinds.map(k => <button key={k} aria-pressed={key === k} onClick={() => { setKey(k); select(null); }}>
        {categories[k]}</button>)}
    </div>
    <div className="forecast-totals">
      <div>До покупки<strong>{cash(period.before[key])}</strong></div>
      <div>После покупки<strong>{cash(period.after[key])}</strong></div>
      <div>От новых бумаг<strong>{cash(period.added[key])}</strong></div>
    </div>
    <div className="payment-bars" role="group" aria-label="Выберите месяц для расшифровки">
      {rows.map((m, n) => {
        const bar = bars[n];
        const description = monthName(m.month) + ' · до ' + fixedAmount(m.before[key]) +
          ' · после ' + fixedAmount(m.after[key]) + ' · от новых бумаг ' + fixedAmount(m.added[key]);
        return <button key={m.month} title={description} aria-label={description}
          aria-pressed={n === active} onClick={() => select(n)}>
          <span className="bar-stack" aria-hidden="true">
            {bar.current === null && <span className="unknown-bar">?</span>}
            {bar.extra !== null && bar.extra > 0 && <span className="extra-bar" style={{ height: bar.extra + '%' }}/>}
            {bar.current !== null && bar.current > 0 && <span className="current-bar" style={{ height: bar.current + '%' }}/>}
          </span>
          <span>{monthName(m.month).slice(0, 3)}</span>
        </button>;
      })}
    </div>
    <div className="forecast-legend"><span>Сейчас</span><span>От новых бумаг</span></div>
    <div className="receipt-list" aria-live="polite">
      <b>{monthName(month.month)} · {categories[key]}</b>
      <p>До {cash(month.before[key])} · после {cash(month.after[key])} · от новых бумаг {cash(month.added[key])}</p>
      {events.map((e, n) => <div key={n}>
        <span>{e.date.slice(8)}.{e.date.slice(5, 7)} · {e.secid} · {categories[e.kind]}
          {e.added && <small> · в плане</small>}</span><b>{fixedAmount(e.amount)}</b>
      </div>)}
      {!events.length && month.after[key] !== null && <p>В этом месяце таких выплат по графику нет.</p>}
      {month.after[key] === null && <p className="payment-warning">Данные за месяц неполные. Показаны доступные выплаты.</p>}
    </div>
    <details>
      <summary>Таблица за 12 месяцев</summary>
      <div className="table-scroll"><table><thead><tr><th>Месяц</th><th>До</th><th>После</th><th>От новых бумаг</th></tr></thead>
        <tbody>{rows.map(m => <tr key={m.month}><th scope="row">{monthName(m.month)}</th>
          <td>{cash(m.before[key])}</td><td>{cash(m.after[key])}</td><td>{cash(m.added[key])}</td>
        </tr>)}</tbody></table></div>
    </details>
    <p className="muted">По графикам MOEX после {as_of.split('-').reverse().join('.')} МСК. Для новых бумаг — после даты расчётов.
      Прогноз до налогов при удержании до погашения, без дальнейших покупок и исполнения оферт. Амортизация и погашение возвращают капитал.
      Фактические суммы и даты зачислений могут отличаться.</p>
  </section>;
}

export function PortfolioProjection({ value: v }: { value: Projection }) {
  const a = v.before, b = v.after;
  const rows = [
    ['Деньги на счёте', cash(a.cash), cash(b.cash)],
    ['Облигации с НКД', cash(a.bonds), cash(b.bonds)],
    ['Доля облигаций', percent(a.bond_share), percent(b.bond_share)],
    ['Выпуски', a.issues, b.issues],
    ['Бумаг, шт.', a.units === null ? '—' : formatted(a.units), b.units === null ? '—' : formatted(b.units)],
    ['Весь портфель', cash(a.total), cash(b.total)],
  ];
  return <section className="projection" aria-label="Портфель до и после реинвестирования">
    <h4>Портфель до и после покупки</h4>
    <div className="table-scroll"><table><thead><tr><th>Показатель</th><th>Сейчас</th><th>По плану</th></tr></thead>
      <tbody>{rows.map(r => <tr key={r[0]}><th scope="row">{r[0]}</th><td>{r[1]}</td><td>{r[2]}</td></tr>)}</tbody>
    </table></div>
    <p className="muted">Текущие бумаги оценены по данным MOEX, новые — по цене покупки с НКД.
      Комиссия {fixedAmount(v.fees)} списывается из денег. Цены для сравнения зафиксированы.</p>
    {!!v.issuers.length && <details>
      <summary>Стоимость и доли по эмитентам</summary>
      <div className="table-scroll"><table><thead><tr><th>Эмитент</th><th>Сейчас</th><th>По плану</th></tr></thead>
        <tbody>{v.issuers.map((r, i) => <tr key={i}><th scope="row">{r.name}</th>
          <td>{cash(r.before)}<small>{percent(r.before_pct)}</small></td>
          <td>{cash(r.after)}<small>{percent(r.after_pct)}</small></td></tr>)}</tbody>
      </table></div>
    </details>}
    {(v.warnings.length > 0 || !a.total || !b.total) && <div className="payment-warning">
      <p>Прочерк и знак вопроса означают нехватку данных.</p>
      {v.warnings.map((w, i) => <p key={i}>{w.secid} · {warningLabel(w.reason)}</p>)}
    </div>}
    <MonthlyForecast {...v}/>
  </section>;
}

import { useState } from 'react';
import { current, issuerWeights, stamp, type Money, type Navigate } from './desk';
import { milestone, dateLabel } from './eventFormat';
import { amount, fixedAmount } from './portfolioFormat';
import type { PortfolioData } from './Portfolio';
import type { Advice } from './ReinvestmentPlan';
import { MarketProbe } from './MarketProbe';
import { Icon } from './Icons';

export const money = (v: Money, currency: Money = 'RUB') =>
  fixedAmount(v, currency === 'RUB' || currency === 'SUR' ? ' ₽' : currency ? ' ' + currency : '');
const percent = (v: number) => v.toLocaleString('ru-RU', { maximumFractionDigits: 2 }) + ' %';
type Props = { data: PortfolioData };
const categories = { coupon: 'Купон', amortization: 'Амортизация', redemption: 'Погашение' };

export function Status({ data: d, now }: Props & { now: number }) {
  const market = d.market && current(d.market.until, now) ? d.market : null;
  return <div className="statusline">
    <span className={market?.active ? 'live' : ''}><i/>{market ? (market.active ? 'Торги идут' : 'Торги закрыты') +
      ' · ' + market.ticker : 'Статус торгов неизвестен'}</span>
    <span>БКС · {stamp(d.last_sync)}</span>
  </div>;
}

function Structure({ data: d }: Props) {
  const groups = issuerWeights(d.positions);
  const known = d.total != null && Number(d.total) > 0 && d.bonds_total != null && d.cash_total != null &&
    !d.positions.some(p => Number(p.quantity) < 0) && Number(d.cash_total) >= 0;
  // Floating point is only used for chart geometry, never to value the account.
  const share = known ? 100 * Number(d.bonds_total) / Number(d.total) : 0;
  return <section className="panel structure"><h2>Структура капитала</h2>
    {!known ? <p>Доли появятся при полной положительной оценке в одной валюте.</p> : <>
      <div className="composition">
        <div className="donut" style={{ background: 'conic-gradient(var(--accent) ' + share + '%, var(--cash) 0)' }}>
          <div><b>{percent(100 - share)}</b><small>Деньги</small></div>
        </div>
        <div className="legend">
          <div><i/>Деньги <b>{percent(100 - share)}</b></div>
          <div><i/>Облигации <b>{percent(share)}</b></div>
        </div>
      </div>
      {groups?.length ? <div className="issuers"><small>Доли эмитентов в портфеле</small>
        {groups.map((g,i) => <div key={i}><div className="split">{g.name}<b>{percent(g.percent)}</b></div>
          <meter min={0} max={100} value={g.percent} aria-label={g.name}/></div>)}</div> :
        <p className="note">{groups ? 'Концентрации по эмитентам пока нет.' : 'Для оценки концентрации нужно подтвердить эмитентов всех бумаг.'}</p>}
    </>}
  </section>;
}

function Upcoming({ data: d, go }: Props & { go: Navigate }) {
  const rows = d.payments.holdings.flatMap(p => p.events.map(e => ({
    date: e.date, ticker: p.secid, title: categories[e.kind], value: money(e.amount),
  })));
  for (const e of d.corporate_events?.events ?? []) {
    if (e.kind === 'offer') rows.push({ date: e.next_date, ticker: e.secid, title: 'Оферта', value: milestone(e) });
    else if (!rows.some(r => r.date === e.date && r.ticker === e.secid && r.title === categories[e.kind]))
      rows.push({ date: e.date, ticker: e.secid, title: categories[e.kind], value: 'Сумма неизвестна' });
  }
  rows.sort((a,b) => a.date.localeCompare(b.date));
  return <section className="panel upcoming">
    <div className="split"><h2>Ближайшие события</h2><button className="link" onClick={() => go('forecast')}>Прогноз <Icon name="next" size={16}/></button></div>
    {!d.payments.positions_current ? <p>Обновите позиции для проверки расписания.</p> : rows.length ?
      rows.slice(0, 5).map((e,i) => <div className="event" key={i}>
        <small>{dateLabel(e.date)}</small><div>{e.title}<small>{e.ticker}</small></div><b>{e.value}</b></div>) :
      <div className="empty"><span className="tile"><Icon name="calendar" size={24}/></span>
        <b>{d.positions.length ? 'Нет подтверждённых дат' : 'В портфеле пока нет облигаций'}</b>
        <p>Здесь появятся купоны, амортизации, погашения и оферты.</p></div>}
    {(d.payments.excluded.length > 0 || d.payments.holdings.some(h => h.warnings.length) ||
      !!d.corporate_events?.notices.length) && <button className="link warn" onClick={() => go('assets')}>Часть расписания требует сверки</button>}
  </section>;
}

export function Decision({ advice, go }: { advice: Advice; go?: Navigate }) {
  return <section className="panel decision"><div className="row"><span className="tile mint"><Icon name="ideas" size={22}/></span>
    <span className="label">На сегодня</span></div>
    <h2>{advice.loading ? 'Проверяем план' : advice.title}</h2><p>{advice.detail}</p>
    {go && <button className="primary" onClick={() => go('ideas')}>К рекомендациям <Icon name="next"/></button>}
  </section>;
}

export function Home({ data: d, advice, go }: Props & { advice: Advice; go: Navigate }) {
  return <div className="overview">
    <section className="capital">
      <svg viewBox="0 0 360 200" preserveAspectRatio="none" aria-hidden="true">
        {Array.from({ length: 28 }, (_,i) => <path key={i} d={`M${18*i-120} 210 C${160+i*8} 180 ${125+i*4} ${-94+11*i} 375 ${14+6*i}`}/>)}
      </svg>
      <span className="label">Стоимость портфеля</span>
      <div className="total">{money(d.total, d.currency)}</div>
      <div className="result">Результат с учётом пополнений и выводов
        <b>{money(d.performance.result)}{d.performance.return_pct != null && '  ·  ' + fixedAmount(d.performance.return_pct, ' %')}</b>
        {d.performance.start && d.performance.end && <small>{dateLabel(d.performance.start)} — {dateLabel(d.performance.end)} · за период</small>}
      </div>
      <div className="figures">
        <div><span><Icon name="bond"/>Облигации с НКД</span><strong>{money(d.bonds_total, d.bonds_currency)}</strong></div>
        <div><span><Icon name="wallet"/>Свободно</span><strong>{money(d.free, d.cash_currency)}</strong></div>
        <div><span><Icon name="lock"/>Заблокировано</span><strong>{money(d.locked, d.cash_currency)}</strong></div>
      </div>
    </section>
    <Decision advice={advice} go={go}/>
    <Upcoming data={d} go={go}/><Structure data={d}/>
  </div>;
}

export function Assets({ data: d, go }: Props & { go: Navigate }) {
  const [query, search] = useState('');
  const [board, filter] = useState('');
  const [selected, select] = useState('');
  const [browse, setBrowse] = useState(false);
  const rows = d.positions.filter(p => (!board || p.board === board) &&
    [p.ticker,p.name,p.isin,p.issuer].join(' ').toLowerCase().includes(query.trim().toLowerCase()));
  return <>
    <div className="overview">
      <section className="panel"><div className="split"><h2>Активы</h2>
        <button className="link" onClick={() => setBrowse(v => !v)}>{browse ? 'Закрыть справочник' : 'Справочник облигаций'}</button></div>
        <div className="filters"><label><Icon name="search"/><input type="search" value={query} aria-label="Поиск по активам"
          onChange={e => search(e.target.value)} placeholder="Название, ISIN или эмитент"/></label>
          <select aria-label="Режим торгов" value={board} onChange={e => filter(e.target.value)}>
            <option value="">Все режимы</option>
            {[...new Set(['TQOB','TQCB',...d.positions.map(r => r.board)])].map(k => <option key={k}>{k}</option>)}
          </select></div>
        {!rows.length && <div className="empty"><span className="tile"><Icon name="assets" size={24}/></span>
          <b>{d.positions.length ? 'Ничего не найдено' : d.payments.positions_current ? 'Открытых позиций нет' : 'Позиции не подтверждены'}</b>
          {d.positions.length ? <button className="link" onClick={() => { search(''); filter(''); }}>Сбросить фильтры</button> :
            <button className="link" onClick={() => go('ideas')}>Перейти к подбору <Icon name="next"/></button>}</div>}
        {rows.map(p => {
          const key = [p.board,p.ticker,p.exchange,p.settlement].join('/');
          return <div key={key} className="holding">
            <button className="split" aria-expanded={key === selected} onClick={() => select(selected === key ? '' : key)}>
              <b>{p.name || p.ticker}</b><span>{amount(p.quantity)} шт. · {key === selected ? 'Свернуть' : 'Подробнее'}</span>
            </button>
            <small>{p.ticker} · {p.board} / {p.settlement} · {p.issuer ?? 'Эмитент не подтверждён'}</small>
            <div className="metrics">
              <div>Чистая стоимость<b>{money(p.clean_value, p.currency)}</b></div>
              <div>НКД позиции<b>{money(p.accrued, p.currency)}</b></div>
              <div>Номинал<b>{money(p.nominal, p.currency)}</b></div>
              <div>Доходность MOEX<b>{fixedAmount(p.yield_pct, ' %')}</b></div>
              <div>Доля<b>{fixedAmount(p.share, ' %')}</b></div>
            </div>
            <small>{p.quote_fresh ? stamp(p.quote_time) : 'Котировка не подтверждена'}</small>
            {key === selected && <>
              <dl><div><dt>Себестоимость за шт. · {p.cost_source === 'fifo' ? 'FIFO' : p.cost_source ? 'Отчёт' : 'Нет источника'}</dt>
                <dd>{money(p.acquisition_price,p.currency)}</dd></div>
                <div><dt>Результат без НКД и комиссий</dt><dd>{money(p.profit,p.currency)}</dd></div>
                <div><dt>Блокировки на покупку / продажу</dt><dd>{amount(p.locked_buy)} / {amount(p.locked_sell)}</dd></div></dl>
              {p.isin && <MarketProbe instrument={{ secid:p.ticker, isin:p.isin, board:p.board, name:p.name ?? p.ticker }}/>}
            </>}
          </div>;
        })}
      </section>
      <Structure data={d}/>
    </div>
    {browse && <MarketProbe/>}
  </>;
}

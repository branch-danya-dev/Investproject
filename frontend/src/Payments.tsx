import { formatted } from './bondScenario';
import { amount } from './portfolioFormat';

type Money = string | null;
type Category = 'coupon' | 'amortization' | 'redemption';
type Entry = { kind: Category; date: string; record_date: string | null;
  reason: string | null; per_unit: Money; amount: Money };
export type Plan = {
  secid: string; board: string; units: number; after: string; as_of: string | null;
  coupon_total: Money; principal_total: Money; events: Entry[]; warnings: string[];
};
type Credit = { kind: Category; ticker: string | null; currency: string; amount: string; date: string;
  operation: string; credited_at: string };
export type AccountPayments = {
  positions_current: boolean; history_complete: boolean; credited: Credit[];
  holdings: (Plan & { exchange: string; settlement: string })[];
  excluded: { ticker: string; board: string; reason: string }[];
};

const names = { coupon: 'Купон', amortization: 'Амортизация', redemption: 'Погашение' };
const warning: Record<string, string> = {
  refresh_required: 'Для календаря обновите характеристики и расписание выпуска.',
  unsupported_currency: 'Календарь доступен для рублёвых выпусков TQOB и TQCB.',
  missing_coupons: 'Нет актуального графика купонов.',
  missing_amortizations: 'Нет актуального графика возврата номинала.',
  missing_date: 'Выплаты без даты пропущены.',
  past_record: 'Пропущены выплаты, для которых дата фиксации прав уже прошла.',
  invalid_record: 'Проверьте дату фиксации прав.',
  ambiguous: 'В графике есть пересекающиеся выплаты. Спорные строки исключены.',
  unknown_currency: 'Валюта выплаты не подтверждена как рубль.',
  unknown_amount: 'Для части выплат сумма ещё неизвестна. Итог по этой категории недоступен.',
  multiple_positions: 'Несколько позиций одного выпуска. Для расчёта нужен однозначный остаток.',
  unknown_issue: 'Выпуск не сопоставлен со справочником рублёвых облигаций.',
  unknown_units: 'Количество бумаг не подтверждено.',
};
const rub = (v: Money) => v == null ? 'Недоступно' : formatted(v, 2) + ' ₽';
const day = (value: string) => value.split('-').reverse().join('.');

export function ScheduledPayments({ plan }: { plan: Plan }) {
  const events = plan.events;
  return <section className="payment-plan">
    <span className="eyebrow">M6 · ГРАФИК MOEX</span>
    <h3>Выплаты на {formatted(String(plan.units))} шт.</h3>
    <p className="muted">После {day(plan.after)} при удержании бумаг. До налогов, при наличии права на выплату.</p>
    {events.length > 0 && <>
      <div className="payment-sums">
        <div>Купоны<strong>{rub(plan.coupon_total)}</strong></div>
        <div>Возврат номинала<strong>{rub(plan.principal_total)}</strong></div>
      </div>
      <p className="muted">Суммы по строкам графика. Погашение и амортизация возвращают капитал.</p>
      <details>
        <summary>Ближайшая дата · {day(events[0].date)} · Весь график ({events.length})</summary>
        <div className="table-scroll"><table>
          <thead><tr><th>Дата выплаты</th><th>Тип</th><th>За бумагу</th><th>За {plan.units} шт.</th></tr></thead>
          <tbody>{events.map(e => <tr key={e.date + e.kind}>
            <td>{day(e.date)}{e.record_date && <small>Фиксация {day(e.record_date)}</small>}</td>
            <td>{names[e.kind]}</td><td>{rub(e.per_unit)}</td>
            <td>{e.reason === 'unknown_amount' ? 'Пока неизвестно' : rub(e.amount)}</td>
          </tr>)}</tbody>
        </table></div>
      </details>
    </>}
    {!events.length && !plan.warnings.length && <p>В графике нет более поздних выплат.</p>}
    {plan.warnings.map(code => <p className="payment-warning" key={code}>{warning[code] ?? 'График неполный.'}</p>)}
    {plan.as_of && <p className="muted">График обновлён {new Date(plan.as_of).toLocaleString('ru-RU')}.</p>}
  </section>;
}

export function PortfolioPayments({ data }: { data: AccountPayments }) {
  return <section className="account-payments">
    <h3>Выплаты по облигациям</h3>
    <p className="muted">По графику MOEX · текущие позиции</p>
    {!data.positions_current ? <p>Для расчёта дождитесь обновления позиций.</p> :
      !data.holdings.length && !data.excluded.length && <p>Нет открытых облигаций для расчёта.</p>}
    {data.excluded.map((r, i) => <p key={i} className="payment-warning">{r.ticker} · {r.board} · {warning[r.reason]}</p>)}
    {data.holdings.map(plan => <details key={plan.secid + plan.board}>
      <summary>{plan.secid} · {plan.board} · {plan.exchange} / {plan.settlement}
        {plan.events.length > 0 && ' · ' + day(plan.events[0].date)}</summary>
      <ScheduledPayments plan={plan} />
    </details>)}
    <details open={data.credited.length > 0}>
      <summary>Зачислено БКС · подтверждённые операции ({data.credited.length})</summary>
      {data.credited.length ? <div className="table-scroll"><table>
        <thead><tr><th>Дата</th><th>Выпуск</th><th>Тип</th><th>Сумма</th></tr></thead>
        <tbody>{data.credited.map((r, i) => <tr key={i}><td>{day(r.date)}</td><td>{r.ticker ?? 'Не указан'}</td>
          <td>{names[r.kind]}<small>БКС · {r.operation}</small></td>
          <td>{amount(r.amount, r.currency)}</td></tr>)}</tbody>
      </table></div> : <p>В загруженной истории нет распознанных зачислений по облигациям.</p>}
    </details>
    {!data.history_complete && <p className="payment-warning">История операций неполная или требует обновления.</p>}
  </section>;
}

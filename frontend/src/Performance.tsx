import { amount, fixedAmount } from './portfolioFormat';

type Money = string | null;
type Entry = {
  kind: 'buy' | 'sell' | 'redemption' | 'amortization'; date: string; quantity: string;
  clean: string; accrued: Money; released: Money; realized: Money; remaining_cost: string;
  remaining_quantity: string; before?: string; per_unit?: string; fills?: number;
  sources: { bought: string; quantity: string; cost: string }[];
};
type Book = { ticker: string; board: string; reason: string | null; cost: Money; quantity: string;
  realized: Money; entries: Entry[] };
export type Performance = {
  reason: string | null; result: Money; return_pct: Money; bonds: Book[];
  start?: string; end?: string; days?: number; totals?: Record<string, string>; net?: string;
  weighted_capital?: Money; flows?: { date: string; amount: string; days: number }[];
};

const reasons: Record<string, string> = {
  account: 'Нужна привязка всех записей к одному счёту БКС. Проверьте подключение и повторите обновление.',
  history: 'Для расчёта нужны полные сделки и операции за один период. Проверьте состояние данных ниже.',
  sync: 'Дождитесь окончания синхронизации с БКС.',
  stale: 'Обновите портфель. Срок актуальности остатков или истории истёк.',
  cash: 'Движения денег не сходятся с остатком БКС. Сверьте начальный остаток, переводы, комиссии и расчёты по сделкам с отчётом.',
  currency: 'Для расчёта нужен один рублёвый остаток в одном режиме расчётов.',
  positions: 'Бумаги не сходятся с остатками БКС. Сверьте переводы, количество и режим расчётов по отчёту.',
  opening_positions: 'Не хватает покупок для списания. Проверьте входящие бумаги и более ранние сделки в отчёте БКС.',
  opening_cash: 'Для отсчёта с нуля нужно первое пополнение. Сверьте начало истории и входящий остаток с отчётом БКС.',
  principal: 'Не удалось сверить возврат номинала. Нужны график погашения, дата, сумма зачисления и количество бумаг на дату фиксации.',
  operations: 'Есть неподтверждённая или неизвестная операция. Сверьте её вид, статус, валюту и сумму с выпиской.',
  dates: 'Проверьте даты истории, часовой пояс и время последнего обновления.',
  trades: 'Проверьте сторону, количество, объём, режим и валюту расчётов по сделкам в отчёте БКС.',
  order: 'У сделок совпадает время. Для списания нужна последовательность исполнений из отчёта БКС.',
  accrued: 'Для чистой себестоимости нужен НКД по каждой сделке. Уточните его в брокерском отчёте.',
  valuation: 'Нет полной актуальной оценки всех открытых позиций с НКД.',
  duration: 'Процент появится после смены календарной даты по Москве.',
  capital: 'Процент недоступен при нулевом или отрицательном средневзвешенном капитале.',
};
const reasonText = (key: string) => reasons[key] ?? 'Для сверки нужны корректные даты и суммы из отчёта БКС.';
const names = { buy: 'Покупка', sell: 'Продажа', redemption: 'Погашение', amortization: 'Амортизация' };
const fields = { deposits: 'Пополнения', withdrawals: 'Выводы', purchases: 'Покупки с НКД', sales: 'Продажи с НКД',
  coupons: 'Купоны', dividends: 'Дивиденды', principal: 'Возврат номинала', fees: 'Комиссии' };
const day = (s: string) => s.split('-').reverse().join('.');
const time = (s: string) => s.length === 10 ? day(s) : new Date(s).toLocaleString('ru-RU', { timeZone: 'Europe/Moscow' });

function Basis({ book }: { book: Book }) {
  return <details>
    <summary>{book.ticker} · {book.board} · {book.quantity === '0' ? 'Позиция закрыта' : amount(book.quantity) + ' шт.'}
      {' · '}{book.reason ? 'Нужна сверка' : 'Результат списаний ' + fixedAmount(book.realized)}</summary>
    {book.reason ? <p className="payment-warning">{reasonText(book.reason)}</p> : <>
      <p>Чистая себестоимость остатка <b>{fixedAmount(book.cost)}</b>. При продаже первыми списываются ранние покупки.
        При амортизации списывается доля стоимости каждой партии пропорционально погашенному номиналу.</p>
      <div className="table-scroll"><table>
        <thead><tr><th>Дата, мск</th><th>Операция</th><th>Шт.</th><th>Без НКД, ₽</th><th>НКД, ₽</th>
          <th>Списано, ₽</th><th>Результат, ₽</th><th>Осталось, шт.</th><th>Себестоимость, ₽</th></tr></thead>
        <tbody>{book.entries.map((e, i) => <tr key={i}>
          <td>{time(e.date)}</td><td>{names[e.kind]}
            {e.fills && e.fills > 1 && <small>Исполнений · {e.fills}</small>}
            {e.before && <small>{amount(e.per_unit!)} из {amount(e.before)} ₽ на бумагу</small>}</td>
          <td>{amount(e.quantity)}</td><td>{fixedAmount(e.clean, '')}</td>
          <td>{e.accrued === null ? '—' : fixedAmount(e.accrued, '')}</td>
          <td>{e.released === null ? '—' : <details><summary>{fixedAmount(e.released, '')}</summary>
            {e.sources.map((part, j) => <small key={j}>{time(part.bought)} · {amount(part.quantity)} шт. · {fixedAmount(part.cost)}</small>)}
          </details>}</td><td>{e.realized === null ? '—' : fixedAmount(e.realized, '')}</td>
          <td>{amount(e.remaining_quantity)}</td><td>{fixedAmount(e.remaining_cost, '')}</td>
        </tr>)}</tbody>
      </table></div>
      <p>Раскройте списанную сумму, чтобы посмотреть исходные покупки. Результат по выпуску показан без НКД, купонов и комиссий.</p>
    </>}
  </details>;
}

export function PortfolioPerformance({ data, total, cash }: { data: Performance; total: Money; cash: Money }) {
  return <section className="account-payments performance" aria-labelledby="performance-title">
    <h3 id="performance-title">Результат портфеля</h3>
    {data.start && data.end && <p>{day(data.start)} — {day(data.end)} · по данным БКС, мск</p>}
    <div className="payment-sums">
      <div>Прибыль или убыток<strong>{fixedAmount(data.result)}</strong></div>
      <div>Доходность за период · оценка<strong>{fixedAmount(data.return_pct, '%')}</strong></div>
    </div>
    {data.reason && <p className="payment-warning">{reasonText(data.reason)}</p>}
    {data.totals && <details>
      <summary>Как получился результат</summary>
      <p>Расчёт начинается с первого пополнения в загруженной истории. Приняты нулевые входящие остатки.
        Деньги и количество бумаг сверены с БКС. Результат равен стоимости портфеля с НКД за вычетом чистого пополнения.</p>
      <dl>
        <div><dt>Портфель на конец периода</dt><dd>{fixedAmount(total)}</dd></div>
        <div><dt>Пополнения за вычетом выводов</dt><dd>{fixedAmount(data.net!)}</dd></div>
        <div><dt>Средневзвешенный капитал</dt><dd>{fixedAmount(data.weighted_capital ?? null)}</dd></div>
      </dl>
      <p>По методу Modified Dietz прибыль делится на средневзвешенный капитал. Вес каждого перевода равен доле
        оставшихся дней из {data.days} за период. День перевода исключён. Процент за период не пересчитывается в годовой.</p>
      <div className="table-scroll"><table><thead><tr><th>Дата</th><th>Ввод / вывод</th><th>Дней до конца</th></tr></thead>
        <tbody>{data.flows?.map((row, i) => <tr key={i}><td>{day(row.date)}</td>
          <td>{fixedAmount(row.amount)}</td><td>{row.days}</td></tr>)}</tbody></table></div>
      <details><summary>Сверка денежных движений</summary><dl>
        {Object.entries(fields).map(([field, label]) => <div key={field}><dt>{label}</dt><dd>{fixedAmount(data.totals![field])}</dd></div>)}
        <div><dt>Остаток по данным БКС</dt><dd>{fixedAmount(cash)}</dd></div></dl>
        <p>В суммах учтены только проведённые операции. Комиссии вычтены один раз по счёту. Объём сделки уже включает НКД.
          Возврат номинала уменьшает стоимость позиции. Источники доступны ниже в разделе «История».</p>
      </details>
    </details>}
    {data.bonds.length > 0 && <><h3>Себестоимость облигаций · FIFO</h3>
      <p>Управленческий расчёт по сделкам. Для налогового учёта используйте отчёт брокера.</p>
      {data.bonds.map(book => <Basis key={book.ticker + ':' + book.board} book={book} />)}</>}
  </section>;
}

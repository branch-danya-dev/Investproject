import { useEffect, useRef, useState } from 'react';
import { formatted, rateLabel, scenario, type Inputs } from './bondScenario';
import { ScheduledPayments, type Plan } from './Payments';

type Cost = {
  lots: number; units: number; clean: string; accrued: string; rounding: string; gross: string;
  fee: string | null; total: string | null; remaining: string | null;
  levels: { lots: number; price_pct: string; gross: string }[];
};
type Result = {
  selected: Cost | null; maximum: Cost | null; visible_lots: number | null;
  limited_by: 'depth' | 'budget' | 'calculation_limit' | null; next_shortfall: string | null;
  source: 'manual' | 'bcs'; settlement_date: string; book_at: string | null;
  valid_seconds: number | null; lot_size: number; face: string; accrued_per_unit: string;
  fee_pct: string | null; fee_source: 'bcs_investor' | 'manual' | 'unknown';
  payments: Plan | null;
  yield_to_maturity: MaturityReturn;
};

type MaturityReturn = {
  annual_pct: string | null; period_pct: string | null; profit: string | null; receipts: string | null;
  maturity_date: string | null; days: number | null; reason: string | null;
};

const yieldMessages: Record<string, string> = {
  unknown_fee: 'Нужна ставка комиссии. Подтвердите тариф или укажите её вручную.',
  incomplete_schedule: 'Проверьте предупреждения в графике и обновите данные выпуска.',
  unknown_amount: 'Для расчёта нужны суммы всех будущих купонов и выплат номинала.',
  missing_maturity: 'Биржа не подтвердила дату погашения после покупки.',
  invalid_dates: 'Даты выплат не согласуются с датами расчётов и погашения.',
  invalid_principal: 'График возврата номинала не сходится с остатком долга на дату расчётов.',
  coupon_gap: 'Не удалось подтвердить непрерывный график купонов до погашения.',
  rate_out_of_range: 'Не удалось определить ставку с достаточной точностью.',
};

const messages: Record<string, string> = {
  stale_spec: 'Обновите характеристики выпуска.',
  missing_terms: 'Для расчёта нужны номинал на дату расчётов, НКД, шаг цены и размер лота.',
  inactive_instrument: 'Выпуск неактивен в реестре.',
  stale_settlement: 'Проверьте дату расчётов. Нажмите «Обновить данные» в карточке.',
  unsupported_currency: 'Расчёт доступен при рублёвых номинале и расчётах.',
  book_units_unverified: 'Для этого размера лота доступен только расчёт по своей цене.',
  trading_unconfirmed: 'Не удалось подтвердить торговый статус. Обновите карточку или укажите свою цену.',
  broker_disabled: 'Стакан БКС не подключён. Можно указать свою цену.',
  stale_book: 'Время стакана не подтверждено или данные устарели. Запросите расчёт ещё раз.',
  book_unavailable: 'БКС не вернул стакан. Повторите позже или укажите свою цену.',
  empty_book: 'Сейчас в стакане нет предложений продавцов.',
  invalid_book: 'Не удалось проверить цены в стакане.',
  invalid_level: 'Проверьте цену и доступный объём.',
  invalid_fee: 'Комиссия должна быть от 0 до 100%.',
};

const rub = (v: string | null) => v == null ? 'Недоступно' : formatted(v, 2) + ' ₽';

function YieldSummary({ data, order }: { data: MaturityReturn; order: Cost }) {
  if (data.reason || data.annual_pct == null || data.period_pct == null) {
    return <p className="payment-warning">Доходность к погашению недоступна. {yieldMessages[data.reason ?? '']}</p>;
  }
  return <section className="yield-summary" aria-label="Доходность к погашению">
    <div className="estimate-total">
      <span>Доходность к погашению</span><strong>{rateLabel(data.annual_pct)} годовых</strong>
    </div>
    <p className="muted">Для {order.units} шт. до {data.maturity_date?.split('-').reverse().join('.')} · {data.days} дн. · до налогов</p>
    <dl>
      <div><dt>Выплаты за весь срок</dt><dd>{rub(data.receipts)}</dd></div>
      <div><dt>Результат за вычетом покупки</dt><dd>{rub(data.profit)}</dd></div>
      <div><dt>Доходность за весь срок</dt><dd>{rateLabel(data.period_pct)}</dd></div>
    </dl>
    <details>
      <summary>Как рассчитана доходность</summary>
      <p>Из всех купонов и возвратов номинала вычитаем полную стоимость покупки {rub(order.total)} с НКД и комиссией.
        Отношение результата к стоимости покупки даёт доходность за весь срок.</p>
      <p>Годовая ставка XIRR учитывает даты выплат. При этой ставке приведённая к дате расчётов сумма выплат
        равна стоимости покупки. Используем фактическое число дней и год в 365 дней.</p>
      <p>Предполагаем удержание до погашения и выплаты по графику без исполнения оферт.
        Налоги, дополнительные сборы и доход от реинвестирования в денежных суммах не учтены.</p>
    </details>
  </section>;
}

function Breakdown({ result, expired }: { result: Result; expired: boolean }) {
  const { selected: row, maximum: max, visible_lots: depth } = result;
  return <div className="estimate-result">
    <p className="muted">{result.book_at
      ? 'Стакан БКС · ' + new Date(result.book_at).toLocaleTimeString('ru-RU', { timeZone: 'Europe/Moscow' }) + ' мск · Видно лотов ' + depth
      : 'Сценарий по вашей цене без проверки доступного объёма'}</p>
    <p className="muted">Расчёты {result.settlement_date} · Номинал {rub(result.face)} · НКД {rub(result.accrued_per_unit)} за бумагу</p>
    {expired && <p className="market-error">Стакан устарел. Ниже сохранён предыдущий расчёт. Обновите его перед сравнением.</p>}
    {row ? <>
      <div className="estimate-total"><span>{row.total == null ? 'До комиссии' : 'Итого с комиссией'}</span>
        <strong>{rub(row.total ?? row.gross)}</strong></div>
      <dl>
        <div><dt>Лотов × бумаг в лоте</dt><dd>{row.lots} × {result.lot_size} = {row.units} шт.</dd></div>
        <div><dt>Стоимость без НКД</dt><dd>{rub(row.clean)}</dd></div>
        <div><dt>НКД</dt><dd>{rub(row.accrued)}</dd></div>
        {/[1-9]/.test(row.rounding) && <div><dt>Округление</dt><dd>{rub(row.rounding)}</dd></div>}
        <div><dt>Брокерская комиссия {result.fee_source === 'bcs_investor' ? '· БКС «Инвестор»' :
          result.fee_source === 'manual' ? '· вручную' : ''}
          {result.fee_pct != null && ' · ' + formatted(result.fee_pct) + '%'}</dt><dd>{rub(row.fee)}</dd></div>
        {row.remaining != null && <div><dt>{row.remaining.startsWith('-') ? 'Не хватает' : 'Остаток бюджета'}</dt>
          <dd>{rub(row.remaining.replace(/^-/, ''))}</dd></div>}
      </dl>
      <details open={row.levels.length === 1}><summary>Цены и суммы до комиссии</summary>
        {row.levels.map(l => <p key={l.price_pct}>{formatted(l.price_pct)}% номинала · {l.lots} лот. · {rub(l.gross)}</p>)}
      </details>
    </> : <p className="market-error">Для выбранного количества не хватает предложений в видимой части стакана.</p>}
    {max && <div className="estimate-max">
      <strong>Максимум в рамках бюджета · {max.lots} лот.</strong>
      <p>{max.units} шт. · {rub(max.total)} · Останется {rub(max.remaining)}</p>
      <p className="muted">{result.limited_by === 'depth' ? 'Предел задаёт видимый объём стакана.'
        : result.limited_by === 'calculation_limit' ? 'Достигнут предел калькулятора.'
        : 'До следующего лота не хватает ' + rub(result.next_shortfall)}</p>
    </div>}
    {result.fee_pct == null && <p>Ставка неизвестна. Подтвердите тариф в портфеле или введите ставку для этого расчёта. Итог и максимум лотов недоступны.</p>}
    {result.fee_source === 'bcs_investor' && <p className="muted">Ставка на покупку взята из сохранённого тарифа. Прочие возможные расходы не включены.</p>}
    {row && result.yield_to_maturity && <YieldSummary data={result.yield_to_maturity} order={row} />}
    {result.payments && <ScheduledPayments plan={result.payments} />}
  </div>;
}

export function BondCalculator({ url, tick, ready }: { url: string; tick: string; ready: boolean }) {
  const [values, setValues] = useState<Inputs>({source: 'bcs', lots: '1', budget: '', price: '', fee: ''});
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [expired, setExpired] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    const reset = () => { request.current?.abort(); setResult(null); setBusy(false); setError(''); };
    window.addEventListener('portfolio-fee-changed', reset);
    return () => { request.current?.abort(); window.removeEventListener('portfolio-fee-changed', reset); };
  }, []);
  useEffect(() => {
    if (result?.valid_seconds == null) return;
    const id = window.setTimeout(() => setExpired(true), result.valid_seconds * 1000);
    return () => window.clearTimeout(id);
  }, [result]);

  function edit(changes: Partial<Inputs>) {
    request.current?.abort();
    setValues(prev => ({ ...prev, ...changes }));
    setError(''); setResult(null); setBusy(false);
  }

  async function calculate(e: React.FormEvent) {
    e.preventDefault();
    request.current?.abort();
    const ctl = new AbortController();
    request.current = ctl;
    setError(''); setBusy(true); setResult(null); setExpired(false);
    try {
      const body = JSON.stringify(scenario(values));
      for (let attempt = 0; attempt < 18; attempt++) {
        const res = await fetch(url + '/estimate', { method: 'POST', mode: 'same-origin', cache: 'no-store',
          headers: { 'Content-Type': 'application/json', 'X-Portfolio-Request': '1' }, body, signal: ctl.signal });
        const data = await res.json();
        if (ctl.signal.aborted) return;
        if (res.status === 202) {
          await new Promise(resolve => window.setTimeout(resolve, 1000));
          if (ctl.signal.aborted) return;
          continue;
        }
        if (!res.ok) throw Error(data.error === 'off_tick' ? 'Цена должна быть кратна шагу ' + tick + '%.'
          : messages[data.error] ?? 'Не удалось выполнить расчёт. Проверьте поля и обновите данные.');
        setResult(data);
        return;
      }
      throw Error('Стакан пока не получен. Повторите расчёт позже.');
    } catch (e) {
      if (!ctl.signal.aborted) setError(e instanceof TypeError || e instanceof SyntaxError
        ? 'Нет связи с приложением.' : (e as Error).message);
    } finally { if (!ctl.signal.aborted) setBusy(false); }
  }

  return <section className="estimate" aria-labelledby="calc-title">
    <span className="eyebrow">M5 · ОЦЕНКА В РУБЛЯХ</span>
    <h3 id="calc-title">Расчёт покупки</h3>
    <form onSubmit={calculate}>
      <div className="market-form">
        <label>Источник цены<select value={values.source} onChange={e => edit({source: e.target.value as Inputs['source']})}>
          <option value="bcs">Продавцы в стакане БКС</option><option value="manual">Своя цена</option>
        </select></label>
        {values.source === 'manual' && <label>Цена, % номинала<input inputMode="decimal" value={values.price}
          required maxLength={20} placeholder={'Шаг ' + tick} onChange={e => edit({price: e.target.value})} /></label>}
        <label>Количество лотов<input inputMode="numeric" required maxLength={10} value={values.lots}
          onChange={e => edit({lots: e.target.value})} /></label>
        <label>Бюджет, ₽<input inputMode="decimal" maxLength={25} placeholder="Необязательно"
          value={values.budget} onChange={e => edit({budget: e.target.value})} /></label>
        <label>Комиссия, %<input inputMode="decimal" maxLength={12} placeholder="По тарифу"
          value={values.fee} onChange={e => edit({fee: e.target.value})} /></label>
      </div>
      <p className="muted">Пустое поле комиссии использует подтверждённый в портфеле тариф. Введённая ставка от суммы с НКД заменяет его только в этом расчёте.</p>
      <button disabled={busy || !ready}>{busy ? 'Идёт расчёт…' : result ? 'Пересчитать' : 'Рассчитать'}</button>
      {!ready && <p className="muted">Дождитесь загрузки или обновите характеристики выпуска.</p>}
    </form>
    {error && <p role="alert" className="market-error">{error}</p>}
    {result && <Breakdown result={result} expired={expired} />}
    {!result && <p className="muted">Рассчитаем график выплат и доходность к погашению для выбранного количества бумаг.</p>}
    <p className="muted">Заявка не создаётся. Деньги на счёте не резервируются.</p>
  </section>;
}

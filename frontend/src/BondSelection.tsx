import { useEffect, useRef, useState } from 'react';
import { priced } from './desk';
import { dateLabel } from './eventFormat';
import { fixedAmount } from './portfolioFormat';
import { formatted, rateLabel } from './bondScenario';
import { IssuerGroups, RuleLibrary, type SelectionRequest } from './SelectionRules';
import { agencies, blankLimits, compareInput, gradeLabel, grades, reasonLabel, remainingSeconds, spreadLabel,
  type CorporateInputs, type SelectionInputs } from './selection';

export type Credit = {
  issuer: string; inn: string; agency: string; rating: string | null; published: string | null; checked_at: string;
  turnover: string; trades: number; turnover_at: string; bid?: string; ask?: string; bid_size?: number; ask_size?: number;
  groups?: { name: string; exposure: string | null; cap: string; after_lot?: string }[];
  spread_pct?: string; exposure?: string; cap?: string; after_lot?: string;
};
type Issue = { secid: string; name: string; corporate?: Credit | null };
type Match = Issue & {
  isin: string; board: string; maturity: string; settlement: string; ask_pct: string; total: string;
  accrued: string; fee: string; remaining: string; annual_pct: string; profit: string;
  book_at: string; max_lots: number; limited_by: string;
};
type Rejected = Issue & { reason: string };
type Outcome = { name: string; matches: Match[]; rejected: Rejected[]; reserve: string; fee_pct: string; fee_source: string };
type Comparison = {
  skipped: Record<string, number>; outside: Rejected[];
  quotes: (Issue & { book_at: string | null; ask_pct: string | null })[];
  as_of: string; expires_at: string | null; scenarios: Outcome[];
  available: number; offset: number; count: number;
};
type Response = Comparison | { error: string } | { pending: string; waiting: number; count: number };
type Props = {
  request: SelectionRequest; account: string | null;
  eligible: boolean; onFailure: (error: unknown) => void; investor: boolean; revision: string;
};
const clock = (iso: string) => new Date(iso).toLocaleTimeString('ru-RU', { timeZone: 'Europe/Moscow' });
const limits: Record<string, string> = { depth: 'предел стакана', budget: 'предел бюджета', issuer: 'лимит эмитента',
  group: 'лимит группы', best_ask: 'объём по лучшей цене' };
const phases: Record<string, string> = { turnover: 'Проверяем оборот MOEX', ratings: 'Проверяем рейтинги выпусков в базе ЦБ',
  market: 'Загружаем графики MOEX', books: 'Получаем стаканы БКС' };

export function CreditInfo({ data: c }: { data: Credit }) {
  return <>
    <p>{c.issuer} · ИНН {c.inn}</p>
    {c.rating && c.published && <p><b>{agencies[c.agency]} · {c.rating}</b> от {dateLabel(c.published)}
      <span className="muted"> · проверено в {clock(c.checked_at)} МСК</span></p>}
    <p>Оборот {fixedAmount(c.turnover)} · сделок {c.trades} · MOEX на {clock(c.turnover_at)} МСК</p>
    {c.bid && c.ask && c.spread_pct && <p>Спрос {formatted(c.bid)}% × {c.bid_size} лот. · предложение {formatted(c.ask)}% × {c.ask_size} лот.
      {' · '}спред <b>{spreadLabel(c.spread_pct)}</b></p>}
    {c.exposure && c.cap && <p>Оценка облигаций эмитента {fixedAmount(c.exposure)}
      {c.after_lot && ' · с новым лотом ' + fixedAmount(c.after_lot)} · лимит {fixedAmount(c.cap)}</p>}
    {c.groups?.map(g => <p key={g.name}>Группа «{g.name}» · {fixedAmount(g.exposure)}
      {g.after_lot && ' · с новым лотом ' + fixedAmount(g.after_lot)} · лимит {fixedAmount(g.cap)}</p>)}
  </>;
}

function Option({ item }: { item: Match }) {
  return <article>
    <div className="panel-heading"><strong>{item.name}</strong><strong>{rateLabel(item.annual_pct)} годовых</strong></div>
    <p className="muted">{item.isin}{item.isin !== item.secid && ' · ' + item.secid} · {item.board}</p>
    {item.corporate && <CreditInfo data={item.corporate}/>}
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
        <div><dt>Доступно лотов по условиям</dt><dd>{item.max_lots} · {limits[item.limited_by] || 'предел расчёта'}</dd></div>
      </dl>
    </details>
  </article>;
}

function ScenarioTable({ result, select, active }: { result: Comparison; select: (v: number) => void; active: number }) {
  return <div className="table-scroll scenario-matrix">
    <table><caption>Одни и те же стаканы БКС для всех сценариев</caption>
      <thead><tr><th>Выпуск и цена</th>{result.scenarios.map((r, i) => <th key={r.name}>
        <button aria-pressed={i === active} onClick={() => select(i)}>{r.name}</button>
        <p>{fixedAmount(r.reserve)} · комиссия {formatted(r.fee_pct)}%</p>
      </th>)}</tr></thead>
      <tbody>{result.quotes.map(q => <tr key={q.secid}>
        <th scope="row">{q.name}<p className="muted">{q.secid}</p>
          {q.ask_pct && <p>{formatted(q.ask_pct)}% номинала</p>}
          {q.book_at && <p>{clock(q.book_at)} МСК</p>}</th>
        {result.scenarios.map(r => {
          const index = r.matches.findIndex(m => m.secid === q.secid);
          const m = r.matches[index];
          return <td key={r.name}>{m ? <>
            <b>№{index + 1} · {rateLabel(m.annual_pct)}</b>
            <p>Лот {fixedAmount(m.total)}</p><p>До {m.max_lots} лот. · {limits[m.limited_by] || 'предел расчёта'}</p>
          </> : reasonLabel(r.rejected.find(item => item.secid === q.secid)?.reason || '')}</td>;
        })}</tr>)}</tbody>
    </table>
  </div>;
}

const empty: SelectionInputs = { budget: '', maturity: '', goal: '', minimum: '', fee: '' };

export function BondSelection({ request, onFailure, investor, revision, account, eligible }: Props) {
  const [inputs, setInputs] = useState<SelectionInputs[]>([empty]);
  const [active, setActive] = useState(0);
  const values = inputs[active];
  const [comparison, setResult] = useState<Comparison | null>(null);
  const result = comparison && { ...comparison, ...comparison.scenarios[active],
    rejected: [...comparison.outside, ...comparison.scenarios[active].rejected] };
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
  }, [comparison]);

  const lastAccount = useRef(account);
  useEffect(() => {
    if (account) {
      if (lastAccount.current && lastAccount.current !== account) {
        setInputs([empty]); setActive(0); setPage(0);
      }
      lastAccount.current = account;
    }
  }, [account]);
  const corp = values.corporate;
  function replace(next: SelectionInputs) {
    cancel();
    setInputs(previous => previous.map((entry, i) => i === active ? next : entry));
    setPage(0);
  }
  function duplicate() {
    cancel(); setPage(0);
    setInputs([...inputs, { ...values, name: '' }]); setActive(inputs.length);
  }
  function remove() {
    cancel(); setPage(0);
    setInputs(inputs.filter((_, i) => i !== active)); setActive(Math.max(0, active - 1));
  }
  function update<K extends keyof SelectionInputs>(field: K, value: SelectionInputs[K]) {
    replace({ ...values, [field]: value });
  }

  function changeLimit(key: keyof CorporateInputs, value: string) {
    if (corp) update('corporate', { ...corp, [key]: value, ...(key === 'agency' ? { grade: '' } : {}) });
  }

  function start(next: number) {
    cancel();
    let body;
    try { body = compareInput(inputs, next, account ?? lastAccount.current); }
    catch (e) { setStatus((e as Error).message); return; }
    const controller = new AbortController();
    run.current = controller;
    setPending(true); setPage(next); setStatus('Проверяем реестр и позиции…');
    const started = Date.now();
    async function poll(input: ReturnType<typeof compareInput>) {
      try {
        const response = await request('/bond-selection/compare', 'POST', input, controller.signal) as Response;
        if (controller.signal.aborted) return;
        if ('pending' in response && Date.now() - started < 360000) {
          const phase = phases[response.pending];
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
  const unavailable = !eligible || (comparison && comparison.scenarios.some(r =>
    r.matches.some(m => !priced(m, comparison.expires_at, time))));
  return <section className="selection" aria-labelledby="selection-title">
    <div className="panel-heading"><h3 id="selection-title">Подбор облигаций</h3><span className="eyebrow">{corp ? 'TQCB' : 'ОФЗ-ПД'} · RUB</span></div>
    <p>Сравните по одному лоту рублёвых облигаций с фиксированным купоном. Исключаем уже открытые позиции.
      Бюджет задаётся для расчёта, деньги на счёте не резервируются.</p>
    <div className="selection-nav scenario-nav">
      {inputs.map((input, i) => <button key={i} aria-pressed={active === i} onClick={() => setActive(i)}>
        {input.name?.trim() || 'Сценарий ' + (i + 1)}</button>)}
      <button disabled={inputs.length >= 4} onClick={duplicate}>Копировать сценарий</button>
      {inputs.length > 1 && <button onClick={remove}>Убрать из сравнения</button>}
    </div>
    <p className="muted">Скопируйте сценарий и измените условия. Можно сравнить до четырёх вариантов одного типа облигаций.</p>
    <RuleLibrary key={account || 'none'} account={account} values={values} index={active} change={replace}
      request={request} onFailure={onFailure}/>
    <form className="market-form" onSubmit={e => { e.preventDefault(); start(0); }}>
      <label>Тип облигаций<select value={corp ? 'corporate' : 'ofz'}
        onChange={e => update('corporate', e.target.value === 'corporate' ? blankLimits : undefined)}>
        <option value="ofz">ОФЗ-ПД</option><option value="corporate">Корпоративные</option></select></label>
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
      {corp && <>
        <label>Агентство<select required value={corp.agency} onChange={e => changeLimit('agency', e.target.value)}>
          <option value="">Выберите агентство</option>
          {Object.entries(agencies).map(([v, n]) => <option key={v} value={v}>{n}</option>)}</select></label>
        <label>Рейтинг выпуска от<select required disabled={!corp.agency} value={corp.grade}
          onChange={e => changeLimit('grade', e.target.value)}>
          <option value="">Выберите порог</option>
          {corp.agency && grades.map(g => <option key={g} value={g}>{gradeLabel(corp.agency, g)}</option>)}</select></label>
        <label>Оборот за день от, ₽<input inputMode="decimal" required value={corp.turnover}
          onChange={e => changeLimit('turnover', e.target.value)} /></label>
        <label>Лотов с каждой стороны от<input inputMode="numeric" required value={corp.depth}
          onChange={e => changeLimit('depth', e.target.value)} /></label>
        <label>Спред до, %<input inputMode="decimal" required value={corp.spread}
          onChange={e => changeLimit('spread', e.target.value)} /></label>
        <label>Лимит на эмитента, ₽<input inputMode="decimal" required value={corp.cap}
          onChange={e => changeLimit('cap', e.target.value)} /></label>
        <label>Исключить эмитентов по ИНН<input placeholder="Необязательно, через запятую"
          value={corp.exclude || ''} onChange={e => changeLimit('exclude', e.target.value)} /></label>
      </>}
      {corp && <IssuerGroups key={active} request={request} onFailure={onFailure} groups={corp.groups || []}
        change={groups => update('corporate', { ...corp, groups })}/>}
      <button className="compare" type="submit" disabled={pending}>
        {inputs.length === 1 ? 'Сравнить выпуски' : 'Сравнить сценарии (' + inputs.length + ')'}</button>
    </form>
    {corp && <p className="muted">Рейтинг выпуска по ISIN из <a href="https://ratings.cbr.ru/" target="_blank" rel="noreferrer">базы ЦБ</a> за последние 365 дней.
      Оборот MOEX может запаздывать. Спред считается от середины лучших цен БКС, объём проверяется на этих ценах.
      Лимит по ИНН включает оценку облигаций TQCB с НКД и расходы на покупку. Групповой лимит учитывает только указанные вами ИНН.</p>}
    <p className="muted">По три выпуска {corp ? 'по убыванию оборота до проверки рейтинга и стакана' : 'в порядке погашения'}.
      Цель задаёт сортировку внутри группы. Каждый вариант рассчитывается отдельно.</p>
    {status && <p role="status">{status}</p>}
    {pending && <button onClick={cancel}>Остановить сравнение</button>}
    {result && <>
      {corp && Object.keys(result.skipped).length > 0 && <details>
        <summary>Исключены до проверки рейтингов</summary>
        {Object.entries(result.skipped).map(([k, n]) => <p key={k}>{reasonLabel(k)} · {n}</p>)}
      </details>}
      <p className="muted">{result.available ? 'Выпуски ' + (result.offset + 1) + '–' + (result.offset + result.count) +
        ' из ' + result.available : 'В этом диапазоне нет новых выпусков для сравнения'} · {clock(result.as_of)} МСК ·
        комиссия {formatted(result.fee_pct)}% {result.fee_source === 'manual' ? 'вручную' : 'по тарифу БКС'}</p>
      {!unavailable && comparison && inputs.length > 1 && (!result.expires_at || seconds > 0) && <>
        <p className="selection-order">Общая выборка · {result.expires_at ? 'цены ещё ' + seconds + ' с' : 'без доступных цен'}</p>
        <ScenarioTable result={comparison} select={setActive} active={active}/>
        <p><b>Подробно · {result.name}</b></p>
      </>}
      {unavailable ? <p className="payment-warning">Для сравнения нужны полные данные счёта и свежие цены. Обновите расчёт.</p> :
        result.expires_at && seconds === 0 ? <p className="payment-warning">{reasonLabel('expired')}</p> :
        result.matches.length > 0 ? <>
        <p className="selection-order">{values.goal === 'yield' ? 'Сначала выше доходность' : 'Сначала ближе погашение'} · цены ещё {seconds} с</p>
        {result.matches.map(item => <Option key={item.secid} item={item}/>)}
        <p className="muted">Доходность к погашению по датам выплат (XIRR), с НКД и комиссией, до налогов.
          Выплаты и цены могут измениться. Расчёт не гарантирует исполнение.</p>
      </> : <p>В этой группе нет подходящих выпусков по проверенным данным.</p>}
      <p className="reserve">Сохранить в резерве <b>{fixedAmount(result.reserve)}</b> · без покупки</p>
      {result.rejected.length > 0 && (!result.expires_at || seconds > 0) && <details open><summary>Причины исключения · {result.rejected.length}</summary>
        {result.rejected.map(r => <article key={r.secid}><p><b>{r.name}</b> · {r.secid} · {reasonLabel(r.reason)}</p>
          {r.corporate && <CreditInfo data={r.corporate}/>}</article>)}</details>}
      <div className="selection-nav">
        {page > 0 && <button onClick={() => start(page - 1)}>Предыдущая группа</button>}
        {result.available > 0 && <button onClick={() => start(page)}>Обновить цены</button>}
        {result.offset + result.count < result.available && <button onClick={() => start(page + 1)}>Следующая группа</button>}
      </div>
    </>}
  </section>;
}

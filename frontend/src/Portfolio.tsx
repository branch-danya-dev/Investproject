import { useCallback, useEffect, useState, useRef } from 'react';
import { amount, operationAmount, statusLabel } from './portfolioFormat';
import { PortfolioPayments, type AccountPayments } from './Payments';
import { PortfolioPerformance, type Performance } from './Performance';
import { BondEvents } from './BondEvents';
import { BondSelection } from './BondSelection';
import { ReinvestmentPlan } from './ReinvestmentPlan';
import { VirtualPortfolios } from './VirtualPortfolios';
import type { BcsCalendar, CalendarData } from './eventFormat';

import { current, tabs, type Page } from './desk';
import { Icon } from './Icons';
import { Assets, Decision, Home, Status, money } from './Overview';
import { Forecast } from './Forecast';
type Shell = { brand: React.ReactNode; diagnostics: React.ReactNode; healthy: boolean };
type Amount = string | null;
type Position = { isin: Amount; nominal: Amount; yield_pct: Amount; issuer_id: Amount; issuer: Amount; ticker: string; board: string; name: string | null; settlement: string; exchange: string;
  quantity: Amount; locked_buy: Amount; locked_sell: Amount;
  currency: string | null; clean_value: Amount; accrued: Amount; acquisition_price: Amount;
  profit: Amount; share: Amount; quote_fresh: boolean; quote_time: string | null; cost_source: 'fifo' | 'statement' | null };
type Cash = { currency: string; settlement: string; exchange: string; amount: Amount; locked: Amount };
type Dataset = { result: string; complete: boolean; error: string | null; last_success: string | null;
  coverage_start: string | null; coverage_end: string | null };
type FeeProfile = { plan: 'investor' | null; revision: string; confirmed_at: string | null };
export type PortfolioData = { free: Amount; locked: Amount; current_until: Amount;
  market: { ticker: string; active: boolean; until: string } | null; positions: Position[]; cash: Cash[]; datasets: Record<string, Dataset>; fee_profile: FeeProfile | null;
  sync_state: string; last_sync: string | null; total: Amount; cash_total: Amount; bonds_total: Amount;
  currency: string | null; cash_currency: string | null; bonds_currency: string | null;
  coupons: Record<string, string> | null; profit: Amount; payments: AccountPayments; performance: Performance;
  corporate_events: CalendarData | null; bcs_calendar: BcsCalendar | null };
type History = { items: Record<string, string | null>[]; count: number };
type Kind = 'operations' | 'trades';
const names: Record<string, string> = { positions: 'Позиции', cash: 'Деньги', trades: 'Сделки', operations: 'Операции', other_assets: 'Прочие активы' };
const operationNames: Record<string, string> = { PayIn: 'Пополнение', PayOut: 'Вывод', Commission: 'Комиссия',
  Dividend: 'Дивиденд', Coupon: 'Купон', CouponPayment: 'Купон', Amortization: 'Амортизация', Redemption: 'Погашение' };
const date = (v: string | null) => v ? new Date(v).toLocaleString('ru-RU', { timeZone: 'Europe/Moscow' }) + ' МСК' : 'Нет данных';
class SignedOut extends Error {}

async function request(path: string, method = 'GET', body?: object, signal?: AbortSignal) {
  const res = await fetch('/api/portfolio' + path, { method, cache: 'no-store', mode: 'same-origin', signal,
    headers: { 'X-Portfolio-Request': '1', ...(body && { 'Content-Type': 'application/json' }) },
    body: body ? JSON.stringify(body) : undefined });
  if (res.status === 401 && path !== '/login') throw new SignedOut('Сеанс завершён. Войдите снова.');
  if (res.status === 403 && path.startsWith('/trade/')) return { error: 'approval_expired' };
  if (res.status === 409 && path === '/fee-plan') throw new Error('Данные счёта изменились. Дождитесь обновления портфеля и проверьте тариф ещё раз.');
  if (!res.ok) throw new Error(res.status === 401 ? 'Неверный локальный пароль.' :
    res.status === 429 ? 'Слишком много попыток. Повторите позже.' :
    res.status === 503 && path === '/login' ? 'Сначала задайте локальный пароль в терминале.' : 'Запрос не выполнен');
  return res.json();
}

export function Portfolio(props: Shell) {
  const [hidden, setHidden] = useState(false);
  if (hidden) return <section className="panel portfolio-panel" aria-labelledby="portfolio-heading">
    <div className="panel-heading">
      <h2 id="portfolio-heading">Портфель</h2>
      <button onClick={() => setHidden(false)}>Показать портфель</button>
    </div>
  </section>;
  return <PortfolioPanel {...props} onHide={() => setHidden(true)} />;
}

function PortfolioPanel({ onHide, brand, diagnostics, healthy }: Shell & { onHide: () => void }) {
  const [page, setPage] = useState<Page>('home');
  const [hold, setHold] = useState(false);
  const criteria = useRef<HTMLDetailsElement>(null);
  const checks = useRef<HTMLDetailsElement>(null);
  function openSection(ref: React.RefObject<HTMLDetailsElement | null>) {
    if (!ref.current) return;
    ref.current.open = true;
    ref.current.scrollIntoView({ block: 'start' });
    ref.current.querySelector('summary')?.focus({ preventScroll: true });
  }
  const [now, tick] = useState(Date.now);
  const [offline, setOffline] = useState(false);
  const latest = useRef(0);
  const go = (target: Page) => { setPage(target); window.scrollTo(0,0); };
  useEffect(() => {
    const timer = window.setInterval(() => tick(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const [signedIn, setSignedIn] = useState<boolean | null>(null);
  const [local, setLocal] = useState(false);
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [data, setData] = useState<PortfolioData | null>(null);
  const [error, setError] = useState('');
  const [kind, setKind] = useState<Kind>('operations');
  const [offset, setOffset] = useState(0);
  const [history, setHistory] = useState<History | null>(null);
  const [busy, setBusy] = useState(false);
  const clearPrivateData = useCallback(() => {
    latest.current++; setPage('home'); setHold(false); setSignedIn(false); setData(null); setHistory(null); setOffset(0); setKind('operations');
    window.dispatchEvent(new Event('portfolio-fee-changed'));
  }, []);
  const failed = useCallback((e: unknown) => {
    if (e instanceof SignedOut) clearPrivateData();
    setError(e instanceof Error ? e.message : 'Запрос не выполнен');
  }, [clearPrivateData]);
  const load = useCallback(async () => {
    const attempt = ++latest.current;
    try {
      const result = await request('');
      if (latest.current === attempt) { setData(result); setOffline(false); tick(Date.now()); }
    } catch (e) {
      if (latest.current === attempt) { setOffline(true); if (e instanceof SignedOut) failed(e); }
    }
  }, [failed]);
  useEffect(() => {
    let active = true;
    request('/session').then(v => {
      if (active) { setLocal(v.access === 'local'); setSignedIn(v.authenticated); }
    }).catch(() => { if (active) setError('Нет связи с приложением. Обновите страницу.'); });
    return () => { active = false; };
  }, []);
  useEffect(() => {
    if (!signedIn) return;
    void load();
    const timer = window.setInterval(() => { void load(); }, 15000);
    return () => window.clearInterval(timer);
  }, [signedIn, load]);
  useEffect(() => {
    if (!signedIn || page !== 'assets') return;
    setHistory(null);
    let active = true;
    request(`/history?kind=${kind}&offset=${offset}&limit=25`).then(v => { if (active) setHistory(v); })
      .catch(e => { if (active) failed(e); });
    return () => { active = false; };
  }, [signedIn, page, kind, offset, data?.last_sync, failed]);
  async function login(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setError('');
    try { await request('/login', 'POST', { password }); setSignedIn(true); }
    catch (e) { setError((e as Error).message); }
    finally { setPassword(''); setShowPassword(false); setBusy(false); }
  }
  async function hide() {
    setBusy(true);
    try {
      await request('/trade/lock', 'POST');
      onHide();
    } catch (e) {
      failed(e);
      setError('Не удалось закрыть доступ к подтверждениям. Повторите попытку.');
    } finally { setBusy(false); }
  }
  async function logout() {
    try {
      await request('/logout', 'POST');
      clearPrivateData(); setError('');
    } catch (e) { failed(e); }
  }
  async function savePlan(profile: FeeProfile) {
    setBusy(true); setError('');
    try {
      await request('/fee-plan', 'POST', { revision: profile.revision, plan: profile.plan ? null : 'investor' });
      window.dispatchEvent(new Event('portfolio-fee-changed'));
      await load();
    } catch (e) { failed(e); }
    finally { setBusy(false); }
  }
  async function sync() {
    setBusy(true); setError('');
    try {
      const result = await request('/sync', 'POST');
      if (!result.queued) setError('Обновление уже выполняется или подключение отключено.');
      await load();
    } catch (e) { failed(e); }
    finally { setBusy(false); }
  }
  if (!signedIn || !data) return <div className="login">
    {brand}<section className="panel"><h1>Личный кабинет</h1>
    {error && <p className="market-error" role="alert">{error}</p>}
    {signedIn === null ? !error && <p>Проверка входа…</p> : !signedIn && local ?
      <p>Не удалось открыть портфель. Обновите страницу.</p> : !signedIn ?
      <><form className="market-form" onSubmit={login}>
        <label>Локальный пароль<input type={showPassword ? 'text' : 'password'} autoComplete="current-password" value={password}
          maxLength={256} required onChange={e => setPassword(e.target.value)} /></label>
        <button type="button" onClick={() => setShowPassword(v => !v)}>
          {showPassword ? 'Скрыть пароль' : 'Показать пароль'}
        </button>
        <button disabled={busy}>Войти</button>
      </form>
      <details><summary>Первый вход</summary>
        <p>Откройте терминал в папке проекта и задайте отдельный пароль длиной от 12 символов. Пароль БКС и токен здесь не нужны.</p>
        <code>docker compose exec backend python -m app.portfolio.auth_cli</code>
      </details></> : <p>{offline ? 'Связь прервана.' : 'Загружаем портфель…'}</p>}
      {(offline || error) && <button onClick={() => window.location.reload()}>Повторить вход</button>}
    </section>
    <details><summary>Диагностика подключения</summary>{diagnostics}</details>
  </div>;
  const account = data.fee_profile?.revision ?? null;
  const syncKey = [data.last_sync, data.sync_state, account].join('/');
  const fresh = current(data.current_until, now) && !offline;
  const complete = ['operations','trades','positions','other_assets','cash'].every(k =>
    data.datasets[k]?.complete && data.datasets[k].result === 'success');
  const eligible = healthy && fresh && complete && data.performance.result != null && !!account && data.total != null && data.currency === 'RUB' &&
    data.free != null && data.positions.every(p => p.quote_fresh);
  const warning = offline ? 'Связь прервана. Показаны последние загруженные данные.' :
    data.sync_state === 'disabled' ? 'Подключение БКС не настроено.' :
    data.sync_state !== 'idle' ? 'Идёт синхронизация с БКС…' :
    !fresh ? 'Данные счёта устарели или неполны. Обновите портфель.' :
    !complete ? 'История операций или сделок неполная.' :
    data.total == null ? 'Для полной оценки не хватает свежих цен или сопоставимых остатков.' :
    !healthy ? 'Проверьте подключение к сервисам.' : '';
  return <div className="portfolio-panel">
    <header className="mast">{brand}
      <nav aria-label="Разделы">{(Object.keys(tabs) as (keyof typeof tabs)[]).map(k =>
        <button key={k} aria-current={page === k ? 'page' : undefined} onClick={() => go(k)}><Icon name={k}/>{tabs[k]}</button>)}</nav>
      <div className="row"><button title="Настройки и диагностика" aria-label="Настройки и диагностика"
        aria-current={page === 'settings' ? 'page' : undefined} onClick={() => go('settings')}><Icon name="settings"/></button>
        <button title={local ? 'Скрыть портфель' : 'Выйти'} aria-label={local ? 'Скрыть портфель' : 'Выйти'}
          disabled={busy} onClick={() => void (local ? hide() : logout())}><Icon name={local ? 'hide' : 'lock'}/></button></div>
    </header>
    <div className="page-title">
      <h1>{page === 'settings' ? 'Настройки и диагностика' : tabs[page]}</h1>
      <Status data={data} now={now}/>
      <button className="refresh" disabled={busy || data.sync_state !== 'idle'} title="Обновить портфель"
        aria-label="Обновить портфель" onClick={() => void sync()}><Icon name="sync"/><span>Обновить</span></button>
    </div>
    {error && <p className="market-error" role="alert">{error}</p>}
    {warning && <div className="notice split" role="status">{warning}
      {page !== 'settings' && <button className="link" onClick={() => go('settings')}>Подробнее</button>}</div>}
    <ReinvestmentPlan request={request} onFailure={failed} account={account} sync={syncKey} eligible={eligible} hold={hold}>
      {(advice,panel,journals) => <>
        {page === 'home' && <Home data={data} advice={advice} go={go}/>}
        {page === 'assets' && <>
          <Assets data={data} go={go}/>
          <section className="panel block">
            <div className="metrics"><div>Деньги<b>{money(data.cash_total,data.cash_currency)}</b></div>
              <div>Полученные купоны<b>{data.coupons ? Object.entries(data.coupons).map(([c,v]) => money(v,c)).join(' · ') : 'Недоступно'}</b></div>
              <div>Результат без НКД и комиссий<b>{money(data.profit,data.currency)}</b></div>
            </div>
            <details><summary>Остатки и блокировки</summary>
            <h3>Денежные остатки</h3>
            <div className="table-scroll"><table><thead><tr><th>Валюта</th><th>Режим</th><th>Остаток</th><th>Заблокировано</th></tr></thead>
              <tbody>{data.cash.map((r, i) => <tr key={i}><td>{r.currency}</td><td>{r.exchange} / {r.settlement}</td>
                <td>{money(r.amount, r.currency)}</td><td>{money(r.locked, r.currency)}</td></tr>)}</tbody></table></div>
            </details>
            <details><summary>Финансовый результат и себестоимость</summary>
              <PortfolioPerformance data={data.performance} total={data.total} cash={data.cash_total}/>
            </details>
            <details><summary>Оферты, погашения и напоминания</summary>
              <BondEvents data={data.corporate_events} portfolio bcs={data.bcs_calendar}/>
            </details>
            <details><summary>График и фактические выплаты БКС · {data.payments.credited.length}</summary>
              <PortfolioPayments data={data.payments}/>
            </details>
          </section>
          <section className="panel block">
            <h2>История счёта</h2>
            <div className="panel-heading"><div><button aria-pressed={kind === 'operations'} onClick={() => { if (kind !== 'operations') { setKind('operations'); setOffset(0); setHistory(null); } }}>Операции</button>{' '}
              <button aria-pressed={kind === 'trades'} onClick={() => { if (kind !== 'trades') { setKind('trades'); setOffset(0); setHistory(null); } }}>Сделки</button></div>
              <span className="muted">{kind === 'operations' ? 'Операции' : 'Сделки'}</span></div>
            <p className="muted">{kind === 'trades' ? 'Каждое исполнение показано отдельно. В БКС несколько сделок могут входить в одну заявку.' :
              'Суммы в обработке ещё не подтверждены. Остатки поступают из лимитов БКС.'}</p>
            {!history ? <p>Загружаем историю…</p> : !history.count ? <p>В этом разделе пока нет записей.</p> : <div className="table-scroll"><table><thead><tr><th>Дата</th><th>Тип</th><th>Инструмент</th>
              {kind === 'trades' ? <><th>Количество</th><th>Цена</th><th>Объём с НКД</th><th>В том числе НКД</th></> : <><th>Сумма</th><th>Статус</th></>}</tr></thead>
              <tbody>{history?.items.map((r, i) => <tr key={i}><td>{date(r.date)}</td><td>{r.kind ? operationNames[r.kind] ?? r.kind : r.side === '1' ? 'Покупка' : r.side === '2' ? 'Продажа' : r.side}</td>
                <td>{r.ticker ?? '—'}{r.board && <small>{r.board}</small>}</td>{kind === 'trades' ?
                  <><td>{amount(r.quantity)}</td><td>{amount(r.price, r.price_currency)}</td><td>{money(r.volume, r.settlement_currency)}</td>
                    <td>{money(r.accrued, r.settlement_currency)}</td></> :
                  <><td>{operationAmount(r, money)}</td><td>{statusLabel(r.status)}</td></>}</tr>)}</tbody></table></div>}
            <div className="panel-heading"><button disabled={offset === 0} onClick={() => setOffset(n => Math.max(0, n - 25))}>Назад</button>
              <span className="muted">{history?.count ?? '—'} записей</span>
              <button disabled={!history || offset + 25 >= history.count} onClick={() => setOffset(n => n + 25)}>Далее</button></div>
          </section>
        </>}
        {page === 'forecast' && <Forecast key={account ?? ''} sync={[syncKey,data.total,...data.positions.map(r => r.quote_time)].join('/')} investor={data.fee_profile?.plan === 'investor'}
          request={request} now={now} failed={failed}/>}
        <div hidden={page !== 'ideas'}>
          <div className="overview">
            <section className="panel">
              <h2>Бюджет покупки</h2>
              <div className="metrics"><div>Свободно<b>{money(data.free,data.cash_currency)}</b></div>
                <div>Резерв<b>{advice.reserve != null ? money(advice.reserve) : 'Не задан'}</b></div>
                <div>Доступно для плана<b>{advice.available != null ? money(advice.available) : 'Нет расчёта'}</b></div></div>
              <p>{advice.rule ? 'Правило · ' + advice.rule : 'Сохраните правило подбора, затем выберите его в распределении бюджета.'}</p>
              <div className="actions">{!hold && <button className="primary" onClick={() => openSection(criteria)}>Подобрать облигации</button>}
              <button className="soft" onClick={() => setHold(!hold)}>{hold ? 'Вернуться к подбору' : 'Оставить деньги на счёте'}</button></div>
              {hold && <p>Предложения скрыты до возврата или перезагрузки. Существующие поручения не меняются.</p>}
            </section>
            <Decision advice={advice}/>
          </div>
          <div hidden={hold}>
            <details className="panel block steps" ref={criteria}><summary>Подбор и правила <small>Рейтинги, ликвидность и лимиты</small></summary>
              <BondSelection request={request} onFailure={failed} investor={data.fee_profile?.plan === 'investor'}
                account={account} revision={syncKey} eligible={eligible}/>
            </details>
            <section className="panel block">{panel}</section>
          </div>
          <button className="link journal-link" onClick={() => { go('settings'); requestAnimationFrame(() => openSection(checks)); }}>Журналы, симуляция и ручная проверка <Icon name="next"/></button>
        </div>
        <div hidden={page !== 'settings'}>
          <section className="panel block"><h2>Локальный доступ</h2>
            <p>{local ? 'Без пароля на этом компьютере' : 'Вход по локальному паролю'}. Подтверждение поручений требует отдельной авторизации.</p>
            <details className="fee-settings">
              <summary>Комиссия за покупку · {data.fee_profile?.plan === 'investor' ? 'БКС «Инвестор», 0%' :
                data.fee_profile ? 'тариф не подтверждён' : 'счёт не проверен'}</summary>
              <p>Настройка действует в расчётах приложения. Условия обслуживания у брокера не меняются.</p>
              {data.fee_profile ? <>
                {data.fee_profile.plan ?
                  <p>Подтверждено в приложении {date(data.fee_profile.confirmed_at)}. Если вы сменили тариф в БКС, сбросьте настройку.</p> :
                  <p>Сверьте название в БКС в разделе «Профиль → Счета и тарифы». Для тарифа «Инвестор» применяется 0% за покупку рублёвых облигаций на бирже. Для других тарифов укажите ставку в калькуляторе.</p>}
                <button disabled={busy} onClick={() => { if (data.fee_profile) void savePlan(data.fee_profile); }}>
                  {data.fee_profile.plan ? 'Сбросить настройку' : 'Подтверждаю тариф «Инвестор»'}
                </button>
              </> : <p>Дождитесь синхронизации или обновите портфель. Для привязки тарифа нужен один распознанный счёт.</p>}
            </details>
          </section>
          <details ref={checks} className="panel block"><summary>Проверки, ручные поручения и симуляция</summary>
            {account ? journals : <p>Дождитесь подтверждения счёта.</p>}
          </details>
          <details className="panel block"><summary>Виртуальные портфели и сравнение стратегий</summary>
            {account ? <VirtualPortfolios key={account} request={request} account={account} onFailure={failed}/> : <p>Счёт не подтверждён.</p>}
          </details>
          <section className="panel block">
            <h3>Состояние данных</h3>
            {Object.entries(data.datasets).map(([key, v]) => <p className="muted" key={key}>
              {names[key] ?? key} · {statusLabel(v.result)} · {date(v.last_success)} {v.error && `· ${v.error}`}
              {v.coverage_start && ` · Загруженный период ${date(v.coverage_start)} — ${date(v.coverage_end)}`}
            </p>)}
          </section>
          {diagnostics}
        </div>
      </>}
    </ReinvestmentPlan>
  </div>;
}

import { useCallback, useEffect, useState } from 'react';
import { amount, operationAmount, statusLabel } from './portfolioFormat';
import { PortfolioPayments, type AccountPayments } from './Payments';
import { PortfolioPerformance, type Performance } from './Performance';
import { BondEvents } from './BondEvents';
import { BondSelection } from './BondSelection';
import { ReinvestmentPlan } from './ReinvestmentPlan';
import { VirtualPortfolios } from './VirtualPortfolios';
import type { BcsCalendar, CalendarData } from './eventFormat';

type Amount = string | null;
type Position = { ticker: string; board: string; name: string | null; settlement: string; exchange: string;
  quantity: Amount; locked_buy: Amount; locked_sell: Amount;
  currency: string | null; clean_value: Amount; accrued: Amount; acquisition_price: Amount;
  profit: Amount; share: Amount; quote_fresh: boolean; quote_time: string | null; cost_source: 'fifo' | 'statement' | null };
type Cash = { currency: string; settlement: string; exchange: string; amount: Amount; locked: Amount };
type Dataset = { result: string; complete: boolean; error: string | null; last_success: string | null;
  coverage_start: string | null; coverage_end: string | null };
type FeeProfile = { plan: 'investor' | null; revision: string; confirmed_at: string | null };
type PortfolioData = { positions: Position[]; cash: Cash[]; datasets: Record<string, Dataset>; fee_profile: FeeProfile | null;
  sync_state: string; last_sync: string | null; total: Amount; cash_total: Amount; bonds_total: Amount;
  currency: string | null; cash_currency: string | null; bonds_currency: string | null;
  coupons: Record<string, string> | null; profit: Amount; payments: AccountPayments; performance: Performance;
  corporate_events: CalendarData | null; bcs_calendar: BcsCalendar | null };
type History = { items: Record<string, string | null>[]; count: number };
type Kind = 'operations' | 'trades';
const names: Record<string, string> = { positions: 'Позиции', cash: 'Деньги', trades: 'Сделки', operations: 'Операции', other_assets: 'Прочие активы' };
const operationNames: Record<string, string> = { PayIn: 'Пополнение', PayOut: 'Вывод', Commission: 'Комиссия',
  Dividend: 'Дивиденд', Coupon: 'Купон', CouponPayment: 'Купон', Amortization: 'Амортизация', Redemption: 'Погашение' };
const date = (v: string | null) => v ? new Date(v).toLocaleString('ru-RU') : 'Нет данных';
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

export function Portfolio() {
  const [hidden, setHidden] = useState(false);
  if (hidden) return <section className="panel portfolio-panel" aria-labelledby="portfolio-heading">
    <div className="panel-heading">
      <h2 id="portfolio-heading">Портфель</h2>
      <button onClick={() => setHidden(false)}>Показать портфель</button>
    </div>
  </section>;
  return <PortfolioPanel onHide={() => setHidden(true)} />;
}

function PortfolioPanel({ onHide }: { onHide: () => void }) {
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
    setSignedIn(false); setData(null); setHistory(null); setOffset(0); setKind('operations');
    window.dispatchEvent(new Event('portfolio-fee-changed'));
  }, []);
  const failed = useCallback((e: unknown) => {
    if (e instanceof SignedOut) clearPrivateData();
    setError(e instanceof Error ? e.message : 'Запрос не выполнен');
  }, [clearPrivateData]);
  const load = useCallback(async () => {
    try { setData(await request('')); }
    catch (e) { failed(e); }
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
    if (!signedIn) return;
    let active = true;
    request(`/history?kind=${kind}&offset=${offset}&limit=25`).then(v => { if (active) setHistory(v); })
      .catch(e => { if (active) failed(e); });
    return () => { active = false; };
  }, [signedIn, kind, offset, data?.last_sync, failed]);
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
  return <section className="panel portfolio-panel" aria-labelledby="portfolio-heading">
    <div className="panel-heading"><div><span className="eyebrow">{local ? 'БЕЗ ПАРОЛЯ НА ЭТОМ ПК' : 'ЛИЧНЫЕ ДАННЫЕ'}</span>
      <h2 id="portfolio-heading">Портфель</h2></div>
      {signedIn && (local ? <button disabled={busy} onClick={() => void hide()}>Скрыть портфель</button> :
        <button onClick={() => void logout()}>Выйти</button>)}</div>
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
      </details></> : data && <>
      <div className="panel-heading"><p>Последняя синхронизация {date(data.last_sync)}</p>
        <button disabled={busy || data.sync_state !== 'idle'} onClick={() => void sync()}>Обновить портфель</button></div>
      {data.sync_state === 'disabled' && <p>Подключение БКС не настроено.</p>}
      {data.sync_state !== 'idle' && data.sync_state !== 'disabled' && <p>Синхронизация выполняется…</p>}
      <dl>
        <div><dt>Общая стоимость</dt><dd>{amount(data.total, data.currency)}</dd></div>
        <div><dt>Денежный остаток</dt><dd>{amount(data.cash_total, data.cash_currency)}</dd></div>
        <div><dt>Стоимость облигаций с НКД</dt><dd>{amount(data.bonds_total, data.bonds_currency)}</dd></div>
        <div><dt>Полученные купоны</dt><dd>{data.coupons ? Object.entries(data.coupons).map(([c, v]) => amount(v, c)).join(' · ') : 'Недоступно'}</dd></div>
        <div><dt>Нереализованный результат без НКД и комиссий</dt><dd>{amount(data.profit, data.currency)}</dd></div>
      </dl>
      <ReinvestmentPlan request={request} onFailure={failed} account={data.fee_profile?.revision ?? null}
        sync={[data.last_sync, data.sync_state].join('/')} />
      {data.fee_profile && <VirtualPortfolios key={data.fee_profile.revision} request={request} account={data.fee_profile.revision} onFailure={failed}/>}
      <BondSelection request={request} onFailure={failed} investor={data.fee_profile?.plan === 'investor'}
        account={data.fee_profile?.revision ?? null}
        revision={[data.last_sync, data.sync_state, data.fee_profile?.revision].join('/')} />
      {data.performance && <PortfolioPerformance data={data.performance} total={data.total} cash={data.cash_total} />}
      <BondEvents data={data.corporate_events} portfolio bcs={data.bcs_calendar} />
      <details className="fee-settings">
        <summary>Комиссия за покупку · {data.fee_profile?.plan === 'investor' ? 'БКС «Инвестор», 0%' :
          data.fee_profile ? 'тариф не подтверждён' : 'счёт не проверен'}</summary>
        <p>Настройка действует только в калькуляторе. Условия обслуживания у брокера не меняются.</p>
        {data.fee_profile ? <>
          {data.fee_profile.plan ?
            <p>Подтверждено в приложении {date(data.fee_profile.confirmed_at)}. Если вы сменили тариф в БКС, сбросьте настройку.</p> :
            <p>Сверьте название в БКС в разделе «Профиль → Счета и тарифы». Для тарифа «Инвестор» применяется 0% за покупку рублёвых облигаций на бирже. Для других тарифов укажите ставку в калькуляторе.</p>}
          <button disabled={busy} onClick={() => { if (data.fee_profile) void savePlan(data.fee_profile); }}>
            {data.fee_profile.plan ? 'Сбросить настройку' : 'Подтверждаю тариф «Инвестор»'}
          </button>
        </> : <p>Дождитесь синхронизации или обновите портфель. Для привязки тарифа нужен один распознанный счёт.</p>}
      </details>
      <h3>Денежные остатки</h3>
      <div className="table-scroll"><table><thead><tr><th>Валюта</th><th>Режим</th><th>Остаток</th><th>Заблокировано</th></tr></thead>
        <tbody>{data.cash.map((r, i) => <tr key={i}><td>{r.currency}</td><td>{r.exchange} / {r.settlement}</td>
          <td>{amount(r.amount)}</td><td>{amount(r.locked)}</td></tr>)}</tbody></table></div>
      <h3>Инструменты</h3>
      {data.positions.length === 0 ?
        <p>{data.datasets.positions?.result === 'success' ? 'Открытых позиций в инструментах нет.' : 'Нет подтверждённых данных о позициях.'}</p> :
      <div className="table-scroll"><table><thead><tr><th>Инструмент</th><th>Режим</th><th>Количество</th>
        <th>Стоимость</th><th>НКД</th><th>Себестоимость за шт.</th><th>Результат без НКД и комиссий</th><th>Доля, %</th></tr></thead>
        <tbody>{data.positions.map((r, i) => <tr key={i}><td>{r.ticker}<small>{r.name ?? 'Нет в реестре'}</small></td>
          <td>{r.board} / {r.settlement}</td><td>{amount(r.quantity)}
            <small>Блокировка на покупку · {amount(r.locked_buy)}</small>
            <small>Блокировка на продажу · {amount(r.locked_sell)}</small>
          </td><td>{amount(r.clean_value, r.currency)}
          <small>{r.quote_time ? date(r.quote_time) : 'Нет времени котировки'}</small>
          {!r.quote_fresh && <small>Котировка не подтверждена</small>}</td><td>{amount(r.accrued, r.currency)}</td>
          <td>{amount(r.acquisition_price, r.currency)}
            {r.cost_source && <small>{r.cost_source === 'fifo' ? 'По сделкам · FIFO' : 'Из отчёта'}</small>}
          </td><td>{amount(r.profit, r.currency)}</td><td>{amount(r.share)}</td></tr>)}</tbody></table></div>}
      {data.payments && <PortfolioPayments data={data.payments} />}
      <h3>Состояние данных</h3>
      {Object.entries(data.datasets).map(([key, v]) => <p className="muted" key={key}>
        {names[key] ?? key} · {statusLabel(v.result)} · {date(v.last_success)} {v.error && `· ${v.error}`}
        {v.coverage_start && ` · Загруженный период ${date(v.coverage_start)} — ${date(v.coverage_end)}`}
      </p>)}
      <h3>История</h3>
      <div className="panel-heading"><div><button aria-pressed={kind === 'operations'} onClick={() => { if (kind !== 'operations') { setKind('operations'); setOffset(0); setHistory(null); } }}>Операции</button>{' '}
        <button aria-pressed={kind === 'trades'} onClick={() => { if (kind !== 'trades') { setKind('trades'); setOffset(0); setHistory(null); } }}>Сделки</button></div>
        <span className="muted">{kind === 'operations' ? 'Операции' : 'Сделки'}</span></div>
      <p className="muted">{kind === 'trades' ? 'Каждое исполнение показано отдельно. В БКС несколько сделок могут входить в одну заявку.' :
        'Суммы в обработке ещё не подтверждены. Остатки поступают из лимитов БКС.'}</p>
      <div className="table-scroll"><table><thead><tr><th>Дата</th><th>Тип</th><th>Инструмент</th>
        {kind === 'trades' ? <><th>Количество</th><th>Цена</th><th>Объём с НКД</th><th>В том числе НКД</th></> : <><th>Сумма</th><th>Статус</th></>}</tr></thead>
        <tbody>{history?.items.map((r, i) => <tr key={i}><td>{date(r.date)}</td><td>{r.kind ? operationNames[r.kind] ?? r.kind : r.side === '1' ? 'Покупка' : r.side === '2' ? 'Продажа' : r.side}</td>
          <td>{r.ticker ?? '—'}{r.board && <small>{r.board}</small>}</td>{kind === 'trades' ?
            <><td>{amount(r.quantity)}</td><td>{amount(r.price, r.price_currency)}</td><td>{amount(r.volume, r.settlement_currency)}</td>
              <td>{amount(r.accrued, r.settlement_currency)}</td></> :
            <><td>{operationAmount(r)}</td><td>{statusLabel(r.status)}</td></>}</tr>)}</tbody></table></div>
      <div className="panel-heading"><button disabled={offset === 0} onClick={() => setOffset(n => Math.max(0, n - 25))}>Назад</button>
        <span className="muted">{history?.count ?? 0} записей</span>
        <button disabled={!history || offset + 25 >= history.count} onClick={() => setOffset(n => n + 25)}>Далее</button></div>
    </>}
  </section>;
}

import { useEffect, useRef, useState } from 'react';
import { amount, fixedAmount as rub } from './portfolioFormat';
import { accessActive, brokerConnection, brokerLabels, purchaseBody, tradeMessage,
  type Execution, type Review, type TradeAccess, type BrokerOrder } from './orderReviews';
import type { SelectionRequest } from './SelectionRules';
import { reasonLabel } from './selection';

const stamp = (value: string) => new Date(value).toLocaleString('ru-RU', { timeZone: 'Europe/Moscow' }) + ' МСК';
const stopped = 'manual-orders-stopped';

export function EmergencyStop() {
  const [message, setMessage] = useState('');
  async function stop() {
    window.dispatchEvent(new Event(stopped));
    setMessage('Запрашиваем остановку…');
    try {
      const response = await fetch('/api/portfolio/trade/stop', { method: 'POST', mode: 'same-origin',
        headers: { 'X-Portfolio-Request': '1' }, cache: 'no-store', signal: AbortSignal.timeout(8000) });
      const result = await response.json();
      if (!response.ok || !result.stopped) throw Error();
      setMessage('Остановка подтверждена в ' + stamp(new Date().toISOString()) +
        (result.outstanding ? '. Есть ранее переданные поручения. Проверьте статус и отмените остаток отдельно.' : '.'));
    } catch {
      setMessage('Остановка не подтверждена. Проверьте вход в приложение и активные заявки в БКС.');
    } finally { window.dispatchEvent(new Event(stopped)); }
  }
  return <aside className="emergency-stop">
    <button className="danger" onClick={() => void stop()}>Остановить новые заявки</button>
    <span role="alert">{message || 'Уже переданные заявки остаются активными. Если кабинет недоступен, проверьте и отмените остаток в БКС.'}</span>
  </aside>;
}

type Props = {
  account: string; access: TradeAccess | null; request: SelectionRequest; reviews: Review[];
  time: number; refresh: () => void; onFailure: (e: unknown) => void;
};

function Order({ order, cancel, busy }: { order: BrokerOrder; cancel?: () => void; busy: boolean }) {
  const [confirm, setConfirm] = useState(false);
  return <article>
    <div className="panel-heading"><b>{order.name} · {order.board}</b>
      <strong>{brokerLabels[order.state] || 'Статус неизвестен'}</strong></div>
    <p>{order.isin} · покупка {order.quantity} шт. до {amount(order.limit)}% · расчёт по лимиту {rub(order.total)}</p>
    <p>Исполнено {order.filled ?? '—'} из {order.quantity} шт.
      {order.average && ' · средняя цена ' + amount(order.average) + '%'}
      {order.checked_at && ' · сверено ' + stamp(order.checked_at)}</p>
    {order.reason && <p className="simulation-note">{tradeMessage(order.reason) || reasonLabel(order.reason)}</p>}
    {order.active && order.cancel_requested && <p>Ждём окончательного статуса. Повторный запрос отмены отключён.</p>}
    {cancel && <div className="selection-nav">
      {!confirm ? <button disabled={busy} onClick={() => setConfirm(true)}>Отменить остаток</button> : <>
        <p>Отменить всё, что ещё не исполнено по этой заявке в БКС? Совершённые сделки сохранятся.</p>
        <button className="danger" disabled={busy} onClick={() => {setConfirm(false); cancel();}}>Да, отменить остаток в БКС</button>
        <button onClick={() => setConfirm(false)}>Назад</button></>}
    </div>}
    <details><summary>История с {stamp(order.requested_at)}</summary>
      <p>Идентификатор {order.client_id}</p>
      {order.events.map((e, i) => <p key={i}>{stamp(e.at)} · {brokerLabels[e.state] || 'Уточняется'}
        {e.filled !== null && ' · исполнено ' + e.filled + ' шт.'}
        {e.reason && ' · ' + (tradeMessage(e.reason) || reasonLabel(e.reason))}</p>)}
    </details>
  </article>;
}

export function BrokerPanel({ account, access, request, reviews, time, refresh, onFailure }: Props) {
  const [state, setState] = useState<Execution | null>(null);
  const [prompt, setPrompt] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const submitting = useRef(false);
  const unlocked = accessActive(access, time);
  function reset() { setPrompt(''); setState(null); setReload(n => n + 1); }

  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    const hide = () => setPrompt('');
    async function poll() {
      let delay = 5000;
      try {
        const data = await request('/trade/orders', 'GET', undefined, controller.signal) as Execution;
        if (controller.signal.aborted) return;
        if (data.account_revision !== account) throw Error();
        setState(data);
        if (!data.configured && !data.busy) return;
        delay = data.busy ? 2500 : 6000;
      } catch {
        if (controller.signal.aborted) return;
        setState(null); setPrompt('');
      }
      timer = window.setTimeout(() => void poll(), delay);
    }
    void poll();
    window.addEventListener(stopped, reset);
    document.addEventListener('visibilitychange', hide);
    return () => {
      controller.abort(); window.clearTimeout(timer);
      window.removeEventListener(stopped, reset);
      document.removeEventListener('visibilitychange', hide);
    };
  }, [account, access?.generation, reload]);

  async function command(path: string, body: object) {
    if (submitting.current || !accessActive(access, Date.now())) return;
    submitting.current = true;
    setPrompt(''); setBusy(true); setNotice('');
    try {
      const response = await request('/trade/' + path, 'POST', body, AbortSignal.timeout(10000)) as
        { error?: string; recorded?: boolean };
      setNotice(response.error ? tradeMessage(response.error) || reasonLabel(response.error) :
        response.recorded ? (path === 'arm' ? 'Проверьте новую строку плана для отправки.' :
          'Команда записана. Проверьте итоговый статус в журнале.') : 'Проверьте журнал заявок.');
    } catch (e) {
      setNotice('Результат запроса неизвестен. Проверьте журнал и БКС. Не отправляйте заявку повторно.');
      onFailure(e);
    } finally {
      submitting.current = false; setBusy(false); reset(); refresh();
    }
  }

  if (!state) return <p role="status">{notice || 'Проверяем связь с журналом заявок. Отправка недоступна.'}</p>;
  const connection = brokerConnection(state);
  const base = { account_revision: account, generation: access?.generation };
  const enabled = state.configured && state.online && unlocked && !!state.epoch;
  const armKey = 'arm/' + state.epoch + '/' + access?.generation;
  function show(order: BrokerOrder) {
    return <Order key={order.client_id + '/' + access?.generation} order={order} busy={busy}
      cancel={enabled && order.can_cancel ? () => void command('cancel', { ...base,
        client_id: order.client_id, action: 'cancel_remainder' }) : undefined}/>;
  }
  const done = state.orders.filter(o => !o.active);
  return <section className="broker-panel" aria-label="Реальные заявки в БКС">
    <div className="panel-heading"><b>Торговый доступ БКС</b>
      <span role="status">{connection}</span></div>
    {!state.configured && <details>
      <summary>Как проверить или заменить токен в Windows</summary>
      <p>Откройте <code>scripts\manage-bcs-trade-token.cmd</code> в папке проекта.
        В этом окне можно сохранить токен после проверки счёта, повторно проверить его или удалить с ПК.</p>
      <p>Сохранение не включает торговлю. Вводите токен только в локальном окне Windows.</p>
    </details>}
    {state.configured && state.online && <p>{enabled && state.armed
      ? 'Ручная отправка разрешена' : 'Новые покупки остановлены'}</p>}
    {state.configured && !state.online && <p className="simulation-note">Нет подтверждения от торгового процесса. Проверяйте активные заявки в БКС.</p>}
    {state.online && !unlocked && <p>Для отправки или отмены откройте доступ отдельным паролем.</p>}
    {enabled && !state.busy && !state.armed && (state.boards.length === 0 ?
      <p>Отправка закрыта до проверки единиц цены. Контроль и отмена доступны.</p> :
      prompt === armKey ? <div className="trade-confirm">
        <p>Разрешить реальные покупки на этом счёте до конца текущего сеанса? Каждая потребует отдельного подтверждения.</p>
        <button className="danger" disabled={busy} onClick={() => void command('arm',
          {...base, epoch: state.epoch, action: 'enable_manual_buys'})}>Разрешить ручную отправку</button>
        <button onClick={() => setPrompt('')}>Назад</button>
      </div> : <button disabled={busy} onClick={() => setPrompt(armKey)}>Включить заявки в БКС</button>)}
    {enabled && state.armed && !state.busy && <>
      <p>Проверьте новую строку плана для {state.boards.join(', ')}. Можно отправить одну покупку за раз.</p>
      {reviews.map(row => {
        const body = purchaseBody(row, access, account, time, state);
        if (!body) return null;
        const id = [row.id, row.terms, body.generation, body.epoch].join('/');
        const item = row.item;
        return prompt === id ? <div className="trade-confirm" key={id}>
          <b>Реальная покупка в БКС · {item.name}</b>
          <p>{item.isin} · {item.board} · {item.lots} шт. · лимит {amount(item.ask_pct)}% номинала.
            Расчёт с НКД {rub(row.amount.accrued)} и комиссией {rub(row.amount.fee)} — {rub(item.total)}.</p>
          <p>Цена проверяется до {stamp(row.expires_at)}. Заявка действует до конца торговой сессии.
            Возможно частичное исполнение. За покупку спишутся реальные деньги.</p>
          <div className="selection-nav">
            <button disabled={busy} className="danger" onClick={() => {
              const current = purchaseBody(row, access, account, Date.now(), state);
              if (current) void command('orders', current); else reset();
            }}>Подтвердить и отправить в БКС · {rub(item.total)}</button>
            <button onClick={() => setPrompt('')}>Назад</button>
          </div>
        </div> : <button disabled={busy} key={id} onClick={() => setPrompt(id)}>К отправке в БКС · {item.name} · {item.lots} шт.</button>;
      })}
    </>}
    {state.busy && <p className="simulation-note">До окончательного статуса другая покупка заблокирована.</p>}
    {state.orders.filter(o => o.active).map(show)}
    {done.length > 0 && <>
      <p role="status">Последний результат · {done[0].name} · {brokerLabels[done[0].state]}
        {done[0].filled !== null && ' · исполнено ' + done[0].filled + ' из ' + done[0].quantity + ' шт.'}
        {done[0].reason && ' · ' + (tradeMessage(done[0].reason) || reasonLabel(done[0].reason))}</p>
      <details><summary>Завершённые проверки и заявки ({done.length})</summary>{done.map(show)}</details>
    </>}
    {notice && <p role="status">{notice}</p>}
    <button disabled={busy} onClick={reset}>{state.configured || state.orders.length
      ? 'Обновить статус заявок' : 'Обновить статус подключения'}</button>
  </section>;
}

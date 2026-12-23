import { useEffect, useRef, useState } from 'react';
import { amount, fixedAmount as rub } from './portfolioFormat';
import { rateLabel } from './bondScenario';
import { reasonLabel, remainingSeconds } from './selection';
import { planningMessage } from './reinvestment';
import { simulationReason } from './simulation';
import type { SelectionRequest } from './SelectionRules';
import { labels, reviewChoices, reviewState, decisionState, decisionLabels, tradeMessage,
  accessActive, confirmationBody, type TradeAccess, type Review, type ReviewPlan } from './orderReviews';
import { TradeAccessPanel } from './TradeAccessPanel';
import { BrokerPanel } from './BrokerPanel';

type Props = {
  request: SelectionRequest; account: string; plan: ReviewPlan | null; busy: boolean;
  onFailure: (error: unknown) => void;
};
type Response = { account_revision: string; reviews: Review[] } | { error: string };
type Action = { action: 'prepare' | 'dismiss'; review_id: string };
const date = (value: string) => new Date(value).toLocaleString('ru-RU', { timeZone: 'Europe/Moscow' });
const message = (code: string) => tradeMessage(code) || simulationReason(code) || planningMessage(code) || reasonLabel(code);

function ReviewCard({ review, time, close, access, approve, disabled }: {
  review: Review; time: number; close?: () => void; access: TradeAccess | null;
  approve: () => void; disabled: boolean;
}) {
  const [picked, setPicked] = useState<string | null>(null);
  const { item, result, amount: sums } = review;
  const state = reviewState(review, time);
  const decision = decisionState(review, time);
  const outcome = review.confirmation?.result;
  const canApprove = state === 'checked' && !!review.terms && !decision && accessActive(access, time);
  const fingerprint = review.terms + '/' + access?.generation;
  const confirming = canApprove && picked === fingerprint;
  useEffect(() => {
    const reset = () => setPicked(null);
    document.addEventListener('visibilitychange', reset);
    return () => document.removeEventListener('visibilitychange', reset);
  }, []);
  return <article>
    <div className="panel-heading"><b>{item.name} · {item.lots} лот.</b>
      <span role="status">{decision ? decisionLabels[decision] : labels[state]}</span></div>
    <p>{item.isin} · {item.board} · правило «{review.rule}» · расчёты {item.settlement.split('-').reverse().join('.')}</p>
    <div className="forecast-totals">
      <div>Лимит цены<strong>{amount(item.ask_pct)}% номинала</strong></div>
      <div>Повторная цена<strong>{result.ask_pct ? amount(result.ask_pct) + '%' : '—'}</strong></div>
      <div>Лотов до лимита включительно<strong>{result.visible ?? '—'}</strong></div>
      <div>Расход по лимиту<strong>{rub(item.total)}</strong></div>
    </div>
    <p>В сумме по лимиту учтены НКД {rub(sums.accrued)} и комиссия {rub(sums.fee)} ({amount(review.fee_pct)}%). Бюджет плана {rub(sums.budget)}.</p>
    {result.total && <p>По повторному стакану на момент проверки весь объём стоил бы {rub(result.total)},
      включая комиссию {rub(result.fee!)}. Доходность по лимиту {rateLabel(result.annual_pct!)} годовых до налогов.</p>}
    {result.reason && <p className="simulation-note">{message(result.reason)}</p>}
    <p className="muted">Стакан плана {date(item.book_at)} МСК{result.book_at && ' · повторный ' + date(result.book_at) + ' МСК'}.
      {' '}Срок цены до {date(review.expires_at)} МСК.</p>
    {review.dismissed_at && <p className="muted">Закрыт {date(review.dismissed_at)} МСК.</p>}
    {review.confirmation && <div className="trade-result">
      <p>Решение владельца {date(review.confirmation.requested_at)} МСК. Брокеру ничего не отправлено.</p>
      {outcome?.book_at && <p>Итоговый стакан {date(outcome.book_at)} МСК · лучшая цена {outcome.ask_pct ? amount(outcome.ask_pct) + '%' : '—'} · доступно лотов {outcome.visible ?? '—'}.</p>}
      {outcome?.available && <p>Доступно по плану после сверки с БКС {rub(outcome.available)}.
        {outcome.committed && /[1-9]/.test(outcome.committed) && ' На другие подтверждения учтено ' + rub(outcome.committed) + '.'}</p>}
      {decision === 'confirmed' && outcome?.total && <p>Проверенная сумма {rub(outcome.total)}. Деньги на счёте не списаны и не заблокированы.</p>}
      {outcome?.reason && <p className="simulation-note">{message(outcome.reason)} Для новой проверки пересчитайте план.</p>}
    </div>}
    {review.real_order && <p>Решение передано в журнал «Реальные заявки в БКС». Уточните статус там.</p>}
    {!review.real_order && !decision && state === 'checked' && !canApprove && <p className="simulation-note">
      {review.terms ? 'Для подтверждения откройте доступ отдельным паролем выше.' : 'Обновите план и проверьте выпуск заново.'}</p>}
    {confirming ? <div className="trade-confirm">
      <b>Подтвердить одну покупку в приложении?</b>
      <p>{item.name} · {item.isin} · {item.board} · {item.lots} лот. по цене до {amount(item.ask_pct)}% номинала.
        С НКД и комиссией до {rub(item.total)}. Цена действует ещё {remainingSeconds(review.expires_at, time)} с.</p>
      <p>Приложение заново запросит остатки и стакан БКС. При изменении условий подтверждение не состоится. Заявка брокеру не отправляется.</p>
      <div className="selection-nav">
        <button className="compare" disabled={disabled} onClick={() => { setPicked(null); approve(); }}>Подтвердить локально до {rub(item.total)}</button>
        <button onClick={() => setPicked(null)}>Назад</button>
      </div>
    </div> : <div className="selection-nav">
      {canApprove && <button className="compare" disabled={disabled} onClick={() => setPicked(fingerprint)}>К локальному подтверждению</button>}
      {close && <button disabled={disabled} onClick={close}>Закрыть черновик</button>}
    </div>}
  </article>;
}

export function OrderReviewJournal({ request, account, plan, busy, onFailure }: Props) {
  const [reviews, setReviews] = useState<Review[]>([]);
  const [access, setAccess] = useState<TradeAccess | null>(null);
  const [outcome, setOutcome] = useState('');
  const [refresh, setRefresh] = useState(0);
  const submitting = useRef(false);
  const [time, setTime] = useState(Date.now);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const pending = useRef<AbortController | null>(null);
  const timer = useRef<number | undefined>(undefined);

  function cancel() {
    window.clearTimeout(timer.current);
    pending.current?.abort();
  }
  async function load(action?: Action, silent = false) {
    cancel();
    const controller = new AbortController();
    pending.current = controller;
    if (!silent) setLoading(true);
    setError('');
    try {
      const body = action ? { ...action, account_revision: account } : undefined;
      const response = await request('/order-reviews', body ? 'POST' : 'GET', body, controller.signal) as Response;
      if (controller.signal.aborted) return;
      if ('error' in response || response.account_revision !== account) {
        const code = 'error' in response ? response.error : 'account_changed';
        if (code === 'account_changed') setReviews([]);
        setError(message(code));
        return;
      }
      setReviews(response.reviews);
      setTime(Date.now());
      if (response.reviews.some(r => r.status === 'pending' || r.confirmation?.status === 'pending'))
        timer.current = window.setTimeout(() => void load(undefined, true), 1500);
    } catch (e) {
      if (!controller.signal.aborted) {
        setError('Не удалось получить результат. Обновите журнал проверок.');
        onFailure(e);
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  async function approve(review: Review) {
    if (submitting.current) return;
    const body = confirmationBody(review, access, account, Date.now());
    if (!body) { setOutcome('Срок цены или доступа истёк. Обновите журнал.'); return; }
    cancel();
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true); submitting.current = true; setOutcome('');
    try {
      const result = await request('/trade/confirm', 'POST', body, controller.signal) as { error?: string };
      if (controller.signal.aborted) return;
      if (result.error) {
        setOutcome(message(result.error));
        if (result.error === 'approval_expired') { setAccess(null); setRefresh(n => n + 1); }
      }
    } catch (e) {
      if (controller.signal.aborted) return;
      setOutcome('Ответ не получен. Проверьте запись в журнале. Повторно запрос не отправлялся.');
      onFailure(e);
    } finally {
      submitting.current = false;
      if (!controller.signal.aborted) void load();
    }
  }

  useEffect(() => { void load(); return cancel; }, [account]);
  useEffect(() => {
    setTime(Date.now());
    if (!access?.unlocked && !plan && !reviews.some(r => r.status === 'pending' || r.status === 'checked')) return;
    const id = window.setInterval(() => setTime(Date.now()), 500);
    return () => window.clearInterval(id);
  }, [plan, reviews, access]);
  const choices = reviewChoices(plan, reviews, time);
  function card(row: Review) {
    const canClose = !row.real_order && !row.confirmation && ['pending', 'checked'].includes(reviewState(row, time));
    return <ReviewCard key={row.id} review={row} time={time} access={access} disabled={loading || busy}
      approve={() => void approve(row)} close={canClose && !loading ?
      () => void load({ action: 'dismiss', review_id: row.id }) : undefined}/>;
  }
  return <section className="paper-journal" aria-label="Черновики покупок">
    <div className="panel-heading"><h4>Черновики покупок</h4><span className="eyebrow">По одной покупке</span></div>
    <TradeAccessPanel key={refresh} request={request} account={account} access={access} update={setAccess}
      time={time} onFailure={onFailure}/>
    <BrokerPanel account={account} request={request} access={access} reviews={reviews} time={time}
      refresh={() => void load()} onFailure={onFailure}/>
    <p>Выберите покупку для проверки. Локальное подтверждение сохраняется только в журнале приложения.</p>
    {outcome && <p className="simulation-note" role="status">{outcome}</p>}
    {choices.length > 0 && plan?.expires_at ? <>
      <p className="muted">До истечения цен плана {remainingSeconds(plan.expires_at, time)} с</p>
      <div className="selection-nav">{choices.map(line => <button key={line.review_id} disabled={loading || busy}
        onClick={() => void load({ action: 'prepare', review_id: line.review_id })}>
        Проверить {line.name} · {line.lots} лот. · {rub(line.total)}
      </button>)}</div>
    </> : <p className="muted">Для новой проверки нужен свежий план с лотами при включённом расчёте. Предпросмотр и виртуальные покупки здесь недоступны.</p>}
    {error && <p className="simulation-note" role="status">{error}</p>}
    {reviews.length > 0 && card(reviews[0])}
    {reviews.length > 1 && <details><summary>Предыдущие проверки ({reviews.length - 1})</summary>
      {reviews.slice(1).map(card)}</details>}
    <div className="selection-nav"><button disabled={loading} onClick={() => void load()}>Обновить журнал проверок</button></div>
    {!!reviews.length && <p className="muted">До 20 последних проверок. Цены и доступный объём могли измениться.</p>}
  </section>;
}

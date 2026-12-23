import { useEffect, useRef, useState } from 'react';
import { amount, fixedAmount as rub } from './portfolioFormat';
import { rateLabel } from './bondScenario';
import { reasonLabel, remainingSeconds } from './selection';
import { planningMessage } from './reinvestment';
import { simulationReason } from './simulation';
import type { SelectionRequest } from './SelectionRules';
import { labels, reviewChoices, reviewState, type Review, type ReviewPlan } from './orderReviews';

type Props = {
  request: SelectionRequest; account: string; plan: ReviewPlan | null; busy: boolean;
  onFailure: (error: unknown) => void;
};
type Response = { account_revision: string; reviews: Review[] } | { error: string };
type Action = { action: 'prepare' | 'dismiss'; review_id: string };
const date = (value: string) => new Date(value).toLocaleString('ru-RU', { timeZone: 'Europe/Moscow' });
const message = (code: string) => simulationReason(code) || planningMessage(code) || reasonLabel(code);

function ReviewCard({ review, time, close }: { review: Review; time: number; close?: () => void }) {
  const { item, result, amount: sums } = review;
  const state = reviewState(review, time);
  return <article>
    <div className="panel-heading"><b>{item.name} · {item.lots} лот.</b><span role="status">{labels[state]}</span></div>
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
    {close && <button onClick={close}>Закрыть черновик</button>}
  </article>;
}

export function OrderReviewJournal({ request, account, plan, busy, onFailure }: Props) {
  const [reviews, setReviews] = useState<Review[]>([]);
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
      if (response.reviews.some(r => r.status === 'pending'))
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

  useEffect(() => { void load(); return cancel; }, [account]);
  useEffect(() => {
    setTime(Date.now());
    if (!plan && !reviews.some(r => r.status === 'pending' || r.status === 'checked')) return;
    const id = window.setInterval(() => setTime(Date.now()), 500);
    return () => window.clearInterval(id);
  }, [plan, reviews]);
  const choices = reviewChoices(plan, reviews, time);
  function card(row: Review) {
    const canClose = ['pending', 'checked'].includes(reviewState(row, time));
    return <ReviewCard key={row.id} review={row} time={time} close={canClose && !loading ?
      () => void load({ action: 'dismiss', review_id: row.id }) : undefined}/>;
  }
  return <section className="paper-journal" aria-label="Черновики покупок">
    <div className="panel-heading"><h4>Черновики покупок</h4><span className="eyebrow">Отправка отключена</span></div>
    <p>Выберите одну покупку для повторной проверки бюджета и стакана БКС. Деньги не блокируются. Черновики проверяются по отдельности.</p>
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

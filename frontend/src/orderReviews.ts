export type ReviewChoice = { review_id?: string; name: string; isin: string; lots: number; total: string; ask_pct: string };
export type ReviewPlan = { expires_at: string | null; items: ReviewChoice[] };
type State = 'pending' | 'checked' | 'blocked' | 'expired' | 'dismissed';
export type Review = {
  id: string; status: State; created_at: string; expires_at: string; checked_at: string | null;
  dismissed_at: string | null; rule: string; fee_pct: string;
  item: ReviewChoice & { secid: string; board: string; settlement: string; face: string; book_at: string };
  amount: { fee: string; accrued: string; budget: string };
  result: { reason?: string; ask_pct?: string; book_at?: string; visible?: number; total?: string; fee?: string; annual_pct?: string };
};

export const labels: Record<State, string> = {
  pending: 'Проверяем стакан', checked: 'Условия проверены', blocked: 'Проверка не пройдена',
  expired: 'Срок цены истёк', dismissed: 'Черновик закрыт',
};

export function reviewState(review: Review, now: number): State {
  if (review.status === 'pending' || review.status === 'checked') {
    if (!(Date.parse(review.expires_at) > now)) return 'expired';
  }
  return review.status;
}

export function reviewChoices(plan: ReviewPlan | null, reviews: Review[], now: number) {
  if (!plan?.expires_at || !(Date.parse(plan.expires_at) - now >= 1000)) return [];
  const seen = new Set(reviews.map(r => r.id));
  return plan.items.filter((r): r is ReviewChoice & { review_id: string } =>
    Boolean(r.review_id && !seen.has(r.review_id)));
}

export type ReviewChoice = { review_id?: string; name: string; isin: string; lots: number; total: string; ask_pct: string };
export type ReviewPlan = { expires_at: string | null; items: ReviewChoice[] };
type State = 'pending' | 'checked' | 'blocked' | 'expired' | 'dismissed';
export type Review = {
  terms?: string | null; confirmation?: Decision | null; real_order?: boolean;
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

export type TradeAccess = { configured: boolean; unlocked: boolean; expires_at: string | null; generation: string | null };
export type Decision = {
  status: 'pending' | 'blocked' | 'expired' | 'confirmed'; requested_at: string; finished_at: string | null;
  result: { reason?: string; available?: string; committed?: string; ask_pct?: string; visible?: number;
    total?: string; book_at?: string; confirmed?: boolean };
};

export const decisionLabels: Record<Decision['status'], string> = {
  pending: 'Проверяем счёт, деньги и стакан', confirmed: 'Подтверждено локально',
  blocked: 'Подтверждение отклонено', expired: 'Подтверждение истекло',
};

const tradeMessages: Record<string, string> = {
  enroll_offline: 'Первый пароль задаётся при выключенном торговом режиме.',
  worker_offline: 'Нет связи с торговым процессом для этого счёта.',
  stopped: 'Разрешение на новые заявки отозвано. Проверьте состояние доступа.',
  board_unverified: 'Для этого режима торгов единицы цены не подтверждены.',
  prepare_again: 'После включения отправки проверьте новую строку плана.',
  sync_required: 'Обновите портфель после предыдущей заявки и рассчитайте новый план.',
  active_orders: 'Существуют другие активные заявки или БКС не подтвердил их отсутствие.',
  order_pending: 'Дождитесь окончательного статуса предыдущей заявки.',
  cannot_cancel: 'Отмену нельзя повторить. Проверьте статус в БКС.',
  status_unknown: 'Статус неизвестен. Идёт сверка без повторной отправки. Проверьте БКС.',
  awaiting_broker: 'Ожидаем ответ БКС. Не повторяйте поручение.',
  cancel_requested: 'Отмена запрошена. До ответа БКС возможны сделки.',
  cancel_uncertain: 'Отмена пока не подтверждена. Проверьте заявку в БКС.',
  cancel_expired: 'Срок разрешения на отмену истёк. Проверьте статус заявки.',
  wrong_password: 'Неверный пароль подтверждения.',
  password_length: 'Введите одинаковые пароли от 12 до 256 символов.',
  password_reused: 'Выберите другой пароль. Пароли для просмотра и подтверждения должны различаться.',
  access_changed: 'Пароль уже изменён или пока не задан. Обновите состояние доступа.',
  access_limited: 'Слишком много попыток. Подождите пять минут.',
  approval_expired: 'Доступ закрыт или истёк срок цены. Откройте доступ и проверьте свежий план.',
  explicit_confirmation: 'Подтвердите выбранную покупку отдельно.',
  decision_recorded: 'Решение по этому черновику уже записано.',
  review_changed: 'Условия изменились или черновик закрыт. Повторите проверку по новому плану.',
  insufficient_funds: 'По данным БКС свободных средств недостаточно.',
  limits_changed: 'Остатки, позиции или блокировки расходятся с планом. Обновите портфель.',
  shared_budget: 'Бюджет уже учтён в других подтверждениях. Дождитесь окончания срока цен и обновите план.',
  price_changed: 'Цена, стоимость или доходность изменились. Проверьте новый план.',
  confirmation_unavailable: 'Не удалось повторно получить данные БКС. Подтверждение не состоялось.',
};
export const tradeMessage = (code: string) => tradeMessages[code];

export function accessActive(access: TradeAccess | null, now: number) {
  return !!(access?.unlocked && access.generation && access.expires_at && Date.parse(access.expires_at) > now);
}

export function confirmationBody(review: Review, access: TradeAccess | null, account: string, now: number) {
  if (!access || !accessActive(access, now) || !review.terms || review.confirmation || review.real_order ||
      reviewState(review, now) !== 'checked' || !review.result.total || review.result.reason) return null;
  return { review_id: review.id, account_revision: account, terms: review.terms, generation: access.generation, confirm: true };
}

export type Execution = {
  configured: boolean; online: boolean; busy: boolean; armed: boolean; armed_at?: string | null;
  account_revision: string | null; epoch: string | null; boards: string[]; orders: BrokerOrder[];
};
// Only the live worker can confirm this account. A saved file is not proof of access.
export function brokerConnection(state: Execution) {
  if (!state.configured) return 'Отправка отключена';
  return state.online ? 'Счёт подтверждён' : 'Связь со счётом не подтверждена';
}

export type BrokerOrder = {
  client_id: string; review_id: string; name: string; isin: string; board: string; quantity: number;
  limit: string; total: string; filled: number | null; average: string | null; requested_at: string;
  checked_at: string | null; state: string; reason?: string; active: boolean; cancel_requested: boolean;
  can_cancel: boolean; events: { at: string; state: string; filled: number | null; reason: string | null }[];
};
export const brokerLabels: Record<string, string> = {
  queued: 'Проверяем перед отправкой', blocked: 'Не отправлена', unknown: 'Статус уточняется',
  accepted: 'Ожидает принятия', open: 'Активна', partial: 'Частично исполнена', filled: 'Исполнена',
  cancelled: 'Остаток отменён', rejected: 'Отклонена БКС', cancelling: 'В процессе отмены',
};
export function purchaseBody(review: Review, access: TradeAccess | null, account: string, now: number, state: Execution) {
  const local = confirmationBody(review, access, account, now);
  if (!local || !state.configured || !state.online || !state.armed || state.busy || !state.epoch ||
      state.account_revision !== account || !state.boards.includes(review.item.board) ||
      !state.armed_at || !(Date.parse(review.created_at) >= Date.parse(state.armed_at)) ||
      state.orders.some(o => o.review_id === review.id || o.active)) return null;
  return { ...local, epoch: state.epoch, action: 'send_limit_day_buy' };
}

export function decisionState(review: Review, time: number) {
  const status = review.confirmation?.status;
  return status === 'pending' && !(Date.parse(review.expires_at) > time) ? 'expired' : status;
}

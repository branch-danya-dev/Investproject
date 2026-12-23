export type Progress = 'pending' | 'filled' | 'partial' | 'skipped';
export type Snapshot = { simulation_id?: string; expires_at: string | null; total: string };
export type JournalRun = {
  id: string; rule: string; started_at: string; as_of: string; expires_at: string; status: Progress;
  budget: string; total: string; spent: string; remaining: string; planned: number; filled: number;
  monthly_target: string; fee_pct: string;
  items: {
    name: string; isin: string; board: string; lots: number; total: string; ask_pct: string; book_at: string;
    result: { status: Progress; lots?: number; total?: string; fee?: string; accrued?: string;
      reason?: string; book_at?: string; ask_pct?: string; levels?: { lots: number; price_pct: string }[] };
  }[];
};

export const progress: Record<Progress, string> = {
  pending: 'Проверяем стаканы', filled: 'Исполнено в модели',
  partial: 'Частично исполнено в модели', skipped: 'Без исполнения',
};

const reasons: Record<string, string> = {
  account_changed: 'Счёт пока не подтверждён. Дождитесь синхронизации и обновите журнал.',
  plan_changed: 'Параметры или бюджет изменились. Пересчитайте план.',
  plan_expired: 'Срок снимка истёк. Обновите цены в плане.',
  above_limit: 'Лучшая цена продавца стала выше лимита.',
  insufficient_depth: 'По цене не выше лимита доступна только часть лотов.',
  terms_changed: 'Изменились условия выпуска или дата расчётов.',
  line_budget: 'С учётом округления и комиссии достигнут лимит суммы на выпуск.',
  expired: 'Не успели подтвердить объём до истечения цены плана.',
  stale_book: 'Стакан устарел или получен снимок старше исходного.',
  book_unavailable: 'Не удалось получить новый стакан БКС.',
};

export const simulationReason = (code: string) => reasons[code];

export function simulationAction(plan: Snapshot | null, runs: JournalRun[], time: number) {
  if (!plan?.simulation_id || !plan.expires_at) return 'no_plan';
  if (runs.some(r => r.id === plan.simulation_id)) return 'recorded';
  return Date.parse(plan.expires_at) - time >= 1000 ? 'ready' : 'expired';
}

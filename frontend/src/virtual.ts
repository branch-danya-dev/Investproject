export type Choice = { rule: string; reinvest_pct: string; target: string };
export type Draft = { capital: string; limit: string; variants: Choice[] };
export type Entry = {
  date: string; name: string; secid: string; kind: 'buy' | 'coupon' | 'amortization' | 'redemption';
  lots: number; amount: string; balance?: string; fee?: string; accrued?: string; from_coupons?: string;
  eligible?: string; settlement?: string;
};
export type Variant = {
  ordinal: number; config: Choice & {
    limit: string; criteria: { budget: string; maturity_by: string; goal: string; min_annual_pct: string; fee_pct: string };
  };
  capital: string; cash: string; reserved: string; available: string; spent: string; principal: string;
  fees: string; coupons: string; coupon_pool: string; reinvested: string; pending: boolean;
  bonds: string | null; value: string | null; gain: string | null; return_pct: string | null; delta: string | null;
  next_check: string; status: { reason: string; checked?: number; universe?: number; reasons?: string[] };
  positions: { name: string; isin: string; secid: string; board: string; lots: number; cost: string;
    nominal: string; value: string | null; quote_at: string | null }[];
  entries: Entry[]; upcoming: Entry[]; covered: number | null; gap: string | null;
  cycle_count: number; cycles: { started_at: string; spent: string; filled: number; planned: number;
    status: 'pending' | 'filled' | 'partial' | 'skipped'; reasons: string[] }[];
};
export type Comparison = {
  account_revision: string; library_revision: string | null; selected: string | null;
  rules: string[]; as_of: string; automatic: boolean; variants: Variant[]; complete: boolean;
  experiments: { id: string; started_at: string; enabled: boolean; rules: string[] }[];
};

export const blank = (): Draft => ({
  capital: '', limit: '', variants: [
    { rule: '', reinvest_pct: '0', target: '0' }, { rule: '', reinvest_pct: '100', target: '0' },
  ],
});

function decimal(input: string, percent = false) {
  const clean = input.trim().replace(/[ \u00a0\u202f]/g, '').replace(',', '.');
  if (percent ? !/^\d{1,3}(\.\d{1,2})?$/.test(clean) || Number(clean) > 100 : !/^\d{1,15}(\.\d{1,2})?$/.test(clean))
    throw Error(percent ? 'Для купонов укажите долю от 0 до 100%.' : 'Укажите сумму в рублях с точностью до копейки.');
  return clean.replace(/^0+(?=\d)/, '').replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
}

export function normalize(draft: Draft, names: string[]) {
  const capital = decimal(draft.capital);
  const limit = decimal(draft.limit);
  if (capital === '0' || limit === '0') throw Error('Капитал и лимит должны быть больше нуля.');
  const variants = draft.variants.map(item => {
    if (!names.includes(item.rule)) throw Error('Выберите сохранённое правило для каждого варианта.');
    return { rule: item.rule, reinvest_pct: decimal(item.reinvest_pct, true), target: decimal(item.target || '0') };
  });
  if (!variants.length || variants.length > 4) throw Error('Выберите от одного до четырёх вариантов.');
  if (new Set(variants.map(v => JSON.stringify(v))).size !== variants.length)
    throw Error('Варианты совпадают. Измените правило, долю купонов или месячную цель.');
  return { capital, limit, variants };
}

const labels: Record<string, string> = {
  queued: 'Ожидает подбора', searching: 'Идёт подбор', daily_done: 'План на сегодня сформирован',
  no_cash: 'Ожидаем поступлений', pending_fill: 'Проверяем стаканы БКС',
  valuation_missing: 'Нужна свежая оценка для лимита эмитента', no_match: 'Нет доступных лотов',
  already_active: 'Сначала приостановите активное сравнение.',
  unknown_experiment: 'Сравнение недоступно для этого счёта.',
  paused: 'Подбор на паузе', horizon_passed: 'Срок подбора истёк. Создайте новое сравнение.',
  invalid_data: 'Не удалось проверить исходные данные.',
};
export const virtualLabel = (reason: string) => labels[reason];

export function activity(row: Variant, enabled: boolean) {
  if (row.pending) return labels.pending_fill;
  if (!enabled) return labels.paused;
  const state = row.status;
  if (state.reason === 'searching' && state.universe)
    return 'Проверено ' + state.checked + ' из ' + state.universe;
  return virtualLabel(state.reason);
}

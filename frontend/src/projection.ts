export const categories = {
  total: 'Все выплаты', coupon: 'Купоны', amortization: 'Амортизация', redemption: 'Погашения',
};
export type Category = keyof typeof categories;
type Amounts = Record<Category, string | null>;
type Totals = { before: Amounts; after: Amounts; added: Amounts };
type Receipt = { secid: string; date: string; amount: string | null; kind: Exclude<Category, 'total'>; added: boolean };
export type Month = Totals & { month: string; events: Receipt[] };
type Window = Totals & { months: Month[] };
type Holdings = { cash: string; bonds: string | null; total: string | null; issues: number;
  units: string | null; bond_share: string | null };
export type Projection = { before: Holdings; after: Holdings; fees: string; as_of: string;
  issuers: { name: string; before: string | null; after: string | null; before_pct: string | null; after_pct: string | null }[];
  windows: Window[]; warnings: {secid: string; reason: string}[] };

const months = ['янв', 'фев', 'мар', 'апр', 'май', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'];
export function monthName(month: string) {
  return months[Number(month.slice(5, 7)) - 1] + ' ' + month.slice(0, 4);
}

export function chart(rows: Month[], key: Category) {
  // A common fixed-point scale keeps even fractional kopecks in proportion.
  const scale = Math.max(...rows.flatMap(m => [m.before[key], m.added[key]].map(v => v?.split('.')[1]?.length ?? 0)));
  const integer = (v: string | null) => {
    if (v === null) return null;
    const [whole, fraction = ''] = v.split('.');
    return BigInt(whole + fraction.padEnd(scale, '0'));
  };
  const pairs = rows.map(m => ({ current: integer(m.before[key]), extra: integer(m.added[key]) }));
  let max = 0n;
  for (const { current, extra } of pairs) {
    const sum = (current ?? 0n) + (extra ?? 0n);
    if (sum > max) max = sum;
  }
  const height = (v: bigint | null) => v == null ? null : max ? Number(v * 10000n / max) / 100 : 0;
  return pairs.map(p => ({ current: height(p.current), extra: height(p.extra) }));
}

export function firstMonth(rows: Month[], key: Category) {
  const match = rows.findIndex(m => /[1-9]/.test(m.added[key] ?? ''));
  if (match >= 0) return match;
  const fallback = rows.findIndex(m => m.events.some(e => key === 'total' || e.kind === key));
  return Math.max(0, fallback);
}

export function warningLabel(reason: string) {
  const labels: Record<string, string> = {
    valuation: 'Нет свежей сопоставимой оценки. Общая стоимость и доли недоступны.',
    other_assets: 'В портфеле есть другие активы. Их выплаты не включены, полная оценка и доли недоступны.',
    multiple_positions: 'Выпуск встречается в нескольких позициях. Нельзя подтвердить итог.',
    unknown_issue: 'Не удалось сверить выпуск и его график.',
    refresh_required: 'Нужно обновить график выплат.',
    missing_coupons: 'Нет подтверждённого графика купонов.',
    missing_amortizations: 'Нет подтверждённого графика возврата номинала.',
    unknown_amount: 'Для части выплат ещё нет суммы.',
    unknown_currency: 'Не подтверждена валюта выплаты.',
    invalid_principal: 'Возврат номинала не сводится с остатком долга.',
    coupon_gap: 'Не удалось подтвердить непрерывность графика купонов.',
    past_record: 'Дата фиксации владельцев прошла. Право на выплату не подтверждено.',
    identity: 'ISIN в графике не совпадает с выпуском.',
  };
  return labels[reason] || 'График выплат неполный или противоречивый.';
}

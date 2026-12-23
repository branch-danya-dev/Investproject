export type SelectionInputs = {
  budget: string; maturity: string; minimum: string; goal: string; fee: string;
};

export function criteria(input: SelectionInputs, page: number) {
  const num = (s: string) => s.trim().replace(',', '.');
  const budget = num(input.budget).replace(/[ \u00a0\u202f]/g, '');
  const minimum = num(input.minimum), fee = num(input.fee);
  if (!/^\d{1,15}(\.\d{1,2})?$/.test(budget) || !/[1-9]/.test(budget))
    throw Error('Введите положительный бюджет с точностью до копейки.');
  if (!/^\d{4}-\d{2}-\d{2}$/.test(input.maturity)) throw Error('Укажите дату погашения.');
  if (!/^-?\d{1,3}(\.\d{1,8})?$/.test(minimum)) throw Error('Задайте минимальную доходность в процентах.');
  if (fee && !/^\d{1,3}(\.\d{1,8})?$/.test(fee)) throw Error('Проверьте ставку комиссии.');
  if (input.goal !== 'yield' && input.goal !== 'maturity') throw Error('Выберите цель сравнения.');
  return { budget, maturity_by: input.maturity, min_annual_pct: minimum, goal: input.goal, fee_pct: fee || null, page };
}

export function remainingSeconds(expires: string, time: number) {
  return Math.max(0, Math.floor((Date.parse(expires) - time) / 1000)) || 0;
}

const messages: Record<string, string> = {
  invalid_limits: 'Проверьте будущую дату погашения, бюджет, доходность и комиссию.',
  registry: 'Дождитесь обновления реестра MOEX. При сбое обновите реестр в справочнике.',
  positions: 'Дождитесь подтверждения позиций в БКС и повторите подбор.',
  page_changed: 'Состав выпусков изменился. Запустите сравнение с первой группы.',
  unknown_fee: 'Подтвердите тариф в портфеле или задайте ставку комиссии для расчёта.',
  held: 'Есть позиция, блокировка или неподтверждённый остаток по выпуску.',
  missing_maturity: 'Биржа не указала дату погашения.',
  maturity_conflict: 'Не удалось сверить дату погашения с реестром.',
  identity: 'В графике платежей указан другой ISIN.',
  offer: 'Есть оферта, её условия требуют проверки.',
  inactive_instrument: 'Активность выпуска не подтверждена.',
  over_budget: 'На один лот с НКД и комиссией не хватает бюджета.',
  below_minimum: 'Доходность ниже заданного минимума.',
  broker_disabled: 'Подключение БКС отключено.',
  stale_book: 'Стакан БКС устарел.',
  empty_book: 'Нет предложений продавцов.',
  invalid_book: 'В стакане противоречивые цены.',
  book_unavailable: 'Не удалось получить стакан БКС.',
  book_units_unverified: 'Единицы объёма для такого лота не проверены.',
  trading_unconfirmed: 'Торги или свежесть котировки не подтверждены.',
  stale_spec: 'Характеристики выпуска устарели.',
  stale_settlement: 'Нет актуальной даты расчётов.',
  unsupported_currency: 'Нужны рублёвый номинал и расчёты в рублях.',
  missing_terms: 'Нет всех параметров для расчёта покупки.',
  incomplete_schedule: 'График выплат неполный.',
  unknown_amount: 'Суммы будущих выплат известны не полностью.',
  invalid_principal: 'Не удалось сверить возврат номинала.',
  coupon_gap: 'В графике купонов есть пропуски.',
  expired: 'Цены устарели. Запустите сравнение ещё раз.',
};

export const reasonLabel = (reason: string) => messages[reason] || 'Недостаточно проверенных данных для расчёта.';

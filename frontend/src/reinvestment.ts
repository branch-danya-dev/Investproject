export const sources = {
  deposits: 'Пополнения', coupons: 'Купоны', amortizations: 'Амортизация', redemptions: 'Погашения',
};
export const amounts = {
  opening: 'Из текущего остатка', reserve: 'Денежный резерв', daily_limit: 'Лимит на день', purchase_limit: 'Лимит на выпуск',
};
export type Strategy = Record<keyof typeof sources | keyof typeof amounts, string> & { rule: string | null };
export const blankStrategy: Strategy = { opening: '0', reserve: '0', daily_limit: '', purchase_limit: '',
  deposits: '0', coupons: '0', amortizations: '0', redemptions: '0', rule: null };

export function initialDraft(saved: Strategy | null, enabled: boolean): Strategy {
  if (!saved) return { ...blankStrategy };
  return { ...saved, opening: enabled ? saved.opening : '0' };
}

export function normalizeStrategy(input: Strategy): Strategy {
  const values = { ...input };
  for (const key of Object.keys(amounts) as (keyof typeof amounts)[]) {
    const value = input[key].trim().replace(/[ \u00a0\u202f]/g, '').replace(',', '.');
    if (!/^\d{1,15}(\.\d{1,2})?$/.test(value) || (key.endsWith('_limit') && !/[1-9]/.test(value)))
      throw Error('Проверьте поле «' + amounts[key] + '». Лимит должен быть больше нуля. Суммы задаются до копейки.');
    values[key] = value;
  }
  for (const key of Object.keys(sources) as (keyof typeof sources)[]) {
    const value = input[key].trim().replace(',', '.');
    if (!/^(?:\d{1,2}(?:\.\d{1,2})?|100(?:\.0{1,2})?)$/.test(value))
      throw Error('Укажите долю от 0 до 100% с точностью до сотых для поля «' + sources[key] + '».');
    values[key] = value;
  }
  return values;
}

const messages: Record<string, string> = {
  waiting_market: 'Загружаем карточки и графики MOEX',
  waiting_turnover: 'Проверяем оборот выпусков',
  waiting_registry: 'Обновляем реестр выпусков',
  waiting_books: 'Проверяем стаканы БКС',
  waiting_ratings: 'Проверяем кредитные рейтинги',
  duplicate_issue: 'Этот ISIN уже включён в план.',
  history: 'История операций или сделок неполная. Обновите портфель.',
  dates: 'Не удалось сверить даты сделок и операций.',
  trades: 'Не удалось сверить количество, валюту или сумму сделок.',
  opening_cash: 'Нужна полная история начиная с первого пополнения.',
  principal: 'Не удалось сверить амортизацию или погашение с историей выпуска.',
  account: 'История не подтверждена для этого счёта.',
  cash: 'Остаток денег расходится с историей. Дождитесь сверки.',
  locked: 'Не удалось сверить блокировки с остатком денег.',
  currency: 'Нужен один рублёвый остаток в одном режиме расчётов.',
  stale: 'Данные счёта устарели. Обновите портфель.',
  operations: 'Есть незавершённые или неподтверждённые операции. Расчёт приостановлен.',
  strategy_changed: 'Настройки изменились. Загрузите их заново.',
  rules_changed: 'Правило подбора изменилось или удалено. Обновите настройки и подтвердите выбор.',
  opening_too_large: 'Стартовая сумма больше остатка после резерва и блокировок.',
  opening_changed: 'Для новой стартовой суммы остановите расчёт и начните новый период.',
  baseline_changed: 'БКС изменил историю до начала периода. Сверьте остаток и начните новый период.',
  no_budget: 'Доступного бюджета пока нет. Следующий расчёт учтёт новые поступления и лимиты.',
  no_rule: 'Выбран только расчёт бюджета. Для подбора сохраните правило в разделе «Подбор облигаций» и выберите его здесь.',
  plan_budget: 'Оставшегося бюджета недостаточно для лота.',
  purchase_limit: 'Стоимость лота выше лимита на выпуск.',
};
export const planningMessage = (code: string) => messages[code];

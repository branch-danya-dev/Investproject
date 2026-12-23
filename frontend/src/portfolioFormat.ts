type Entry = Record<string, string | null>;

const states: Record<string, string> = {
  Approved: 'Подтверждено', InProgress: 'В обработке',
  success: 'Загружено', failed: 'Ошибка обновления', partial: 'Неполные данные',
};

export function statusLabel(value: string | null) {
  return value == null ? 'Недоступно' : states[value] ?? value;
}

// Keep decimal strings exact, including the third decimal of a trade price.
export function amount(value: string | null, currency?: string | null) {
  if (value == null) return 'Недоступно';
  const formatted = value.replace('.', ',').replace(/(,\d*?)0+$/, '$1').replace(/,$/, '');
  return currency ? formatted + ' ' + currency : formatted;
}

export function operationAmount(row: Entry) {
  const flow = row.confirmed_flow;
  if (flow == null) return amount(row.amount, row.currency);
  const prefix = flow.startsWith('-') || /^0(?:\.0+)?$/.test(flow) ? '' : '+';
  return prefix + amount(flow, row.currency);
}

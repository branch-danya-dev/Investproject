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

export function operationAmount(row: Entry, format: (v: string | null, currency: string | null) => string = amount) {
  const flow = row.confirmed_flow;
  if (flow == null) return format(row.amount, row.currency);
  const prefix = flow.startsWith('-') || /^0(?:\.0+)?$/.test(flow) ? '' : '+';
  return prefix + format(flow, row.currency);
}

// Round once for display. Do not lose kopecks in a JS number conversion.
export function fixedAmount(value: string | null, unit = ' ₽') {
  if (value == null) return 'Недоступно';
  const [whole, fraction = ''] = value.replace(/^-/, '').split('.');
  const digits = fraction.padEnd(3, '0');
  const cents = BigInt(whole + digits.slice(0, 2)) + (digits[2] >= '5' ? 1n : 0n);
  const sign = value.startsWith('-') ? '−' : '';
  if (!cents && /[1-9]/.test(value)) return (sign ? '> −' : '< ') + '0,01' + unit;
  const integer = String(cents / 100n).replace(/\B(?=(\d{3})+(?!\d))/g, '\u202f');
  return (cents ? sign : '') + integer + ',' + String(cents % 100n).padStart(2, '0') + unit;
}

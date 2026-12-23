export type Inputs = { source: 'bcs' | 'manual'; lots: string; budget: string; fee: string; price: string };

export function scenario(fields: Inputs) {
  const num = (v: string) => v.trim().replace(',', '.');
  const budget = num(fields.budget).replace(/[ \u00a0\u202f]/g, '');
  const fee = num(fields.fee);
  const lots = fields.lots.trim();
  const price = num(fields.price);
  if (!/^[1-9]\d{0,9}$/.test(lots) || Number(lots) > 1_000_000_000)
    throw Error('Введите целое число лотов от 1 до 1 000 000 000.');
  if (budget && !/^\d{1,15}(\.\d{1,2})?$/.test(budget))
    throw Error('Укажите бюджет в рублях с точностью до копейки.');
  if (fee && !/^\d{1,3}(\.\d{1,8})?$/.test(fee))
    throw Error('Укажите комиссию в процентах или оставьте поле пустым.');
  if (fields.source === 'manual' && (!/^\d{1,9}(\.\d{1,10})?$/.test(price) || !/[1-9]/.test(price)))
    throw Error('Введите положительную цену в процентах от номинала.');
  return { source: fields.source, lots: Number(lots), fee_pct: fee || null,
    budget: budget || null, price_pct: fields.source === 'manual' ? price : null };
}

export function formatted(value: string, digits = 0) {
  const [whole, fraction = ''] = value.split('.');
  const tail = fraction.replace(/0+$/, '').padEnd(digits, '0');
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, '\u202f') + (tail ? ',' + tail : '');
}

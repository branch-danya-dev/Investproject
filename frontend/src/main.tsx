import { StrictMode, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { parseHealth, parseInfo } from './health';
import type { AppInfo, Health } from './health';
import { MarketProbe } from './MarketProbe';
import './styles.css';

const labels: Record<Health, string> = {
  ready: 'Фундамент готов', database: 'База данных недоступна',
  schema: 'Требуется миграция', offline: 'Нет связи с приложением',
};

function App() {
  const [health, setHealth] = useState<Health | 'loading'>('loading');
  const [info, setInfo] = useState<AppInfo | null>(null);
  const [checked, setChecked] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const current = useRef(0);
  useEffect(() => {
    const generation = ++current.current;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 8000);
    async function refresh() {
      setHealth('loading');
      setInfo(null);
      setChecked(null);
      const opts: RequestInit = { signal: controller.signal, cache: 'no-store' };
      try {
        const [ready, metadata] = await Promise.all([
          fetch('/api/health/ready', opts), fetch('/api/info', opts),
        ]);
        const [readyBody, infoBody] = await Promise.all([ready.json(), metadata.json()]);
        const parsed = metadata.ok ? parseInfo(infoBody) : null;
        if (generation !== current.current) return;
        setInfo(parsed);
        setHealth(parsed ? parseHealth(ready.status, readyBody) : 'offline');
      } catch {
        if (generation !== current.current) return;
        setHealth('offline');
      } finally {
        window.clearTimeout(timeout);
        if (generation === current.current) setChecked(new Date().toLocaleTimeString('ru-RU'));
      }
    }
    void refresh();
    return () => { ++current.current; controller.abort(); window.clearTimeout(timeout); };
  }, [attempt]);
  const db = health === 'ready' || health === 'schema' ? 'Подключена' : health === 'database' ? 'Недоступна' : 'Не проверена';
  const schema = health === 'ready' ? 'Актуальна' : health === 'schema' ? 'Не актуальна' : 'Не проверена';
  return <main className="shell">
    <header><span className="eyebrow">ЛИЧНЫЕ ИНВЕСТИЦИИ</span><span className="stage">{info?.stage ?? 'M3'} / MARKET DATA</span></header>
    <section className="intro"><h1>Инвестиционный кабинет</h1><p>Справочник облигаций и рыночные данные. Торговые операции отключены.</p></section>
    <section className="panel" aria-labelledby="status-heading">
      <div className="panel-heading"><div><span className="eyebrow">СОСТОЯНИЕ СИСТЕМЫ</span><h2 id="status-heading" role="status" className={`status ${health}`}><span className="dot" aria-hidden="true" />{health === 'loading' ? 'Проверка…' : labels[health]}</h2></div><button disabled={health === 'loading'} onClick={() => setAttempt(n => n + 1)}>Обновить</button></div>
      <dl><div><dt>Backend API</dt><dd>{info ? 'На связи' : 'Не подтверждён'}</dd></div><div><dt>База данных</dt><dd>{db}</dd></div><div><dt>Миграции</dt><dd>{schema}</dd></div><div><dt>Торговые операции</dt><dd>Отключены</dd></div></dl>
      <p className="muted">{checked ? `Последняя проверка: ${checked}` : 'Данные состояния ещё не получены.'}</p>
    </section>
    <MarketProbe />
    <section className="next"><span className="eyebrow">ПРЕДЫДУЩИЙ ЭТАП / M2</span><h2>Подключение брокера</h2><p>БКС, режим Read-Only. Проверка выполняется в локальном терминале. Токен не вводится в браузере и не сохраняется.</p><p><code>docker compose exec backend python -m app.integrations.bcs.cli</code></p><p>История неторговых операций: экспериментальная проверка через CLI, требуется сверка с БКС.</p></section>
    <footer><span>{info?.version ?? 'Версия не подтверждена'}</span><span>Локальное приложение</span></footer>
  </main>;
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>);

export type Health = 'ready' | 'database' | 'schema' | 'offline';
export interface AppInfo {
  name: string;
  version: string;
  stage: string;
  environment: string;
  trading_enabled: boolean;
}
function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}
export function parseHealth(code: number, body: unknown): Health {
  if (!isRecord(body)) return 'offline';
  if (code === 200 && body.status === 'ok' && body.database === 'ok' && body.schema === 'current') return 'ready';
  if (code === 503 && body.status === 'not_ready') {
    if (body.database === 'unavailable') return 'database';
    if (body.database === 'ok' && body.schema === 'outdated') return 'schema';
  }
  return 'offline';
}
export function parseInfo(body: unknown): AppInfo | null {
  if (!isRecord(body) || typeof body.name !== 'string' || typeof body.version !== 'string' ||
      typeof body.stage !== 'string' || typeof body.environment !== 'string' || typeof body.trading_enabled !== 'boolean' ||
      (body.trading_enabled && body.stage !== 'M11')) return null;
  return { name: body.name, version: body.version, stage: body.stage, environment: body.environment, trading_enabled: body.trading_enabled };
}

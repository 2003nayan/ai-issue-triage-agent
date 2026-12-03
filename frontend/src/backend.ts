const BACKEND_STARTUP_TIMEOUT = 120_000;

export async function waitForBackend() {
  const deadline = Date.now() + BACKEND_STARTUP_TIMEOUT;
  while (Date.now() < deadline) {
    const timeout = Math.min(10_000, deadline - Date.now());
    const response = await fetch('/health', {
      headers: { Accept: 'application/json' },
      cache: 'no-store',
      signal: AbortSignal.timeout(timeout),
    }).catch(() => null);

    if (response?.ok) {
      const health = await response.json().catch(() => null);
      if (health?.status === 'ready') return;
    }
    if (response && response.status >= 400 && response.status < 500) break;

    const remaining = deadline - Date.now();
    if (remaining > 0) await new Promise((resolve) => setTimeout(resolve, Math.min(3_000, remaining)));
  }
  throw new Error('The analysis service is unavailable.');
}

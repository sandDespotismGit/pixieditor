import { demoDashboard, demoPairing } from '../data/demoState';

const API_BASE_URL = process.env.EXPO_PUBLIC_API_BASE_URL ?? 'https://admin.i-panel.pro';

export async function fetchMobileDashboard(dictionary) {
  const url = `${API_BASE_URL}/api/mobile/dashboard`;

  try {
    const response = await fetch(url, { headers: { Accept: 'application/json' } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    return {
      dashboard: normalizeDashboard(payload),
      sourceLabel: `${dictionary.liveApi}: ${url}`,
    };
  } catch {
    return {
      dashboard: demoDashboard,
      sourceLabel: `${dictionary.apiFallback} ${API_BASE_URL}`,
    };
  }
}

export async function startPairing(deviceProfile, dictionary) {
  const url = `${API_BASE_URL}/api/devices/pairing/start`;

  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ screen: deviceProfile.screen, runtime: deviceProfile.runtime }),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    return {
      pairing: normalizePairing(payload),
      sourceLabel: `${dictionary.liveApi}: ${url}`,
    };
  } catch {
    return {
      pairing: demoPairing,
      sourceLabel: `${dictionary.apiFallback} ${API_BASE_URL}`,
    };
  }
}

function normalizeDashboard(payload) {
  return payload?.dashboard ?? payload?.data ?? payload ?? demoDashboard;
}

function normalizePairing(payload) {
  return payload?.pairing ?? payload?.data ?? payload ?? demoPairing;
}

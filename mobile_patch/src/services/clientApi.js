import * as SecureStore from 'expo-secure-store';
import { API_URL } from '../config';
import { getCachedMobileAccountAccessToken } from './mobileAccount';

const ACCESS_KEY = 'ipanel_client_access_token';
const REFRESH_KEY = 'ipanel_client_refresh_token';
const USER_KEY = 'ipanel_client_user';

let accessToken = null;
let refreshToken = null;

const apiBase = API_URL.replace(/\/+$/, '');

async function readBody(response) {
  const text = await response.text();
  if (!text) return {};
  try {
    return JSON.parse(text);
  } catch {
    return { detail: text };
  }
}

async function persistSession(session, user) {
  accessToken = session.access_token;
  refreshToken = session.refresh_token;
  await Promise.all([
    SecureStore.setItemAsync(ACCESS_KEY, accessToken),
    SecureStore.setItemAsync(REFRESH_KEY, refreshToken),
    SecureStore.setItemAsync(USER_KEY, JSON.stringify(user || {})),
  ]);
}

async function refreshSession() {
  refreshToken ||= await SecureStore.getItemAsync(REFRESH_KEY);
  if (!refreshToken) return false;
  const response = await fetch(`${apiBase}/api/users/refresh`, {
    method: 'POST',
    headers: { Accept: 'application/json', Authorization: `Bearer ${refreshToken}` },
  });
  if (!response.ok) return false;
  const session = await readBody(response);
  accessToken = session.access_token;
  refreshToken = session.refresh_token || refreshToken;
  await Promise.all([
    SecureStore.setItemAsync(ACCESS_KEY, accessToken),
    SecureStore.setItemAsync(REFRESH_KEY, refreshToken),
  ]);
  return true;
}

async function request(path, options = {}, retry = true) {
  accessToken ||= await SecureStore.getItemAsync(ACCESS_KEY);
  const response = await fetch(`${apiBase}${path}`, {
    ...options,
    headers: {
      Accept: 'application/json',
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
      ...(options.headers || {}),
    },
  });
  if (response.status === 401 && retry && await refreshSession()) {
    return request(path, options, false);
  }
  const body = await readBody(response);
  if (!response.ok) throw new Error(body.detail || body.message || `Ошибка сервера ${response.status}`);
  return body;
}

export async function restoreClientSession() {
  const [storedAccess, storedRefresh] = await Promise.all([
    SecureStore.getItemAsync(ACCESS_KEY),
    SecureStore.getItemAsync(REFRESH_KEY),
  ]);
  accessToken = storedAccess;
  refreshToken = storedRefresh;
  if (!accessToken && !refreshToken) return null;
  try {
    const user = await request('/api/users/user/me');
    await SecureStore.setItemAsync(USER_KEY, JSON.stringify(user));
    return user;
  } catch {
    await clearClientSession();
    return null;
  }
}

export async function loginClient(username, password) {
  const response = await fetch(`${apiBase}/api/users/login`, {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: username.trim(), password }),
  });
  const session = await readBody(response);
  if (!response.ok) throw new Error(response.status === 401 ? 'Неверный логин или пароль' : session.detail || 'Не удалось войти');
  accessToken = session.access_token;
  refreshToken = session.refresh_token;
  const user = await request('/api/users/user/me', {}, false);
  await persistSession(session, user);
  return user;
}

export function changeClientPassword(currentPassword, newPassword) {
  return request('/api/users/change-password', {
    method: 'POST',
    body: JSON.stringify({
      current_password: currentPassword,
      old_password: currentPassword,
      password: newPassword,
      new_password: newPassword,
    }),
  });
}

export async function clearClientSession() {
  accessToken = null;
  refreshToken = null;
  await Promise.all([
    SecureStore.deleteItemAsync(ACCESS_KEY),
    SecureStore.deleteItemAsync(REFRESH_KEY),
    SecureStore.deleteItemAsync(USER_KEY),
  ]);
}

export const getMonitoringDevices = () => request('/api/monitoring/devices');
export const claimUserPairing = token => request(`/api/mobile/pairings/${encodeURIComponent(token)}/claim-user`, { method: 'POST' });
export async function getClientAccessToken() {
  await request('/api/users/user/me');
  return accessToken;
}
export const getMonitoringDevice = fabric => request(`/api/monitoring/devices/${encodeURIComponent(fabric)}`);
export const getPanels = () => request('/api/panels/get_all_panels');
export const getAudit = fabric => request(`/api/monitoring/audit${fabric ? `?fabric_number=${encodeURIComponent(fabric)}` : ''}`);
export const runDeviceCommand = (fabric, type) => request(`/api/monitoring/devices/${encodeURIComponent(fabric)}/commands`, {
  method: 'POST',
  body: JSON.stringify({ type }),
});

export function authorizedImageSource(path) {
  if (!path) return null;
  const base = new URL(apiBase);
  const url = new URL(path, `${apiBase}/`);
  if (url.protocol === 'http:' && url.host === base.host && base.protocol === 'https:') url.protocol = 'https:';
  const trustedApi = url.origin === base.origin;
  const imageToken = trustedApi
    ? (accessToken || (url.pathname.startsWith('/api/mobile/accounts/') && getCachedMobileAccountAccessToken()))
    : null;
  return {
    uri: url.toString(),
    ...(imageToken ? { headers: { Authorization: `Bearer ${imageToken}` } } : {}),
  };
}

export const getApiBase = () => apiBase;

import * as SecureStore from 'expo-secure-store';
import { API_URL } from '../config';

const MOBILE_ACCOUNT_KEY = 'ipanel.mobile.account.v1';
const MOBILE_TOKEN_KEY = 'ipanel.mobile.account.token.v1';
let cachedToken = null;

function createAccountPayload(id) {
  const createdAt = new Date().toISOString();
  const suffix = id.slice(-8).toUpperCase();
  return {
    id,
    name: `Mobile ${suffix}`,
    username: `mobile_${suffix.toLowerCase()}`,
    role_name: 'Мобильный аккаунт',
    phone: '',
    isLocalAccount: true,
    created_at: createdAt,
  };
}

export async function getOrCreateMobileAccount() {
  const [stored, token] = await Promise.all([
    SecureStore.getItemAsync(MOBILE_ACCOUNT_KEY),
    SecureStore.getItemAsync(MOBILE_TOKEN_KEY),
  ]);
  if (stored && token) {
    try {
      const account = JSON.parse(stored);
      if (account.id) {
        cachedToken = token;
        return account;
      }
    } catch {
      // A malformed or legacy local profile cannot prove server ownership.
    }
  }

  const response = await fetch(`${API_URL}/api/mobile/accounts`, {
    method: 'POST',
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) throw new Error('Не удалось создать мобильный аккаунт');
  const registered = await response.json();
  if (!registered.id || !registered.token) throw new Error('Сервер не выдал доступ к аккаунту');
  const account = createAccountPayload(registered.id);
  await SecureStore.setItemAsync(MOBILE_TOKEN_KEY, registered.token);
  cachedToken = registered.token;
  await SecureStore.setItemAsync(MOBILE_ACCOUNT_KEY, JSON.stringify(account));
  return account;
}

export async function getMobileAccountAccessToken() {
  cachedToken ||= await SecureStore.getItemAsync(MOBILE_TOKEN_KEY);
  if (!cachedToken) throw new Error('Мобильный аккаунт не авторизован');
  return cachedToken;
}

export function getCachedMobileAccountAccessToken() {
  return cachedToken;
}

export async function clearMobileAccount() {
  cachedToken = null;
  await Promise.all([
    SecureStore.deleteItemAsync(MOBILE_ACCOUNT_KEY),
    SecureStore.deleteItemAsync(MOBILE_TOKEN_KEY),
  ]);
}

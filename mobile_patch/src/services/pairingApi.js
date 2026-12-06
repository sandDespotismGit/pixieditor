import { API_URL } from '../config';
import { manipulateAsync, SaveFormat } from 'expo-image-manipulator';
import { Platform } from 'react-native';
import { getMobileAccountAccessToken } from './mobileAccount';

async function accountHeaders() {
  return { Authorization: `Bearer ${await getMobileAccountAccessToken()}` };
}

function requestNativeMultipart(path, form, headers = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${API_URL}${path}`);
    xhr.setRequestHeader('Accept', 'application/json');
    Object.entries(headers).forEach(([name, value]) => xhr.setRequestHeader(name, value));
    xhr.onload = () => {
      let body = {};
      try { body = JSON.parse(xhr.responseText || '{}'); } catch { /* Keep the HTTP status below. */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body);
      else reject(new Error(body.detail || body.message || `Сервер вернул ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error('Не удалось загрузить фотографии'));
    xhr.send(form);
  });
}

async function request(path, options = {}) {
  const isFormData = typeof FormData !== 'undefined' && options.body instanceof FormData;
  const response = await fetch(`${API_URL}${path}`, {
    cache: 'no-store',
    ...options,
    headers: {
      Accept: 'application/json',
      ...(!isFormData ? { 'Content-Type': 'application/json' } : {}),
      'Cache-Control': 'no-cache',
      ...(options.headers || {}),
    },
  });

  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(body.detail || body.message || `Сервер вернул ${response.status}`);
  }
  return body;
}

export function createPairing(profile) {
  return request('/api/mobile/pairings', {
    method: 'POST',
    body: JSON.stringify({ ...profile, secure_poll: true }),
  });
}

export function getPairing(token, pollSecret) {
  return request(`/api/mobile/pairings/${encodeURIComponent(token)}?_=${Date.now()}`, {
    headers: { Authorization: `Bearer ${pollSecret}` },
  });
}

export async function claimMobilePairing(token, payload = {}) {
  return request(`/api/mobile/pairings/${encodeURIComponent(token)}/claim-mobile`, {
    method: 'POST',
    body: JSON.stringify(payload),
    headers: await accountHeaders(),
  });
}

export async function getMobileAccountDevices(accountId) {
  return request(`/api/mobile/accounts/${encodeURIComponent(accountId)}/devices`, {
    headers: await accountHeaders(),
  });
}

export async function saveMobileAccountTheme(accountId, fabricNumber, scene) {
  return request(`/api/mobile/accounts/${encodeURIComponent(accountId)}/devices/${encodeURIComponent(fabricNumber)}/theme`, {
    method: 'POST',
    body: JSON.stringify({ scene }),
    headers: await accountHeaders(),
  });
}

async function uploadSlideshow(path, scene, headers = {}) {
  const form = new FormData();
  form.append('caption', scene.caption || '');
  form.append('interval_seconds', String(scene.intervalSeconds || 5));
  const photos = Platform.OS === 'web' ? (scene.photos || []) : await Promise.all(
    (scene.photos || []).map(async photo => {
      const longestSide = Math.max(photo.width || 0, photo.height || 0);
      const resize = longestSide > 1920
        ? [{ resize: photo.width >= photo.height ? { width: 1920 } : { height: 1920 } }]
        : [];
      const image = await manipulateAsync(photo.uri, resize, { compress: 0.78, format: SaveFormat.JPEG });
      return { uri: image.uri, mimeType: 'image/jpeg' };
    }),
  );
  photos.forEach((photo, index) => {
    form.append('files', {
      uri: photo.uri,
      name: Platform.OS === 'web' ? (photo.fileName || `slide-${index + 1}.jpg`) : `slide-${index + 1}.jpg`,
      type: photo.mimeType || 'image/jpeg',
    });
  });
  if (Platform.OS !== 'web') return requestNativeMultipart(path, form, headers);
  return request(path, {
    method: 'POST',
    body: form,
    headers,
  });
}

export async function saveMobileSlideshow(accountId, fabricNumber, scene) {
  return uploadSlideshow(
    `/api/mobile/accounts/${encodeURIComponent(accountId)}/devices/${encodeURIComponent(fabricNumber)}/slideshow`,
    scene,
    await accountHeaders(),
  );
}

export function saveUserSlideshow(fabricNumber, scene, accessToken) {
  return uploadSlideshow(
    `/api/mobile/users/me/devices/${encodeURIComponent(fabricNumber)}/slideshow`,
    scene,
    { Authorization: `Bearer ${accessToken}` },
  );
}

export function sendHeartbeat(binding, state = {}) {
  return request(`/api/mobile/devices/${encodeURIComponent(binding.device_id)}/heartbeat`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${binding.device_token}` },
    body: JSON.stringify(state),
  });
}

export function getPendingDeviceCommand(binding) {
  return request(`/api/mobile/devices/${encodeURIComponent(binding.device_id)}/commands`, {
    headers: { Authorization: `Bearer ${binding.device_token}` },
  });
}

export function revokeDeviceBinding(binding) {
  return request(`/api/mobile/devices/${encodeURIComponent(binding.device_id)}/binding`, {
    method: 'DELETE',
    headers: { Authorization: `Bearer ${binding.device_token}` },
  });
}

export function sendDeviceScreenshot(binding, uri, requestId) {
  const form = new FormData();
  form.append('file', { uri, name: 'screen.jpg', type: 'image/jpeg' });
  if (requestId) form.append('request_id', requestId);
  return requestNativeMultipart(
    `/api/mobile/devices/${encodeURIComponent(binding.device_id)}/screenshot`,
    form,
    { Authorization: `Bearer ${binding.device_token}` },
  );
}

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator,
  Modal,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { CameraView, useCameraPermissions } from 'expo-camera';
import * as ImagePicker from 'expo-image-picker';
import { router, useLocalSearchParams } from 'expo-router';
import { AppScreen } from '../components/AppScreen';
import { PageReveal } from '../components/Motion';
import OnboardingTour, { tourSteps } from '../components/OnboardingTour';
import LoadableImage from '../components/LoadableImage';
import {
  authorizedImageSource,
  changeClientPassword,
  claimUserPairing,
  clearClientSession,
  getAudit,
  getClientAccessToken,
  getMonitoringDevice,
  getMonitoringDevices,
  getPanels,
  loginClient,
  restoreClientSession,
  runDeviceCommand,
} from '../services/clientApi';
import { getOrCreateMobileAccount } from '../services/mobileAccount';
import { defaultMobileScene, getMobileScene, keepPickedPhotos, saveMobileScene } from '../services/mobileContent';
import { claimMobilePairing, getMobileAccountDevices, saveMobileSlideshow, saveUserSlideshow } from '../services/pairingApi';
import { colors, fonts, shape, typeScale } from '../theme/tokens';

const tabs = [
  { id: 'dashboard', label: 'Главная', icon: 'grid-outline' },
  { id: 'devices', label: 'Устройства', icon: 'desktop-outline' },
  { id: 'monitoring', label: 'Мониторинг', icon: 'pulse-outline' },
  { id: 'content', label: 'Контент', icon: 'layers-outline' },
  { id: 'more', label: 'Ещё', icon: 'menu-outline' },
];

const filters = [
  { id: 'all', label: 'Все' },
  { id: 'online', label: 'Онлайн' },
  { id: 'offline', label: 'Офлайн' },
  { id: 'errors', label: 'Ошибки' },
];

const hiddenCommands = new Set(['reboot_panel', 'restart_agent', 'restart_remote_console', 'restart_remote_agent']);
const selectionKey = accountId => `ipanel.selected-screen.${accountId}`;
const tourKey = accountId => `ipanel.onboarding.v1.${accountId}`;
const screenshotStaleAfterMs = 5 * 60 * 1000;

const fmtDate = value => {
  if (!value) return 'Нет данных';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
};

const panelName = device => device?.name || device?.panel?.comment || device?.panel?.adress || `Панель ${device?.fabric_number || ''}`;
const metric = (value, suffix) => value === null || value === undefined || !Number.isFinite(Number(value)) ? '—' : `${Math.round(Number(value))}${suffix}`;

function extractPairToken(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  try {
    const parsed = new URL(raw);
    const queryToken = parsed.searchParams.get('token');
    if (queryToken) return queryToken.trim();
    const path = parsed.pathname.split('/').filter(Boolean);
    const pairIndex = path.findIndex(item => item === 'pair' || item === 'pairings');
    if (pairIndex >= 0 && path[pairIndex + 1]) return decodeURIComponent(path[pairIndex + 1]);
    if (parsed.protocol === 'ipanel:' && parsed.hostname === 'pair' && path[0]) return decodeURIComponent(path[0]);
  } catch {
    const tokenMatch = raw.match(/(?:token=|pairings\/|pair\/)([A-Za-z0-9._-]+)/);
    if (tokenMatch?.[1]) return decodeURIComponent(tokenMatch[1]);
  }
  return /^[A-Za-z0-9._-]{12,}$/.test(raw) ? raw : '';
}

export default function ClientScreen() {
  const params = useLocalSearchParams();
  const [booting, setBooting] = useState(true);
  const [bootError, setBootError] = useState('');
  const [user, setUser] = useState(null);
  const accountIdRef = useRef(null);
  const [tab, setTab] = useState('dashboard');
  const [devices, setDevices] = useState([]);
  const [panels, setPanels] = useState([]);
  const [audit, setAudit] = useState([]);
  const [detail, setDetail] = useState(null);
  const [selectedFabric, setSelectedFabric] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [commandLoading, setCommandLoading] = useState('');
  const [error, setError] = useState('');
  const [screenshot, setScreenshot] = useState(null);
  const [scannerVisible, setScannerVisible] = useState(false);
  const [tourVisible, setTourVisible] = useState(false);
  const [tourStep, setTourStep] = useState(0);
  const [tourArea, setTourArea] = useState({ width: 0, height: 0 });
  const [tourTarget, setTourTarget] = useState(null);
  const tourShellRef = useRef(null);
  const tourTargets = useRef({});
  const photoActionRef = useRef(null);
  const [scannedPairToken, setScannedPairToken] = useState('');
  const [handledPairToken, setHandledPairToken] = useState('');
  const routePairToken = Array.isArray(params.pairToken) ? params.pairToken[0] : params.pairToken;
  const scannedOrRouteToken = scannedPairToken || routePairToken;
  const pairToken = scannedOrRouteToken === handledPairToken ? '' : scannedOrRouteToken;

  const measureTourTarget = useCallback(() => {
    const node = tourTargets.current[tourSteps[tourStep]?.target];
    const shell = tourShellRef.current;
    if (!node || !shell) return;
    node.measureInWindow((x, y, width, height) => {
      shell.measureInWindow((shellX, shellY, shellWidth, shellHeight) => {
        const relativeX = x - shellX;
        const relativeY = y - shellY;
        if (width > 0 && height > 0 && width <= shellWidth / 2 && height <= 120
          && relativeX >= 0 && relativeY >= 0 && relativeX + width <= shellWidth + 1
          && relativeY + height <= shellHeight + 1) {
          setTourTarget({ x: relativeX, y: relativeY, width, height });
        } else {
          setTourTarget(null);
        }
      });
    });
  }, [tourStep]);

  useEffect(() => {
    if (!tourVisible) return undefined;
    const frame = requestAnimationFrame(measureTourTarget);
    return () => cancelAnimationFrame(frame);
  }, [tourVisible, tourStep, tab, measureTourTarget]);

  const changeTourStep = (nextStep, nextTab) => {
    setTourTarget(null);
    setTourStep(nextStep);
    setTab(nextTab);
  };
  const registerPhotoAction = useCallback(action => { photoActionRef.current = action; }, []);

  useEffect(() => {
    accountIdRef.current = user?.id;
  }, [user?.id]);

  useEffect(() => {
    if (!user?.id || pairToken) return;
    let active = true;
    AsyncStorage.getItem(tourKey(user.id)).then(done => {
      if (active && !done) { setTourStep(0); setTab('dashboard'); setTourVisible(true); }
    }).catch(() => {});
    return () => { active = false; };
  }, [user?.id, pairToken]);

  const finishTour = () => {
    setTourVisible(false);
    setTourTarget(null);
    if (user?.id) AsyncStorage.setItem(tourKey(user.id), 'done').catch(() => {});
  };

  useEffect(() => {
    restoreClientSession().then(async restored => {
      setUser(restored || await getOrCreateMobileAccount());
    }).catch(err => setBootError(err.message || 'Не удалось создать аккаунт')).finally(() => setBooting(false));
  }, []);

  const retryBoot = async () => {
    setBooting(true);
    setBootError('');
    try { setUser(await getOrCreateMobileAccount()); }
    catch (err) { setBootError(err.message || 'Не удалось создать аккаунт'); }
    finally { setBooting(false); }
  };

  useEffect(() => {
    if (!user?.id) return;
    let active = true;
    AsyncStorage.getItem(selectionKey(user.id)).then(value => {
      if (active) setSelectedFabric(value || null);
    }).catch(() => {});
    return () => { active = false; };
  }, [user?.id]);

  const selectScreen = useCallback(fabric => {
    setSelectedFabric(fabric);
    if (user?.id && fabric) AsyncStorage.setItem(selectionKey(user.id), fabric).catch(() => {});
  }, [user]);

  const loadData = useCallback(async (quiet = false) => {
    if (!user) return;
    if (user.isLocalAccount) {
      if (!quiet) setRefreshing(true);
      try {
        const result = await getMobileAccountDevices(user.id);
        if (accountIdRef.current !== user.id) return;
        const list = result.devices || [];
        setDevices(list);
        setPanels(result.panels || []);
        setSelectedFabric(current => current || (list.length === 1 ? list[0].fabric_number : null));
        setError('');
      } catch (requestError) {
        setError(requestError.message || 'Не удалось загрузить мобильные устройства');
      } finally {
        setRefreshing(false);
      }
      return;
    }
    if (!quiet) setRefreshing(true);
    const [deviceResult, panelResult, auditResult] = await Promise.allSettled([
      getMonitoringDevices(), getPanels(), getAudit(),
    ]);
    if (accountIdRef.current !== user.id) return;
    if (deviceResult.status === 'fulfilled') {
      const list = deviceResult.value?.devices || [];
      setDevices(list);
      setSelectedFabric(current => current || (list.length === 1 ? list[0].fabric_number : null));
      setError('');
    } else {
      setError(deviceResult.reason?.message || 'Мониторинг недоступен');
    }
    if (panelResult.status === 'fulfilled') setPanels(Array.isArray(panelResult.value) ? panelResult.value : panelResult.value?.panels || []);
    if (auditResult.status === 'fulfilled') setAudit(auditResult.value?.items || []);
    setRefreshing(false);
  }, [user]);

  useEffect(() => {
    if (!user) return undefined;
    const initial = setTimeout(() => loadData(), 0);
    const timer = setInterval(() => loadData(true), 15000);
    return () => { clearTimeout(initial); clearInterval(timer); };
  }, [user, loadData]);

  useEffect(() => {
    if (!user || user.isLocalAccount || !selectedFabric) return undefined;
    let active = true;
    const load = async () => {
      setLoadingDetail(true);
      try {
        const value = await getMonitoringDevice(selectedFabric);
        if (active) setDetail(value);
      } catch (requestError) {
        if (active) setError(requestError.message);
      } finally {
        if (active) setLoadingDetail(false);
      }
    };
    load();
    const timer = setInterval(load, 15000);
    return () => { active = false; clearInterval(timer); };
  }, [user, selectedFabric]);

  const logout = async () => {
    await clearClientSession();
    setUser(await getOrCreateMobileAccount());
    setDevices([]);
    setPanels([]);
    setDetail(null);
  };

  const switchAccount = async (username, password) => {
    const nextUser = await loginClient(username, password);
    setUser(nextUser);
    setDevices([]);
    setPanels([]);
    setDetail(null);
    setTab('dashboard');
  };

  const handleScannedToken = token => {
    setHandledPairToken('');
    setScannedPairToken(token);
    setTab('dashboard');
  };

  const executeCommand = async command => {
    if (!selectedFabric) return;
    setCommandLoading(command.type);
    try {
      await runDeviceCommand(selectedFabric, command.type);
      setDetail(await getMonitoringDevice(selectedFabric));
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setCommandLoading('');
    }
  };

  if (booting) return <LoadingScreen />;
  if (!user) return <AppScreen><View style={{ flex: 1, justifyContent: 'center', alignItems: 'center', padding: 24, gap: 16 }}><Text style={{ color: colors.ink, textAlign: 'center' }}>{bootError || 'Не удалось открыть аккаунт'}</Text><TouchableOpacity accessibilityRole="button" onPress={retryBoot}><Text style={{ color: colors.cyan }}>Повторить</Text></TouchableOpacity></View></AppScreen>;

  const content = {
    dashboard: <Dashboard user={user} devices={devices} panels={panels} audit={audit} onOpenDevice={fabric => { selectScreen(fabric); setTab('monitoring'); }} onOpenDevices={() => setTab('devices')} onScan={() => setScannerVisible(true)} />,
    devices: <DevicesScreen devices={devices} panels={panels} onOpen={fabric => { selectScreen(fabric); setTab('monitoring'); }} onScan={() => setScannerVisible(true)} />,
    monitoring: <MonitoringScreen devices={devices} selectedFabric={selectedFabric} onSelect={selectScreen} detail={detail} loading={loadingDetail} onCommand={executeCommand} commandLoading={commandLoading} onScreenshot={setScreenshot} onRefresh={() => loadData(true)} />,
    content: <ContentScreen panels={panels} devices={devices} user={user} selectedFabric={selectedFabric} onSelect={selectScreen} photoButtonRef={element => { tourTargets.current.photo = element; }} onRegisterPhotoAction={registerPhotoAction} />,
    more: <MoreScreen user={user} audit={audit} onLogout={logout} onSwitchAccount={switchAccount} onChangePassword={changeClientPassword} onShowTour={() => { setTourStep(0); setTab('dashboard'); setTourVisible(true); }} />,
  }[tab];

  return (
    <AppScreen padded={false}>
      <View ref={tourShellRef} collapsable={false} style={styles.shell} onLayout={event => setTourArea(event.nativeEvent.layout)}>
        <View style={styles.appHeader}>
          <TouchableOpacity accessibilityLabel="Назад" style={styles.headerIcon} onPress={() => router.back()}>
            <Ionicons name="chevron-back" size={20} color={colors.ink} />
          </TouchableOpacity>
          <View style={styles.brandMark}><Text style={styles.brandMarkText}>I</Text></View>
          <View style={styles.headerCopy}>
            <Text style={styles.brand}>I-PANEL</Text>
            <Text style={styles.headerSubtitle}>{tabs.find(item => item.id === tab)?.label}</Text>
          </View>
          <TouchableOpacity ref={element => { tourTargets.current.scan = element; }} accessibilityLabel="Сканировать QR" style={styles.headerIcon} onPress={() => setScannerVisible(true)}>
            <Ionicons name="scan-outline" size={19} color={colors.ink} />
          </TouchableOpacity>
          <TouchableOpacity accessibilityLabel="Обновить" style={styles.headerIcon} onPress={() => loadData()}>
            <Ionicons name="refresh" size={19} color={colors.interactive} />
          </TouchableOpacity>
        </View>

        {error ? (
          <TouchableOpacity style={styles.errorBanner} onPress={() => setError('')}>
            <Ionicons name="alert-circle-outline" size={18} color={colors.orange} />
            <Text style={styles.errorBannerText} numberOfLines={2}>{error}</Text>
            <Ionicons name="close" size={17} color={colors.textMuted} />
          </TouchableOpacity>
        ) : null}

        <ScrollView
          style={styles.page}
          contentContainerStyle={styles.pageContent}
          showsVerticalScrollIndicator={false}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => loadData()} tintColor={colors.lime} colors={[colors.lime]} />}
        >
          {pairToken ? <PairingClaimCard token={pairToken} user={user} onDone={() => { setHandledPairToken(pairToken); setScannedPairToken(''); loadData(true); setTab('devices'); }} /> : null}
          <PageReveal key={tab}>{content}</PageReveal>
        </ScrollView>

        <View style={styles.tabBar}>
          {tabs.map(item => {
            const active = tab === item.id;
            return (
              <TouchableOpacity key={item.id} ref={element => { tourTargets.current[item.id] = element; }} style={styles.tabItem} onPress={() => setTab(item.id)}>
                <View style={[styles.tabIconWrap, active && styles.tabIconWrapActive]}>
                  <Ionicons name={active ? item.icon.replace('-outline', '') : item.icon} size={20} color={active ? colors.interactive : colors.textMuted} />
                </View>
                <Text style={[styles.tabLabel, active && styles.tabLabelActive]} numberOfLines={1}>{item.label}</Text>
              </TouchableOpacity>
            );
          })}
        </View>
        <OnboardingTour visible={tourVisible} step={tourStep} target={tourTarget} area={tourArea} onStepChange={changeTourStep} onFinish={finishTour} onScan={() => setScannerVisible(true)} onPhoto={() => photoActionRef.current?.()} />
      </View>

      <Modal visible={Boolean(screenshot)} transparent animationType="fade" onRequestClose={() => setScreenshot(null)}>
        <View style={styles.modalBackdrop}>
          <View style={styles.previewModal}>
            <View style={styles.previewHeader}>
              <View><Text style={styles.sectionTitle}>Скриншот панели</Text><Text style={styles.sectionMeta}>{fmtDate(screenshot?.timestamp)}</Text></View>
              <TouchableOpacity style={styles.headerIcon} onPress={() => setScreenshot(null)}><Ionicons name="close" size={21} color={colors.ink} /></TouchableOpacity>
            </View>
            {screenshot?.url ? <LoadableImage key={screenshot.url} source={authorizedImageSource(screenshot.url)} resizeMode="contain" style={styles.previewImage} unavailableText="Не удалось загрузить снимок" onRetry={() => loadData(true)} /> : null}
          </View>
        </View>
      </Modal>
      {scannerVisible ? <QrScannerModal onClose={() => setScannerVisible(false)} onToken={handleScannedToken} /> : null}
    </AppScreen>
  );
}

function PairingClaimCard({ token, user, onDone }) {
  const [status, setStatus] = useState('idle');
  const [message, setMessage] = useState('Новое устройство готово к добавлению в мобильный аккаунт.');
  const attemptedToken = useRef('');

  const claim = useCallback(async () => {
    setStatus('loading');
    setMessage('Подключаем устройство и запускаем плеер...');
    try {
      const result = user.isLocalAccount
        ? await claimMobilePairing(token, { mobile_account_id: user.id, mobile_account_name: user.name })
        : await claimUserPairing(token);
      setStatus('done');
      setMessage(`Устройство ${result.fabric_number || result.device_id} привязано на сервере. Проверьте показ в мониторинге.`);
      onDone?.();
    } catch (requestError) {
      setStatus('error');
      setMessage(requestError.message || 'Не удалось привязать устройство');
    }
  }, [onDone, token, user.id, user.name, user.isLocalAccount]);

  useEffect(() => {
    if (!token || attemptedToken.current === token) return;
    attemptedToken.current = token;
    claim();
  }, [claim, token]);

  return (
    <View style={styles.pairCard}>
      <View style={styles.pairIcon}><Ionicons name="qr-code-outline" size={23} color={colors.violetBright} /></View>
      <View style={styles.flex}>
        <Text style={styles.pairTitle}>Подключение первого устройства</Text>
        <Text style={styles.pairText}>{message}</Text>
      </View>
      <TouchableOpacity disabled={status !== 'error'} style={[styles.pairButton, status === 'done' && styles.pairButtonDone]} onPress={claim}>
        {status === 'loading' || status === 'idle' ? <ActivityIndicator color={colors.ink} /> : <Text style={styles.pairButtonText}>{status === 'done' ? 'Готово' : 'Повторить'}</Text>}
      </TouchableOpacity>
    </View>
  );
}

function Dashboard({ user, devices, panels, audit, onOpenDevice, onOpenDevices, onScan }) {
  const online = devices.filter(item => item.online).length;
  const problems = devices.filter(item => !item.online || item.last_error);
  const pendingPanels = panels.filter(panel => !devices.some(device => device.fabric_number === panel.fabric_number));
  const isEmptyLocal = user?.isLocalAccount && !devices.length && !panels.length;
  return (
    <View>
      <PageHeading title="Состояние системы" subtitle={user?.isLocalAccount ? 'Мобильный аккаунт создан автоматически' : 'Данные обновляются каждые 15 секунд'} />
      {isEmptyLocal ? <FirstDeviceGuide onOpenDevices={onOpenDevices} onScan={onScan} /> : null}
      <View style={styles.metricsGrid}>
        <MetricBox label="Устройства" value={devices.length || panels.length} color={colors.cyan} icon="desktop-outline" />
        <MetricBox label="Онлайн" value={online} color={colors.green} icon="checkmark-circle-outline" />
        <MetricBox label="Требуют внимания" value={problems.length + pendingPanels.length} color={problems.length + pendingPanels.length ? colors.orange : colors.green} icon="warning-outline" />
        <MetricBox label="Контент" value={panels.length} color={colors.violetBright} icon="layers-outline" />
      </View>
      <SectionHeader title="Требуют внимания" meta={`${problems.length + pendingPanels.length}`} />
      {problems.slice(0, 5).map(device => <DeviceRow key={device.fabric_number || device.id} device={device} onPress={() => onOpenDevice(device.fabric_number)} />)}
      {pendingPanels.slice(0, Math.max(0, 5 - problems.length)).map(panel => <View key={panel.panel_id || panel.fabric_number} style={styles.deviceRow}><Ionicons name="time-outline" size={18} color={colors.orange} /><View style={styles.flex}><Text style={styles.rowTitle}>{panel.comment || panel.adress || panel.fabric_number}</Text><Text style={styles.rowMeta}>Нет данных мониторинга · {panel.fabric_number}</Text></View></View>)}
      {!problems.length && !pendingPanels.length ? <EmptyState icon="checkmark-circle-outline" title="Все устройства работают" /> : null}
      <SectionHeader title="Последние действия" meta={`${audit.length}`} />
      <View style={styles.listSurface}>
        {audit.slice(0, 5).map((item, index) => <AuditRow key={item.id || index} item={item} last={index === Math.min(4, audit.length - 1)} />)}
        {!audit.length ? <Text style={styles.emptyInline}>История пока пуста</Text> : null}
      </View>
    </View>
  );
}

function FirstDeviceGuide({ onOpenDevices, onScan }) {
  return (
    <View style={styles.guideCard}>
      <Text style={styles.guideEyebrow}>ПЕРВЫЙ ШАГ  /  01</Text>
      <View style={styles.guideHeader}>
        <View style={styles.guideIcon}><Ionicons name="phone-portrait-outline" size={22} color={colors.ink} /></View>
        <View style={styles.flex}>
          <Text style={styles.guideTitle}>Добавьте первый экран</Text>
          <Text style={styles.guideText}>На устройстве показа откройте I-PANEL и выберите «Использовать как экран». Здесь нажмите «Сканировать QR» и наведите камеру на код.</Text>
        </View>
      </View>
      <View style={styles.guideSteps}>
        <GuideStep number="1" text="Экран: «Подключить экран»" />
        <GuideStep number="2" text="Телефон клиента: сканировать QR внутри I-PANEL Mobile" />
        <GuideStep number="3" text="Номер будет в формате 20000007" />
      </View>
      <View style={styles.guideActions}>
        <TouchableOpacity style={styles.guideButton} onPress={onScan}><Ionicons name="scan-outline" size={16} color={colors.ink} /><Text style={styles.guideButtonText}>Сканировать QR</Text></TouchableOpacity>
        <TouchableOpacity style={styles.guideButtonSecondary} onPress={onOpenDevices}><Text style={styles.guideButtonSecondaryText}>Устройства</Text><Ionicons name="chevron-forward" size={16} color={colors.violetBright} /></TouchableOpacity>
      </View>
    </View>
  );
}

function GuideStep({ number, text }) {
  return <View style={styles.guideStep}><Text style={styles.guideStepNumber}>{number}</Text><Text style={styles.guideStepText}>{text}</Text></View>;
}

function DevicesScreen({ devices, panels, onOpen, onScan }) {
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState('all');
  const filtered = useMemo(() => devices.filter(device => {
    if (filter === 'online' && !device.online) return false;
    if (filter === 'offline' && device.online) return false;
    if (filter === 'errors' && !device.last_error) return false;
    return `${panelName(device)} ${device.fabric_number || ''} ${device.panel?.adress || ''}`.toLowerCase().includes(query.trim().toLowerCase());
  }), [devices, filter, query]);
  const pendingPanels = panels.filter(panel => !devices.some(device => device.fabric_number === panel.fabric_number) && `${panel.comment || ''} ${panel.adress || ''} ${panel.fabric_number || ''}`.toLowerCase().includes(query.trim().toLowerCase()));
  return (
    <View>
      <PageHeading title="Устройства" subtitle={`${filtered.length} в мониторинге · ${pendingPanels.length} без данных`} />
      <TouchableOpacity style={styles.scanWideButton} onPress={onScan}><Ionicons name="scan-outline" size={18} color={colors.ink} /><Text style={styles.scanWideButtonText}>Сканировать QR экрана</Text></TouchableOpacity>
      <View style={styles.searchBox}><Ionicons name="search" size={18} color={colors.textMuted} /><TextInput style={styles.searchInput} value={query} onChangeText={setQuery} placeholder="Название, адрес или номер" placeholderTextColor="#66677A" /></View>
      <View style={styles.segmented}>{filters.map(item => <TouchableOpacity key={item.id} onPress={() => setFilter(item.id)} style={[styles.segment, filter === item.id && styles.segmentActive]}><Text style={[styles.segmentText, filter === item.id && styles.segmentTextActive]}>{item.label}</Text></TouchableOpacity>)}</View>
      <View style={styles.deviceList}>{filtered.map(device => <DeviceRow key={device.fabric_number || device.id} device={device} onPress={() => onOpen(device.fabric_number)} />)}</View>
      {pendingPanels.length && filter === 'all' ? <View style={styles.deviceList}>{pendingPanels.map(panel => <View key={panel.panel_id || panel.fabric_number} style={styles.deviceRow}><Ionicons name="time-outline" size={18} color={colors.orange} /><View style={styles.flex}><Text style={styles.rowTitle}>{panel.comment || panel.adress || panel.fabric_number}</Text><Text style={styles.rowMeta}>{panel.fabric_number} · нет данных мониторинга</Text></View></View>)}</View> : null}
      {!filtered.length && !(pendingPanels.length && filter === 'all') ? <EmptyState icon="search-outline" title="Устройства не найдены" /> : null}
    </View>
  );
}

function MonitoringScreen({ devices, selectedFabric, onSelect, detail, loading, onCommand, commandLoading, onScreenshot, onRefresh }) {
  const [showTechnical, setShowTechnical] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);
  const matchingDetail = detail?.device?.fabric_number === selectedFabric ? detail : null;
  const selected = matchingDetail?.device || devices.find(item => item.fabric_number === selectedFabric);
  const latestShot = matchingDetail?.screenshots?.[0] || (selected?.last_screenshot_url ? { url: selected.last_screenshot_url, timestamp: selected.last_screenshot_at } : null);
  const capturedAt = latestShot?.timestamp ? new Date(latestShot.timestamp).getTime() : NaN;
  const staleShot = Boolean(latestShot?.url) && (!Number.isFinite(capturedAt) || now - capturedAt > screenshotStaleAfterMs);
  const shotStatus = !latestShot?.url ? 'Снимка нет' : staleShot ? 'Снимок устарел' : 'Последний снимок';
  const commands = (matchingDetail?.commands || []).filter(item => !hiddenCommands.has(item.type));
  return (
    <View>
      <PageHeading title="Мониторинг" subtitle="Телеметрия и управление" />
      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.deviceChips}>
        {devices.map(device => {
          const active = selectedFabric === device.fabric_number;
          return <TouchableOpacity key={device.fabric_number || device.id} style={[styles.deviceChip, active && styles.deviceChipActive]} onPress={() => onSelect(device.fabric_number)}><StatusDot online={device.online} error={device.last_error} /><Text style={[styles.deviceChipText, active && styles.deviceChipTextActive]} numberOfLines={1}>{panelName(device)}</Text></TouchableOpacity>;
        })}
      </ScrollView>
      {loading && !selected ? <ActivityIndicator style={styles.loader} color={colors.violetBright} /> : null}
      {!selectedFabric && devices.length ? <EmptyState icon="hand-left-outline" title="Выберите экран для мониторинга" /> : null}
      {selectedFabric && !selected && !loading ? <EmptyState icon="alert-circle-outline" title="Выбранный экран больше не доступен" /> : null}
      {selected ? (
        <>
          <View style={styles.monitorTitleRow}>
            <View style={styles.flex}><Text style={styles.monitorTitle}>{panelName(selected)}</Text><Text style={styles.sectionMeta}>{selected.fabric_number} · {selected.panel?.adress || 'Адрес не указан'}</Text><Text style={styles.monitorMeta}>Последний контакт: {fmtDate(selected.last_seen)}</Text></View>
            <StatusPill online={selected.online} error={selected.last_error} />
          </View>
          <TouchableOpacity activeOpacity={0.8} style={styles.screenshotSurface} onPress={() => latestShot && onScreenshot(latestShot)}>
            {latestShot?.url ? <LoadableImage key={latestShot.url} source={authorizedImageSource(latestShot.url)} style={styles.screenshotImage} resizeMode="contain" unavailableText="Не удалось загрузить снимок" onRetry={onRefresh} /> : <EmptyState compact icon="image-outline" title="Скриншота пока нет" />}
            {latestShot?.url ? <View style={styles.screenshotFooter}><Text style={styles.screenshotTime}>{shotStatus} · снят {fmtDate(latestShot.timestamp)}</Text><Ionicons name="expand-outline" size={18} color={colors.white} /></View> : null}
          </TouchableOpacity>
          {!selected.online ? <Text style={styles.monitorWarning}>Нет связи с экраном. Последний снимок может не отражать текущий показ.</Text> : staleShot ? <Text style={styles.monitorWarning}>Снимок устарел. Дождитесь нового кадра или обновите экран.</Text> : null}
          <TouchableOpacity onPress={() => setShowTechnical(value => !value)} style={styles.technicalToggle}><Text style={styles.sectionTitle}>Технические показатели</Text><Ionicons name={showTechnical ? 'chevron-up' : 'chevron-down'} size={18} color={colors.textMuted} /></TouchableOpacity>
          {showTechnical ? <>
          <View style={styles.metricsGridThree}>
            <MetricBox compact label="CPU" value={metric(selected.cpu_load, '%')} color={colors.cyan} />
            <MetricBox compact label="Температура" value={metric(selected.temperature, '°')} color={selected.temperature == null ? colors.textMuted : Number(selected.temperature) >= 75 ? colors.red : colors.green} />
            <MetricBox compact label="Диск" value={metric(selected.disk_usage, '%')} color={colors.violetBright} />
          </View>
          <View style={styles.metricsGridThree}>
            <MetricBox compact label="ОЗУ" value={metric(selected.hardware_info?.memory_usage, '%')} color={colors.cyan} />
            <MetricBox compact label="ОЗУ всего" value={selected.hardware_info?.memory_total_gb != null ? `${selected.hardware_info.memory_total_gb} ГБ` : '—'} color={colors.cyan} />
            <MetricBox compact label="Батарея" value={metric(selected.hardware_info?.battery_percent, '%')} color={colors.green} />
          </View>
          </> : null}
          {commands.length ? <><SectionHeader title="Команды" /><View style={styles.commandGrid}>{commands.map(command => <TouchableOpacity disabled={Boolean(commandLoading)} key={command.type} style={styles.commandButton} onPress={() => onCommand(command)}>{commandLoading === command.type ? <ActivityIndicator color={colors.violetBright} /> : <Ionicons name={command.type === 'screenshot' ? 'camera-outline' : command.type === 'check_status' ? 'pulse-outline' : 'refresh-outline'} size={20} color={colors.violetBright} />}<Text style={styles.commandText}>{command.label}</Text></TouchableOpacity>)}</View></> : null}
          <SectionHeader title="Ошибки" meta={`${matchingDetail?.errors?.length || 0}`} />
          <View style={styles.listSurface}>{matchingDetail?.errors?.slice(0, 8).map((item, index) => <EventRow key={`${item.timestamp}-${index}`} icon="warning-outline" color={colors.red} title={item.message} meta={fmtDate(item.timestamp)} last={index === Math.min(7, matchingDetail.errors.length - 1)} />)}{!matchingDetail?.errors?.length ? <Text style={styles.emptyInline}>Активных ошибок нет</Text> : null}</View>
          <SectionHeader title="Журнал" meta={`${matchingDetail?.logs?.length || 0}`} />
          <View style={styles.listSurface}>{matchingDetail?.logs?.slice(0, 10).map((item, index) => <EventRow key={`${item.timestamp}-${index}`} icon="terminal-outline" color={colors.cyan} title={item.text} meta={`${item.type || 'log'} · ${fmtDate(item.timestamp)}`} last={index === Math.min(9, matchingDetail.logs.length - 1)} />)}{!matchingDetail?.logs?.length ? <Text style={styles.emptyInline}>Записей пока нет</Text> : null}</View>
        </>
      ) : !devices.length ? <EmptyState icon="desktop-outline" title="Нет доступных устройств" /> : null}
    </View>
  );
}

function ContentScreen({ panels, devices, user, selectedFabric, onSelect, photoButtonRef, onRegisterPhotoAction }) {
  const [query, setQuery] = useState('');
  const [scene, setScene] = useState(defaultMobileScene);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const publishing = useRef(false);

  useEffect(() => {
    getMobileScene().then(setScene);
  }, []);

  const filtered = panels.filter(panel => `${panel.comment || ''} ${panel.adress || ''} ${panel.fabric_number || ''}`.toLowerCase().includes(query.toLowerCase()));
  const selectedTarget = devices.some(item => item.fabric_number === selectedFabric) ? selectedFabric : null;
  const pickPhotos = useCallback(async () => {
    if (scene.photos.length >= 12) {
      setSaveError('Можно добавить не больше 12 фотографий. Удалите одну, чтобы выбрать другую.');
      return;
    }
    try {
      const result = await ImagePicker.launchImageLibraryAsync({
        mediaTypes: ['images'],
        allowsMultipleSelection: true,
        selectionLimit: Math.max(1, 12 - scene.photos.length),
        quality: 0.78,
      });
      if (!result.canceled) {
        const photos = await keepPickedPhotos(result.assets);
        setSaved(false);
        setSaveError('');
        setScene(current => ({ ...current, photos: [...current.photos, ...photos].slice(0, 12) }));
      }
    } catch (photoError) {
      setSaveError(photoError.message || 'Не удалось сохранить фотографии');
    }
  }, [scene.photos.length]);
  useEffect(() => {
    onRegisterPhotoAction(pickPhotos);
    return () => onRegisterPhotoAction(null);
  }, [onRegisterPhotoAction, pickPhotos]);
  const removePhoto = index => {
    setSaved(false);
    setScene(current => ({ ...current, photos: current.photos.filter((_, photoIndex) => photoIndex !== index) }));
  };
  const persist = async () => {
    if (publishing.current) return;
    publishing.current = true;
    setSaving(true);
    setSaveError('');
    try {
      const next = await saveMobileScene(scene);
      setScene(next);
      if (!selectedTarget) throw new Error('Выберите конкретный экран для публикации');
      if (!next.photos.length) throw new Error('Добавьте хотя бы одну фотографию');
      if (user?.isLocalAccount) await saveMobileSlideshow(user.id, selectedTarget, next);
      else {
        const token = await getClientAccessToken();
        if (!token) throw new Error('Сессия истекла. Войдите в аккаунт ещё раз.');
        await saveUserSlideshow(selectedTarget, next, token);
      }
      setSaved(true);
    } catch (requestError) {
      setSaved(false);
      setSaveError(requestError.message || 'Не удалось применить тему');
    } finally {
      setSaving(false);
      publishing.current = false;
    }
  };

  return (
    <View>
      <PageHeading title="Контент" subtitle="Быстрое слайд-шоу для выбранного экрана" />
      <View style={styles.editorSurface}>
        <View style={styles.editorPreview}>
          <View style={styles.wallpaperPreview}>
            {scene.photos[0]?.uri ? <LoadableImage key={scene.photos[0].uri} source={{ uri: scene.photos[0].uri }} style={styles.slideshowPreviewImage} unavailableText="Фото недоступно — выберите снова" /> : <TouchableOpacity accessibilityRole="button" accessibilityLabel="Добавить фотографии" activeOpacity={0.82} onPress={pickPhotos} style={styles.slideshowEmpty}><Ionicons name="add-circle-outline" size={38} color={colors.interactive} /><Text style={styles.slideshowEmptyText}>Добавить фотографии</Text><Text style={styles.slideshowEmptyHint}>Нажмите, чтобы выбрать</Text></TouchableOpacity>}
            {scene.caption ? <Text style={styles.previewCaption} numberOfLines={3}>{scene.caption}</Text> : null}
          </View>
        </View>
        <View style={styles.editorControls}>
          <Text style={styles.editorTitle}>Слайд-шоу</Text>
          <SectionHeader title="Экран" compact />
          <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.deviceChips}>
            {devices.map(device => {
              const active = selectedTarget === device.fabric_number;
              return <TouchableOpacity key={device.fabric_number} style={[styles.deviceChip, active && styles.deviceChipActive]} onPress={() => { setSaved(false); onSelect(device.fabric_number); }}><StatusDot online={device.online} error={device.last_error} /><Text style={[styles.deviceChipText, active && styles.deviceChipTextActive]} numberOfLines={1}>{panelName(device)}</Text></TouchableOpacity>;
            })}
          </ScrollView>
          <Text style={styles.targetHint}>{selectedTarget ? `Получатель: ${panelName(devices.find(item => item.fabric_number === selectedTarget))} · ${selectedTarget}` : 'Выберите экран выше. Другие экраны не изменятся.'}</Text>
          <TextInput value={scene.caption} onChangeText={caption => { setSaved(false); setScene(current => ({ ...current, caption })); }} style={styles.input} placeholder="Надпись на экране" placeholderTextColor="#66677A" />
          <View style={styles.photoActions}><TouchableOpacity ref={photoButtonRef} style={styles.addPhotosButton} onPress={pickPhotos}><Ionicons name="images-outline" size={19} color={colors.ink} /><Text style={styles.addPhotosText}>Добавить фото</Text></TouchableOpacity><Text style={styles.photoCount}>{scene.photos.length}/12</Text></View>
          {scene.photos.length ? <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.photoStrip}>{scene.photos.map((photo, index) => <View key={`${photo.uri}-${index}`} style={styles.photoThumbWrap}><LoadableImage source={{ uri: photo.uri }} style={styles.photoThumb} unavailableText="Фото недоступно" /><TouchableOpacity accessibilityLabel={`Удалить фото ${index + 1}`} style={styles.removePhoto} onPress={() => removePhoto(index)}><Ionicons name="close" size={14} color={colors.white} /></TouchableOpacity></View>)}</ScrollView> : null}
          <SectionHeader title="Интервал" compact />
          <View style={styles.intervalControl}>{[3, 5, 10].map(seconds => <TouchableOpacity key={seconds} style={[styles.intervalOption, scene.intervalSeconds === seconds && styles.intervalOptionActive]} onPress={() => { setSaved(false); setScene(current => ({ ...current, intervalSeconds: seconds })); }}><Text style={[styles.intervalText, scene.intervalSeconds === seconds && styles.intervalTextActive]}>{seconds} сек</Text></TouchableOpacity>)}</View>
          {saveError ? <Text style={styles.editorError}>{saveError}</Text> : null}
          {!scene.photos.length ? <Text style={styles.targetHint}>Добавьте хотя бы одно фото, чтобы отправить слайд-шоу.</Text> : null}
          {saved ? <Text style={styles.sentHint}>Отправлено на сервер. Проверьте последний снимок экрана в мониторинге.</Text> : null}
          <TouchableOpacity disabled={saving || !selectedTarget || !scene.photos.length} style={[styles.saveSceneButton, (!selectedTarget || !scene.photos.length || saving) && styles.buttonDisabled]} onPress={persist}>{saving ? <ActivityIndicator color={colors.ink} /> : <><Ionicons name="cloud-upload-outline" size={19} color={colors.ink} /><Text style={styles.saveSceneText}>{saved ? 'Отправить ещё раз' : 'Отправить на экран'}</Text></>}</TouchableOpacity>
        </View>
      </View>
      <View style={styles.searchBox}><Ionicons name="search" size={18} color={colors.textMuted} /><TextInput style={styles.searchInput} value={query} onChangeText={setQuery} placeholder="Найти панель" placeholderTextColor="#66677A" /></View>
      <View style={[styles.listSurface, styles.contentList]}>
        {filtered.map((panel, index) => (
          <View key={panel.panel_id || panel.fabric_number || index} style={[styles.contentRow, index < filtered.length - 1 && styles.rowDivider]}>
            <View style={styles.contentIcon}><Ionicons name="layers-outline" size={20} color={colors.violetBright} /></View>
            <View style={styles.flex}><Text style={styles.rowTitle}>{panel.comment || panel.adress || `Панель ${panel.panel_id}`}</Text><Text style={styles.rowMeta}>{panel.fabric_number || 'Без номера'} · тема {panel.theme_id || 'не назначена'}</Text></View>
            <Ionicons name="chevron-forward" size={17} color={colors.textMuted} />
          </View>
        ))}
        {!filtered.length ? <Text style={styles.emptyInline}>Панели не найдены</Text> : null}
      </View>
    </View>
  );
}

function MoreScreen({ user, audit, onLogout, onSwitchAccount, onChangePassword, onShowTour }) {
  const alerts = audit.filter(item => item.result === 'failed').length;
  const [accountMode, setAccountMode] = useState(null);
  return (
    <View>
      <PageHeading title="Аккаунт" subtitle={user.role_name || 'Клиент'} />
      <View style={styles.profileRow}><View style={styles.avatar}><Text style={styles.avatarText}>{String(user.name || user.username || 'I').slice(0, 1).toUpperCase()}</Text></View><View style={styles.flex}><Text style={styles.profileName}>{user.name || user.username}</Text><Text style={styles.rowMeta}>{user.username} · {user.phone || 'телефон не указан'}</Text></View></View>
      <SectionHeader title="Доступ" />
      {user.isLocalAccount ? <Text style={styles.accountHint}>Это автоматический профиль этого телефона. Для доступа к тем же экранам с компьютера войдите в свой аккаунт I-PANEL перед сканированием QR.</Text> : null}
      <View style={styles.accountActions}>
        <TouchableOpacity style={styles.accountAction} onPress={onShowTour}><Ionicons name="help-circle-outline" size={20} color={colors.violetBright} /><Text style={styles.accountActionText}>Как пользоваться приложением</Text><Ionicons name="chevron-forward" size={17} color={colors.textMuted} /></TouchableOpacity>
        <TouchableOpacity style={styles.accountAction} onPress={() => setAccountMode('switch')}><Ionicons name="person-circle-outline" size={20} color={colors.violetBright} /><Text style={styles.accountActionText}>Сменить аккаунт</Text><Ionicons name="chevron-forward" size={17} color={colors.textMuted} /></TouchableOpacity>
        {!user.isLocalAccount ? <TouchableOpacity style={styles.accountAction} onPress={() => setAccountMode('password')}><Ionicons name="key-outline" size={20} color={colors.cyan} /><Text style={styles.accountActionText}>Сменить пароль</Text><Ionicons name="chevron-forward" size={17} color={colors.textMuted} /></TouchableOpacity> : null}
      </View>
      <SectionHeader title="Уведомления" />
      <View style={styles.listSurface}><EventRow icon="notifications-outline" color={alerts ? colors.orange : colors.green} title={alerts ? `События с ошибками: ${alerts}` : 'Критических уведомлений нет'} meta="Мониторинг ваших устройств" last /></View>
      {!user.isLocalAccount ? <TouchableOpacity style={styles.logoutButton} onPress={onLogout}><Ionicons name="log-out-outline" size={20} color={colors.red} /><Text style={styles.logoutText}>Выйти из аккаунта</Text></TouchableOpacity> : null}
      {accountMode ? <AccountModal mode={accountMode} user={user} onClose={() => setAccountMode(null)} onSwitchAccount={onSwitchAccount} onChangePassword={onChangePassword} /> : null}
    </View>
  );
}

function QrScannerModal({ onClose, onToken }) {
  const [permission, requestPermission] = useCameraPermissions();
  const [scanned, setScanned] = useState(false);
  const [message, setMessage] = useState('Наведите камеру на QR-код экрана.');

  const handleBarcode = event => {
    if (scanned) return;
    const token = extractPairToken(event?.data);
    if (!token) {
      setScanned(true);
      setMessage('Это не QR-код подключения I-PANEL.');
      setTimeout(() => setScanned(false), 1200);
      return;
    }
    setScanned(true);
    onToken(token);
    onClose();
  };

  return (
    <Modal visible animationType="slide" onRequestClose={onClose}>
      <View style={styles.scannerShell}>
        <View style={styles.scannerHeader}>
          <View><Text style={styles.scannerTitle}>Сканировать QR</Text><Text style={styles.scannerSubtitle}>Без браузера, прямо внутри приложения</Text></View>
          <TouchableOpacity style={styles.headerIcon} onPress={onClose}><Ionicons name="close" size={21} color={colors.ink} /></TouchableOpacity>
        </View>
        {permission?.granted ? (
          <View style={styles.scannerBody}>
            <CameraView style={styles.scannerCamera} facing="back" barcodeScannerSettings={{ barcodeTypes: ['qr'] }} onBarcodeScanned={scanned ? undefined : handleBarcode} />
            <View pointerEvents="none" style={styles.scannerOverlay}>
              <View style={styles.scannerFrame} />
              <Text style={styles.scannerMessage}>{message}</Text>
            </View>
          </View>
        ) : (
          <View style={styles.scannerPermission}>
            <Ionicons name="camera-outline" size={42} color={colors.violetBright} />
            <Text style={styles.scannerTitle}>Нужен доступ к камере</Text>
            <Text style={styles.scannerPermissionMessage}>Камера используется только для QR-кода подключения экрана.</Text>
            <TouchableOpacity style={styles.scanWideButton} onPress={requestPermission}><Ionicons name="camera-outline" size={18} color={colors.ink} /><Text style={styles.scanWideButtonText}>Разрешить камеру</Text></TouchableOpacity>
          </View>
        )}
      </View>
    </Modal>
  );
}

function AccountModal({ mode, user, onClose, onSwitchAccount, onChangePassword }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [oldPassword, setOldPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [status, setStatus] = useState('idle');
  const [message, setMessage] = useState('');

  const submitSwitch = async () => {
    setStatus('loading');
    setMessage('Входим в аккаунт...');
    try {
      await onSwitchAccount(username, password);
      setStatus('done');
      onClose();
    } catch (requestError) {
      setStatus('error');
      setMessage(requestError.message || 'Не удалось войти');
    }
  };

  const submitPassword = async () => {
    if (user?.isLocalAccount) {
      setStatus('error');
      setMessage('У автоматического профиля нет пароля. Для смены пароля войдите в серверный аккаунт I-PANEL.');
      return;
    }
    setStatus('loading');
    setMessage('Меняем пароль...');
    try {
      await onChangePassword(oldPassword, newPassword);
      setStatus('done');
      setMessage('Пароль изменен.');
    } catch (requestError) {
      setStatus('error');
      setMessage(requestError.message || 'Сервер пока не принял смену пароля');
    }
  };

  const isSwitch = mode === 'switch';
  return (
    <Modal visible={Boolean(mode)} transparent animationType="fade" onRequestClose={onClose}>
      <View style={styles.modalBackdrop}>
        <View style={styles.accountModal}>
          <View style={styles.previewHeader}>
            <View><Text style={styles.sectionTitle}>{isSwitch ? 'Сменить аккаунт' : 'Сменить пароль'}</Text><Text style={styles.sectionMeta}>{isSwitch ? 'Вход в другой аккаунт I-PANEL' : 'Для серверного аккаунта'}</Text></View>
            <TouchableOpacity style={styles.headerIcon} onPress={onClose}><Ionicons name="close" size={21} color={colors.ink} /></TouchableOpacity>
          </View>
          {isSwitch ? (
            <>
              <Text style={styles.fieldLabel}>Логин</Text>
              <TextInput autoCapitalize="none" value={username} onChangeText={setUsername} style={styles.input} placeholder="username" placeholderTextColor="#66677A" />
              <Text style={styles.fieldLabel}>Пароль</Text>
              <TextInput secureTextEntry value={password} onChangeText={setPassword} style={styles.input} placeholder="password" placeholderTextColor="#66677A" />
              <TouchableOpacity disabled={status === 'loading' || !username.trim() || !password} style={styles.loginButton} onPress={submitSwitch}>{status === 'loading' ? <ActivityIndicator color={colors.ink} /> : <Text style={styles.loginButtonText}>Войти</Text>}</TouchableOpacity>
            </>
          ) : (
            <>
              <Text style={styles.fieldLabel}>Текущий пароль</Text>
              <TextInput secureTextEntry value={oldPassword} onChangeText={setOldPassword} style={styles.input} placeholder="current password" placeholderTextColor="#66677A" />
              <Text style={styles.fieldLabel}>Новый пароль</Text>
              <TextInput secureTextEntry value={newPassword} onChangeText={setNewPassword} style={styles.input} placeholder="new password" placeholderTextColor="#66677A" />
              <TouchableOpacity disabled={status === 'loading' || !oldPassword || newPassword.length < 6} style={styles.loginButton} onPress={submitPassword}>{status === 'loading' ? <ActivityIndicator color={colors.ink} /> : <Text style={styles.loginButtonText}>Сохранить пароль</Text>}</TouchableOpacity>
            </>
          )}
          {message ? <Text style={[styles.loginError, status === 'done' && styles.successText]}>{message}</Text> : null}
        </View>
      </View>
    </Modal>
  );
}

function LoadingScreen() { return <AppScreen><View style={styles.center}><ActivityIndicator color={colors.violetBright} /><Text style={styles.loadingText}>Загрузка профиля</Text></View></AppScreen>; }
function PageHeading({ title, subtitle }) { return <View style={styles.pageHeading}><Text style={styles.pageTitle}>{title}</Text><Text style={styles.pageSubtitle}>{subtitle}</Text></View>; }
function SectionHeader({ title, meta, compact }) { return <View style={[styles.sectionHeader, compact && styles.sectionHeaderCompact]}><Text style={styles.sectionTitle}>{title}</Text>{meta !== undefined ? <Text style={styles.sectionMeta}>{meta}</Text> : null}</View>; }
function StatusDot({ online, error }) { return <View style={[styles.statusDot, { backgroundColor: error ? colors.red : online ? colors.green : '#667085' }]} />; }
function StatusPill({ online, error }) { const color = error ? colors.red : online ? colors.green : colors.textMuted; return <View style={[styles.statusPill, { borderColor: `${color}66` }]}><StatusDot online={online} error={error} /><Text style={[styles.statusPillText, { color }]}>{error ? 'Ошибка' : online ? 'Онлайн' : 'Офлайн'}</Text></View>; }
function MetricBox({ label, value, color, icon, compact }) { return <View style={[styles.metricBox, compact && styles.metricBoxCompact]}>{icon ? <Ionicons name={icon} size={18} color={color} /> : null}<Text style={[styles.metricValue, compact && styles.metricValueCompact, { color }]} numberOfLines={1}>{value}</Text><Text style={styles.metricLabel} numberOfLines={1}>{label}</Text></View>; }
function DeviceRow({ device, onPress }) { return <TouchableOpacity style={styles.deviceRow} onPress={onPress}><View style={styles.deviceStatusRail}><StatusDot online={device.online} error={device.last_error} /></View><View style={styles.flex}><Text style={styles.rowTitle} numberOfLines={1}>{panelName(device)}</Text><Text style={styles.rowMeta} numberOfLines={1}>{device.fabric_number || 'Без номера'} · {fmtDate(device.last_seen)}</Text></View><View style={styles.rowMetrics}><Text style={styles.rowMetric}>{metric(device.temperature, '°')}</Text><Text style={styles.rowMetric}>{metric(device.cpu_load, '%')}</Text></View><Ionicons name="chevron-forward" size={17} color={colors.textMuted} /></TouchableOpacity>; }
function AuditRow({ item, last }) { return <EventRow icon={item.result === 'failed' ? 'close-circle-outline' : 'checkmark-circle-outline'} color={item.result === 'failed' ? colors.red : colors.green} title={item.action || 'Событие'} meta={`${item.panel_fabric || 'Система'} · ${fmtDate(item.created_at)}`} last={last} />; }
function EventRow({ icon, color, title, meta, last }) { return <View style={[styles.eventRow, !last && styles.rowDivider]}><Ionicons name={icon} size={19} color={color} /><View style={styles.flex}><Text style={styles.eventTitle} numberOfLines={2}>{title}</Text><Text style={styles.rowMeta} numberOfLines={1}>{meta}</Text></View></View>; }
function EmptyState({ icon, title, compact }) { return <View style={[styles.emptyState, compact && styles.emptyStateCompact]}><Ionicons name={icon} size={compact ? 25 : 32} color={colors.textMuted} /><Text style={styles.emptyTitle}>{title}</Text></View>; }

const styles = StyleSheet.create({
  shell: { flex: 1, backgroundColor: colors.background }, flex: { flex: 1 }, center: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12 },
  loadingText: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 11 },
  appHeader: { height: 68, paddingHorizontal: 18, flexDirection: 'row', alignItems: 'center', gap: 10, borderBottomWidth: 1, borderBottomColor: colors.line, backgroundColor: colors.background },
  headerIcon: { width: 40, height: 40, borderRadius: 13, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line },
  brandMark: { width: 38, height: 38, borderRadius: 12, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.brand }, brandMarkText: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 20 },
  headerCopy: { flex: 1 }, brand: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 15, letterSpacing: -0.3 }, headerSubtitle: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 11, marginTop: 1 },
  errorBanner: { minHeight: 48, marginHorizontal: 18, marginTop: 10, paddingHorizontal: 12, flexDirection: 'row', alignItems: 'center', gap: 9, backgroundColor: '#FFF1F1', borderWidth: 1, borderColor: '#DFA3AA', borderRadius: shape.button },
  errorBannerText: { flex: 1, color: colors.red, fontFamily: fonts.regular, fontSize: 12, lineHeight: 17 }, page: { flex: 1 }, pageContent: { paddingHorizontal: 18, paddingBottom: 30 },
  pageHeading: { paddingTop: 24, paddingBottom: 19 }, pageTitle: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: typeScale.title, lineHeight: 34, letterSpacing: -1.1 }, pageSubtitle: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 13, lineHeight: 19, marginTop: 6 },
  tabBar: { height: 72, flexDirection: 'row', alignItems: 'stretch', backgroundColor: colors.surface, borderTopWidth: 1, borderTopColor: colors.line, paddingHorizontal: 5 }, tabItem: { flex: 1, minWidth: 0, alignItems: 'center', justifyContent: 'center', gap: 2 }, tabIconWrap: { width: 46, height: 29, borderRadius: 10, alignItems: 'center', justifyContent: 'center' }, tabIconWrapActive: { backgroundColor: colors.surfaceRaised }, tabLabel: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 10 }, tabLabelActive: { color: colors.interactive, fontFamily: fonts.bold },
  metricsGrid: { flexDirection: 'row', flexWrap: 'wrap', gap: 10 }, metricsGridThree: { flexDirection: 'row', gap: 10, marginTop: 10 }, metricBox: { width: '48%', minHeight: 106, padding: 15, justifyContent: 'space-between', backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: shape.card }, metricBoxCompact: { flex: 1, width: 'auto', minHeight: 84, padding: 10 }, metricValue: { fontFamily: fonts.extraBold, fontSize: 27, marginTop: 8 }, metricValueCompact: { fontSize: 20 }, metricLabel: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 11 },
  sectionHeader: { minHeight: 58, paddingTop: 23, paddingBottom: 11, flexDirection: 'row', alignItems: 'flex-end', justifyContent: 'space-between' }, sectionTitle: { color: colors.ink, fontFamily: fonts.bold, fontSize: 16 }, sectionMeta: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 11 },
  sectionHeaderCompact: { minHeight: 35, paddingTop: 7, paddingBottom: 4 },
  listSurface: { backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: shape.card, overflow: 'hidden' }, contentList: { marginTop: 10 }, deviceList: { gap: 9 }, deviceRow: { minHeight: 76, paddingHorizontal: 14, flexDirection: 'row', alignItems: 'center', gap: 10, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: shape.button }, deviceStatusRail: { width: 18, alignItems: 'center' }, statusDot: { width: 8, height: 8, borderRadius: 4 }, rowTitle: { color: colors.ink, fontFamily: fonts.bold, fontSize: 14 }, rowMeta: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 11, marginTop: 4 }, rowMetrics: { alignItems: 'flex-end', gap: 3 }, rowMetric: { color: colors.textMuted, fontFamily: fonts.semibold, fontSize: 11 }, rowDivider: { borderBottomWidth: 1, borderBottomColor: colors.line },
  eventRow: { minHeight: 68, paddingHorizontal: 14, paddingVertical: 12, flexDirection: 'row', alignItems: 'center', gap: 11 }, eventTitle: { color: colors.ink, fontFamily: fonts.semibold, fontSize: 12, lineHeight: 17 }, emptyInline: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 12, textAlign: 'center', padding: 22 }, emptyState: { minHeight: 185, alignItems: 'center', justifyContent: 'center', gap: 11 }, emptyStateCompact: { minHeight: 170 }, emptyTitle: { color: colors.textMuted, fontFamily: fonts.semibold, fontSize: 12 },
  searchBox: { height: 50, paddingHorizontal: 14, flexDirection: 'row', alignItems: 'center', gap: 9, borderRadius: shape.button, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line }, searchInput: { flex: 1, height: 48, color: colors.ink, fontFamily: fonts.regular, fontSize: 13 }, segmented: { flexDirection: 'row', marginVertical: 12, padding: 4, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: shape.button }, segment: { flex: 1, minHeight: 38, alignItems: 'center', justifyContent: 'center', borderRadius: 10 }, segmentActive: { backgroundColor: colors.surfaceRaised }, segmentText: { color: colors.textMuted, fontFamily: fonts.semibold, fontSize: 10 }, segmentTextActive: { color: colors.interactive },
  deviceChips: { gap: 8, paddingBottom: 12 }, deviceChip: { maxWidth: 190, minHeight: 38, paddingHorizontal: 12, flexDirection: 'row', alignItems: 'center', gap: 8, borderRadius: 6, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line }, deviceChipActive: { backgroundColor: colors.surfaceRaised, borderColor: colors.violetBright }, deviceChipText: { maxWidth: 145, color: colors.textMuted, fontFamily: fonts.semibold, fontSize: 11 }, deviceChipTextActive: { color: colors.ink }, loader: { marginVertical: 40 },
  monitorTitleRow: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingVertical: 8 }, monitorTitle: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 18 }, statusPill: { height: 32, paddingHorizontal: 11, flexDirection: 'row', alignItems: 'center', gap: 7, borderRadius: 10, borderWidth: 1, backgroundColor: colors.surface }, statusPillText: { fontFamily: fonts.semibold, fontSize: 11 }, screenshotSurface: { minHeight: 220, marginTop: 8, overflow: 'hidden', backgroundColor: '#080912', borderWidth: 1, borderColor: colors.line, borderRadius: shape.card }, screenshotImage: { width: '100%', height: 220 }, screenshotFooter: { position: 'absolute', left: 0, right: 0, bottom: 0, height: 40, paddingHorizontal: 12, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', backgroundColor: 'rgba(8,9,18,0.86)' }, screenshotTime: { color: colors.white, fontFamily: fonts.regular, fontSize: 11 },
  commandGrid: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 }, commandButton: { width: '48%', minHeight: 72, padding: 10, alignItems: 'flex-start', justifyContent: 'space-between', backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: 7 }, commandText: { color: colors.ink, fontFamily: fonts.semibold, fontSize: 9 }, contentRow: { minHeight: 68, paddingHorizontal: 12, flexDirection: 'row', alignItems: 'center', gap: 11 }, contentIcon: { width: 36, height: 36, borderRadius: 6, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.surfaceRaised },
  profileRow: { minHeight: 92, padding: 16, flexDirection: 'row', alignItems: 'center', gap: 14, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: shape.card }, avatar: { width: 50, height: 50, borderRadius: 16, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.brand }, avatarText: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 22 }, profileName: { color: colors.ink, fontFamily: fonts.bold, fontSize: 16 }, subscriptionBand: { minHeight: 112, padding: 16, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', backgroundColor: '#F6F4DD', borderWidth: 1, borderColor: '#D9D299', borderRadius: shape.card }, subscriptionLabel: { color: colors.interactive, fontFamily: fonts.bold, fontSize: 10 }, subscriptionTitle: { color: colors.ink, fontFamily: fonts.bold, fontSize: 16, marginTop: 7 }, subscriptionMeta: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 11, marginTop: 5 }, logoutButton: { height: 50, marginTop: 18, paddingHorizontal: 14, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 9, borderRadius: shape.button, backgroundColor: '#FFF1F1', borderWidth: 1, borderColor: '#DFA3AA' }, logoutText: { color: colors.red, fontFamily: fonts.semibold, fontSize: 12 },
  loginWrap: { flex: 1, width: '100%', maxWidth: 480, alignSelf: 'center', justifyContent: 'center' }, loginBack: { position: 'absolute', top: 4, left: 0, width: 42, height: 42, alignItems: 'center', justifyContent: 'center', borderRadius: 13, backgroundColor: colors.surfaceRaised }, loginBrand: { width: 54, height: 54, borderRadius: 17, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.brand }, loginBrandLetter: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 27 }, loginTitle: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 28, marginTop: 21 }, loginSubtitle: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 13, lineHeight: 19, marginTop: 6 }, loginForm: { marginTop: 31 }, fieldLabel: { color: colors.textMuted, fontFamily: fonts.semibold, fontSize: 12, marginBottom: 8, marginTop: 14 }, input: { height: 52, paddingHorizontal: 15, borderRadius: shape.button, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, color: colors.ink, fontFamily: fonts.regular, fontSize: 14 }, loginError: { color: colors.red, fontFamily: fonts.regular, fontSize: 12, marginTop: 12 }, loginButton: { height: 52, marginTop: 22, alignItems: 'center', justifyContent: 'center', borderRadius: shape.button, backgroundColor: colors.action }, loginButtonText: { color: colors.ink, fontFamily: fonts.bold, fontSize: 14 },
  modalBackdrop: { flex: 1, padding: 14, justifyContent: 'center', backgroundColor: 'rgba(20,42,52,0.55)' }, previewModal: { maxHeight: '90%', padding: 12, borderRadius: 7, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line }, previewHeader: { minHeight: 50, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }, previewImage: { width: '100%', height: 560, maxHeight: '82%', backgroundColor: '#080912', borderRadius: 5 },
  pairCard: { marginTop: 14, marginBottom: 2, minHeight: 86, padding: 12, flexDirection: 'row', alignItems: 'center', gap: 11, borderRadius: 7, backgroundColor: '#F6F4DD', borderWidth: 1, borderColor: '#D9D299' },
  pairIcon: { width: 42, height: 42, borderRadius: 7, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.surfaceRaised },
  pairTitle: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 12 },
  pairText: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 9, lineHeight: 14, marginTop: 4 },
  pairButton: { minWidth: 82, height: 38, paddingHorizontal: 12, alignItems: 'center', justifyContent: 'center', borderRadius: 6, backgroundColor: colors.lime },
  pairButtonDone: { backgroundColor: colors.green },
  pairButtonText: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 9 },
  guideCard: { marginBottom: 18, padding: 20, borderRadius: shape.card, backgroundColor: '#E8F1F4', borderWidth: 1, borderColor: '#D2E2E8' },
  guideEyebrow: { color: colors.interactive, fontFamily: fonts.bold, fontSize: 10, letterSpacing: 1, marginBottom: 13 },
  guideHeader: { alignItems: 'flex-start', gap: 11 },
  guideIcon: { width: 46, height: 46, borderRadius: 14, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.action },
  guideTitle: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 19, lineHeight: 25, letterSpacing: -0.4 },
  guideText: { color: colors.textSecondary, fontFamily: fonts.regular, fontSize: 13, lineHeight: 20, marginTop: 5 },
  guideSteps: { marginTop: 17, gap: 8 },
  guideStep: { minHeight: 32, flexDirection: 'row', alignItems: 'center', gap: 10 },
  guideStepNumber: { width: 25, height: 25, borderRadius: 13, overflow: 'hidden', textAlign: 'center', textAlignVertical: 'center', color: colors.white, backgroundColor: colors.interactive, fontFamily: fonts.bold, fontSize: 11, lineHeight: 25 },
  guideStepText: { flex: 1, color: colors.ink, fontFamily: fonts.semibold, fontSize: 12, lineHeight: 17 },
  guideActions: { marginTop: 20, flexDirection: 'row', gap: 8 },
  guideButton: { flex: 1, height: 48, paddingHorizontal: 11, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 6, borderRadius: shape.button, backgroundColor: colors.action },
  guideButtonText: { color: colors.ink, fontFamily: fonts.bold, fontSize: 11 },
  guideButtonSecondary: { minWidth: 105, height: 48, paddingHorizontal: 10, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 4, borderRadius: shape.button, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line },
  guideButtonSecondaryText: { color: colors.interactive, fontFamily: fonts.bold, fontSize: 11 },
  scanWideButton: { height: 50, marginBottom: 12, paddingHorizontal: 13, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 8, borderRadius: shape.button, backgroundColor: colors.action },
  scanWideButtonText: { color: colors.ink, fontFamily: fonts.bold, fontSize: 13 },
  accountActions: { gap: 10 },
  accountAction: { minHeight: 56, paddingHorizontal: 14, flexDirection: 'row', alignItems: 'center', gap: 11, borderRadius: shape.button, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line },
  accountActionText: { flex: 1, color: colors.ink, fontFamily: fonts.semibold, fontSize: 13 },
  accountModal: { width: '100%', maxWidth: 480, alignSelf: 'center', padding: 14, borderRadius: 7, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line },
  successText: { color: colors.green },
  scannerShell: { flex: 1, backgroundColor: colors.background },
  scannerHeader: { minHeight: 70, paddingHorizontal: 14, paddingTop: 12, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 10, borderBottomWidth: 1, borderBottomColor: colors.line },
  scannerTitle: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 18 },
  scannerSubtitle: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 9, marginTop: 3 },
  scannerBody: { flex: 1, overflow: 'hidden' },
  scannerCamera: { flex: 1 },
  scannerOverlay: { ...StyleSheet.absoluteFillObject, alignItems: 'center', justifyContent: 'center', padding: 24, backgroundColor: 'rgba(5,6,12,0.18)' },
  scannerFrame: { width: 240, height: 240, borderRadius: 14, borderWidth: 3, borderColor: colors.lime, backgroundColor: 'rgba(0,0,0,0.04)' },
  scannerMessage: { maxWidth: 280, marginTop: 18, color: colors.white, fontFamily: fonts.semibold, fontSize: 12, lineHeight: 17, textAlign: 'center' },
  scannerPermissionMessage: { maxWidth: 280, marginTop: 18, color: colors.ink, fontFamily: fonts.semibold, fontSize: 12, lineHeight: 17, textAlign: 'center' },
  scannerPermission: { flex: 1, padding: 24, alignItems: 'center', justifyContent: 'center', gap: 14 },
  editorSurface: { marginBottom: 16, padding: 18, gap: 16, borderRadius: shape.card, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line },
  editorPreview: { alignItems: 'center' },
  wallpaperPreview: { width: 168, height: 232, overflow: 'hidden', borderRadius: 14, borderWidth: 1, borderColor: colors.line },
  slideshowPreviewImage: { width: '100%', height: '100%' },
  slideshowEmpty: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 7, backgroundColor: colors.surfaceRaised },
  slideshowEmptyText: { color: colors.interactive, fontFamily: fonts.bold, fontSize: 11 },
  slideshowEmptyHint: { color: colors.textSecondary, fontFamily: fonts.regular, fontSize: 9 },
  previewCaption: { position: 'absolute', left: 10, right: 10, bottom: 12, paddingHorizontal: 9, paddingVertical: 7, overflow: 'hidden', borderRadius: 5, color: colors.white, backgroundColor: 'rgba(5,6,12,0.76)', fontFamily: fonts.semibold, fontSize: 10, lineHeight: 14, textAlign: 'center' },
  wallpaperOrb: { position: 'absolute', width: 190, height: 190, borderRadius: 95, top: -46, right: -72, opacity: 0.78 },
  wallpaperOrbSmall: { position: 'absolute', width: 118, height: 118, borderRadius: 59, bottom: -26, left: -34, opacity: 0.74 },
  previewClock: { position: 'absolute', top: 30, alignSelf: 'center', color: colors.ink, fontFamily: fonts.extraBold, fontSize: 33 },
  previewNote: { position: 'absolute', left: 14, right: 14, bottom: 24, color: colors.ink, fontFamily: fonts.semibold, fontSize: 12, lineHeight: 18 },
  previewPhoto: { position: 'absolute', left: 16, top: 96, width: 54, height: 54, alignItems: 'center', justifyContent: 'center', borderRadius: 7, backgroundColor: 'rgba(255,255,255,0.14)', borderWidth: 1, borderColor: 'rgba(255,255,255,0.28)' },
  editorControls: { gap: 8 },
  editorTitle: { color: colors.ink, fontFamily: fonts.extraBold, fontSize: 18 },
  photoActions: { flexDirection: 'row', alignItems: 'center', gap: 10 },
  addPhotosButton: { height: 48, paddingHorizontal: 14, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 8, borderRadius: shape.button, backgroundColor: colors.action },
  addPhotosText: { color: colors.ink, fontFamily: fonts.bold, fontSize: 12 },
  photoCount: { color: colors.textMuted, fontFamily: fonts.semibold, fontSize: 12 },
  photoStrip: { gap: 8, paddingVertical: 2 },
  photoThumbWrap: { width: 72, height: 96, overflow: 'hidden', borderRadius: 6, borderWidth: 1, borderColor: colors.line, backgroundColor: colors.surfaceRaised },
  photoThumb: { width: '100%', height: '100%' },
  removePhoto: { position: 'absolute', top: 4, right: 4, width: 24, height: 24, alignItems: 'center', justifyContent: 'center', borderRadius: 12, backgroundColor: 'rgba(5,6,12,0.84)' },
  intervalControl: { flexDirection: 'row', padding: 3, borderRadius: 7, backgroundColor: colors.surfaceRaised, borderWidth: 1, borderColor: colors.line },
  intervalOption: { flex: 1, height: 36, alignItems: 'center', justifyContent: 'center', borderRadius: 5 },
  intervalOptionActive: { backgroundColor: colors.lime },
  intervalText: { color: colors.textMuted, fontFamily: fonts.semibold, fontSize: 11 },
  intervalTextActive: { color: colors.ink },
  wallpaperStrip: { gap: 8, paddingBottom: 2 },
  wallpaperChip: { width: 154, minHeight: 96, padding: 10, borderRadius: 7, backgroundColor: colors.surfaceRaised, borderWidth: 1, borderColor: colors.line },
  wallpaperChipActive: { borderColor: colors.lime },
  wallpaperSwatch: { height: 30, overflow: 'hidden', borderRadius: 5, marginBottom: 8 },
  wallpaperSwatchDot: { width: 72, height: 72, borderRadius: 36, marginTop: -22, marginLeft: 62, opacity: 0.82 },
  wallpaperChipTitle: { color: colors.textMuted, fontFamily: fonts.semibold, fontSize: 9 },
  wallpaperChipTitleActive: { color: colors.ink },
  wallpaperChipMeta: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 8, marginTop: 4 },
  sourceHint: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 8, lineHeight: 13 },
  widgetGrid: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  widgetToggle: { width: '48%', minHeight: 42, paddingHorizontal: 10, flexDirection: 'row', alignItems: 'center', gap: 8, borderRadius: 6, backgroundColor: colors.surfaceRaised, borderWidth: 1, borderColor: colors.line },
  widgetToggleActive: { backgroundColor: colors.lime, borderColor: colors.lime },
  widgetToggleText: { color: colors.textMuted, fontFamily: fonts.semibold, fontSize: 9 },
  widgetToggleTextActive: { color: colors.ink },
  saveSceneButton: { height: 50, marginTop: 8, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 8, borderRadius: shape.button, backgroundColor: colors.action },
  saveSceneText: { color: colors.ink, fontFamily: fonts.bold, fontSize: 13 },
  technicalToggle: { minHeight: 48, marginTop: 10, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  monitorMeta: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 10, marginTop: 6 },
  monitorWarning: { color: colors.orange, fontFamily: fonts.semibold, fontSize: 12, marginTop: 10, lineHeight: 15 },
  targetHint: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 12, lineHeight: 15 },
  accountHint: { color: colors.textMuted, fontFamily: fonts.regular, fontSize: 12, lineHeight: 18, marginBottom: 12 },
  sentHint: { color: colors.green, fontFamily: fonts.semibold, fontSize: 12, lineHeight: 15 },
  editorError: { color: colors.red, fontFamily: fonts.regular, fontSize: 12 },
  buttonDisabled: { opacity: 0.45 },
});

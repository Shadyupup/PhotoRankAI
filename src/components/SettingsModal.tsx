import { useState, useEffect } from 'react';
import { X, Key, ExternalLink, Check, ShieldCheck, Globe, Cpu, Plug, Loader2 } from 'lucide-react';
import { cn } from '@/lib/utils';
import { useTranslation, type Locale } from '@/i18n';
import { getProviderType, setProviderType, type ProviderType } from '@/lib/ai-provider';
import { checkComfyUIStatus, getComfyUIUrl, setComfyUIUrl, type ComfyUIStatus } from '@/lib/local-scorer';

interface SettingsModalProps {
    isOpen: boolean;
    onClose: () => void;
    onOpenAdmin?: () => void;
}

const GEMINI_STORAGE_KEY = 'photorank_gemini_api_key';
const QWEN_STORAGE_KEY = 'photorank_dashscope_api_key';

export function getStoredApiKey(): string {
    const provider = getProviderType();
    const key = provider === 'qwen' ? QWEN_STORAGE_KEY : GEMINI_STORAGE_KEY;
    return localStorage.getItem(key) || '';
}

export function SettingsModal({ isOpen, onClose, onOpenAdmin }: SettingsModalProps) {
    const { t, locale, setLocale } = useTranslation();
    const [apiKey, setApiKey] = useState('');
    const [saved, setSaved] = useState(false);
    const [provider, setProvider] = useState<ProviderType>(getProviderType);

    // Tier 2 optional local ComfyUI config
    const [comfyUrl, setComfyUrl] = useState(getComfyUIUrl);
    const [comfyStatus, setComfyStatus] = useState<ComfyUIStatus | null>(null);
    const [testingComfy, setTestingComfy] = useState(false);

    useEffect(() => {
        if (isOpen) {
            const p = getProviderType();
            setProvider(p);
            const storageKey = p === 'qwen' ? QWEN_STORAGE_KEY : GEMINI_STORAGE_KEY;
            setApiKey(localStorage.getItem(storageKey) || '');
            setComfyUrl(getComfyUIUrl());
            setComfyStatus(null);
            setSaved(false);
        }
    }, [isOpen]);

    if (!isOpen) return null;

    const isQwen = provider === 'qwen';
    const envKey = isQwen
        ? (import.meta.env.VITE_DASHSCOPE_API_KEY || '')
        : (import.meta.env.VITE_GEMINI_API_KEY || '');
    const effectiveKey = apiKey || envKey;
    const hasKey = effectiveKey.length > 0;

    const handleSave = () => {
        const trimmed = apiKey.trim();
        const storageKey = isQwen ? QWEN_STORAGE_KEY : GEMINI_STORAGE_KEY;
        if (trimmed) {
            localStorage.setItem(storageKey, trimmed);
        } else {
            localStorage.removeItem(storageKey);
        }
        setSaved(true);
        window.dispatchEvent(new CustomEvent('api-key-changed'));
        setTimeout(() => setSaved(false), 2000);
    };

    const handleProviderChange = (newProvider: ProviderType) => {
        setProvider(newProvider);
        setProviderType(newProvider);
        const storageKey = newProvider === 'qwen' ? QWEN_STORAGE_KEY : GEMINI_STORAGE_KEY;
        setApiKey(localStorage.getItem(storageKey) || '');
        setSaved(false);
        window.dispatchEvent(new CustomEvent('api-key-changed'));
    };

    const handleTestComfy = async () => {
        setComfyUIUrl(comfyUrl);
        setTestingComfy(true);
        try {
            const st = await checkComfyUIStatus(comfyUrl);
            setComfyStatus(st);
        } catch {
            setComfyStatus({ connected: false, url: comfyUrl, error: 'Backend unreachable' });
        } finally {
            setTestingComfy(false);
        }
    };

    const apiKeyLabel = isQwen ? t('settings.qwenApiKeyLabel') : t('settings.apiKeyLabel');
    const apiKeyLink = isQwen ? 'https://bailian.console.aliyun.com/' : 'https://aistudio.google.com/apikey';
    const apiKeyLinkText = isQwen ? t('settings.qwenGetApiKey') : t('settings.getApiKey');
    const fastDesc = isQwen ? t('settings.qwenFastDesc') : t('settings.fastDesc');
    const fastMeta = isQwen ? t('settings.qwenFastMeta') : t('settings.fastMeta');
    const proDesc = isQwen ? t('settings.qwenProDesc') : t('settings.proDesc');
    const proMeta = isQwen ? t('settings.qwenProMeta') : t('settings.proMeta');

    return (
        <div className="fixed inset-0 bg-black/75 backdrop-blur-sm z-50 flex items-center justify-center p-4" onClick={onClose}>
            <div
                className="bg-[#161619] border border-white/10 rounded-2xl w-full max-w-lg shadow-2xl max-h-[90vh] overflow-y-auto"
                onClick={e => e.stopPropagation()}
            >
                <div className="flex items-center justify-between p-5 border-b border-white/[0.07]">
                    <h2 className="text-base font-bold text-white">{t('settings.title')}</h2>
                    <button onClick={onClose} className="p-1.5 hover:bg-white/10 rounded-lg text-gray-400 hover:text-white transition-colors">
                        <X size={18} />
                    </button>
                </div>

                <div className="p-5 space-y-5">
                    {/* Language */}
                    <div className="space-y-2.5">
                        <div className="flex items-center gap-2">
                            <Globe size={15} className="text-cyan-400" />
                            <label className="text-xs font-semibold text-white uppercase tracking-wider">{t('settings.language')}</label>
                        </div>
                        <div className="flex items-center bg-[#0D0D0F] p-1 rounded-lg border border-white/10">
                            {([['en', 'English'], ['zh', '中文']] as [Locale, string][]).map(([code, label]) => (
                                <button
                                    key={code}
                                    onClick={() => setLocale(code)}
                                    className={cn(
                                        "flex-1 px-4 py-1.5 rounded-md text-xs font-semibold transition-all",
                                        locale === code ? "bg-[#26262C] text-white shadow-sm" : "text-gray-500 hover:text-gray-300"
                                    )}
                                >
                                    {label}
                                </button>
                            ))}
                        </div>
                    </div>

                    <hr className="border-white/[0.07]" />

                    {/* Cloud AI Provider */}
                    <div className="space-y-2.5">
                        <div className="flex items-center gap-2">
                            <Cpu size={15} className="text-violet-400" />
                            <label className="text-xs font-semibold text-white uppercase tracking-wider">{t('settings.provider')}</label>
                        </div>
                        <div className="flex items-center bg-[#0D0D0F] p-1 rounded-lg border border-white/10">
                            {([['gemini', t('settings.providerGemini')], ['qwen', t('settings.providerQwen')]] as [ProviderType, string][]).map(([type, label]) => (
                                <button
                                    key={type}
                                    onClick={() => handleProviderChange(type)}
                                    className={cn(
                                        "flex-1 px-3 py-1.5 rounded-md text-xs font-semibold transition-all",
                                        provider === type ? "bg-[#26262C] text-white shadow-sm" : "text-gray-500 hover:text-gray-300"
                                    )}
                                >
                                    {label}
                                </button>
                            ))}
                        </div>
                    </div>

                    {/* API Key */}
                    <div className="space-y-2.5">
                        <div className="flex items-center gap-2">
                            <Key size={15} className="text-blue-400" />
                            <label className="text-xs font-semibold text-white">{apiKeyLabel}</label>
                            {hasKey && (
                                <span className="text-[10px] font-bold text-emerald-400 bg-emerald-500/10 px-2 py-0.5 rounded-full border border-emerald-500/20">
                                    {t('settings.apiKeyActive')}
                                </span>
                            )}
                        </div>
                        <input
                            type="password"
                            value={apiKey}
                            onChange={e => { setApiKey(e.target.value); setSaved(false); }}
                            placeholder={envKey ? `•••••••• (${t('settings.apiKeyUsingEnv').split('.')[0]})` : t('settings.apiKeyPlaceholder')}
                            className="w-full bg-[#0D0D0F] border border-white/10 rounded-lg px-3.5 py-2 text-xs text-white placeholder-gray-600 focus:outline-none focus:border-blue-500 font-mono"
                        />
                        <div className="flex items-center gap-3">
                            <button
                                onClick={handleSave}
                                className={cn(
                                    "flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-all",
                                    saved ? "bg-emerald-600 text-white" : "bg-blue-600 hover:bg-blue-500 text-white active:scale-95"
                                )}
                            >
                                {saved ? <><Check size={13} /> {t('settings.saved')}</> : t('settings.saveKey')}
                            </button>
                            <a
                                href={apiKeyLink}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="flex items-center gap-1 text-xs text-gray-400 hover:text-blue-400 transition-colors"
                            >
                                <ExternalLink size={11} />
                                {apiKeyLinkText}
                            </a>
                        </div>
                    </div>

                    <hr className="border-white/[0.07]" />

                    {/* Tier 2 Optional Local ComfyUI */}
                    <div className="space-y-2.5">
                        <div className="flex items-center justify-between">
                            <div className="flex items-center gap-2">
                                <Plug size={15} className="text-amber-400" />
                                <label className="text-xs font-semibold text-white">{t('settings.comfyTitle')}</label>
                            </div>
                            {comfyStatus && (
                                <span className={cn(
                                    "text-[10px] font-bold px-2 py-0.5 rounded-full border",
                                    comfyStatus.connected
                                        ? "text-emerald-400 bg-emerald-500/10 border-emerald-500/20"
                                        : "text-gray-400 bg-white/5 border-white/10"
                                )}>
                                    {comfyStatus.connected
                                        ? `${t('settings.comfyConnected')}${comfyStatus.supports_ic_light ? ' · IC-Light ✓' : ''}`
                                        : t('settings.comfyDisconnected')}
                                </span>
                            )}
                        </div>
                        <p className="text-[11px] text-gray-400 leading-relaxed">{t('settings.comfyDesc')}</p>
                        <div className="flex gap-2">
                            <input
                                type="text"
                                value={comfyUrl}
                                onChange={e => { setComfyUrl(e.target.value); setComfyUIUrl(e.target.value); }}
                                placeholder="http://127.0.0.1:8188"
                                className="flex-1 bg-[#0D0D0F] border border-white/10 rounded-lg px-3 py-2 text-xs text-white font-mono focus:outline-none focus:border-amber-500/60"
                            />
                            <button
                                onClick={handleTestComfy}
                                disabled={testingComfy}
                                className="flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold bg-white/[0.06] hover:bg-white/10 text-gray-200 border border-white/10 transition-colors"
                            >
                                {testingComfy ? <Loader2 size={12} className="animate-spin" /> : null}
                                {t('settings.comfyTest')}
                            </button>
                        </div>
                    </div>

                    <hr className="border-white/[0.07]" />

                    {/* Retouch Tier Overview */}
                    <div className="space-y-2.5">
                        <h3 className="text-xs font-semibold text-white uppercase tracking-wider">{t('settings.enhancementModes')}</h3>
                        <div className="grid grid-cols-2 gap-2 text-[11px]">
                            <div className="bg-[#0D0D0F] border border-emerald-500/20 rounded-lg p-3 space-y-1">
                                <div className="font-bold text-emerald-400">{t('settings.fast')}</div>
                                <div className="text-gray-400">{fastDesc}</div>
                                <div className="text-emerald-400 font-semibold pt-1">{fastMeta}</div>
                            </div>
                            <div className="bg-[#0D0D0F] border border-blue-500/20 rounded-lg p-3 space-y-1">
                                <div className="font-bold text-blue-400">{t('settings.pro')}</div>
                                <div className="text-gray-400">{proDesc}</div>
                                <div className="text-blue-400 font-semibold pt-1">{proMeta}</div>
                            </div>
                        </div>
                    </div>

                    {onOpenAdmin && (
                        <>
                            <hr className="border-white/[0.07]" />
                            <button
                                onClick={() => { onClose(); onOpenAdmin(); }}
                                className="w-full flex items-center gap-3 bg-[#0D0D0F] hover:bg-[#1B1B20] border border-white/10 hover:border-amber-500/30 rounded-lg p-3 transition-all"
                            >
                                <div className="w-8 h-8 rounded-lg bg-amber-500/10 border border-amber-500/20 flex items-center justify-center">
                                    <ShieldCheck size={15} className="text-amber-400" />
                                </div>
                                <div className="text-left">
                                    <div className="text-xs font-semibold text-white">{t('settings.adminDashboard')}</div>
                                    <div className="text-[11px] text-gray-500">{t('settings.adminDesc')}</div>
                                </div>
                            </button>
                        </>
                    )}
                </div>
            </div>
        </div>
    );
}
